"""Every part of FlipDesk carries the same version: the one in the repo's VERSION file.

Also checks CHANGELOG.md has a section for that version (it becomes the release notes).

Run:  python tests/test_versions.py      (to release: edit VERSION and CHANGELOG.md, then fix whatever this reports)
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# file → regex whose first group is the version it hardcodes
PLACES = {
    "app/config.py": r'APP_VERSION = "([^"]+)"',
    "native/shared-app/js/ui.js": r'export const APP_VERSION = "([^"]+)"',
    "native/windows-client/main.go": r'var AppVersion = "([^"]+)"',
    "native/windows-installer/main_windows.go": r'Version = "([^"]+)"',
    "native/internal/srvcore/config.go": r'var Version = "([^"]+)"',
}
# these read VERSION themselves — make sure they still do
READERS = {
    "native/build/build-windows.sh": '"$ROOT/../VERSION"',
    "native/android/app/build.gradle.kts": 'rootProject.file("../../VERSION")',
}


def main():
    version = (ROOT / "VERSION").read_text().strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"VERSION must look like 1.2.3, not {version!r}"
    bad = []
    for rel, rx in PLACES.items():
        p = ROOT / rel
        if not p.exists():          # e.g. the Docker image only has app/
            continue
        m = re.search(rx, p.read_text())
        if not m:
            bad.append(f"{rel}: version line not found")
        elif m.group(1) != version:
            bad.append(f"{rel}: {m.group(1)} (should be {version})")
    for rel, needle in READERS.items():
        p = ROOT / rel
        if p.exists() and needle not in p.read_text():
            bad.append(f"{rel}: no longer reads the VERSION file")
    changelog = ROOT / "CHANGELOG.md"
    if changelog.exists():
        sys.path.insert(0, str(ROOT / "scripts"))
        from release_notes import section
        if not section(version, changelog.read_text()):
            bad.append(f"CHANGELOG.md: no '## [{version}] - YYYY-MM-DD' section with entries")
    if bad:
        print("Version mismatch — VERSION is", version)
        print("\n".join("  " + b for b in bad))
        sys.exit(1)
    print(f"✓ server, web app, Windows server, Windows app, installers and Android all at {version}")
    print(f"✓ CHANGELOG.md has release notes for {version}")
    print("VERSIONS ALL GOOD")


if __name__ == "__main__":
    main()
