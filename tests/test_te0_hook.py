"""EchoTime 0 is left out, a hook goes before the scanner's image, and the TR of a SORDINO or ZTE series.

What converts a scan, whatever its method is called (here UTE and a SORDINO name):

=====================  ===============  ===================================================
data of the scan       converter hook   result
=====================  ===============  ===================================================
image of the scanner   registered       the hook's image
image of the scanner   none             the scanner's image, nothing is told
raw data only          registered       the hook's image (brkraw from 0.6.2, raw_only hooks)
raw data only          not raw_only     left out with the same reason: brkraw does not use such a hook here
raw data only          none             left out with the reason, the others are converted
=====================  ===============  ===================================================
"""

import argparse
import json
import shutil
import warnings

import nibabel as nib
import numpy as np
import pytest
import yaml

import brkraw
import brkraw.core.entrypoints as entrypoints
import brkraw.specs.hook.logic as hook_logic
from brkraw.apps.loader import helper as loader_helper
from brkraw_bids import cli
from brkraw_bids import convert as convert_module
from brkraw_bids.contextmap import build_metadata_specs, write_metadata_specs
from brkraw_bids.convert import convert
from brkraw_bids.datasheet import read_datasheet
from brkraw_bids.schema import load_bids_schema

from synthetic import make_study

HEAD = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,task,sidecar:EchoTime,sidecar:RepetitionTime\n"
SORDINO = "sordino_v2_0"
T1 = "1,1,anat,T1w,,01,,,"
T1_REL = "sub-01/anat/sub-01_T1w"
BOLD = "2,1,func,bold,,01,rest,,"
BOLD_REL = "sub-01/func/sub-01_task-rest_bold"


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


@pytest.fixture(autouse=True)
def _no_user_config(tmp_path, monkeypatch):
    monkeypatch.setenv("BRKRAW_CONFIG_HOME", str(tmp_path / "config"))


def made_hook(tmp_path, monkeypatch, method, **more):
    """A registered converter hook that a rule routes to ``method``.

    The hook's image is all 7s, so that it can be told from the scanner's. ``more``: other keys of the
    hook (``raw_only``, which brkraw 0.6.1 does not know).
    """
    def convert_image(scan, dataobj=None, affine=None, **kwargs):
        return nib.Nifti1Image(np.full((4, 4, 1, 4), 7, dtype="int16"), np.eye(4))

    entry = argparse.Namespace(name="made", load=lambda: {"convert": convert_image, **more})
    real = entrypoints.list_entry_points

    def listed(group, name=None):
        if group != hook_logic.DEFAULT_GROUP:
            return real(group, name)
        return [entry] if name in (None, "made") else []

    for module in (entrypoints, hook_logic):
        monkeypatch.setattr(module, "list_entry_points", listed)
    rules = tmp_path / "config" / "rules"
    rules.mkdir(parents=True)
    (rules / "hooks.yaml").write_text(yaml.safe_dump({"converter_hook": [
        {"name": "made-hook", "use": "made", "if": {"regex": ["$m", method]},
         "when": {"m": {"sources": [{"file": "method", "key": "Method"}]}}}]}))


def anat(echo="10", **extra):
    return {"method": "FLASH", "visu_params": [("VisuAcqEchoTime", echo), ("VisuAcqRepetitionTime", "2000")], **extra}


def series(method=SORDINO, volumes=4, npro="3200", tr_key="PVM_RepetitionTime", visu_tr="0.625"):
    """``tr_key``: the method file's name of the TR of a spoke (0.625 ms); old scans have RepetitionTime only."""
    params = [("PVM_NRepetitions", str(volumes)), ("NPro", npro),
              ("PVM_RepetitionTime", "0.625" if tr_key == "PVM_RepetitionTime" else None),
              ("RepetitionTime", "0.625" if tr_key == "RepetitionTime" else None)]
    return {"method": method, "method_params": params, "frames": [("FG_CYCLE", volumes)],
            "visu_params": [("VisuAcqEchoTime", "0"), ("VisuAcqRepetitionTime", visu_tr)]}


class Env:
    def __init__(self, tmp_path, sch, scans, rows):
        make_study(tmp_path / "raw" / "s", scans)
        self.raw, self.bids, self.sch = tmp_path / "raw", tmp_path / "bids", sch
        self.sheet = tmp_path / "sheet.csv"
        self.sheet.write_text(HEAD + "".join(f"s,{row}\n" for row in rows))

    def run(self, **kw):
        return convert(self.raw, self.sheet, self.bids, schema=self.sch, **kw)

    def side(self, rel):
        return json.loads((self.bids / f"{rel}.json").read_text())

    def published(self, datatype, scan):
        """The metadata the published spec gives with plain brkraw."""
        spec = self.bids / "code" / "brkraw-bids" / f"metadata_bids_{datatype}.yaml"
        return brkraw.load(str(self.raw / "s")).get_metadata(scan, 1, spec=spec)


def hook_spec(tmp_path, monkeypatch):
    """A hook's own metadata spec, in the form of brkraw-sordino's."""
    (tmp_path / "hook_utils.py").write_text("def hook_ms_to_s(value):\n    return float(value) * 1e-3\n")
    path = tmp_path / "hook_spec.yaml"
    path.write_text(yaml.safe_dump({
        "__meta__": {"name": "h", "version": "1", "description": "d", "category": "metadata_spec",
                     "transforms_source": "./hook_utils.py"},
        "EchoTime": {"sources": [{"file": "method", "key": "PVM_EchoTime"}], "transform": "hook_ms_to_s"},
        "RepetitionTime": {"sources": [{"file": "method", "key": "PVM_RepetitionTime"},
                                       {"file": "method", "key": "RepetitionTime"}], "transform": "hook_ms_to_s"},
    }))
    monkeypatch.setattr(convert_module, "hook_files", lambda schema: ([], [path]))


# ---------------------------------------------------------------- EchoTime 0

@pytest.mark.parametrize("echo,written", [("0", None), ("( 2 )\n0 5", None), ("10", 0.01)])
@pytest.mark.parametrize("sidecar_only", [False, True])
def test_echo_time_of_zero_is_left_out(tmp_path, sch, echo, written, sidecar_only):
    env = Env(tmp_path, sch, {1: anat(echo)}, [T1])
    env.run(sidecar_only=sidecar_only, allow_incomplete=True)
    assert env.side(T1_REL).get("EchoTime") == written


@pytest.mark.parametrize("sidecar_only", [False, True])
def test_echo_time_of_zero_from_a_hook_spec_is_left_out(tmp_path, sch, monkeypatch, sidecar_only):
    hook_spec(tmp_path, monkeypatch)
    env = Env(tmp_path, sch, {1: anat(method_params=[("PVM_EchoTime", "0")])}, [T1])
    env.run(sidecar_only=sidecar_only, allow_incomplete=True)
    side = env.side(T1_REL)
    assert "EchoTime" not in side and side["RepetitionTime"] == 2.0
    assert env.published("anat", 1).get("EchoTime") is None


def test_typed_echo_time_of_zero_is_written(tmp_path, sch):
    env = Env(tmp_path, sch, {1: anat("0")}, ["1,1,anat,T1w,,01,,0,"])
    env.run(allow_incomplete=True)
    assert str(env.side(T1_REL)["EchoTime"]) == "0"


@pytest.mark.parametrize("echo,written", [("0", None), ("8", 0.008)])
def test_mrs_spec_leaves_out_an_echo_time_of_zero(tmp_path, sch, echo, written):
    make_study(tmp_path / "s", {1: {"method": "PRESS", "method_params": [("PVM_EchoTime", echo)]}})
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(HEAD + "s,1,1,mrs,svs,,01,,,\n")
    specs = build_metadata_specs(read_datasheet(sheet, sch), sch)
    (path,) = write_metadata_specs(specs, tmp_path / "specs")
    meta = brkraw.load(str(tmp_path / "s")).get_metadata(1, 1, spec=path)
    assert meta.get("EchoTime") == written


@pytest.mark.parametrize("echo,written", [("0", None), ("8", 0.008)])
def test_pet_spec_leaves_out_an_echo_time_of_zero(tmp_path, sch, echo, written):
    make_study(tmp_path / "s", {1: anat(echo)})
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(HEAD + "s,1,1,pet,pet,,01,,,\n")
    specs = build_metadata_specs(read_datasheet(sheet, sch), sch)
    assert list(specs) == ["pet"]
    (path,) = write_metadata_specs(specs, tmp_path / "specs")
    meta = brkraw.load(str(tmp_path / "s")).get_metadata(1, 1, spec=path)
    assert meta.get("EchoTime") == written
    assert meta["RepetitionTime"] == 2.0


# ---------------------------------------------------------------- hook, scanner's image, left out

METHODS = pytest.mark.parametrize("method", ["UTE", SORDINO])
WHY = "scan 2 of sub-01: no converter hook and no image of the scanner"


def raw_only(env):
    shutil.rmtree(env.raw / "s" / "2" / "pdata")
    return env


def run_cli(argv):
    parser = argparse.ArgumentParser(prog="brkraw")
    cli.register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(argv)
    return args.func(args)


@METHODS
def test_a_registered_hook_converts_the_scan(tmp_path, sch, monkeypatch, method):
    made_hook(tmp_path, monkeypatch, method)
    env = Env(tmp_path, sch, {1: anat(), 2: series(method)}, [T1, BOLD])
    res = env.run(allow_incomplete=True)
    assert not res.skipped
    assert (np.asanyarray(nib.load(env.bids / f"{BOLD_REL}.nii.gz").dataobj) == 7).all()
    assert not (np.asanyarray(nib.load(env.bids / f"{T1_REL}.nii.gz").dataobj) == 7).all()


@METHODS
def test_without_a_hook_the_image_of_the_scanner_is_converted(tmp_path, sch, method):
    env = Env(tmp_path, sch, {1: anat(), 2: series(method)}, [T1, BOLD])
    res = env.run(allow_incomplete=True)
    assert not res.skipped and not any("hook" in w for w in res.warnings)
    data = np.asanyarray(nib.load(env.bids / f"{BOLD_REL}.nii.gz").dataobj)
    assert sorted(data.ravel()) == list(range(64))  # the made 2dseq


@METHODS
@pytest.mark.parametrize("reco", ["1", ""])
def test_raw_data_only_without_a_hook_is_left_out(tmp_path, sch, method, reco):
    env = raw_only(Env(tmp_path, sch, {1: anat(), 2: series(method)}, [T1, BOLD.replace("2,1,", f"2,{reco},")]))
    res = env.run()  # the other scan is converted, also without allow_incomplete
    assert (env.bids / f"{T1_REL}.nii.gz").is_file()
    assert not list(env.bids.glob("sub-01/func/*"))
    assert res.skipped == [f"{BOLD_REL}.nii.gz"] and not res.incomplete
    assert res.skip_reasons == {f"{BOLD_REL}.nii.gz": WHY}
    assert [w for w in res.warnings if "scan 2" in w] == [f"{BOLD_REL}.nii.gz: {WHY}"]


def test_the_commands_tell_the_scan_left_out(tmp_path, sch, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_load_schema", lambda path: sch)
    monkeypatch.setattr(cli, "_is_tty", lambda: False)
    env = raw_only(Env(tmp_path, sch, {1: anat(), 2: series("UTE")}, [T1, BOLD]))
    assert run_cli(["bids", "check", str(env.sheet), "--raw-root", str(env.raw)]) == 0
    assert f"warning: {BOLD_REL}.nii.gz: {WHY}" in capsys.readouterr().out
    assert run_cli(["bids", "convert", str(env.raw), str(env.sheet), "-o", str(env.bids)]) == 0
    assert f"{BOLD_REL}.nii.gz  {WHY}" in capsys.readouterr().out


def test_spectroscopy_with_raw_data_only_is_left_out_like_any_scan(tmp_path, sch, monkeypatch):
    monkeypatch.setattr("brkraw_bids.mrs._entry_points", lambda: [])
    press = {"method": "PRESS", "method_params": [("PVM_EncSpectroscopy", "Yes")]}
    env = raw_only(Env(tmp_path, sch, {1: anat(), 2: press}, [T1, "2,1,mrs,svs,,01,,,"]))
    res = env.run()
    assert (env.bids / f"{T1_REL}.nii.gz").is_file()
    (why,) = res.skip_reasons.values()
    assert why.startswith(WHY) and "pip install brkraw-mrs" in why


@METHODS
def test_a_hook_converts_a_scan_that_has_raw_data_only(tmp_path, sch, monkeypatch, method):
    if not hasattr(loader_helper, "hook_declares_raw_support"):
        pytest.skip("this brkraw converts no scan that has raw data only")
    made_hook(tmp_path, monkeypatch, method, raw_only=True)
    env = raw_only(Env(tmp_path, sch, {1: anat(), 2: series(method)}, [T1, BOLD]))
    res = env.run(allow_incomplete=True)
    assert not res.skipped
    assert (np.asanyarray(nib.load(env.bids / f"{BOLD_REL}.nii.gz").dataobj) == 7).all()


@METHODS
def test_raw_data_only_with_a_hook_without_raw_only_is_left_out(tmp_path, sch, monkeypatch, capsys, method):
    monkeypatch.setattr(cli, "_load_schema", lambda path: sch)
    monkeypatch.setattr(cli, "_is_tty", lambda: False)
    made_hook(tmp_path, monkeypatch, method)
    env = Env(tmp_path, sch, {1: anat(), 2: series(method)}, [T1, BOLD])
    found = brkraw.load(str(env.raw / "s"))._prep_scan(2)
    assert found._converter_hook_name == "made"  # brkraw finds the hook for this scan
    raw_only(env)
    assert run_cli(["bids", "convert", str(env.raw), str(env.sheet), "-o", str(env.bids)]) == 0
    assert f"{BOLD_REL}.nii.gz  {WHY}" in capsys.readouterr().out
    assert (env.bids / f"{T1_REL}.nii.gz").is_file()
    assert not list(env.bids.glob("sub-01/func/*"))


def test_a_scan_that_is_not_in_the_study_is_not_called_raw_data(tmp_path, sch):
    env = Env(tmp_path, sch, {1: anat()}, [T1, BOLD])
    res = env.run(allow_incomplete=True)
    assert res.skipped == [f"{BOLD_REL}.nii.gz"]
    assert not any("no converter hook" in w for w in res.warnings)


# ---------------------------------------------------------------- RepetitionTime of a series

@pytest.mark.parametrize("scan", [
    series(),
    series("ZTE"),
    series(tr_key="RepetitionTime", visu_tr="5"),
    series(tr_key=None),
], ids=["sordino", "zte", "old-name", "visu"])
def test_series_repetition_time_is_that_of_a_volume(tmp_path, sch, scan):
    env = Env(tmp_path, sch, {2: scan}, [BOLD])
    env.run()
    assert env.side(BOLD_REL)["RepetitionTime"] == 2.0
    assert env.published("func", 2)["RepetitionTime"] == 2.0


def test_series_repetition_time_with_a_hook_spec(tmp_path, sch, monkeypatch):
    hook_spec(tmp_path, monkeypatch)
    env = Env(tmp_path, sch, {2: series()}, [BOLD])
    env.run(sidecar_only=True)
    assert env.side(BOLD_REL)["RepetitionTime"] == 2.0


def test_a_hook_rule_made_of_inputs_keeps_its_own_repetition_time(tmp_path, sch, monkeypatch):
    (tmp_path / "hook_utils.py").write_text("def hook_tr(tr, repetitions):\n    return float(tr) * float(repetitions)\n")
    path = tmp_path / "hook_spec.yaml"
    path.write_text(yaml.safe_dump({
        "__meta__": {"name": "h", "version": "1", "description": "d", "category": "metadata_spec",
                     "transforms_source": "./hook_utils.py"},
        "RepetitionTime": {"inputs": {
            "tr": {"sources": [{"file": "method", "key": "PVM_RepetitionTime"}]},
            "repetitions": {"sources": [{"file": "method", "key": "PVM_NRepetitions"}]}}, "transform": "hook_tr"},
    }))
    monkeypatch.setattr(convert_module, "hook_files", lambda schema: ([], [path]))
    env = Env(tmp_path, sch, {2: series()}, [BOLD])
    env.run()
    assert env.side(BOLD_REL)["RepetitionTime"] == 2.5  # 0.625 x 4, not NPro x 0.625 ms
    assert env.published("func", 2)["RepetitionTime"] == 2.5


def test_series_without_npro_has_no_repetition_time(tmp_path, sch):
    env = Env(tmp_path, sch, {2: series(npro=None)}, [BOLD])
    res = env.run(allow_incomplete=True)
    assert "RepetitionTime" not in env.side(BOLD_REL)
    assert any("NPro" in w and "RepetitionTime" in w for w in res.warnings)


@pytest.mark.parametrize("scan,row,rel,written", [
    (series(volumes=1), BOLD, BOLD_REL, 0.000625),
    (series("EPI"), BOLD, BOLD_REL, 0.000625),
    (series(), "2,1,anat,T1w,,01,,,", T1_REL, 0.000625),
    (series(), "2,1,func,bold,,01,rest,,1.5", BOLD_REL, 1.5),
], ids=["one-volume", "other-method", "no-time-axis", "typed"])
def test_other_repetition_times_stay(tmp_path, sch, scan, row, rel, written):
    env = Env(tmp_path, sch, {2: scan}, [row])
    res = env.run(allow_incomplete=True)
    assert env.side(rel)["RepetitionTime"] == written
    assert not any("NPro" in w for w in res.warnings)


# ---------------------------------------------------------------- dummy volumes of a series

DUMMIES = "NumberOfVolumesDiscardedByScanner"


def dummies(count, method=SORDINO, npro="3200"):
    scan = series(method, npro=npro)
    scan["method_params"].append(("PVM_DummyScans", count))
    return scan


@pytest.mark.parametrize("method,count,npro,written", [
    (SORDINO, "32000", "3200", 10),
    ("ZTE", "32000", "3200", 10),
    ("Sordino_X", "3200", "3200", 1),
    (SORDINO, "0", "3200", 0),
    (SORDINO, "0", None, 0),
    ("ZTE", "8000", "3200", None),
    (SORDINO, "24000", "3200", None),
    (SORDINO, "24999", "3200", None),
    (SORDINO, "32000", None, None),
    (SORDINO, "32000", "0", None),
    ("EPI", "2", "3200", 2),
    ("EPI", "2", None, 2),
    ("EPI", "0", "3200", 0),
    ("EPI", None, "3200", None),
])
def test_dummy_volumes(tmp_path, sch, method, count, npro, written):
    env = Env(tmp_path, sch, {2: dummies(count, method, npro)}, [BOLD])
    env.run(allow_incomplete=True)
    for found in (env.side(BOLD_REL).get(DUMMIES), env.published("func", 2).get(DUMMIES)):
        assert found == written and type(found) is type(written)


def test_dummy_volumes_with_a_hook_spec_as_the_base(tmp_path, sch, monkeypatch):
    hook_spec(tmp_path, monkeypatch)
    env = Env(tmp_path, sch, {2: dummies("32000")}, [BOLD])
    env.run(sidecar_only=True)
    assert env.side(BOLD_REL)[DUMMIES] == 10


def test_a_hook_rule_for_dummy_volumes_is_kept(tmp_path, sch, monkeypatch):
    path = tmp_path / "hook_spec.yaml"
    path.write_text(yaml.safe_dump({
        "__meta__": {"name": "h", "version": "1", "description": "d", "category": "metadata_spec"},
        DUMMIES: {"sources": [{"file": "method", "key": "PVM_DummyScans"}]},
    }))
    monkeypatch.setattr(convert_module, "hook_files", lambda schema: ([], [path]))
    env = Env(tmp_path, sch, {2: dummies("32000")}, [BOLD])
    env.run(sidecar_only=True)
    assert env.side(BOLD_REL)[DUMMIES] == 32000


def test_typed_dummy_volumes_are_written(tmp_path, sch):
    env = Env(tmp_path, sch, {2: dummies("32000")}, [BOLD])
    env.sheet.write_text(HEAD.rstrip("\n") + f",sidecar:{DUMMIES}\ns,{BOLD},7\n")
    env.run(allow_incomplete=True)
    assert str(env.side(BOLD_REL)[DUMMIES]) == "7"
