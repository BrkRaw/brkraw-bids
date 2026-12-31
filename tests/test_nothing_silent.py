"""Whatever the user gives is applied or told: one table over every way to give something (B4, B5).

A row of ``TABLE`` is a way to give something, a column is a way to get it wrong. Every cell holds the cases to
try, or the reason why it cannot occur. A case passes when ONE line of the errors or warnings holds all the
expected texts: the place (file and line, column, or the map's key) and the scan.
"""

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List

import pytest

from brkraw.cli.main import main as brkraw_main

from brkraw_bids.convert import IncompleteError
from brkraw_bids.plan import PlanError

from test_options import (DWI, ECHOES, EPI, HEAD, MEGRE, T1, Env, _hooks, _synthetic_layout_info,  # noqa: F401
                          env, raw, sch, user_map)

COLUMNS = ("misspelled name", "wrong value", "not usable for this scan")


@dataclass
class Case:
    said: List[str]  # all in one line
    rows: List[str] = field(default_factory=lambda: [DWI, T1])
    preset: Any = None
    cell: Any = None  # (option, value) for every row
    umap: Any = None
    meta: Dict[str, str] = field(default_factory=dict)
    head: str = HEAD
    write: bool = False  # known only from the written image


def parts(**bids):
    """Two split parts; the first has more ``bids`` values."""
    return [{**ECHOES[0], "bids": {"echo": 1, **bids}}, ECHOES[1]]


def split(value, **more):
    return {"bids": {}, "split": [{"value": value, **more}]}


def options(values, *said, **kw):
    return Case(["p.yaml line 2", *said], preset={"options": values}, **kw)


def select(values, *said, **kw):
    return Case(["p.yaml line 4", *said], **kw,
                preset="select:\n  - when: {ScanID: '*'}\n    options:\n      " + json.dumps(values)[1:-1] + "\n")


def column(values, *said, **kw):
    (name, value), = values.items()
    return Case([f"option:{name}]", *said], cell=(name, value), **kw)


NO_HOOK = {"hook_args_by_name": {"nohook": {"a": 1}}}
NO_ARGUMENT = {"hook_args_by_name": {"dti": {"flip_xx": True}}}
NO_MAPPING = {"hook_args_by_name": {"dti": 3}}
NO_FLIP = {"hook_args_by_name": {"brkraw-dti": {"flip_x": "maybe"}}}
FLIP = {"hook_args_by_name": {"dti": {"flip_x": True}}}

TABLE = {
    "map: bids key": {
        "misspelled name": [
            Case(["context map", "scan 5, 1 (s)", "bids.aqc is not a BIDS entity"], umap={"bids": {"aqc": "x"}})],
        "wrong value": [
            Case(["sub-01_acq-a_b_T1w", "scan 1", "invalid label 'a b' for entity 'acq'"], [T1],
                 umap={"bids": {"acq": "a b"}})],
        "not usable for this scan": [
            Case(["sub-01_inv-1_T1w", "scan 1", "entity 'inv' is not allowed for anat/T1w"], [T1], umap={"bids": {"inv": 1}}),
            Case(["bids.sub is not used for row 2", "scan 1 (s)"], [T1], umap={"bids": {"sub": "99"}})],
    },
    "map: bids key of a split part": {
        "misspelled name": [
            Case(["context map", "scan 2 (s)", "bids.aqc of split part 1 is not a BIDS entity"], [MEGRE],
                 umap=split(parts(aqc="x")))],
        "wrong value": [
            Case(["scan 2, split part 1", "invalid label 'a b' for entity 'acq'"], [MEGRE], umap=split(parts(acq="a b")))],
        "not usable for this scan": [
            Case(["scan 2, split part 1", "entity 'dir' is not allowed for anat/MEGRE"], [MEGRE],
                 umap=split(parts(dir="x"))),
            Case(["scan 2 (s)", "echo=7 of the datasheet is not used for split part 2", "gives 2"], [MEGRE + "7"],
                 umap=split(ECHOES))],
    },
    "map: bids key in a rule (when, from, map, default)": {
        "misspelled name": [
            Case(["scan 5, 1 (s)", "bids.acq asks for 'Protcol'"],
                 umap={"bids": {"acq": [{"when": {"Protcol": "x"}, "value": "a"}]}}),
            Case(["scan 5, 1 (s)", "bids.acq asks for 'ScnID'"], umap={"bids": {"acq": {"from": "ScnID"}}}),
            Case(["scan 5 (s)", "bids.aqc is not"], umap={"bids": {"aqc": [{"when": {"ScanID": 5}, "value": "x"}]}}),
            Case(["scan 1 (s)", "bids.aqc is not"], umap={"bids": {"aqc": {"from": "ScanID", "map": {1: "x"}}}}),
            Case(["scan 2 (s)", "bids.aqc of split part 1"], [MEGRE],
                 umap={"bids": {}, "split": {"from": "ScanID", "map": {2: parts(aqc="x")}}}),
            Case(["scan 2 (s)", "bids.aqc of split part 1"], [MEGRE],
                 umap={"bids": {}, "split": {"from": "ScanID", "map": {}, "default": parts(aqc="x")}})],
        "wrong value": [  # the rule is wrong for every scan: brkraw names the file and the key
            Case(["map.yaml", "bids.acq", "unknown word(s) ['frm']"], umap={"bids": {"acq": {"frm": "ScanID"}}})],
        "not usable for this scan": [
            Case(["bids.aqc of split part 1", "no scan to convert takes a value"], [T1],
                 umap=split(parts(aqc="x"), when={"ScanID": 99}))],
    },
    "map: convert and split": {
        "misspelled name": [
            Case(["map.yaml", "'convrt'"], umap={"convrt": False}),
            Case(["scan 2 (s)", "part 1 has unknown key(s) ['frame']"], [MEGRE],
                 umap=split([{"axis": "echo", "frames": 0, "frame": 1}]))],
        "wrong value": [
            Case(["scan 1 (s)", "convert: 'no' is neither true nor false"], [T1], umap={"convert": "no"}),
            Case(["scan 2 (s)", "frame 9 out of range"], [MEGRE], umap=split([{"axis": "echo", "frames": 9}]))],
        "not usable for this scan": [Case(["row 2", "scan 1 (s)", "no frame axis"], [T1], umap=split(ECHOES))],
    },
    "map: a namespace of the user": {
        "misspelled name": [
            Case(["every scan", "bdis.acq is used by no layout_template and no rule"], umap={"bdis": {"acq": "x"}}),
            Case(["scan 5, 1 (s)", "my.x is used by no"], umap={"bids": {}, "my": {"x": "x"}})],
        "wrong value": "any text is a value; a name it gives to a file is judged as layout_template",
        "not usable for this scan": [
            Case(["scan 5 (s)", "empty tag {my.name}"], umap={"bids": {}, "my": {"name": {"from": "ScanID", "map": {1: "a"}}}},
                 meta={"layout_template": "sub-{bids.sub}/x/{my.name}{bids.suffix}"})],
    },
    "map: layout_template and on_collision": {
        "misspelled name": [
            Case(["every scan", "layout_template asks for {bids.sbu}"], umap={"bids": {}},
                 meta={"layout_template": "sub-{bids.sub}/x/{bids.suffix}[_{bids.sbu}]"}),
            Case(["map.yaml", "unknown __meta__ key(s) ['on_colision']"], umap={}, meta={"on_colision": "suffix"})],
        "wrong value": [Case(["map.yaml", "on_collision must be"], umap={}, meta={"on_collision": "sufix"})],
        "not usable for this scan": [
            Case(["sub-01_T1w_2", "scan 4", "BIDS does not allow it"], [T1, "s,4,1,anat,T1w,yes,01,"], umap={},
                 meta={"on_collision": "suffix"})],
    },
    "map: sidecar field": {
        "misspelled name": "a field BIDS does not know is written under its name: nothing is left out, a site may have its own",
        "wrong value": "the value is written as given; the BIDS validator judges the sidecar",
        "not usable for this scan": [
            Case(["scan 1 (s)", "sidecar.EchoTime is not used", "sidecar:EchoTime"], [T1 + ",0.5"],
                 umap={"sidecar": {"EchoTime": 0.1}}, head=HEAD + ",sidecar:EchoTime"),
            Case(["scan 1 (s)", "sidecar.Foo asks for 'Nope'"], [T1], umap={"sidecar": {"Foo": {"from": "Nope"}}}),
            Case(["scan 2 (s)", "sidecar:EchoTime of the datasheet is not used for split part 1"], [MEGRE + ",0.5"],
                 umap=split(ECHOES), head=HEAD + ",sidecar:EchoTime")],
    },
    "options:": {
        "misspelled name": [options({"spce": "raw"}, "all scans", "--spce")],
        "wrong value": [options({"space": "mars"}, "all scans", "invalid choice: 'mars'")],
        "not usable for this scan": [
            options({"cycle_index": 0}, "scan 1 (s)", "the scan has one cycle"),
            options({"frames": 0}, "scan 1 (s)", "no frame axis")],
    },
    "select:": {
        "misspelled name": [select({"spce": "raw"}, "scan 5, 1 (s)", "--spce")],
        "wrong value": [select({"space": "mars"}, "scan 5, 1 (s)", "invalid choice: 'mars'")],
        "not usable for this scan": [select({"cycle_index": 0}, "scan 1 (s)", "the scan has one cycle")],
    },
    "option: column": {
        "misspelled name": [column({"spce": "raw"}, "header", "all scans", "--spce")],
        "wrong value": [column({"space": "mars"}, "row 3", "scan 1 (s)", "invalid choice: 'mars'")],
        "not usable for this scan": [column({"cycle_index": 0}, "row 3", "scan 1 (s)", "the scan has one cycle")],
    },
    "hook arguments in options:": {
        "misspelled name": [
            options(NO_HOOK, "all scans", "Converter hook not found: 'nohook'"),
            options(NO_ARGUMENT, "scan 5 (s)", "'dti' names no argument flip_xx")],
        "wrong value": [
            options(NO_MAPPING, "all scans", "hook 'dti' must map to a dict"),
            options({"hook_args_by_name": {"dti": None}}, "all scans", "brkraw reads none for 'dti'"),
            options({"hook_arg": "dti:flip_x"}, "all scans", "HOOK:KEY=VALUE"),
            options(NO_FLIP, "scan 5 (s)", "flip_x='maybe'", "changes nothing")],
        "not usable for this scan": [
            options(FLIP, "all scans", "no scan to convert uses the converter hook 'dti'", "scan 1, 2 (s)", rows=[T1, MEGRE + "1"]),
            options({"hook_args_by_name": {"dti": {"t_units": "msec"}}}, "scan 5 (s)", "the option t_units ('sec') wins"),
            options({"hook_args_by_name": {"dti": {"space": "raw"}}}, "scan 5 (s)", "space: an option of brkraw")],
    },
    "hook arguments in select:": {
        "misspelled name": [
            select(NO_HOOK, "scan 5, 1 (s)", "Converter hook not found: 'nohook'"),
            select(NO_ARGUMENT, "scan 5 (s)", "'dti' names no argument flip_xx")],
        "wrong value": [
            select(NO_MAPPING, "scan 5, 1 (s)", "hook 'dti' must map to a dict"),
            select(NO_FLIP, "scan 5 (s)", "flip_x='maybe'", "changes nothing")],
        "not usable for this scan": [  # scan 5 uses the hook, scan 1 does not
            select(FLIP, "scan 1 (s): does not use the converter hook 'dti'")],
    },
    "hook arguments in an option: column": {
        "misspelled name": [
            column(NO_HOOK, "row 3", "scan 1 (s)", "Converter hook not found: 'nohook'"),
            column(NO_ARGUMENT, "row 2", "scan 5 (s)", "'dti' names no argument flip_xx")],
        "wrong value": [
            column(NO_MAPPING, "row 3", "scan 1 (s)", "hook 'dti' must map to a dict"),
            column(NO_FLIP, "row 2", "scan 5 (s)", "flip_x='maybe'", "changes nothing")],
        "not usable for this scan": [column(FLIP, "row 3", "scan 1 (s): does not use the converter hook 'dti'")],
    },
    "header values in options:": {
        "misspelled name": [options({"header": {"foo": 1}}, "all scans", "Unknown NIfTI header fields: ['foo']")],
        "wrong value": [options({"header": {"cal_max": "abc"}}, "all scans", "'abc'")],
        "not usable for this scan": [
            options({"header": {"descrip": "x"}}, "scan 5 (s)", "does not carry descrip", write=True)],
    },
    "header values in select:": {
        "misspelled name": [select({"header": {"foo": 1}}, "scan 5, 1 (s)", "Unknown NIfTI header fields: ['foo']")],
        "wrong value": [select({"header": {"cal_max": "abc"}}, "scan 5, 1 (s)", "'abc'")],
        "not usable for this scan": [select({"header": {"descrip": "x"}}, "scan 5 (s)", "does not carry descrip", write=True)],
    },
    "header values in an option: column": {
        "misspelled name": [column({"header": {"foo": 1}}, "row 3", "scan 1 (s)", "Unknown NIfTI header fields: ['foo']")],
        "wrong value": [column({"header": {"cal_max": "abc"}}, "row 3", "scan 1 (s)", "'abc'")],
        "not usable for this scan": [
            column({"header": {"descrip": "x"}}, "row 2", "scan 5 (s)", "does not carry descrip", write=True)],
    },
    "command line": {  # tried in test_command_line
        "misspelled name": ["--prest"],
        "wrong value": ["--preset", "--context-map"],
        "not usable for this scan": "the command line names files only; what is in them stands in the rows above",
    },
}
CASES = [pytest.param(case, id=f"{way} | {column_} {n}") for way, cells in TABLE.items() for column_, cell in cells.items()
         if way != "command line" and not isinstance(cell, str) for n, case in enumerate(cell)]


def test_the_table_has_no_empty_cell():
    for way, cells in TABLE.items():
        assert tuple(cells) == COLUMNS, way
        assert all(cells.values()), way


def lines(env, case):
    """Every line brkraw-bids says about a case."""
    head, rows = case.head, list(case.rows)
    if case.cell:
        name, value = case.cell
        text = json.dumps(value) if isinstance(value, dict) else str(value)
        head += f",option:{name}"
        rows = [row + ',"' + text.replace('"', '""') + '"' for row in rows]
    env.sheet(*rows, head=head)
    kw = {"dry_run": not case.write}
    if case.preset is not None:
        kw["presets"] = [env.preset(case.preset)]
    if case.umap is not None:
        kw["context_map"] = user_map(env, case.umap, **case.meta)
    try:
        res = env.run(**kw)
    except PlanError as exc:
        return [str(p) for p in exc.problems]
    except IncompleteError as exc:
        return exc.lines()
    except ValueError as exc:
        return [str(exc)]
    return res.warnings + [f"{e['path']} {' '.join(e['missing'])}" for e in res.incomplete]


@pytest.mark.parametrize("case", CASES)
def test_given_and_not_applied_is_told(env, monkeypatch, case):
    _hooks(monkeypatch, env.tmp)
    told = lines(env, case)
    assert any(all(part in line for part in case.said) for line in told), told


@pytest.mark.parametrize("values", [{"space": "raw"}, FLIP, {"header": {"cal_max": 3.0}}])
def test_what_is_applied_raises_no_line(env, monkeypatch, values):
    """The same table must not cry wolf."""
    _hooks(monkeypatch, env.tmp)
    row = T1 if "header" in values else DWI
    assert lines(env, options(values, rows=[row], write=True)) == []


def test_command_line(env, capsys):
    env.sheet(T1)
    base = ["bids", "convert", str(env.raw), str(env.path), "-o", str(env.bids)]
    with pytest.raises(SystemExit) as stop:
        brkraw_main([*base, "--prest", "p.yaml"])
    assert stop.value.code == 2 and "--prest" in capsys.readouterr().err
    for flag in ("--preset", "--context-map"):
        assert brkraw_main([*base, flag, str(env.tmp / "nope.yaml")]) == 2
        assert "nope.yaml" in capsys.readouterr().err
    assert not env.bids.exists()


def test_check_tells_the_same_lines_without_writing(env, monkeypatch, capsys):
    _hooks(monkeypatch, env.tmp)
    env.sheet(DWI, T1)
    preset = env.preset({"select": [{"when": {"ScanID": "*"}, "options": FLIP}]})
    assert brkraw_main(["bids", "check", str(env.path), "--raw-root", str(env.raw), "--preset", str(preset)]) == 0
    assert "p.yaml line 3: scan 1 (s): does not use the converter hook 'dti'" in capsys.readouterr().out


def test_an_error_hides_no_warning(env, monkeypatch, capsys):
    """An error in one row and the warnings about the whole preset are told in one run."""
    _hooks(monkeypatch, env.tmp)
    preset = env.preset({"options": FLIP, "select": [{"when": {"ScanID": 99}, "options": {"space": "raw"}},
                                                     {"when": {"ScanID": 4}, "options": {"frames": 99}}]})
    base = [str(env.path), "--preset", str(preset)]
    runs = [["bids", "convert", str(env.raw), *base, "-o", str(env.bids)],
            ["bids", "check", *base, "--raw-root", str(env.raw)]]
    unmatched, unused = "when matches no converting row", "no scan to convert uses the converter hook 'dti'"
    env.sheet(T1, EPI)  # the options do not fit one scan
    for argv in runs:
        assert brkraw_main(argv) == 1
        told = capsys.readouterr()
        assert "out of range" in told.out + told.err
        assert told.out.count(unmatched) == 1 and told.out.count(unused) == 1
    env.sheet(T1, MEGRE)  # the datasheet itself is wrong: no scan is opened to look for its hook
    for argv in runs:
        assert brkraw_main(argv) == 1
        told = capsys.readouterr()
        assert "missing required entity 'echo'" in told.out + told.err
        # scan 4 is not in this sheet: neither select entry matches a row
        lines = [line for line in told.out.splitlines() if unmatched in line]
        assert len(lines) == 2 and "p.yaml line 6:" in lines[0] and "p.yaml line 10:" in lines[1]
    assert not env.bids.exists()


def test_a_key_given_twice_is_told(env):
    env.sheet(T1)
    text = env.errors(presets=[env.preset("options:\n  space: raw\n  space: scanner\n  t-units: sec\n  t_units: msec\n")])
    assert "p.yaml line 3: space is given twice" in text and "p.yaml line 5: all scans: option t_units" in text
    env.sheet(T1 + ",raw,raw", head=HEAD + ",option:space,option:space")
    assert "space has two columns" in env.errors()
    env.sheet(T1)
    umap = env.preset("__meta__: {category: context_map, name: u, version: '1'}\nbids: {acq: a, acq: b}\n", "map.yaml")
    assert any("map.yaml line 2: acq is given twice" in w for w in env.run(context_map=umap, dry_run=True).warnings)


def test_an_empty_value_in_a_split_part_empties_the_name(env):
    env.sheet(MEGRE)
    res = env.run(dry_run=True, context_map=user_map(env, {"bids": {"acq": "x"}, "split": [{"value": parts(acq=None)}]}))
    assert [i.relpath for i in res.items] == [
        "sub-02/anat/sub-02_echo-1_MEGRE.nii.gz", "sub-02/anat/sub-02_acq-x_echo-2_MEGRE.nii.gz"]


def test_hook_arguments_for_all_scans_are_quiet_when_one_scan_uses_them(env, monkeypatch):
    _hooks(monkeypatch, env.tmp)
    preset = env.preset({"options": FLIP})
    env.sheet(DWI)
    env.run(presets=[preset])
    env.sheet(DWI, T1)  # the scan with the hook is unchanged now and still counts
    assert not any("converter hook" in w for w in env.run(presets=[preset]).warnings)
