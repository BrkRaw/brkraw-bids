"""Datasheet -> brkraw context maps (format v3) and metadata specs.

``build_context_maps`` turns the converted rows of a datasheet into one context
map per Source; ``build_metadata_specs`` builds one metadata spec per DataType.
Both only build dictionaries (``write_*`` write them as YAML); they read no raw
data and use only brkraw's public context map format.

Precedence of a value (newest wins): datasheet row > user context map > hook
context map > metadata. It follows from the order of ``__meta__.include``
(fallback map, hook maps, user map) and brkraw's include merge (the newer file's
items first). The fallback map (``_fallback.yaml``) holds the always-true
``{from: <Field>}`` items, so it must be the lowest map of the include list.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import yaml

from .datasheet import Datasheet, Row, convert_sidecar_value
from .paths import FALLBACK_NAME, map_file_name, spec_file_name
from .schema import BidsSchema

__all__ = ["build_context_maps", "write_context_maps", "build_fallback_map", "write_fallback_map", "FALLBACK_NAME", "build_metadata_specs",
           "write_metadata_specs", "missing_required_fields", "source_filename", "hook_files",
           "map_name_conflicts"]

SITE_FIELDS = ("InstitutionName", "DeviceSerialNumber")
SPECS_DIR = Path(__file__).parent / "specs"
TRANSFORMS = Path(__file__).parent / "transforms" / "bids.py"
CHUNK_PREFIX = "chunk_prefix"  # bids field holding "_chunk-" for rows that may get a slice pack chunk

PathLike = Union[str, Path]


# ---------------------------------------------------------------- helpers

def _id(text: str) -> Any:
    text = str(text).strip()
    return int(text) if text.isdigit() else text


def _when(row: Row) -> Dict[str, Any]:
    when: Dict[str, Any] = {"ScanID": _id(row.key[1])}
    if row.key[2] != "":
        when["RecoID"] = _id(row.key[2])
    return when


def _specific_first(rows: Iterable[Row]) -> List[Row]:
    """Rows with a RecoID first: an empty RecoID matches every reco of the scan."""
    return sorted(rows, key=lambda r: r.key[2] == "")  # stable


def _given(row: Row) -> Dict[str, str]:
    return {k: v for k, v in row.entities.items() if v != ""}


def source_filename(source: str, raw_name: Optional[str] = None) -> str:
    """File stem of a Source's map: the source, or the raw root's folder name for "" and "."."""
    if source in ("", "."):
        return raw_name or "study"
    return source.replace("/", "_").replace("\\", "_")


def map_name_conflicts(sources: Iterable[str], raw_name: Optional[str] = None) -> List[Tuple[str, str]]:
    """``(study, sentence)`` for each study whose map would get the file name of an earlier one.

    Names that differ only in upper and lower case are one name on many disks. Without ``raw_name``
    the raw root itself ("" and ".") is not looked at: its folder name is not known then.
    """
    seen: Dict[str, str] = {}
    found: List[Tuple[str, str]] = []
    for source in dict.fromkeys(sources):
        if raw_name is None and source in ("", "."):
            continue
        name = map_file_name(source_filename(source, raw_name))
        first = seen.setdefault(name.casefold(), source)
        if first != source:
            found.append((source, f"studies '{first}' and '{source}' would both get the context map file {name}: "
                                  "rename one of them or convert them into separate datasets"))
    return found


def _kind(row: Row, schema: BidsSchema) -> str:
    if row.datatype == "extra":
        return "extra"
    if schema.is_known(row.datatype, row.suffix):
        return "standard"
    if schema.overlay_source(row.datatype, row.suffix) is not None:
        return "overlay"
    return "nonstandard"


def _chunk_allowed(row: Row, schema: BidsSchema) -> bool:
    """Today's chunk rule: no chunk set by the row, and the schema (or an extra/nonstandard row) allows it."""
    if row.entities.get("chunk", "") != "":
        return False
    if _kind(row, schema) in ("extra", "nonstandard"):
        return True
    return "chunk" in schema.allowed_entities(row.datatype, row.suffix)


def _layout_template(columns: Sequence[str], order: Sequence[str], with_chunk_pack: bool) -> str:
    cols = set(columns) | {"sub"}
    directory = "sub-{bids.sub}"
    stem = "sub-{bids.sub}"
    if "ses" in cols:
        directory += "[/ses-{bids.ses}]"
        stem += "[_ses-{bids.ses}]"
    directory += "/{bids.datatype}"
    for key in order:
        if key in ("sub", "ses"):
            continue
        if key in cols:
            stem += f"[_{key}-{{bids.{key}}}]"
        if key == "chunk" and with_chunk_pack:
            stem += "[{bids.%s}{utils.slicepack}]" % CHUNK_PREFIX
    return f"{directory}/{stem}_{{bids.suffix}}"


def hook_files(schema: BidsSchema) -> Tuple[List[Path], List[Path]]:
    """``(context maps, metadata specs)`` declared by the installed hooks (error-free ones only)."""
    from .hooks import discover
    maps: List[Path] = []
    specs: List[Path] = []
    for m in discover(schema):
        if m.has_error:
            continue
        if m.context_map is not None:
            maps.append(Path(m.context_map).resolve())
        if m.metadata_spec is not None:
            specs.append(Path(m.metadata_spec).resolve())
    return maps, specs


# ---------------------------------------------------------------- context maps

def build_context_maps(
    sheet: Datasheet,
    schema: BidsSchema,
    *,
    keep_site_fields: bool = False,
    includes: Sequence[PathLike] = (),
    fallback: Optional[PathLike] = None,
    map_entities: Sequence[str] = (),
    layout_template: Optional[str] = None,
    on_collision: Optional[str] = None,
) -> Dict[str, dict]:
    """One context map (a dict, ready for YAML) per Source of the converted rows.

    ``includes`` are written to ``__meta__.include`` in the given order (hook
    maps first, then the user map). With ``fallback`` (the path of the map from
    ``build_fallback_map``) that map is included first, below every other map, and the
    generated sidecar lists carry no fallback item; without it each list ends with
    ``{from: <Field>}`` (standalone use). Raises ValueError on a sidecar type error.

    ``map_entities`` are entities a user map may set: they join the file name template.
    ``layout_template`` and ``on_collision`` of a user map replace the generated ones; custom
    columns that template uses as ``{bids.<name>}`` are then written to the map too.
    """
    order = schema.entity_order()
    columns = [c for c in sheet.entity_columns]
    named = columns + [e for e in map_entities if e not in columns]
    custom = [c for c in sheet.custom_columns if f"{{bids.{c}}}" in (layout_template or "").replace(" ", "")]
    by_source: Dict[str, List[Row]] = {}
    for row in sheet.rows:
        if row.convert and not row.embedded:
            by_source.setdefault(row.key[0], []).append(row)
    maps: Dict[str, dict] = {}
    for source, rows in by_source.items():
        rows = _specific_first(rows)
        bids: Dict[str, List[dict]] = {}

        def put(field: str, row: Row, value: str) -> None:
            if value != "":
                bids.setdefault(field, []).append({"when": _when(row), "value": value})

        for row in rows:
            for key in columns:
                put(key, row, row.entities.get(key, ""))
            put("datatype", row, row.datatype)
            put("suffix", row, row.suffix)
            for key in custom:
                put(key, row, row.custom.get(key, ""))
            if _chunk_allowed(row, schema):
                put(CHUNK_PREFIX, row, "_chunk-")
        has_pack = CHUNK_PREFIX in bids
        for must in ("sub", "datatype", "suffix"):
            bids.setdefault(must, [])
        ordered_keys = [k for k in order if k in bids] + [k for k in bids if k not in order]
        namespace = {k: bids[k] for k in ordered_keys}

        sidecar: Dict[str, List[dict]] = {}
        for row in rows:
            for fld, text in row.sidecar.items():
                if text == "":
                    continue
                value = convert_sidecar_value(schema, fld, text)
                sidecar.setdefault(fld, []).append({"when": _when(row), "value": value})
            if ("TaskName" in schema.required_sidecar_fields(row.datatype, row.suffix, entities=_given(row))
                    and row.sidecar.get("TaskName", "").strip() == ""):
                task = row.entities.get("task", "").strip()
                if task:
                    item = {"when": _when(row)}
                    item.update({"from": "bids.task"} if task == row.entities["task"] else {"value": task})
                    sidecar.setdefault("TaskName", []).append(item)
        sidecar_map: Dict[str, Any] = {}
        for fld in sorted(sidecar):
            # no row value: keep the metadata value (inline only without a fallback map)
            sidecar_map[fld] = sidecar[fld] + ([] if fallback is not None else [{"from": fld}])
        if not keep_site_fields:
            for fld in SITE_FIELDS:
                sidecar_map[fld] = sidecar.get(fld, []) + [{"value": None}]

        convert_items: List[dict] = [{"when": _when(r), "value": True} for r in rows]
        convert_items.append({"value": False})

        meta: Dict[str, Any] = {
            "category": "context_map",
            "name": f"brkraw-bids-{source_filename(source)}",
            "version": "1",
            "description": f"Generated by brkraw-bids from a datasheet (source {source or '.'}).",
        }
        chain = ([fallback] if fallback is not None else []) + list(includes)
        if chain:
            meta["include"] = [str(p) for p in chain]
        meta["layout_template"] = layout_template or _layout_template(named, order, has_pack)
        meta["on_collision"] = on_collision or "error"
        cmap: Dict[str, Any] = {"__meta__": meta, "bids": namespace, "convert": convert_items}
        if sidecar_map:
            cmap["sidecar"] = sidecar_map
        maps[source] = cmap
    return maps


def build_fallback_map(sheet: Datasheet, schema: BidsSchema) -> dict:
    """Lowest base map: ``sidecar: {Field: {from: Field}}`` for every sidecar field the sheet sets.

    A field a row does not set keeps the metadata value unless a hook or user map gives one.
    """
    fields = set()
    for row in sheet.rows:
        if not row.convert:
            continue
        fields.update(f for f, t in row.sidecar.items() if t != "")
        if "TaskName" in schema.required_sidecar_fields(row.datatype, row.suffix, entities=_given(row)):
            fields.add("TaskName")
    return {
        "__meta__": {"category": "context_map", "name": "brkraw-bids-fallback", "version": "1",
                     "description": "Generated by brkraw-bids: metadata values kept when no map gives one."},
        "sidecar": {f: [{"from": f}] for f in sorted(fields)},
    }


def write_fallback_map(fmap: dict, dest_dir: PathLike) -> Path:
    """Write ``_fallback.yaml`` into ``dest_dir``; returns the path."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / f"{FALLBACK_NAME}.yaml"
    path.write_text(_dump(fmap), encoding="utf-8")
    return path


def _dump(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, default_flow_style=None, allow_unicode=False, width=100)


def write_context_maps(maps: Dict[str, dict], dest_dir: PathLike, *, raw_name: Optional[str] = None) -> List[Path]:
    """Write ``<source name>.yaml`` per map into ``dest_dir``; returns the paths.

    The source "" or "." is named after ``raw_name`` (the raw root's folder name).
    ``paths.map_file_name`` keeps a study's file apart from our own names. Two studies with one
    file name are a ValueError before anything is written.
    """
    conflicts = map_name_conflicts(maps, raw_name or source_filename(""))
    if conflicts:
        raise ValueError("; ".join(text for _, text in conflicts))
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    paths: List[Path] = []
    for source, cmap in maps.items():
        path = dest / map_file_name(source_filename(source, raw_name))
        path.write_text(_dump(cmap), encoding="utf-8")
        paths.append(path)
    return paths


# ---------------------------------------------------------------- metadata specs

def _flatten_spec(path: Path, stack: Tuple[Path, ...] = ()) -> Tuple[Dict[str, Any], List[str]]:
    """Fields (includes merged, the file's own fields winning) and absolute transform paths of a spec file."""
    path = Path(path).resolve()
    if path in stack:
        raise ValueError(f"circular spec include: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a metadata spec must be a mapping")
    meta = data.get("__meta__") or {}
    fields: Dict[str, Any] = {}
    transforms: List[str] = []

    def paths_of(value: Any) -> List[str]:
        items = [value] if isinstance(value, str) else list(value or [])
        return [str(p if Path(p).is_absolute() else (path.parent / p).resolve()) for p in items]

    transforms.extend(paths_of(meta.get("transforms_source")))
    for inc in paths_of(meta.get("include")):
        sub_fields, sub_tr = _flatten_spec(Path(inc), stack + (path,))
        fields.update(sub_fields)
        transforms.extend(sub_tr)
    fields.update({k: v for k, v in data.items() if k != "__meta__"})
    return fields, transforms


def _base_spec_file(datatype: str) -> Path:
    specific = SPECS_DIR / f"metadata_bids_{datatype}.yaml"
    return specific if specific.is_file() else SPECS_DIR / "metadata_bids_common.yaml"


def _converted_by_datatype(sheet: Datasheet) -> Dict[str, List[Row]]:
    out: Dict[str, List[Row]] = {}
    for row in sheet.rows:
        if row.convert and row.datatype:
            out.setdefault(row.datatype, []).append(row)
    return out


def _wanted_fields(schema: BidsSchema, rows: Sequence[Row]) -> Optional[set]:
    """Fields the schema requires or recommends for the rows' suffixes; None when no row is a known pair."""
    wanted: set = set()
    known = False
    seen = set()
    for row in rows:
        sig = (row.suffix, tuple(sorted(_given(row))))
        if sig in seen:
            continue
        seen.add(sig)
        if _kind(row, schema) in ("standard", "overlay"):
            known = True
            wanted.update(schema.sidecar_fields(
                row.datatype, row.suffix, entities=_given(row), sidecar={k: v for k, v in row.sidecar.items() if v != ""}))
    return wanted if known else None


def _then(rule: Dict[str, Any], transform: str) -> Dict[str, Any]:
    """``rule`` with ``transform`` applied after its own."""
    own = rule.get("transform")
    chain = [] if own is None else [own] if isinstance(own, str) else list(own)
    return {**rule, "transform": chain + [transform]}


def _series_time(rule: Dict[str, Any]) -> Dict[str, Any]:
    """``rule`` for RepetitionTime, replaced by NPro x spoke TR for a SORDINO or ZTE series.

    The rule's own result is the input ``value``, kept for every other scan. A rule made of
    ``inputs`` cannot be nested in another and stays as it is.
    """
    if "inputs" in rule:
        return rule

    def method(key: str) -> Dict[str, Any]:
        return {"sources": [{"file": "method", "key": key}]}

    return {"inputs": {"value": dict(rule), "method": method("Method"), "repetitions": method("PVM_NRepetitions"),
                       "npro": method("NPro"), "spoke_tr": method("PVM_RepetitionTime"),
                       "old_spoke_tr": method("RepetitionTime"),
                       "visu_tr": {"sources": [{"file": "visu_pars", "key": "VisuAcqRepetitionTime"}]}},
            "transform": "series_repetition_time"}


def build_metadata_specs(
    sheet: Datasheet,
    schema: BidsSchema,
    hook_specs: Sequence[PathLike] = (),
) -> Dict[str, dict]:
    """One metadata spec (a dict, ready for YAML) per DataType of the converted rows.

    A field is taken from the packaged bids-base spec of the datatype when the
    schema defines it as a metadata object (a datatype the schema does not know
    keeps every bids-base field; fields the schema does not know are dropped). Fields
    defined by a hook spec are always taken and win over bids-base; a later hook
    spec wins over an earlier one.

    On top of either: an EchoTime of 0 is left out, and the RepetitionTime of a func SORDINO
    or ZTE series is that of a volume.
    """
    hooks: List[Tuple[Dict[str, Any], List[str]]] = [_flatten_spec(Path(p)) for p in hook_specs]
    specs: Dict[str, dict] = {}
    for datatype, rows in _converted_by_datatype(sheet).items():
        base_fields, transforms = _flatten_spec(_base_spec_file(datatype))
        wanted = _wanted_fields(schema, rows)
        fields: Dict[str, Any] = {k: v for k, v in base_fields.items() if wanted is None or schema.metadata_field(k) is not None}
        for hook_fields, hook_tr in hooks:
            fields.update(hook_fields)
            transforms = transforms + hook_tr
        if "EchoTime" in fields:
            fields["EchoTime"] = _then(fields["EchoTime"], "omit_zero_time")
        if datatype == "func" and "RepetitionTime" in fields:
            fields["RepetitionTime"] = _series_time(fields["RepetitionTime"])
        unique: List[str] = []
        for t in transforms:
            if t not in unique:
                unique.append(t)
        meta: Dict[str, Any] = {
            "name": f"metadata_bids_{datatype}",
            "version": "1",
            "description": f"Generated by brkraw-bids: BIDS sidecar fields for {datatype}.",
            "category": "metadata_spec",
        }
        if unique:
            meta["transforms_source"] = unique
        specs[datatype] = {"__meta__": meta, **fields}
    return specs


def write_metadata_specs(specs: Dict[str, dict], dest_dir: PathLike) -> List[Path]:
    """Write ``metadata_bids_<datatype>.yaml`` per spec into ``dest_dir``; returns the paths."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    paths: List[Path] = []
    for datatype, spec in specs.items():
        path = dest / spec_file_name(datatype)
        path.write_text(_dump(spec), encoding="utf-8")
        paths.append(path)
    return paths


def missing_required_fields(
    sheet: Datasheet,
    schema: BidsSchema,
    specs: Dict[str, dict],
) -> List[Tuple[int, str, str, List[str]]]:
    """Required sidecar fields no source defines: ``(row number, datatype, suffix, fields)``.

    A field is defined by the datatype's metadata spec, a ``sidecar:<Field>``
    cell of the row, or (TaskName) the row's ``task`` entity. Fields a user or
    hook context map would add are not known here.
    """
    out: List[Tuple[int, str, str, List[str]]] = []
    for row in sheet.rows:
        if not row.convert or row.datatype in ("", "extra") or _kind(row, schema) not in ("standard", "overlay"):
            continue
        defined = (set(specs.get(row.datatype, {})) - {"__meta__"}) | {k for k, v in row.sidecar.items() if v != ""}
        if row.entities.get("task", "").strip():
            defined.add("TaskName")
        # schema rules such as "VolumeTiming unless RepetitionTime" look at which fields the sidecar will hold
        missing = [f for f in schema.required_sidecar_fields(
                       row.datatype, row.suffix, entities=_given(row), sidecar={k: None for k in defined})
                   if f not in defined]
        if missing:
            out.append((row.number, row.datatype, row.suffix, missing))
    return out
