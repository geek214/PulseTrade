"""Local, immutable persistence for news-source rating artifacts.

The repository deliberately keeps all I/O explicit and local.  Model objects
from :mod:`source_rating_models` remain the source of truth for validation and
JSON field names; this module adds atomic files, manifests, and period leases.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
from typing import Any
from zoneinfo import ZoneInfo

from .source_rating_models import EvidenceRecord, RatingRecord, RatingSnapshot, SourceProfile

if os.name == "nt":  # pragma: no cover - exercised on Windows CI
    import msvcrt
else:  # pragma: no cover - exercised on POSIX CI
    import fcntl


_PERIOD_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_NEW_YORK = ZoneInfo("America/New_York")
_PROCESS_GUARDS: dict[str, threading.RLock] = {}
_PROCESS_GUARDS_LOCK = threading.Lock()
_ARTIFACT_FIELDS = {
    "as_of",
    "evaluated_at",
    "generation",
    "input_hash",
    "metadata",
    "methodology_version",
    "period",
    "published_at",
    "records",
    "run_id",
    "sources",
    "status",
}


class RepositoryError(RuntimeError):
    """Raised when an artifact, manifest, state file, or lease is invalid."""


@dataclass(frozen=True)
class Manifest:
    period: str
    methodology_version: str
    generation: str
    artifact_path: Path
    artifact_hash: str
    published_at: datetime


@dataclass(frozen=True)
class PeriodLease:
    period: str
    owner: str
    token: str
    expires_at: datetime
    _repository: Any = field(default=None, repr=False, compare=False)
    _released: list[bool] = field(default_factory=lambda: [False], repr=False, compare=False)

    def release(self) -> None:
        """Release this lease only when the persisted token still matches."""

        if self._released[0]:
            return
        if self._repository is None:
            raise RepositoryError("lease is not attached to a repository")
        self._repository._release_period_lease(self)
        self._released[0] = True

    def __enter__(self) -> "PeriodLease":
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> bool:
        self.release()
        return False


class SourceRatingRepository:
    """Persist source profiles, evidence, snapshots, state, and leases."""

    def __init__(self, root: Path) -> None:
        # Keep the lexical root so an existing symlink/junction in the root's
        # parent chain can be rejected before any directory is created.
        self.root = Path(os.path.abspath(os.fspath(Path(root).expanduser())))
        self.profiles_dir = self.root / "profiles"
        self.evidence_dir = self.root / "evidence"
        self.evidence_path = self.evidence_dir / "evidence.jsonl"
        self.preliminary_dir = self.root / "preliminary"
        self.final_dir = self.root / "final"
        self.state_run_dir = self.root / "state" / "run"
        self.state_intervention_dir = self.root / "state" / "intervention"
        self.locks_dir = self.root / "locks"
        self.latest_path = self.root / "latest.json"
        # Tests and callers may inject a deterministic clock; construction has
        # no filesystem, network, thread, or process side effects.
        self._now = lambda: datetime.now(timezone.utc)

    # ------------------------------------------------------------------
    # Validation and canonical JSON helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_period(period: str) -> str:
        if not isinstance(period, str) or _PERIOD_RE.fullmatch(period) is None:
            raise RepositoryError("period must be YYYY-MM")
        return period

    @staticmethod
    def _validate_segment(value: Any, name: str, *, required: bool = True) -> str:
        if value is None:
            if required:
                raise RepositoryError(f"{name} is required")
            return ""
        text = str(value)
        if not text and not required:
            return text
        if _SEGMENT_RE.fullmatch(text) is None:
            raise RepositoryError(f"{name} is not a safe filename segment")
        return text

    @staticmethod
    def _validate_hash(value: Any, name: str = "hash") -> str:
        text = str(value)
        if _HASH_RE.fullmatch(text) is None:
            raise RepositoryError(f"{name} must be a lowercase SHA-256 hash")
        return text

    @staticmethod
    def _validate_aware(value: Any, name: str) -> datetime:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise RepositoryError(f"{name} must be timezone-aware")
        return value

    @staticmethod
    def _is_reparse_or_symlink(info: os.stat_result) -> bool:
        if stat.S_ISLNK(info.st_mode):
            return True
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        return bool(getattr(info, "st_file_attributes", 0) & reparse_flag)

    @classmethod
    def _validate_path_chain(cls, path: Path) -> None:
        """Reject symlinks, junctions, and reparse points in a path chain."""

        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = candidate.absolute()
        current = Path(candidate.anchor)
        parts = candidate.parts[1:] if candidate.anchor else candidate.parts
        for index, part in enumerate(parts):
            current = current / part
            try:
                info = os.lstat(str(current))
            except FileNotFoundError:
                # Missing descendants are safe to create one level at a time.
                continue
            except OSError as exc:
                raise RepositoryError(f"could not inspect path component {current}") from exc
            if cls._is_reparse_or_symlink(info):
                raise RepositoryError(f"symlink/junction/reparse path is not allowed: {current}")
            if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                raise RepositoryError(f"path component is not a directory: {current}")

    @classmethod
    def _get_process_guard(cls, path: Path) -> threading.RLock:
        key = os.path.normcase(str(path))
        with _PROCESS_GUARDS_LOCK:
            guard = _PROCESS_GUARDS.get(key)
            if guard is None:
                guard = threading.RLock()
                _PROCESS_GUARDS[key] = guard
            return guard

    def _ensure_directory(self, path: Path) -> None:
        """Create a directory chain only after lstat/reparse validation."""

        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = candidate.absolute()
        self._validate_path_chain(candidate)
        current = Path(candidate.anchor)
        parts = candidate.parts[1:] if candidate.anchor else candidate.parts
        for part in parts:
            current = current / part
            try:
                info = os.lstat(str(current))
            except FileNotFoundError:
                try:
                    current.mkdir()
                except FileExistsError:
                    # Re-check the object that won the race before proceeding.
                    pass
                try:
                    info = os.lstat(str(current))
                except OSError as exc:
                    raise RepositoryError(f"could not verify created directory {current}") from exc
            except OSError as exc:
                raise RepositoryError(f"could not inspect directory {current}") from exc
            if self._is_reparse_or_symlink(info):
                raise RepositoryError(f"symlink/junction/reparse directory is not allowed: {current}")
            if not stat.S_ISDIR(info.st_mode):
                raise RepositoryError(f"repository layout path is not a directory: {current}")
            try:
                current.relative_to(self.root)
            except ValueError:
                # Existing ancestors of the configured root are validated for
                # reparse points above, but are not themselves root-contained.
                pass
            else:
                self._resolve_within_root(current)

    def _ensure_guard_file(self, path: Path) -> None:
        """Create a persistent one-byte guard file without replacing it."""

        self._validate_path_chain(path)
        try:
            info = os.lstat(str(path))
        except FileNotFoundError:
            fd: int | None = None
            try:
                fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    fd = None
                    handle.write(b"0")
                    handle.flush()
                    os.fsync(handle.fileno())
            except FileExistsError:
                # Another creator won; inspect it below and never remove it.
                pass
            except OSError as exc:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                raise RepositoryError(f"could not create coordination guard: {exc}") from exc
            try:
                info = os.lstat(str(path))
            except OSError as exc:
                raise RepositoryError(f"could not verify coordination guard: {exc}") from exc
        except OSError as exc:
            raise RepositoryError(f"could not inspect coordination guard: {exc}") from exc
        if self._is_reparse_or_symlink(info):
            raise RepositoryError("coordination guard may not be a symlink or reparse point")
        if not stat.S_ISREG(info.st_mode):
            raise RepositoryError("coordination guard must be a regular file")
        if info.st_size == 0:
            try:
                with path.open("ab") as handle:
                    handle.write(b"0")
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError as exc:
                raise RepositoryError(f"could not initialize coordination guard: {exc}") from exc
        self._resolve_within_root(path)

    @contextmanager
    def _coordination_guard(self, path: Path):
        """Hold a persistent per-path OS advisory exclusive lock."""

        path = self._resolve_within_root(path)
        self._ensure_guard_file(path)
        process_guard = self._get_process_guard(path)
        process_guard.acquire()
        handle = None
        try:
            handle = path.open("r+b")
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        except RepositoryError:
            raise
        except OSError as exc:
            raise RepositoryError(f"could not acquire coordination guard {path.name}: {exc}") from exc
        finally:
            if handle is not None:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                handle.close()
            process_guard.release()

    def _period_guard(self, period: str):
        return self._coordination_guard(self.locks_dir / f"{period}.guard")

    def _publication_guard(self):
        return self._coordination_guard(self.locks_dir / "publication.guard")

    def _resolve_within_root(self, path: Path, *, relative_only: bool = False) -> Path:
        candidate = Path(path)
        if relative_only and candidate.is_absolute():
            raise RepositoryError("artifact path must be relative")
        if any(part == ".." for part in candidate.parts):
            raise RepositoryError("path traversal is not allowed")
        self._validate_path_chain(candidate if candidate.is_absolute() else self.root / candidate)
        resolved = (self.root / candidate if not candidate.is_absolute() else candidate).resolve(strict=False)
        root_resolved = self.root.resolve(strict=False)
        try:
            resolved.relative_to(root_resolved)
        except ValueError as exc:
            raise RepositoryError("path is outside repository root") from exc
        return resolved

    @staticmethod
    def _normalize_json(value: Any, *, allow_extended: bool) -> Any:
        if isinstance(value, Mapping):
            return {str(key): SourceRatingRepository._normalize_json(item, allow_extended=allow_extended) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [SourceRatingRepository._normalize_json(item, allow_extended=allow_extended) for item in value]
        if value is None or isinstance(value, (str, int, bool)):
            return value
        if isinstance(value, float):
            if value != value or value in (float("inf"), float("-inf")):
                raise TypeError("non-finite float is not JSON")
            return value
        if allow_extended and isinstance(value, (datetime, date)):
            return value.isoformat()
        if allow_extended and isinstance(value, (Path, Decimal)):
            return str(value)
        raise TypeError(f"value of type {type(value).__name__} is not JSON")

    @classmethod
    def _json_bytes(cls, value: Any, *, allow_extended: bool = False) -> bytes:
        try:
            normalized = cls._normalize_json(value, allow_extended=allow_extended)
            encoded = json.dumps(
                normalized,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise RepositoryError(f"value is not JSON serializable: {exc}") from exc
        # A terminal newline is convenient for humans and JSONL tooling.  It
        # is deliberately excluded by _content_hash when hashing an artifact.
        return encoded + b"\n"

    @staticmethod
    def _content_hash(data: bytes) -> str:
        content = data[:-1] if data.endswith(b"\n") else data
        return hashlib.sha256(content).hexdigest()

    @staticmethod
    def _strip_terminal_newline(data: bytes) -> bytes:
        return data[:-1] if data.endswith(b"\n") else data

    def _atomic_write(self, path: Path, data: bytes, *, no_clobber: bool = False) -> None:
        """Write bytes through an exclusive same-directory temp.

        Mutable metadata (``latest.json`` and run state) uses ``os.replace``.
        Immutable artifacts use a hard-link commit so an existing destination
        can never be overwritten, even if a non-cooperating writer races the
        advisory coordination guard.
        """

        path = self._resolve_within_root(path)
        temp_path: Path | None = None
        try:
            for _ in range(32):
                candidate = path.with_name(f".{path.name}.{secrets.token_hex(12)}.tmp")
                try:
                    fd = os.open(str(candidate), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    continue
                temp_path = candidate
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                if no_clobber:
                    os.link(str(candidate), str(path))
                    candidate.unlink()
                else:
                    os.replace(str(candidate), str(path))
                temp_path = None
                return
            raise OSError("could not allocate a unique temporary file")
        except Exception as exc:
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
            if isinstance(exc, RepositoryError):
                raise
            if isinstance(exc, FileExistsError):
                raise
            raise RepositoryError(f"atomic write failed for {path.name}: {exc}") from exc

    def _write_immutable_artifact(self, path: Path, data: bytes) -> None:
        """Check/create an immutable artifact, preserving byte idempotency."""

        if path.exists():
            try:
                existing = path.read_bytes()
            except OSError as exc:
                raise RepositoryError(f"could not read existing artifact: {exc}") from exc
            if existing != data:
                raise RepositoryError("artifact is immutable")
            return
        try:
            self._atomic_write(path, data, no_clobber=True)
        except FileExistsError:
            # A writer outside this repository's guard won the no-clobber
            # commit.  Compare bytes rather than replacing its artifact.
            try:
                existing = path.read_bytes()
            except OSError as exc:
                raise RepositoryError(f"could not read concurrently-created artifact: {exc}") from exc
            if existing != data:
                raise RepositoryError("artifact is immutable")

    def _read_json(self, path: Path) -> Any:
        try:
            text = path.read_text(encoding="utf-8")
            return json.loads(text)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RepositoryError(f"invalid JSON file {path.name}: {exc}") from exc

    @staticmethod
    def _parse_artifact_timestamp(value: Any, name: str, *, allow_none: bool = False) -> datetime | None:
        if value is None and allow_none:
            return None
        if not isinstance(value, str):
            raise RepositoryError(f"artifact {name} must be an ISO timestamp string")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise RepositoryError(f"artifact {name} is not a valid timestamp") from exc
        return SourceRatingRepository._validate_aware(parsed, f"artifact {name}")

    @staticmethod
    def _artifact_record_collection(value: Any, name: str) -> dict[str, RatingRecord]:
        if isinstance(value, Mapping):
            entries = list(value.items())
        elif isinstance(value, list):
            entries = [(None, item) for item in value]
        else:
            raise RepositoryError(f"artifact {name} must be a mapping or list")
        parsed: dict[str, RatingRecord] = {}
        for key, raw_record in entries:
            if not isinstance(raw_record, Mapping):
                raise RepositoryError(f"artifact {name} entries must be mappings")
            source_id = raw_record.get("source_id")
            if not isinstance(source_id, str) or not source_id:
                raise RepositoryError(f"artifact {name} record source_id is required")
            if key is not None and (not isinstance(key, str) or key != source_id):
                raise RepositoryError(f"artifact {name} key does not match source_id")
            if source_id in parsed:
                raise RepositoryError(f"artifact {name} contains duplicate source_id")
            try:
                parsed[source_id] = RatingRecord.from_mapping(raw_record)
            except Exception as exc:
                raise RepositoryError(f"invalid {name} record {source_id}: {exc}") from exc
        return parsed

    def _validate_artifact_mapping(self, raw: Any) -> None:
        if not isinstance(raw, Mapping):
            raise RepositoryError("snapshot artifact must be a mapping")
        missing = sorted(_ARTIFACT_FIELDS - set(raw))
        if missing:
            raise RepositoryError(f"snapshot artifact missing fields: {', '.join(missing)}")
        if not isinstance(raw["period"], str):
            raise RepositoryError("artifact period must be a string")
        period = self._validate_period(raw["period"])
        if not isinstance(raw["status"], str) or raw["status"] not in {"preliminary", "final"}:
            raise RepositoryError("artifact status must be preliminary or final")
        for name in ("generation", "methodology_version", "run_id"):
            if not isinstance(raw[name], str):
                raise RepositoryError(f"artifact {name} must be a string")
            self._validate_segment(raw[name], name)
        if not isinstance(raw["input_hash"], str):
            raise RepositoryError("artifact input_hash must be a string")
        self._validate_hash(raw["input_hash"], "input_hash")
        evaluated_at = self._parse_artifact_timestamp(raw["evaluated_at"], "evaluated_at")
        as_of = self._parse_artifact_timestamp(raw["as_of"], "as_of")
        if evaluated_at != as_of:
            raise RepositoryError("artifact as_of and evaluated_at must match")
        self._parse_artifact_timestamp(raw["published_at"], "published_at", allow_none=True)
        if not isinstance(raw["metadata"], Mapping):
            raise RepositoryError("artifact metadata must be a mapping")
        records = self._artifact_record_collection(raw["records"], "records")
        sources = self._artifact_record_collection(raw["sources"], "sources")
        if set(records) != set(sources):
            raise RepositoryError("artifact records and sources must contain the same source IDs")
        for source_id, record in records.items():
            source_mapping = sources[source_id].to_json_mapping()
            if record.to_json_mapping() != source_mapping:
                raise RepositoryError("artifact records and sources disagree")
            if record.period and record.period != period:
                raise RepositoryError("artifact record period does not match snapshot period")

    def _validate_snapshot(self, snapshot: RatingSnapshot, *, expected_status: str | None = None) -> None:
        if not isinstance(snapshot, RatingSnapshot):
            raise RepositoryError("snapshot must be a RatingSnapshot")
        self._validate_period(snapshot.period)
        self._validate_segment(snapshot.methodology_version, "methodology_version")
        self._validate_segment(snapshot.generation, "generation")
        self._validate_segment(snapshot.run_id, "run_id")
        if expected_status is not None and snapshot.status != expected_status:
            raise RepositoryError(f"snapshot status must be {expected_status!r}")
        if snapshot.status not in {"preliminary", "final"}:
            raise RepositoryError("snapshot status must be preliminary or final")
        self._validate_aware(snapshot.evaluated_at, "evaluated_at")
        if snapshot.published_at is not None:
            self._validate_aware(snapshot.published_at, "published_at")
        if not isinstance(snapshot.input_hash, str) or not snapshot.input_hash:
            raise RepositoryError("input_hash is required")
        self._validate_hash(snapshot.input_hash, "input_hash")
        for key, record in snapshot.records.items():
            if key != record.source_id:
                raise RepositoryError("snapshot record key does not match source_id")
        try:
            self._json_bytes(snapshot.to_json_mapping(), allow_extended=True)
        except RepositoryError:
            raise
        except Exception as exc:
            raise RepositoryError(f"invalid snapshot schema: {exc}") from exc

    def _snapshot_bytes(self, snapshot: RatingSnapshot, *, expected_status: str) -> bytes:
        self._validate_snapshot(snapshot, expected_status=expected_status)
        return self._json_bytes(snapshot.to_json_mapping(), allow_extended=True)

    # ------------------------------------------------------------------
    # Layout, profiles, and evidence
    # ------------------------------------------------------------------
    def ensure_layout(self) -> None:
        try:
            self._ensure_directory(self.root)
            for directory in (
                self.profiles_dir,
                self.evidence_dir,
                self.preliminary_dir,
                self.final_dir,
                self.state_run_dir,
                self.state_intervention_dir,
                self.locks_dir,
            ):
                self._ensure_directory(directory)
            self._resolve_within_root(self.evidence_path)
            if self.evidence_path.exists() and not self.evidence_path.is_file():
                raise RepositoryError("evidence.jsonl is not a file")
            if not self.evidence_path.exists():
                with self.evidence_path.open("xb"):
                    pass
        except RepositoryError:
            raise
        except OSError as exc:
            raise RepositoryError(f"could not create repository layout: {exc}") from exc

    def load_profiles(self) -> tuple[SourceProfile, ...]:
        if not self.profiles_dir.exists():
            return ()
        self._resolve_within_root(self.profiles_dir)
        if not self.profiles_dir.is_dir():
            raise RepositoryError("profiles is not a directory")
        profiles: list[SourceProfile] = []
        seen: set[str] = set()
        try:
            files = sorted((path for path in self.profiles_dir.iterdir() if path.is_file() and path.suffix.lower() == ".json"), key=lambda item: item.name)
        except OSError as exc:
            raise RepositoryError(f"could not list profiles: {exc}") from exc
        for path in files:
            path = self._resolve_within_root(path)
            raw = self._read_json(path)
            if isinstance(raw, Mapping):
                entries = (raw,)
            elif isinstance(raw, list):
                entries = tuple(raw)
            else:
                raise RepositoryError(f"profile file {path.name} must contain a mapping or list")
            for entry in entries:
                if not isinstance(entry, Mapping):
                    raise RepositoryError(f"profile entry in {path.name} must be a mapping")
                try:
                    profile = SourceProfile.from_mapping(entry)
                except Exception as exc:
                    raise RepositoryError(f"invalid profile in {path.name}: {exc}") from exc
                if profile.source_id in seen:
                    raise RepositoryError(f"duplicate source_id: {profile.source_id}")
                seen.add(profile.source_id)
                profiles.append(profile)
        return tuple(sorted(profiles, key=lambda item: item.source_id))

    @staticmethod
    def _explicit_period(value: Any) -> str | None:
        if value is None or str(value) == "":
            return None
        return str(value)

    def load_evidence(self, period: str) -> tuple[EvidenceRecord, ...]:
        period = self._validate_period(period)
        if not self.evidence_path.exists():
            return ()
        self._resolve_within_root(self.evidence_path)
        if not self.evidence_path.is_file():
            raise RepositoryError("evidence.jsonl is not a file")
        records: list[EvidenceRecord] = []
        try:
            lines = self.evidence_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            raise RepositoryError(f"could not read evidence.jsonl: {exc}") from exc
        for line_number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RepositoryError(f"invalid evidence JSON at line {line_number}: {exc}") from exc
            if not isinstance(raw, Mapping):
                raise RepositoryError(f"evidence line {line_number} must be a mapping")
            try:
                record = EvidenceRecord.from_mapping(raw)
            except Exception as exc:
                raise RepositoryError(f"invalid evidence at line {line_number}: {exc}") from exc
            explicit = self._explicit_period(raw.get("period")) if "period" in raw else None
            if explicit is not None:
                if _PERIOD_RE.fullmatch(explicit) is None:
                    raise RepositoryError(f"invalid explicit evidence period at line {line_number}")
                if explicit == period:
                    records.append(record)
                continue
            observed_at = record.observed_at
            if observed_at is None:
                continue
            local_period = observed_at.astimezone(_NEW_YORK).strftime("%Y-%m")
            if local_period == period:
                records.append(record)
        return tuple(records)

    def append_evidence(self, records: Iterable[EvidenceRecord]) -> None:
        self.ensure_layout()
        try:
            materialized = tuple(records)
        except TypeError as exc:
            raise RepositoryError("records must be iterable") from exc
        lines: list[bytes] = []
        for record in materialized:
            if not isinstance(record, EvidenceRecord):
                raise RepositoryError("records must contain EvidenceRecord values")
            if record.period:
                self._validate_period(record.period)
            lines.append(self._json_bytes(record.to_json_mapping(), allow_extended=True))
        if not lines:
            return
        try:
            with self.evidence_path.open("ab") as handle:
                for line in lines:
                    handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise RepositoryError(f"could not append evidence: {exc}") from exc

    # ------------------------------------------------------------------
    # Snapshots and manifests
    # ------------------------------------------------------------------
    def _artifact_path(self, directory: Path, period: str, methodology: str, suffix: str) -> Path:
        filename = f"{period}-{methodology}-{suffix}.json"
        return self._resolve_within_root(directory / filename)

    def write_preliminary(self, snapshot: RatingSnapshot) -> Path:
        self.ensure_layout()
        data = self._snapshot_bytes(snapshot, expected_status="preliminary")
        path = self._artifact_path(self.preliminary_dir, snapshot.period, snapshot.methodology_version, snapshot.run_id)
        with self._period_guard(snapshot.period):
            self._write_immutable_artifact(path, data)
        return path

    def read_preliminary(self, period: str, run_id: str | None = None) -> RatingSnapshot:
        period = self._validate_period(period)
        if run_id is not None:
            run_id = self._validate_segment(run_id, "run_id")
        if not self.preliminary_dir.exists():
            raise RepositoryError("preliminary artifact not found")
        candidates: list[Path] = []
        for path in sorted(self.preliminary_dir.iterdir(), key=lambda item: item.name):
            if not path.is_file() or path.suffix.lower() != ".json" or not path.name.startswith(f"{period}-"):
                continue
            if run_id is not None and not path.name.endswith(f"-{run_id}.json"):
                continue
            candidates.append(path)
        if not candidates:
            raise RepositoryError("preliminary artifact not found")
        if len(candidates) > 1:
            raise RepositoryError("preliminary artifact is ambiguous; provide run_id")
        snapshot = self.read_snapshot(candidates[0])
        if snapshot.status != "preliminary" or snapshot.period != period:
            raise RepositoryError("preliminary artifact schema does not match requested period")
        if run_id is not None and snapshot.run_id != run_id:
            raise RepositoryError("preliminary artifact run_id does not match")
        return snapshot

    @staticmethod
    def _manifest_mapping(manifest: Manifest) -> dict[str, Any]:
        return {
            "artifact_hash": manifest.artifact_hash,
            "artifact_path": manifest.artifact_path.as_posix(),
            "generation": manifest.generation,
            "methodology_version": manifest.methodology_version,
            "period": manifest.period,
            "published_at": manifest.published_at.isoformat(),
        }

    def _manifest_from_mapping(self, raw: Any) -> Manifest:
        if not isinstance(raw, Mapping):
            raise RepositoryError("manifest must be a mapping")
        required = ("period", "methodology_version", "generation", "artifact_path", "artifact_hash", "published_at")
        missing = [key for key in required if key not in raw]
        if missing:
            raise RepositoryError(f"manifest missing fields: {', '.join(missing)}")
        period = self._validate_period(raw["period"])
        methodology = self._validate_segment(raw["methodology_version"], "methodology_version")
        generation = self._validate_segment(raw["generation"], "generation")
        artifact_hash = self._validate_hash(raw["artifact_hash"], "artifact_hash")
        artifact_path_raw = raw["artifact_path"]
        if not isinstance(artifact_path_raw, str):
            raise RepositoryError("manifest artifact_path must be a string")
        artifact_path = Path(artifact_path_raw)
        self._resolve_within_root(artifact_path, relative_only=True)
        published_raw = raw["published_at"]
        try:
            published_at = datetime.fromisoformat(str(published_raw).replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise RepositoryError("manifest published_at is invalid") from exc
        self._validate_aware(published_at, "manifest published_at")
        return Manifest(period, methodology, generation, artifact_path, artifact_hash, published_at)

    def publish_final(self, snapshot: RatingSnapshot) -> Manifest:
        self.ensure_layout()
        data = self._snapshot_bytes(snapshot, expected_status="final")
        with self._publication_guard():
            # Read latest only while holding the publication guard so two
            # periods cannot race a regression decision.
            current = self.read_latest_manifest()
            if current is not None and snapshot.period < current.period:
                raise RepositoryError("cannot publish an older period")
            path = self._artifact_path(self.final_dir, snapshot.period, snapshot.methodology_version, snapshot.generation)
            relative_path = path.relative_to(self.root)
            artifact_hash = self._content_hash(data)
            with self._period_guard(snapshot.period):
                self._write_immutable_artifact(path, data)
                # Validate the committed bytes before allowing latest.json to
                # move.  This also catches externally tampered artifacts.
                committed = self.read_snapshot(path)
                if (
                    committed.status != "final"
                    or committed.period != snapshot.period
                    or committed.methodology_version != snapshot.methodology_version
                    or committed.generation != snapshot.generation
                ):
                    raise RepositoryError("final artifact metadata does not match publication")
                if self._content_hash(path.read_bytes()) != artifact_hash:
                    raise RepositoryError("final artifact hash mismatch before publication")
            published_at = snapshot.published_at or snapshot.evaluated_at
            self._validate_aware(published_at, "published_at")
            manifest = Manifest(snapshot.period, snapshot.methodology_version, snapshot.generation, relative_path, artifact_hash, published_at)
            if current is not None and current == manifest:
                return current
            latest_data = self._json_bytes(self._manifest_mapping(manifest), allow_extended=False)
            self._atomic_write(self.latest_path, latest_data)
            return manifest

    def read_latest_manifest(self) -> Manifest | None:
        self._resolve_within_root(self.latest_path)
        if not self.latest_path.exists():
            return None
        if not self.latest_path.is_file():
            raise RepositoryError("latest.json is not a file")
        raw = self._read_json(self.latest_path)
        manifest = self._manifest_from_mapping(raw)
        artifact = self._resolve_within_root(manifest.artifact_path, relative_only=True)
        if not artifact.is_file():
            raise RepositoryError("manifest artifact path does not exist")
        try:
            artifact_bytes = artifact.read_bytes()
        except OSError as exc:
            raise RepositoryError(f"could not read manifest artifact: {exc}") from exc
        if self._content_hash(artifact_bytes) != manifest.artifact_hash:
            raise RepositoryError("manifest artifact hash mismatch")
        snapshot = self.read_snapshot(artifact)
        if snapshot.status != "final":
            raise RepositoryError("manifest artifact status is not final")
        if (
            snapshot.period != manifest.period
            or snapshot.methodology_version != manifest.methodology_version
            or snapshot.generation != manifest.generation
        ):
            raise RepositoryError("manifest does not match artifact metadata")
        return manifest

    def read_snapshot(self, path: Path) -> RatingSnapshot:
        artifact = self._resolve_within_root(Path(path))
        if not artifact.is_file():
            raise RepositoryError("snapshot path does not exist")
        raw = self._read_json(artifact)
        self._validate_artifact_mapping(raw)
        try:
            snapshot = RatingSnapshot.from_mapping(raw)
        except Exception as exc:
            raise RepositoryError(f"invalid snapshot artifact: {exc}") from exc
        self._validate_snapshot(snapshot)
        return snapshot

    # ------------------------------------------------------------------
    # Run state
    # ------------------------------------------------------------------
    def write_run_state(self, period: str, state: Mapping[str, Any]) -> None:
        self.ensure_layout()
        period = self._validate_period(period)
        if not isinstance(state, Mapping):
            raise RepositoryError("run state must be a mapping")
        data = self._json_bytes(state, allow_extended=False)
        self._atomic_write(self.state_run_dir / f"{period}.json", data)

    def read_run_state(self, period: str) -> Mapping[str, Any] | None:
        period = self._validate_period(period)
        path = self.state_run_dir / f"{period}.json"
        self._resolve_within_root(path)
        if not path.exists():
            return None
        raw = self._read_json(path)
        if not isinstance(raw, Mapping):
            raise RepositoryError("run state must be a mapping")
        try:
            self._json_bytes(raw, allow_extended=False)
        except RepositoryError:
            raise RepositoryError("run state contains non-JSON values")
        return dict(raw)

    def write_intervention_state(self, period: str, state: Mapping[str, Any]) -> None:
        """Atomically persist one period's intervention state."""

        self.ensure_layout()
        period = self._validate_period(period)
        if not isinstance(state, Mapping):
            raise RepositoryError("intervention state must be a mapping")
        data = self._json_bytes(state, allow_extended=False)
        self._atomic_write(self.state_intervention_dir / f"{period}.json", data)

    def read_intervention_state(self, period: str) -> Mapping[str, Any] | None:
        """Read and strictly validate one period's intervention state."""

        period = self._validate_period(period)
        path = self.state_intervention_dir / f"{period}.json"
        self._resolve_within_root(path)
        if not path.exists():
            return None
        raw = self._read_json(path)
        if not isinstance(raw, Mapping):
            raise RepositoryError("intervention state must be a mapping")
        try:
            self._json_bytes(raw, allow_extended=False)
        except RepositoryError:
            raise RepositoryError("intervention state contains non-JSON values")
        return dict(raw)

    # ------------------------------------------------------------------
    # Cross-process period leases
    # ------------------------------------------------------------------
    def _lock_path(self, period: str) -> Path:
        return self._resolve_within_root(self.locks_dir / f"{period}.lock")

    def _lease_payload(self, period: str, owner: str, token: str, acquired: datetime, expires: datetime) -> bytes:
        return self._json_bytes(
            {
                "acquired": acquired.isoformat(),
                "expires": expires.isoformat(),
                "expires_at": expires.isoformat(),
                "owner": owner,
                "period": period,
                "token": token,
            },
            allow_extended=False,
        )

    def _write_exclusive(self, path: Path, data: bytes) -> None:
        fd: int | None = None
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                fd = None
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except FileExistsError:
            raise
        except OSError as exc:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
            raise RepositoryError(f"could not create lease lock: {exc}") from exc

    def _read_lock(self, path: Path) -> tuple[dict[str, Any], bytes]:
        try:
            data = path.read_bytes()
            raw = json.loads(data.decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RepositoryError("invalid period lease lock") from exc
        if not isinstance(raw, Mapping):
            raise RepositoryError("period lease lock must be a mapping")
        return dict(raw), data

    def _lock_expiry(self, raw: Mapping[str, Any]) -> datetime:
        value = raw.get("expires_at", raw.get("expires"))
        try:
            expires = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise RepositoryError("period lease expiry is invalid") from exc
        return self._validate_aware(expires, "period lease expiry")

    def acquire_period_lease(self, period: str, owner: str, *, ttl_seconds: int) -> PeriodLease:
        self.ensure_layout()
        period = self._validate_period(period)
        owner = str(owner)
        if not owner or "\n" in owner or "\r" in owner:
            raise RepositoryError("owner must be a non-empty single-line string")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds <= 0:
            raise RepositoryError("ttl_seconds must be a positive integer")
        lock_path = self._lock_path(period)
        with self._period_guard(period):
            # The expiry is intentionally re-read under the OS advisory guard.
            # Only a stale lock is unlinked; creation remains O_EXCL.
            for _ in range(2):
                if lock_path.exists():
                    raw, _ = self._read_lock(lock_path)
                    now = self._validate_aware(self._now(), "current time")
                    if self._lock_expiry(raw) > now:
                        raise RepositoryError("period lease is active")
                    try:
                        lock_path.unlink()
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        raise RepositoryError(f"could not remove stale lease lock: {exc}") from exc
                now = self._validate_aware(self._now(), "current time")
                expires = now + timedelta(seconds=ttl_seconds)
                token = secrets.token_hex(16)
                payload = self._lease_payload(period, owner, token, now, expires)
                try:
                    self._write_exclusive(lock_path, payload)
                except FileExistsError:
                    # A non-cooperating writer won the O_EXCL race; re-read
                    # under the same guard rather than replacing its lock.
                    continue
                return PeriodLease(period, owner, token, expires, self)
        raise RepositoryError("period lease changed during acquisition")

    def _release_period_lease(self, lease: PeriodLease) -> None:
        path = self._lock_path(lease.period)
        with self._period_guard(lease.period):
            if not path.exists():
                return
            raw, _ = self._read_lock(path)
            if str(raw.get("token", "")) != lease.token:
                raise RepositoryError("lease token does not match")
            try:
                path.unlink()
            except FileNotFoundError:
                return
            except OSError as exc:
                raise RepositoryError(f"could not release period lease: {exc}") from exc


__all__ = ["Manifest", "PeriodLease", "RepositoryError", "SourceRatingRepository"]
