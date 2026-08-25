from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
from threading import Barrier

import pytest


# Mutation caught: adding, removing, or aliasing a frozen shared enum token, or
# creating a second enum class at a public import boundary.
def test_shared_event_types_have_exact_values_and_single_public_identity():
    from pulsestock import news
    from pulsestock.news import decision_evidence, event_types

    expected = {
        "ActorRole": {
            "ISSUER",
            "ACQUIRER",
            "TARGET",
            "VICTIM",
            "COMPETITOR",
            "DEFENDANT",
            "PLAINTIFF",
            "IMPORTER",
            "SUPPLIER",
            "SUBSTITUTE",
            "COUNTERPARTY",
            "PAYER",
            "PROVIDER",
            "CUSTOMER",
            "OPERATOR",
            "STATE_ACTOR",
            "GOVERNMENT",
            "REGULATOR",
        },
        "EventDirection": {"POSITIVE", "NEGATIVE", "NEUTRAL", "MIXED", "UNRESOLVED"},
        "EntityRelevance": {"DIRECT", "RELATED", "AMBIGUOUS", "UNRELATED"},
        "EventMateriality": {"MATERIAL", "NON_MATERIAL", "UNKNOWN"},
        "SurpriseStatus": {"CONFIRMED", "NOT_CONFIRMED", "UNKNOWN"},
        "ImpactBasis": {
            "DIRECT_MENTION",
            "TAG_EXPOSURE",
            "ACTOR_EFFECT",
            "VERIFIED_RELATIONSHIP",
        },
        "ReviewStatus": {"ACCEPTED", "REJECTED", "PENDING"},
        "SourceRatingStatus": {"FINAL", "UNPUBLISHED", "UNRATED"},
        "NewsEligibility": {
            "PASS_CATALYST",
            "PASS_CLEAR",
            "REVIEW_REQUIRED",
            "EXCLUDE_EVENT_RISK",
            "DATA_INVALID",
        },
        "NewsQueryStatus": {"COMPLETE_WITH_NEWS", "COMPLETE_NO_NEWS", "FAILED", "STALE"},
    }

    for name, values in expected.items():
        shared_type = getattr(event_types, name)
        assert {member.value for member in shared_type} == values
        assert set(shared_type.__members__) == values
        assert getattr(news, name) is shared_type
        assert getattr(decision_evidence, name) is shared_type


# Mutation caught: introducing a reverse dependency from either shared base
# module into a news domain module.
def test_shared_base_modules_load_in_isolation_without_domain_imports():
    root = Path(__file__).resolve().parents[1]
    script = r"""
import importlib.util
from pathlib import Path
import sys

root = Path(sys.argv[1])
for stem in ("event_types", "workflow_primitives"):
    before = set(sys.modules)
    spec = importlib.util.spec_from_file_location(f"isolated_{stem}", root / "pulsestock" / "news" / f"{stem}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    added_domain = sorted(
        name for name in set(sys.modules) - before
        if name.startswith("pulsestock.news.")
    )
    assert added_domain == [], (stem, added_domain)
"""

    completed = subprocess.run(
        [sys.executable, "-c", script, str(root)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


# Mutation caught: changing key order, whitespace, UTF-8 handling, UTC-Z
# formatting, Decimal precision, relative-path form, or tuple/list order.
def test_canonical_json_bytes_and_sha256_are_exact_and_hand_derived():
    from pulsestock.news.event_types import EventDirection
    from pulsestock.news.workflow_primitives import canonical_json_bytes, canonical_sha256

    value = {
        "z": Decimal("1.2300"),
        "path": Path("inputs") / "café.json",
        "items": (1, [2, EventDirection.POSITIVE]),
        "a": datetime(2026, 8, 25, 8, tzinfo=timezone(timedelta(hours=8))),
    }
    expected = (
        b'{"a":"2026-08-25T00:00:00Z","items":[1,[2,"POSITIVE"]],'
        b'"path":"inputs/caf\xc3\xa9.json","z":"1.2300"}'
    )

    assert canonical_json_bytes(value) == expected
    assert canonical_sha256(value) == "66a28f3f88544d6e647ab907e230eeb9ab6125e4f65abc7bf919dff1650cbf01"


# Mutation caught: rejecting a frozen domain record or hashing dataclass field
# declaration order instead of its canonical JSON key set.
def test_canonical_json_handles_dataclass_records_by_named_fields():
    from pulsestock.news.workflow_primitives import canonical_json_bytes

    @dataclass(frozen=True)
    class FixtureRecord:
        z: int
        a: str

    assert canonical_json_bytes(FixtureRecord(z=2, a="one")) == b'{"a":"one","z":2}'


# Mutation caught: accepting a value whose canonical spelling is ambiguous,
# non-finite, host-dependent, or able to escape a workflow-relative path.
@pytest.mark.parametrize(
    ("value", "error_type"),
    (
        (datetime(2026, 8, 25, 0, 0), ValueError),
        (float("nan"), ValueError),
        (float("inf"), ValueError),
        (Decimal("NaN"), ValueError),
        (Decimal("Infinity"), ValueError),
        (Path("C:/absolute.json"), ValueError),
        (Path("inputs/../escape.json"), ValueError),
        ({"unordered", "values"}, TypeError),
        ({1: "non-string-key"}, TypeError),
        (object(), TypeError),
    ),
)
def test_canonical_json_rejects_noncanonical_values(value, error_type):
    from pulsestock.news.workflow_primitives import canonical_json_bytes

    with pytest.raises(error_type):
        canonical_json_bytes(value)


# Mutation caught: allowing missing or additional fields through a strict
# schema reader.
def test_validate_exact_keys_rejects_schema_drift():
    from pulsestock.news.workflow_primitives import validate_exact_keys

    assert validate_exact_keys({"a": 1, "b": 2}, {"a", "b"}, context="fixture") is None
    with pytest.raises(ValueError, match=r"missing=\['b'\].*unexpected=\['c'\]"):
        validate_exact_keys({"a": 1, "c": 3}, {"a", "b"}, context="fixture")


# Mutation caught: lowercasing path data, collapsing duplicate query pairs,
# stripping tracking evidence, retaining fragments/default ports, or failing
# IDNA/dot-segment normalization.
def test_article_url_canonicalization_preserves_evidence_pairs_and_path_case():
    from pulsestock.news.workflow_primitives import canonicalize_article_url

    raw = (
        "HTTPS://BÜCHER.Example:443/News/./Q3/../Result"
        "?utm_source=Wire&a=2&a=1&blank=&flag#section"
    )

    assert canonicalize_article_url(raw) == (
        "https://xn--bcher-kva.example/News/Result"
        "?a=1&a=2&blank=&flag=&utm_source=Wire"
    )


# Mutation caught: decoding invalid UTF-8 query octets with replacement text,
# which merges distinct provider URLs into one article identity.
def test_article_url_canonicalization_preserves_distinct_percent_octets_losslessly():
    from pulsestock.news.workflow_primitives import canonicalize_article_url

    ff = canonicalize_article_url("https://example.test/news?raw=%FF")
    fe = canonicalize_article_url("https://example.test/news?raw=%FE")

    assert ff == "https://example.test/news?raw=%FF"
    assert fe == "https://example.test/news?raw=%FE"
    assert ff != fe
    assert canonicalize_article_url(
        "https://example.test/news?utf8=%E4%B8%AD&raw=%FF&raw=%FE"
    ) == "https://example.test/news?raw=%FE&raw=%FF&utf8=%E4%B8%AD"


# Mutation caught: silently accepting a relative/non-HTTP article locator or
# malformed port into a stable article identity.
@pytest.mark.parametrize(
    "value",
    ("example.com/news", "ftp://example.com/news", "https://example.com:bad/news"),
)
def test_article_url_canonicalization_rejects_invalid_article_urls(value):
    from pulsestock.news.workflow_primitives import canonicalize_article_url

    with pytest.raises(ValueError):
        canonicalize_article_url(value)


def _race_no_clobber_rename(tmp_path: Path, *, directory: bool) -> None:
    from pulsestock.news.workflow_primitives import (
        NoClobberRenameError,
        rename_directory_without_overwrite,
        rename_file_without_overwrite,
    )

    sources = (tmp_path / "first.staging", tmp_path / "second.staging")
    payloads = {sources[0]: b"first-writer", sources[1]: b"second-writer"}
    final = tmp_path / ("final" if directory else "final.bin")
    rename = rename_directory_without_overwrite if directory else rename_file_without_overwrite
    barrier = Barrier(2)

    for source, payload in payloads.items():
        if directory:
            source.mkdir()
            (source / "payload.bin").write_bytes(payload)
        else:
            source.write_bytes(payload)

    def attempt(source: Path) -> tuple[Path, bool]:
        barrier.wait()
        try:
            assert rename(source, final) == final
            return source, True
        except NoClobberRenameError:
            return source, False

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = tuple(executor.map(attempt, sources))

    winners = tuple(source for source, success in outcomes if success)
    losers = tuple(source for source, success in outcomes if not success)
    assert len(winners) == 1
    assert len(losers) == 1
    winner_bytes = payloads[winners[0]]
    final_payload = final / "payload.bin" if directory else final
    assert final_payload.read_bytes() == winner_bytes

    loser_payload = losers[0] / "payload.bin" if directory else losers[0]
    assert loser_payload.read_bytes() == payloads[losers[0]]
    loser_payload.write_bytes(b"loser-tamper")
    assert final_payload.read_bytes() == winner_bytes


# Mutation caught: using an overwriting file move or swallowing the losing
# writer's typed conflict.
def test_file_rename_is_atomic_no_clobber_under_two_writers(tmp_path):
    _race_no_clobber_rename(tmp_path, directory=False)


# Mutation caught: publishing a directory over another writer's completed
# package or exposing a mixed package after a race.
def test_directory_rename_is_atomic_no_clobber_under_two_writers(tmp_path):
    _race_no_clobber_rename(tmp_path, directory=True)


# Mutation caught: routing a file through the directory publisher (or the
# reverse), weakening the typed publish boundary.
def test_no_clobber_rename_validates_source_kind(tmp_path):
    from pulsestock.news.workflow_primitives import (
        rename_directory_without_overwrite,
        rename_file_without_overwrite,
    )

    source_file = tmp_path / "source.bin"
    source_directory = tmp_path / "source-dir"
    source_file.write_bytes(b"payload")
    source_directory.mkdir()

    with pytest.raises(ValueError, match="directory"):
        rename_directory_without_overwrite(source_file, tmp_path / "wrong-dir")
    with pytest.raises(ValueError, match="file"):
        rename_file_without_overwrite(source_directory, tmp_path / "wrong-file")
