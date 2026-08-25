"""Materialize and atomically publish the point-in-time bilingual stock catalog."""

from __future__ import annotations

from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Iterable
import unicodedata
from urllib.parse import urlparse

import pandas as pd
import requests
import yaml

from pulsestock.bilingual_names import (
    OUTPUT_COLUMNS,
    TRANSLATION_URL,
    WIKIDATA_SPARQL_URL,
    fetch_candidate_translation_attempt,
    fetch_wikidata_labels,
    normalise_candidate_translation,
    normalise_wikidata_labels,
    resolve_bilingual_names,
)
from pulsestock.stock_catalog import (
    build_stock_catalog_artifacts,
    write_stock_catalog_artifacts,
)


EXPECTED_STOCK_COUNT = 3_394
_CJK_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_STATUS_CONFIDENCE = {
    "binance_official": 1.0,
    "public_verified": 0.90,
    "candidate_translation": 0.55,
}
_BINANCE_SNAPSHOT = Path(
    "data/binance/stocks/raw/exchange_info/20260816T095142Z.json.gz"
)
_NASDAQ_SNAPSHOT = Path(
    "data/nasdaq/stocks/raw/screener/20260816T095142Z.json.gz"
)
_SEC_SNAPSHOT = Path(
    "data/research/public/sec/ticker_map/history/2026-07-27.json.gz"
)
_SEC_URI = "https://www.sec.gov/files/company_tickers.json"
_SEC_OBSERVED_AT_UTC = "2026-07-27T00:00:00+00:00"
_CANONICAL_RELEASE_FILES = {
    "stock_pool": "binance_us_stock_pool.parquet",
    "stock_tags": "binance_us_stock_tags.parquet",
    "stock_nodes": "binance_us_stock_nodes.parquet",
    "stock_tag_edges": "binance_us_stock_tag_edges.parquet",
    "ontology_nodes": "tag_ontology_nodes.parquet",
    "ontology_edges": "tag_ontology_edges.parquet",
    "exclusions": "binance_us_stock_exclusions.parquet",
    "review_queue": "binance_us_stock_review_queue.parquet",
}
_RELEASE_PATH_KEYS = {
    "stock_pool": "stock_pool_parquet",
    "stock_tags": "stock_tags_parquet",
    "stock_nodes": "stock_nodes_parquet",
    "stock_tag_edges": "stock_tag_edges_parquet",
    "ontology_nodes": "tag_ontology_nodes_parquet",
    "ontology_edges": "tag_ontology_edges_parquet",
    "exclusions": "exclusions_parquet",
    "review_queue": "review_queue_parquet",
}
_RELEASE_PROTOCOL_VERSION = 2


def _text(value: object) -> str:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    return str(value).strip()


def _is_provenance_uri(value: object) -> bool:
    parsed = urlparse(_text(value))
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _is_explicit_utc(value: object) -> bool:
    text = _text(value)
    if not text:
        return False
    try:
        timestamp = pd.Timestamp(text)
    except (TypeError, ValueError):
        return False
    return timestamp.tzinfo is not None and timestamp.utcoffset().total_seconds() == 0


def validate_complete_bilingual_names(
    bilingual_names: pd.DataFrame,
    expected_symbols: Iterable[str],
) -> None:
    """Fail closed unless every expected stock has a fully sourced Chinese name."""
    expected = {_text(symbol).upper() for symbol in expected_symbols if _text(symbol)}
    missing_columns = [column for column in OUTPUT_COLUMNS if column not in bilingual_names]
    problems: list[str] = []
    if missing_columns:
        problems.append(f"missing columns {missing_columns}")
    else:
        names = bilingual_names.copy()
        names["Symbol"] = names["Symbol"].map(_text).str.upper()
        actual = set(names["Symbol"])
        duplicates = sorted(names.loc[names["Symbol"].duplicated(False), "Symbol"].unique())
        if duplicates:
            problems.append(f"duplicate symbols {duplicates[:10]}")
        if actual != expected or len(names) != len(expected):
            problems.append(
                f"symbol coverage expected={len(expected)} actual={len(actual)} "
                f"missing={sorted(expected - actual)[:10]} extra={sorted(actual - expected)[:10]}"
            )
        invalid_rows: list[str] = []
        for row in names.to_dict("records"):
            status = _text(row.get("NameCNStatus"))
            try:
                confidence = float(row.get("NameCNConfidence"))
            except (TypeError, ValueError):
                confidence = -1.0
            if (
                not _text(row.get("NameEN"))
                or not _CJK_PATTERN.search(_text(row.get("NameCN")))
                or status not in _STATUS_CONFIDENCE
                or not _is_provenance_uri(row.get("NameCNSourceUri"))
                or confidence != _STATUS_CONFIDENCE.get(status)
                or not _is_explicit_utc(row.get("NameCNObservedAtUtc"))
            ):
                invalid_rows.append(_text(row.get("Symbol")) or "<blank>")
        if invalid_rows:
            problems.append(f"invalid rows {invalid_rows[:10]} (count={len(invalid_rows)})")
    if problems:
        raise ValueError("incomplete bilingual name materialization: " + "; ".join(problems))


def _atomic_write_parquet(destination: Path, frame: pd.DataFrame) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    handle.close()
    try:
        frame.to_parquet(temporary, index=False)
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _archive_json_gzip(destination: Path, payload: object) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        with gzip.open(destination, "rt", encoding="utf-8") as handle:
            if json.load(handle) != payload:
                raise ValueError(f"immutable raw snapshot collision: {destination}")
        return
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    handle.close()
    try:
        with gzip.open(temporary, "wt", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _archive_timestamp(observed_at: datetime | pd.Timestamp) -> str:
    timestamp = pd.Timestamp(observed_at)
    if timestamp.tzinfo is None:
        raise ValueError("observed_at must be timezone-aware")
    utc = timestamp.tz_convert("UTC")
    format_string = "%Y%m%dT%H%M%S%fZ" if utc.microsecond else "%Y%m%dT%H%M%SZ"
    return utc.strftime(format_string)


def _timestamp_from_archive_name(path: Path) -> datetime:
    key = path.name.removesuffix(".json.gz").split("-", 1)[0]
    format_string = "%Y%m%dT%H%M%S%fZ" if len(key) > 16 else "%Y%m%dT%H%M%SZ"
    return datetime.strptime(key, format_string).replace(tzinfo=timezone.utc)


def _timestamp_from_index_name(path: Path) -> datetime:
    key = path.stem
    format_string = "%Y%m%dT%H%M%S%fZ" if len(key) > 16 else "%Y%m%dT%H%M%SZ"
    return datetime.strptime(key, format_string).replace(tzinfo=timezone.utc)


class _RawResponseArchive:
    """Persist every exact request/JSON-response envelope before normalization."""

    def __init__(self, cache_directory: Path, timestamp: str) -> None:
        self.cache_directory = cache_directory
        self.timestamp = timestamp
        self.entries: list[dict[str, Any]] = []
        self.index_path = cache_directory / "raw/index" / f"{timestamp}.json"

    def __call__(self, envelope: dict[str, Any]) -> None:
        request = envelope.get("request", {})
        response = envelope.get("response", {})
        url = _text(request.get("url"))
        source = (
            "wikidata"
            if url == WIKIDATA_SPARQL_URL
            else "translation"
            if url == TRANSLATION_URL
            else "unknown"
        )
        canonical = json.dumps(
            envelope,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        content_hash = hashlib.sha256(canonical).hexdigest()
        relative_path = Path("raw/http") / (
            f"{self.timestamp}-{len(self.entries) + 1:04d}-{content_hash}.json.gz"
        )
        raw_path = self.cache_directory / relative_path
        _archive_json_gzip(raw_path, envelope)
        self.entries.append(
            {
                "source": source,
                "request_url": url,
                "request_params": request.get("params", {}),
                "http_status": response.get("status_code"),
                "json_parsed": response.get("json_parsed") is True,
                "raw_path": relative_path.as_posix(),
                "sha256": _file_sha256(raw_path),
            }
        )
        _atomic_write_json(self.index_path, {"entries": self.entries})


def _load_indexed_raw_envelopes(
    cache_directory: Path,
) -> list[tuple[dict[str, Any], dict[str, Any], datetime]]:
    indexed: list[tuple[dict[str, Any], dict[str, Any], datetime]] = []
    for index_path in sorted((cache_directory / "raw/index").glob("*.json")):
        index = json.loads(index_path.read_text(encoding="utf-8"))
        entries = index.get("entries", []) if isinstance(index, dict) else []
        if not isinstance(entries, list):
            continue
        observed_at = _timestamp_from_index_name(index_path)
        for entry in entries:
            if not isinstance(entry, dict) or not _text(entry.get("raw_path")):
                continue
            raw_path = (cache_directory / _text(entry["raw_path"])).resolve()
            try:
                raw_path.relative_to(cache_directory.resolve())
            except ValueError as exc:
                raise ValueError(f"raw archive path escapes cache: {raw_path}") from exc
            expected_hash = _text(entry.get("sha256"))
            if not raw_path.is_file() or _file_sha256(raw_path) != expected_hash:
                raise ValueError(f"raw archive hash mismatch: {raw_path}")
            with gzip.open(raw_path, "rt", encoding="utf-8") as handle:
                envelope = json.load(handle)
            if isinstance(envelope, dict):
                indexed.append((entry, envelope, observed_at))
    return indexed


def _load_prior_name_rows(
    cache_directory: Path,
    active_manifest_path: Path | None = None,
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    selected_snapshot: Path | None = None
    if active_manifest_path is not None and active_manifest_path.is_file():
        manifest = json.loads(active_manifest_path.read_text(encoding="utf-8"))
        name_source = manifest.get("name_sources", {})
        relative_snapshot = _text(name_source.get("snapshot"))
        expected_hash = _text(name_source.get("sha256"))
        if relative_snapshot and expected_hash:
            project_root = active_manifest_path.resolve().parents[2]
            selected_snapshot = (project_root / relative_snapshot).resolve()
            try:
                selected_snapshot.relative_to(project_root)
            except ValueError as exc:
                raise ValueError(
                    f"name snapshot path escapes project: {selected_snapshot}"
                ) from exc
            if (
                not selected_snapshot.is_file()
                or _file_sha256(selected_snapshot) != expected_hash
            ):
                raise ValueError(
                    f"name snapshot hash mismatch: {selected_snapshot}"
                )
            frame = pd.read_parquet(selected_snapshot)
            if not all(column in frame for column in OUTPUT_COLUMNS):
                raise ValueError(
                    f"name snapshot schema mismatch: {selected_snapshot}"
                )
            frames.append(frame.loc[:, OUTPUT_COLUMNS])
    for path in sorted(cache_directory.glob("*.parquet"), reverse=True):
        if selected_snapshot is not None and path.resolve() == selected_snapshot:
            continue
        frame = pd.read_parquet(path)
        if all(column in frame for column in OUTPUT_COLUMNS):
            frames.append(frame.loc[:, OUTPUT_COLUMNS])
    if not frames:
        return pd.DataFrame(columns=OUTPUT_COLUMNS)
    return pd.concat(frames, ignore_index=True)


def _load_cached_wikidata_rows(cache_directory: Path) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for path in sorted((cache_directory / "raw/wikidata").glob("*.json.gz")):
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
        timestamp = _timestamp_from_archive_name(path)
        frame = normalise_wikidata_labels(payload, timestamp)
        if not frame.empty:
            frames.append(frame)
    for entry, envelope, timestamp in _load_indexed_raw_envelopes(cache_directory):
        response = envelope.get("response", {})
        status = entry.get("http_status")
        if (
            entry.get("source") != "wikidata"
            or not isinstance(status, int)
            or not 200 <= status < 300
            or entry.get("json_parsed") is not True
            or not isinstance(response.get("json"), dict)
        ):
            continue
        frame = normalise_wikidata_labels(response["json"], timestamp)
        if not frame.empty:
            frames.append(frame)
    if not frames:
        return pd.DataFrame(columns=OUTPUT_COLUMNS[1:])
    return pd.concat(frames, ignore_index=True)


def _load_cached_translations(cache_directory: Path) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for path in sorted((cache_directory / "raw/translations").glob("*.json.gz")):
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict):
            continue
        timestamp = _timestamp_from_archive_name(path).isoformat()
        rows.extend(
            {
                "NameEN": _text(name),
                "NameCN": _text(name_cn),
                "NameCNSourceUri": TRANSLATION_URL,
                "NameCNObservedAtUtc": timestamp,
                "FallbackForNameEN": None,
            }
            for name, name_cn in payload.items()
            if _text(name) and _CJK_PATTERN.search(_text(name_cn))
        )
    fallback_evidence: dict[datetime, dict[str, str]] = {}
    for entry, envelope, timestamp in _load_indexed_raw_envelopes(cache_directory):
        response = envelope.get("response", {})
        request = envelope.get("request", {})
        status = entry.get("http_status")
        if (
            entry.get("source") != "translation"
            or not isinstance(status, int)
            or not 200 <= status < 300
            or entry.get("json_parsed") is not True
        ):
            continue
        name = _text(request.get("params", {}).get("q"))
        translated = _text(normalise_candidate_translation(response.get("json")))
        if (
            re.search(r"\sADS$", name, flags=re.IGNORECASE)
            and _equivalent_translation_text(name, translated)
        ):
            fallback_evidence.setdefault(timestamp, {})[
                _fallback_translation_query(name)
            ] = name
            continue
        if name and _CJK_PATTERN.search(translated):
            rows.append(
                {
                    "NameEN": name,
                    "NameCN": translated,
                    "NameCNSourceUri": TRANSLATION_URL,
                    "NameCNObservedAtUtc": timestamp.isoformat(),
                    "FallbackForNameEN": fallback_evidence.get(timestamp, {}).get(
                        name
                    ),
                }
            )
    return pd.DataFrame(
        rows,
        columns=[
            "NameEN",
            "NameCN",
            "NameCNSourceUri",
            "NameCNObservedAtUtc",
            "FallbackForNameEN",
        ],
    )


def _fallback_translation_query(name: str) -> str:
    company_name = re.sub(r"\s+ADS$", "", name, flags=re.IGNORECASE).strip()
    return f"{company_name} company"


def _equivalent_translation_text(left: object, right: object) -> bool:
    def canonical(value: object) -> str:
        return " ".join(
            unicodedata.normalize("NFKC", _text(value)).casefold().split()
        )

    return bool(canonical(left)) and canonical(left) == canonical(right)


def fetch_candidate_with_ads_fallback(
    name: str,
    session: Any,
    *,
    response_recorder: Any | None = None,
) -> dict[str, Any]:
    """Use company-context fallback only for a successful ADS input echo."""
    primary = fetch_candidate_translation_attempt(
        name,
        session,
        response_recorder=response_recorder,
    )
    translated = _text(primary.get("translated_text"))
    if _CJK_PATTERN.search(translated):
        return {
            "translated_text": translated,
            "query": name,
            "used_fallback": False,
        }
    if not (
        re.search(r"\sADS$", name, flags=re.IGNORECASE)
        and primary.get("request_succeeded") is True
        and primary.get("input_echo") is True
    ):
        return {"translated_text": None, "query": None, "used_fallback": False}
    fallback_query = _fallback_translation_query(name)
    fallback = fetch_candidate_translation_attempt(
        fallback_query,
        session,
        response_recorder=response_recorder,
    )
    candidate = _text(fallback.get("translated_text"))
    if _CJK_PATTERN.search(candidate):
        return {
            "translated_text": candidate,
            "query": fallback_query,
            "used_fallback": True,
        }
    return {"translated_text": None, "query": None, "used_fallback": False}


def materialize_bilingual_names(
    stock_pool: pd.DataFrame,
    binance_overrides: pd.DataFrame,
    cache_directory: str | Path,
    session: Any,
    *,
    observed_at: datetime | pd.Timestamp,
    retrieved_at: datetime | pd.Timestamp | None = None,
    active_manifest_path: str | Path | None = None,
) -> pd.DataFrame:
    """Resolve from local snapshots first, then fetch only unresolved sources."""
    cache = Path(cache_directory)
    prior = _load_prior_name_rows(
        cache,
        Path(active_manifest_path) if active_manifest_path is not None else None,
    )
    raw_public = _load_cached_wikidata_rows(cache)
    raw_public_ciks = {
        _text(cik)
        for cik in raw_public.get("CIK", pd.Series(dtype=object))
        if _text(cik)
    }
    prior_public = prior.loc[
        prior["NameCNStatus"].eq("public_verified"), OUTPUT_COLUMNS[1:]
    ]
    if raw_public_ciks:
        prior_public = prior_public.loc[
            ~prior_public["CIK"].map(_text).isin(raw_public_ciks)
        ]
    public_frames = [
        raw_public,
        prior_public,
    ]
    public_frames = [frame for frame in public_frames if not frame.empty]
    cached_public = (
        pd.concat(public_frames, ignore_index=True)
        if public_frames
        else pd.DataFrame(columns=OUTPUT_COLUMNS[1:])
    )
    candidate_frames = [
        prior.loc[
                prior["NameCNStatus"].eq("candidate_translation"),
                ["NameEN", "NameCN", "NameCNSourceUri", "NameCNObservedAtUtc"],
        ],
        _load_cached_translations(cache),
    ]
    candidate_frames = [frame for frame in candidate_frames if not frame.empty]
    cached_candidates = (
        pd.concat(candidate_frames, ignore_index=True)
        if candidate_frames
        else pd.DataFrame(
            columns=["NameEN", "NameCN", "NameCNSourceUri", "NameCNObservedAtUtc"]
        )
    )
    if not cached_candidates.empty:
        fallback_by_name = {
            _text(row.get("FallbackForNameEN")): row
            for row in cached_candidates.to_dict("records")
            if _text(row.get("FallbackForNameEN"))
        }
        aliases: list[dict[str, Any]] = []
        for stock in stock_pool.to_dict("records"):
            name_en = _text(stock.get("NameEN") or stock.get("Name"))
            if not re.search(r"\sADS$", name_en, flags=re.IGNORECASE):
                continue
            cached = fallback_by_name.get(name_en)
            if cached is not None:
                aliases.append({**cached, "NameEN": name_en})
        if aliases:
            cached_candidates = pd.concat(
                [cached_candidates, pd.DataFrame(aliases)], ignore_index=True
            )
    cached_binance = prior.loc[
        prior["NameCNStatus"].eq("binance_official"), OUTPUT_COLUMNS
    ]
    binance_names = (
        binance_overrides.reset_index(drop=True)
        if cached_binance.empty
        else pd.concat([binance_overrides, cached_binance], ignore_index=True)
    )

    resolved = resolve_bilingual_names(
        stock_pool,
        binance_names,
        cached_public,
        cached_candidates,
    )
    unresolved = resolved.loc[resolved["NameCNStatus"].eq("unresolved")]
    unresolved_ciks = [cik for cik in unresolved["CIK"].map(_text) if cik]
    retrieval = pd.Timestamp(retrieved_at if retrieved_at is not None else observed_at)
    timestamp = _archive_timestamp(retrieval)
    raw_archive = _RawResponseArchive(cache, timestamp)
    if unresolved_ciks:
        wikidata_payload = fetch_wikidata_labels(
            unresolved_ciks,
            session,
            response_recorder=raw_archive,
        )
        _archive_json_gzip(
            cache / f"raw/wikidata/{timestamp}.json.gz", wikidata_payload
        )
        public_fetched = normalise_wikidata_labels(
            wikidata_payload, retrieval.to_pydatetime()
        )
        if not public_fetched.empty:
            cached_public = (
                public_fetched.reset_index(drop=True)
                if cached_public.empty
                else pd.concat([cached_public, public_fetched], ignore_index=True)
            )
        resolved = resolve_bilingual_names(
            stock_pool,
            binance_names,
            cached_public,
            cached_candidates,
        )

    unresolved_names = resolved.loc[
        resolved["NameCNStatus"].eq("unresolved"), "NameEN"
    ].map(_text).tolist()
    unresolved_names = list(dict.fromkeys(name for name in unresolved_names if name))
    if unresolved_names:
        translations: dict[str, str] = {}
        chunk_results: dict[str, str] = {}
        chunk_size = 100
        for index, name in enumerate(unresolved_names, start=1):
            outcome = fetch_candidate_with_ads_fallback(
                name,
                session,
                response_recorder=raw_archive,
            )
            translated = _text(outcome.get("translated_text"))
            if translated:
                translations[name] = translated
                query = _text(outcome.get("query"))
                chunk_results[query] = translated
            if index % chunk_size == 0 or index == len(unresolved_names):
                chunk_number = (index - 1) // chunk_size + 1
                archive_name = (
                    f"{timestamp}.json.gz"
                    if len(unresolved_names) <= chunk_size
                    else f"{timestamp}-{chunk_number:04d}.json.gz"
                )
                _archive_json_gzip(
                    cache / "raw/translations" / archive_name,
                    chunk_results,
                )
                chunk_results = {}
                print(
                    f"translation progress {index}/{len(unresolved_names)} "
                    f"resolved={len(translations)}",
                    flush=True,
                )
        observation = retrieval.tz_convert("UTC").isoformat()
        fetched_candidates = pd.DataFrame(
            [
                {
                    "NameEN": name,
                    "NameCN": name_cn,
                    "NameCNSourceUri": TRANSLATION_URL,
                    "NameCNObservedAtUtc": observation,
                }
                for name, name_cn in translations.items()
            ]
        )
        cached_candidates = (
            fetched_candidates.reset_index(drop=True)
            if cached_candidates.empty
            else pd.concat([cached_candidates, fetched_candidates], ignore_index=True)
        )
        resolved = resolve_bilingual_names(
            stock_pool,
            binance_names,
            cached_public,
            cached_candidates,
        )
    return resolved.loc[:, OUTPUT_COLUMNS]


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _atomic_write_json(destination: Path, payload: dict[str, Any]) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
        encoding="utf-8",
    )
    temporary = Path(handle.name)
    try:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.close()
        temporary.replace(destination)
    except Exception:
        handle.close()
        temporary.unlink(missing_ok=True)
        raise


def _validate_staged_release(
    canonical_paths: dict[str, Path],
    artifacts: dict[str, pd.DataFrame],
    staged_name_snapshot: Path,
    bilingual_names: pd.DataFrame,
) -> dict[str, str]:
    reopened_names = pd.read_parquet(staged_name_snapshot)
    if list(reopened_names.columns) != OUTPUT_COLUMNS or len(reopened_names) != len(
        bilingual_names
    ):
        raise ValueError("staged bilingual name snapshot failed schema/count validation")
    required_pool = {
        "Symbol",
        "NameEN",
        "NameCN",
        "NameCNStatus",
        "NameCNSourceUri",
        "NameCNConfidence",
    }
    required_tags = required_pool | {
        "SectorLabelEN",
        "SectorLabelCN",
        "IndustryLabelEN",
        "IndustryLabelCN",
    }
    for key, path in canonical_paths.items():
        reopened = pd.read_parquet(path)
        expected = artifacts[
            {
                "ontology_nodes": "ontology_nodes",
                "ontology_edges": "ontology_edges",
            }.get(key, key)
        ]
        if len(reopened) != len(expected):
            raise ValueError(
                f"staged canonical count mismatch for {key}: "
                f"expected={len(expected)} actual={len(reopened)}"
            )
        if key == "stock_pool" and not required_pool.issubset(reopened.columns):
            raise ValueError("staged stock_pool is missing bilingual columns")
        if key == "stock_tags" and not required_tags.issubset(reopened.columns):
            raise ValueError("staged stock_tags is missing bilingual/tag label columns")
    return {key: _file_sha256(path) for key, path in canonical_paths.items()}


def _relative_path(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def publish_complete_catalog(
    root: str | Path,
    *,
    bilingual_names: pd.DataFrame,
    expected_symbols: Iterable[str],
    name_snapshot_path: str | Path,
    artifacts: dict[str, pd.DataFrame],
    binance_payload: dict[str, Any],
    nasdaq_payload: dict[str, Any],
    observed_at: datetime | pd.Timestamp,
    sec_source_metadata: dict[str, str] | None = None,
) -> dict[str, Path]:
    """Stage and validate one immutable release, then atomically activate its manifest."""
    validate_complete_bilingual_names(bilingual_names, expected_symbols)
    project_root = Path(root).resolve()
    requested_snapshot = Path(name_snapshot_path).resolve()
    staging_parent = project_root / "data/stocks/.staging"
    staging_parent.mkdir(parents=True, exist_ok=True)
    stage_root = Path(
        tempfile.mkdtemp(prefix="bilingual-release-", dir=staging_parent)
    ).resolve()
    staged_snapshot = stage_root / "bilingual_names.parquet"
    _atomic_write_parquet(
        staged_snapshot, bilingual_names.loc[:, OUTPUT_COLUMNS]
    )
    staged_workspace = stage_root / "workspace"
    staged_paths = write_stock_catalog_artifacts(
        staged_workspace,
        artifacts,
        binance_payload,
        nasdaq_payload,
        observed_at,
        name_source_metadata={
            "snapshot": "staged/bilingual_names.parquet",
            "sha256": _file_sha256(staged_snapshot),
        },
        sec_source_metadata=sec_source_metadata,
    )
    staged_stocks = staged_workspace / "data/stocks"
    staged_canonical = {
        key: staged_stocks / filename
        for key, filename in _CANONICAL_RELEASE_FILES.items()
    }
    canonical_hashes = _validate_staged_release(
        staged_canonical,
        artifacts,
        staged_snapshot,
        bilingual_names,
    )
    name_hash = _file_sha256(staged_snapshot)
    staged_manifest = json.loads(
        staged_paths["manifest_json"].read_text(encoding="utf-8")
    )
    release_id = hashlib.sha256(
        json.dumps(
            {
                "canonical_artifacts": canonical_hashes,
                "name_snapshot": name_hash,
                "publication_protocol": _RELEASE_PROTOCOL_VERSION,
                "sources": staged_manifest["sha256"],
                "source_raw": staged_manifest.get("raw_sha256", {}),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    staged_paths["manifest_json"].unlink()

    snapshot = requested_snapshot.parent / "snapshots" / f"{name_hash}.parquet"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    if snapshot.exists():
        if _file_sha256(snapshot) != name_hash:
            raise ValueError(f"immutable name snapshot collision: {snapshot}")
        staged_snapshot.unlink()
    else:
        staged_snapshot.replace(snapshot)

    releases_root = project_root / "data/stocks/releases"
    releases_root.mkdir(parents=True, exist_ok=True)
    release_directory = releases_root / release_id
    if release_directory.exists():
        for key, filename in _CANONICAL_RELEASE_FILES.items():
            existing = release_directory / filename
            if not existing.exists() or _file_sha256(existing) != canonical_hashes[key]:
                raise ValueError(f"immutable release collision: {release_directory}")
    else:
        staged_stocks.replace(release_directory)

    active_manifest = staged_manifest
    active_manifest["release"] = {
        "id": release_id,
        "directory": _relative_path(release_directory, project_root),
    }
    active_manifest["canonical_artifacts"] = {
        key: _relative_path(release_directory / filename, project_root)
        for key, filename in _CANONICAL_RELEASE_FILES.items()
    }
    active_manifest["canonical_artifact_sha256"] = canonical_hashes
    active_manifest["name_sources"]["snapshot"] = _relative_path(
        snapshot, project_root
    )
    active_manifest["name_sources"]["sha256"] = name_hash
    active_manifest_path = (
        project_root / "data/stocks/binance_us_stock_manifest.json"
    )
    _atomic_write_json(active_manifest_path, active_manifest)

    if stage_root.exists() and stage_root.is_relative_to(staging_parent.resolve()):
        try:
            shutil.rmtree(stage_root)
        except Exception:
            pass
    result = dict(staged_paths)
    result["manifest_json"] = active_manifest_path
    result["release_directory"] = release_directory
    result["name_snapshot"] = snapshot
    for key, path_key in _RELEASE_PATH_KEYS.items():
        result[path_key] = release_directory / _CANONICAL_RELEASE_FILES[key]
    return result


def _read_json_gzip(path: Path) -> dict[str, Any]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"expected JSON object in {path}")
    return payload


def _read_yaml(path: Path) -> dict[str, Any]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"expected YAML mapping in {path}")
    return payload


def main(
    root: str | Path | None = None,
    *,
    session: Any | None = None,
    expected_stock_count: int = EXPECTED_STOCK_COUNT,
) -> dict[str, Path]:
    """Build the fixed 2026-08-16 bilingual release from immutable inputs."""
    project_root = (
        Path(root).resolve()
        if root is not None
        else Path(__file__).resolve().parents[1]
    )
    binance_payload = _read_json_gzip(project_root / _BINANCE_SNAPSHOT)
    nasdaq_payload = _read_json_gzip(project_root / _NASDAQ_SNAPSHOT)
    sec_payload = _read_json_gzip(project_root / _SEC_SNAPSHOT)
    ontology_nodes = pd.read_parquet(
        project_root / "data/stocks/tag_ontology_nodes.parquet"
    )
    ontology_edges = pd.read_parquet(
        project_root / "data/stocks/tag_ontology_edges.parquet"
    )
    issuer_overrides = _read_yaml(
        project_root / "data/taxonomy/issuer_overrides.yaml"
    )
    name_override_document = _read_yaml(
        project_root / "data/stocks/company_name_overrides_zh.yaml"
    )
    name_overrides = pd.DataFrame(name_override_document.get("overrides", []))
    observed_at = pd.Timestamp(
        datetime.strptime(_BINANCE_SNAPSHOT.name.removesuffix(".json.gz"), "%Y%m%dT%H%M%SZ"),
        tz="UTC",
    )
    taxonomy_version = _text(issuer_overrides.get("version")) or "1.0.0"

    preliminary = build_stock_catalog_artifacts(
        binance_payload,
        nasdaq_payload,
        sec_payload,
        ontology_edges,
        ontology_nodes=ontology_nodes,
        issuer_overrides=issuer_overrides,
        taxonomy_version=taxonomy_version,
        observed_at=observed_at,
    )
    stock_pool = preliminary["stock_pool"]
    symbols = stock_pool["Symbol"].map(_text).str.upper()
    if len(stock_pool) != expected_stock_count or symbols.nunique() != expected_stock_count:
        raise ValueError(
            "unexpected stock universe before bilingual materialization: "
            f"rows={len(stock_pool)} unique_symbols={symbols.nunique()} "
            f"expected={expected_stock_count}"
        )

    if session is None:
        session = requests.Session()
        session.headers.update(
            {"User-Agent": "PulseTrade/1.0 (point-in-time bilingual stock catalog)"}
        )
    cache_directory = project_root / "data/research/public/company_names_zh"
    bilingual_names = materialize_bilingual_names(
        stock_pool,
        name_overrides,
        cache_directory,
        session,
        observed_at=observed_at,
        retrieved_at=datetime.now(timezone.utc),
        active_manifest_path=(
            project_root / "data/stocks/binance_us_stock_manifest.json"
        ),
    )
    validate_complete_bilingual_names(bilingual_names, symbols)

    artifacts = build_stock_catalog_artifacts(
        binance_payload,
        nasdaq_payload,
        sec_payload,
        ontology_edges,
        ontology_nodes=ontology_nodes,
        bilingual_names=bilingual_names,
        issuer_overrides=issuer_overrides,
        taxonomy_version=taxonomy_version,
        observed_at=observed_at,
    )
    snapshot_path = cache_directory / f"{_archive_timestamp(observed_at)}.parquet"
    paths = publish_complete_catalog(
        project_root,
        bilingual_names=bilingual_names,
        expected_symbols=symbols,
        name_snapshot_path=snapshot_path,
        artifacts=artifacts,
        binance_payload=binance_payload,
        nasdaq_payload=nasdaq_payload,
        observed_at=observed_at,
        sec_source_metadata={
            "uri": _SEC_URI,
            "snapshot": _relative_path(project_root / _SEC_SNAPSHOT, project_root),
            "observed_at_utc": _SEC_OBSERVED_AT_UTC,
            "canonical_sha256": hashlib.sha256(
                json.dumps(
                    sec_payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
            "raw_sha256": _file_sha256(project_root / _SEC_SNAPSHOT),
        },
    )
    status_counts = bilingual_names["NameCNStatus"].value_counts().to_dict()
    print(
        f"published {len(bilingual_names)} bilingual stock names "
        f"({json.dumps(status_counts, sort_keys=True)})"
    )
    return paths


if __name__ == "__main__":
    main()
