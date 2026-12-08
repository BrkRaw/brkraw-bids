"""Run ``bids-validator-deno`` on a BIDS root and parse its JSON report."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

__all__ = ["Issue", "ValidationResult", "ValidatorUnavailable", "find_validator", "schema_argument", "validate"]

EXE = "bids-validator-deno"


class ValidatorUnavailable(RuntimeError):
    """The validator executable is missing or could not be run."""


@dataclass
class Issue:
    code: str
    severity: str
    location: List[str] = field(default_factory=list)
    sub_code: Optional[str] = None


@dataclass
class ValidationResult:
    errors: int = 0
    warnings: int = 0
    issues: List[Issue] = field(default_factory=list)
    report: Dict[str, Any] = field(default_factory=dict)
    returncode: int = 0


def find_validator() -> Optional[str]:
    """Return the validator path: next to ``sys.executable`` first, then on PATH."""
    local = Path(sys.executable).parent / EXE
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    return shutil.which(EXE)


def _parse(report: Dict[str, Any]) -> List[Issue]:
    block = report.get("issues", {})
    raw = block.get("issues", []) if isinstance(block, dict) else block
    out: List[Issue] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        loc = item.get("location")
        if loc is None:
            locs: List[str] = []
        elif isinstance(loc, list):
            locs = [str(x) for x in loc]
        else:
            locs = [str(loc)]
        sub = item.get("subCode")
        out.append(Issue(code=str(item.get("code", "")), severity=str(item.get("severity", "")),
                         location=locs, sub_code=str(sub) if sub else None))
    return out


def schema_argument(schema: Optional[str] = None) -> str:
    """Return the validator ``--schema`` value matching the schema convert uses.

    None -> file:// URL of the installed bidsschematools schema.json; an existing
    local path -> file:// URL (a directory resolves to its schema.json when present);
    version tags and URLs pass through unchanged.
    """
    if not schema:
        from importlib.resources import files
        return (Path(str(files("bidsschematools.data"))) / "schema.json").resolve().as_uri()
    text = str(schema)
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", text):
        return text
    path = Path(text).expanduser()
    if path.is_dir() and (path / "schema.json").is_file():
        path = path / "schema.json"
    if path.exists():
        return path.resolve().as_uri()
    return text


def validate(bids_root: Union[str, Path], *, schema: Optional[str] = None,
             json_path: Optional[Union[str, Path]] = None,
             ignore_warnings: bool = False) -> ValidationResult:
    exe = find_validator()
    if exe is None:
        raise ValidatorUnavailable(
            f"{EXE} not found; install the 'bids-validator-deno' package in this environment")
    cmd = [exe, str(bids_root), "--json"]
    cmd += ["--schema", schema_argument(schema)]
    if ignore_warnings:
        cmd.append("--ignoreWarnings")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as exc:
        raise ValidatorUnavailable(f"cannot run {EXE}: {exc}") from exc
    try:
        report = json.loads(proc.stdout)
    except ValueError as exc:
        tail = (proc.stderr or proc.stdout).strip()[-300:]
        raise ValidatorUnavailable(f"{EXE} gave no JSON report (exit {proc.returncode}): {tail}") from exc
    if not isinstance(report, dict):
        raise ValidatorUnavailable(f"{EXE} gave an unexpected JSON report")
    if json_path is not None:
        Path(json_path).write_text(proc.stdout)
    issues = _parse(report)
    return ValidationResult(
        errors=sum(1 for i in issues if i.severity == "error"),
        warnings=sum(1 for i in issues if i.severity == "warning"),
        issues=issues, report=report, returncode=proc.returncode)
