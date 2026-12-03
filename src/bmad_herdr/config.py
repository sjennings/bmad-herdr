"""Optional per-repository policy and verification config (`.bmad-herdr.json`)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CONFIG_FILENAME = ".bmad-herdr.json"

DEFAULT_INSTALLER_OWNED_PREFIXES = (
    ".agents/skills/bmad",
    ".agents/skills/bmod-",
    "_bmad/scripts/",
    "_bmad/method/",
)
DEFAULT_INSTALLER_OWNED_EXACT = frozenset({"skills-lock.json"})

DEFAULT_BUILD_LOCK_PATTERNS = (
    r"\bdotnet\s+(build|test|run)\b",
    r"\bcargo\s+(build|test|check|clippy)\b",
    r"\b(npm|pnpm|yarn|bun)\s+(run\s+)?(build|test)\b",
    r"\b(make|cmake|ninja|gradle|gradlew|mvn)\b",
    r"\bpytest\b",
)


def load_repo_config(root: Path, config_path: Path | None = None) -> dict[str, Any]:
    """Load `.bmad-herdr.json` from `root` (or `config_path`) if present."""
    target = config_path if config_path is not None else (root / CONFIG_FILENAME)
    if not target.is_file():
        return {}
    raw = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{target} must contain a JSON object")
    return raw
