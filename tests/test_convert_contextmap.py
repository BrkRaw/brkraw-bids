"""brkraw-bids converts through its generated context maps (synthetic loaders; no real data)."""

import json

import pytest
import yaml

from brkraw.specs.context_map import load_context_map

import brkraw_bids.convert as convert_mod
from brkraw_bids.convert import ContextMapMismatch, convert
from brkraw_bids.plan import load_state

from test_convert import HEAD, T1, T1_REL, T2, T2_REL, FakeLoader, env, sch  # noqa: F401

CODE = "code/brkraw-bids"


def write_user_map(path, body):
    path.write_text(yaml.safe_dump({"__meta__": {"category": "context_map", "name": "user", "version": "1"}, **body}))
    return path


def test_maps_and_specs_written_under_code_dir(env):
    env.run()
    names = sorted(p.name for p in (env.bids / CODE).iterdir())
    assert names == ["_fallback.yaml", "metadata_bids_anat.yaml", "s.yaml"]
    cmap = load_context_map(env.bids / CODE / "s.yaml")
    assert cmap["__meta__"]["layout_template"].startswith("sub-{bids.sub}")
    assert cmap["__meta__"]["on_collision"] == "error"
    # the metadata spec used for the sidecars is the generated one
    assert any(s.endswith("metadata_bids_anat.yaml") and "brkraw-bids-" in s for s in env.loader.specs)


def test_rendered_path_equals_planned_path_for_every_row(env):
    res = env.run()
    for rel in (T1_REL, T2_REL):
        assert rel in res.written and (env.bids / rel).is_file()
    # the plan stays the preflight view: a second run sees nothing new
    assert env.run().written == []
    assert load_state(env.bids)["outputs"][T1_REL]["files"][0] == T1_REL


def test_dry_run_writes_nothing(env):
    env.run(dry_run=True)
    assert not env.bids.exists()


def test_sidecar_comes_from_the_map(env):
    env.run()
    side = json.loads((env.bids / T2_REL.replace(".nii.gz", ".json")).read_text())
    assert side["RepetitionTime"] == 2.5 and side["Manufacturer"] == "Bruker"


def test_user_context_map_applies_but_datasheet_wins(env, tmp_path):
    user = write_user_map(tmp_path / "user.yaml", {
        "sidecar": {"Manufacturer": [{"value": "UserMfg"}], "RepetitionTime": [{"value": 7.0}]}})
    env.run(context_map=user)
    side = json.loads((env.bids / T2_REL.replace(".nii.gz", ".json")).read_text())
    assert side["Manufacturer"] == "UserMfg"  # a field the sheet does not give
    assert side["RepetitionTime"] == 2.5  # datasheet row beats the user map
    text = (env.bids / CODE / "s.yaml").read_text()
    include = yaml.safe_load(text)["__meta__"]["include"]
    assert include == ["_fallback.yaml", str(user.resolve())]  # fallback lowest, user map newest
    load_context_map(env.bids / CODE / "s.yaml")  # the published map loads next to its fallback


def test_missing_user_map_raises_before_writing(env, tmp_path):
    with pytest.raises(FileNotFoundError):
        env.run(context_map=tmp_path / "nope.yaml")
    assert not env.bids.exists()


def test_invalid_user_map_is_a_value_error(env, tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("not: [a, context map")
    with pytest.raises(Exception) as exc:
        env.run(context_map=bad)
    assert not isinstance(exc.value, ContextMapMismatch)
    assert not env.bids.exists()


def test_path_difference_is_an_internal_error_naming_the_row(env, monkeypatch):
    real = convert_mod.build_context_maps

    def broken(*args, **kwargs):
        maps = real(*args, **kwargs)
        for cmap in maps.values():
            cmap["__meta__"]["layout_template"] = "sub-{bids.sub}/{bids.datatype}/x_{bids.suffix}"
        return maps

    monkeypatch.setattr(convert_mod, "build_context_maps", broken)
    with pytest.raises(ContextMapMismatch) as exc:
        env.run()
    text = str(exc.value)
    assert "row " in text and "sub-01/anat/x_T1w.nii.gz" in text and T1_REL in text
    assert not env.bids.exists()


def test_cli_context_map_option(env, tmp_path, monkeypatch):
    from brkraw_bids.cli import register
    import argparse
    seen = {}

    def fake(*a, **kw):
        seen.update(kw)
        raise ValueError("stop")

    monkeypatch.setattr("brkraw_bids.convert.convert", fake)
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["bids", "convert", str(env.raw), str(env.sheet), "-o", str(env.bids),
                              "--context-map", "u.yaml"])
    assert args.func(args) == 2
    assert seen["context_map"] == "u.yaml"


def sidecar_of(env, rel):
    return json.loads((env.bids / rel.replace(".nii.gz", ".json")).read_text())


def test_fallback_is_lowest_so_user_map_beats_metadata(env, tmp_path):
    # T1 sets no RepetitionTime, T2 sets 2.5; the fake metadata holds 9.0
    env.run()
    assert sidecar_of(env, T1_REL)["RepetitionTime"] == 9.0  # neither sheet nor map: metadata
    assert sidecar_of(env, T2_REL)["RepetitionTime"] == 2.5
    user = write_user_map(tmp_path / "user.yaml", {"sidecar": {"RepetitionTime": [{"value": 7.0}]}})
    env.run(context_map=user, existing="overwrite")
    assert sidecar_of(env, T1_REL)["RepetitionTime"] == 7.0  # user map beats the metadata fallback
    assert sidecar_of(env, T2_REL)["RepetitionTime"] == 2.5  # the sheet row beats the user map
    fallback = yaml.safe_load((env.bids / CODE / "_fallback.yaml").read_text())
    assert fallback["sidecar"]["RepetitionTime"] == [{"from": "RepetitionTime"}]
    main = yaml.safe_load((env.bids / CODE / "s.yaml").read_text())
    assert {"from": "RepetitionTime"} not in main["sidecar"]["RepetitionTime"]
    assert main["__meta__"]["include"][0] == "_fallback.yaml"


def test_changed_user_map_marks_outputs_changed(env, tmp_path):
    user = write_user_map(tmp_path / "user.yaml", {"sidecar": {"Manufacturer": [{"value": "A"}]}})
    env.run(context_map=user)
    assert [i.status for i in env.run(context_map=user).items] == ["unchanged", "unchanged"]
    write_user_map(user, {"sidecar": {"Manufacturer": [{"value": "B"}]}})
    res = env.run(context_map=user)
    assert [i.status for i in res.items] == ["changed", "changed"]
    assert all("context_map" in i.changes for i in res.items)
    assert sidecar_of(env, T1_REL)["Manufacturer"] == "A"  # skip keeps the old file
    res = env.run(context_map=user, existing="overwrite")
    assert sidecar_of(env, T1_REL)["Manufacturer"] == "B"
    assert [i.status for i in env.run(context_map=user).items] == ["unchanged", "unchanged"]
