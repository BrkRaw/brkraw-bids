"""Conversion options of brkraw for ``brkraw bids convert``.

Where options come from, lowest first: brkraw's own defaults, ``options:`` of the
preset files, their ``select:`` items, the ``option:<name>`` cells of the row.

brkraw-bids holds no list of spaces, poses, types or hooks. Names and values are
judged by brkraw itself: its ``convert`` command line parser, the functions that
command uses, and the checks of its loader. An error quotes what brkraw said.
"""

from __future__ import annotations

import argparse
import fnmatch
import glob
import inspect
import json
import tempfile
import warnings
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

import yaml

from .paths import OPTIONS_FILE
from .datasheet import OPTION_PREFIX, Datasheet, Problem, Row

__all__ = ["OPTIONS_FILE", "PRESET_NAME", "Options", "Preset", "brkraw_kwargs", "canonical", "describe",
           "hook_left_out", "hook_name", "in_force", "judge", "judge_scan", "load_options", "load_preset", "merge", "plain",
           "replaced_selection", "resolved_preset", "scans_text", "twice", "with_reference"]

PRESET_NAME = "brkraw-bids.yaml"  # used when it lies beside the datasheet
HEADER = "override_header"
HOOK_ARGS = "hook_args_by_name"
SELECTION = ("axis", "frames", "cycle_index", "cycle_count")
AFFINE = ("space", "override_subject_type", "override_subject_pose")
UNITS = ("xyz_units", "t_units")

# options of "brkraw convert" that do not make the image: what decides them here
_ELSEWHERE = {
    "path": "the Source column names the study",
    "batch": "the datasheet lists the studies",
    "scan_id": "the ScanID column names the scan",
    "reco_id": "the RecoID column names the reconstruction",
    "output": "the BIDS root is given with -o/--output",
    "prefix": "BIDS names the files (entity columns, or layout_template of a context map)",
    "compress": "the images of a BIDS root are written as .nii.gz",
    "context_map": "give the map with --context-map",
    "no_context_map": "a map is used only when it is given with --context-map",
    "sidecar": "BIDS sidecars are always written",
    "no_convert": "use --sidecar-only",
    "root": "the config folder holds for the whole run: set BRKRAW_CONFIG_HOME",
    "help": "it is not a conversion option",
}


# ---------------------------------------------------------------- what brkraw knows

class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # argparse would end the program
        raise ValueError(message)


@lru_cache(maxsize=1)
def _brkraw_parser() -> Tuple[argparse.ArgumentParser, argparse.ArgumentParser]:
    """brkraw's own parser of ``brkraw convert``: ``(top parser, convert parser)``."""
    from brkraw.cli.commands.convert import register
    top = _Parser(prog="brkraw", allow_abbrev=False)
    subs = top.add_subparsers(dest="command")
    register(subs)
    parser = subs.choices["convert"]
    parser.allow_abbrev = False
    return top, parser


def _parse(*argv: str) -> argparse.Namespace:
    return _brkraw_parser()[0].parse_args(["convert", *argv])


def _actions() -> Dict[str, argparse.Action]:
    return {a.dest: a for a in _brkraw_parser()[1]._actions if a.option_strings and a.dest != "help"}


def _named(func: Any) -> Set[str]:
    kinds = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    return {p.name for p in inspect.signature(func).parameters.values() if p.kind in kinds}


@lru_cache(maxsize=1)
def _loader_names() -> Set[str]:
    """Names the ``convert`` of brkraw's loader takes as its own arguments."""
    from brkraw.apps.loader import BrukerLoader
    return _named(BrukerLoader.convert) - {"self", "scan_id", "reco_id"}


@lru_cache(maxsize=1)
def _accepted() -> Set[str]:
    """Names brkraw's conversion functions take (the frame selection is read by get_dataobj)."""
    from brkraw.apps.loader import helper
    names = _loader_names() | set(SELECTION)
    for func in (helper.get_dataobj, helper.get_affine, helper.get_nifti1image):
        names |= _named(func)
    return names


def _image_options() -> List[str]:
    return sorted(set(k for k in _actions() if k not in _ELSEWHERE) | _loader_names())


def canonical_name(name: str) -> str:
    """The name under which an option is kept; raises ValueError for a name brkraw does not know."""
    key = str(name).strip().replace("-", "_")
    if key in _ELSEWHERE:
        raise ValueError(f"{name!r} does not make the image: {_ELSEWHERE[key]}")
    if key in ("header", HEADER):
        return HEADER
    if key in ("hook_arg", "hook_args_yaml", HOOK_ARGS):
        return HOOK_ARGS
    if key in _loader_names():
        return key
    if key in _actions():
        if key not in _accepted():
            raise ValueError(f"{name!r}: 'brkraw convert' has this option, but brkraw's loader takes no such argument")
        return key
    try:
        _parse(f"--{str(name).strip()}")
        said = "unknown option"
    except ValueError as exc:
        said = str(exc)
    raise ValueError(f"brkraw convert: {said} (options that make the image: {', '.join(_image_options())})")


# ---------------------------------------------------------------- one value

def _through_file(data: Any, read: Any) -> Any:
    """Hand ``data`` to a brkraw function that reads a YAML file."""
    with tempfile.TemporaryDirectory(prefix="brkraw-bids-") as tmp:
        path = Path(tmp) / "options.yaml"
        path.write_text(yaml.safe_dump(data, allow_unicode=False), encoding="utf-8")
        try:
            return read(path)
        except ValueError as exc:  # the file is ours: its name tells the user nothing
            raise ValueError(str(exc).replace(repr(str(path)), "the values given")) from exc


def twice(text: str) -> List[Tuple[str, int]]:
    """``(key, line)`` of every key a YAML text gives a second time in one mapping (YAML drops the first)."""
    found: List[Tuple[str, int]] = []

    def walk(node: Any) -> None:
        if isinstance(node, yaml.MappingNode):
            seen: Set[str] = set()
            for key, line, value in _pairs(node):
                if key in seen and key != "<<":
                    found.append((key, line))
                seen.add(key)
                walk(value)
        elif isinstance(node, yaml.SequenceNode):
            for value in node.value:
                walk(value)

    walk(yaml.compose(text, Loader=yaml.SafeLoader))
    return found


def _refuse_twice(text: str, name: str = "") -> None:
    for key, line in twice(text):
        raise ValueError(f"{name + ': ' if name else ''}{key} is given twice (line {line})")


def _texts(value: Any) -> List[str]:
    return [str(v) for v in value] if isinstance(value, (list, tuple)) else [str(value)]


def _header(value: Any, base: Path) -> Dict[str, Any]:
    from brkraw.resolver.nifti import load_header_overrides
    if isinstance(value, Mapping):
        return dict(_through_file(plain(value), load_header_overrides) or {})
    path = base / Path(str(value)).expanduser()
    try:
        found = dict(load_header_overrides(path) or {})
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if not found:
        raise ValueError(f"{path}: no header values in this file")
    _refuse_twice(path.read_text(encoding="utf-8"), str(path))
    return found


def _hook_args(key: str, value: Any, base: Path) -> Dict[str, Dict[str, Any]]:
    from brkraw.cli.commands.convert import _parse_hook_args
    from brkraw.cli.hook_args import load_hook_args_yaml
    if key == "hook_arg":
        found = _parse_hook_args(_texts(value))
    elif key == "hook_args_yaml":
        found = {}
        for path in (base / Path(p).expanduser() for p in _texts(value)):
            one = load_hook_args_yaml([str(path)])
            text = path.read_text(encoding="utf-8")
            _refuse_twice(text, str(path))
            _refuse_dropped(yaml.safe_load(text) or {}, one, f"{path}: ")
            found = merge({HOOK_ARGS: found}, {HOOK_ARGS: one})[HOOK_ARGS]
    elif isinstance(value, Mapping):
        found = _through_file(plain(value), lambda p: load_hook_args_yaml([str(p)]))
        _refuse_dropped(value, found)
    else:
        raise ValueError(f"expected hook names with their arguments (HOOK: {{KEY: VALUE}}), got {value!r}")
    for hook in found:
        _judge_hook(hook)
    return found


def _refuse_dropped(given: Mapping[str, Any], found: Mapping[str, Any], where: str = "") -> None:
    """brkraw leaves out in silence what it cannot read as a hook with its arguments."""
    inner = given.get("hooks")
    beside = [k for k in given if k != "hooks"] if inner is not None else []
    dropped = beside + [k for k in (given if inner is None else inner) if str(k).strip() not in found]
    if dropped or not found:
        raise ValueError(f"{where}expected hook names with their arguments (HOOK: {{KEY: VALUE}}); brkraw reads none for "
                         f"{', '.join(map(repr, dropped)) or 'an empty mapping'}")


def _is_alias(hook: str, name: str) -> bool:
    """Whether brkraw gives the arguments listed under ``name`` to the converter hook ``hook``."""
    from brkraw.apps.loader.helper import _resolve_hook_kwargs
    stub = SimpleNamespace(_converter_hook_name=hook, scan_id=None)
    return bool(_resolve_hook_kwargs(stub, {name: {"x": 1}}))


def _judge_hook(name: str) -> None:
    from brkraw.core.entrypoints import list_entry_points
    from brkraw.specs.hook.logic import DEFAULT_GROUP, resolve_hook
    if any(_is_alias(ep.name, name) for ep in list_entry_points(DEFAULT_GROUP)):
        return
    try:
        resolve_hook(name)
    except LookupError as exc:
        raise ValueError(str(exc.args[0]) if exc.args else str(exc)) from exc


def _flag(name: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "1"):
        return True
    if text in ("false", "no", "0"):
        return False
    raise ValueError(f"argument {name}: a switch takes true or false, got {value!r}")


def canonical(name: str, value: Any, base: Path) -> Tuple[str, Any]:
    """``(name, value)`` as brkraw's loader takes them; raises ValueError with brkraw's words.

    ``base`` is the folder a file named by the value is looked up in.
    """
    key = str(name).strip().replace("-", "_")
    kept = canonical_name(name)
    if value is None:
        return kept, None
    if kept == HEADER:
        return kept, _header(value, base)
    if kept == HOOK_ARGS:
        return kept, _hook_args(key, value, base)
    if kept == "frames":
        from brkraw.cli.commands.convert import _parse_frames_option
        parsed = _parse_frames_option(",".join(_texts(value)))
        return kept, [parsed] if isinstance(value, (list, tuple)) and len(value) == 1 else parsed
    if kept == "axis":
        from brkraw.cli.commands.convert import _parse_axis_option
        return kept, _parse_axis_option(str(value))
    action = _actions().get(kept)
    if action is None:  # an argument of brkraw's loader without a command line option
        return kept, value
    flag = action.option_strings[-1]
    if action.nargs == 0:
        return kept, _flag("/".join(action.option_strings), value)
    argv = [f"{flag}={value}"] if action.nargs is None else [flag, *_texts(value)]
    return kept, getattr(_parse(*argv), kept)


def _cell_value(text: str) -> Any:
    """A cell that starts with ``{`` or ``[`` is YAML (JSON), everything else is text."""
    if text[:1] in ("{", "["):
        from brkraw.specs.context_map import load_yaml
        value = load_yaml(text)
        _refuse_twice(text)
        return value
    return text


def plain(value: Any) -> Any:
    """``value`` with plain Python types only (for YAML, JSON and comparison)."""
    def default(obj: Any) -> Any:
        return obj.tolist() if hasattr(obj, "tolist") else str(obj)
    return json.loads(json.dumps(value, default=default))


def merge(low: Mapping[str, Any], high: Mapping[str, Any]) -> Dict[str, Any]:
    """``high`` over ``low``, key by key; also inside header values and the arguments of a hook.

    A value of None takes the option away again (brkraw's default).
    """
    from brkraw.cli.hook_args import merge_hook_args
    out = dict(low)
    for key, value in high.items():
        if value is None:
            out.pop(key, None)
        elif key == HEADER:
            out[key] = {**(out.get(key) or {}), **value}
        elif key == HOOK_ARGS:
            hooks = dict(out.get(key) or {})
            for name, args in value.items():
                # one hook may be written in several ways (mrs, brkraw-mrs): brkraw reads only one of them
                for known in list(hooks):
                    if known != name and _is_alias(known, name):
                        name = known
                    elif known != name and _is_alias(name, known):
                        hooks[name] = {**hooks.pop(known), **hooks.get(name, {})}
                hooks = merge_hook_args(hooks, {name: args})
            out[key] = hooks
        else:
            out[key] = value
    return out


def describe(values: Mapping[str, Any]) -> str:
    """One line for messages: ``name=value, ...``."""
    return ", ".join(f"{k}={v if isinstance(v, str) else json.dumps(v)}" for k, v in sorted(plain(values).items()))


def brkraw_kwargs(values: Mapping[str, Any], part: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Arguments for brkraw's ``loader.convert``: brkraw's command line defaults with ``values`` over them.

    Empty when nothing is given. ``part`` is a split part of a context map; its frames
    replace every other frame selection, as in ``brkraw convert``.
    """
    if not values and part is None:
        return {}
    defaults = _parse()
    out = {}
    for name in _actions():
        if name in _ELSEWHERE or name in ("header", "hook_arg", "hook_args_yaml") or name not in _accepted():
            continue
        default = getattr(defaults, name, None)
        if default is not None:
            out[name] = default
    out.update(values)
    if out.get("cycle_count") is not None and out.get("cycle_index") is None:
        out["cycle_index"] = 0
    # "brkraw convert" always hands over both names of a selection, the one not given as None: a hook sees them
    for first, second in (("frames", "axis"), ("cycle_index", "cycle_count")):
        if out.get(first) is not None:
            out.setdefault(second, None)
    if part is not None:
        from brkraw.cli.commands.convert import _selection_for
        out = {k: v for k, v in out.items() if k not in SELECTION}
        out.update(_selection_for(part, {}))
    return out


def in_force(values: Mapping[str, Any], part: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The options really used for one output: a split part replaces every given frame selection."""
    if part is None:
        return dict(values)
    from brkraw.cli.commands.convert import _selection_for
    out = {k: v for k, v in values.items() if k not in SELECTION}
    out.update({k: v for k, v in _selection_for(part, {}).items() if v is not None})
    return out


def with_reference(kwargs: Mapping[str, Any]) -> Dict[str, Any]:
    """``kwargs`` that also ask the ``mrs`` hook for the embedded water reference."""
    from brkraw.apps.loader.helper import _resolve_hook_kwargs
    given = dict(kwargs.get(HOOK_ARGS) or {})
    current = _resolve_hook_kwargs(SimpleNamespace(_converter_hook_name="mrs", scan_id=None), given)
    return {**kwargs, HOOK_ARGS: {**given, "mrs": {**current, "reference": True}}}


# ---------------------------------------------------------------- judging before anything is written

class _Reached(Exception):
    """brkraw's own argument checks passed and it asks for the scan."""


class _NoScan:
    def __getattr__(self, name: str) -> Any:
        raise _Reached(name)


def judge(values: Mapping[str, Any]) -> Tuple[Optional[str], List[str]]:
    """``(error, notes)`` of brkraw about options that do not go together, without a scan."""
    import numpy as np
    from brkraw.apps.loader import helper
    kwargs = brkraw_kwargs(values)
    selection = {k: kwargs[k] for k in SELECTION if kwargs.get(k) is not None}
    notes: List[str] = []
    if selection:
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            try:
                helper.get_dataobj(_NoScan(), None, **selection)
            except _Reached:
                pass
            except ValueError as exc:
                return str(exc), notes
        notes = [str(w.message) for w in seen]
    affine = {k: kwargs[k] for k in AFFINE if kwargs.get(k) is not None}
    if "space" in affine and len(affine) > 1:
        stub = SimpleNamespace(avail={1: None}, affine_info={1: {"num_slice_packs": 1, "affines": [np.eye(4)]}})
        try:
            helper.get_affine(stub, 1, **affine)
        except ValueError as exc:
            return str(exc), notes
        except Exception:
            pass  # past the argument checks: this stand-in has no parameter files
    return None, notes


class Note(str):
    """What brkraw or a hook leaves out; ``names`` are the options it is about, to find where they were set."""

    names: Tuple[str, ...] = ()

    @classmethod
    def of(cls, text: str, names: Iterable[str]) -> "Note":
        note = cls(text)
        note.names = tuple(names)
        return note


def _hook_scan(loader: Any, row: Row) -> Tuple[Any, Dict[str, Any], str]:
    """The scan with its converter hook bound (as brkraw does before it converts), the hook and its name."""
    scan = loader._prep_scan(int(row.key[1]), _reco(row))
    hook = getattr(scan, "_converter_hook", None)
    return scan, dict(hook) if isinstance(hook, Mapping) else {}, str(getattr(scan, "_converter_hook_name", None) or "")


def _reco(row: Row) -> Optional[int]:
    return int(row.key[2]) if row.key[2] != "" else None


def _judge_selection(loader: Any, scan: Any, row: Row, sel: Mapping[str, Any]) -> Tuple[Optional[str], List[str]]:
    from brkraw.cli.commands.convert import _frame_layout
    from brkraw.specs.context_map import ContextMapError
    from brkraw.specs.context_map.output import plan_split
    if "frames" in sel:
        shape, desc = _frame_layout(loader, int(row.key[1]), _reco(row))
        if shape:
            try:
                plan_split(desc, shape, [{"axis": sel.get("axis"), "frames": sel["frames"]}])
            except ContextMapError as exc:
                return str(exc), []
        return None, []
    reco = _reco(row) if row.key[2] != "" else next(iter(scan.avail), None)
    info = scan.image_info.get(reco)
    cycles = int(info["num_cycles"]) if info else 0
    if cycles == 1:
        return None, ["the scan has one cycle: brkraw does not use cycle_index/cycle_count"]
    start, count = int(sel.get("cycle_index", 0)), sel.get("cycle_count")
    if cycles and not 0 <= start < cycles:
        return f"cycle_index {start} out of range [0, {cycles - 1}]", []
    if cycles and count is not None and (int(count) <= 0 or start + int(count) > cycles):
        return f"cycle_index {start} with cycle_count {count}: the scan has {cycles} cycles", []
    return None, []


def hook_name(loader: Any, row: Row) -> str:
    """Name of the converter hook of a row's scan, "" when it has none."""
    return _hook_scan(loader, row)[2]


def _open(func: Any) -> bool:
    """Whether a function takes arguments it does not name."""
    try:
        return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in inspect.signature(func).parameters.values())
    except (TypeError, ValueError):
        return True


class _Asked(dict):
    """Arguments that remember the names somebody looks up."""

    def __init__(self) -> None:
        super().__init__()
        self.names: Set[str] = set()

    def get(self, key: Any, default: Any = None) -> Any:
        self.names.add(key)
        return default


@lru_cache(maxsize=1)
def _affine_arguments() -> Set[str]:
    """Hook arguments brkraw's own ``get_affine`` reads without naming them (flips, rotations)."""
    import numpy as np
    from brkraw.apps.loader import helper
    asked = _Asked()
    try:
        helper._apply_affine_post_transform(np.eye(4), kwargs=asked)
    except Exception:
        pass
    return asked.names


def _changes_affine(name: str, value: Any) -> bool:
    import numpy as np
    from brkraw.apps.loader import helper
    try:
        return not np.array_equal(helper._apply_affine_post_transform(np.eye(4), kwargs={name: value}), np.eye(4))
    except Exception:
        return True


def _hook_names(hook: Mapping[str, Any]) -> Set[str]:
    """Argument names the hook tells: those of its functions and of ``brkraw hook preset``."""
    names: Set[str] = set()
    for func in hook.values():
        if callable(func):
            names |= _named(func)
    try:
        from brkraw.cli.commands.hook import _infer_hook_preset
        names |= set(_infer_hook_preset(hook))
    except Exception:
        pass
    return names - {"self", "scan", "reco_id", "dataobj", "affine"}


def _judge_hook_args(scan: Any, hook: Mapping[str, Any], name: str, row: Row, args: Mapping[str, Any],
                     kwargs: Mapping[str, Any], raw_only: bool) -> Tuple[Optional[Note], List[Note]]:
    """``(error, notes)`` about hook arguments the scan's hook does not take, or that something else decides."""
    def note(text: str, names: Iterable[str]) -> Note:
        return Note.of(text, [f"{HOOK_ARGS}/{name}/{n}" for n in names])

    known = _hook_names({"convert": hook["convert"]} if raw_only and "convert" in hook else hook)
    if "convert" in hook:
        known.add(HEADER)
    notes: List[Note] = []
    if not raw_only:
        taken = sorted(set(args) & set(AFFINE))
        if taken:
            return note(f"{', '.join(taken)}: an option of brkraw, not an argument of the converter hook {name!r}; "
                        "brkraw cannot convert with it here", taken), []
        known |= _named(scan.get_dataobj) | _named(scan.get_affine)
        if _open(scan.get_affine):
            known |= _affine_arguments()
            for key in sorted(set(args) & _affine_arguments()):
                if str(args[key]).strip().lower() not in ("", "none", "false", "no", "n", "off", "0", "0.0")                         and not _changes_affine(key, args[key]):
                    notes.append(note(f"{key}={args[key]!r} for the converter hook {name!r} is no value brkraw can use: "
                                      "it changes nothing", [key]))
    decided = {k for k in args if k in kwargs and k != HOOK_ARGS}
    for key in sorted(decided):
        if plain(kwargs[key]) != plain(args[key]):
            notes.append(note(f"{key}={args[key]!r} for the converter hook {name!r} is not applied: "
                              f"the option {key} ({kwargs[key]!r}) wins", [key]))
    if row.part is None and row.embedded and "reference" in args and args["reference"] is not True:
        notes.append(note(f"reference={args['reference']!r} for the converter hook {name!r} is not applied: "
                          "the row asks for the embedded water reference", ["reference"]))
    unknown = sorted(set(args) - known - decided)
    if unknown:
        end = "handed on, and only the hook knows whether it uses it" if any(
            _open(f) for f in hook.values() if callable(f)) else "not applied"
        notes.append(note(f"the converter hook {name!r} names no argument {', '.join(unknown)}: {end}", unknown))
    return None, notes


def judge_scan(loader: Any, row: Row, values: Mapping[str, Any]) -> Tuple[Optional[str], List[Note], Optional[str]]:
    """``(error, notes, name of the converter hook)`` for the options of one row and its scan.

    The name is empty for a scan without a hook and None for one that cannot be read.

    Notes name every option the scan's converter hook leaves out. Image data are read only for a frame
    selection on a scan whose hook reads the data itself: nothing else tells what the hook returns.
    """
    from brkraw.apps.loader.helper import _filter_hook_kwargs, _resolve_hook_kwargs
    try:
        scan, hook, name = _hook_scan(loader, row)
    except Exception:
        return None, [], None  # an unreadable scan is reported by the writer
    notes: List[Note] = []
    kwargs = brkraw_kwargs(values, row.part)
    selection = {k: kwargs[k] for k in SELECTION if kwargs.get(k) is not None}
    raw_only = getattr(scan, "raw_only", False) is True
    args = _resolve_hook_kwargs(scan, values.get(HOOK_ARGS) or {})
    if args:
        wrong, told = _judge_hook_args(scan, hook, name, row, args, kwargs, raw_only)
        if wrong is not None:
            return wrong, notes, name
        notes.extend(told)
    if raw_only:
        # brkraw hands a raw-data-only scan to the hook's convert alone, without space, position or flatten_fg
        passed = {**selection, **{k: values[k] for k in (*UNITS, HEADER) if values.get(k) is not None}}
        taken = set(_filter_hook_kwargs(scan.converter_func, passed)) if "convert" in hook else set(passed)
        left = sorted((set(passed) - taken) | {k for k, v in values.items() if v and k in (*AFFINE, "flatten_fg")})
        if left:
            notes.append(Note.of(f"the scan has raw data only and brkraw does not give its converter hook {name!r} "
                                 f"{', '.join(left)}: not applied", left))
        return None, notes, name
    if selection and "get_dataobj" in hook:
        taken = set(_filter_hook_kwargs(scan.get_dataobj, selection))
        if "convert" in hook:
            taken |= _named(scan.converter_func) & set(selection)
        left = sorted(set(selection) - taken)
        if left:
            notes.append(Note.of(f"the converter hook {name!r} reads the data itself and takes no {', '.join(left)}: "
                                 "not applied", left))
        elif set(_filter_hook_kwargs(scan.get_dataobj, selection)) == set(selection):
            error, more = _judge_hook_selection(scan, hook, name, row, selection)
            if error:
                return error, notes, name
            notes.extend(Note.of(m, selection) for m in more)
    elif selection and row.part is None:
        try:
            error, more = _judge_selection(loader, scan, row, selection)
        except Exception:
            error, more = None, []
        if error:
            return error, notes, name
        notes.extend(Note.of(m, selection) for m in more)
    affine = {k: values[k] for k in AFFINE if values.get(k) is not None}
    if affine and "get_affine" in hook:
        try:
            same = _equal(loader.get_affine(int(row.key[1]), _reco(row), **affine),
                          loader.get_affine(int(row.key[1]), _reco(row)))
        except Exception:
            same = False
        if same:
            notes.append(Note.of(f"the converter hook {name!r} makes the affine itself; "
                                 f"{', '.join(sorted(affine))} changes nothing", sorted(affine)))
    if "convert" in hook:
        output = {k: values[k] for k in (*UNITS, HEADER) if values.get(k) is not None}
        left = sorted(set(output) - set(_filter_hook_kwargs(scan.converter_func, output)))
        if left:
            notes.append(Note.of(f"the converter hook {name!r} takes no {', '.join(left)}: not applied", left))
    return None, notes, name


def _judge_hook_selection(scan: Any, hook: Mapping[str, Any], name: str, row: Row,
                          sel: Mapping[str, Any]) -> Tuple[Optional[str], List[str]]:
    """Try a frame selection on the data the converter hook of the scan reads itself."""
    import numpy as np
    reco = _reco(row) if row.key[2] != "" else next(iter(scan.avail), None)
    whole = None
    # since 0.6.2 brkraw itself cuts what such a hook returns, and falls back to the last axis in silence
    cut_by_brkraw = getattr(scan.get_dataobj, "__func__", None) is not hook["get_dataobj"]
    try:
        if cut_by_brkraw and set(sel) - {"frames"}:
            whole = _shapes(scan.get_dataobj(reco))
        kept = _shapes(scan.get_dataobj(reco, **sel))
    except Exception as exc:
        try:
            scan.get_dataobj(reco)
        except Exception:
            return None, []  # not the fault of the options: reported by the writer
        return f"the converter hook {name!r} cannot use {', '.join(sorted(sel))}: {exc}", []
    if any(0 in shape for shape in kept):
        return f"{', '.join(f'{k}={v}' for k, v in sorted(sel.items()))} keeps no data of the scan", []
    notes: List[str] = []
    axis, count = sel.get("axis"), sel.get("cycle_count")
    for shape in dict.fromkeys(whole or []):
        told = f"the converter hook {name!r} gives data of shape {'x'.join(map(str, shape))}"
        if count is not None and int(sel.get("cycle_index", 0)) + int(count) > shape[-1]:
            return f"{told}: cycle_index {sel.get('cycle_index', 0)} with cycle_count {count} is out of range", []
        if axis is None:
            continue
        known = 0 <= axis < len(shape) if isinstance(axis, (int, np.integer)) else \
            len((scan.image_info.get(reco) or {}).get("shape_desc") or []) == len(shape)
        if not known:
            notes.append(f"{told}, where brkraw finds no axis {axis!r}: axis is not applied, "
                         "the frames are taken from the last axis")
    return None, notes


def _shapes(data: Any) -> List[Tuple[int, ...]]:
    import numpy as np
    return [tuple(np.shape(d)) for d in (data if isinstance(data, tuple) else (data,)) if d is not None]


def _equal(a: Any, b: Any) -> bool:
    import numpy as np
    left = a if isinstance(a, tuple) else (a,)
    right = b if isinstance(b, tuple) else (b,)
    return len(left) == len(right) and all(np.array_equal(x, y) for x, y in zip(left, right))


def hook_left_out(image: Any, values: Mapping[str, Any]) -> Tuple[List[str], List[str]]:
    """``(left, unchecked)`` of the units and header values given.

    ``left`` names those the written image does not carry, ``unchecked`` those its header cannot show.
    """
    contents = values.get(HEADER) or {}
    units = [name for name in UNITS if values.get(name) is not None]
    fields = [name for name, value in contents.items() if value is not None]
    header = getattr(image, "header", None)
    if header is None or not hasattr(header, "get_xyzt_units"):
        return [], units + fields
    found = dict(zip(UNITS, header.get_xyzt_units()))
    left = [name for name in units if values[name] != found[name]]
    unchecked: List[str] = []
    for name in fields:
        try:
            same = _carries(header, name, contents[name])
        except Exception:
            same = None
        if same is None:
            unchecked.append(name)
        elif not same:
            left.append(name)
    return left, unchecked


def _carries(header: Any, name: str, value: Any) -> Optional[bool]:
    """Whether a NIfTI header holds a header value; None when the header cannot show it."""
    import numpy as np
    if name == "xyzt_unit":
        return tuple(header.get_xyzt_units()) == tuple(value)
    if name == "dim_info":
        return tuple(header.get_dim_info()) == tuple(value)
    if name in ("qform", "sform"):
        have = header.get_qform() if name == "qform" else header.get_sform()
        return bool(np.allclose(have, value, atol=1e-4))
    if name == "slope_inter":
        have = header.get_slope_inter()
        return None if None in have else bool(np.allclose(have, value))
    if name == "time_step":
        return bool(np.isclose(header["pixdim"][4], value))
    if name not in header:
        return None
    want = np.asarray(str(value).encode("utf-8") if isinstance(value, str) else value)
    have = np.asarray(header[name])
    if name == "pixdim":
        have = have[1:1 + want.size]
    if want.dtype.kind == "S":
        return have.item() == want.item()
    return bool(np.allclose(have, want))


# ---------------------------------------------------------------- preset files

@dataclass
class Select:
    when: Dict[str, str]
    values: Dict[str, Any]
    where: str
    places: Dict[str, str]


@dataclass
class Preset:
    path: Path
    values: Dict[str, Any] = field(default_factory=dict)
    places: Dict[str, str] = field(default_factory=dict)
    selects: List[Select] = field(default_factory=list)


def _pairs(node: Any) -> List[Tuple[str, int, Any]]:
    """``(key, line, value node)`` of a YAML mapping node."""
    if not isinstance(node, yaml.MappingNode):
        return []
    return [(str(k.value), k.start_mark.line + 1, v) for k, v in node.value]


def scans_text(rows: Iterable[Row]) -> str:
    """``scan 1, 4 (<source>), scan 2 (<other source>)``."""
    found: Dict[str, List[str]] = {}
    for row in rows:
        ids = found.setdefault(row.key[0] or ".", [])
        if row.key[1] not in ids:
            ids.append(row.key[1])
    return ", ".join(f"scan {', '.join(ids)} ({source})" for source, ids in found.items())


def _places(key: str, value: Any, where: str) -> Dict[str, str]:
    """Where an option was set; for header values and hook arguments also each of them (``<option>/<field>``)."""
    out = {key: where}
    if key == HEADER:
        out.update({f"{key}/{name}": where for name in value or {}})
    elif key == HOOK_ARGS:
        out.update({f"{key}/{hook}/{name}": where for hook, args in (value or {}).items() for name in args or {"": None}})
    return out


def _hooks_in(places: Mapping[str, str]) -> List[Tuple[str, str]]:
    """``(hook, place)`` of the hook arguments in ``places``."""
    found = [(key.split("/")[1], where) for key, where in places.items() if key.startswith(f"{HOOK_ARGS}/")]
    return list(dict.fromkeys(found))


def load_preset(path: Union[str, Path], sheet: Optional[Datasheet] = None) -> Tuple[Preset, List[Problem]]:
    """Read one preset file; every problem names the file and its line.

    A problem of an option also names the scans it is meant for: all, or those of ``sheet``
    that the item of ``select:`` matches.
    """
    from brkraw.specs.context_map import ContextMapError, load_yaml
    path = Path(path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"preset file not found: {path}")
    preset = Preset(path)
    problems: List[Problem] = []

    def bad(line: int, message: str) -> None:
        problems.append(Problem(None, None, message, file=f"{path.name} line {line}"))

    text = path.read_text(encoding="utf-8-sig")
    try:
        data = load_yaml(text, source=path.name)
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except (ContextMapError, yaml.YAMLError) as exc:
        bad(1, str(exc))
        return preset, problems
    for key, line in twice(text):
        bad(line, f"{key} is given twice in one mapping")
    if data is None:
        return preset, problems
    if not isinstance(data, Mapping):
        bad(1, "a preset must be a mapping with options: and select:")
        return preset, problems

    def meant_for(when: Mapping[str, str]) -> str:
        if sheet is None:
            return "scans of " + ", ".join(f"{k}: {v}" for k, v in when.items())
        return scans_text(r for r in sheet.rows if r.convert and _matches(when, r)) or "no scan (when matches none)"

    def options(given: Any, at: Any, line: int, who: str) -> Tuple[Dict[str, Any], Dict[str, str]]:
        values: Dict[str, Any] = {}
        places: Dict[str, str] = {}
        if given is None:
            return values, places
        if not isinstance(given, Mapping):
            bad(line, f"{who}: options must be a mapping (name: value)")
            return values, places
        lines = {k: n for k, n, _ in _pairs(at)}
        for name, value in given.items():
            here = lines.get(str(name), line)
            try:
                key, made = canonical(str(name), value, path.parent)
            except ValueError as exc:
                bad(here, f"{who}: option {name}: {exc}")
                continue
            if key in values and key not in (HEADER, HOOK_ARGS):
                bad(here, f"{who}: option {name}: {key} is given twice")
            if made is None:
                values[key] = None
            else:
                values = merge(values, {key: made})
            places.update(_places(key, made, f"{path.name} line {here}"))
        return values, places

    for key, line, child in _pairs(node):
        if key == "options":
            preset.values, preset.places = options(data["options"], child, line, "all scans")
        elif key == "select":
            items = data["select"]
            if items is None:
                continue
            if not isinstance(items, list) or not isinstance(child, yaml.SequenceNode):
                bad(line, "select must be a list of {when: {...}, options: {...}}")
                continue
            for item, sub in zip(items, child.value):
                here = sub.start_mark.line + 1
                parts = {k: (n, v) for k, n, v in _pairs(sub)}
                if not isinstance(item, Mapping) or set(parts) != {"when", "options"}:
                    bad(here, "an item of select needs when: and options:, and nothing else")
                    continue
                at_line, when_node = parts["when"]
                if not isinstance(when_node, yaml.MappingNode) or not when_node.value or not all(
                        isinstance(v, yaml.ScalarNode) for _, _, v in _pairs(when_node)):
                    bad(at_line, "when must be a mapping (datasheet column: value or glob)")
                    continue
                # the text as written: 01 stays "01" and yes stays "yes"
                when = {k: str(v.value).strip() for k, _, v in _pairs(when_node)}
                values, places = options(item["options"], parts["options"][1], parts["options"][0],
                                         meant_for(when))
                preset.selects.append(Select(when, values, f"{path.name} line {here}", places))
        else:
            bad(line, f"unknown key {key!r} (a preset has options: and select:)")
    return preset, problems


def _matches(when: Mapping[str, str], row: Row) -> bool:
    for column, pattern in when.items():
        text = row.raw.get(column, "").strip()
        if text != pattern and not fnmatch.fnmatchcase(text, pattern):
            return False
    return True


# ---------------------------------------------------------------- the options of a datasheet

@dataclass
class HookUse:
    """Arguments for one converter hook, given at one place for ``rows``."""

    hook: str
    where: str
    rows: List[Row]
    every: bool = False  # under options: of a preset, for all scans


@dataclass
class Options:
    """The options in force for every converting row of a datasheet."""

    files: List[Path] = field(default_factory=list)
    rows: Dict[int, Dict[str, Any]] = field(default_factory=dict)  # row number -> values
    places: Dict[int, Dict[str, str]] = field(default_factory=dict)  # row number -> option -> where it was set
    problems: List[Problem] = field(default_factory=list)
    hooks: List[HookUse] = field(default_factory=list)

    def of(self, row: Row) -> Dict[str, Any]:
        return self.rows.get(row.number, {})

    def problem(self, row: Row, names: Iterable[str], message: str, level: str = "error") -> Problem:
        """A problem of a row that names its scan and where the options were set."""
        places = self.places.get(row.number, {})
        found: List[str] = []
        for name in names:
            keys = [name]
            if name.startswith(f"{HOOK_ARGS}/"):  # the hook may be written in several ways
                _, hook, arg = name.split("/", 2)
                keys = [k for k in places if k.startswith(f"{HOOK_ARGS}/") and k.split("/", 2)[2] == arg
                        and _is_alias(hook, k.split("/", 2)[1])]
            for place in (places.get(k) for k in keys):
                if place and place not in found:
                    found.append(place)
        column = found[0] if len(found) == 1 and found[0].startswith(OPTION_PREFIX) else None
        tail = "" if column or not found else f" (set in {', '.join(found)})"
        return Problem(row.number, column, f"scan {row.key[1]} ({row.key[0] or '.'}): {message}{tail}", level)

    def where(self, row: Row) -> str:
        """The options of a row and where each was set, for a message."""
        places = self.places.get(row.number, {})
        return ", ".join(f"{describe({k: v})} (set in {places.get(k, '?')})" for k, v in self.of(row).items())

    def unused_hooks(self, seen: Mapping[int, Optional[str]], look: Callable[[Row], Optional[str]]) -> List[Problem]:
        """A warning for each place whose hook arguments a scan does not use.

        ``seen`` maps the numbers of the rows looked at to the name of their hook ("" none, None unknown);
        ``look`` gives it for another row. Arguments for all scans are told when no scan uses them.
        """
        found: List[Problem] = []
        for use in self.hooks:
            rows = [r for r in use.rows if r.number in seen]
            without = [r for r in rows if seen[r.number] is not None and not _is_alias(str(seen[r.number]), use.hook)]
            if not without:
                continue
            end = f"the converter hook {use.hook!r}; its arguments are not applied"
            if use.every:
                if len(without) < len(rows):
                    continue
                others = {r.number: look(r) for r in use.rows if r.number not in seen}
                if any(name and _is_alias(name, use.hook) for name in others.values()):
                    continue
                told = [r for r in use.rows if r.number in seen or others[r.number] is not None]
                found.append(Problem(None, None, f"all scans: no scan to convert uses {end} ({scans_text(told)})", "warning",
                                     file=use.where))
            elif use.where.startswith(OPTION_PREFIX):
                found.extend(Problem(r.number, use.where, f"{scans_text([r])}: does not use {end}", "warning")
                             for r in without)
            else:
                found.append(Problem(None, None, f"{scans_text(without)}: does not use {end}", "warning", file=use.where))
        return found


def replaced_selection(options: Options, row: Row, relpath: str) -> Optional[Problem]:
    """A warning when a split part of the context map replaces a frame selection given for the row, else None."""
    values = options.of(row)
    given = {k: values[k] for k in SELECTION if k in values}
    used = in_force({}, row.part)
    if row.part is None or not given or plain(given) == plain(used):
        return None
    places = options.places.get(row.number, {})
    told = ", ".join(f"{describe({k: v})} (set in {places.get(k, '?')})" for k, v in given.items())
    return Problem(row.number, None, f"scan {row.key[1]} ({row.key[0] or '.'}): {told} not used for {relpath}: "
                                     f"split part {row.part_no} of the context map takes {describe(used)}", "warning")


def load_options(sheet: Datasheet, presets: Sequence[Union[str, Path]] = ()) -> Options:
    """Read the preset files and the ``option:`` cells of ``sheet``; nothing of a scan is read."""
    out = Options()
    base = sheet.path.parent if sheet.path is not None else Path(".")
    files = [Path(p).expanduser() for p in presets]
    beside = base / PRESET_NAME
    if beside.is_file() and beside.resolve() not in [f.resolve() for f in files]:
        files.insert(0, beside)
    loaded: List[Preset] = []
    for path in files:
        preset, problems = load_preset(path, sheet)
        loaded.append(preset)
        out.problems.extend(problems)
    out.files = files
    selects = [s for p in loaded for s in p.selects]
    for sel in selects:
        for column in sel.when:
            if column not in sheet.headers:
                out.problems.append(Problem(None, None, f"when: the datasheet has no column {column!r}", file=sel.where))
    names: Set[str] = set()
    kept: Dict[str, str] = {}  # option -> its first column
    for column in sheet.headers:
        if column.startswith(OPTION_PREFIX):
            try:
                key = canonical_name(column[len(OPTION_PREFIX):])
            except ValueError as exc:
                out.problems.append(Problem(None, column, f"{exc} (all scans)"))
                continue
            if column in names or (key in kept and key not in (HEADER, HOOK_ARGS)):
                out.problems.append(Problem(None, column, f"{key} has two columns: {kept[key]} and {column}"))
            names.add(column)
            kept.setdefault(key, column)
    matched: Dict[int, List[Row]] = {}
    judged: Dict[str, Tuple[Optional[str], List[str]]] = {}
    noted: Dict[str, List[Row]] = {}
    for row in sheet.rows:
        if not row.convert:
            continue
        values: Dict[str, Any] = {}
        places: Dict[str, str] = {}
        for preset in loaded:
            values = merge(values, preset.values)
            places.update(preset.places)
        for i, sel in enumerate(selects):
            if _matches(sel.when, row):
                matched.setdefault(i, []).append(row)
                values = merge(values, sel.values)
                places.update(sel.places)
        for name, text in row.options.items():
            column = OPTION_PREFIX + name
            if text == "" or column not in names:
                continue
            try:
                key, value = canonical(name, _cell_value(text), base)
            except ValueError as exc:
                out.problems.append(Problem(row.number, column, f"scan {row.key[1]} ({row.key[0] or '.'}): {exc}"))
                continue
            values = merge(values, {key: value})
            given = _places(key, value, column)
            places.update(given)
            out.hooks.extend(HookUse(hook, column, [row]) for hook, _ in _hooks_in(given))
        if not values:
            continue
        out.rows[row.number] = values
        out.places[row.number] = places
        mark = json.dumps(plain(values), sort_keys=True)
        if mark not in judged:
            judged[mark] = judge(values)
        error, notes = judged[mark]
        if error:
            out.problems.append(out.problem(row, (*SELECTION, *AFFINE), error))
        for note in notes:
            noted.setdefault(note, []).append(row)
    for note, rows in noted.items():
        problem = out.problem(rows[0], SELECTION, note, "warning")
        problem.message = scans_text(rows) + problem.message[len(scans_text(rows[:1])):]
        out.problems.append(problem)
    converting = [r for r in sheet.rows if r.convert]
    out.hooks[:0] = [
        *(HookUse(hook, where, converting, every=True) for p in loaded for hook, where in _hooks_in(p.places)),
        *(HookUse(hook, where, rows) for i, rows in sorted(matched.items())
          for hook, where in _hooks_in(selects[i].places))]
    for i, sel in enumerate(selects):
        if i not in matched:
            out.problems.append(Problem(None, None, "when matches no converting row of the datasheet", "warning",
                                        file=sel.where))
    return out


def resolved_preset(records: Mapping[str, Mapping[str, Any]]) -> str:
    """A preset file (text) that gives the recorded outputs (relpath -> record) their options again.

    Each record holds ``options`` and ``options_when`` (the datasheet cells of its row). The frames of
    a split part come from the context map, and the parts of a scan share one row: they are listed as comments.
    """
    items: List[Dict[str, Any]] = []
    parts: List[str] = []
    for relpath, rec in records.items():
        options = rec["options"]
        if rec.get("split"):
            parts.append(f"#   {relpath}: {describe({k: v for k, v in options.items() if k in SELECTION})}\n")
            options = {k: v for k, v in options.items() if k not in SELECTION}
        when = {k: glob.escape(v) for k, v in sorted(rec["options_when"].items())}
        item = {"when": when, "options": json.loads(json.dumps(options, sort_keys=True))}  # one text for one content
        if options and item not in items:
            items.append(item)
    head = ("# Written by brkraw-bids: the conversion options of each image in this dataset.\n"
            "# To make the images again: brkraw bids convert ... --preset <this file>\n")
    if parts:
        head += "# Frames taken by the split of the context map (give the same --context-map again):\n" + "".join(parts)
    return head + yaml.safe_dump({"select": items}, sort_keys=False, allow_unicode=False, width=100)
