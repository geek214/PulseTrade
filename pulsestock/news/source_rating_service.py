"""Process-local access to immutable, published source-rating snapshots.

The repository owns all persistence and validation.  This module only keeps a
single final :class:`~pulsestock.news.source_rating_models.RatingSnapshot`
reference in memory and swaps it atomically after a complete artifact has
been read and its publication token has been checked again.
"""

from __future__ import annotations

from collections.abc import Iterable
import os
import threading
import time
from typing import Any, Callable, Protocol

from .source_rating_models import RatingRecord, RatingSnapshot


_NOT_AVAILABLE_MESSAGE = "source rating snapshot is not available"
_LOAD_ERROR_MESSAGE = "could not load final source rating snapshot"
_PUBLICATION_CHANGED_MESSAGE = "source rating manifest changed during load"


class RatingNotAvailableError(RuntimeError):
    """Raised when no published final source-rating snapshot is available."""


class RatingRegistryError(RuntimeError):
    """Raised when a published snapshot cannot be loaded safely."""


class _ManifestRepository(Protocol):
    def read_latest_manifest(self) -> Any:
        ...

    def read_snapshot(self, path: Any) -> RatingSnapshot:
        ...


class SourceRatingRegistry:
    """Hold and atomically reload one immutable final rating snapshot."""

    _MAX_LOAD_ATTEMPTS = 2

    def __init__(
        self,
        repository: _ManifestRepository,
        *,
        reload_ttl_seconds: int = 30,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(reload_ttl_seconds, bool) or reload_ttl_seconds <= 0:
            raise ValueError("reload_ttl_seconds must be positive")
        self._repository = repository
        self._reload_ttl_seconds = reload_ttl_seconds
        self._monotonic_clock = monotonic_clock
        self._swap_lock = threading.RLock()
        self._snapshot: RatingSnapshot | None = None
        self._token: tuple[str, str, str, str, str] | None = None
        self._last_check: float | None = None

    def snapshot(self) -> RatingSnapshot:
        """Return the current final snapshot, loading it once on first use."""

        with self._swap_lock:
            current = self._snapshot
        if current is not None:
            return current

        self.reload_if_changed(force=True)
        with self._swap_lock:
            current = self._snapshot
        if current is None:
            raise RatingNotAvailableError(_NOT_AVAILABLE_MESSAGE)
        return current

    def reload_if_changed(self, *, force: bool = False) -> bool:
        """Reload the published final artifact when its manifest token changes.

        Disk reads and snapshot validation happen outside ``_swap_lock``.  The
        lock is held only while checking the current token and swapping the
        already validated immutable object.
        """

        now = self._monotonic_clock()
        with self._swap_lock:
            last_check = self._last_check
            if not force and last_check is not None:
                # A backwards monotonic-clock adjustment must not suppress
                # checks forever; only non-negative elapsed time participates
                # in the TTL decision.
                if now >= last_check and now - last_check < self._reload_ttl_seconds:
                    return False
            previous_token = self._token

        manifest = self._read_latest_manifest()
        if manifest is None:
            with self._swap_lock:
                self._last_check = now
            # A missing publication never invalidates a snapshot already in
            # use.  With no snapshot, snapshot() turns this into the stable
            # RatingNotAvailableError above.
            return False

        initial_token = self._manifest_token(manifest)
        with self._swap_lock:
            current_token = self._token
            current_snapshot = self._snapshot
            # Another reload may have completed while the manifest was read.
            # An equal token is already current and needs no second artifact
            # read.  If there was no prior token, the load below remains
            # necessary.
            if current_snapshot is not None and current_token == initial_token:
                self._last_check = now
                return False

        loaded_snapshot, loaded_token = self._load_consistent_snapshot(manifest, initial_token)

        with self._swap_lock:
            # Do not let an older, slower reader overwrite a snapshot another
            # thread installed while this artifact was being loaded.
            if self._token != previous_token:
                self._last_check = now
                if self._token == loaded_token:
                    return False
                return False
            self._snapshot = loaded_snapshot
            self._token = loaded_token
            self._last_check = now
            return True

    # ------------------------------------------------------------------
    # Manifest/artifact loading helpers
    # ------------------------------------------------------------------
    def _read_latest_manifest(self) -> Any:
        try:
            return self._repository.read_latest_manifest()
        except Exception as exc:
            raise RatingRegistryError(_LOAD_ERROR_MESSAGE) from exc

    @staticmethod
    def _manifest_token(manifest: Any) -> tuple[str, str, str, str, str]:
        try:
            path = os.fspath(manifest.artifact_path)
            if isinstance(path, bytes):
                path = os.fsdecode(path)
            return (
                str(manifest.period),
                str(manifest.methodology_version),
                str(manifest.generation),
                str(manifest.artifact_hash),
                str(path),
            )
        except Exception as exc:
            raise RatingRegistryError(_LOAD_ERROR_MESSAGE) from exc

    @staticmethod
    def _validate_manifest_status(manifest: Any) -> None:
        # SourceRatingRepository.Manifest has no status field because a
        # manifest can only point at a validated final artifact.  Test doubles
        # or alternate repositories may expose one; reject a non-final value.
        status = getattr(manifest, "status", "final")
        if status != "final":
            raise ValueError("manifest status must be final")

    @staticmethod
    def _validate_snapshot(snapshot: Any, manifest: Any) -> RatingSnapshot:
        if not isinstance(snapshot, RatingSnapshot):
            raise TypeError("repository returned a non-RatingSnapshot artifact")
        if snapshot.status != "final":
            raise ValueError("snapshot status must be final")
        for field_name in ("period", "methodology_version", "generation"):
            if str(getattr(snapshot, field_name)) != str(getattr(manifest, field_name)):
                raise ValueError(f"snapshot {field_name} does not match manifest")
        return snapshot

    def _load_consistent_snapshot(
        self,
        manifest: Any,
        initial_token: tuple[str, str, str, str, str],
    ) -> tuple[RatingSnapshot, tuple[str, str, str, str, str]]:
        current_manifest = manifest
        current_token = initial_token
        for attempt in range(self._MAX_LOAD_ATTEMPTS):
            if current_manifest is None:
                # The publication disappeared between the first and second
                # read.  Re-read once as part of the bounded complete retry.
                current_manifest = self._read_latest_manifest()
                if current_manifest is None:
                    cause = RuntimeError(_PUBLICATION_CHANGED_MESSAGE)
                    raise RatingRegistryError(_PUBLICATION_CHANGED_MESSAGE) from cause
                try:
                    current_token = self._manifest_token(current_manifest)
                except RatingRegistryError:
                    raise

            try:
                self._validate_manifest_status(current_manifest)
                loaded = self._repository.read_snapshot(current_manifest.artifact_path)
                loaded = self._validate_snapshot(loaded, current_manifest)
            except Exception as exc:
                raise RatingRegistryError(_LOAD_ERROR_MESSAGE) from exc

            after_manifest = self._read_latest_manifest()
            if after_manifest is None:
                if attempt + 1 >= self._MAX_LOAD_ATTEMPTS:
                    cause = RuntimeError(_PUBLICATION_CHANGED_MESSAGE)
                    raise RatingRegistryError(_PUBLICATION_CHANGED_MESSAGE) from cause
                current_manifest = None
                continue

            try:
                self._validate_manifest_status(after_manifest)
                after_token = self._manifest_token(after_manifest)
            except Exception as exc:
                if isinstance(exc, RatingRegistryError):
                    raise
                raise RatingRegistryError(_LOAD_ERROR_MESSAGE) from exc
            if after_token != current_token:
                if attempt + 1 >= self._MAX_LOAD_ATTEMPTS:
                    cause = RuntimeError(_PUBLICATION_CHANGED_MESSAGE)
                    raise RatingRegistryError(_PUBLICATION_CHANGED_MESSAGE) from cause
                current_manifest = after_manifest
                current_token = after_token
                continue
            return loaded, after_token

        # The loop always returns or raises; retain a defensive stable error if
        # a future change modifies the attempt bound.
        cause = RuntimeError(_PUBLICATION_CHANGED_MESSAGE)
        raise RatingRegistryError(_PUBLICATION_CHANGED_MESSAGE) from cause


class SourceRatingService:
    """Read records from one fixed final snapshot per service operation."""

    def __init__(self, registry: SourceRatingRegistry) -> None:
        self._registry = registry

    @staticmethod
    def _validate_snapshot(snapshot: RatingSnapshot) -> RatingSnapshot:
        if not isinstance(snapshot, RatingSnapshot):
            raise TypeError("snapshot must be a RatingSnapshot")
        if snapshot.status != "final":
            raise ValueError("snapshot must have final status")
        return snapshot

    def get(self, source_id: str, *, snapshot: RatingSnapshot | None = None) -> RatingRecord | None:
        selected = self._registry.snapshot() if snapshot is None else self._validate_snapshot(snapshot)
        return selected.records.get(source_id)

    def get_many(
        self,
        source_ids: Iterable[str],
        *,
        snapshot: RatingSnapshot | None = None,
    ) -> list[RatingRecord]:
        materialized_ids = list(source_ids)
        selected = self._registry.snapshot() if snapshot is None else self._validate_snapshot(snapshot)
        return [record for source_id in materialized_ids if (record := selected.records.get(source_id)) is not None]


__all__ = [
    "RatingNotAvailableError",
    "RatingRegistryError",
    "SourceRatingRegistry",
    "SourceRatingService",
]
