import argparse
import json
import sys
import warnings

import pytest

from brkraw_bids import cli, validate as V
from brkraw_bids.cli import register

CLEAN = {"issues": {"issues": [], "codeMessages": {}}}
WARN = {"issues": {"issues": [
    {"code": "W1", "severity": "warning", "location": "/a.nii.gz"}]}}
ERR = {"issues": {"issues": [
    {"code": "E1", "severity": "error", "location": "/a.json", "subCode": "x"},
    {"code": "E1", "severity": "error", "location": "/b.json"},
    {"code": "W1", "severity": "warning", "location": "/a.nii.gz"}]}}


def run(argv):
    parser = argparse.ArgumentParser(prog="brkraw")
    register(parser.add_subparsers(dest="command"))
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code
    return args.func(args)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    def make(report, code=0):
        script = tmp_path / "fake_validator.py"
        argsfile = tmp_path / "args.txt"
        script.write_text(
            "import sys\n"
            f"open({str(argsfile)!r}, 'w').write(' '.join(sys.argv[1:]))\n"
            f"print({json.dumps(json.dumps(report))})\nsys.exit({code})\n")
        if sys.platform == "win32":
            exe = tmp_path / "bids-validator-deno.cmd"
            exe.write_text(
                f'@"{sys.executable}" "{script}" %*\r\n'
                "@exit /b %ERRORLEVEL%\r\n")
        else:
            exe = tmp_path / "bids-validator-deno"
            exe.write_text(f"#!{sys.executable}\n" + script.read_text())
            exe.chmod(0o755)
        monkeypatch.setattr(V, "find_validator", lambda: str(exe))
        return argsfile
    return make


def test_clean(fake, tmp_path, capsys):
    fake(CLEAN)
    assert run(["bids", "validate", str(tmp_path)]) == 0
    assert "0 errors, 0 warnings" in capsys.readouterr().out


def test_errors(fake, tmp_path, capsys):
    fake(ERR, 16)
    assert run(["bids", "validate", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "1 errors" not in out
    assert "2 errors, 1 warnings" in out
    assert "E1 (error): 2 files" in out


def test_warnings_only(fake, tmp_path):
    fake(WARN, 0)
    assert run(["bids", "validate", str(tmp_path)]) == 0


def test_flags_passthrough(fake, tmp_path):
    a = fake(CLEAN)
    run(["bids", "validate", str(tmp_path), "--ignore-warnings", "--schema", "1.2.3"])
    got = a.read_text()
    assert "--ignoreWarnings" in got and "--schema 1.2.3" in got and "--json" in got
    run(["bids", "validate", str(tmp_path)])
    assert "--ignoreWarnings" not in a.read_text()


def _schema_arg(a):
    parts = a.read_text().split(" ")
    return parts[parts.index("--schema") + 1]


def test_schema_default_is_installed_file_url(fake, tmp_path):
    a = fake(CLEAN)
    run(["bids", "validate", str(tmp_path)])
    arg = _schema_arg(a)
    assert arg.startswith("file://") and arg.endswith("/schema.json")


def test_schema_local_path_becomes_file_url(fake, tmp_path):
    a = fake(CLEAN)
    sch = tmp_path / "my_schema.json"
    sch.write_text("{}")
    run(["bids", "validate", str(tmp_path), "--schema", str(sch)])
    assert _schema_arg(a) == sch.resolve().as_uri()


def test_schema_url_passthrough(fake, tmp_path):
    a = fake(CLEAN)
    for url in ("https://example.org/schema.json", "http://example.org/s.json",
                "file:///x/schema.json"):
        run(["bids", "validate", str(tmp_path), "--schema", url])
        assert _schema_arg(a) == url


def test_json_written(fake, tmp_path):
    fake(ERR, 16)
    out = tmp_path / "r.json"
    run(["bids", "validate", str(tmp_path), "--json", str(out)])
    assert json.loads(out.read_text()) == ERR


def test_missing_executable(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(V, "find_validator", lambda: None)
    assert run(["bids", "validate", str(tmp_path)]) == 2
    assert "bids-validator-deno" in capsys.readouterr().err


def test_parse_sub_code(fake, tmp_path):
    fake(ERR, 16)
    res = V.validate(tmp_path)
    assert res.issues[0].sub_code == "x" and res.issues[1].sub_code is None
    assert res.issues[0].location == ["/a.json"]


def test_convert_validate_calls_validate(monkeypatch, tmp_path):
    import brkraw
    from test_convert import HEAD, T1, T2, FakeLoader
    from brkraw_bids.schema import load_bids_schema
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sch = load_bids_schema()
    monkeypatch.setattr(brkraw, "load", lambda path: FakeLoader())
    monkeypatch.setattr(cli, "_load_schema", lambda path: sch)
    monkeypatch.setattr(cli, "_is_tty", lambda: False)
    raw = tmp_path / "raw"
    raw.mkdir()
    sheet = tmp_path / "s.csv"
    sheet.write_text(HEAD + T1 + T2)
    calls = []
    monkeypatch.setattr(cli, "_run_validate", lambda root, **kw: calls.append(root) or 1)
    bids = tmp_path / "bids"
    base = ["bids", "convert", str(raw), str(sheet), "-o", str(bids)]
    assert run(base + ["--validate"]) == 1
    assert calls == [str(bids)]
    calls.clear()
    assert run(base + ["--yes"]) == 0
    assert calls == []


@pytest.mark.realvalidator
def test_real_validator(tmp_path):
    if V.find_validator() is None:
        pytest.skip("bids-validator-deno not available")
    nib = pytest.importorskip("nibabel")
    np = pytest.importorskip("numpy")
    (tmp_path / "dataset_description.json").write_text(
        json.dumps({"Name": "t", "BIDSVersion": "1.9.0"}))
    anat = tmp_path / "sub-01" / "anat"
    anat.mkdir(parents=True)
    nib.save(nib.Nifti1Image(np.zeros((4, 4, 4), dtype="int16"), np.eye(4)),
             str(anat / "sub-01_T1w.nii.gz"))
    res = V.validate(tmp_path)
    assert res.report
