"""Context map and metadata spec generation (synthetic sheets; no real data)."""

import argparse
import warnings

import pytest
import yaml

from brkraw.specs.context_map import load_context_map, plan_scan, validate_context_map
from brkraw.specs.context_map.output import render_template
from brkraw.specs.remapper import load_spec

from brkraw_bids import contextmap as cm
from brkraw_bids.cli import register
from brkraw_bids.datasheet import read_datasheet
from brkraw_bids.plan import make_plan
from brkraw_bids.schema import load_bids_schema

HEAD = ("Source,ScanID,RecoID,DataType,Suffix,Convert,sub,ses,task,acq,run,chunk,"
        "sidecar:RepetitionTime,sidecar:InstitutionName,sidecar:TaskName,sidecar:DeviceSerialNumber\n")
ROWS = (
    "a,1,1,anat,T1w,,01,,,hi,,,2.5,,,\n"
    "a,2,,func,bold,,01,pre,rest,,1,,,Lab,,\n"
    "a,3,1,anat,T2w,no,01,,,,,,,,,\n"
    "a,4,1,anat,T2w,,02,,,,,,,,,\n"
    "b,1,1,extra,foo,,03,,,,,,,,,\n"
    ".,5,1,anat,FLAIR,,04,,,,,,,,,\n"
    "a,6,1,anat,T1w,,05,,,,,3,,,,\n"
)


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


def make_sheet(tmp_path, sch, text=HEAD + ROWS):
    path = tmp_path / "sheet.csv"
    path.write_text(text)
    return read_datasheet(path, sch)


def render(cmap_path, scan, reco, slicepack=None, metadata=None):
    cmap = load_context_map(cmap_path)
    plan = plan_scan({"Study": {"ID": 1}}, cmap, scan_id=scan, reco_id=reco, metadata=metadata or {})
    values = {f"{ns}.{k}": v for ns, fields in plan.namespaces.items() for k, v in fields.items()}
    values["utils.slicepack"] = slicepack
    return plan, render_template(cmap["__meta__"]["layout_template"], values)[0]


@pytest.fixture
def built(tmp_path, sch):
    sheet = make_sheet(tmp_path, sch)
    maps = cm.build_context_maps(sheet, sch)
    paths = cm.write_context_maps(maps, tmp_path / "out", raw_name="rawdir")
    return sheet, maps, {p.stem: p for p in paths}


# ---------------------------------------------------------------- generator

def test_one_map_per_source_and_names(built):
    sheet, maps, paths = built
    assert sorted(maps) == [".", "a", "b"]
    assert sorted(paths) == ["a", "b", "rawdir"]


def test_maps_validate_with_brkraw(built):
    _, maps, paths = built
    for cmap in maps.values():
        validate_context_map(cmap)
        assert cmap["__meta__"]["category"] == "context_map"
        assert cmap["__meta__"]["name"] and cmap["__meta__"]["version"] and cmap["__meta__"]["description"]
        assert cmap["__meta__"]["on_collision"] == "error"
    for path in paths.values():
        validate_context_map(path)


def test_namespace_values_are_strings_with_when(built):
    _, maps, _ = built
    bids = maps["a"]["bids"]
    assert {"when": {"ScanID": 1, "RecoID": 1}, "value": "01"} in bids["sub"]
    assert {"when": {"ScanID": 2}, "value": "01"} in bids["sub"]  # empty RecoID: left out of when
    assert all(isinstance(i["value"], str) for field in bids.values() for i in field)
    assert [i["value"] for i in bids["run"]] == ["1"]  # empty cells give no item
    assert {i["value"] for i in bids["datatype"]} == {"anat", "func"}


def test_quoted_ids_survive_yaml(built):
    _, _, paths = built
    cmap = load_context_map(paths["a"])
    assert {"when": {"ScanID": 1, "RecoID": 1}, "value": "01"} in cmap["bids"]["sub"]
    assert {"when": {"ScanID": 2}, "value": "1"} in cmap["bids"]["run"]


def test_convert_only_yes_rows(built):
    _, _, paths = built
    plan1, _ = render(paths["a"], 1, 1)
    assert plan1.convert is True
    assert render(paths["a"], 3, 1)[0].convert is False  # Convert = no
    assert render(paths["a"], 99, 1)[0].convert is False  # not in the sheet
    assert render(paths["a"], 1, 7)[0].convert is False  # other reco of a listed scan
    assert render(paths["a"], 2, 5)[0].convert is True  # empty RecoID in the sheet: any reco


def test_rendered_path_equals_planned_path(tmp_path, sch, built):
    sheet, _, paths = built
    plan = make_plan(sheet, sch, tmp_path / "bids", overlays=[])
    files = {"a": paths["a"], "b": paths["b"], ".": paths["rawdir"]}
    assert len(plan.outputs) == 6
    for out in plan.outputs:
        source, scan, reco = out.key
        _, rendered = render(files[source], int(scan), int(reco) if reco else None)
        assert out.relpath == rendered + ".nii.gz", out.key


def test_extra_rows_keep_extra_folder(built):
    _, _, paths = built
    assert render(paths["b"], 1, 1)[1] == "sub-03/extra/sub-03_foo"


def test_sidecar_rows_types_and_fallback(built):
    _, _, paths = built
    plan, _ = render(paths["a"], 1, 1, metadata={"RepetitionTime": 9.0, "Alpha": 1})
    assert plan.sidecar["RepetitionTime"] == 2.5 and plan.sidecar["Alpha"] == 1
    plan, _ = render(paths["a"], 4, 1, metadata={"RepetitionTime": 9.0})
    assert plan.sidecar["RepetitionTime"] == 9.0  # no cell for this row: the metadata value stays


def test_taskname_rule(built):
    _, _, paths = built
    plan, _ = render(paths["a"], 2, 5, metadata={})
    assert plan.sidecar["TaskName"] == "rest"
    plan, _ = render(paths["a"], 1, 1, metadata={})
    assert "TaskName" not in plan.sidecar


def test_taskname_cell_wins(tmp_path, sch):
    text = HEAD + "a,2,,func,bold,,01,,rest,,,,,,Custom,\n"
    maps = cm.build_context_maps(make_sheet(tmp_path, sch, text), sch)
    plan = plan_scan({"Study": {"ID": 1}}, maps["a"], scan_id=2, reco_id=1, metadata={})
    assert plan.sidecar["TaskName"] == "Custom"


def test_site_fields_off_and_on(tmp_path, sch, built):
    sheet, _, paths = built
    meta = {"InstitutionName": "X", "DeviceSerialNumber": "S", "Manufacturer": "Bruker"}
    plan, _ = render(paths["a"], 1, 1, metadata=meta)
    assert "InstitutionName" not in plan.sidecar and "DeviceSerialNumber" not in plan.sidecar
    assert plan.sidecar["Manufacturer"] == "Bruker"
    plan, _ = render(paths["a"], 2, 5, metadata=meta)
    assert plan.sidecar["InstitutionName"] == "Lab"  # a non-empty cell is always written
    assert "DeviceSerialNumber" not in plan.sidecar
    keep = cm.build_context_maps(sheet, sch, keep_site_fields=True)
    validate_context_map(keep["a"])
    plan = plan_scan({"Study": {"ID": 1}}, keep["a"], scan_id=1, reco_id=1, metadata=meta)
    assert plan.sidecar["InstitutionName"] == "X" and plan.sidecar["DeviceSerialNumber"] == "S"


def test_chunk_group(tmp_path, sch, built):
    sheet, _, paths = built
    assert "chunk" in sch.allowed_entities("anat", "T1w")
    _, one = render(paths["a"], 1, 1)
    _, packed = render(paths["a"], 1, 1, slicepack=2)
    assert one == "sub-01/anat/sub-01_acq-hi_T1w"
    expect = sch.build_filename({"sub": "01", "acq": "hi", "chunk": "2"}, "T1w", "", "anat")
    assert packed == f"sub-01/anat/{expect}"
    # a row that sets chunk itself gets no slice pack group
    _, explicit = render(paths["a"], 6, 1, slicepack=2)
    assert explicit == "sub-05/anat/sub-05_chunk-3_T1w"
    # a datatype the schema gives no chunk entity gets none either
    if "chunk" not in sch.allowed_entities("func", "bold"):
        assert render(paths["a"], 2, 5, slicepack=2)[1] == "sub-01/ses-pre/func/sub-01_ses-pre_task-rest_run-1_bold"


def test_template_without_ses_column(tmp_path, sch):
    text = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub\na,1,1,anat,T1w,,01\n"
    maps = cm.build_context_maps(make_sheet(tmp_path, sch, text), sch)
    tpl = maps["a"]["__meta__"]["layout_template"]
    assert "ses" not in tpl and tpl.startswith("sub-{bids.sub}/{bids.datatype}/sub-{bids.sub}")
    assert tpl.endswith("_{bids.suffix}")
    validate_context_map(maps["a"])


def test_sidecar_type_error_raises(tmp_path, sch):
    text = ("Source,ScanID,RecoID,DataType,Suffix,Convert,sub,sidecar:RepetitionTime\n"
            "a,1,1,anat,T1w,,01,abc\n")
    with pytest.raises(ValueError):
        cm.build_context_maps(make_sheet(tmp_path, sch, text), sch)


# ---------------------------------------------------------------- precedence

def test_precedence_sheet_over_user_over_hook(tmp_path, sch):
    sheet = make_sheet(tmp_path, sch)
    hook = tmp_path / "hook.yaml"
    hook.write_text(yaml.safe_dump({
        "__meta__": {"category": "context_map"},
        "bids": {"acq": {"value": "hook"}, "run": {"value": "9"}, "ses": {"value": "hookses"}},
    }))
    user = tmp_path / "user.yaml"
    user.write_text(yaml.safe_dump({
        "__meta__": {"category": "context_map"},
        "bids": {"acq": {"value": "usr"}, "run": {"value": "8"}},
    }))
    maps = cm.build_context_maps(sheet, sch, includes=[hook, user])
    assert maps["a"]["__meta__"]["include"] == [str(hook), str(user)]
    path = cm.write_context_maps(maps, tmp_path / "out")[0]
    validate_context_map(path)
    plan, _ = render(path, 1, 1)
    assert plan.namespaces["bids"]["acq"] == "hi"  # sheet row beats user and hook
    plan, _ = render(path, 4, 1)
    assert plan.namespaces["bids"]["acq"] == "usr"  # user map beats hook map
    assert plan.namespaces["bids"]["run"] == "8"
    assert plan.namespaces["bids"]["ses"] == "hookses"  # only the hook gives it
    plan, _ = render(path, 2, 5)
    assert plan.namespaces["bids"]["run"] == "1"  # sheet row beats user and hook
    assert plan.namespaces["bids"]["acq"] == "usr"


def test_no_includes_no_include_key(built):
    _, maps, _ = built
    assert "include" not in maps["a"]["__meta__"]


# ---------------------------------------------------------------- metadata specs

def test_metadata_specs_per_datatype(tmp_path, sch):
    specs = cm.build_metadata_specs(make_sheet(tmp_path, sch), sch)
    assert sorted(specs) == ["anat", "extra", "func"]
    for dt, spec in specs.items():
        assert spec["__meta__"]["category"] == "metadata_spec"
        assert spec["__meta__"]["name"] == f"metadata_bids_{dt}"
    assert "Manufacturer" in specs["anat"] and "EchoTime" in specs["anat"]
    assert "RepetitionTime" in specs["func"]  # required for bold
    assert "TotalReadoutTime" in specs["func"]  # recommended for bold
    assert "RepetitionTime" in specs["anat"]  # schema-defined metadata stays although optional
    assert all(sch.metadata_field(k) is not None for k in specs["anat"] if k != "__meta__")  # unknown fields dropped
    assert "InversionTime" in specs["extra"]  # a datatype the schema does not know keeps every field


def test_metadata_specs_load_with_brkraw(tmp_path, sch):
    specs = cm.build_metadata_specs(make_sheet(tmp_path, sch), sch)
    for path in cm.write_metadata_specs(specs, tmp_path / "out"):
        assert path.name.startswith("metadata_bids_")
        spec, transforms = load_spec(path, validate=True)
        assert "Manufacturer" in spec
        assert "strip_bruker_string" in transforms  # transforms stay referenced from the package


def test_hook_spec_wins(tmp_path, sch):
    hook = tmp_path / "hook_spec.yaml"
    hook.write_text(yaml.safe_dump({
        "__meta__": {"name": "h", "version": "1", "category": "metadata_spec"},
        "Manufacturer": {"const": "HookCo"},
        "HookField": {"const": 1},
    }))
    specs = cm.build_metadata_specs(make_sheet(tmp_path, sch), sch, [hook])
    assert specs["anat"]["Manufacturer"] == {"const": "HookCo"}
    assert specs["anat"]["HookField"] == {"const": 1}
    assert "ManufacturersModelName" in specs["anat"]  # bids-base fields stay
    paths = cm.write_metadata_specs(specs, tmp_path / "out")
    spec, _ = load_spec(paths[0])
    assert spec["Manufacturer"] == {"const": "HookCo"}


def test_missing_required_field_reported(tmp_path, sch):
    head = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,task,sidecar:TaskName\n"
    text = head + "a,1,1,func,bold,,01,,\na,2,1,func,bold,,02,,Rest\na,3,1,func,bold,,03,rest,\n"
    sheet = make_sheet(tmp_path, sch, text)
    specs = cm.build_metadata_specs(sheet, sch)
    gaps = cm.missing_required_fields(sheet, sch, specs)
    assert [(g[1], g[2]) for g in gaps] == [("func", "bold")]
    assert gaps[0][0] == 2 and "TaskName" in gaps[0][3]  # row 2 (line number) misses it; the others have a source


# ---------------------------------------------------------------- schema helper

def test_sidecar_fields_levels(sch):
    req = sch.sidecar_fields("func", "bold", entities={"task": "x"}, levels=("required",))
    assert "TaskName" in req and req == sch.required_sidecar_fields("func", "bold", entities={"task": "x"})
    rec = sch.sidecar_fields("func", "bold", entities={"task": "x"})
    assert "TaskName" in rec and "Manufacturer" in rec


# ---------------------------------------------------------------- command

def run(argv):
    parser = argparse.ArgumentParser(prog="brkraw")
    register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(argv)
    return args.func(args)


def test_cli_contextmap_writes_files(tmp_path, capsys):
    raw = tmp_path / "rawdir"
    raw.mkdir()
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(HEAD + ROWS)
    out = tmp_path / "bids" / "code" / "brkraw-bids"
    assert run(["bids", "contextmap", str(raw), str(sheet), "-o", str(out), "--no-hook-overlays"]) == 0
    names = sorted(p.name for p in out.iterdir())
    assert names == ["_fallback.yaml", "a.yaml", "b.yaml", "metadata_bids_anat.yaml", "metadata_bids_extra.yaml",
                     "metadata_bids_func.yaml", "rawdir.yaml"]
    for name in ("a.yaml", "b.yaml", "rawdir.yaml"):
        validate_context_map(out / name)
    assert "3 context map(s), 3 metadata spec(s)" in capsys.readouterr().out


def test_cli_contextmap_user_map_and_site_fields(tmp_path):
    raw = tmp_path / "rawdir"
    raw.mkdir()
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(HEAD + ROWS)
    user = tmp_path / "user.yaml"
    user.write_text(yaml.safe_dump({"__meta__": {"category": "context_map"}, "bids": {"acq": {"value": "usr"}}}))
    out = tmp_path / "out"
    argv = ["bids", "contextmap", str(raw), str(sheet), "-o", str(out), "--no-hook-overlays",
            "--context-map", str(user), "--keep-site-fields"]
    assert run(argv) == 0
    cmap = yaml.safe_load((out / "a.yaml").read_text())
    assert cmap["__meta__"]["include"] == [str((out / "_fallback.yaml").resolve()), str(user.resolve())]
    assert "DeviceSerialNumber" not in cmap["sidecar"]
    plan, _ = render(out / "a.yaml", 4, 1)
    assert plan.namespaces["bids"]["acq"] == "usr"


def test_cli_contextmap_errors(tmp_path, capsys):
    raw = tmp_path / "rawdir"
    raw.mkdir()
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(HEAD + "a,1,1,anat,T1w,,,,,,,,,,,\n")  # missing required entity sub
    out = tmp_path / "out"
    assert run(["bids", "contextmap", str(raw), str(sheet), "-o", str(out), "--no-hook-overlays"]) == 1
    assert not out.exists()
    assert run(["bids", "contextmap", str(tmp_path / "nope"), str(sheet), "-o", str(out)]) == 2
    sheet.write_text(HEAD + ROWS)
    assert run(["bids", "contextmap", str(raw), str(sheet), "-o", str(out), "--context-map",
                str(tmp_path / "missing.yaml")]) == 2
    assert "not found" in capsys.readouterr().err
