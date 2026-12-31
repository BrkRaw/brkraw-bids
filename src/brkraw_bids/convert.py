"""Execute a brkraw-bids conversion plan and write the BIDS root.

``convert`` reads a datasheet, builds the plan (``brkraw_bids.plan``), compares
it with the recorded state and writes the outputs with brkraw core. Nothing is
written outside ``bids_root`` and raw data is never modified. Every write goes
to a temporary file in the target folder and is moved into place with
``os.replace``.
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tempfile
import warnings
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from . import __version__
from .contextmap import (SITE_FIELDS, build_context_maps, build_fallback_map, build_metadata_specs,
                         hook_files, write_context_maps, write_fallback_map, write_metadata_specs)
from .datasheet import Datasheet, Problem, Row, convert_sidecar_value, read_datasheet
from .mrs import MISSING_HOOK_MESSAGE, mrs_hook_installed, scan_datatype_error, stored_reference
from .options import (HEADER, SELECTION, Options, brkraw_kwargs, hook_left_out, hook_name, in_force,
                      judge_scan, load_options, plain, replaced_selection, resolved_preset, twice, with_reference)
from .paths import CODE_RELDIR, FALLBACK_NAME, OPTIONS_FILE, spec_file_name
from .plan import (STATE_RELPATH, STATE_VERSION, Plan, PlanError, PlanItem, PlannedOutput, load_state,
                   make_plan)
from .schema import BidsSchema, apply_overlays, load_bids_schema
from .sordino import lacks_npro
from .usermap import (References, Told, apply_user_map, map_entities, map_layout, name_the_map, needs_scans,
                      unread_everywhere)

__all__ = ["ContextMapMismatch", "ConvertResult", "IncompleteError", "RawContentError", "convert",
           "planned_sidecar", "spec_version"]

SPECS_DIR = Path(__file__).parent / "specs"
STATE_DIR = ".brkraw-bids"
HASH_FORMAT = 2  # no key = 0.1.0 whole-Source map hash; 2 = per-scan map hash
REPORT_RELPATH = ".brkraw-bids/report.json"
REPORT_VERSION = 1
OPTIONS_RELPATH = f"{CODE_RELDIR}/{OPTIONS_FILE}"
# state key: path under code/brkraw-bids -> [sha256 of what brkraw-bids wrote there]; the old and the new one
# while a file is being renewed
CODE_FILES = "code_files"
OURS, ABSENT, THEIRS = "ours", "absent", "theirs"
_EXISTING = ("skip", "overwrite", "ask")


@dataclass
class ConvertResult:
    written: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    skip_reasons: Dict[str, str] = field(default_factory=dict)
    pruned: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    items: List[PlanItem] = field(default_factory=list)
    # outputs missing required sidecar fields: {"path", "missing", "key"}
    incomplete: List[Dict[str, Any]] = field(default_factory=list)
    # planned relpath -> chunk image files written (scans with several slice packs)
    chunks: Dict[str, List[str]] = field(default_factory=dict)
    # preset files read, lowest first, and planned relpath -> the conversion options in force
    presets: List[str] = field(default_factory=list)
    options: Dict[str, Dict[str, Any]] = field(default_factory=dict)


class IncompleteError(ValueError):
    """Outputs lack required sidecar fields and ``allow_incomplete`` is not set.

    ``items`` lists ``(row number, output relpath, missing field names)``.
    """

    def __init__(self, items: List[Tuple[int, str, List[str]]], nodata: Optional[Iterable[str]] = None,
                 names: Optional[Iterable[str]] = None) -> None:
        self.items = items
        self.nodata = set(nodata or ())
        self.names = set(names or ()) & {i[1] for i in items}  # outputs whose file name breaks a BIDS rule
        super().__init__("\n".join(self.lines()))

    def lines(self) -> List[str]:
        """The refusal text: header, one aligned line per output, then the fix hint."""
        n = len(self.items)
        data = [i for i in self.items if i[1] in self.nodata]
        side = n - len(data)
        if self.names:
            head = f"{n} output(s) do not follow BIDS or cannot be converted; nothing was written"
            fix = ("fix: change the context map or the rows, or pass --allow-incomplete to write what can be written "
                   "and list it in .bidsignore")
        elif not data:
            head = f"{n} output(s) miss required sidecar fields; nothing was written"
            fix = ("fix: fill the field in a sidecar:<Field> column, set the row's DataType to extra, "
                   "or pass --allow-incomplete to write the outputs and list them in .bidsignore")
        elif not side:
            head = f"{n} output(s) cannot be converted; nothing was written"
            fix = "fix: remove these rows, or pass --allow-incomplete to skip them"
        else:
            head = (f"{n} output(s) cannot be written ({side} miss required sidecar fields, "
                    f"{len(data)} cannot be converted); nothing was written")
            fix = ("fix: for missing sidecar fields fill a sidecar:<Field> column or set the row's DataType "
                   "to extra; remove the rows that cannot be converted; or pass --allow-incomplete")
        nw = max(len(str(i[0])) for i in self.items)
        pw = max(len(i[1]) for i in self.items)
        out = [head]
        for num, rel, miss in self.items:
            why = ", ".join(miss) if rel in self.nodata or rel in self.names else "missing: " + ", ".join(miss)
            out.append(f"  row {num:>{nw}}  {rel:<{pw}}  {why}")
        out.append(fix)
        return out


class ScanMismatchError(ValueError):
    """Rows whose DataType does not match their scan (MRS guard); nothing is written."""

    def __init__(self, errors: List[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


class ContextMapMismatch(RuntimeError):
    """Internal error: the generated context map disagrees with the plan of a datasheet row."""


def spec_version() -> str:
    """Fingerprint of the packaged metadata specs (recorded per output in the state)."""
    h = hashlib.sha256()
    for p in sorted(SPECS_DIR.glob("metadata_bids_*.yaml")):
        h.update(p.name.encode("utf-8"))
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


# ---------------------------------------------------------------- atomic writes

def _new_tmp(path: Path) -> Path:
    """Create an empty temporary file beside ``path`` under a name nothing has, with the mode of any new file.

    ``tempfile.mkstemp`` would do, but for its mode 0600, which the written file would keep.
    """
    number, name = 0, f".tmp-{os.getpid()}-{path.name}"
    while True:
        tmp = path.with_name(name)
        if not os.path.lexists(tmp):
            try:
                os.close(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))
                return tmp
            except FileExistsError:  # taken since the look
                pass
        number += 1
        name = f".tmp-{os.getpid()}-{number}-{path.name}"


def _read_only_file(path: Path) -> Optional[os.stat_result]:
    """``lstat`` of a regular file at ``path`` that its owner cannot write; None for anything else, a link included."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISREG(found.st_mode) and not found.st_mode & stat.S_IWUSR:
        return found
    return None


def _chmod_same_file(path: Path, file: os.stat_result, mode: int) -> bool:
    """``os.chmod`` only while ``path`` is still the regular file ``file``; a link or another file is left alone."""
    try:
        now = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(now.st_mode) or (now.st_dev, now.st_ino) != (file.st_dev, file.st_ino):
        return False
    os.chmod(path, mode)  # a swap between the lstat and this call is an accepted remaining risk
    return True


def _replace(tmp: Path, path: Path, read_only: Optional[os.stat_result]) -> None:
    """``os.replace``, also over a read-only file on Windows, which refuses that with PermissionError."""
    try:
        os.replace(tmp, path)
    except PermissionError:
        if read_only is None:
            raise
        mode = stat.S_IMODE(read_only.st_mode)
        if not _chmod_same_file(path, read_only, mode | stat.S_IWUSR):
            raise
        try:
            os.replace(tmp, path)
        except BaseException:
            _chmod_same_file(path, read_only, mode)
            raise


def _atomic(path: Path, writer: Callable[[Path], None]) -> None:
    """Write ``path`` through a temporary file; a read-only file stays read-only after it is replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _new_tmp(path)
    try:
        writer(tmp)
        read_only = _read_only_file(path)
        written = os.lstat(tmp)
        _replace(tmp, path, read_only)
    except BaseException:
        tmp.unlink(missing_ok=True)  # ours: _new_tmp made it, and it was not moved
        raise
    if read_only is not None:
        _chmod_same_file(path, written, stat.S_IMODE(read_only.st_mode))


def _write_image(image: Any, target: Path) -> List[Path]:
    """Write ``image`` under its final name in a private temp folder, then move every
    file the writer made (image and same-stem siblings such as .bval/.bvec) into place.
    Returns the final paths of the moved files."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp(prefix=".tmp-", dir=str(target.parent)))
    moved: List[Path] = []
    try:
        image.to_filename(str(tmpdir / target.name))
        made = sorted(tmpdir.iterdir(), key=lambda q: (q.name != target.name, q.name))
        for f in made:
            if f.is_file():
                dest = target.parent / f.name
                os.replace(f, dest)
                moved.append(dest)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return moved


def _write_text(path: Path, text: str) -> None:
    _atomic(path, lambda tmp: tmp.write_text(text, encoding="utf-8", newline=""))


def _json_default(obj: Any) -> Any:
    if hasattr(obj, "tolist"):
        return obj.tolist()
    if hasattr(obj, "item"):
        return obj.item()
    raise TypeError(f"not JSON serializable: {type(obj).__name__}")


def _dump_json(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False,
                      default=_json_default) + "\n"


# ---------------------------------------------------------------- context map

def _given(row: Row) -> Dict[str, Any]:
    return {k: v for k, v in row.entities.items() if v is not None and str(v) != ""}


def _flat(values: Any, prefix: str = "") -> Dict[str, Any]:
    """{"bids": {"sub": "01"}} -> {"bids.sub": "01"} (nested mappings only)."""
    out: Dict[str, Any] = {}
    for key, value in values.items():
        name = f"{prefix}{key}"
        if hasattr(value, "items"):
            out.update(_flat(value, f"{name}."))
        else:
            out[name] = value
    return out


def _scan_plan(run: "_Run", raw: Path, row: Row) -> Tuple[Dict[str, Any], Any]:
    """``(info, ScanPlan)`` of a row from brkraw's context map engine (cached per row key).

    ``info`` comes from the same source brkraw's own convert hands to ``plan_scan``;
    the metadata is read with the generated metadata spec of the row's DataType.
    """
    cached = row.key + (row.datatype,)
    if cached in run.scan_plans:
        return run.scan_plans[cached]
    from brkraw.core import layout as layout_core
    from brkraw.specs.context_map import plan_scan
    scan = int(row.key[1])
    reco = int(row.key[2]) if row.key[2] != "" else None
    loader = run.loader(raw, row.key[0])
    info, _ = layout_core.load_layout_info_parts(loader, scan, reco_id=reco)
    meta = loader.get_metadata(scan, reco, spec=run.spec_files[row.datatype])
    plan = plan_scan(info, run.cmaps[row.key[0]], scan_id=scan, reco_id=reco,
                     metadata=dict(meta) if meta else {})
    run.scan_meta[cached] = dict(meta) if meta else {}
    run.scan_plans[cached] = (info, plan)
    return info, plan


def _plan_sidecar(plan: Any, row: Optional[Row] = None, schema: Optional[BidsSchema] = None) -> Dict[str, Any]:
    side = {k: v for k, v in plan.sidecar.items() if v is not None}
    if row is not None and row.embedded:
        # the embedded water reference shares the scan's metadata, but its own row decides the rest
        side["WaterSuppression"] = False
        for fld, text in row.sidecar.items():
            if text != "":
                side[fld] = convert_sidecar_value(schema, fld, text)
    if row is not None and row.part is not None:
        from brkraw.cli.commands.convert import _sidecar_for_part
        if row.part.get("bids", {}).get("task") and "TaskName" in side and not row.sidecar.get("TaskName"):
            side["TaskName"] = row.entities["task"]
        side = {k: v for k, v in _sidecar_for_part(replace(plan, sidecar=side), row.part).items() if v is not None}
    return side


def _rendered(run: "_Run", row: Row, info: Dict[str, Any], plan: Any, slicepack: Optional[int]) -> str:
    from brkraw.specs.context_map.output import render_template, utils_values
    values = _flat(info)
    if row.part is not None:
        from brkraw.cli.commands.convert import _namespaces_for_part
        values.update(_flat(_namespaces_for_part(plan, row.part)))
    else:
        values.update(_flat(plan.namespaces))
    values.update(utils_values(slicepack=slicepack, split=row.part_no))
    text, _ = render_template(run.cmaps[row.key[0]]["__meta__"]["layout_template"], values)
    return text


def _verify_paths(run: "_Run", row: Row, info: Dict[str, Any], plan: Any,
                  targets: List[PlannedOutput], packed: bool) -> None:
    """The context map must render exactly the planned image path of every target."""
    if not plan.convert:
        raise ContextMapMismatch(
            f"row {row.number} (scan {row.key[1]}): the context map skips a row the datasheet converts")
    if not run.exact_names or (row.pack_paths and not packed):
        return  # a counter or a collision suffix is added after rendering; pack names are compared when written
    for idx, tgt in enumerate(targets):
        text = _rendered(run, row, info, plan, idx + 1 if packed else None)
        if f"{text}.nii.gz" != tgt.relpath and f"{_clean_name(text)}.nii.gz" != tgt.relpath:
            raise ContextMapMismatch(
                f"row {row.number} (scan {row.key[1]}): the context map renders {text}.nii.gz "
                f"but the plan has {tgt.relpath}")


def _clean_name(text: str) -> str:
    from brkraw.cli.commands.convert import _sanitize_filename
    return _sanitize_filename(text).replace("\\", "/")


def planned_sidecar(loader: Any, row: Row, schema: BidsSchema, scan: int, reco: Optional[int],
                    keep_site_fields: bool = True) -> Dict[str, Any]:
    """The sidecar brkraw's context map engine plans for one row (maps generated for that row alone).

    Used by the helper's missing-field check; nothing is written outside a temporary folder.
    """
    from brkraw.core import layout as layout_core
    from brkraw.specs.context_map import load_context_map, plan_scan
    sheet = Datasheet(path=None, headers=[], rows=[row], entity_columns=sorted(_given(row)))
    with tempfile.TemporaryDirectory(prefix="brkraw-bids-") as tmp:
        work = Path(tmp)
        fallback = write_fallback_map(build_fallback_map(sheet, schema), work)
        maps = build_context_maps(sheet, schema, keep_site_fields=keep_site_fields, fallback=fallback)
        specs = build_metadata_specs(sheet, schema)
        (cpath,) = write_context_maps(maps, work)
        write_metadata_specs(specs, work)
        cmap = load_context_map(cpath)
        info, _ = layout_core.load_layout_info_parts(loader, scan, reco_id=reco)
        meta = loader.get_metadata(scan, reco, spec=work / spec_file_name(row.datatype))
        plan = plan_scan(info, cmap, scan_id=scan, reco_id=reco, metadata=dict(meta) if meta else {})
    return _plan_sidecar(plan)


def _context_error(row: Row, exc: Exception) -> ValueError:
    return ValueError(f"context map, scan {row.key[1]} ({row.key[0]}): {exc}")


def _prepare_maps(run: "_Run", sheet: Datasheet, raw: Path, workdir: Path,
                  user_map: Optional[Path], use_hooks: bool, *, plan_sheet: Optional[Datasheet] = None,
                  user: Optional[Dict[str, Any]] = None) -> None:
    """Generate the context maps and metadata specs of the sheet into ``workdir`` and load them.

    ``user`` is the loaded user map when it decides names; ``plan_sheet`` then holds the rows
    as the map names them (their DataType decides the metadata spec).
    """
    from brkraw.specs.context_map import ContextMapError, load_context_map
    hook_maps, hook_specs = hook_files(run.schema) if use_hooks else ([], [])
    includes = list(hook_maps) + ([user_map] if user_map is not None else [])
    fallback_path = write_fallback_map(build_fallback_map(sheet, run.schema), workdir)
    maps = build_context_maps(sheet, run.schema, keep_site_fields=run.keep_site_fields, includes=includes,
                              fallback=fallback_path,
                              **({"map_entities": map_entities(user, run.schema), **map_layout(user)} if user else {}))
    specs = build_metadata_specs(plan_sheet or sheet, run.schema, hook_specs)
    map_paths = write_context_maps(maps, workdir, raw_name=raw.resolve().name)
    spec_paths = write_metadata_specs(specs, workdir)
    run.generated = [fallback_path] + map_paths + spec_paths
    run.fallback_path = fallback_path
    fallback_hash = _file_hash(fallback_path)
    run.maps = maps
    include_hashes = [_file_hash(Path(p)) for p in includes]
    run.shared_hash = _digest(fallback_hash, *include_hashes)
    for source, cmap in maps.items():
        # 0.1.0 state records hold this whole-source fingerprint (no hash_format key)
        run.legacy_source_hash[source] = _digest(_without_include(cmap), fallback_hash, *include_hashes)
        run.source_hash[source] = _digest(_without_include(cmap), run.shared_hash)
    for datatype, spec in specs.items():
        transforms = [_file_hash(Path(t)) for t in (spec["__meta__"].get("transforms_source") or [])]
        run.datatype_hash[datatype] = _digest(spec, *transforms)
    for (source, _), path in zip(maps.items(), map_paths):
        try:
            run.cmaps[source] = load_context_map(path)
        except ContextMapError as exc:
            raise ValueError(f"context map for source {source or '.'}: {exc}") from exc
    for datatype in specs:
        run.spec_files[datatype] = workdir / spec_file_name(datatype)


def _digest(*parts: Any) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8") if isinstance(part, str) else json.dumps(part, sort_keys=True, default=str).encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _without_include(cmap: Dict[str, Any]) -> Dict[str, Any]:
    """The map without ``__meta__.include`` (those paths change per run; their contents are hashed apart)."""
    meta = {k: v for k, v in cmap["__meta__"].items() if k != "include"}
    return {**cmap, "__meta__": meta}


def _scan_view(cmap: Dict[str, Any], scan_id: Any) -> Dict[str, Any]:
    """The part of a generated map that can apply to one scan.

    Items of other scans (``when: {ScanID: ...}``) are left out, and so are fields with no
    item left, so a row added for another scan of the same Source does not change the view
    of this scan.
    """
    def keep(item: Any) -> bool:
        when = item.get("when") if isinstance(item, dict) else None
        return not when or when.get("ScanID") == scan_id

    view: Dict[str, Any] = {}
    for name, value in _without_include(cmap).items():
        if name in ("bids", "sidecar") and isinstance(value, dict):
            fields = {f: [i for i in items if keep(i)] for f, items in value.items()}
            view[name] = {f: items for f, items in fields.items() if items}
        elif name == "convert" and isinstance(value, list):
            view[name] = [i for i in value if keep(i)]
        else:
            view[name] = value
    return view


def _row_source_hash(run: "_Run", row: Row) -> str:
    """Fingerprint of the generated map (with its included files) as it applies to the row's scan."""
    key = (row.key[0], row.key[1])
    if key not in run.row_source_hash:
        cmap = run.maps.get(row.key[0])
        if cmap is None:
            run.row_source_hash[key] = run.source_hash.get(row.key[0], "")
        else:
            scan_id = int(row.key[1]) if row.key[1].isdigit() else row.key[1]
            run.row_source_hash[key] = _digest(_scan_view(cmap, scan_id), run.shared_hash)
    return run.row_source_hash[key]


def _legacy_context_hash(run: "_Run", row: Row, kind: str) -> str:
    """The 0.1.0 fingerprint (whole Source map), to compare with state records without ``hash_format``."""
    src = run.legacy_source_hash.get(row.key[0], "")
    if kind == "extra":
        return src
    return _digest(src, run.datatype_hash.get(row.datatype, ""))


def _context_hash(run: "_Run", row: Row, kind: str) -> str:
    """Fingerprint of the generated map (with its included files) and spec behind an output.

    The map part covers only the items of the row's own scan: adding a row of another scan
    of the same Source leaves the output unchanged.
    """
    if kind == "extra":
        return _row_source_hash(run, row)
    return _digest(_row_source_hash(run, row), run.datatype_hash.get(row.datatype, ""))


def _maps_to_publish(run: "_Run") -> Dict[str, str]:
    """The generated maps and specs that ``code/brkraw-bids/`` does not hold yet: path -> text.

    The fallback map sits next to the maps, so a published map includes it by its file name.
    """
    import yaml
    fallback = str(run.fallback_path) if run.fallback_path is not None else None
    files: Dict[str, str] = {}
    for path in run.generated:
        text = path.read_text(encoding="utf-8")
        if fallback is not None and fallback in text:
            data = yaml.safe_load(text)
            data["__meta__"]["include"] = [f"{FALLBACK_NAME}.yaml" if p == fallback else p
                                           for p in data["__meta__"]["include"]]
            text = yaml.safe_dump(data, sort_keys=False, default_flow_style=None, allow_unicode=False, width=100)
        rel = f"{CODE_RELDIR}/{path.name}"
        if _hash_on_disk(run.root / rel) != _text_hash(text):
            files[rel] = text
    return files


def _tell_kept_maps(run: "_Run") -> None:
    """Dry run: say which files of the user a run would keep under another name."""
    for rel, text in _maps_to_publish(run).items():
        target = run.root / rel
        if _whose(target, text, run.known(rel)) != THEIRS:
            continue
        why = _why_it_stays(target)
        run.res.warnings.append(f"{rel}: {why}; a run stops before anything is written" if why else
                                f"{rel}: {_NOT_OURS}: a run keeps your file as {CODE_RELDIR}/{_free_name(target).name}")


def _publish_maps(run: "_Run") -> None:
    """Keep the generated maps and specs with the dataset (``code/brkraw-bids/``).

    A file of the user there is kept under another name. When that cannot be done, the run is
    refused before anything is written.
    """
    files = _maps_to_publish(run)
    problems = []
    for rel, text in files.items():
        if _whose(run.root / rel, text, run.known(rel)) == THEIRS:
            why = _why_it_stays(run.root / rel)
            if why:
                problems.append(Problem(None, None, f"{rel}: {why}; nothing was written"))
    if problems:
        raise PlanError(problems)
    if files:
        run.write_code_files(files)


# ---------------------------------------------------------------- dataset files

_README = """# {name}

This dataset was converted from Bruker ParaVision data to BIDS with brkraw-bids
(https://github.com/BrkRaw/brkraw). If you use it, please cite brkraw.
"""


DATASET_YAML = "dataset.yaml"
_DESC_LIST_KEYS = ("Authors", "Funding", "EthicsApprovals", "ReferencesAndLinks", "Keywords")
_DESC_STR_KEYS = ("License", "Acknowledgements", "HowToAcknowledge", "DatasetDOI", "HEDVersion", "Name")


def _read_dataset_yaml(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    import yaml
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: cannot parse: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: must be a mapping of dataset_description fields")
    out: Dict[str, Any] = {}
    for key, value in data.items():
        if key in _DESC_LIST_KEYS:
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValueError(f"{path}: key {key} must be a list of strings")
        elif key in _DESC_STR_KEYS:
            if not isinstance(value, str):
                raise ValueError(f"{path}: key {key} must be a string")
        else:
            raise ValueError(f"{path}: unknown key {key!r}")
        out[key] = value
    return out


def _given_description(path: Path, license: Optional[str], authors: Optional[List[str]]) -> Dict[str, Any]:
    """dataset.yaml values overridden by the CLI values; absent stays absent."""
    given = _read_dataset_yaml(path)
    if license is not None:
        given["License"] = license
    if authors:
        given["Authors"] = list(authors)
    return given


def _label(value: str) -> str:
    """Subject label without the ``sub-`` prefix (case is kept)."""
    return value[len("sub-"):] if value.startswith("sub-") else value


def _participants(rows: List[Row], headers: List[str]) -> Tuple[List[str], Dict[str, Dict[str, str]]]:
    """``participant:`` columns of the sheet and the non-empty values of each subject label."""
    cols: List[str] = []
    for h in headers:
        if h.startswith("participant:") and h[len("participant:"):] not in cols:
            cols.append(h[len("participant:"):])
    subjects: Dict[str, Dict[str, str]] = {}
    for row in rows:
        sub = _label(row.entities.get("sub", ""))
        rec = subjects.setdefault(sub, {})
        for c in cols:
            val = row.participant.get(c, "")
            if val != "" and c not in rec:
                rec[c] = val
    return cols, subjects


def _tsv_line(values: List[str]) -> str:
    buf = io.StringIO()
    csv.writer(buf, delimiter="\t", lineterminator="\n").writerow(values)
    return buf.getvalue()


def _new_participants_tsv(cols: List[str], subjects: Dict[str, Dict[str, str]]) -> str:
    lines = [_tsv_line(["participant_id", *cols])]
    for sub in sorted(subjects):
        lines.append(_tsv_line([f"sub-{sub}", *[subjects[sub].get(c, "n/a") for c in cols]]))
    return "".join(lines)


# a whole quoted cell (as csv writes it) or plain text up to the next tab or line end
_TSV_CELL = re.compile(r'("(?:[^"]|"")*"(?=[\t\n]|\Z)|[^\t\n]*)([\t\n]|\Z)')


def _split_tsv(text: str) -> List[List[str]]:
    """Lines of cells, each cell exactly as written in the file."""
    lines: List[List[str]] = []
    cells: List[str] = []
    pos = 0
    while pos < len(text) or cells:
        match = _TSV_CELL.match(text, pos)
        assert match is not None  # the plain-text branch matches anywhere
        cells.append(match.group(1))
        pos = match.end()
        if match.group(2) != "\t":
            lines.append(cells)
            cells = []
    return lines


def _tsv_value(cell: str) -> str:
    if len(cell) > 1 and cell.startswith('"') and cell.endswith('"'):
        return cell[1:-1].replace('""', '"')
    return cell


def _merge_participants_tsv(data: bytes, cols: List[str],
                            subjects: Dict[str, Dict[str, str]]) -> Optional[str]:
    """New text of a present participants.tsv, or None when nothing changes.

    Lines and columns are never removed or reordered; cells change only where the
    sheet gives a value. Raises ValueError when the file cannot be read as such.
    """
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("it is not UTF-8") from None
    lines = _split_tsv(text.replace("\r\n", "\n"))
    header = [_tsv_value(c) for c in lines[0]] if lines else []
    if not header or header[0] != "participant_id":
        raise ValueError("its first column is not participant_id")
    if len(set(header)) != len(header):
        raise ValueError("a column name appears twice")
    present: Dict[str, List[str]] = {}
    for number, cells in enumerate(lines[1:], start=2):
        if len(cells) != len(header):
            raise ValueError(f"line {number} has {len(cells)} cells, the header has {len(header)}")
        label = _label(_tsv_value(cells[0]))
        if label in present:
            raise ValueError(f"subject sub-{label} appears twice")
        present[label] = cells

    changed = False
    for col in cols:
        if col not in header:
            header.append(col)
            lines[0].append(_tsv_line([col])[:-1])
            for cells in lines[1:]:
                cells.append("n/a")
            changed = True
    for sub in sorted(subjects):
        if not sub:
            continue
        cells = present.get(sub)
        if cells is None:
            cells = [_tsv_line([f"sub-{sub}"])[:-1]] + ["n/a"] * (len(header) - 1)
            lines.append(cells)
            changed = True
        for col, val in subjects[sub].items():
            i = header.index(col)
            if i and _tsv_value(cells[i]) != val:
                cells[i] = _tsv_line([val])[:-1]
                changed = True
    return "".join("\t".join(cells) + "\n" for cells in lines) if changed else None


def _read_present(path: Path) -> Optional[bytes]:
    """Content of the entry at ``path``, or None when there is no entry at all.

    A link whose target is not there is an entry: reading it raises OSError.
    """
    if not os.path.lexists(path):
        return None
    return path.read_bytes()


def _why_unread(path: Path, exc: Exception) -> str:
    if not isinstance(exc, OSError):
        return str(exc)
    if path.is_symlink() and not path.exists():
        return "it is a link whose target is not there, for example annexed content not fetched"
    return f"it cannot be read: {exc.strerror or exc}"


def _participants_files(run: "_Run", rows: List[Row], headers: List[str]) -> None:
    """Write participants.tsv and participants.json, merged into present files.

    This does not depend on ``existing``: nothing somebody else wrote is replaced or removed.
    """
    res, root = run.res, run.root
    cols, subjects = _participants(rows, headers)

    def write(rel: str, text: str) -> None:
        _write_text(root / rel, text)
        res.written.append(rel)

    tsv = root / "participants.tsv"
    try:
        data = _read_present(tsv)
        text = (_new_participants_tsv(cols, subjects) if data is None
                else _merge_participants_tsv(data, cols, subjects))
    except (OSError, ValueError) as exc:
        res.warnings.append(f"participants.tsv: left untouched ({_why_unread(tsv, exc)}); "
                            "the subjects of the sheet were not added")
    else:
        if text is not None:
            write("participants.tsv", text)

    wanted: Dict[str, Any] = {"participant_id": {"Description": "Unique participant identifier"}}
    for c in cols:
        wanted[c] = {"Description": f"Value of the datasheet column participant:{c}"}
    sidecar = root / "participants.json"
    try:
        data = _read_present(sidecar)
        current = {} if data is None else json.loads(data.decode("utf-8-sig"))
        if not isinstance(current, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as exc:
        why = _why_unread(sidecar, exc) if isinstance(exc, OSError) else "not a valid JSON object"
        res.warnings.append(f"participants.json: left untouched ({why}); "
                            "keys of new columns were not added")
        return
    added = {k: v for k, v in wanted.items() if k not in current}
    if added:
        write("participants.json", _dump_json({**current, **added}))


def _merge_bidsignore(existing: str, wanted: List[Tuple[str, str]]) -> str:
    lines = existing.splitlines()
    have = {ln.strip() for ln in lines}
    out = list(lines)
    for pattern, reason in wanted:
        if pattern in have:
            continue
        out.append(f"# brkraw-bids: {reason}")
        out.append(pattern)
        have.add(pattern)
    return "\n".join(out) + "\n" if out else ""


# ---------------------------------------------------------------- the converter

class _Run:
    def __init__(self, plan: Plan, state: Dict[str, Any], schema: BidsSchema, res: ConvertResult,
                 keep_site_fields: bool = False) -> None:
        self.keep_site_fields = keep_site_fields
        self.plan = plan
        self.root = plan.bids_root
        self.state = state
        self.schema = schema
        self.res = res
        self.spec = spec_version()
        self.loaders: Dict[str, Any] = {}
        self.sidecars: Dict[str, Dict[str, Any]] = {}
        self.cmaps: Dict[str, Dict[str, Any]] = {}
        self.spec_files: Dict[str, Path] = {}
        self.generated: List[Path] = []
        self.out_hash: Dict[str, str] = {}
        self.mrs_hook = mrs_hook_installed()
        self.nodata: set = set()
        self.no_reference: Dict[Tuple[str, ...], str] = {}
        self.no_image: Dict[Tuple[str, ...], str] = {}  # row uid -> why nothing can be converted
        self.fallback_path: Optional[Path] = None
        self.source_hash: Dict[str, str] = {}
        self.maps: Dict[str, Dict[str, Any]] = {}
        self.shared_hash: str = ""
        self.row_source_hash: Dict[Tuple[str, str], str] = {}
        self.legacy_source_hash: Dict[str, str] = {}
        self.datatype_hash: Dict[str, str] = {}
        self.scan_plans: Dict[Tuple[str, ...], Tuple[Dict[str, Any], Any]] = {}
        self.scan_meta: Dict[Tuple[str, ...], Dict[str, Any]] = {}
        self.user_map: Dict[str, Any] = {}  # the user context map with its includes, empty without one
        self.options = Options()
        self.marks: Dict[str, Dict[str, Any]] = {}  # relpath -> options and split part, as recorded
        self.exact_names = True
        self.replace_options = False  # the user agreed that a file of his is moved aside for _options.yaml

    def write_state(self) -> None:
        self.state["version"] = STATE_VERSION
        _write_text(self.root / STATE_RELPATH, _dump_json(self.state))

    def save_state(self) -> None:
        text = self._options_text()
        if text is None:
            self.write_state()
        else:
            self.write_code_files({OPTIONS_RELPATH: text})

    def known(self, rel: str) -> List[str]:
        """The sha256 remembered for a file under ``code/brkraw-bids``."""
        return (self.state.get(CODE_FILES) or {}).get(rel) or []

    def _remember(self, rel: str, *hashes: str) -> None:
        files = dict(self.state.get(CODE_FILES) or {})
        files.pop(rel, None)
        if hashes:
            files[rel] = list(dict.fromkeys(hashes))
        self.state.pop(CODE_FILES, None)
        if files:
            self.state[CODE_FILES] = files

    def write_code_files(self, files: Dict[str, str]) -> None:
        """Write files under ``code/brkraw-bids`` (path -> text); a file of the user is renamed first.

        The state goes first: should the run be killed in between, a file of ours is known by its
        old and its new hash. Once the files are there, only the new one is remembered.
        """
        theirs = []
        for rel, text in files.items():
            target, new = self.root / rel, _text_hash(text)
            here = _hash_on_disk(target)
            whose = _whose(target, text, self.known(rel))
            if whose == THEIRS:
                theirs.append(rel)
            self._remember(rel, *([here] if whose == OURS and here else []), new)
        self.write_state()
        for rel, text in files.items():
            if rel in theirs:
                self._keep(rel)
            _write_text(self.root / rel, text)
        if any(len(self.known(rel)) > 1 for rel in files):
            for rel, text in files.items():
                self._remember(rel, _text_hash(text))
            self.write_state()

    def _keep(self, rel: str) -> None:
        """Rename the user's file at ``rel`` to a free name; ValueError when it has to stay."""
        target = self.root / rel
        why = _why_it_stays(target)
        if why:
            raise ValueError(f"{rel}: {why}; nothing was written there")
        try:
            kept = _rename_to_free(target)
        except OSError as exc:
            raise ValueError(f"{rel}: your file cannot be renamed ({exc.strerror or exc}); "
                             "nothing was written there") from exc
        self.res.warnings.append(f"{rel}: your file is kept as {CODE_RELDIR}/{kept.name}")

    def _option_records(self) -> Dict[str, Dict[str, Any]]:
        return {rel: rec for rel, rec in sorted(self.state["outputs"].items()) if rec.get("options")}

    def _options_text(self) -> Optional[str]:
        """New text of ``_options.yaml`` (the options behind the images, as a preset file), or None to leave it.

        A file of the user stays, unless ``replace_options`` is set.
        """
        records, known = self._option_records(), self.known(OPTIONS_RELPATH)
        if not records and not known:
            return None
        target = self.root / OPTIONS_RELPATH
        text = resolved_preset(records)
        if _hash_on_disk(target) == _text_hash(text):
            self._remember(OPTIONS_RELPATH, _text_hash(text))
            return None
        whose = _whose(target, text, known)
        if whose == OURS:
            return text
        if not records:  # deleted or changed by the user, and nothing is to be told any more
            self._remember(OPTIONS_RELPATH)
            return None
        return text if whose == ABSENT or self.replace_options else None

    def options_file_of_user(self, pending: bool) -> bool:
        """Whether options are in force and the file at ``_options.yaml`` is the user's.

        ``pending``: outputs may still change, and with them the text; then only a remembered file is ours.
        """
        if not (self._option_records() or any(m.get("options") for m in self.marks.values())):
            return False
        text = None if pending else resolved_preset(self._option_records())
        return _whose(self.root / OPTIONS_RELPATH, text, self.known(OPTIONS_RELPATH)) == THEIRS

    def options_file_to_write(self) -> bool:
        """Whether ``_options.yaml`` is missing, or behind the images (a run was killed before it was renewed)."""
        return self._options_text() is not None

    def loader(self, raw_root: Path, source: str) -> Any:
        if source not in self.loaders:
            import brkraw
            from .sources import resolve_source
            path = resolve_source(raw_root, source)
            self.loaders[source] = brkraw.load(str(path))
        return self.loaders[source]


_NOT_OURS = "not written by brkraw-bids, or changed since"


def _text_hash(text: str) -> str:
    """sha256 of the file ``_write_text`` makes of ``text``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hash_on_disk(path: Path) -> Optional[str]:
    """sha256 of the file at ``path``; None when there is no entry, "" when it cannot be read (a folder, a dead link)."""
    if not os.path.lexists(path):
        return None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    except OSError:
        return ""


def _whose(path: Path, text: Optional[str], known: Sequence[str]) -> str:
    """Whose the file at ``path`` under ``code/brkraw-bids`` is; nothing else decides this.

    ABSENT: no entry. OURS: its sha256 is remembered (``known``), or it holds ``text``, which is to be
    written now (None: not known yet). THEIRS: everything else, also what cannot be read.
    """
    here = _hash_on_disk(path)
    if here is None:
        return ABSENT
    if here and (here in known or (text is not None and here == _text_hash(text))):
        return OURS
    return THEIRS


def _is_folder(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _why_it_stays(path: Path) -> str:
    """Why the user's entry at ``path`` cannot be renamed, "" when it can."""
    if _is_folder(path):
        return "it is a folder, not a file"
    if not os.access(path.parent, os.W_OK | os.X_OK):
        return f"your file cannot be renamed, folder {path.parent} is not writable"
    return ""


def _free_name(path: Path) -> Path:
    """``<path>.bak``, ``<path>.bak2``, ...: the first name nothing has."""
    number, name = 1, path.with_name(f"{path.name}.bak")
    while os.path.lexists(name):
        number += 1
        name = path.with_name(f"{path.name}.bak{number}")
    return name


def _rename_to_free(path: Path) -> Path:
    """Rename ``path`` to a name of ``_free_name``, never over a file that has just appeared there.

    ``os.rename`` replaces an existing file, except on Windows, which refuses it. Elsewhere a hard link takes
    the new name, which fails when the name is taken, and then the old name is removed. Where hard links are
    not possible, the rename follows the look of ``_free_name``.
    """
    while True:
        kept = _free_name(path)
        try:
            if os.name == "nt":
                os.rename(path, kept)
                return kept
            os.link(path, kept, follow_symlinks=False)  # a link is kept itself, not its target
        except FileExistsError:  # taken since the look: the next name
            continue
        except (OSError, NotImplementedError):
            if os.name == "nt":
                raise
            os.rename(path, kept)
            return kept
        try:
            os.unlink(path)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(kept)  # only our second name of the file, which stays at ``path``
            raise
        return kept


def _safe_rel(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if root.resolve() not in p.parents:
        raise ValueError(f"path escapes the BIDS root: {rel}")
    return root / rel


def convert(
    raw_root: Union[str, Path],
    sheet_path: Union[str, Path],
    bids_root: Union[str, Path],
    *,
    existing: str = "skip",
    ask: Optional[Callable[[PlanItem], str]] = None,
    prune: bool = False,
    sidecar_only: bool = False,
    dry_run: bool = False,
    allow_incomplete: bool = False,
    schema: Optional[BidsSchema] = None,
    overlays: Optional[List[Any]] = None,
    keep_site_fields: bool = False,
    license: Optional[str] = None,
    authors: Optional[List[str]] = None,
    context_map: Optional[Union[str, Path]] = None,
    presets: Sequence[Union[str, Path]] = (),
) -> ConvertResult:
    """Convert the scans listed in a datasheet into a BIDS root (see module docs).

    The datasheet is translated into brkraw context maps (one per Source) and
    metadata specs; brkraw's context map engine decides convert, sidecar and
    output path of every scan. ``context_map`` is a user map included after
    the hook maps (a datasheet value still wins); it may also skip, split and name
    scans as in ``brkraw convert -M``. ``presets`` are files with conversion options
    of brkraw (``brkraw_bids.options``); ``brkraw-bids.yaml`` beside the sheet is read too.

    A ValueError that refuses the run has the warnings found before it in its attribute ``warnings``.
    """
    res = ConvertResult()
    with tempfile.TemporaryDirectory(prefix="brkraw-bids-") as tmp:
        try:
            return _convert(
                raw_root, sheet_path, bids_root, Path(tmp), res, existing=existing, ask=ask, prune=prune,
                sidecar_only=sidecar_only, dry_run=dry_run, allow_incomplete=allow_incomplete,
                schema=schema, overlays=overlays, keep_site_fields=keep_site_fields, license=license,
                authors=authors, context_map=context_map, presets=presets)
        except ValueError as exc:
            exc.warnings = list(res.warnings)  # type: ignore[attr-defined]
            raise


def _convert(
    raw_root: Union[str, Path],
    sheet_path: Union[str, Path],
    bids_root: Union[str, Path],
    workdir: Path,
    res: ConvertResult,
    *,
    existing: str = "skip",
    ask: Optional[Callable[[PlanItem], str]] = None,
    prune: bool = False,
    sidecar_only: bool = False,
    dry_run: bool = False,
    allow_incomplete: bool = False,
    schema: Optional[BidsSchema] = None,
    overlays: Optional[List[Any]] = None,
    keep_site_fields: bool = False,
    license: Optional[str] = None,
    authors: Optional[List[str]] = None,
    context_map: Optional[Union[str, Path]] = None,
    presets: Sequence[Union[str, Path]] = (),
) -> ConvertResult:
    if existing not in _EXISTING:
        raise ValueError(f"existing must be one of {_EXISTING}, got {existing!r}")
    if existing == "ask" and ask is None:
        raise ValueError("existing='ask' needs an ask callable")
    raw = Path(raw_root)
    sheet_path = Path(sheet_path)
    root = Path(bids_root)
    user_map = Path(context_map).expanduser().resolve() if context_map else None
    if user_map is not None and not user_map.is_file():
        raise FileNotFoundError(f"context map not found: {user_map}")
    if schema is None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            schema = load_bids_schema()
    schema = apply_overlays(schema, overlays)
    sheet = read_datasheet(sheet_path, schema)
    as_given = sheet
    options = load_options(sheet, presets)
    errors = [p for p in options.problems if p.level == "error"]
    res.warnings.extend(str(p) for p in options.problems if p.level != "error")
    loaders: Dict[str, Any] = {}
    map_sheet, notes, exact_names = sheet, [], True
    user = _load_user_map(user_map)
    given_map = user or {}
    if user is not None and needs_scans(user):
        _open_sources(loaders, raw, sheet)
        done = apply_user_map(sheet, schema, user, lambda source: loaders[source])
        map_sheet, sheet, notes, exact_names = done.maps, done.plan, done.notes, done.exact_names
    elif user is not None:
        notes, user = unread_everywhere(user, schema.entity_order(), sheet), None
    if user_map is not None:
        notes = [*(f"context map: {user_map.name} line {line}: {key} is given twice in one mapping, brkraw takes the last"
                   for key, line in twice(user_map.read_text(encoding="utf-8"))), *notes]
    res.warnings.extend(notes)
    template = user["__meta__"].get("layout_template") if user else None
    try:
        plan = make_plan(sheet, schema, root, overlays=[], templates=[template] if template else ())
    except PlanError as exc:
        problems = name_the_map(exc.problems, as_given) if user is not None else exc.problems
        raise PlanError([*problems, *errors]) from None
    if errors:
        raise PlanError(errors)
    state = load_state(root)
    run = _Run(plan, state, schema, res, keep_site_fields)
    run.loaders, run.options, run.exact_names, run.user_map = loaders, options, exact_names, given_map
    res.presets = [str(p) for p in options.files]
    # hook context maps and metadata specs apply unless overlays are given or switched off
    if user is None:
        _prepare_maps(run, sheet, raw, workdir, user_map, overlays is None)
    else:
        _prepare_maps(run, map_sheet, raw, workdir, user_map, overlays is None, plan_sheet=sheet, user=user)
    # validated before anything is written
    given_desc = _given_description(sheet_path.parent / DATASET_YAML, license, authors)
    res.warnings.extend(str(w) for w in plan.warnings)
    rows = {}
    for r in sheet.rows:
        if r.convert:
            rows.setdefault(r.uid, r)
    run.out_hash = {o.relpath: _context_hash(run, rows[o.key], o.kind) for o in plan.outputs if o.key in rows}
    recorded = (state or {}).get("outputs", {})
    compare_hash = {}
    for o in plan.outputs:
        if o.key not in rows:
            continue
        if (recorded.get(o.relpath) or {}).get("hash_format") == HASH_FORMAT or o.relpath not in recorded:
            compare_hash[o.relpath] = run.out_hash[o.relpath]
        else:
            compare_hash[o.relpath] = _legacy_context_hash(run, rows[o.key], o.kind)
    for o in plan.outputs:
        if o.key in rows:
            row = rows[o.key]
            mark = {"options": plain(in_force(options.of(row), row.part)), "split": plain(row.part)}
            run.marks[o.relpath] = {k: v for k, v in mark.items() if v}
            if mark["options"]:
                res.options[o.relpath] = mark["options"]
            replaced = replaced_selection(options, row, o.relpath)
            if replaced is not None:
                res.warnings.append(str(replaced))
    res.items = plan.compare(state, spec_version=run.spec, context_hashes=compare_hash, options=run.marks)

    _check_raw_content(run, raw, rows, existing, dry_run)
    _check_scan_datatypes(run, raw, rows)
    _leave_out_imageless(run, raw, rows)
    _check_options(run, raw, rows)
    incomplete_rows = _preflight(run, raw, rows)
    incomplete_rows.extend(_name_preflight(run, rows))
    incomplete_rows.extend(_mrs_preflight(run, rows))
    incomplete_rows.extend(_reference_preflight(run, raw, rows))
    pending = prune or any(i.status in ("new", "changed") for i in res.items)
    not_ours = run.options_file_of_user(pending)
    if dry_run:
        _tell_kept_maps(run)
        if not_ours:
            target = root / OPTIONS_RELPATH
            why = _why_it_stays(target)
            res.warnings.append(f"{OPTIONS_RELPATH}: {why}: a run writes nothing there" if why else
                                f"{OPTIONS_RELPATH}: {_NOT_OURS}: a run leaves it as it is; with --existing overwrite, "
                                f"when an image changes, your file is kept as {CODE_RELDIR}/{_free_name(target).name}")
        return res
    if incomplete_rows and not allow_incomplete:
        raise IncompleteError([(n, rel, miss) for n, rel, miss, _ in incomplete_rows], nodata=run.nodata,
                              names=[o.relpath for o in plan.outputs if o.key in rows and rows[o.key].rule])

    stop = False
    mode = existing  # a / s answers switch it for the remaining outputs

    def decide(item: PlanItem) -> str:
        """Return "y", "n" or "q" for a changed output or an orphan."""
        nonlocal mode
        if mode == "overwrite":
            return "y"
        if mode == "skip":
            return "n"
        answer = (ask(item) or "n").strip().lower()[:1]
        if answer == "a":
            mode = "overwrite"
            return "y"
        if answer == "s":
            mode = "skip"
            return "n"
        return answer if answer in ("y", "q") else "n"

    _check_writable(run, rows, existing)
    _publish_maps(run)
    _dataset_files(run, sheet, list(rows.values()), sheet_path, existing == "overwrite", given_desc)

    if not_ours:
        verdict = "n"
        folder = _is_folder(root / OPTIONS_RELPATH)
        if pending and not folder:
            verdict = decide(PlanItem("changed", OPTIONS_RELPATH, [OPTIONS_RELPATH],
                                      [f"{_NOT_OURS}; yes keeps it under another name"]))
        stop, run.replace_options = verdict == "q", verdict == "y"
        if verdict == "y":
            why = _why_it_stays(root / OPTIONS_RELPATH)
            if why:  # before an image is written
                raise ValueError(f"{OPTIONS_RELPATH}: {why}; no image was written")
        else:
            res.warnings.append(f"{OPTIONS_RELPATH}: {'it is a folder' if folder else _NOT_OURS}: left as it is; "
                                f"the options of each image are in {STATE_RELPATH}")

    for item in res.items:
        if stop:
            break
        if item.status == "unchanged" or item.status == "orphan":
            continue
        if item.output.key in run.no_image:
            res.skipped.append(item.relpath)
            res.skip_reasons[item.relpath] = run.no_image[item.output.key]
            continue
        if item.status == "changed":
            verdict = decide(item)
            if verdict == "q":
                stop = True
                break
            if verdict == "n":
                res.skipped.append(item.relpath)
                continue
        _write_output(run, item.output, rows[item.output.key], raw, sidecar_only)

    if prune and not stop:
        for item in res.items:
            if item.status != "orphan":
                continue
            recorded = run.state["outputs"].get(item.relpath)
            if recorded is None:
                continue
            verdict = decide(item)
            if verdict == "q":
                break
            if verdict == "n":
                res.skipped.append(item.relpath)
                continue
            for f in recorded.get("files") or [item.relpath]:
                target = _safe_rel(root, f)
                if target.is_file():
                    target.unlink()
            del run.state["outputs"][item.relpath]
            run.save_state()
            res.pruned.append(item.relpath)
    if not stop and run.options_file_to_write():
        run.save_state()
    _ignore_incomplete(run)
    _write_report(run)
    return res


def _load_user_map(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    """The user context map with its includes; ValueError (brkraw's ContextMapError) when it is not valid."""
    if path is None:
        return None
    from brkraw.specs.context_map import load_context_map
    return load_context_map(path)


def _open_sources(loaders: Dict[str, Any], raw: Path, sheet: Datasheet) -> None:
    """Open every Source a converting row names: the user map needs the scans before the plan is made."""
    import brkraw
    from .sources import resolve_source
    failed: Dict[str, str] = {}
    for row in sheet.rows:
        source = row.key[0]
        if row.convert and source not in loaders and source not in failed:
            try:
                loaders[source] = brkraw.load(str(resolve_source(raw, source)))
            except Exception as exc:
                failed[source] = str(exc) or type(exc).__name__
    if failed:
        raise RawContentError([(r.number, "(named by the context map)", r.key[0], failed[r.key[0]])
                               for r in sheet.rows if r.convert and r.key[0] in failed])


def _raw_data_only(loader: Any, row: Row) -> bool:
    """Whether the scan holds no image of the scanner and brkraw finds no converter hook that makes one."""
    try:
        scan = loader.get_scan(int(row.key[1]))
    except KeyError:  # brkraw 0.6.1 leaves such a scan out of the study; a scan that is not there is another matter
        study = getattr(loader, "_study", None)
        folder = "/".join(p for p in (getattr(study, "relroot", ""), row.key[1]) if p)
        return study is not None and study.fs.exists(f"{folder}/method")
    except Exception:
        return False  # an unreadable scan is reported by the writer
    if getattr(scan, "raw_only", False) is not True:
        return False
    from brkraw.apps.loader.helper import hook_declares_raw_support
    hook_name(loader, row)  # binds the hook
    return not hook_declares_raw_support(scan)


def _leave_out_imageless(run: "_Run", raw: Path, rows: Dict[Tuple[str, ...], Row]) -> None:
    """Mark the rows to be written whose scan has neither a converter hook nor an image; the others are converted."""
    for item in run.res.items:
        out = item.output
        row = rows.get(out.key) if out is not None else None
        if out is None or row is None or item.status not in ("new", "changed"):
            continue
        try:
            loader = run.loader(raw, row.key[0])
        except Exception:
            continue  # reported by _check_raw_content
        if not _raw_data_only(loader, row):
            continue
        why = (f"scan {row.key[1]} of sub-{_label(row.entities.get('sub', ''))}: "
               "no converter hook and no image of the scanner")
        if _mrs_missing(run, row):
            why += f" ({MISSING_HOOK_MESSAGE})"
        run.no_image[out.key] = why
        run.res.warnings.append(f"{out.relpath}: {why}")


def _check_options(run: "_Run", raw: Path, rows: Dict[Tuple[str, ...], Row]) -> None:
    """Refuse options a scan cannot use, before anything is written; warn about those brkraw leaves out."""
    problems = []
    seen: Dict[int, Optional[str]] = {}
    for item in run.res.items:
        if item.status not in ("new", "changed") or item.output is None:
            continue
        row = rows.get(item.output.key)
        values = run.options.of(row) if row is not None else {}
        if row is None or row.uid in run.no_image or not (values or row.part):
            continue
        try:
            loader = run.loader(raw, row.key[0])
        except Exception:
            continue  # reported by _check_raw_content
        error, notes, seen[row.number] = judge_scan(loader, row, values)
        if error:
            problems.append(run.options.problem(row, getattr(error, "names", SELECTION), error)
                            if row.part is None or hasattr(error, "names") else
                            run.options.problem(row, (), f"split part {row.part_no} of the context map: {error}"))
        for note in notes:
            text = str(run.options.problem(row, note.names, note, "warning"))
            if text not in run.res.warnings:  # the parts of a scan share its options
                run.res.warnings.append(text)
    converting = {row.number for row in rows.values()}

    def hook_of(row: Row) -> Optional[str]:
        if row.number not in converting:
            return None
        try:
            return hook_name(run.loader(raw, row.key[0]), row)
        except Exception:
            return None

    run.res.warnings.extend(str(p) for p in run.options.unused_hooks(seen, hook_of))
    if problems:
        raise PlanError(problems)


def _name_preflight(run: "_Run", rows: Dict[Tuple[str, ...], Row]) -> List[Tuple[int, str, List[str], Tuple[str, ...]]]:
    """Report each output whose name, given by the user context map, breaks a BIDS rule."""
    found: List[Tuple[int, str, List[str], Tuple[str, ...]]] = []
    for item in run.res.items:
        out = item.output
        row = rows.get(out.key) if out is not None else None
        if out is None or row is None or not row.rule or item.status not in ("new", "changed") or out.key in run.no_image:
            continue
        found.append((row.number, out.relpath, [row.rule], out.key))
        run.res.incomplete.append({"path": out.relpath, "missing": [row.rule], "key": list(out.key), "rule": True})
    return found


class RawContentError(ValueError):
    """Converting rows whose raw content is absent or cannot be opened; nothing is written.

    ``items`` lists ``(row number, output relpath, source, reason)``.
    """

    def __init__(self, items: List[Tuple[int, str, str, str]]) -> None:
        self.items = items
        lines = [f"{len(items)} converting row(s) have absent raw content; nothing was written"]
        for num, rel, src, why in items:
            lines.append(f"  row {num}  {rel}  raw content of source {src or '.'} is absent or unreadable: {why}")
        lines.append("fix: connect or install the raw data of these sources, or set Convert to no on these rows")
        super().__init__("\n".join(lines))


def _will_write(item: PlanItem, existing: str) -> bool:
    return item.output is not None and (item.status == "new" or (item.status == "changed" and existing != "skip"))


def _check_raw_content(run: _Run, raw: Path, rows: Dict[Tuple[str, ...], Row], existing: str,
                       dry_run: bool) -> None:
    """A converting row whose raw content cannot be opened is an error of the run (a dry run warns).

    Rows with nothing to write (unchanged outputs, skipped changes) and rows with Convert off
    are not looked at.
    """
    failed: Dict[str, str] = {}
    found: List[Tuple[int, str, str, str]] = []
    for item in run.res.items:
        if not _will_write(item, existing):
            continue
        row = rows.get(item.output.key)
        if row is None:
            continue
        source = row.key[0]
        if source not in failed:
            try:
                run.loader(raw, source)
                failed[source] = ""
            except Exception as exc:
                failed[source] = str(exc) or type(exc).__name__
        if failed[source]:
            found.append((row.number, item.relpath, source, failed[source]))
    if not found:
        return
    err = RawContentError(found)
    if dry_run:
        run.res.warnings.append(str(err).replace("\n", "; "))
        return
    raise err


def _nearest_dir(path: Path) -> Path:
    """The folder a file is written into, or its nearest existing ancestor."""
    path = path.parent
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _check_writable(run: _Run, rows: Dict[Tuple[str, ...], Row], existing: str) -> None:
    """Refuse before anything is written when an output folder cannot be written (a plan error)."""
    problems: List[Problem] = []
    seen: Dict[Path, bool] = {}

    def writable(folder: Path) -> bool:
        if folder not in seen:
            seen[folder] = folder.is_dir() and os.access(folder, os.W_OK | os.X_OK)
        return seen[folder]

    dirs = [_nearest_dir(run.root / STATE_RELPATH)]
    for folder in dirs:
        if not writable(folder):
            problems.append(Problem(None, None, f"output folder {folder} is not writable; nothing was written"))
    for item in run.res.items:
        if not _will_write(item, existing):
            continue
        row = rows.get(item.output.key)
        for rel in item.files:
            folder = _nearest_dir(run.root / rel)
            if not writable(folder):
                problems.append(Problem(row.number if row else None, None,
                                        f"output folder {folder} is not writable ({rel}); nothing was written"))
                break
    if problems:
        raise PlanError(problems)


def _preflight(run: _Run, raw: Path, rows: Dict[Tuple[str, ...], Row]) -> List[Tuple[int, str, List[str], Tuple[str, ...]]]:
    """Build the sidecar of every standard output to be written and find the incomplete ones.

    Metadata only (no image conversion). The sidecars are kept for the writer.
    Fills ``run.res.incomplete``; returns ``(row number, relpath, missing, key)`` tuples.
    """
    found: List[Tuple[int, str, List[str], Tuple[str, ...]]] = []
    from brkraw.specs.context_map import ContextMapError
    told = Told()
    user = run.user_map
    references = References(user, ["sidecar"] if user and needs_scans(user) else [k for k in user if k != "__meta__"])
    site: set = set()  # site fields that have a value and are left out of a sidecar
    for item in run.res.items:
        out = item.output
        if item.status not in ("new", "changed") or out is None:
            continue
        row = rows.get(out.key)
        if row is None or out.key in run.no_image:
            continue
        try:
            info, splan = _scan_plan(run, raw, row)
        except ContextMapError as exc:
            raise _context_error(row, exc) from exc
        except Exception:
            continue  # the writer reports an unreadable scan as a warning
        if user:
            layered = {**info, **run.scan_meta.get(row.key + (row.datatype,), {}), **splan.namespaces}
            references.look(row, info, layered)
            _tell_sidecar_cells(run, row, layered, told)
        if not row.embedded:
            _verify_paths(run, row, info, splan, [out], False)
        if not run.keep_site_fields:
            site.update(_site_fields_left_out(run, row, info, splan))
        if (row.datatype == "func" and _plan_sidecar(splan, row, run.schema).get("RepetitionTime") is None
                and lacks_npro(run.loader(raw, row.key[0]), int(row.key[1]))):
            run.res.warnings.append(
                f"{out.relpath}: RepetitionTime left out: the method file of scan {row.key[1]} has no NPro, "
                "and the TR of one spoke is not the TR of a volume")
        if out.kind != "standard":
            continue
        sidecar = _plan_sidecar(splan, row, run.schema)
        run.sidecars[out.relpath] = sidecar
        missing = [f for f in run.schema.required_sidecar_fields(
                       row.datatype, row.suffix, entities=_given(row), sidecar=sidecar)
                   if sidecar.get(f) is None]
        if missing:
            found.append((row.number, out.relpath, missing, out.key))
            run.res.incomplete.append({"path": out.relpath, "missing": missing, "key": list(out.key)})
    run.res.warnings.extend([*told.notes(), *references.notes()])
    if site:  # once for the dataset
        run.res.warnings.append(f"{', '.join(f for f in SITE_FIELDS if f in site)}: left out of the sidecars on purpose "
                                "(they identify the site and the scanner); --keep-site-fields writes them")
    return found


def _site_fields_left_out(run: _Run, row: Row, info: Dict[str, Any], splan: Any) -> List[str]:
    """Site fields the scan or a context map gives a value and the generated map takes out of the sidecar."""
    from brkraw.specs.context_map import plan_scan
    cmap = run.cmaps[row.key[0]]
    rules = dict(cmap.get("sidecar") or {})
    for fld in SITE_FIELDS:
        spec = rules.pop(fld, [])
        items = [i for i in (spec if isinstance(spec, list) else [spec]) if i != {"value": None}]
        if items:
            rules[fld] = items
    reco = int(row.key[2]) if row.key[2] != "" else None
    kept = plan_scan(info, {**cmap, "sidecar": rules}, scan_id=int(row.key[1]), reco_id=reco,
                     metadata=run.scan_meta.get(row.key + (row.datatype,), {}))
    full, written = (_plan_sidecar(p, row, run.schema) for p in (kept, splan))
    return [f for f in SITE_FIELDS if f in full and f not in written]


def _tell_sidecar_cells(run: _Run, row: Row, layered: Dict[str, Any], told: Told) -> None:
    """A ``sidecar:`` cell wins over the user map, and a split part of the map wins over the cell: say so."""
    from brkraw.specs.context_map.logic import evaluate
    ids = {"scanid": int(row.key[1]), "recoid": int(row.key[2]) if row.key[2] != "" else None}
    rules, own = run.user_map.get("sidecar") or {}, (row.part or {}).get("sidecar") or {}
    for fld, text in row.sidecar.items():
        if text == "":
            continue
        cell = convert_sidecar_value(run.schema, fld, text)
        if fld in own:
            if own[fld] != cell:
                told.add(f"sidecar:{fld} of the datasheet is not used for split part {row.part_no}: the map gives a value", row)
        elif fld in rules:
            value = evaluate(rules[fld], layered, ids)
            if value is not None and value != cell:
                told.add(f"sidecar.{fld} is not used: the datasheet gives a value (sidecar:{fld})", row)


def _check_scan_datatypes(run: _Run, raw: Path, rows: Dict[Tuple[str, ...], Row]) -> None:
    """Refuse rows whose DataType does not match the scan (spectroscopy vs imaging)."""
    errors: List[str] = []
    for row in rows.values():
        try:
            method = run.loader(raw, row.key[0]).get_scan(int(row.key[1])).method
        except Exception:
            continue  # an unreadable scan is reported by the writer
        if method is None:
            continue
        msg = scan_datatype_error(row, method)
        if msg:
            errors.append(msg)
    if errors:
        raise ScanMismatchError(errors)


def _mrs_missing(run: _Run, row: Row) -> bool:
    return row.datatype == "mrs" and not run.mrs_hook


def _mrs_preflight(run: _Run, rows: Dict[Tuple[str, ...], Row]) -> List[Tuple[int, str, List[str], Tuple[str, ...]]]:
    """Report each mrs output as incomplete while the ``mrs`` converter hook is not installed."""
    found: List[Tuple[int, str, List[str], Tuple[str, ...]]] = []
    for item in run.res.items:
        out = item.output
        if item.status not in ("new", "changed") or out is None:
            continue
        row = rows.get(out.key)
        if row is None or out.key in run.no_image or not _mrs_missing(run, row):
            continue
        missing = [MISSING_HOOK_MESSAGE]
        run.nodata.add(out.relpath)
        found.append((row.number, out.relpath, missing, out.key))
        run.res.incomplete.append({"path": out.relpath, "missing": missing, "key": list(out.key)})
    return found


def _reference_preflight(run: _Run, raw: Path, rows: Dict[Tuple[str, ...], Row]) -> List[Tuple[int, str, List[str], Tuple[str, ...]]]:
    """Report each embedded water reference row whose scan stores no reference as incomplete."""
    found: List[Tuple[int, str, List[str], Tuple[str, ...]]] = []
    for item in run.res.items:
        out = item.output
        if out is None:
            continue
        row = rows.get(out.key)
        if row is None or out.key in run.no_image or not row.embedded or run.mrs_hook is False:
            continue
        try:
            stored = stored_reference(
                run.loader(raw, row.key[0]), int(row.key[1]), int(row.key[2]) if row.key[2] != "" else None)
        except Exception:
            continue  # an unreadable scan is reported by the writer
        if stored:
            continue
        missing = [f"no water reference stored in scan {row.key[1]}"]
        run.no_reference[row.uid] = missing[0]
        if item.status not in ("new", "changed"):
            continue
        run.nodata.add(out.relpath)
        found.append((row.number, out.relpath, missing, out.key))
        run.res.incomplete.append({"path": out.relpath, "missing": missing, "key": list(out.key)})
    return found


def _incomplete_reason(entry: Dict[str, Any]) -> str:
    if entry.get("rule"):
        return f"not a BIDS name (row key {'/'.join(entry['key'])})"
    return f"incomplete: missing required {', '.join(entry['missing'])} (row key {'/'.join(entry['key'])})"


def _ignore_incomplete(run: _Run) -> None:
    """Add the exact files of each written incomplete output to .bidsignore."""
    wanted: List[Tuple[str, str]] = []
    for entry in run.res.incomplete:
        if entry["path"] not in run.res.written:
            continue
        rec = run.state["outputs"].get(entry["path"], {})
        for f in rec.get("files") or [entry["path"]]:
            wanted.append((f, _incomplete_reason(entry)))
    if not wanted:
        return
    ignore = run.root / ".bidsignore"
    old = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
    merged = _merge_bidsignore(old, wanted)
    if merged != old:
        _write_text(ignore, merged)
        if ".bidsignore" not in run.res.written:
            run.res.written.append(".bidsignore")


def _ignored_lines(root: Path) -> List[Dict[str, str]]:
    """The .bidsignore lines brkraw-bids owns: a ``# brkraw-bids: <reason>`` comment and its pattern."""
    ignore = root / ".bidsignore"
    if not ignore.exists():
        return []
    out: List[Dict[str, str]] = []
    reason: Optional[str] = None
    for ln in ignore.read_text(encoding="utf-8").splitlines():
        if ln.startswith("# brkraw-bids: "):
            reason = ln[len("# brkraw-bids: "):]
        elif ln.strip() and not ln.startswith("#"):
            if reason is not None:
                out.append({"pattern": ln.strip(), "reason": reason})
            reason = None
        else:
            reason = None
    return out


def _write_report(run: _Run) -> None:
    res = run.res
    if not (res.written or res.skipped or res.pruned):
        return
    report = {
        "version": REPORT_VERSION,
        "spec_version": run.spec,
        "schema_version": run.plan.schema_version,
        "written": [f for w in res.written for f in [w, *res.chunks.get(w, [])]],
        "skipped": list(res.skipped),
        "pruned": list(res.pruned),
        "incomplete": [dict(e) for e in res.incomplete],
        "kinds": {i.relpath: i.output.kind for i in res.items if i.output is not None},
        "ignored": _ignored_lines(run.root),
    }
    _write_text(run.root / REPORT_RELPATH, _dump_json(report))


def _chunk_plan(run: _Run, out: PlannedOutput, row: Row, n: int) -> Tuple[Optional[List[PlannedOutput]], Optional[str]]:
    """Names of the ``n`` chunk outputs of ``out``, or ``(None, reason)`` when they cannot be written."""
    if row.pack_paths:
        if len(row.pack_paths) != n:
            return None, f"the context map names {len(row.pack_paths)} slice packs but the scan gave {n}"
        dwi = [".bval", ".bvec"] if out.extra_relpaths else []
        return [PlannedOutput(out.key, f"{p}.nii.gz", f"{p}.json", [p + e for e in dwi], out.kind, out.row_hash)
                for p in row.pack_paths], None
    if str(row.entities.get("chunk") or "") != "":
        return None, f"the row sets chunk-{row.entities['chunk']} but the scan has {n} slice packs"
    base = PurePosixPath(out.relpath)
    chunks: List[PlannedOutput] = []
    for i in range(1, n + 1):
        if out.kind in ("standard", "overlay"):
            if "chunk" not in run.schema.allowed_entities(row.datatype, row.suffix):
                return None, f"the BIDS schema does not allow the chunk entity for {row.datatype}/{row.suffix}"
            given = dict(_given(row))
            given["chunk"] = str(i)
            stem = run.schema.build_filename(given, row.suffix, "", row.datatype)
        else:
            old = base.name[: -len(".nii.gz")]
            head = old[: -len(row.suffix)] if old.endswith(row.suffix) else old + "_"
            stem = f"{head}chunk-{i}_{row.suffix}" if old.endswith(row.suffix) else f"{old}_chunk-{i}"
        extras = [str(base.parent / f"{stem}.bval"), str(base.parent / f"{stem}.bvec")] if out.extra_relpaths else []
        chunks.append(PlannedOutput(
            key=out.key, relpath=str(base.parent / f"{stem}.nii.gz"),
            sidecar_relpath=str(base.parent / f"{stem}.json"), extra_relpaths=extras,
            kind=out.kind, row_hash=out.row_hash))
    return chunks, None


_ROW_NAMES = ("Source", "ScanID", "RecoID", "DataType", "Suffix")  # datasheet cells that name a row


def _gradient_warning(tgt: PlannedOutput, image: Any, moved: List[Path]) -> List[str]:
    """BIDS wants one b-value per volume; brkraw writes those of the whole scan for selected frames too."""
    shape = getattr(image, "shape", None)
    for path in moved:
        if path.suffix == ".bval" and shape:
            count, volumes = len(path.read_text(encoding="utf-8").split()), shape[3] if len(shape) > 3 else 1
            if count != volumes:
                return [f"{tgt.relpath}: {volumes} volume(s) but {count} b-values and b-vectors: brkraw writes those of "
                        "the whole scan, BIDS wants one per volume"]
    return []


def _write_output(run: _Run, out: PlannedOutput, row: Row, raw: Path, sidecar_only: bool) -> None:
    res, root = run.res, run.root
    scan = int(row.key[1])
    reco = int(row.key[2]) if row.key[2] != "" else None
    recorded = run.state["outputs"].get(out.relpath) or {}
    chunks: List[PlannedOutput] = []
    images: List[Any] = []
    info: Dict[str, Any] = {}
    splan: Any = None
    values = run.options.of(row)
    kwargs = brkraw_kwargs(values, row.part)  # empty without options: brkraw's own defaults
    if not sidecar_only and _mrs_missing(run, row):
        res.warnings.append(f"{out.relpath}: {MISSING_HOOK_MESSAGE} (scan {row.key[1]}, {row.key[0]})")
        res.skipped.append(out.relpath)
        res.skip_reasons[out.relpath] = MISSING_HOOK_MESSAGE
        return
    if row.uid in run.no_reference:
        res.warnings.append(f"{out.relpath}: {run.no_reference[row.uid]} ({row.key[0]})")
        res.skipped.append(out.relpath)
        res.skip_reasons[out.relpath] = run.no_reference[row.uid]
        return
    try:
        loader = run.loader(raw, row.key[0])
        if sidecar_only and recorded.get("chunks"):
            base = PurePosixPath(out.relpath).parent
            for c in recorded["chunks"]:
                stem = PurePosixPath(c).name[: -len(".nii.gz")]
                chunks.append(PlannedOutput(out.key, c, str(base / f"{stem}.json"), [], out.kind, out.row_hash))
        elif not sidecar_only:
            image = loader.convert(scan, reco, **(with_reference(kwargs) if row.embedded else kwargs))
            if isinstance(image, (tuple, list)):
                if len(image) == 0:
                    raise ValueError("the scan returned no image")
                if len(image) > 1:
                    planned, reason = _chunk_plan(run, out, row, len(image))
                    if planned is None:
                        res.warnings.append(
                            f"scan {row.key[1]} ({row.key[0]}): {len(image)} slice packs, output skipped"
                            f" ({reason}): {out.relpath}")
                        res.skipped.append(out.relpath)
                        return
                    chunks, images = planned, list(image)
                else:
                    images = [image[0]]
            else:
                images = [image]
        info, splan = _scan_plan(run, raw, row)
        sidecar = run.sidecars.get(out.relpath)
        if sidecar is None:
            sidecar = _plan_sidecar(splan, row, run.schema)
    except Exception as exc:
        given = f"; options in force: {run.options.where(row)}" if values else ""
        res.warnings.append(f"scan {row.key[1]} ({row.key[0]}): cannot convert {out.relpath}: {exc}{given}")
        res.skipped.append(out.relpath)
        return
    targets = chunks if chunks else [out]
    if not (sidecar_only and chunks) and not row.embedded:
        _verify_paths(run, row, info, splan, targets, bool(chunks))
    base = root.resolve()
    written: List[str] = []
    for idx, tgt in enumerate(targets):
        image = images[idx] if images else None
        moved: List[Path] = []
        if image is not None:
            moved = _write_image(image, _safe_rel(root, tgt.relpath))
        _write_text(_safe_rel(root, tgt.sidecar_relpath), _dump_json(sidecar))
        if tgt.extra_relpaths and image is not None and not any(
                m.suffix in (".bval", ".bvec") for m in moved):
            res.warnings.append(f"{tgt.relpath}: install brkraw-dti to write .bval/.bvec")
        if image is not None and kwargs:
            left, unchecked = hook_left_out(image, values)
            for names, note in (
                    (left, f"the image {tgt.relpath} does not carry {', '.join(left)} as given "
                           "(brkraw or the scan's converter hook sets it)"),
                    (unchecked, f"whether the image {tgt.relpath} carries {', '.join(unchecked)} as given "
                                "cannot be checked in its header")):
                if names:
                    res.warnings.append(str(run.options.problem(
                        row, [*names, *(f"{HEADER}/{n}" for n in names)], note, "warning")))
            res.warnings.extend(_gradient_warning(tgt, image, moved))
        for f in (tgt.relpath, tgt.sidecar_relpath):
            if (root / f).exists() and f not in written:
                written.append(f)
        for m in moved:
            rel = m.resolve().relative_to(base).as_posix()
            if rel not in written:
                written.append(rel)
    rec = {
        "key": list(out.key),
        "row_hash": out.row_hash,
        "spec_version": run.spec,
        "context_hash": run.out_hash.get(out.relpath, ""),
        "hash_format": HASH_FORMAT,
        "schema_version": run.plan.schema_version,
        "kind": out.kind,
        "files": written,
    }
    marks = run.marks.get(out.relpath, {})
    if sidecar_only and any((root / t.relpath).exists() for t in targets):
        # the image on disk still has the options it was made with; a normal run converts it again
        marks = {k: recorded[k] for k in ("options", "options_when", "split") if recorded.get(k)}
    elif marks.get("options"):
        marks = {**marks, "options_when": {c: row.raw[c].strip() for c in _ROW_NAMES if c in row.raw}}
    rec.update(marks)
    if sidecar_only and not any((root / t.relpath).exists() for t in targets):
        rec["image_absent"] = True  # a later normal run writes the image (Plan.compare)
    if chunks:
        rec["chunks"] = [c.relpath for c in chunks]
        res.chunks[out.relpath] = list(rec["chunks"])
    run.state["outputs"][out.relpath] = rec
    run.save_state()
    res.written.append(out.relpath)


def _dataset_files(run: _Run, sheet: Datasheet, rows: List[Row], sheet_path: Path, overwrite: bool,
                   given_desc: Optional[Dict[str, Any]] = None) -> None:
    res, root = run.res, run.root

    def put(rel: str, text: str) -> None:
        path = root / rel
        if path.exists() and not overwrite:
            return
        _write_text(path, text)
        res.written.append(rel)

    given_desc = given_desc or {}
    desc_path = root / "dataset_description.json"
    desc_new: Dict[str, Any] = {"Name": root.resolve().name}
    desc_new.update(given_desc)
    desc_new.update({
        "BIDSVersion": run.schema.bids_version,
        "DatasetType": "raw",
        "GeneratedBy": [{"Name": "brkraw-bids", "Version": __version__}],
    })
    if desc_path.exists() and not overwrite and given_desc:
        try:
            current = json.loads(desc_path.read_text(encoding="utf-8"))
        except ValueError:
            current = None
        if isinstance(current, dict) and any(current.get(k) != v for k, v in given_desc.items()):
            current.update(given_desc)
            _write_text(desc_path, _dump_json(current))
            res.written.append("dataset_description.json")
    else:
        put("dataset_description.json", _dump_json(desc_new))
    put("README", _README.format(name=root.resolve().name))
    _participants_files(run, rows, sheet.headers)

    ignore = root / ".bidsignore"
    old = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
    merged = _merge_bidsignore(old, run.plan.bidsignore)
    if merged != old:
        _write_text(ignore, merged)
        res.written.append(".bidsignore")

    copy = root / STATE_DIR / f"datasheet{sheet_path.suffix.lower()}"
    if not copy.exists() or copy.read_bytes() != sheet_path.read_bytes():
        _atomic(copy, lambda tmp: shutil.copyfile(sheet_path, tmp))
