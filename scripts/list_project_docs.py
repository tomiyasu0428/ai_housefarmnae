#!/usr/bin/env python3
"""List Project Nae markdown docs grouped by Doc Status.

This ignores dependency/vendor directories and non-doc skill bundles, and helps
keep CURRENT / REFERENCE / LEGACY labels consistent as the document set grows.
"""

from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
IGNORED_DIRS = {"node_modules", ".git", "__pycache__", ".wrangler", "skills"}
STATUSES = ("CURRENT", "REFERENCE", "LEGACY", "UNMARKED")


def should_skip(path: Path) -> bool:
    return any(part in IGNORED_DIRS for part in path.parts)


def extract_status(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "UNMARKED"

    for line in text.splitlines()[:20]:
        stripped = line.strip()
        if stripped.startswith("- Status:"):
            for status in STATUSES:
                if f"`{status}`" in stripped:
                    return status
    return "UNMARKED"


def main() -> int:
    groups: dict[str, list[Path]] = {status: [] for status in STATUSES}

    for path in sorted(ROOT.rglob("*.md")):
        if should_skip(path):
            continue
        groups[extract_status(path)].append(path.relative_to(ROOT))

    for status in STATUSES:
        print(f"[{status}]")
        if not groups[status]:
            print("  (none)")
            continue
        for path in groups[status]:
            print(f"  {path}")
        print()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
