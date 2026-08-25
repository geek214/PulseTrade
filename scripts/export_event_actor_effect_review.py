"""Export the 63-row actor-effect identity queue with semantic fields blank."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

try:
    from pulsestock.news.event_rule_catalog import (
        CANDIDATE_ACTOR_REVIEW_COLUMNS,
        expected_actor_occurrences,
    )
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from pulsestock.news.event_rule_catalog import (  # type: ignore[no-redef]
        CANDIDATE_ACTOR_REVIEW_COLUMNS,
        expected_actor_occurrences,
    )


def build_actor_review_rows(project_root: str | Path) -> list[dict[str, str]]:
    """Expand source actor selectors plus the frozen corporate issuer legs."""

    return expected_actor_occurrences(project_root)


def write_actor_review_queue(rows: list[dict[str, str]], output: str | Path) -> Path:
    """Write a stable UTF-8/LF/RFC4180 candidate queue."""

    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CANDIDATE_ACTOR_REVIEW_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows({key: row.get(key, "") for key in CANDIDATE_ACTOR_REVIEW_COLUMNS} for row in rows)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    rows = build_actor_review_rows(args.project_root)
    write_actor_review_queue(rows, args.output)
    print(f"PENDING actor-effect review queue: {len(rows)} identities -> {args.output}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
