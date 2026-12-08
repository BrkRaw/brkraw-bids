import argparse
import warnings

import pytest
import yaml

from brkraw_bids import hooks as hooks_mod
from brkraw_bids.cli import register
from brkraw_bids.hooks import discover, read_mapping
from brkraw_bids.schema import load_bids_schema


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


def overlay(suffix="xyz", datatype="anat", entities=None):
    return {
        "objects": {"suffixes": {suffix: {"value": suffix, "display_name": suffix}}},
        "rules": {"files": {"raw": {"grp": {"r1": {
            "datatypes": [datatype], "suffixes": [suffix],
            "entities": entities if entities is not None else {"subject": "required"},
            "extensions": [".nii.gz"]}}}}},
    }


def make_pkg(tmp_path, name="pkg", bids=None, extra=None, files=None, overlay_data=None):
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    manifest = dict(extra or {})
    if bids is not None:
        manifest["bids"] = bids
    (d / "brkraw_hook.yaml").write_text(yaml.safe_dump(manifest))
    for rel in files or []:
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text("x: 1\n")
    if overlay_data is not None:
        (d / "overlay.yaml").write_text(yaml.safe_dump(overlay_data))
    return d / "brkraw_hook.yaml"


GOOD = {"version": 1, "context_map": "maps/c.yaml", "metadata_spec": "specs/s.yaml"}
GOOD_EXTRA = {"context_maps": ["maps/c.yaml"], "specs": ["specs/s.yaml"]}
GOOD_FILES = ["maps/c.yaml", "specs/s.yaml"]


def msgs(m, level=None):
    return [t for lv, t in m.problems if level is None or lv == level]


def test_without_bids_left_out(tmp_path, sch):
    mp = make_pkg(tmp_path, extra={"specs": []})
    assert read_mapping("a", "1", mp, sch) is None
    assert discover(sch, [("a", "1", mp)]) == []


def test_valid_mapping(tmp_path, sch):
    mp = make_pkg(tmp_path, bids=GOOD, extra=GOOD_EXTRA, files=GOOD_FILES)
    m = read_mapping("a", "1.0", mp, sch)
    assert m.problems == []
    assert m.context_map == mp.parent / "maps/c.yaml"
    assert m.metadata_spec == mp.parent / "specs/s.yaml"
    assert m.schema_overlay is None


def test_missing_and_absolute(tmp_path, sch):
    bids = {"version": 1, "context_map": "nope.yaml", "metadata_spec": "/etc/passwd",
            "schema_overlay": "../x.yaml"}
    mp = make_pkg(tmp_path, bids=bids)
    m = read_mapping("a", "1", mp, sch)
    errs = msgs(m, "error")
    assert len(errs) == 3
    assert any("not found" in e for e in errs)
    assert any("absolute" in e for e in errs)
    assert any("escapes" in e for e in errs)
    assert m.context_map is None and m.metadata_spec is None


def test_not_listed_warning(tmp_path, sch):
    mp = make_pkg(tmp_path, bids=GOOD, extra={"context_maps": ["maps/c.yaml"]}, files=GOOD_FILES)
    m = read_mapping("a", "1", mp, sch)
    assert msgs(m, "error") == []
    w = msgs(m, "warning")
    assert len(w) == 1 and "specs" in w[0]


def test_version_error(tmp_path, sch):
    mp = make_pkg(tmp_path, bids={"version": 2, "context_map": "nope.yaml"})
    m = read_mapping("a", "1", mp, sch)
    assert len(msgs(m, "error")) == 1 and "version" in msgs(m)[0]


def test_new_entity_error(tmp_path, sch):
    mp = make_pkg(tmp_path, bids={"version": 1, "schema_overlay": "overlay.yaml"},
                  overlay_data=overlay(entities={"subject": "required", "zzzent": "optional"}))
    m = read_mapping("a", "1", mp, sch)
    errs = msgs(m, "error")
    assert len(errs) == 1 and "zzzent" in errs[0]


def test_standard_and_overlay_suffix(tmp_path, sch):
    mp = make_pkg(tmp_path, bids={"version": 1, "schema_overlay": "overlay.yaml"},
                  overlay_data=overlay("T2w"))
    m = read_mapping("a", "1", mp, sch)
    assert m.suffixes == [("anat", "T2w", "standard")]
    assert msgs(m, "error") == []
    assert any("official definition wins" in w and "a" in w for w in msgs(m, "warning"))
    mp2 = make_pkg(tmp_path, name="pkg2", bids={"version": 1, "schema_overlay": "overlay.yaml"},
                   overlay_data=overlay("xyzq"))
    m2 = read_mapping("b", "1", mp2, sch)
    assert m2.suffixes == [("anat", "xyzq", "overlay")]
    assert m2.problems == []


@pytest.mark.parametrize("data,key", [
    ({"objects": {}, "rules": {}}, "objects.suffixes"),
    ({"objects": {"suffixes": {"x": {"nope": 1}}},
      "rules": {"files": {"raw": {"r": {"datatypes": ["anat"], "suffixes": ["x"],
                                         "entities": {}, "extensions": []}}}}}, "objects.suffixes.x"),
    ({"objects": {"suffixes": {}}, "rules": {"files": {"raw": {"g": {"r": {"datatypes": "anat"}}}}}},
     "rules.files.raw.g.r.datatypes"),
    ({"objects": {"suffixes": {}}, "rules": {"files": {}}}, "rules.files.raw"),
])
def test_malformed_overlay(tmp_path, sch, data, key):
    mp = make_pkg(tmp_path, bids={"version": 1, "schema_overlay": "overlay.yaml"}, overlay_data=data)
    m = read_mapping("a", "1", mp, sch)
    assert any(key in e for e in msgs(m, "error"))


def test_discover_sorted_and_unreadable(tmp_path, sch):
    a = make_pkg(tmp_path, "pa", bids=GOOD, extra=GOOD_EXTRA, files=GOOD_FILES)
    b = make_pkg(tmp_path, "pb", bids=GOOD, extra=GOOD_EXTRA, files=GOOD_FILES)
    res = discover(sch, [("zeta", "1", a), ("alpha", "2", b), ("gone", "1", tmp_path / "none.yaml")])
    assert [m.name for m in res] == ["alpha", "gone", "zeta"]
    assert msgs(res[1], "error")


def test_discover_core(monkeypatch, tmp_path, sch):
    mp = make_pkg(tmp_path, bids=GOOD, extra=GOOD_EXTRA, files=GOOD_FILES)
    monkeypatch.setattr(hooks_mod, "_core_hooks",
                        lambda: [("h", "3", mp, None), ("nomanifest", "1", None, "no hook manifest found")])
    res = discover(sch)
    assert [m.name for m in res] == ["h", "nomanifest"]
    assert res[1].has_error


def run(argv):
    parser = argparse.ArgumentParser(prog="brkraw")
    register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(argv)
    return args.func(args)


def test_cli_output_and_exit(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(hooks_mod, "_core_hooks", lambda: [])
    assert run(["bids", "hooks"]) == 0
    assert "no installed hook declares a BIDS mapping" in capsys.readouterr().out

    good = make_pkg(tmp_path, "g", bids=dict(GOOD, schema_overlay="overlay.yaml"),
                    extra=GOOD_EXTRA, files=GOOD_FILES, overlay_data=overlay("xyzq"))
    monkeypatch.setattr(hooks_mod, "_core_hooks", lambda: [("good", "1.2", good, None)])
    assert run(["bids", "hooks"]) == 0
    out = capsys.readouterr().out
    assert "good 1.2" in out
    assert "  context_map: maps/c.yaml" in out
    assert "  metadata_spec: specs/s.yaml" in out
    assert "  schema_overlay: overlay.yaml" in out
    assert "  anat/xyzq: overlay" in out

    bad = make_pkg(tmp_path, "b", bids={"version": 3})
    monkeypatch.setattr(hooks_mod, "_core_hooks",
                        lambda: [("good", "1.2", good, None), ("bad", "0.1", bad, None)])
    assert run(["bids", "hooks"]) == 1
    out = capsys.readouterr().out
    assert "bad 0.1" in out and "  error: bids.version must be 1" in out
