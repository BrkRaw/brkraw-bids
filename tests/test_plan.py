import json
import warnings

import pytest

from brkraw_bids.datasheet import read_datasheet
from brkraw_bids.plan import PlanError, format_plan, load_state, make_plan
from brkraw_bids.schema import load_bids_schema

HEAD = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,ses,task\n"


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


def plan_of(tmp_path, sch, text, root=None):
    p = tmp_path / "d.csv"
    p.write_text(text)
    root = root or tmp_path / "bids"
    return make_plan(read_datasheet(p, sch), sch, root)


def test_layout_with_and_without_ses(tmp_path, sch):
    plan = plan_of(tmp_path, sch, HEAD + "s,1,1,anat,T1w,,01,,\ns,2,1,anat,T1w,,01,pre,\n")
    a, b = plan.outputs
    assert a.relpath == "sub-01/anat/sub-01_T1w.nii.gz"
    assert a.sidecar_relpath == "sub-01/anat/sub-01_T1w.json"
    assert a.kind == "standard" and a.extra_relpaths == []
    assert b.relpath == "sub-01/ses-pre/anat/sub-01_ses-pre_T1w.nii.gz"
    assert plan.bidsignore == [(".brkraw-bids/", "brkraw-bids state directory")]


def test_dwi_extras(tmp_path, sch):
    plan = plan_of(tmp_path, sch, HEAD + "s,1,1,dwi,dwi,,01,,\n")
    assert plan.outputs[0].extra_relpaths == ["sub-01/dwi/sub-01_dwi.bval",
                                              "sub-01/dwi/sub-01_dwi.bvec"]


def test_convert_no_skipped(tmp_path, sch):
    plan = plan_of(tmp_path, sch, HEAD + "s,1,1,anat,T1w,no,01,,\ns,2,1,anat,T2w,,01,,\n")
    assert [o.key for o in plan.outputs] == [("s", "2", "1")]


def test_extra_and_nonstandard(tmp_path, sch):
    plan = plan_of(tmp_path, sch, HEAD + "s,1,1,extra,loc,,01,x,\ns,2,1,myd,foo,,01,,\n")
    ex, ns = plan.outputs
    assert ex.kind == "extra" and ex.relpath == "sub-01/ses-x/extra/sub-01_ses-x_loc.nii.gz"
    assert ns.kind == "nonstandard" and ns.relpath == "sub-01/myd/sub-01_foo.nii.gz"
    pats = [p for p, _ in plan.bidsignore]
    assert pats == [".brkraw-bids/", "**/extra/", "**/*_foo.*"]
    assert all(reason for _, reason in plan.bidsignore)
    assert any("non-standard" in str(w) for w in plan.warnings)


def test_row_hash_column_order(tmp_path, sch):
    a = plan_of(tmp_path, sch, "Source,ScanID,RecoID,DataType,Suffix,sub\ns,1,1,anat,T1w,01\n")
    b = plan_of(tmp_path, sch, "sub,Suffix,DataType,RecoID,ScanID,Source\n01,T1w,anat,1,1,s\n")
    c = plan_of(tmp_path, sch, "sub,Suffix,DataType,RecoID,ScanID,Source\n02,T1w,anat,1,1,s\n")
    assert a.outputs[0].row_hash == b.outputs[0].row_hash != c.outputs[0].row_hash


def test_check_errors_raise(tmp_path, sch):
    with pytest.raises(PlanError) as ei:
        plan_of(tmp_path, sch, HEAD + "s,1,1,func,bold,,01,,\ns,2,1,anat,T1w,,,,\n")
    assert len(ei.value.problems) >= 2


def write_state(root, outputs):
    (root / ".brkraw-bids").mkdir(parents=True)
    (root / ".brkraw-bids" / "state.json").write_text(
        json.dumps({"version": 1, "outputs": outputs}))


def touch(root, rel):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")


def test_load_state_missing(tmp_path):
    assert load_state(tmp_path)["outputs"] == {}


def test_compare_statuses(tmp_path, sch):
    root = tmp_path / "bids"
    text = HEAD + ("s,1,1,anat,T1w,,01,,\ns,2,1,anat,T2w,,01,,\ns,3,1,anat,FLAIR,,01,,\n"
                   "s,4,1,anat,T1w,,02,,\n")
    plan = plan_of(tmp_path, sch, text, root)
    o_same, o_chg, o_new, o_bare = plan.outputs
    rec = lambda o, **kw: {"key": list(o.key), "row_hash": o.row_hash, "spec_version": "1",  # noqa: E731
                           "schema_version": plan.schema_version, "files": o.files, **kw}
    for o in (o_same, o_chg):
        for f in o.files:
            touch(root, f)
    touch(root, o_bare.relpath)  # on disk, no record
    write_state(root, {
        o_same.relpath: rec(o_same),
        o_chg.relpath: rec(o_chg, row_hash="old"),
        "sub-09/anat/sub-09_T1w.nii.gz": {"files": ["sub-09/anat/sub-09_T1w.nii.gz"]},
    })
    items = {i.relpath: i for i in plan.compare(load_state(root), spec_version="1")}
    assert items[o_same.relpath].status == "unchanged"
    assert items[o_chg.relpath].status == "changed" and "row_hash" in items[o_chg.relpath].changes
    assert items[o_new.relpath].status == "new"
    assert items[o_bare.relpath].status == "changed"
    assert "without a record" in items[o_bare.relpath].changes[0]
    assert items["sub-09/anat/sub-09_T1w.nii.gz"].status == "orphan"
    # spec version change, missing file
    items = {i.relpath: i for i in plan.compare(load_state(root), spec_version="2")}
    assert "spec_version" in items[o_same.relpath].changes
    (root / o_same.sidecar_relpath).unlink()
    items = {i.relpath: i for i in plan.compare(load_state(root), spec_version="1")}
    assert items[o_same.relpath].status == "changed"
    out = format_plan(list(items.values()))
    assert out.splitlines()[-1] == "total: 1 new, 0 unchanged, 3 changed, 1 orphan"
    assert f"new       {o_new.relpath}" in out


def test_plan_writes_nothing(tmp_path, sch):
    root = tmp_path / "bids"
    plan_of(tmp_path, sch, HEAD + "s,1,1,anat,T1w,,01,,\n", root).compare(
        load_state(root), spec_version="1")
    assert not root.exists()


def test_plan_error_message_does_not_repeat_problems(tmp_path, sch):
    with pytest.raises(PlanError) as ei:
        plan_of(tmp_path, sch, HEAD + "s,1,1,func,bold,,01,,\ns,2,1,anat,T1w,,,,\n")
    msg = str(ei.value)
    assert all(str(p) not in msg for p in ei.value.problems)
