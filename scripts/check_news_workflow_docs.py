"""Validate the active ``news_to_top50_scope`` documentation contract."""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Iterable, Mapping


V1_INPUT_KEYS = (
    "workflow_manifest",
    "canonical_stock_manifest",
    "canonical_stock_pool",
    "canonical_universe",
    "ranking_input",
    "model_artifact",
    "archive_decision",
    "news_query",
    "news_annotation",
    "source_rating",
)

V2_INPUT_KEYS = V1_INPUT_KEYS + (
    "event_tag_manifest",
    "event_tag_rules",
    "event_tag_effects",
    "event_actor_effects",
    "event_tag_sources",
    "event_discovery_queries",
    "stock_tag_exposure",
    "stock_exposure",
    "verified_relationship",
)

FIVE_TIMES = (
    "universe_captured_at_utc",
    "news_content_cutoff_utc",
    "collection_frozen_at_utc",
    "review_completed_at_utc",
    "information_cutoff_utc",
)

REQUIRED_TERMS = FIVE_TIMES + (
    "artifact_created_at_utc",
    "CanonicalUniverseSnapshotV1",
    "ProviderAuditBundleV1",
    "ReviewApproval",
    "SourceRatingDecisionSnapshotV1",
    "ValidatedRankingCandidateScope",
    "SYMBOL_DIRECT",
    "EVENT_DISCOVERY",
)

DOWNSTREAM_STAGES = ("Top15", "Top5", "holdings", "monitoring", "execution")

_STALE_PATTERNS = (
    ("single-cutoff", re.compile(r"\bsingle[- ]cutoff\b|单一\s*(?:cutoff|截止|时点)", re.I)),
    (
        "authoritative eligibility CSV",
        re.compile(
            r"authoritative\s+eligibility\s*[- ]?\s*csv|权威\s*eligibility\s*[- ]?\s*csv",
            re.I,
        ),
    ),
    ("TAG_SNAPSHOT_INVALID", re.compile(r"\bTAG_SNAPSHOT_INVALID\b")),
    ("WRONG_ENTITY", re.compile(r"\bWRONG_ENTITY\b")),
)

_EXCLUSION_MARKERS = (
    "explicit exclusion",
    "out of scope",
    "not implemented",
    "remain pending",
    "pending",
    "execution_enabled=false",
    "paper-only",
    "paper only",
    "不进入",
    "不扩展",
    "不实现",
    "排除",
)


def _read_document(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _scoped_sections(text: str) -> list[str]:
    """Return only sections headed ``news_to_top50_scope``.

    The surrounding Spec and plan intentionally retain explanatory historical
    material.  It is not an active contract and must not be interpreted as
    one by this checker.
    """

    lines = text.splitlines()
    starts: list[tuple[int, int]] = []
    heading = re.compile(r"^\s*(#{1,6})\s+news_to_top50_scope(?:\b|[：:])", re.I)
    for index, line in enumerate(lines):
        match = heading.match(line)
        if match:
            starts.append((index, len(match.group(1))))

    sections: list[str] = []
    for start, level in starts:
        end = len(lines)
        for index in range(start + 1, len(lines)):
            match = re.match(r"^\s*(#{1,6})\s+", lines[index])
            if match and len(match.group(1)) <= level:
                end = index
                break
        sections.append("\n".join(lines[start:end]))
    return sections


def _markdown_section(text: str, heading_name: str, *, level: int = 2) -> str | None:
    """Return one authoritative Markdown section without its siblings."""

    lines = text.splitlines()
    heading = re.compile(
        rf"^\s*#{{{level}}}\s+{re.escape(heading_name)}(?:\b|[:：]|\s|$)",
        re.I,
    )
    start = next((index for index, line in enumerate(lines) if heading.match(line)), None)
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        match = re.match(r"^\s*(#{1,6})\s+", lines[index])
        if match and len(match.group(1)) <= level:
            end = index
            break
    return "\n".join(lines[start:end])


def _architecture_section(text: str) -> str | None:
    """Return the top-level Architecture contract paragraph."""

    lines = text.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if re.match(r"^\s*\*\*Architecture:\*\*", line, re.I)),
        None,
    )
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if not lines[index].strip():
            end = index
            break
    return "\n".join(lines[start:end])


def _frozen_plan_owner_sections(text: str) -> dict[str, str]:
    """Extract the authoritative contract sections of the frozen plan."""

    sections: dict[str, str] = {}
    named_sections = {
        "global": ("Global Constraints", 2),
        "repair_baseline": ("本整改版的权威修复基线", 2),
        "task_s0": ("Task S0", 3),
        "task_0d": ("Task 0D", 3),
        "task_4": ("Task 4", 3),
        "task_7": ("Task 7", 3),
        "task_9": ("Task 9", 3),
    }
    architecture = _architecture_section(text)
    if architecture is not None:
        sections["architecture"] = architecture
    for owner, (heading, level) in named_sections.items():
        section = _markdown_section(text, heading, level=level)
        if section is not None:
            sections[owner] = section
    return sections


def _join_owner_sections(owners: Mapping[str, str], names: tuple[str, ...]) -> str:
    return "\n\n".join(owners[name] for name in names if name in owners)


def _declared_information_times(section: str) -> tuple[str, ...] | None:
    """Read the explicitly declared information-time list from one section."""

    declaration = re.compile(
        r"(?:five\s+(?:ordered\s+)?(?:information[- ]availability\s+)?times?"
        r"|五个(?:有序)?(?:不可混用的)?(?:信息)?时点)",
        re.I,
    )
    for paragraph in re.split(r"\n\s*\n", section):
        match = declaration.search(paragraph)
        if not match:
            continue
        body = re.split(r"[;；]", paragraph[match.end() :], maxsplit=1)[0]
        return tuple(
            re.findall(
                r"`([a-z][a-z0-9_]*(?:_at|_cutoff)_utc)`",
                body,
                re.I,
            )
        )
    return None


def _parse_key_line(section: str, label: str) -> tuple[str, ...] | None:
    match = re.search(re.escape(label) + r"\s*[:：]\s*([^\r\n]+)", section, re.I)
    if match:
        raw = match.group(1).strip().strip("`*_ ")
        raw = raw.rstrip("。.;；")
        return tuple(item.strip().strip("`*_ ") for item in raw.split(",") if item.strip())

    # The frozen connection plan predates the scoped section and states the
    # V2 extension as "V1 plus these nine keys".  Accept that authoritative
    # source form while still requiring the same exact tuple.
    if label.lower().startswith("v1 "):
        legacy_v1 = re.search(r"V1\s+exact\s+10\s+keys\s*为\s*`([^`]+)`", section, re.I)
        if legacy_v1:
            return tuple(item.strip() for item in legacy_v1.group(1).split(",") if item.strip())
    if label.lower().startswith("v2 "):
        extension = re.search(
            r"V2\s+mapping\s+exact\s+keys.*?追加\s*`([^`]+)`",
            section,
            re.I,
        )
        if extension:
            extras = tuple(item.strip() for item in extension.group(1).split(",") if item.strip())
            return V1_INPUT_KEYS + extras
    return None


def _nearby_has_exclusion_marker(section: str, position: int) -> bool:
    # Markdown line wrapping may put one stage on the next line.  Treat one
    # paragraph as the smallest contract unit, while keeping unrelated
    # historical paragraphs outside the scoped section.
    paragraph_start = section.rfind("\n\n", 0, position) + 2
    paragraph_end = section.find("\n\n", position)
    if paragraph_end < 0:
        paragraph_end = len(section)
    paragraph = section[paragraph_start:paragraph_end].lower()
    if paragraph:
        return any(marker in paragraph for marker in _EXCLUSION_MARKERS)
    context = section[max(0, position - 180) : min(len(section), position + 180)].lower()
    return any(marker in context for marker in _EXCLUSION_MARKERS)


def _check_scope(
    path: Path,
    section: str,
    *,
    frozen_source_plan: bool = False,
    owner_sections: Mapping[str, str] | None = None,
) -> list[str]:
    errors: list[str] = []
    # Every S0 contract assertion must come from the same active section.
    # Later task details may explain implementation, but cannot establish the
    # active document contract by merely repeating a required token.
    if frozen_source_plan:
        if owner_sections is None:
            return [f"{path}: frozen plan owner sections are unavailable"]
        required_owners = (
            "architecture",
            "global",
            "repair_baseline",
            "task_s0",
            "task_0d",
            "task_4",
            "task_7",
            "task_9",
        )
        missing_owners = [owner for owner in required_owners if owner not in owner_sections]
        if missing_owners:
            return [f"{path}: missing authoritative owner section(s): {', '.join(missing_owners)}"]
        global_evidence = owner_sections["global"]
        shared_evidence = _join_owner_sections(
            owner_sections,
            ("architecture", "global", "repair_baseline", "task_s0"),
        )
        v1_evidence = global_evidence
        v2_evidence = _join_owner_sections(owner_sections, ("global", "task_7"))
        root_evidence = _join_owner_sections(owner_sections, ("task_s0", "task_0d", "task_4"))
        json_evidence = _join_owner_sections(owner_sections, ("task_s0", "task_9"))
    else:
        global_evidence = section
        shared_evidence = section
        v1_evidence = section
        v2_evidence = section
        root_evidence = section
        json_evidence = section

    for term in REQUIRED_TERMS:
        if term in FIVE_TIMES or term == "artifact_created_at_utc":
            evidence = global_evidence
        else:
            evidence = shared_evidence
        if term not in evidence:
            errors.append(f"{path}: missing required term {term}")

    declared_times = _declared_information_times(global_evidence)
    if declared_times != FIVE_TIMES:
        errors.append(
            f"{path}: information times must be exactly the frozen five "
            f"({', '.join(FIVE_TIMES)})"
        )

    v1_keys = _parse_key_line(v1_evidence, "V1 exact 10 input keys")
    if v1_keys != V1_INPUT_KEYS:
        errors.append(f"{path}: V1 input keys are not the exact 10-key contract")

    v2_keys = _parse_key_line(v2_evidence, "V2 exact 19 input keys")
    if v2_keys != V2_INPUT_KEYS:
        errors.append(f"{path}: V2 input keys are not the exact 19-key contract")

    root_manifest_present = "workflow_manifest.json" in root_evidence
    if frozen_source_plan:
        root_manifest_present = root_manifest_present or "input_bundle_manifest.json" in root_evidence
    if not root_manifest_present:
        errors.append(f"{path}: missing workflow-root contract term manifest.json")
    for root_term in ("inputs/", "derived/"):
        if root_term not in root_evidence:
            errors.append(f"{path}: missing workflow-root contract term {root_term}")
    if not re.search(r"news_eligibility_snapshot\.json\b|JSON\s+eligibility\b", json_evidence, re.I):
        errors.append(f"{path}: eligibility must be a JSON artifact")
    if re.search(r"news_eligibility_snapshot\.csv\b", section, re.I):
        errors.append(f"{path}: authoritative eligibility CSV is forbidden in the active scope")

    for label, pattern in _STALE_PATTERNS:
        if pattern.search(section):
            errors.append(f"{path}: stale active contract term {label}")

    if frozen_source_plan:
        exclusion_pattern = re.compile(
            r"不扩展到[^\n]{0,120}Top15[^\n]{0,80}Top5[^\n]{0,80}"
            r"(?:持仓|holdings)[^\n]{0,80}(?:监控|monitoring)[^\n]{0,80}(?:执行|execution)",
            re.I,
        )
        if not exclusion_pattern.search(section):
            errors.append(f"{path}: frozen plan lacks the explicit downstream-stage exclusion")
    else:
        for stage in DOWNSTREAM_STAGES:
            matches = list(re.finditer(rf"\b{re.escape(stage)}\b", section, re.I))
            if not matches:
                errors.append(f"{path}: missing explicit exclusion for downstream stage {stage}")
            elif any(not _nearby_has_exclusion_marker(section, match.start()) for match in matches):
                errors.append(f"{path}: downstream stage {stage} is not explicitly excluded")

    return errors


def check_documents(spec_path: str | Path, plan_path: str | Path) -> tuple[str, ...]:
    """Return deterministic contract violations for the two scoped documents."""

    errors: list[str] = []
    for label, raw_path in (("spec", spec_path), ("plan", plan_path)):
        path = Path(raw_path)
        if not path.is_file():
            errors.append(f"{label}: document does not exist: {path}")
            continue
        try:
            text = _read_document(path)
        except UnicodeDecodeError as exc:
            errors.append(f"{path}: document is not UTF-8: {exc}")
            continue
        sections = _scoped_sections(text)
        frozen_source_plan = False
        owner_sections: Mapping[str, str] | None = None
        if not sections and "## Global Constraints" in text and "### Task S0" in text:
            # The frozen connection plan is the authoritative source consumed
            # by the exact Task S0 command.  Its contract is distributed over
            # Global Constraints and the later implementation sections rather
            # than copied into a second active heading.
            active_section = _markdown_section(text, "Global Constraints")
            if active_section is None:
                errors.append(f"{path}: missing active Global Constraints section")
                continue
            sections = [active_section]
            frozen_source_plan = True
            owner_sections = _frozen_plan_owner_sections(text)
        if not sections:
            errors.append(f"{path}: missing active news_to_top50_scope section")
            continue
        if len(sections) != 1:
            errors.append(f"{path}: expected exactly one active news_to_top50_scope section")
            continue
        errors.extend(
            _check_scope(
                path,
                sections[0],
                frozen_source_plan=frozen_source_plan,
                owner_sections=owner_sections,
            )
        )
    return tuple(errors)


validate_documents = check_documents


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    errors = check_documents(args.spec, args.plan)
    if errors:
        for error in errors:
            print(f"FAIL: {error}")
        return 1
    print(f"PASS: news_to_top50_scope is synchronized in {args.spec} and {args.plan}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
