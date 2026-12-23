"""Print one version's section of CHANGELOG.md (used as the GitHub release notes).

    python scripts/release_notes.py            # the version in VERSION
    python scripts/release_notes.py 1.8.0
Exits 1 if CHANGELOG.md has no section for that version.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def section(version: str, text: str | None = None) -> str | None:
    text = text if text is not None else (ROOT / "CHANGELOG.md").read_text()
    m = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.S | re.M)
    return m.group(1).strip() if m else None


def main() -> None:
    version = sys.argv[1] if len(sys.argv) > 1 else (ROOT / "VERSION").read_text().strip()
    body = section(version.lstrip("v"))
    if not body:
        sys.exit(f"CHANGELOG.md has no entries for {version}")
    print(body)
    print("\nFull history: [CHANGELOG.md](CHANGELOG.md)")


if __name__ == "__main__":
    main()
