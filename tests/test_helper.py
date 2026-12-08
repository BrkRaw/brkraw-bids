import csv
import warnings

import pytest

import brkraw
from brkraw_bids.helper import helper
from brkraw_bids.schema import load_bids_schema


class FakeScan:
    def __init__(self, recos=(1,)):
        self.avail = {r: object() for r in recos}


class FakeStudy:
    def __init__(self, sub, scans, ses=None):
        self.sub = sub
        self.ses = ses
        self.scans = scans  # {scan_id: (method, recos)}
        self.avail = {sid: FakeScan(r) for sid, (_m, r) in scans.items()}

    def info(self, scope="full", *, scan_id=None, as_dict=False, **kw):
        if scope == "study":
            d = {"Subject": {"ID": self.sub}}
            if self.ses:
                d["Study"] = {"ID": self.ses}
            return d
        return {scan_id: {"MethodBase": self.scans[scan_id][0]}}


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


def make_root(tmp_path, fake, studies):
    """studies: {folder name: FakeStudy}; returns raw root."""
    root = tmp_path / "raw"
    root.mkdir()
    for name, study in studies.items():
        (root / name).mkdir()
        fake[str(root / name)] = study
    return root


def read(path, delim=","):
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh, delimiter=delim))


def test_classification(tmp_path, fake, sch):
    methods = {1: "Bruker:EPI", 2: "DtiEpi", 3: "DtiStandard", 4: "FLASH", 5: "RARE",
               6: "TurboRARE", 7: "MGE", 8: "MSME", 9: "FieldMap"}
    root = make_root(tmp_path, fake,
                     {"s1": FakeStudy("m1", {k: (v, [1]) for k, v in methods.items()})})
    out = tmp_path / "d.csv"
    res = helper(root, out, schema=sch)
    rows = read(out)
    got = {int(r["ScanID"]): (r["DataType"], r["Suffix"], r["Convert"]) for r in rows}
    assert got == {1: ("func", "bold", "yes"), 2: ("dwi", "dwi", "yes"),
                   3: ("dwi", "dwi", "yes"), 4: ("anat", "T1w", "yes"),
                   5: ("anat", "T2w", "yes"), 6: ("anat", "T2w", "yes"),
                   7: ("anat", "MEGRE", "yes"), 8: ("anat", "MESE", "yes"),
                   9: ("fmap", "fieldmap", "yes")}
    assert list(rows[0])[:7] == ["Source", "ScanID", "RecoID", "DataType", "Suffix",
                                 "Convert", "Note"]
    assert "task" in rows[0] and "sub" in rows[0] and "run" in rows[0]
    assert rows[0]["Source"] == "s1"
    assert len(res.rows_appended) == 9


def test_localizer_and_unknown(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {
        1: ("Localizer", [1]), 2: ("TriPilot", [1]), 3: ("Zte", [1])})})
    out = tmp_path / "d.csv"
    helper(root, out, schema=sch)
    rows = {int(r["ScanID"]): r for r in read(out)}
    for sid in (1, 2):
        assert rows[sid]["Convert"] == "no" and rows[sid]["Note"] == "localizer"
        assert rows[sid]["DataType"] == "" and rows[sid]["Suffix"] == ""
    assert rows[3]["Convert"] == "no"
    assert rows[3]["Note"] == "TODO classify (Zte)"
    assert rows[3]["DataType"] == "" and rows[3]["Suffix"] == ""


def test_label_cleaning(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("a_b-1", {1: ("FLASH", [1])},
                                                      ses="x y")})
    out = tmp_path / "d.csv"
    res = helper(root, out, schema=sch)
    r = read(out)[0]
    assert r["sub"] == "ab1" and r["ses"] == "xy"
    assert any("sub 'a_b-1' -> 'ab1'" in w for w in res.warnings)
    assert any("ses 'x y' -> 'xy'" in w for w in res.warnings)


def test_run_numbering(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {
        3: ("FLASH", [1]), 1: ("FLASH", [1]), 2: ("RARE", [1]), 4: ("MSME", [1])})})
    out = tmp_path / "d.csv"
    helper(root, out, schema=sch)
    runs = {int(r["ScanID"]): r["run"] for r in read(out)}
    assert runs == {1: "1", 3: "2", 2: "", 4: ""}


def test_extra_entities_and_unknown(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {1: ("FLASH", [1])})})
    out = tmp_path / "d.csv"
    helper(root, out, extra_entities=["acq"], schema=sch)
    row = read(out)[0]
    assert row["acq"] == ""
    with pytest.raises(ValueError):
        helper(root, tmp_path / "e.csv", extra_entities=["bogus"], schema=sch)


def test_unopenable_is_warning(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {1: ("FLASH", [1])})})
    (root / "bad").mkdir()
    (root / "a.zip").write_bytes(b"")
    out = tmp_path / "d.csv"
    res = helper(root, out, schema=sch)
    assert len(read(out)) == 1
    assert any("bad" in w for w in res.warnings)
    assert any("a.zip" in w for w in res.warnings)


def test_single_study_root(tmp_path, fake, sch):
    root = tmp_path / "study"
    root.mkdir()
    fake[str(root)] = FakeStudy("m1", {1: ("FLASH", [1, 2])})
    out = tmp_path / "d.csv"
    helper(root, out, schema=sch)
    rows = read(out)
    assert [r["RecoID"] for r in rows] == ["1", "2"]
    assert rows[0]["Source"] == "."


def test_append_keeps_bytes_and_user_columns(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {1: ("FLASH", [1])}),
                                      "s2": FakeStudy("m2", {1: ("RARE", [1])})})
    out = tmp_path / "d.csv"
    old = ("Group,Source,ScanID,RecoID,DataType,Suffix,Convert,Note,sub\r\n"
           "ctl,s1,1,1,anat,T1w,yes,mine,m1\r\n")
    out.write_bytes(old.encode())
    res = helper(root, out, schema=sch)
    data = out.read_bytes().decode()
    assert data.startswith(old)
    new = data[len(old):]
    assert len(res.rows_appended) == 1
    cells = new.rstrip("\r\n").split(",")
    assert cells[0] == ""  # user column left empty
    assert cells[1] == "s2" and cells[5] == "T2w"
    assert cells[7].startswith("new ")
    assert res.rows_missing == []
    # idempotent
    before = out.read_bytes()
    res2 = helper(root, out, schema=sch)
    assert res2.rows_appended == [] and out.read_bytes() == before


def test_source_missing_note(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {1: ("FLASH", [1])})})
    out = tmp_path / "d.tsv"
    keep = "Source\tScanID\tRecoID\tDataType\tSuffix\tConvert\tNote\tsub\n"
    r1 = "s1\t1\t1\tanat\tT1w\tyes\t\tm1\n"
    r2 = "gone\t1\t1\tanat\tT1w\tyes\tkeep me\tm9\n"
    r3 = "gone2\t1\t1\tanat\tT1w\tyes\t\tm8\n"
    out.write_text(keep + r1 + r2 + r3)
    res = helper(root, out, schema=sch)
    lines = out.read_text().splitlines(keepends=True)
    assert lines[0] == keep and lines[1] == r1
    assert lines[2] == "gone\t1\t1\tanat\tT1w\tyes\tkeep me; source missing\tm9\n"
    assert lines[3] == "gone2\t1\t1\tanat\tT1w\tyes\tsource missing\tm8\n"
    assert res.rows_missing == [("gone", "1", "1"), ("gone2", "1", "1")]
    assert len(lines) == 4


def test_dry_run_writes_nothing(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {1: ("FLASH", [1])})})
    out = tmp_path / "d.csv"
    res = helper(root, out, dry_run=True, schema=sch)
    assert not out.exists() and len(res.rows_appended) == 1
    out.write_text("Source,ScanID,RecoID,DataType,Suffix,Convert,Note\ngone,1,1,,,,\n")
    before = out.read_bytes()
    res = helper(root, out, dry_run=True, schema=sch)
    assert out.read_bytes() == before
    assert len(res.rows_appended) == 1 and res.rows_missing == [("gone", "1", "1")]


def test_overwrite_and_tsv(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {1: ("EPI", [1])})})
    out = tmp_path / "d.tsv"
    out.write_text("junk\n")
    helper(root, out, overwrite=True, schema=sch)
    rows = read(out, "\t")
    assert rows[0]["Suffix"] == "bold" and rows[0]["task"] == ""


def test_bad_extension(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {1: ("FLASH", [1])})})
    with pytest.raises(ValueError):
        helper(root, tmp_path / "d.txt", schema=sch)


def test_append_continues_runs(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {1: ("FLASH", [1])}),
                                      "s2": FakeStudy("m1", {1: ("FLASH", [1])}),
                                      "s3": FakeStudy("m1", {1: ("FLASH", [1])})})
    out = tmp_path / "d.csv"
    out.write_text("Source,ScanID,RecoID,DataType,Suffix,Convert,Note,sub,run\n"
                   "s1,1,1,anat,T1w,yes,,m1,3\n")
    helper(root, out, schema=sch)
    rows = read(out)
    assert [r["run"] for r in rows] == ["3", "4", "5"]


def test_classify_strips_brackets_and_vendor_prefix():
    from brkraw_bids.helper import _classify
    assert _classify("<Bruker:DtiEpi>")[:2] == ("dwi", "dwi")


def test_extra_recos_not_converted_nor_numbered(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": FakeStudy("m1", {
        1: ("FLASH", [1, 2, 3]), 2: ("FLASH", [1])})})
    out = tmp_path / "d.csv"
    helper(root, out, schema=sch)
    rows = {(int(r["ScanID"]), int(r["RecoID"])): r for r in read(out)}
    assert rows[(1, 1)]["Convert"] == "yes" and rows[(1, 1)]["run"] == "1"
    assert rows[(2, 1)]["run"] == "2"
    for k in ((1, 2), (1, 3)):
        assert rows[k]["Convert"] == "no" and rows[k]["run"] == ""
        assert rows[k]["Note"] == (f"reco {k[1]}: extra reconstruction; "
                                   "to include set Convert=yes and a rec label")


# ---- missing required sidecar fields (spec X(c) helper part)

class MetaStudy(FakeStudy):
    def __init__(self, *a, drop=(), **kw):
        super().__init__(*a, **kw)
        self.drop = drop

    def get_metadata(self, scan, reco=None, spec=None):
        meta = {"RepetitionTime": 2.0, "EchoTime": 0.02, "FlipAngle": 60,
                "VolumeTiming": [0.0, 2.0], "SliceTiming": [0.0, 1.0]}
        for k in self.drop:
            meta.pop(k, None)
        return meta


def test_missing_required_noted(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {
        "s1": MetaStudy("m1", {1: ("EPI", [1])}, drop=("RepetitionTime", "VolumeTiming"))})
    out = tmp_path / "d.csv"
    res = helper(root, out, schema=sch)
    note = read(out)[0]["Note"]
    assert "missing required: " in note and "RepetitionTime" in note
    assert "TaskName" not in note
    assert any("missing required" in w for w in res.warnings)
    assert res.rows_appended[0]["Convert"] == "yes"


def test_complete_row_no_note(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {"s1": MetaStudy("m1", {1: ("EPI", [1])})})
    out = tmp_path / "d.csv"
    res = helper(root, out, schema=sch)
    assert "missing required" not in read(out)[0]["Note"]
    assert not any("missing required" in w for w in res.warnings)


def test_append_missing_note_only_new_rows(tmp_path, fake, sch):
    root = make_root(tmp_path, fake, {
        "s1": MetaStudy("m1", {1: ("EPI", [1])}, drop=("RepetitionTime", "VolumeTiming")),
        "s2": MetaStudy("m2", {1: ("EPI", [1])}, drop=("RepetitionTime", "VolumeTiming"))})
    out = tmp_path / "d.csv"
    old = ("Source,ScanID,RecoID,DataType,Suffix,Convert,Note,sub\n"
           "s1,1,1,func,bold,yes,mine,m1\n")
    out.write_bytes(old.encode())
    helper(root, out, schema=sch)
    data = out.read_bytes().decode()
    assert data.startswith(old)
    assert "missing required" in data[len(old):]
