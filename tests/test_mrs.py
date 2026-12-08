"""MRS (single-voxel) support and BIDS sidecar ownership, offline with synthetic parameters."""

from __future__ import annotations

import json
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import brkraw
from brkraw.specs.remapper import load_spec, map_parameters
from brkraw.specs.rules.logic import select_rule_use
from brkraw_bids import mrs as mrs_mod
from brkraw_bids.convert import IncompleteError, convert
from brkraw_bids.datasheet import check, read_datasheet
from brkraw_bids.helper import METHOD_MAP, _classify
from brkraw_bids.schema import load_bids_schema

from test_convert import FakeLoader

PKG = Path(__file__).resolve().parents[1] / "src" / "brkraw_bids"
SPECS = PKG / "specs"
RULES = PKG / "rules" / "bids.yaml"


def _source(method_name, **method):
    base = {
        "Method": f"<Bruker:{method_name}>",
        "PVM_EncSpectroscopy": "Yes",
        "PVM_SpecSWH": 4006.41,
        "PVM_EchoTime": 20.0,
        "PVM_RepetitionTime": 2500.0,
        "PVM_SpecMatrix": 2048,
        "PVM_NAverages": 64,
        "PVM_WsMode": "Chess",
        "PVM_WsOnOff": "On",
        "PVM_VoxArrSize": [[3.0, 4.0, 5.0]],
    }
    base.update(method)
    acqp = {"ACQ_dim": 1, "NUCLEUS": "<1H>", "BF1": 300.3196, "ACQ_flip_angle": 90.0}
    visu = {"VisuStation": "<BioSpec 70/30 USR>", "VisuAcqImagingFrequency": 300.3196}
    return {"method": base, "acqp": acqp, "visu_pars": {1: visu}}


@pytest.fixture
def press():
    return _source("PRESS")


@pytest.fixture
def steam():
    return _source("STEAM", StTM=10.0)


def _map(source):
    spec, transforms = load_spec(SPECS / "metadata_bids_mrs.yaml", validate=True)
    return map_parameters(source, spec, transforms, context={"scan_id": 1, "reco_id": 1})


def test_press_fields(press):
    meta = _map(press)
    assert meta["ResonantNucleus"] == "1H"
    assert meta["SpectrometerFrequency"] == pytest.approx(300.3196)
    assert meta["SpectralWidth"] == pytest.approx(4006.41)
    assert meta["EchoTime"] == pytest.approx(0.02)
    assert meta["RepetitionTime"] == pytest.approx(2.5)
    assert meta["NumberOfSpectralPoints"] == 2048
    assert meta["NumberOfTransients"] == 64
    assert meta["FlipAngle"] == pytest.approx(90.0)
    assert meta["WaterSuppression"] is True
    assert meta["AcquisitionVoxelSize"] == [3.0, 4.0, 5.0]
    assert meta["PulseSequenceType"] == "PRESS"
    assert meta.get("MixingTime") is None


def test_spectral_points_rx_filter(press):
    press["acqp"]["ACQ_RxFilterInfo"] = [[76.083, 1.0], [76.083, 1.0]]
    assert _map(press)["NumberOfSpectralPoints"] == 1972


def test_spectral_points_dig_shift_wins(press):
    press["acqp"]["ACQ_RxFilterInfo"] = [[76.083]]
    press["method"]["PVM_DigShift"] = 20
    assert _map(press)["NumberOfSpectralPoints"] == 2028


def test_spectral_points_no_shift_info(press):
    assert _map(press)["NumberOfSpectralPoints"] == 2048


def test_steam_mixing_time(steam):
    meta = _map(steam)
    assert meta["MixingTime"] == pytest.approx(0.01)
    assert meta["PulseSequenceType"] == "STEAM"
    steam["method"]["StTM"] = 10.0
    press = _source("PRESS", StTM=10.0)
    assert _map(press).get("MixingTime") is None


def test_water_suppression_modes(press):
    press["method"]["PVM_WsMode"] = "None"
    assert _map(press)["WaterSuppression"] is False
    press["method"]["PVM_WsMode"] = "Vapor"
    press["method"]["PVM_WsOnOff"] = "Off"
    assert _map(press)["WaterSuppression"] is False
    press["method"]["PVM_WsMode"] = "NO_SUPPRESSION"
    press["method"]["PVM_WsOnOff"] = "On"
    assert _map(press)["WaterSuppression"] is False
    press["method"]["PVM_WsOnOff"] = "Off"
    assert _map(press)["WaterSuppression"] is False
    press["method"]["PVM_WsMode"] = "CHESS"
    press["method"]["PVM_WsOnOff"] = "On"
    assert _map(press)["WaterSuppression"] is True
    del press["method"]["PVM_WsMode"]
    assert _map(press).get("WaterSuppression") is None


def _rules():
    data = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    return data["metadata_spec"]


def _selected(source):
    rules = []
    for rule in _rules():
        spec_path = SPECS / f"{rule['use']}.yaml"
        _, transforms = load_spec(spec_path)
        rule = dict(rule)
        rule["__spec_path__"] = spec_path
        rule["__transforms__"] = transforms
        rules.append(rule)
    chosen = select_rule_use(source, rules, base=PKG)
    return None if chosen is None else Path(chosen).stem


@pytest.mark.parametrize("name", ["PRESS", "STEAM", "SLASER", "press", "sLASER"])
def test_mrs_rule_selected(name):
    assert _selected(_source(name)) == "metadata_bids_mrs"


def test_mrs_needs_spectroscopy_flag():
    src = _source("PRESS", PVM_EncSpectroscopy="No")
    assert _selected(src) is None


def test_mrs_with_2d_is_not_anat():
    src = _source("PRESS")
    src["acqp"]["ACQ_dim"] = 2
    assert _selected(src) == "metadata_bids_mrs"
    src["method"]["Method"] = "<Bruker:CSI>"
    assert _selected(src) is None


def test_mrs_rule_names_and_priorities():
    by_name = {r["name"]: r for r in _rules()}
    assert by_name["bids-mrs"]["priority"] == -50 and "mode" not in by_name["bids-mrs"]
    assert by_name["bids-mrs-overlay"]["priority"] == 100
    assert by_name["bids-mrs-overlay"]["mode"] == "overlay"


def test_every_overlay_is_sidecar_only():
    overlays = [r for r in _rules() if r.get("mode") == "overlay"]
    assert len(overlays) == 4
    assert all(r.get("priority") == 100 and r.get("sidecar") == "only" for r in overlays)
    for r in _rules():
        if r.get("mode") != "overlay":
            assert r.get("priority") == -50 and "sidecar" not in r


def test_helper_maps_mrs_methods():
    for name in ("press", "steam", "slaser"):
        assert METHOD_MAP[name] == ("mrs", "svs")
    assert _classify("<Bruker:PRESS>")[:3] == ("mrs", "svs", "yes")


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


HEAD = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,ses\n"


def _sheet(tmp_path, *rows):
    path = tmp_path / "sheet.csv"
    path.write_text(HEAD + "".join(rows))
    return path


@pytest.fixture
def no_hook(monkeypatch):
    monkeypatch.setattr(mrs_mod, "_entry_points", lambda: [])


@pytest.fixture
def with_hook(monkeypatch):
    monkeypatch.setattr(mrs_mod, "_entry_points", lambda: [SimpleNamespace(name="mrs")])


@pytest.mark.parametrize("suffix", ["svs", "mrsref"])
def test_datasheet_accepts_mrs_rows(tmp_path, sch, with_hook, suffix):
    sheet = read_datasheet(_sheet(tmp_path, f"s,4,1,mrs,{suffix},,01,\n"), sch)
    assert check(sheet, sch) == []
    assert sch.build_filename({"sub": "01"}, suffix, ".nii.gz", "mrs") == f"sub-01_{suffix}.nii.gz"


def test_check_reports_missing_hook(tmp_path, sch, no_hook):
    sheet = read_datasheet(_sheet(tmp_path, "s,4,1,mrs,svs,,01,\ns,5,1,anat,T1w,,01,\n"), sch)
    errors = [p for p in check(sheet, sch) if p.level == "error"]
    assert len(errors) == 1 and errors[0].row == 2
    assert "pip install brkraw-mrs" in errors[0].message and "brkraw hook install mrs" in errors[0].message


def test_check_ignores_unconverted_mrs_row(tmp_path, sch, no_hook):
    sheet = read_datasheet(_sheet(tmp_path, "s,4,1,mrs,svs,no,01,\n"), sch)
    assert check(sheet, sch) == []


class MrsLoader(FakeLoader):
    def get_metadata(self, scan, reco=None, spec=None):
        meta = super().get_metadata(scan, reco, spec)
        meta.update({"ResonantNucleus": "1H", "SpectrometerFrequency": 300.3,
                     "SpectralWidth": 4000.0, "EchoTime": 0.02})
        return meta


def _env(tmp_path, monkeypatch, sch):
    monkeypatch.setattr(brkraw, "load", lambda path: MrsLoader())
    raw = tmp_path / "raw"
    raw.mkdir()
    sheet = _sheet(tmp_path, "s,4,1,mrs,svs,,01,\ns,5,1,anat,T1w,,01,\n")
    bids = tmp_path / "bids"
    return lambda **kw: convert(raw, sheet, bids, schema=sch, **kw), bids


def test_convert_without_hook_is_incomplete(tmp_path, monkeypatch, sch, no_hook):
    run, bids = _env(tmp_path, monkeypatch, sch)
    with pytest.raises(IncompleteError) as exc:
        run()
    (row, rel, missing), = exc.value.items
    assert row == 2 and rel == "sub-01/mrs/sub-01_svs.nii.gz"
    assert "pip install brkraw-mrs" in missing[0]
    assert not bids.exists()


def test_convert_without_hook_allow_incomplete_converts_others(tmp_path, monkeypatch, sch, no_hook):
    run, bids = _env(tmp_path, monkeypatch, sch)
    res = run(allow_incomplete=True)
    assert "sub-01/anat/sub-01_T1w.nii.gz" in res.written
    assert not (bids / "sub-01/mrs").exists()
    assert any("brkraw hook install mrs" in str(w) for w in res.warnings)


def test_convert_with_hook_writes_mrs(tmp_path, monkeypatch, sch, with_hook):
    run, bids = _env(tmp_path, monkeypatch, sch)
    res = run()
    assert res.incomplete == []
    assert (bids / "sub-01/mrs/sub-01_svs.nii.gz").is_file()
    side = json.loads((bids / "sub-01/mrs/sub-01_svs.json").read_text())
    assert side["ResonantNucleus"] == "1H" and side["EchoTime"] == 0.02


# ---------------------------------------------------------------- embedded water reference

_SVS = {"Method": "<Bruker:STEAM>", "PVM_EncSpectroscopy": "Yes"}


class _Reco:
    def __init__(self, files):
        self.files = files

    def listdir(self, relpath=""):
        return sorted(self.files)

    def open(self, name):
        import io
        return io.BytesIO(self.files[name])


class _Scan:
    def __init__(self, method, files):
        self.method = method
        self._reco = _Reco(files)
        self.avail = {1: self._reco}

    def get_reco(self, reco_id):
        return self.avail[reco_id]


class RefLoader(MrsLoader):
    """Scans: 4 and 6 store the same fid_refscan.64, 5 stores none (RefScanYN No), 7 stores none (Yes)."""

    def __init__(self):
        super().__init__()
        self.calls = []
        same = {"fid_refscan.64": b"\x01\x02\x03\x04\x05\x06\x07\x08"}
        self.scans = {
            4: _Scan({**_SVS, "PVM_RefScanYN": "Yes"}, dict(same)),
            5: _Scan({**_SVS, "PVM_RefScanYN": "No"}, {}),
            6: _Scan({**_SVS, "PVM_RefScanYN": "Yes"}, dict(same)),
            7: _Scan({**_SVS, "PVM_RefScanYN": "Yes"}, {"fid": b"x"}),
            8: _Scan({**_SVS, "PVM_RefScanYN": "Yes", "PVM_RefScan": [[1.0, 2.0, 3.0, 4.0]]}, {}),
        }

    def get_scan(self, scan_id):
        return self.scans[scan_id]

    def convert(self, scan, reco=None, **kwargs):
        self.calls.append((scan, kwargs))
        return super().convert(scan, reco)

    def get_metadata(self, scan, reco=None, spec=None):
        meta = super().get_metadata(scan, reco, spec)
        meta["WaterSuppression"] = True
        return meta


def _ref_env(tmp_path, monkeypatch, sch, *rows):
    loader = RefLoader()
    monkeypatch.setattr(brkraw, "load", lambda path: loader)
    raw = tmp_path / "raw"
    raw.mkdir()
    sheet = _sheet(tmp_path, *rows)
    bids = tmp_path / "bids"
    return loader, lambda **kw: convert(raw, sheet, bids, schema=sch, **kw), bids, sheet


def test_embedded_row_is_not_a_duplicate(tmp_path, sch, with_hook):
    sheet = read_datasheet(_sheet(tmp_path, "s,4,1,mrs,svs,,01,\ns,4,1,mrs,mrsref,,01,\n"), sch)
    assert [r.embedded for r in sheet.rows] == [False, True]
    assert check(sheet, sch) == []
    twice = read_datasheet(_sheet(tmp_path, "s,4,1,mrs,svs,,01,\ns,4,1,mrs,mrsref,,01,\ns,4,1,mrs,mrsref,,02,\n"), sch)
    assert any("duplicate row key" in p.message for p in check(twice, sch))


def test_embedded_reference_calls_hook_with_argument(tmp_path, monkeypatch, sch, with_hook):
    loader, run, bids, _ = _ref_env(tmp_path, monkeypatch, sch, "s,4,1,mrs,svs,,01,\ns,4,1,mrs,mrsref,,01,\n")
    res = run()
    assert res.incomplete == [] and res.warnings == []
    assert loader.calls == [(4, {}), (4, {"hook_args_by_name": {"mrs": {"reference": True}}})]
    assert (bids / "sub-01/mrs/sub-01_svs.nii.gz").is_file() and (bids / "sub-01/mrs/sub-01_mrsref.nii.gz").is_file()
    ref = json.loads((bids / "sub-01/mrs/sub-01_mrsref.json").read_text())
    svs = json.loads((bids / "sub-01/mrs/sub-01_svs.json").read_text())
    assert ref["WaterSuppression"] is False and svs["WaterSuppression"] is True
    assert set(ref) <= set(svs) | {"WaterSuppression"}
    assert sorted(w for w in res.written if w.endswith(".nii.gz")) == [
        "sub-01/mrs/sub-01_mrsref.nii.gz", "sub-01/mrs/sub-01_svs.nii.gz"]


def test_separate_water_scan_is_unchanged(tmp_path, monkeypatch, sch, with_hook):
    loader, run, bids, _ = _ref_env(tmp_path, monkeypatch, sch, "s,4,1,mrs,svs,,01,\ns,7,1,mrs,mrsref,,01,\n")
    res = run()
    assert res.incomplete == [] and res.warnings == []
    assert loader.calls == [(4, {}), (7, {})]


def test_missing_reference_is_incomplete(tmp_path, monkeypatch, sch, with_hook):
    rows = ("s,5,1,mrs,svs,,01,\ns,5,1,mrs,mrsref,,01,\ns,7,1,mrs,svs,,02,\ns,7,1,mrs,mrsref,,02,\n"
            "s,8,1,mrs,svs,,03,\ns,8,1,mrs,mrsref,,03,\n")
    loader, run, bids, _ = _ref_env(tmp_path, monkeypatch, sch, *[r for r in rows.splitlines(True)])
    with pytest.raises(IncompleteError) as exc:
        run()
    assert exc.value.items == [
        (3, "sub-01/mrs/sub-01_mrsref.nii.gz", ["no water reference stored in scan 5"]),
        (5, "sub-02/mrs/sub-02_mrsref.nii.gz", ["no water reference stored in scan 7"]),
    ]
    assert not bids.exists()
    res = run(allow_incomplete=True)
    assert sorted(res.skipped) == ["sub-01/mrs/sub-01_mrsref.nii.gz", "sub-02/mrs/sub-02_mrsref.nii.gz"]
    assert "sub-01/mrs/sub-01_mrsref.nii.gz: no water reference stored in scan 5 (s)" in res.warnings
    assert (bids / "sub-03/mrs/sub-03_mrsref.nii.gz").is_file()
    assert not (bids / "sub-01/mrs/sub-01_mrsref.nii.gz").exists()
