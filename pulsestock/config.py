from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Settings:
    root: Path
    values: dict[str, Any]

    def section(self, name: str) -> dict[str, Any]:
        value = self.values.get(name, {})
        if not isinstance(value, dict):
            raise ValueError(f"configuration section '{name}' must be a mapping")
        return value

    def path(self, value: str) -> Path:
        candidate = Path(value)
        return candidate if candidate.is_absolute() else self.root / candidate


def model_config_for_horizon(
    settings: Settings,
    horizon_days: int | None = None,
) -> dict[str, Any]:
    """Return the model configuration with a horizon-specific override applied."""
    base = dict(settings.section("model"))
    configured_default = int(base.get("horizon_days", 18))
    selected = configured_default if horizon_days is None else int(horizon_days)
    horizon_map = base.pop("horizons", {})
    if horizon_map and not isinstance(horizon_map, dict):
        raise ValueError("model.horizons must be a mapping")
    override = horizon_map.get(str(selected), horizon_map.get(selected, {}))
    if override and not isinstance(override, dict):
        raise ValueError(f"model.horizons.{selected} must be a mapping")
    result = {**base, **dict(override or {})}
    result["horizon_days"] = selected
    if "artifact_path" not in result:
        raise ValueError(f"no artifact_path configured for {selected}-day model")
    result.setdefault("embargo_days", selected)
    return result


def load_settings(path: str | Path = "config.yaml") -> Settings:
    config_path = Path(path).resolve()
    if not config_path.exists():
        raise FileNotFoundError(f"configuration file not found: {config_path}")
    with config_path.open("r", encoding="utf-8") as handle:
        values = yaml.safe_load(handle) or {}
    if not isinstance(values, dict):
        raise ValueError("configuration root must be a mapping")
    settings = Settings(root=config_path.parent, values=values)
    if settings.section("project").get("execution_enabled") is not False:
        from pulsestock.safety import assert_live_execution_authorized

        try:
            assert_live_execution_authorized(
                bool(settings.section("project").get("execution_enabled")),
                settings.section("execution"),
            )
        except RuntimeError as exc:
            raise ValueError(f"live execution configuration is not authorized: {exc}") from exc
    return settings


def ensure_project_directories(settings: Settings) -> None:
    # Validate and resolve the source-rating root before creating any
    # project directories.  Invalid settings must leave a clean project root
    # untouched, including the ordinary data/artifact directories below.
    news_ratings = settings.section("news_source_ratings")
    ratings_root: Path | None = None
    if news_ratings.get("enabled") is True:
        # RatingConfig permits absolute roots for direct callers, but project
        # setup is intentionally confined to this settings root.
        if news_ratings.get("root", "data/news/source_ratings") is None:
            raise ValueError("news_source_ratings.root must be configured")
        from pulsestock.news.source_rating_models import RatingConfig

        rating_config = RatingConfig.from_mapping(
            news_ratings,
            project_root=settings.root,
        )
        try:
            ratings_root = rating_config.root.resolve()
            ratings_root.relative_to(settings.root.resolve())
        except ValueError as exc:
            raise ValueError(
                "news_source_ratings.root must remain inside project root"
            ) from exc

    for relative in (
        "data/raw",
        "data/processed",
        "data/universe",
        "data/research/companies",
        "data/research/public",
        "data/binance",
        "artifacts",
        "outputs",
        "input",
    ):
        (settings.root / relative).mkdir(parents=True, exist_ok=True)

    # Source-rating setup is intentionally directory-only.  In particular,
    # do not call SourceRatingRepository.ensure_layout here: that method also
    # creates the append-only evidence file, while normal CLI setup must remain
    # inert until a source-rating phase is explicitly invoked.
    if ratings_root is not None:
        for relative in (
            "profiles",
            "evidence",
            "cache",
            "preliminary",
            "final",
            "state/run",
            "state/intervention",
            "state/bootstrap",
            "locks",
        ):
            (ratings_root / relative).mkdir(parents=True, exist_ok=True)
        (ratings_root / "logs").mkdir(parents=True, exist_ok=True)
