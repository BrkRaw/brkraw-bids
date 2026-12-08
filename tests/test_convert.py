import json
import warnings

import pytest

import brkraw
from brkraw_bids.convert import convert
from brkraw_bids.plan import load_state
from brkraw_bids.schema import load_bids_schema

HEAD = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,ses,participant:age,sidecar:RepetitionTime\n"
T1 = "s,1,1,anat,T1w,,01,,12,\n"
T2 = "s,2,1,anat,T2w,,02,,15,2.5\n"
T1_REL = "sub-01/anat/sub-01_T1w.nii.gz"
T2_REL = "sub-02/anat/sub-02_T2w.nii.gz"


class FakeImage:
    def __init__(self, tag):
        self.tag = tag

    def to_filename(self, path):
        with open(path, "w") as fh:
            fh.write(self.tag)


class FakeLoader:
    def __init__(self, tag="v1", packs=1):
        self.tag = tag
        self.packs = packs
        self.specs = []

    def convert(self, scan, reco=None):
        imgs = tuple(FakeImage(f"{self.tag}-{scan}-{i}") for i in range(self.packs))
        return imgs if self.packs != 1 or self.tag == "tuple1" else imgs[0]

    def get_metadata(self, scan, reco=None, spec=None):
        self.specs.append(str(spec))
        return {"Manufacturer": "Bruker", "Dropped": None, "Alpha": 1, "RepetitionTime": 9.0}


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


@pytest.fixture
def env(tmp_path, monkeypatch, sch):
    loader = FakeLoader()
    monkeypatch.setattr(brkraw, "load", lambda path: loader)
    raw = tmp_path / "raw"
    raw.mkdir()
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(HEAD + T1 + T2)
    bids = tmp_path / "bids"

    class E:
        pass

    e = E()
    e.loader, e.raw, e.sheet, e.bids, e.sch = loader, raw, sheet, bids, sch
    e.run = lambda **kw: convert(raw, sheet, bids, schema=sch, **kw)
    return e


def test_new_unchanged_and_state(env):
    res = env.run()
    assert T1_REL in res.written and T2_REL in res.written
    assert (env.bids / T1_REL).read_text() == "v1-1-0"
    side = json.loads((env.bids / "sub-02/anat/sub-02_T2w.json").read_text())
    assert side["RepetitionTime"] == 2.5 and "Dropped" not in side and side["Manufacturer"] == "Bruker"
    assert list(side) == sorted(side)
    assert any(s.endswith("metadata_bids_anat.yaml") for s in env.loader.specs)
    state = load_state(env.bids)
    rec = state["outputs"][T1_REL]
    assert rec["key"] == ["s", "1", "1"] and rec["files"] == [T1_REL, T1_REL.replace(".nii.gz", ".json")]
    assert rec["schema_version"] and rec["spec_version"] and rec["row_hash"]
    again = env.run()
    assert [i.status for i in again.items] == ["unchanged", "unchanged"]
    assert not any(w for w in again.written if w.endswith(".gz"))
    assert (env.bids / ".brkraw-bids" / "datasheet.csv").read_text() == env.sheet.read_text()


def edit_t1(env, age="99"):
    env.sheet.write_text(HEAD + f"s,1,1,anat,T1w,,01,,{age},\n" + T2)
    env.loader.tag = "v2"


def test_changed_skip_and_overwrite(env):
    env.run()
    edit_t1(env)
    res = env.run()
    assert res.skipped == [T1_REL] and (env.bids / T1_REL).read_text() == "v1-1-0"
    res = env.run(existing="overwrite")
    assert res.written.count(T1_REL) == 1 and (env.bids / T1_REL).read_text() == "v2-1-0"


@pytest.mark.parametrize("answers,expect", [
    (["y"], ("v2", "v2")), (["n"], ("v1", "v1")), (["a"], ("v2", "v2")),
    (["s"], ("v1", "v1")), (["q"], ("v1", "v1")),
])
def test_ask(env, answers, expect):
    env.run()
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,99,\ns,2,1,anat,T2w,,02,,99,\n")
    env.loader.tag = "v2"
    seen = []

    def ask(item):
        seen.append(item.relpath)
        return answers[0] if len(seen) == 1 else "n"

    res = env.run(existing="ask", ask=ask)
    t1 = (env.bids / T1_REL).read_text()[:2]
    t2 = (env.bids / T2_REL).read_text()[:2]
    if answers == ["y"]:
        assert (t1, t2) == ("v2", "v1") and len(seen) == 2
    elif answers == ["n"]:
        assert (t1, t2) == ("v1", "v1") and len(seen) == 2
    elif answers == ["a"]:
        assert (t1, t2) == ("v2", "v2") and len(seen) == 1
    elif answers == ["s"]:
        assert (t1, t2) == ("v1", "v1") and len(seen) == 1 and len(res.skipped) == 2
    else:
        assert (t1, t2) == ("v1", "v1") and len(seen) == 1
        assert load_state(env.bids)["outputs"][T2_REL]["row_hash"]  # state kept


def test_ask_needs_callable(env):
    with pytest.raises(ValueError):
        env.run(existing="ask")


def test_orphan_listed_and_pruned(env):
    env.run()
    stray = env.bids / "sub-09/anat/stray.nii.gz"
    stray.parent.mkdir(parents=True)
    stray.write_text("keep")
    env.sheet.write_text(HEAD + T1)
    res = env.run()
    assert [i.relpath for i in res.items if i.status == "orphan"] == [T2_REL]
    assert res.pruned == [] and (env.bids / T2_REL).exists()
    res = env.run(prune=True, existing="overwrite")
    assert res.pruned == [T2_REL]
    assert not (env.bids / T2_REL).exists()
    assert not (env.bids / "sub-02/anat/sub-02_T2w.json").exists()
    assert T2_REL not in load_state(env.bids)["outputs"]
    assert stray.read_text() == "keep"


def test_prune_default_skip_keeps_files(env):
    env.run()
    env.sheet.write_text(HEAD + T1)
    res = env.run(prune=True)
    assert res.pruned == [] and (env.bids / T2_REL).exists()


def test_sidecar_only(env):
    env.run()
    env.loader.tag = "v2"
    side = env.bids / "sub-01/anat/sub-01_T1w.json"
    side.write_text("{}")
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,77,\n" + T2)
    env.run(existing="overwrite", sidecar_only=True)
    assert (env.bids / T1_REL).read_text() == "v1-1-0"
    assert json.loads(side.read_text())["Manufacturer"] == "Bruker"


def test_dry_run_writes_nothing(env):
    res = env.run(dry_run=True)
    assert [i.status for i in res.items] == ["new", "new"] and res.written == []
    assert not env.bids.exists()


def test_dataset_files(env):
    env.run()
    desc = json.loads((env.bids / "dataset_description.json").read_text())
    assert desc["DatasetType"] == "raw" and desc["Name"] == "bids"
    assert desc["BIDSVersion"] == env.sch.bids_version
    assert desc["GeneratedBy"][0]["Name"] == "brkraw-bids"
    assert "brkraw" in (env.bids / "README").read_text()
    assert (env.bids / "participants.tsv").read_text() == (
        "participant_id\tage\nsub-01\t12\nsub-02\t15\n")
    assert "age" in json.loads((env.bids / "participants.json").read_text())
    # existing dataset files are left alone unless overwrite
    (env.bids / "README").write_text("mine")
    env.run()
    assert (env.bids / "README").read_text() == "mine"
    env.run(existing="overwrite")
    assert (env.bids / "README").read_text() != "mine"


def test_bidsignore_merge(env):
    env.bids.mkdir()
    (env.bids / ".bidsignore").write_text("my/pattern\n")
    env.run()
    env.run()
    text = (env.bids / ".bidsignore").read_text()
    assert text.splitlines()[0] == "my/pattern"
    assert text.count(".brkraw-bids/") == 1
    assert "# brkraw-bids: brkraw-bids state directory" in text


def test_dwi_warns_no_bval(env):
    env.sheet.write_text(HEAD + "s,3,1,dwi,dwi,,01,,12,\n")
    res = env.run()
    assert any("install brkraw-dti to write .bval/.bvec" in w for w in res.warnings)
    assert [p for p in env.bids.rglob("*") if p.name.startswith(".tmp-")] == []
    assert not (env.bids / "sub-01/dwi/sub-01_dwi.bval").exists()


def test_atomic_no_temp_left(env):
    env.run()
    left = [p for p in env.bids.rglob("*") if p.name.startswith(".tmp-")]
    assert left == []


def test_failed_conversion_leaves_no_temp(env, monkeypatch):
    def boom(self, path):
        open(path, "w").write("partial")
        raise OSError("disk")
    monkeypatch.setattr(FakeImage, "to_filename", boom)
    with pytest.raises(OSError):
        env.run()
    assert [p for p in env.bids.rglob("*") if p.name.startswith(".tmp-")] == []
    assert not (env.bids / T1_REL).exists()


class DwiImage:
    def to_filename(self, path):
        from pathlib import Path
        p = Path(path)
        p.write_text("img")
        stem = p.name[: -len(".nii.gz")]
        (p.parent / (stem + ".bval")).write_text("0 1000")
        (p.parent / (stem + ".bvec")).write_text("1 0\n0 1\n0 0")


def test_dwi_siblings_moved_and_recorded(env):
    class L(FakeLoader):
        def convert(self, scan, reco=None):
            return DwiImage()
    env.loader.convert = L().convert
    env.sheet.write_text(HEAD + "s,3,1,dwi,dwi,,01,,12,\n")
    res = env.run()
    d = env.bids / "sub-01/dwi"
    assert (d / "sub-01_dwi.bval").read_text() == "0 1000"
    assert (d / "sub-01_dwi.bvec").exists()
    files = load_state(env.bids)["outputs"]["sub-01/dwi/sub-01_dwi.nii.gz"]["files"]
    assert "sub-01/dwi/sub-01_dwi.bval" in files and "sub-01/dwi/sub-01_dwi.bvec" in files
    assert not any("brkraw-dti" in w for w in res.warnings)
    assert [p for p in env.bids.rglob("*") if p.name.startswith(".tmp-")] == []
    again = env.run()
    assert again.written == [] and all(i.status == "unchanged" for i in again.items)


FUNC_HEAD = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,ses,task,sidecar:TaskName\n"
FUNC_REL = "sub-01/func/sub-01_task-rest_bold.json"


def test_func_taskname_from_task_entity(env):
    env.sheet.write_text(FUNC_HEAD + "s,3,1,func,bold,,01,,rest,\n")
    env.run()
    assert json.loads((env.bids / FUNC_REL).read_text())["TaskName"] == "rest"


def test_func_taskname_column_wins(env):
    env.sheet.write_text(FUNC_HEAD + "s,3,1,func,bold,,01,,rest,Resting\n")
    env.run()
    assert json.loads((env.bids / FUNC_REL).read_text())["TaskName"] == "Resting"


def test_func_taskname_missing_is_plan_error(env):
    from brkraw_bids.plan import PlanError
    env.sheet.write_text(FUNC_HEAD + "s,3,1,func,bold,,01,,,\n")
    with pytest.raises(PlanError) as exc:
        env.run()
    assert any("task" in f"{p.column} {p.message}" for p in exc.value.problems)


def test_plan_row_taskname_required_by_schema_without_task_entity():
    from brkraw_bids.plan import _plan_row

    class Row:
        number = 2
        datatype = "xtype"
        suffix = "xsuf"
        entities = {"sub": "01"}
        sidecar = {}

    class Schema:
        def is_known(self, d, s):
            return True

        def build_filename(self, ents, suffix, ext, datatype):
            return "sub-01_" + suffix

        def required_sidecar_fields(self, d, s, **kw):
            return ["TaskName"]

    out, prob = _plan_row(Row(), Schema())
    assert out is None and prob.column == "sidecar:TaskName"


# ---------------------------------------------------------------- slice packs as chunks

C1 = "sub-01/anat/sub-01_chunk-1_T1w.nii.gz"
C2 = "sub-01/anat/sub-01_chunk-2_T1w.nii.gz"
J1, J2 = C1.replace(".nii.gz", ".json"), C2.replace(".nii.gz", ".json")


def test_chunks_written_with_sidecars_and_state(env):
    env.loader.packs = 2
    res = env.run()
    assert (env.bids / C1).read_text() == "v1-1-0" and (env.bids / C2).read_text() == "v1-1-1"
    assert not (env.bids / T1_REL).exists()
    for j in (J1, J2):
        assert json.loads((env.bids / j).read_text())["Manufacturer"] == "Bruker"
    assert T1_REL in res.written and res.chunks[T1_REL] == [C1, C2]
    rec = load_state(env.bids)["outputs"][T1_REL]
    assert rec["files"] == [C1, J1, C2, J2]
    report = json.loads((env.bids / ".brkraw-bids/report.json").read_text())
    assert C1 in report["written"] and C2 in report["written"]


def test_chunks_rerun_unchanged(env):
    env.loader.packs = 2
    env.run()
    again = env.run()
    assert all(i.status == "unchanged" for i in again.items)
    assert again.written == [] and again.chunks == {}


def test_chunks_prune_deletes_all(env):
    env.loader.packs = 2
    env.run()
    env.sheet.write_text(HEAD + T2)
    res = env.run(prune=True, existing="overwrite")
    assert T1_REL in res.pruned
    for f in (C1, C2, J1, J2):
        assert not (env.bids / f).exists()
    assert T1_REL not in load_state(env.bids)["outputs"]


def test_chunks_sidecar_only_rewrites_all(env):
    env.loader.packs = 2
    env.run()
    for j in (J1, J2):
        (env.bids / j).write_text("{}")
    env.loader.packs = 5  # no image is loaded
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,77,\n" + T2)
    res = env.run(existing="overwrite", sidecar_only=True)
    for j in (J1, J2):
        assert json.loads((env.bids / j).read_text())["Manufacturer"] == "Bruker"
    assert (env.bids / C1).read_text() == "v1-1-0"
    assert not (env.bids / "sub-01/anat/sub-01_chunk-3_T1w.json").exists()
    assert load_state(env.bids)["outputs"][T1_REL]["chunks"] == [C1, C2]


def test_chunk_set_by_user_is_skipped(env):
    env.loader.packs = 2
    env.sheet.write_text("Source,ScanID,RecoID,DataType,Suffix,Convert,sub,chunk\ns,1,1,anat,T1w,,01,1\n")
    res = env.run()
    rel = "sub-01/anat/sub-01_chunk-1_T1w.nii.gz"
    assert rel in res.skipped and rel not in res.written
    assert any("slice packs" in w and "chunk-1" in w for w in res.warnings)
    assert not (env.bids / rel).exists()


def test_datatype_without_chunk_is_skipped_with_reason(env, sch):
    import copy
    from brkraw_bids.schema import BidsSchema

    class NoChunk(BidsSchema):
        def allowed_entities(self, datatype, suffix):
            return {k: v for k, v in super().allowed_entities(datatype, suffix).items() if k != "chunk"}

    stub = copy.copy(sch)
    stub.__class__ = NoChunk
    env.loader.packs = 2
    res = convert(env.raw, env.sheet, env.bids, schema=stub)
    assert T1_REL in res.skipped
    assert any("slice packs" in w and "does not allow the chunk entity" in w and "anat/T1w" in w
               for w in res.warnings)
    assert not (env.bids / T1_REL).exists()
    assert load_state(env.bids)["outputs"] == {}


def test_single_pack_tuple_unchanged(env):
    env.loader.tag = "tuple1"
    res = env.run()
    assert (env.bids / T1_REL).exists() and res.chunks == {}
    assert "chunks" not in load_state(env.bids)["outputs"][T1_REL]


def test_dwi_chunks_get_own_bval_bvec(env):
    class L(FakeLoader):
        def convert(self, scan, reco=None):
            return (DwiImage(), DwiImage())
    env.loader.convert = L().convert
    env.sheet.write_text(HEAD + "s,3,1,dwi,dwi,,01,,12,\n")
    res = env.run()
    d = env.bids / "sub-01/dwi"
    for i in (1, 2):
        for ext in (".nii.gz", ".json", ".bval", ".bvec"):
            assert (d / f"sub-01_chunk-{i}_dwi{ext}").exists()
    assert not any("brkraw-dti" in w for w in res.warnings)
    again = env.run()
    assert all(i.status == "unchanged" for i in again.items)


def test_extra_output_chunk_inserted_before_suffix(env):
    env.loader.packs = 2
    env.sheet.write_text(HEAD + "s,3,1,extra,myscan,,01,,12,\n")
    res = env.run()
    planned = "sub-01/extra/sub-01_myscan.nii.gz"
    assert res.chunks[planned] == ["sub-01/extra/sub-01_chunk-1_myscan.nii.gz",
                                   "sub-01/extra/sub-01_chunk-2_myscan.nii.gz"]
    for f in res.chunks[planned]:
        assert (env.bids / f).exists()
