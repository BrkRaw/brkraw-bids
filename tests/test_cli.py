import argparse
import csv
import warnings

import pytest

import brkraw
from brkraw_bids import datasheet
from brkraw_bids.cli import register
from brkraw_bids.helper import helper
from brkraw_bids.schema import load_bids_schema

from test_helper import FakeStudy, make_root, read  # noqa: F401  (fixtures below)


@pytest.fixture
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


@pytest.fixture
def fake(monkeypatch):
    reg = {}

    def load(path):
        if str(path) not in reg:
            raise RuntimeError(f"not a study: {path}")
        return reg[str(path)]

    monkeypatch.setattr(brkraw, "load", load)
    return reg


def run(argv):
    parser = argparse.ArgumentParser(prog="brkraw")
    register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(argv)
    return args.func(args)


def one_study(tmp_path, fake):
    return make_root(tmp_path, fake, {"s1": FakeStudy("m1", {1: ("EPI", [1]), 2: ("FLASH", [1])})})


def test_helper_writes_sheet(tmp_path, fake, capsys):
    root = one_study(tmp_path, fake)
    out = tmp_path / "d.csv"
    assert run(["bids", "helper", str(root), "-o", str(out)]) == 0
    rows = read(out)
    assert [r["Suffix"] for r in rows] == ["bold", "T1w"]
    assert "2 rows appended" in capsys.readouterr().out


def test_helper_dry_run_writes_nothing(tmp_path, fake, capsys):
    root = one_study(tmp_path, fake)
    out = tmp_path / "d.csv"
    assert run(["bids", "helper", str(root), "-o", str(out), "--dry-run"]) == 0
    assert not out.exists()
    assert "would append" in capsys.readouterr().out


def test_helper_entities_add_columns(tmp_path, fake):
    root = one_study(tmp_path, fake)
    out = tmp_path / "d.csv"
    assert run(["bids", "helper", str(root), "-o", str(out), "--entities", "acq,ce"]) == 0
    rows = read(out)
    assert rows[0]["acq"] == "" and rows[0]["ce"] == ""


def test_helper_usage_errors(tmp_path, fake):
    root = one_study(tmp_path, fake)
    assert run(["bids", "helper", str(root), "-o", str(tmp_path / "d.txt")]) == 2
    assert run(["bids", "helper", str(root), "-o", str(tmp_path / "d.csv"),
                "--entities", "bogus"]) == 2


def test_check_exit_codes(tmp_path, capsys):
    good = tmp_path / "good.csv"
    good.write_text("Source,ScanID,RecoID,DataType,Suffix,Convert,Note,sub\n"
                    "s1,1,1,anat,T1w,yes,,m1\n")
    assert run(["bids", "check", str(good)]) == 0
    assert "0 errors" in capsys.readouterr().out
    bad = tmp_path / "bad.csv"
    bad.write_text("Source,ScanID,RecoID,DataType,Suffix,Convert,Note,sub\n"
                   "s1,1,1,anat,T1w,maybe,,m1\n")
    assert run(["bids", "check", str(bad)]) == 1
    out = capsys.readouterr().out
    assert "row 2 [Convert]: error: invalid value" in out


def test_check_help_names_what_only_convert_can_tell(capsys):
    with pytest.raises(SystemExit) as done:
        run(["bids", "check", "--help"])
    assert done.value.code == 0
    text = " ".join(capsys.readouterr().out.split())  # argparse wraps to the width of the terminal
    assert ("whether a header value or unit survives the converter hook of a scan shows only in the finished image; "
            "check makes no image, so brkraw bids convert reports it") in text


def test_append_counts_empty_convert_for_runs(tmp_path, fake, sch):
    root = one_study(tmp_path, fake)
    out = tmp_path / "d.csv"
    out.write_text("Source,ScanID,RecoID,DataType,Suffix,Convert,Note,sub,ses,run\n"
                   "s1,9,1,func,bold,,,m1,,1\n")
    res = helper(root, out, schema=sch)
    bold = [r for r in res.rows_appended if r["Suffix"] == "bold"]
    assert bold and bold[0]["run"] == "2"


def test_convert_enabled_shared():
    assert datasheet.convert_enabled("") and datasheet.convert_enabled("YES")
    assert not datasheet.convert_enabled("no")


def test_metadata_field_accessor(sch):
    spec = sch.metadata_field("RepetitionTime")
    assert spec is not None and spec.get("type")
    assert sch.metadata_field("NoSuchField") is None
