"""Conversion plan and state comparison for brkraw-bids.

``make_plan`` turns a checked datasheet into the list of planned outputs;
``Plan.compare`` compares them with the recorded state of an existing BIDS
root. This module only reads: it never creates or modifies any file.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from .datasheet import OPTION_PREFIX, Datasheet, Problem, Row, check
from .schema import BidsSchema, apply_overlays

__all__ = ["Plan", "PlanError", "PlanItem", "PlannedOutput", "format_plan", "load_state",
           "make_plan", "STATE_RELPATH"]

STATE_RELPATH = ".brkraw-bids/state.json"
STATE_VERSION = 1


class PlanError(ValueError):
    """The datasheet has check errors; ``problems`` holds every one."""

    def __init__(self, problems: Sequence[Problem]) -> None:
        self.problems = list(problems)
        # The caller reports the problem lines (``problems``); the message stays a
        # one-line summary so they are not printed twice.
        super().__init__(f"datasheet has {len(self.problems)} error(s)")


@dataclass
class PlannedOutput:
    key: Tuple[str, ...]
    relpath: str
    sidecar_relpath: str
    extra_relpaths: List[str]
    kind: str  # standard | overlay | nonstandard | extra
    row_hash: str

    @property
    def files(self) -> List[str]:
        return [self.relpath, self.sidecar_relpath, *self.extra_relpaths]


@dataclass
class PlanItem:
    status: str  # new | unchanged | changed | orphan
    relpath: str
    files: List[str]
    changes: List[str] = field(default_factory=list)
    output: Optional[PlannedOutput] = None


@dataclass
class Plan:
    bids_root: Path
    schema_version: str
    outputs: List[PlannedOutput] = field(default_factory=list)
    bidsignore: List[Tuple[str, str]] = field(default_factory=list)
    warnings: List[Problem] = field(default_factory=list)

    def compare(self, state: Dict[str, Any], *, spec_version: str,
                context_hashes: Optional[Dict[str, str]] = None,
                options: Optional[Dict[str, Dict[str, Any]]] = None) -> List[PlanItem]:
        """Compare the plan with the recorded state.

        ``context_hashes`` (relpath -> fingerprint of the generated context map and metadata
        spec behind an output) marks an output changed when its recorded hash differs.
        ``options`` (relpath -> the ``options`` and ``split`` entries of its record, absent
        without any) marks an output changed when its image was made with other options.
        """
        recorded = dict((state or {}).get("outputs", {}))
        items: List[PlanItem] = []
        planned = set()
        for out in self.outputs:
            planned.add(out.relpath)
            rec = recorded.get(out.relpath)
            on_disk = [f for f in out.files if (self.bids_root / f).exists()]
            if rec is not None and rec.get("image_absent") and not (self.bids_root / out.relpath).exists():
                # a --sidecar-only run wrote the sidecar and no image: a normal run writes the image
                items.append(PlanItem("new", out.relpath, out.files, [], out))
                continue
            if rec is None:
                if on_disk:
                    items.append(PlanItem("changed", out.relpath, out.files,
                                          ["file exists without a record"], out))
                else:
                    items.append(PlanItem("new", out.relpath, out.files, [], out))
                continue
            changes: List[str] = []
            if list(rec.get("key", [])) != list(out.key):
                changes.append("key")
            if rec.get("row_hash") != out.row_hash:
                changes.append("row_hash")
            if rec.get("spec_version") != spec_version:
                changes.append("spec_version")
            if context_hashes is not None and rec.get("context_hash", "") != context_hashes.get(out.relpath, ""):
                changes.append("context_map")
            if options is not None and options.get(out.relpath, {}) != {
                    k: rec[k] for k in ("options", "split") if rec.get(k)}:
                changes.append("options")
            if rec.get("schema_version") != self.schema_version:
                changes.append("schema_version")
            expected = list(rec.get("files") or out.files)
            # chunked outputs (several slice packs) record their own file list
            if not rec.get("chunks") and sorted(expected) != sorted(out.files):
                changes.append("files")
            missing = [f for f in expected if not (self.bids_root / f).exists()]
            if missing:
                changes.append("missing files: " + ", ".join(missing))
            items.append(PlanItem("changed" if changes else "unchanged",
                                  out.relpath, out.files, changes, out))
        for relpath in sorted(recorded):
            if relpath not in planned:
                files = list(recorded[relpath].get("files") or [relpath])
                items.append(PlanItem("orphan", relpath, files, ["no longer planned"], None))
        return items


def load_state(bids_root: Union[str, Path]) -> Dict[str, Any]:
    """Read ``<bids_root>/.brkraw-bids/state.json``; an empty state when missing."""
    path = Path(bids_root) / STATE_RELPATH
    if not path.is_file():
        return {"version": STATE_VERSION, "outputs": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: state must be a JSON object")
    data.setdefault("version", STATE_VERSION)
    data.setdefault("outputs", {})
    return data


def _row_hash(row: Row) -> str:
    # option columns are compared by their effect (Plan.compare), so a new empty one changes no row
    pairs = sorted((str(k), str(v)) for k, v in row.raw.items() if not str(k).startswith(OPTION_PREFIX))
    blob = json.dumps(pairs, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _name(row: Row, schema: BidsSchema) -> str:
    """File stem for rows the schema cannot name (extra and nonstandard)."""
    given = {k: v for k, v in row.entities.items() if v != ""}
    parts = [f"{k}-{given[k]}" for k in schema.entity_order() if k in given]
    parts.append(row.suffix)
    return "_".join(parts)


def _plan_row(row: Row, schema: BidsSchema) -> Tuple[Optional[PlannedOutput], Optional[Problem]]:
    sub = row.entities.get("sub", "")
    ses = row.entities.get("ses", "")
    if not sub:
        return None, Problem(row.number, "sub", "missing entity 'sub'")
    path = getattr(row, "path", None)  # only a user context map sets it
    if path is not None:
        extras = [f"{path}.bval", f"{path}.bvec"] if (row.datatype, row.suffix) == ("dwi", "dwi") else []
        return PlannedOutput(row.uid, f"{path}.nii.gz", f"{path}.json", extras, "nonstandard", _row_hash(row)), None
    if row.datatype == "extra":
        kind = "extra"
    elif schema.is_known(row.datatype, row.suffix):
        kind = "standard"
    elif schema.overlay_source(row.datatype, row.suffix) is not None:
        kind = "overlay"
    else:
        kind = "nonstandard"
    if kind in ("standard", "overlay"):
        stem = schema.build_filename(
            {k: v for k, v in row.entities.items() if v != ""}, row.suffix, "", row.datatype)
    else:
        stem = _name(row, schema)
    if (kind == "standard" and "TaskName" in schema.required_sidecar_fields(
                row.datatype, row.suffix, entities={k: v for k, v in row.entities.items() if v != ""})
            and not row.sidecar.get("TaskName", "").strip() and not row.entities.get("task", "").strip()):
        return None, Problem(
            row.number, "sidecar:TaskName",
            "missing required field TaskName (set the 'task' entity or a sidecar:TaskName value)")
    directory = PurePosixPath(f"sub-{sub}")
    if ses:
        directory = directory / f"ses-{ses}"
    directory = directory / row.datatype
    extras: List[str] = []
    if kind == "standard" and row.datatype == "dwi" and row.suffix == "dwi":
        extras = [str(directory / f"{stem}.bval"), str(directory / f"{stem}.bvec")]
    return PlannedOutput(
        key=row.uid,
        relpath=str(directory / f"{stem}.nii.gz"),
        sidecar_relpath=str(directory / f"{stem}.json"),
        extra_relpaths=extras,
        kind=kind,
        row_hash=_row_hash(row),
    ), None


def make_plan(
    datasheet: Datasheet,
    schema: BidsSchema,
    bids_root: Union[str, Path],
    *,
    templates: Iterable[str] = (),
    overlays: Optional[Sequence[Any]] = None,
) -> Plan:
    schema = apply_overlays(schema, overlays)
    problems = list(check(datasheet, schema, list(templates)))
    plan = Plan(bids_root=Path(bids_root), schema_version=schema.schema_version)
    plan.warnings = [p for p in problems if p.level != "error"]
    # a missing mrs hook is reported by check but handled by convert as an incomplete row
    errors = [p for p in problems if p.level == "error" and p.kind != "mrs-hook"]
    suffixes = set()
    overlay_hooks: Dict[str, str] = {}
    for row in datasheet.rows:
        if not row.convert:
            continue
        try:
            out, prob = _plan_row(row, schema)
        except ValueError as exc:
            out, prob = None, Problem(row.number, None, str(exc))
        if prob is not None:
            errors.append(prob)
            continue
        plan.outputs.append(out)
        if row.path is not None:
            continue  # convert lists the exact files in .bidsignore
        if out.kind == "nonstandard":
            suffixes.add(row.suffix)
        elif out.kind == "overlay":
            overlay_hooks.setdefault(row.suffix, schema.overlay_source(row.datatype, row.suffix) or "")
    if errors:
        raise PlanError(errors)
    plan.bidsignore.append((".brkraw-bids/", "brkraw-bids state directory"))
    if any(o.kind == "extra" for o in plan.outputs):
        plan.bidsignore.append(("**/extra/", "extra outputs are not part of the BIDS schema"))
    for suffix in sorted(suffixes):
        plan.bidsignore.append(
            (f"**/*_{suffix}.*", f"non-standard suffix {suffix} is not known to the BIDS schema"))
    for suffix in sorted(overlay_hooks):
        if suffix in suffixes:
            continue
        plan.bidsignore.append(
            (f"**/*_{suffix}.*", f"suffix {suffix} from the schema overlay of {overlay_hooks[suffix]}"))
    return plan


def format_plan(items: Sequence[PlanItem]) -> str:
    """Dry-run text: one line per file with its status, then counts."""
    lines: List[str] = []
    counts = {"new": 0, "unchanged": 0, "changed": 0, "orphan": 0}
    for item in items:
        counts[item.status] = counts.get(item.status, 0) + 1
        note = f" ({'; '.join(item.changes)})" if item.changes and item.status != "new" else ""
        for f in item.files:
            lines.append(f"{item.status:<9} {f}{note}")
    lines.append("total: " + ", ".join(f"{n} {k}" for k, n in counts.items()))
    return "\n".join(lines) + "\n"
