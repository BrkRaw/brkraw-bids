"""Datasheet reading and checking for brkraw-bids.

A datasheet is a csv or tsv file with one row per scan. This module reads it
and checks it against a BIDS schema; it converts nothing and writes no BIDS
files. Every BIDS rule comes from ``brkraw_bids.schema``.

Row numbers in problems are physical file line numbers: the line on which the
row starts (the header is line 1, the first data row is line 2). A quoted cell
that spans several lines moves the following rows down by those lines, so the
number always matches the line in a text editor; it is not a count of records.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from .mrs import MISSING_HOOK_MESSAGE, mrs_hook_installed
from .schema import BidsSchema

__all__ = ["Datasheet", "OPTION_PREFIX", "Problem", "Row", "check", "convert_enabled", "planned_filename",
           "read_datasheet"]

FIXED_COLUMNS = ("Source", "ScanID", "RecoID", "DataType", "Suffix", "Convert", "Note")
_CONVERT_VALUES = {"": True, "yes": True, "no": False}
_TEMPLATE_RE = re.compile(r"\{bids\.([A-Za-z0-9_\-]+)")
_PARTICIPANT = "participant:"
_SIDECAR = "sidecar:"
OPTION_PREFIX = "option:"  # a conversion option of brkraw, judged in brkraw_bids.options


def convert_enabled(text: str) -> bool:
    """Whether a Convert cell means "convert" (empty = yes; unknown values count as yes)."""
    return _CONVERT_VALUES.get(str(text).strip().lower(), True)


@dataclass
class Problem:
    row: Optional[int]
    column: Optional[str]
    message: str
    level: str = "error"  # "error" or "warning"
    kind: str = ""  # optional tag, e.g. "mrs-hook" (not a datasheet error for planning)
    file: str = ""  # place in another file than the datasheet, e.g. "brkraw-bids.yaml line 3"

    @property
    def where(self) -> str:
        """``row N [column]``, ``header [column]`` or the place in another file."""
        if self.file:
            return self.file
        where = f"row {self.row}" if self.row is not None else "header"
        return where + (f" [{self.column}]" if self.column else "")

    def __str__(self) -> str:
        return f"{self.level}: {self.where}: {self.message}"


@dataclass
class Row:
    number: int
    raw: Dict[str, str]
    key: Tuple[str, str, str]
    entities: Dict[str, str]
    participant: Dict[str, str]
    sidecar: Dict[str, str]
    custom: Dict[str, str]
    datatype: str
    suffix: str
    convert_text: str = ""
    embedded: bool = False  # an mrsref row on the scan of an mrs row: the scan's embedded water reference
    options: Dict[str, str] = field(default_factory=dict)  # option:<name> cells
    # set only when a user context map decides about the row (brkraw_bids.usermap)
    part: Optional[Dict[str, Any]] = None  # one split part of the scan
    part_no: Optional[int] = None  # its number, from 1
    path: Optional[str] = None  # output path without extension that BIDS does not allow
    pack_paths: Optional[List[str]] = None  # paths of the slice packs from the map's layout_template
    rule: str = ""  # the BIDS rule that path or pack_paths breaks

    @property
    def convert(self) -> bool:
        return convert_enabled(self.convert_text)

    @property
    def uid(self) -> Tuple[str, ...]:
        """Identity of the output: the row key; an embedded reference row adds ``"ref"``, a split part its number."""
        uid: Tuple[str, ...] = self.key + ("ref",) if self.embedded else self.key
        return uid if self.part_no is None else uid + (f"part-{self.part_no}",)


@dataclass
class Datasheet:
    path: Optional[Path]
    headers: List[str]
    rows: List[Row] = field(default_factory=list)
    entity_columns: List[str] = field(default_factory=list)
    custom_columns: List[str] = field(default_factory=list)


def read_datasheet(path: Union[str, Path], schema: Optional[BidsSchema] = None) -> Datasheet:
    """Read a csv/tsv datasheet. Entity headers are the schema's short keys.

    ``schema`` is optional; without it the entity short keys are loaded from
    the installed schema.
    """
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".csv":
        delim = ","
    elif ext == ".tsv":
        delim = "\t"
    else:
        raise ValueError(f"unsupported datasheet extension {p.suffix!r} (use .csv or .tsv)")
    if schema is None:
        from .schema import load_bids_schema
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            schema = load_bids_schema()
    entity_keys = set(schema.entity_order())

    with p.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh, delimiter=delim)
        try:
            headers = [h.strip() for h in next(reader)]
        except StopIteration:
            raise ValueError(f"{p}: empty datasheet (no header row)") from None
        sheet = Datasheet(path=p, headers=headers)
        for h in headers:
            if h in FIXED_COLUMNS or h.startswith((_PARTICIPANT, _SIDECAR, OPTION_PREFIX)):
                continue
            if h in entity_keys:
                sheet.entity_columns.append(h)
            else:
                sheet.custom_columns.append(h)
        last = reader.line_num  # physical line the previous record ended on
        for cells in reader:
            lineno, last = last + 1, reader.line_num
            if not any(c.strip() for c in cells):
                continue
            cells = list(cells) + [""] * (len(headers) - len(cells))
            raw = {h: cells[i] for i, h in enumerate(headers)}  # last duplicate header wins
            sheet.rows.append(_make_row(lineno, raw, headers))
    _finalize(sheet)
    return sheet


def _make_row(lineno: int, raw: Dict[str, str], headers: List[str]) -> Row:
    get = lambda name: raw.get(name, "").strip()  # noqa: E731
    entities: Dict[str, str] = {}
    participant: Dict[str, str] = {}
    sidecar: Dict[str, str] = {}
    custom: Dict[str, str] = {}
    options: Dict[str, str] = {}
    for h in headers:
        if h in FIXED_COLUMNS:
            continue
        val = raw[h].strip()
        if h.startswith(_PARTICIPANT):
            participant[h[len(_PARTICIPANT):]] = val
        elif h.startswith(_SIDECAR):
            sidecar[h[len(_SIDECAR):]] = val
        elif h.startswith(OPTION_PREFIX):
            options[h[len(OPTION_PREFIX):]] = val
        else:
            # class 1 vs 4 is decided by the caller through Datasheet columns
            entities[h] = val
    return Row(
        number=lineno,
        raw=raw,
        key=(get("Source"), get("ScanID"), get("RecoID")),
        entities=entities,
        participant=participant,
        sidecar=sidecar,
        custom=custom,
        datatype=get("DataType"),
        suffix=get("Suffix"),
        convert_text=get("Convert"),
        options=options,
    )


def _finalize(sheet: Datasheet) -> None:
    """Split the non-fixed columns of each row into entities and custom values."""
    ents = set(sheet.entity_columns)
    for row in sheet.rows:
        allcols = row.entities
        row.entities = {k: v for k, v in allcols.items() if k in ents}
        row.custom = {k: v for k, v in allcols.items() if k not in ents}
    metabolite = {r.key for r in sheet.rows
                  if r.datatype == "mrs" and r.suffix not in ("", "mrsref") and r.convert}
    for row in sheet.rows:
        row.embedded = row.datatype == "mrs" and row.suffix == "mrsref" and row.key in metabolite


# ---------------------------------------------------------------- sidecar types

def _metadata_type(schema: BidsSchema, name: str) -> Optional[str]:
    spec = schema.metadata_field(name)
    t = spec.get("type") if hasattr(spec, "get") else None
    return str(t) if t else None


def convert_sidecar_value(schema: BidsSchema, name: str, text: str) -> Any:
    """Convert a cell to the schema type of sidecar field ``name``.

    Fields not in the schema keep the raw string. Raises ValueError on a type error.
    """
    kind = _metadata_type(schema, name)
    if kind is None or kind == "string":
        return text
    if kind == "integer":
        try:
            return int(text)
        except ValueError:
            raise ValueError(f"sidecar field {name!r} expects an integer, got {text!r}") from None
    if kind == "number":
        try:
            return float(text)
        except ValueError:
            raise ValueError(f"sidecar field {name!r} expects a number, got {text!r}") from None
    if kind == "boolean":
        low = text.lower()
        if low in ("true", "false"):
            return low == "true"
        raise ValueError(f"sidecar field {name!r} expects true or false, got {text!r}")
    if kind == "array":
        try:
            val = json.loads(text)
        except json.JSONDecodeError:
            raise ValueError(f"sidecar field {name!r} expects a JSON array, got {text!r}") from None
        if not isinstance(val, list):
            raise ValueError(f"sidecar field {name!r} expects a JSON array, got {text!r}")
        return val
    return text


def converted_sidecar(row: Row, schema: BidsSchema) -> Dict[str, Any]:
    """Row sidecar values converted to their schema types (empty cells skipped)."""
    return {k: convert_sidecar_value(schema, k, v) for k, v in row.sidecar.items() if v != ""}


# ---------------------------------------------------------------- checks

def _entities_given(row: Row) -> Dict[str, str]:
    return {k: v for k, v in row.entities.items() if v != ""}


def planned_filename(row: Row, schema: BidsSchema) -> str:
    """File name the row would produce (extension .nii.gz); raises ValueError."""
    return schema.build_filename(_entities_given(row), row.suffix, ".nii.gz", row.datatype)


def check(
    datasheet: Datasheet,
    schema: BidsSchema,
    templates: Optional[Iterable[str]] = None,
) -> List[Problem]:
    """Check a datasheet; all problems are returned at once.

    ``templates`` are the name/path templates in use; custom columns referenced
    as ``{bids.<name>}`` in none of them are reported as unused.
    """
    problems: List[Problem] = []

    def add(row: Optional[int], col: Optional[str], msg: str, level: str = "error",
            kind: str = "") -> None:
        problems.append(Problem(row, col, msg, level, kind))

    seen_keys: Dict[Tuple[str, ...], int] = {}
    seen_names: Dict[Tuple[str, str, str, str], Tuple[int, str]] = {}
    participants: Dict[Tuple[str, str], Tuple[int, str]] = {}

    for row in datasheet.rows:
        n = row.number
        if row.convert_text.strip().lower() not in _CONVERT_VALUES:
            add(n, "Convert", f"invalid value {row.convert_text!r} (use empty, yes or no)")
        if row.uid in seen_keys:
            add(n, None, f"duplicate row key {row.key} (same as row {seen_keys[row.uid]})")
        else:
            seen_keys[row.uid] = n

        # sidecar types
        for fld, text in row.sidecar.items():
            if text == "":
                continue
            try:
                convert_sidecar_value(schema, fld, text)
            except ValueError as exc:
                add(n, _SIDECAR + fld, str(exc))

        # participant conflicts
        sub = row.entities.get("sub", "")
        if sub:
            for col, val in row.participant.items():
                if val == "":
                    continue
                prev = participants.setdefault((sub, col), (n, val))
                if prev[1] != val:
                    add(n, _PARTICIPANT + col,
                        f"conflicting value {val!r} for subject {sub!r}: "
                        f"row {prev[0]} has {prev[1]!r}")

        if not row.convert:
            continue

        # datatype / suffix
        if not row.datatype:
            add(n, "DataType", "missing DataType")
            continue
        if not row.suffix:
            add(n, "Suffix", "missing Suffix")
            continue
        if row.datatype == "extra" or row.path is not None:
            continue
        if not schema.is_known(row.datatype, row.suffix) and \
                schema.overlay_source(row.datatype, row.suffix) is None:
            add(n, "DataType",
                f"non-standard datatype/suffix {row.datatype}/{row.suffix}", "warning")
            continue

        if row.datatype == "mrs" and not mrs_hook_installed():
            add(n, "DataType", MISSING_HOOK_MESSAGE, kind="mrs-hook")
        given = _entities_given(row)
        allowed = schema.allowed_entities(row.datatype, row.suffix)
        bad = False
        for key in given:
            if key not in allowed:
                add(n, key, f"entity {key!r} is not allowed for {row.datatype}/{row.suffix}")
                bad = True
        for key, level in allowed.items():
            if level == "required" and key not in given:
                add(n, key, f"missing required entity {key!r} for {row.datatype}/{row.suffix}")
                bad = True
        for key, val in given.items():
            if key not in allowed:
                continue
            try:
                schema.check_label(key, val)
            except ValueError as exc:
                add(n, key, str(exc))
                bad = True
        if bad:
            continue
        try:
            name = planned_filename(row, schema)
        except ValueError as exc:
            add(n, None, str(exc))
            continue
        nkey = (given.get("sub", ""), given.get("ses", ""), row.datatype, name)
        if nkey in seen_names:
            add(n, None, f"file name {name} is also produced by row {seen_names[nkey][0]}")
        else:
            seen_names[nkey] = (n, name)

    from .contextmap import map_name_conflicts  # it imports this module
    studies: Dict[str, int] = {}
    for row in datasheet.rows:
        if row.convert:
            studies.setdefault(row.key[0], row.number)
    for study, text in map_name_conflicts(studies):
        add(studies[study], "Source", text)

    used = set()
    for t in templates or ():
        used.update(_TEMPLATE_RE.findall(t))
    for col in datasheet.custom_columns:
        if col not in used:
            add(None, col, f"custom column {col!r} is not used by any template", "warning")
    return problems
