"""Five gaps measured by the camri team (synthetic data only): one test per gap."""

import argparse
import os
import stat

import pytest

import brkraw
from brkraw_bids import cli
from brkraw_bids.cli import register
from brkraw_bids.convert import RawContentError, convert
from brkraw_bids.datasheet import check, read_datasheet
from brkraw_bids.plan import PlanError

from test_convert import FakeLoader, env, sch  # noqa: F401

HEAD = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,ses,participant:age,sidecar:RepetitionTime\n"
SES_A = "s,1,1,anat,T1w,,01,01,12,\n"
SES_B = "s,2,1,anat,T2w,,01,01,12,\n"
A_REL = "sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz"
B_REL = "sub-01/ses-01/anat/sub-01_ses-01_T2w.nii.gz"


def _tree_bytes(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _seal(root):
    """Make every file and folder under ``root`` read-only."""
    for p in sorted(root.rglob("*"), reverse=True):
        p.chmod(p.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    root.chmod(root.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _unseal(root):
    root.chmod(root.stat().st_mode | stat.S_IWUSR)
    for p in root.rglob("*"):
        p.chmod(p.stat().st_mode | stat.S_IWUSR)


# ---------------------------------------------------------------- gap 1

@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs a user the permission bits apply to")
def test_gap1_sealed_output_folder_is_a_plan_error_before_anything_is_written(env):
    env.sheet.write_text(HEAD + SES_A)
    env.run()
    session = env.bids / "sub-01" / "ses-01"
    assert (env.bids / A_REL).is_file()
    env.sheet.write_text(HEAD + SES_A + SES_B)  # a row is added to the sealed session
    before = _tree_bytes(env.bids)
    _seal(session)
    try:
        with pytest.raises(PlanError) as exc:
            env.run()
    finally:
        _unseal(session)
    assert any("not writable" in str(p) for p in exc.value.problems)
    assert _tree_bytes(env.bids) == before  # root files, state and datasheet copy untouched
    assert not (env.bids / B_REL).exists()


# ---------------------------------------------------------------- gap 2

def test_gap2_added_row_of_the_same_source_keeps_existing_outputs_unchanged(env):
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,12,\n")
    env.run()
    new = "s,3,1,anat,T1w,,02,,15,\n"
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,12,\n" + new)
    res = env.run(existing="skip", dry_run=True)
    status = {i.relpath: i.status for i in res.items}
    assert status["sub-01/anat/sub-01_T1w.nii.gz"] == "unchanged"
    assert status["sub-02/anat/sub-02_T1w.nii.gz"] == "new"
    res = env.run(existing="skip")
    assert res.skipped == [] and res.written.count("sub-02/anat/sub-02_T1w.nii.gz") == 1


def test_gap2_a_changed_row_of_the_same_scan_still_marks_its_output_changed(env):
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,12,\n")
    env.run()
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,13,\n")
    res = env.run(existing="skip", dry_run=True)
    assert [i.status for i in res.items] == ["changed"]


# ---------------------------------------------------------------- gap 3

def test_gap3_sidecar_only_output_is_image_absent_until_a_normal_run(env):
    rel = "sub-01/anat/sub-01_T1w.nii.gz"
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,12,\n")
    env.run(sidecar_only=True)
    assert (env.bids / rel.replace(".nii.gz", ".json")).is_file()
    assert not (env.bids / rel).exists()
    res = env.run(existing="skip")
    assert res.skipped == [] and rel in res.written
    assert (env.bids / rel).read_text() == "v1-1-0"
    again = env.run(existing="skip")
    assert [i.status for i in again.items] == ["unchanged"]


# ---------------------------------------------------------------- gap 4

@pytest.fixture
def absent_raw(env, monkeypatch):
    loader = env.loader

    def load(path):
        if str(path).endswith("gone"):
            raise FileNotFoundError(f"no study at {path}")
        return loader

    monkeypatch.setattr(brkraw, "load", load)
    return env


def test_gap4_converting_row_over_absent_raw_content_is_an_error(absent_raw):
    env = absent_raw
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,12,\ngone,1,1,anat,T1w,,02,,15,\n")
    with pytest.raises(RawContentError) as exc:
        env.run()
    assert "gone" in str(exc.value) and "row 3" in str(exc.value)
    assert not env.bids.exists()  # nothing written
    # a row with Convert off is not affected
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,12,\ngone,1,1,anat,T1w,no,02,,15,\n")
    res = env.run()
    assert "sub-01/anat/sub-01_T1w.nii.gz" in res.written


def test_gap4_cli_exits_non_zero_with_a_clear_message(absent_raw, monkeypatch, capsys, sch):
    env = absent_raw
    monkeypatch.setattr(cli, "_load_schema", lambda path: sch)
    monkeypatch.setattr(cli, "_is_tty", lambda: False)
    env.sheet.write_text(HEAD + "gone,1,1,anat,T1w,,02,,15,\n")
    parser = argparse.ArgumentParser(prog="brkraw")
    register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["bids", "convert", str(env.raw), str(env.sheet), "-o", str(env.bids)])
    assert args.func(args) != 0
    assert "absent or unreadable" in capsys.readouterr().err


# ---------------------------------------------------------------- gap 5

def test_gap5_check_reports_the_physical_line_of_a_row(tmp_path, sch):
    path = tmp_path / "d.csv"
    path.write_text(
        "Source,ScanID,RecoID,DataType,Suffix,Convert,Note,sub\n"
        's,1,1,anat,T1w,,"first line\nsecond line",01\n'  # lines 2-3
        "s,2,1,,T2w,,,02\n"                                  # line 4: missing DataType
        "\n"                                                  # line 5 (blank)
        "s,3,1,anat,T1w,maybe,,03\n",                         # line 6: bad Convert value
        encoding="utf-8", newline="")
    sheet = read_datasheet(path, sch)
    assert [r.number for r in sheet.rows] == [2, 4, 6]
    problems = check(sheet, sch)
    assert sorted(p.row for p in problems if p.level == "error") == [4, 6]
    import brkraw_bids.datasheet as mod
    assert "physical file line" in mod.__doc__


# ---------------------------------------------------------------- state written by 0.1.0

def test_state_written_by_0_1_0_gives_every_output_unchanged(env, monkeypatch):
    import hashlib
    import json
    from pathlib import Path

    import brkraw_bids.convert as conv

    captured = {}
    real_prepare = conv._prepare_maps

    def spy(run, *args, **kwargs):
        real_prepare(run, *args, **kwargs)
        captured["run"] = run
        captured["fallback"] = hashlib.sha256(Path(run.fallback_path).read_bytes()).hexdigest()

    monkeypatch.setattr(conv, "_prepare_maps", spy)
    env.run()
    run = captured["run"]

    def digest(*parts):  # the 0.1.0 digest, restated here
        h = hashlib.sha256()
        for part in parts:
            h.update(part.encode("utf-8") if isinstance(part, str)
                     else json.dumps(part, sort_keys=True, default=str).encode("utf-8"))
            h.update(b"\0")
        return h.hexdigest()

    def fhash(p):
        p = Path(p)
        return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""

    state_path = env.bids / ".brkraw-bids" / "state.json"
    state = json.loads(state_path.read_text())
    for rel, rec in state["outputs"].items():
        assert rec["hash_format"] == conv.HASH_FORMAT
        source = rec["key"][0]
        cmap = run.maps[source]
        meta = {k: v for k, v in cmap["__meta__"].items() if k != "include"}
        fallback = captured["fallback"]
        includes = [fhash(p) for p in cmap["__meta__"].get("include") or []
                    if Path(p) != Path(run.fallback_path)]
        src = digest({**cmap, "__meta__": meta}, fallback, *includes)
        datatype = Path(rel).parent.name
        old = src if rec["kind"] == "extra" else digest(src, run.datatype_hash.get(datatype, ""))
        # 0.1.0 layout: the whole-Source hash and no hash_format key
        rec["context_hash"] = old
        del rec["hash_format"]
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True))

    before = _tree_bytes(env.bids)
    again = env.run()
    assert [i.status for i in again.items] == ["unchanged", "unchanged"]
    assert not any(w.endswith(".gz") for w in again.written)
    after = _tree_bytes(env.bids)
    for k, v in before.items():
        if not k.endswith("state.json"):
            assert after[k] == v
