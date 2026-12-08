import argparse
import json
import warnings

import pytest
import yaml

import brkraw
from brkraw_bids import hooks as hooks_mod
from brkraw_bids.cli import register
from brkraw_bids.convert import convert
from brkraw_bids.datasheet import check, read_datasheet
from brkraw_bids.hooks import HookMapping
from brkraw_bids.plan import make_plan
from brkraw_bids.schema import load_bids_schema

HEAD = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,ses,acq,run\n"


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


def write_overlay(tmp_path, name="ov.yaml", pairs=(("anat", "xyz"), ("anat", "T2w"))):
    rules = {}
    for i, (dt, sf) in enumerate(pairs):
        rules[f"r{i}"] = {"datatypes": [dt], "suffixes": [sf],
                          "entities": {"subject": "required", "session": "optional", "acq": "optional",
                                       "run": "required" if sf == "xyz" else "optional"},
                          "extensions": [".nii.gz"]}
    data = {"objects": {"suffixes": {sf: {"value": sf} for _, sf in pairs}},
            "rules": {"files": {"raw": {"grp": rules}}}}
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data))
    return path


def mapping(path, name="myhook", problems=()):
    return HookMapping(name=name, version="1", manifest_path=path.parent / "m.yaml",
                       schema_overlay=path, problems=list(problems))


@pytest.fixture
def ov(tmp_path, sch):
    return sch.with_overlays([mapping(write_overlay(tmp_path))])


def sheet(tmp_path, sch, text):
    p = tmp_path / "d.csv"
    p.write_text(HEAD + text)
    return read_datasheet(p, sch)


def test_with_overlays_adds_pair(sch, ov):
    assert not ov.is_known("anat", "xyz")
    assert ov.overlay_source("anat", "xyz") == "myhook"
    assert ov.overlay_source("anat", "T1w") is None
    assert sch.overlay_source("anat", "xyz") is None  # original unchanged
    assert ov.allowed_entities("anat", "xyz") == {"sub": "required", "ses": "optional",
                                                  "acq": "optional", "run": "required"}
    assert ov.build_filename({"sub": "01", "run": "2"}, "xyz", ".nii.gz", "anat") == "sub-01_run-2_xyz.nii.gz"


def test_official_pair_wins(sch, ov):
    assert ov.overlay_source("anat", "T2w") is None
    assert ov.allowed_entities("anat", "T2w") == sch.allowed_entities("anat", "T2w")


def test_check_overlay_rows(tmp_path, sch, ov):
    ds = sheet(tmp_path, sch, "s,1,1,anat,xyz,,01,,,\ns,2,1,anat,xyz,,01,,,3\ns,3,1,anat,xyz,,01,,,4\n")
    msgs = [str(p) for p in check(ds, ov)]
    assert any("missing required entity 'run'" in m for m in msgs)
    assert not any("non-standard" in m for m in msgs)
    assert sum(1 for m in msgs if m.startswith("error")) == 1
    bad = sheet(tmp_path, sch, "s,1,1,anat,xyz,,01,,,3\n")
    bad.rows[0].entities["task"] = "x"
    assert any("entity 'task' is not allowed" in str(p) for p in check(bad, ov))
    assert check(sheet(tmp_path, sch, "s,1,1,anat,xyz,,01,,,3\n"), ov) == []
    plain = [str(p) for p in check(sheet(tmp_path, sch, "s,1,1,anat,xyz,,01,,,3\n"), sch)]
    assert any("non-standard" in m for m in plain)


def test_plan_overlay(tmp_path, sch, ov):
    ds = sheet(tmp_path, sch, "s,1,1,anat,xyz,,01,pre,,2\n")
    plan = make_plan(ds, ov, tmp_path / "bids", overlays=[])
    out = plan.outputs[0]
    assert out.kind == "overlay"
    assert out.relpath == "sub-01/ses-pre/anat/sub-01_ses-pre_run-2_xyz.nii.gz"
    assert ("**/*_xyz.*", "suffix xyz from the schema overlay of myhook") in plan.bidsignore
    assert not any("non-standard" in str(w) for w in plan.warnings)


def test_plan_overlays_argument(tmp_path, sch):
    ds = sheet(tmp_path, sch, "s,1,1,anat,xyz,,01,,,2\n")
    plan = make_plan(ds, sch, tmp_path / "bids", overlays=[mapping(write_overlay(tmp_path))])
    assert plan.outputs[0].kind == "overlay"
    plain = make_plan(ds, sch, tmp_path / "bids2", overlays=[])
    assert plain.outputs[0].kind == "nonstandard"


class FakeImage:
    def to_filename(self, path):
        with open(path, "w") as fh:
            fh.write("x")


class FakeLoader:
    def convert(self, scan, reco=None):
        return FakeImage()

    def get_metadata(self, scan, reco=None, spec=None):
        return {"Manufacturer": "Bruker"}


def test_convert_overlay(tmp_path, sch, monkeypatch):
    monkeypatch.setattr(brkraw, "load", lambda path: FakeLoader())
    raw = tmp_path / "raw"
    raw.mkdir()
    sh = tmp_path / "s.csv"
    sh.write_text(HEAD + "s,1,1,anat,xyz,,01,,,2\n")
    bids = tmp_path / "bids"
    res = convert(raw, sh, bids, schema=sch, overlays=[mapping(write_overlay(tmp_path))])
    rel = "sub-01/anat/sub-01_run-2_xyz.nii.gz"
    assert rel in res.written and (bids / rel).is_file()
    ignore = (bids / ".bidsignore").read_text()
    assert "suffix xyz from the schema overlay of myhook" in ignore and "**/*_xyz.*" in ignore
    state = json.loads((bids / ".brkraw-bids" / "state.json").read_text())
    assert state["outputs"][rel]["kind"] == "overlay"
    report = json.loads((bids / ".brkraw-bids" / "report.json").read_text())
    assert report["kinds"][rel] == "overlay"


def run_cli(argv):
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(argv)
    return args.func(args)


def test_cli_no_hook_overlays(tmp_path, sch, monkeypatch, capsys):
    m = mapping(write_overlay(tmp_path))
    monkeypatch.setattr(hooks_mod, "discover", lambda schema, hooks=None: [m])
    p = tmp_path / "d.csv"
    p.write_text(HEAD + "s,1,1,anat,xyz,,01,,,2\n")
    assert run_cli(["bids", "check", str(p)]) == 0
    assert "non-standard" not in capsys.readouterr().out
    run_cli(["bids", "check", str(p), "--no-hook-overlays"])
    assert "non-standard" in capsys.readouterr().out


def test_mapping_with_errors_skipped(tmp_path, sch):
    m = mapping(write_overlay(tmp_path), problems=[("error", "boom")])
    assert sch.with_overlays([m]).overlay_source("anat", "xyz") is None
    broken = tmp_path / "broken.yaml"
    broken.write_text("not: [valid")
    assert sch.with_overlays([mapping(broken)]).overlay_source("anat", "xyz") is None
