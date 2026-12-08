import json

import pytest

import brkraw
from brkraw_bids import cli
from brkraw_bids.convert import IncompleteError, convert

from test_cli_convert import run as cli_run
from test_convert import FakeLoader, sch  # noqa: F401

FHEAD = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,ses,task,sidecar:RepetitionTime\n"
BOLD = "sub-01/func/sub-01_task-rest_bold.nii.gz"
BOLD_JSON = "sub-01/func/sub-01_task-rest_bold.json"


class NoTRLoader(FakeLoader):
    def get_metadata(self, scan, reco=None, spec=None):
        meta = super().get_metadata(scan, reco, spec)
        meta.pop("RepetitionTime")
        return meta


@pytest.fixture
def env(tmp_path, monkeypatch, sch):  # noqa: F811
    loader = NoTRLoader()
    monkeypatch.setattr(brkraw, "load", lambda path: loader)
    monkeypatch.setattr(cli, "_load_schema", lambda path: sch)
    monkeypatch.setattr(cli, "_is_tty", lambda: False)
    raw = tmp_path / "raw"
    raw.mkdir()
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(FHEAD + "s,3,1,func,bold,,01,,rest,\n")
    bids = tmp_path / "bids"

    class E:
        pass

    e = E()
    e.bids, e.sheet = bids, sheet
    e.run = lambda **kw: convert(raw, sheet, bids, schema=sch, **kw)
    e.cli = lambda *extra: cli_run(["bids", "convert", str(raw), str(sheet), "-o", str(bids), *extra])
    return e


def test_incomplete_raises_and_writes_nothing(env):
    with pytest.raises(IncompleteError) as exc:
        env.run()
    (row, rel, missing), = exc.value.items
    assert row == 2 and rel == BOLD and missing == ["RepetitionTime", "VolumeTiming"]
    assert not env.bids.exists()


def test_sidecar_column_fills_field(env):
    env.sheet.write_text(FHEAD + "s,3,1,func,bold,,01,,rest,2.0\n")
    res = env.run()
    assert BOLD in res.written and res.incomplete == []


def test_allow_incomplete_ignores_exact_files(env):
    res = env.run(allow_incomplete=True)
    assert BOLD in res.written
    assert [e["path"] for e in res.incomplete] == [BOLD]
    ignore = (env.bids / ".bidsignore").read_text().splitlines()
    reason = "# brkraw-bids: incomplete: missing required RepetitionTime, VolumeTiming (row key s/3/1)"
    for f in (BOLD, BOLD_JSON):
        assert f in ignore and ignore[ignore.index(f) - 1] == reason
    report = json.loads((env.bids / ".brkraw-bids" / "report.json").read_text())
    assert report["incomplete"] == [{"path": BOLD, "missing": ["RepetitionTime", "VolumeTiming"], "key": ["s", "3", "1"]}]
    pats = [i["pattern"] for i in report["ignored"]]
    assert BOLD in pats and BOLD_JSON in pats and ".brkraw-bids/" in pats


def test_sidecar_only_uses_same_check(env):
    with pytest.raises(IncompleteError):
        env.run(sidecar_only=True)


def test_cli_incomplete(env, capsys):
    assert env.cli() == 1
    err = capsys.readouterr().err
    assert "sidecar:<Field>" in err and "extra" in err and "--allow-incomplete" in err
    assert not env.bids.exists()
    assert env.cli("--allow-incomplete") == 0
    assert BOLD in (env.bids / ".bidsignore").read_text()


def test_cli_dry_run(env, capsys):
    assert env.cli("--dry-run") == 1
    assert f"incomplete {BOLD} (missing: RepetitionTime, VolumeTiming)" in capsys.readouterr().out
    assert env.cli("--dry-run", "--allow-incomplete") == 0
    assert f"incomplete {BOLD} (missing: RepetitionTime, VolumeTiming)" in capsys.readouterr().out
    assert not env.bids.exists()


def test_complete_dataset_writes_report(env):
    env.sheet.write_text(FHEAD + "s,3,1,func,bold,,01,,rest,2.0\n")
    res = env.run()
    report = json.loads((env.bids / ".brkraw-bids" / "report.json").read_text())
    assert report["version"] == 1 and report["incomplete"] == []
    assert BOLD in report["written"] and report["written"] == res.written
    assert report["spec_version"] and report["schema_version"]


def test_refusal_lines_sidecar_causes():
    exc = IncompleteError([(5, "sub-01/func/a_bold.nii.gz", ["RepetitionTime"]),
                           (10, "sub-02/func/bb_bold.nii.gz", ["VolumeTiming"])])
    assert exc.lines() == [
        "2 output(s) miss required sidecar fields; nothing was written",
        "  row  5  sub-01/func/a_bold.nii.gz   missing: RepetitionTime",
        "  row 10  sub-02/func/bb_bold.nii.gz  missing: VolumeTiming",
        "fix: fill the field in a sidecar:<Field> column, set the row's DataType to extra, "
        "or pass --allow-incomplete to write the outputs and list them in .bidsignore",
    ]


def test_refusal_lines_no_data_causes():
    a, b = "sub-01/mrs/sub-01_mrsref.nii.gz", "sub-02/mrs/sub-02_mrsref.nii.gz"
    exc = IncompleteError([(5, a, ["no water reference stored in scan 20"]),
                           (10, b, ["no water reference stored in scan 9"])], nodata={a, b})
    assert exc.lines() == [
        "2 output(s) cannot be converted; nothing was written",
        f"  row  5  {a}  no water reference stored in scan 20",
        f"  row 10  {b}  no water reference stored in scan 9",
        "fix: remove these rows, or pass --allow-incomplete to skip them",
    ]
    assert str(exc) == "\n".join(exc.lines())


def test_refusal_lines_mixed():
    a, b = "sub-01/mrs/x_mrsref.nii.gz", "sub-01/func/y_bold.nii.gz"
    w = max(len(a), len(b))
    exc = IncompleteError([(3, a, ["no water reference stored in scan 4"]), (4, b, ["RepetitionTime"])],
                          nodata={a})
    assert exc.lines() == [
        "2 output(s) cannot be written (1 miss required sidecar fields, 1 cannot be converted); "
        "nothing was written",
        f"  row 3  {a.ljust(w)}  no water reference stored in scan 4",
        f"  row 4  {b.ljust(w)}  missing: RepetitionTime",
        "fix: for missing sidecar fields fill a sidecar:<Field> column or set the row's DataType "
        "to extra; remove the rows that cannot be converted; or pass --allow-incomplete",
    ]


def test_cli_refusal_and_summary_lines(env, capsys, monkeypatch):
    assert env.cli() == 1
    err = capsys.readouterr().err.splitlines()
    assert err[0] == "error: 1 output(s) miss required sidecar fields; nothing was written"
    assert err[1] == f"  row 2  {BOLD}  missing: RepetitionTime, VolumeTiming"

    from brkraw_bids import convert as cv
    res = cv.ConvertResult()
    res.written = ["dataset_description.json", "sub-01/anat/sub-01_T1w.nii.gz"]
    res.skipped = ["sub-01/mrs/sub-01_mrsref.nii.gz"]
    res.skip_reasons = {res.skipped[0]: "no water reference stored in scan 20"}
    res.incomplete = [{"path": "sub-01/anat/sub-01_T1w.nii.gz", "missing": ["EchoTime"], "key": ["s", "1", "1"]},
                      {"path": res.skipped[0], "missing": ["no water reference stored in scan 20"],
                       "key": ["s", "2", "1"]}]
    monkeypatch.setattr(cv, "convert", lambda *a, **k: res)
    assert env.cli() == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:4] == [
        "  written     dataset_description.json",
        "  written     sub-01/anat/sub-01_T1w.nii.gz",
        "  skipped     sub-01/mrs/sub-01_mrsref.nii.gz  no water reference stored in scan 20",
        "  incomplete  sub-01/anat/sub-01_T1w.nii.gz  (missing: EchoTime); added to .bidsignore",
    ]
    assert len([x for x in lines if "mrsref" in x]) == 1
