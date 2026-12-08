import argparse
import builtins
import importlib.metadata
import warnings

import pytest

import brkraw
import brkraw_bids
from brkraw_bids import cli
from brkraw_bids.cli import register
from brkraw_bids.schema import load_bids_schema

from test_convert import HEAD, T1, T2, T1_REL, T2_REL, FakeLoader


def run(argv):
    parser = argparse.ArgumentParser(prog="brkraw")
    register(parser.add_subparsers(dest="command"))
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code
    return args.func(args)


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


@pytest.fixture
def env(tmp_path, monkeypatch, sch):
    loader = FakeLoader()
    monkeypatch.setattr(brkraw, "load", lambda path: loader)
    monkeypatch.setattr(cli, "_load_schema", lambda path: sch)
    monkeypatch.setattr(cli, "_is_tty", lambda: False)
    raw = tmp_path / "raw"
    raw.mkdir()
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(HEAD + T1 + T2)

    class E:
        pass

    e = E()
    e.loader, e.raw, e.sheet, e.bids = loader, raw, sheet, tmp_path / "bids"
    e.argv = lambda *extra: ["bids", "convert", str(raw), str(sheet), "-o", str(e.bids), *extra]
    e.run = lambda *extra: run(e.argv(*extra))
    return e


def change(env):
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,01,,99,\ns,2,1,anat,T2w,,02,,99,\n")
    env.loader.tag = "v2"


def content(env):
    return ((env.bids / T1_REL).read_text()[:2], (env.bids / T2_REL).read_text()[:2])


def test_dry_run_writes_nothing(env, capsys):
    assert env.run("--dry-run") == 0
    assert not env.bids.exists()
    assert "new" in capsys.readouterr().out


def test_convert_and_validate_suggestion(env, capsys):
    assert env.run() == 0
    out = capsys.readouterr().out
    assert (env.bids / T1_REL).exists()
    assert f"Validate with: brkraw bids validate {env.bids}" in out


def test_yes_overwrites(env):
    env.run()
    change(env)
    assert env.run("--yes") == 0
    assert content(env) == ("v2", "v2")


def test_skip_existing(env):
    env.run()
    change(env)
    assert env.run("--skip-existing") == 0
    assert content(env) == ("v1", "v1")


def test_non_interactive_default_skips(env):
    env.run()
    change(env)
    assert env.run() == 0
    assert content(env) == ("v1", "v1")


@pytest.mark.parametrize("answers,expect", [
    (["y", "n"], ("v2", "v1")), (["n", "y"], ("v1", "v2")), (["a"], ("v2", "v2")),
    (["s"], ("v1", "v1")), (["q"], ("v1", "v1")), (["x", "?", "y", "y"], ("v2", "v2")),
])
def test_ask_answers(env, monkeypatch, answers, expect):
    env.run()
    change(env)
    monkeypatch.setattr(cli, "_is_tty", lambda: True)
    it = iter(answers)
    prompts = []

    def fake_input(prompt=""):
        prompts.append(prompt)
        return next(it)

    monkeypatch.setattr(builtins, "input", fake_input)
    assert env.run() == 0
    assert content(env) == expect
    if answers[0] == "x":
        assert len(prompts) == 4


def test_conflicting_options_exit_2(env):
    assert env.run("--yes", "--skip-existing") == 2
    assert env.run("--yes", "--existing", "skip") == 2
    assert env.run("--skip-existing", "--existing", "ask") == 2


def test_plan_error_exit_1(env, capsys):
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,a_b,,12,\n")
    assert env.run() == 1
    assert "error:" in capsys.readouterr().err


def test_version_matches_metadata():
    assert brkraw_bids.__version__ == importlib.metadata.version("brkraw-bids")


def test_plan_error_printed_once(env, capsys):
    env.sheet.write_text(HEAD + "s,1,1,anat,T1w,,a_b,,12,\n")
    assert env.run() == 1
    err = capsys.readouterr().err
    assert err.strip()
    assert "error: error:" not in err
    assert all(line.startswith("error: ") for line in err.splitlines())
