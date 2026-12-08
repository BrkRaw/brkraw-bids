#!/usr/bin/env python3
"""Exit non-zero when the package version is not a final release (stdlib only).

main keeps only final releases: a pull request to main must carry a final X.Y.Z.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

FINAL_RE = re.compile(r"^\d+(?:\.\d+)*$")


def read_version(pyproject: Path) -> str:
    text = pyproject.read_text(encoding="utf-8")
    m = re.search(r"^version\s*=\s*[\"']([^\"']+)[\"']", text, flags=re.MULTILINE)
    if not m:
        raise SystemExit(f"No version found in {pyproject}")
    return m.group(1)


def is_final(version: str) -> bool:
    return bool(FINAL_RE.match(version.strip().lstrip("v")))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--version", help="override the version read from pyproject.toml")
    ap.add_argument("--pyproject", default="pyproject.toml")
    a = ap.parse_args(argv)
    version = a.version or read_version(Path(a.pyproject))
    if not is_final(version):
        print(f"version {version} is not a final release; main keeps only final releases", file=sys.stderr)
        return 1
    print(f"version {version} is final")
    return 0


if __name__ == "__main__":
    sys.exit(main())
