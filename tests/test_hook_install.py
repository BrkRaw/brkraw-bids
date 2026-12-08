"""brkraw-bids as an installable brkraw hook: registration and layered BIDS rules.

Everything runs against a temporary config root; ``~/.brkraw`` is never touched.
"""
from __future__ import annotations

import argparse
from importlib import resources
from pathlib import Path

import pytest
import yaml

from brkraw_bids.cli import register

DEFAULT_RULE = {"metadata_spec": [{
    "name": "metadata-dicom",
    "description": "Default metadata mapping for Bruker scans.",
    "use": "specs/metadata_dicom.yaml",
    "priority": -100,
}]}


def _anat():
    return {
        "method": {"Method": "<Bruker:RARE>", "PVM_NRepetitions": 1},
        "acqp": {"ACQ_dim": 2},
        "visu_pars": {1: {"VisuCoreDim": 2}},
    }


@pytest.fixture
def root(tmp_path, monkeypatch):
    from brkraw.apps.addon import installation
    r = tmp_path / "cfg"
    monkeypatch.setenv("BRKRAW_CONFIG_HOME", str(r))
    installation.install_defaults(root=r)
    (r / "rules" / "00_default.yaml").write_text(yaml.safe_dump(DEFAULT_RULE, sort_keys=False))
    return r


def _install(root):
    from brkraw.apps.hook import core
    assert core.install_hook("bids", root=root) == "installed"


def _select(root, source=None):
    from brkraw.specs.rules.logic import load_rules, select_rule_specs
    rules = load_rules(root=root, validate=False)
    base, overlays = select_rule_specs(source or _anat(), rules["metadata_spec"], base=root, resolve_paths=True)
    return (None if base is None else Path(base).stem), [Path(o).stem for o in overlays]


def _add_fake_hook_rule(root):
    src = yaml.safe_load((root / "specs" / "metadata_dicom.yaml").read_text())
    src["__meta__"]["name"] = "fake_hook_spec"
    (root / "specs" / "fake_hook_spec.yaml").write_text(yaml.safe_dump(src, sort_keys=False))
    (root / "rules" / "50_fake_hook.yaml").write_text(yaml.safe_dump({"metadata_spec": [{
        "name": "fake-hook",
        "use": "specs/fake_hook_spec.yaml",
        "when": {"dim": {"sources": [{"file": "acqp", "key": "ACQ_dim"}]}},
        "if": {"ge": ["$dim", 2]},
    }]}, sort_keys=False))


def test_entry_point_and_hook_object():
    from importlib.metadata import entry_points
    from brkraw.specs.hook.validator import validate_hook
    eps = [e for e in entry_points(group="brkraw.converter_hook") if e.name == "bids"]
    assert [e.value for e in eps] == ["brkraw_bids.hook:HOOK"]
    hook = eps[0].load()
    assert hook == {}
    assert validate_hook(hook, raise_on_error=False) == []


def test_manifest_files_ship_with_the_package():
    base = resources.files("brkraw_bids")
    manifest = yaml.safe_load(base.joinpath("brkraw_hook.yaml").read_text(encoding="utf-8"))
    for key in ("specs", "rules", "transforms"):
        assert manifest[key]
        for rel in manifest[key]:
            assert base.joinpath(rel).is_file(), rel


def test_install_registers_specs_rules_transforms(root):
    from brkraw.apps.hook import core
    _install(root)
    entry = core._load_registry(root=root)["hooks"]["brkraw-bids"]
    assert len(set(entry["specs"])) == 5
    assert len(set(entry["rules"])) == 1
    assert len(set(entry["transforms"])) == 1
    for rel in set(entry["specs"]) | set(entry["rules"]) | set(entry["transforms"]):
        assert (root / rel).is_file(), rel


def test_rule_layers_in_the_package_file():
    path = resources.files("brkraw_bids").joinpath("rules/bids.yaml")
    rules = yaml.safe_load(path.read_text(encoding="utf-8"))["metadata_spec"]
    base = [r for r in rules if r.get("mode", "replace") == "replace"]
    over = [r for r in rules if r.get("mode") == "overlay"]
    assert [r["use"] for r in base] == [r["use"] for r in over]
    assert [r["use"] for r in base] == ["metadata_bids_anat", "metadata_bids_dwi", "metadata_bids_func", "metadata_bids_mrs"]
    assert {r["priority"] for r in base} == {-50}
    assert {r["priority"] for r in over} == {100}
    for b, o in zip(base, over):
        assert b["when"] == o["when"] and b["if"] == o["if"]


def test_anat_gets_bids_base_and_overlay(root):
    _install(root)
    assert _select(root) == ("metadata_bids_anat", ["metadata_bids_anat"])


def test_hook_rule_is_base_and_bids_overlay_stays_on_top(root):
    _install(root)
    _add_fake_hook_rule(root)
    assert _select(root) == ("fake_hook_spec", ["metadata_bids_anat"])


def test_default_without_priority_beats_bids_base(root):
    _install(root)
    rule = dict(DEFAULT_RULE["metadata_spec"][0])
    del rule["priority"]
    (root / "rules" / "00_default.yaml").write_text(yaml.safe_dump({"metadata_spec": [rule]}, sort_keys=False))
    assert _select(root) == ("metadata_dicom", ["metadata_bids_anat"])


def _run(argv):
    parser = argparse.ArgumentParser(prog="brkraw")
    register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(argv)
    return args.func(args)


def test_bids_hooks_reports_root_state(root, capsys):
    assert _run(["bids", "hooks", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "brkraw-bids rules: not installed" in out
    assert "default metadata rule: priority -100" in out
    assert "warning" not in out

    _install(root)
    assert _run(["bids", "hooks", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "brkraw-bids rules: installed" in out
    assert "warning" not in out


def test_bids_hooks_warns_when_default_has_no_priority(root, capsys):
    _install(root)
    rule = dict(DEFAULT_RULE["metadata_spec"][0])
    del rule["priority"]
    (root / "rules" / "00_default.yaml").write_text(yaml.safe_dump({"metadata_spec": [rule]}, sort_keys=False))
    assert _run(["bids", "hooks", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "default metadata rule: no priority" in out
    assert "BIDS base specs lose to it" in out
    assert "priority: -100" in out and "rules/00_default.yaml" in out
    # the user's config is never edited
    assert "priority" not in yaml.safe_load((root / "rules" / "00_default.yaml").read_text())["metadata_spec"][0]
