"""Install project-agnostic `_bmad/custom/` overlay templates into a BMad repository."""
from __future__ import annotations

import argparse
from importlib import resources
import json
from pathlib import Path
import sys
from typing import Any


def _walk_template_files() -> list[tuple[str, str]]:
    """Return `(relative_path, content)` pairs for all bundled `bmad-custom` templates."""
    root = resources.files("bmad_herdr").joinpath("templates").joinpath("bmad-custom")
    collected: list[tuple[str, str]] = []

    def _visit(node: Any, prefix: str) -> None:
        for child in sorted(node.iterdir(), key=lambda c: c.name):
            rel = f"{prefix}/{child.name}" if prefix else child.name
            if child.is_dir():
                _visit(child, rel)
            else:
                collected.append((rel, child.read_text(encoding="utf-8")))

    _visit(root, "")
    return collected


def install_overlays(
    target_repo: Path,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Copy BMad custom overlay templates into `<target_repo>/_bmad/custom/`."""
    dest_root = target_repo / "_bmad" / "custom"
    written: list[str] = []
    skipped: list[str] = []

    for rel, content in _walk_template_files():
        dest = dest_root / rel
        if dest.exists() and not force:
            skipped.append(str(dest))
            continue
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
        written.append(str(dest))

    return {
        "ok": True,
        "target": str(dest_root),
        "dry_run": dry_run,
        "written": written,
        "skipped": skipped,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bmad-herdr install",
        description="Install BMad `_bmad/custom/` overlay templates into a repository.",
    )
    parser.add_argument(
        "--target",
        default=".",
        help="Target repository root (writes into `<target>/_bmad/custom/`).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing files under `_bmad/custom/`.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report which files would be written or skipped without modifying disk.",
    )
    args = parser.parse_args(argv)
    res = install_overlays(Path(args.target).resolve(), force=args.force, dry_run=args.dry_run)
    sys.stdout.write(json.dumps(res, indent=2) + "\n")
    return 0
