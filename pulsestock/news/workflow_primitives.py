"""Dependency-free canonicalization and no-clobber workflow primitives."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import fields, is_dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, unquote_to_bytes, urlsplit, urlunsplit


class NoClobberRenameError(FileExistsError):
    """A competing publisher already owns the requested final path."""

    def __init__(self, source: Path, destination: Path) -> None:
        self.source = source
        self.destination = destination
        super().__init__(f"destination already exists: {destination}")


def format_utc_z(value: datetime, *, context: str = "datetime") -> str:
    """Return one unambiguous UTC timestamp using the strict ``Z`` suffix."""

    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{context} must be timezone-aware")
    utc_value = value.astimezone(timezone.utc)
    timespec = "microseconds" if utc_value.microsecond else "seconds"
    return utc_value.isoformat(timespec=timespec).removesuffix("+00:00") + "Z"


def _canonical_relative_path(value: Path) -> str:
    if value.is_absolute() or value.anchor or value.drive:
        raise ValueError(f"path must be relative: {value}")
    if not value.parts or any(part in {"", ".", ".."} for part in value.parts):
        raise ValueError(f"path must be a validated POSIX-relative path: {value}")
    return value.as_posix()


def _canonical_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _canonical_value(value.value)
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _canonical_value(getattr(value, field.name))
            for field in fields(value)
        }
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("canonical JSON mappings require string keys")
        return {key: _canonical_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        raise TypeError("set/frozenset values must be owner-sorted into a tuple or list")
    if isinstance(value, datetime):
        return format_utc_z(value)
    if isinstance(value, Path):
        return _canonical_relative_path(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Decimal values must be finite")
        return format(value, "f")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("float values must be finite")
        return value
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    raise TypeError(f"unsupported canonical JSON value: {type(value).__name__}")


def canonical_json_bytes(value: Any) -> bytes:
    """Encode a strict value as sorted, compact, newline-free UTF-8 JSON."""

    return json.dumps(
        _canonical_value(value),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def canonical_sha256(value: Any) -> str:
    """Return the lowercase SHA-256 of :func:`canonical_json_bytes`."""

    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def file_sha256(path: str | Path) -> str:
    """Hash exact file bytes without loading the entire artifact into memory."""

    source = Path(path)
    if not source.is_file():
        raise ValueError(f"path must be a file: {source}")
    digest = hashlib.sha256()
    with source.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_exact_keys(
    value: Mapping[str, Any],
    expected_keys: Collection[str],
    *,
    context: str = "mapping",
) -> None:
    """Reject a mapping unless its key set is exactly the declared schema."""

    if not isinstance(value, Mapping):
        raise TypeError(f"{context} must be a mapping")
    if any(not isinstance(key, str) for key in value):
        raise TypeError(f"{context} keys must be strings")
    expected = set(expected_keys)
    if any(not isinstance(key, str) for key in expected):
        raise TypeError("expected keys must be strings")
    actual = set(value)
    missing = sorted(expected - actual)
    unexpected = sorted(actual - expected)
    if missing or unexpected:
        raise ValueError(
            f"{context} keys must match exactly; missing={missing}; unexpected={unexpected}"
        )


def _remove_dot_segments(path: str) -> str:
    """Apply RFC 3986 section 5.2.4 without changing path case."""

    pending = path
    output = ""
    while pending:
        if pending.startswith("../"):
            pending = pending[3:]
        elif pending.startswith("./"):
            pending = pending[2:]
        elif pending.startswith("/./"):
            pending = "/" + pending[3:]
        elif pending == "/.":
            pending = "/"
        elif pending.startswith("/../"):
            pending = "/" + pending[4:]
            output = output.rsplit("/", 1)[0]
        elif pending == "/..":
            pending = "/"
            output = output.rsplit("/", 1)[0]
        elif pending in {".", ".."}:
            pending = ""
        else:
            start = 1 if pending.startswith("/") else 0
            slash = pending.find("/", start)
            if slash < 0:
                output += pending
                pending = ""
            else:
                output += pending[:slash]
                pending = pending[slash:]
    return output


def _canonicalize_query(query: str) -> str:
    if not query:
        return ""
    pairs: list[tuple[bytes, bytes]] = []
    for field in query.split("&"):
        raw_key, separator, raw_value = field.partition("=")
        key = unquote_to_bytes(raw_key.replace("+", " "))
        value = unquote_to_bytes(raw_value.replace("+", " ")) if separator else b""
        pairs.append((key, value))
    pairs.sort(key=lambda pair: (pair[0], pair[1]))
    return "&".join(
        f"{quote_plus(key, safe='')}={quote_plus(item, safe='')}"
        for key, item in pairs
    )


def canonicalize_article_url(value: str) -> str:
    """Canonicalize an HTTP(S) article URL without dropping query evidence."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError("article URL is required")
    parsed = urlsplit(value.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError("article URL scheme must be http or https")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("article URL must not contain credentials")
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("article URL host is required")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("article URL port is invalid") from exc

    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        try:
            canonical_host = hostname.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError("article URL host is invalid") from exc
    else:
        canonical_host = address.compressed.lower()
        if address.version == 6:
            canonical_host = f"[{canonical_host}]"

    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = canonical_host if port is None or default_port else f"{canonical_host}:{port}"
    canonical_query = _canonicalize_query(parsed.query)
    return urlunsplit((scheme, netloc, _remove_dot_segments(parsed.path), canonical_query, ""))


def _path_lexists(path: Path) -> bool:
    return os.path.lexists(os.fspath(path))


def _rename_without_overwrite(source: Path, destination: Path) -> Path:
    if _path_lexists(destination):
        raise NoClobberRenameError(source, destination)
    try:
        # On supported Windows runtimes, os.rename is atomic and refuses an
        # existing destination. The post-error check turns the race loser into
        # the stable typed conflict used by every workflow publisher.
        os.rename(source, destination)
    except OSError as exc:
        if _path_lexists(destination):
            raise NoClobberRenameError(source, destination) from exc
        raise
    return destination


def rename_file_without_overwrite(source: str | Path, destination: str | Path) -> Path:
    """Atomically publish one staging file without replacing a winner."""

    source_path = Path(source)
    destination_path = Path(destination)
    if not source_path.is_file() or source_path.is_symlink():
        raise ValueError(f"source must be a regular file: {source_path}")
    return _rename_without_overwrite(source_path, destination_path)


def rename_directory_without_overwrite(source: str | Path, destination: str | Path) -> Path:
    """Atomically publish one staging directory without replacing a winner."""

    source_path = Path(source)
    destination_path = Path(destination)
    if not source_path.is_dir() or source_path.is_symlink():
        raise ValueError(f"source must be a directory: {source_path}")
    return _rename_without_overwrite(source_path, destination_path)


__all__ = [
    "NoClobberRenameError",
    "canonical_json_bytes",
    "canonical_sha256",
    "canonicalize_article_url",
    "file_sha256",
    "format_utc_z",
    "rename_directory_without_overwrite",
    "rename_file_without_overwrite",
    "validate_exact_keys",
]
