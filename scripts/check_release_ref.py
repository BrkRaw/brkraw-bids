#!/usr/bin/env python3
"""Refuse a release tag that is not on the right branch (stdlib only, Python 3.9+).

Rules (main keeps only final releases):
  * a prerelease tag X.Y.Z(a|b|rc)N is accepted only when its commit is on
    <release-ref-prefix>X.Y.Z (default origin/release/X.Y.Z); on main it is refused;
  * a final tag X.Y.Z is accepted on <release-ref-prefix>X.Y.Z or on the main ref.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

FINAL_RE = re.compile(r"^v?(\d+(?:\.\d+)*)$")
PRE_RE = re.compile(r"^v?(\d+(?:\.\d+)*)(?:a|b|rc)\d+$")


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True)


def is_ancestor(rev: str, ref: str) -> bool:
    return git("merge-base", "--is-ancestor", f"{rev}^{{commit}}", ref).returncode == 0


def ref_exists(ref: str) -> bool:
    return git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode == 0


def check(tag: str, main_ref: str = "origin/main", release_ref_prefix: str = "origin/release/") -> str:
    if not ref_exists(tag):
        raise SystemExit(f"tag {tag} not found")
    pre = PRE_RE.match(tag)
    fin = FINAL_RE.match(tag)
    if not pre and not fin:
        raise SystemExit(f"tag {tag} is neither a final X.Y.Z nor a prerelease X.Y.ZaN/bN/rcN")
    base = (pre or fin).group(1)
    rel_ref = f"{release_ref_prefix}{base}"
    if ref_exists(rel_ref) and is_ancestor(tag, rel_ref):
        return f"{tag} is on {rel_ref}"
    if fin and is_ancestor(tag, main_ref):
        return f"{tag} is a final release on {main_ref}"
    if pre and is_ancestor(tag, main_ref):
        raise SystemExit(
            f"prerelease {tag} refused on {main_ref}: main keeps only final releases; "
            f"tag prereleases on {rel_ref}"
        )
    if pre:
        raise SystemExit(f"prerelease {tag} must be on {rel_ref}")
    raise SystemExit(f"final {tag} is on neither {rel_ref} nor {main_ref}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tag", required=True)
    ap.add_argument("--main-ref", default="origin/main")
    ap.add_argument("--release-ref-prefix", default="origin/release/")
    a = ap.parse_args()
    print(check(a.tag, a.main_ref, a.release_ref_prefix))
    return 0


if __name__ == "__main__":
    sys.exit(main())
