"""Helper: ParaVision raw dataset -> datasheet (create or append).

Reads studies with brkraw core and writes a datasheet in the format read by
``brkraw_bids.datasheet``. It converts nothing and writes nothing but
``out_path``. Unknown methods are never guessed: they get empty
DataType/Suffix, ``Convert=no`` and a TODO note.
"""

from __future__ import annotations

import csv
import datetime as _dt
import io
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from .datasheet import FIXED_COLUMNS, convert_enabled
from .schema import BidsSchema, apply_overlays, load_bids_schema

__all__ = ["HelperResult", "METHOD_MAP", "helper"]

# method name (vendor prefix removed, lower case) -> (DataType, Suffix)
METHOD_MAP: Dict[str, Tuple[str, str]] = {
    "epi": ("func", "bold"),
    "dtiepi": ("dwi", "dwi"),
    "dtistandard": ("dwi", "dwi"),
    "flash": ("anat", "T1w"),
    "rare": ("anat", "T2w"),
    "turborare": ("anat", "T2w"),
    "mge": ("anat", "MEGRE"),
    "msme": ("anat", "MESE"),
    "fieldmap": ("fmap", "fieldmap"),
    "press": ("mrs", "svs"),
    "steam": ("mrs", "svs"),
    "slaser": ("mrs", "svs"),
}
_LOCALIZER_WORDS = ("localizer", "tripilot")
_ARCHIVE_SUFFIXES = (".zip", ".pvdatasets")
_MISSING = "source missing"


@dataclass
class HelperResult:
    rows_appended: List[Dict[str, str]] = field(default_factory=list)
    rows_missing: List[Tuple[str, str, str]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def _clean_label(entity: str, value: Any, warns: List[str]) -> str:
    text = "" if value is None else str(value).strip()
    cleaned = re.sub(r"[^A-Za-z0-9]", "", text)
    if cleaned != text:
        warns.append(f"{entity} {text!r} -> {cleaned!r}")
    return cleaned


def _dig(info: Any, *path: str) -> Any:
    """Read info[a][b] or info['a.b'] (both shapes occur)."""
    if not hasattr(info, "get"):
        return None
    cur = info.get(path[0])
    if len(path) == 1:
        return cur
    if hasattr(cur, "get") and cur.get(path[1]) is not None:
        return cur.get(path[1])
    return info.get(".".join(path))


def _load(path: Path):
    import brkraw
    return brkraw.load(str(path))


def _candidates(raw_root: Path) -> List[Path]:
    out = []
    for child in sorted(raw_root.iterdir()):
        if child.name.startswith("."):
            continue
        if child.is_dir() or child.suffix.lower() in _ARCHIVE_SUFFIXES:
            out.append(child)
    return out


def _discover(raw_root: Path, warns: List[str]) -> List[Tuple[str, Any]]:
    """Return (Source, loader) pairs; a failing path is a warning."""
    if raw_root.is_dir():
        try:
            single = _load(raw_root)
            if len(single.avail):
                return [(".", single)]
        except Exception:
            pass
        found = []
        for cand in _candidates(raw_root):
            rel = cand.relative_to(raw_root).as_posix()
            try:
                found.append((rel, _load(cand)))
            except Exception as exc:
                warns.append(f"cannot open {rel}: {exc}")
        return found
    try:
        return [(".", _load(raw_root))]
    except Exception as exc:
        warns.append(f"cannot open {raw_root}: {exc}")
        return []


def _classify(method: str) -> Tuple[str, str, str, str]:
    """Return (datatype, suffix, convert, note) for a method name."""
    base = method.strip().strip("<>").strip()
    if ":" in base:
        base = base.partition(":")[2].strip()
    low = base.lower()
    if any(w in low for w in _LOCALIZER_WORDS):
        return "", "", "no", "localizer"
    hit = METHOD_MAP.get(low)
    if hit:
        return hit[0], hit[1], "yes", ""
    return "", "", "no", f"TODO classify ({base})"


def _study_rows(source: str, loader: Any, schema: BidsSchema,
                warns: List[str]) -> List[Dict[str, str]]:
    prefix = f"{source}: " if source != "." else ""
    try:
        sinfo = loader.info("study", as_dict=True) or {}
    except Exception as exc:
        sinfo = {}
        warns.append(f"{prefix}study info unavailable: {exc}")
    sub_raw = _dig(sinfo, "Subject", "ID") or _dig(sinfo, "Subject", "Name") or ""
    ses_raw = _dig(sinfo, "Study", "ID") or ""
    lw: List[str] = []
    sub = _clean_label("sub", sub_raw, lw) if sub_raw else ""
    ses = _clean_label("ses", ses_raw, lw) if ses_raw else ""
    warns.extend(prefix + w for w in lw)
    if not sub:
        warns.append(f"{prefix}no usable subject id")
    for ent, val in (("sub", sub), ("ses", ses)):
        if val:
            try:
                schema.check_label(ent, val)
            except ValueError as exc:
                warns.append(f"{prefix}{exc}")

    rows: List[Dict[str, str]] = []
    for sid in sorted(loader.avail):
        scan = loader.avail[sid]
        try:
            sc = loader.info("scan", scan_id=sid, as_dict=True)[sid]
            method = str(sc.get("MethodBase") or sc.get("Method") or "")
        except Exception as exc:
            warns.append(f"{prefix}scan {sid} skipped: {exc}")
            continue
        dt, suffix, convert, note = _classify(method)
        if dt and not schema.is_known(dt, suffix) and schema.overlay_source(dt, suffix) is None:
            warns.append(f"{prefix}scan {sid}: {dt}/{suffix} unknown to the schema")
        recos = sorted(getattr(scan, "avail", {}) or []) or [1]
        for i, rid in enumerate(recos):
            r_convert, r_note = convert, note
            if i > 0:
                r_convert = "no"
                r_note = (f"reco {rid}: extra reconstruction; "
                          "to include set Convert=yes and a rec label")
            rows.append({
                "Source": source, "ScanID": str(sid), "RecoID": str(rid),
                "DataType": dt, "Suffix": suffix, "Convert": r_convert, "Note": r_note,
                "sub": sub, "ses": ses, "run": "",
            })
    return rows


def _run_key(r: Dict[str, str], entity_cols: Sequence[str]) -> tuple:
    return (r.get("sub", ""), r.get("ses", ""), r.get("DataType", ""), r.get("Suffix", ""),
            tuple(r.get(c, "") for c in entity_cols if c != "run"))


def _number_runs(rows: List[Dict[str, str]], entity_cols: Sequence[str],
                 base: Optional[Dict[tuple, int]] = None) -> None:
    """Number runs per group; ``base`` holds runs already used in an existing sheet."""
    base = base or {}
    groups: Dict[tuple, List[Dict[str, str]]] = {}
    for r in rows:
        if r["Convert"] != "yes" or not r["DataType"]:
            continue
        key = _run_key(r, entity_cols)
        groups.setdefault(key, []).append(r)
    for members in groups.values():
        start = base.get(_run_key(members[0], entity_cols), 0)
        if len(members) > 1 or start:
            members.sort(key=lambda r: (int(r["ScanID"]),
                                        int(r["RecoID"]) if r["RecoID"].isdigit() else 0))
            for i, r in enumerate(members, start=start + 1):
                r["run"] = str(i)


def _flag_missing(rows: List[Dict[str, str]], loaders: Dict[str, Any],
                  entity_cols: Sequence[str], schema: BidsSchema,
                  warns: List[str]) -> None:
    """Append ``missing required: ...`` to the Note of rows whose sidecar lacks fields."""
    from .convert import planned_sidecar
    from .datasheet import Row
    for r in rows:
        dt, suffix = r.get("DataType", ""), r.get("Suffix", "")
        if r.get("Convert") != "yes" or not dt or not schema.is_known(dt, suffix):
            continue
        loader = loaders.get(r["Source"])
        if loader is None:
            continue
        ents = {c: r[c] for c in entity_cols if r.get(c, "") != ""}
        try:
            reco = int(r["RecoID"]) if r["RecoID"] != "" else None
            row = Row(number=0, raw={}, key=(r["Source"], r["ScanID"], r["RecoID"]),
                      entities=ents, participant={}, sidecar={}, custom={},
                      datatype=dt, suffix=suffix, convert_text="yes")
            sidecar = planned_sidecar(loader, row, schema, int(r["ScanID"]), reco)
            fields = schema.required_sidecar_fields(
                dt, suffix, entities=ents, sidecar=sidecar)
        except Exception:
            continue
        missing = [f for f in fields if f != "TaskName" and sidecar.get(f) is None]
        if not missing:
            continue
        text = "missing required: " + ", ".join(missing)
        r["Note"] = f"{r['Note']}; {text}" if r.get("Note") else text
        warns.append(f"{r['Source']}/{r['ScanID']}/{r['RecoID']}: {text}")


def _split(text: str, delim: str) -> List[Tuple[List[str], List[str]]]:
    """Split text into (physical lines, cells) per csv record."""
    lines = text.splitlines(keepends=True)
    reader = csv.reader(iter(lines), delimiter=delim)
    out = []
    prev = 0
    for cells in reader:
        now = reader.line_num
        out.append((lines[prev:now], cells))
        prev = now
    return out


def _fmt(cells: Sequence[str], delim: str, eol: str) -> str:
    buf = io.StringIO()
    csv.writer(buf, delimiter=delim, lineterminator=eol).writerow(list(cells))
    return buf.getvalue()


def _ends_eol(text: str) -> bool:
    return text.endswith(("\n", "\r"))


def helper(
    raw_root: Union[str, Path],
    out_path: Union[str, Path],
    *,
    extra_entities: Iterable[str] = (),
    overwrite: bool = False,
    dry_run: bool = False,
    schema: Optional[BidsSchema] = None,
    overlays: Optional[List[Any]] = None,
) -> HelperResult:
    """Write (or extend) a datasheet for the studies under ``raw_root``.

    Returns the rows appended, the keys of rows marked "source missing" and
    the warnings. With ``dry_run`` nothing is written.
    """
    root = Path(raw_root)
    out = Path(out_path)
    ext = out.suffix.lower()
    if ext not in (".csv", ".tsv"):
        raise ValueError(f"unsupported datasheet extension {out.suffix!r} (use .csv or .tsv)")
    delim = "," if ext == ".csv" else "\t"
    if schema is None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            schema = load_bids_schema()
    schema = apply_overlays(schema, overlays)
    order = schema.entity_order()
    extras = list(extra_entities)
    for e in extras:
        if e not in order:
            raise ValueError(f"unknown entity {e!r}")
    if not root.exists():
        raise FileNotFoundError(f"raw root not found: {root}")

    res = HelperResult()
    rows: List[Dict[str, str]] = []
    loaders: Dict[str, Any] = {}
    for source, loader in _discover(root, res.warnings):
        loaders[source] = loader
        rows.extend(_study_rows(source, loader, schema, res.warnings))

    wanted = {"sub", "ses", "run", *extras}
    if any(r["DataType"] == "func" for r in rows):
        wanted.add("task")
    entity_cols = [e for e in order if e in wanted]
    for r in rows:
        for c in entity_cols:
            r.setdefault(c, "")

    if not (out.exists() and not overwrite):
        _number_runs(rows, entity_cols)
        _flag_missing(rows, loaders, entity_cols, schema, res.warnings)
        res.rows_appended = rows
        if not dry_run:
            headers = list(FIXED_COLUMNS) + entity_cols
            buf = io.StringIO()
            w = csv.writer(buf, delimiter=delim, lineterminator="\n")
            w.writerow(headers)
            for r in rows:
                w.writerow([r.get(h, "") for h in headers])
            out.write_text(buf.getvalue(), encoding="utf-8", newline="")
        return res

    # ---- append mode: keep every existing line, add new rows at the end
    recs = _split(out.read_bytes().decode("utf-8"), delim)
    if not recs:
        raise ValueError(f"{out}: empty datasheet (no header row)")
    headers = [h.strip().lstrip("﻿") for h in recs[0][1]]
    col = {h: i for i, h in enumerate(headers)}
    for need in ("Source", "ScanID", "RecoID"):
        if need not in col:
            raise ValueError(f"{out}: missing column {need!r}")
    eol = "\r\n" if recs[0][0][-1].endswith("\r\n") else "\n"
    today = _dt.date.today().isoformat()
    note_i = col.get("Note")

    known = set()
    used: Dict[tuple, int] = {}
    pieces: List[str] = []
    for lines, cells in recs[1:]:
        cells = list(cells) + [""] * (len(headers) - len(cells))
        key = tuple(cells[col[c]].strip() for c in ("Source", "ScanID", "RecoID"))
        known.add(key)
        ex = {c: cells[col[c]].strip() if c in col else ""
              for c in ("sub", "ses", "DataType", "Suffix", *entity_cols)}
        if ex["DataType"] and (convert_enabled(cells[col["Convert"]])
                               if "Convert" in col else True):
            ek = _run_key(ex, entity_cols)
            rn = ex.get("run", "")
            used[ek] = max(used.get(ek, 0) + (0 if rn.isdigit() else 1),
                           int(rn) if rn.isdigit() else 0)
        gone = bool(key[0]) and not (root / key[0]).exists()
        if gone and note_i is None:
            res.warnings.append(f"row {key}: source missing but there is no Note column")
        if gone and note_i is not None and _MISSING not in cells[note_i]:
            res.rows_missing.append(key)
            old = cells[note_i]
            cells[note_i] = f"{old}; {_MISSING}" if old.strip() else _MISSING
            last = lines[-1]
            line_eol = "\r\n" if last.endswith("\r\n") else ("\n" if last.endswith("\n") else "")
            pieces.append(_fmt(cells[:len(headers)], delim, "").rstrip("\r\n") + line_eol)
        else:
            pieces.append("".join(lines))

    fresh = [r for r in rows if (r["Source"], r["ScanID"], r["RecoID"]) not in known]
    _number_runs(fresh, entity_cols, used)
    _flag_missing(fresh, loaders, entity_cols, schema, res.warnings)
    dropped = set()
    new_lines: List[str] = []
    for r in fresh:
        r = dict(r)
        r["Note"] = f"new {today}" + (f"; {r['Note']}" if r["Note"] else "")
        dropped.update(k for k, v in r.items() if k not in col and v != "")
        res.rows_appended.append(r)
        new_lines.append(_fmt([r.get(h, "") if (h in FIXED_COLUMNS or h in entity_cols) else ""
                               for h in headers], delim, eol))
    for k in sorted(dropped):
        res.warnings.append(f"column {k!r} not in the existing header; values dropped")

    if not dry_run and (new_lines or res.rows_missing):
        head = "".join(recs[0][0])
        body = "".join(pieces)
        if new_lines:
            if not body and not _ends_eol(head):
                head += eol
            elif body and not _ends_eol(body):
                body += eol
        out.write_bytes((head + body + "".join(new_lines)).encode("utf-8"))
    return res
