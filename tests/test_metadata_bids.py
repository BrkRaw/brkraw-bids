"""Synthetic-fixture tests for the brkraw-bids metadata specs, rules and transforms.

Fixtures are parameter mappings written here (no file of any real dataset);
they hold only the parameters the specs read, with the values of the
ParaVision 360 sample scans (RARE, DtiEpi, EPI) described in the work item.

A spec field that cannot be derived is mapped to ``None`` by the remapper; the
"omitted" assertions below accept an absent key or ``None`` (the converter
drops them).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from brkraw.specs.remapper import load_spec, map_parameters
from brkraw.specs.rules.logic import select_rule_use

PKG = Path(__file__).resolve().parents[1] / "src" / "brkraw_bids"
SPECS = PKG / "specs"


def _visu(**over):
    base = {
        "VisuStation": "<BioSpec 70/30 USR>",
        "VisuSystemOrderNumber": "<SYN-0001>",
        "VisuAcqSoftwareVersion": "<PV-360.1.1>",
        "VisuAcqImagingFrequency": 300.3196,
        "VisuCoilReceiveName": "<Synthetic RX>",
        "VisuCoilTransmitName": "<Synthetic TX>",
        "VisuInstitution": "<Synthetic Institute>",
        "VisuAcquisitionProtocol": "<Synthetic Protocol>",
        "VisuAcqPartialFourier": [1, 1],
        "VisuCoreDim": 2,
    }
    base.update(over)
    return base


def _source(method, acqp, visu):
    return {"method": method, "acqp": acqp, "visu_pars": {1: visu}}


@pytest.fixture
def anat():
    return _source(
        {"Method": "<Bruker:RARE>", "PVM_EchoTime": 8.0, "PVM_NRepetitions": 1},
        {"ACQ_dim": 2, "ACQ_protocol_name": "<fallback>", "PULPROG": "<RARE.ppg>"},
        _visu(
            VisuAcqEchoTime=24.0,
            VisuAcqRepetitionTime=10000.0,
            VisuAcqFlipAngle=82.7533316687104,
        ),
    )


@pytest.fixture
def dwi():
    return _source(
        {
            "Method": "<Bruker:DtiEpi>",
            "PVM_EchoTime": 0.33,
            "PVM_DwNDiffDir": 30,
            "PVM_NRepetitions": 1,
            "PVM_EpiEchoSpacing": 0.33,
            "PVM_EncPpi": [1, 1],
            "PVM_EpiNShots": 4,
            "PVM_Matrix": [110, 100],
        },
        {"ACQ_dim": 2, "PULPROG": "<DtiEpi.ppg>"},
        _visu(
            VisuAcqEchoTime=22.5113,
            VisuAcqRepetitionTime=3000.0,
            VisuAcqFlipAngle=90.0,
            VisuAcqPartialFourier=[1, 1.6],
            VisuAcqGradEncoding=["read_enc", "phase_enc"],
            VisuCoreSize=[110, 100],
        ),
    )


@pytest.fixture
def func():
    return _source(
        {
            "Method": "<Bruker:EPI>",
            "PVM_EchoTime": 0.3129,
            "PVM_NRepetitions": 200,
            "PVM_DummyScans": 2,
            "PVM_EpiEchoSpacing": 0.3129,
            "PVM_EncPpi": [1, 2],
            "PVM_EpiNShots": 1,
            "PVM_Matrix": [80, 60],
        },
        {"ACQ_dim": 2, "PULPROG": "<EPI.ppg>"},
        _visu(
            VisuAcqEchoTime=15.0,
            VisuAcqRepetitionTime=1500.0,
            VisuAcqFlipAngle=70.0,
            VisuAcqGradEncoding=["read_enc", "phase_enc"],
            VisuCoreSize=[80, 60],
        ),
    )


def _map(name, source):
    spec, transforms = load_spec(SPECS / f"metadata_bids_{name}.yaml", validate=True)
    return map_parameters(source, spec, transforms, context={"scan_id": 1, "reco_id": 1})


def _absent(meta, *keys):
    for key in keys:
        assert meta.get(key) is None, key


COMMON_ALWAYS_OMITTED = (
    "ScanningSequence",
    "SequenceVariant",
    "PhaseEncodingDirection",
    "SliceEncodingDirection",
    "MultibandAccelerationFactor",
    "SliceTiming",
    "VolumeTiming",
    "AcquisitionDuration",
)


def _check_common(meta):
    assert meta["Manufacturer"] == "Bruker"
    assert meta["ManufacturersModelName"] == "BioSpec 70/30 USR"
    assert meta["DeviceSerialNumber"] == "SYN-0001"
    assert meta["SoftwareVersions"] == "PV-360.1.1"
    assert meta["MagneticFieldStrength"] == 7.0
    assert meta["ReceiveCoilName"] == "Synthetic RX"
    _absent(meta, "ImagingFrequency", "TransmitCoilName")
    assert meta["InstitutionName"] == "Synthetic Institute"
    assert meta["SequenceName"] == "Synthetic Protocol"
    _absent(meta, *COMMON_ALWAYS_OMITTED)
    _absent(meta, "InversionTime")


def test_anat(anat):
    meta = _map("anat", anat)
    _check_common(meta)
    assert meta["PulseSequenceDetails"] == "RARE"
    assert meta["EchoTime"] == pytest.approx(0.024, rel=1e-9)
    assert meta["RepetitionTime"] == pytest.approx(10.0, rel=1e-9)
    assert meta["FlipAngle"] == pytest.approx(82.7533316687104, rel=1e-9)
    assert meta["MRAcquisitionType"] == "2D"
    _absent(meta, "EchoTrainLength", "PartialFourier", "ParallelReductionFactorInPlane")
    _absent(meta, "EffectiveEchoSpacing", "TotalReadoutTime", "NumberShots", "TaskName")


def test_anat_3d_and_inversion_time(anat):
    anat["visu_pars"][1]["VisuCoreDim"] = 3
    anat["visu_pars"][1]["VisuAcqInversionTime"] = 1500.0
    meta = _map("anat", anat)
    assert meta["MRAcquisitionType"] == "3D"
    assert meta["InversionTime"] == pytest.approx(1.5, rel=1e-9)
    anat["visu_pars"][1]["VisuAcqInversionTime"] = 0.0
    _absent(_map("anat", anat), "InversionTime")


def test_dwi(dwi):
    meta = _map("dwi", dwi)
    _check_common(meta)
    assert meta["PulseSequenceDetails"] == "DtiEpi"
    assert meta["EchoTime"] == pytest.approx(0.0225113, rel=1e-9)
    assert meta["MRAcquisitionType"] == "2D"
    assert meta["PartialFourier"] == pytest.approx(0.625, rel=1e-9)
    assert meta["NumberShots"] == 4
    assert meta["EffectiveEchoSpacing"] == pytest.approx(0.0000825, rel=1e-9)
    assert meta["TotalReadoutTime"] == pytest.approx(0.0081675, rel=1e-9)
    _absent(meta, "ParallelReductionFactorInPlane", "bval", "bvec", "TaskName")


def test_func(func):
    meta = _map("func", func)
    _check_common(meta)
    assert meta["PulseSequenceDetails"] == "EPI"
    assert meta["EchoTime"] == pytest.approx(0.015, rel=1e-9)
    assert meta["RepetitionTime"] == pytest.approx(1.5, rel=1e-9)
    assert meta["ParallelReductionFactorInPlane"] == 2
    assert meta["NumberOfVolumesDiscardedByScanner"] == 2
    assert meta["NumberShots"] == 1
    assert meta["EffectiveEchoSpacing"] == pytest.approx(0.00015645, rel=1e-9)
    assert meta["TotalReadoutTime"] == pytest.approx(0.00923055, rel=1e-9)
    assert meta["MRAcquisitionType"] == "2D"
    _absent(meta, "PartialFourier", "TaskName")


def test_func_dummy_scans_zero_is_written(func):
    func["method"]["PVM_DummyScans"] = 0
    assert _map("func", func)["NumberOfVolumesDiscardedByScanner"] == 0


def test_epi_fields_omitted_without_echo_spacing(func):
    del func["method"]["PVM_EpiEchoSpacing"]
    meta = _map("func", func)
    _absent(meta, "EffectiveEchoSpacing", "TotalReadoutTime")


def test_echo_time_never_from_pvm_echotime(anat):
    anat["method"]["PVM_EchoTime"] = 99.0
    assert _map("anat", anat)["EchoTime"] == pytest.approx(0.024, rel=1e-9)
    del anat["visu_pars"][1]["VisuAcqEchoTime"]
    _absent(_map("anat", anat), "EchoTime")


def test_multi_echo_stays_a_list(anat):
    anat["visu_pars"][1]["VisuAcqEchoTime"] = [5.0, 10.0]
    assert _map("anat", anat)["EchoTime"] == pytest.approx([0.005, 0.01], rel=1e-9)


def test_sequence_name_fallback_and_missing_coils(anat):
    del anat["visu_pars"][1]["VisuAcquisitionProtocol"]
    del anat["visu_pars"][1]["VisuCoilReceiveName"]
    del anat["visu_pars"][1]["VisuCoilTransmitName"]
    meta = _map("anat", anat)
    assert meta["SequenceName"] == "fallback"
    _absent(meta, "ReceiveCoilName")


@pytest.mark.parametrize(
    "freq, tesla",
    [(300.3196, 7.0), (400.13, 9.4), (250.0, 5.9), (200.0, 4.7)],
)
def test_field_strength_snapping(anat, freq, tesla):
    anat["visu_pars"][1]["VisuAcqImagingFrequency"] = freq
    assert _map("anat", anat)["MagneticFieldStrength"] == tesla


def test_task_name_transform_and_empty():
    _, transforms = load_spec(SPECS / "metadata_bids_func.yaml")
    assert transforms["task_name"]("rest") == "rest"
    assert transforms["task_name"]("") is None
    assert transforms["task_name"](None) is None


def test_transforms_direct():
    _, t = load_spec(SPECS / "metadata_bids_func.yaml")
    assert t["partial_fourier_fraction"]([1, 1]) is None
    assert t["partial_fourier_fraction"]([1, 1.6]) == pytest.approx(0.625)
    assert t["parallel_factor_in_plane"]([1, 1]) is None
    assert t["parallel_factor_in_plane"]([1, 2]) == 2
    assert t["pulprog_name"]("<EPI.ppg>") == "EPI"
    assert t["method_name"]("<Bruker:DtiEpi>") == "DtiEpi"
    assert t["ms_to_s_positive"](-1) is None
    assert t["total_readout_time"](
        0.3129, [1, 2], 1, ["read_enc", "phase_enc"], [80, 60], None
    ) == pytest.approx(0.00923055, rel=1e-9)
    # phase size falls back to PVM_Matrix when VisuCoreSize is missing
    assert t["total_readout_time"](
        0.3129, [1, 2], 1, ["read_enc", "phase_enc"], None, [80, 60]
    ) == pytest.approx(0.00923055, rel=1e-9)
    # phase axis unknown: not derivable
    assert t["total_readout_time"](0.3129, [1, 2], 1, None, [80, 60], None) is None


def test_manifest_lists_existing_files():
    manifest = yaml.safe_load((PKG / "brkraw_hook.yaml").read_text(encoding="utf-8"))
    for key in ("specs", "rules", "transforms"):
        assert manifest[key]
        for rel in manifest[key]:
            assert (PKG / rel).is_file(), rel
    assert {Path(p).name for p in manifest["specs"]} == {
        "metadata_bids_common.yaml",
        "metadata_bids_anat.yaml",
        "metadata_bids_dwi.yaml",
        "metadata_bids_func.yaml",
        "metadata_bids_mrs.yaml",
    }


def _selected(source):
    data = yaml.safe_load((PKG / "rules" / "bids.yaml").read_text(encoding="utf-8"))
    rules = []
    for rule in data["metadata_spec"]:
        spec_path = SPECS / f"{rule['use']}.yaml"
        _, transforms = load_spec(spec_path)
        rule = dict(rule)
        rule["__spec_path__"] = spec_path
        rule["__transforms__"] = transforms
        rules.append(rule)
    chosen = select_rule_use(source, rules, base=PKG)
    return None if chosen is None else Path(chosen).stem


def test_rule_selection(anat, dwi, func):
    assert _selected(func) == "metadata_bids_func"
    assert _selected(dwi) == "metadata_bids_dwi"
    assert _selected(anat) == "metadata_bids_anat"


def test_rule_selection_edges(func, anat):
    # EPI with a single repetition is not func; it falls back to anat
    func["method"]["PVM_NRepetitions"] = 1
    assert _selected(func) == "metadata_bids_anat"
    # a 3D image of another method is anat
    anat["acqp"]["ACQ_dim"] = 3
    anat["method"]["Method"] = "<Bruker:FLASH>"
    assert _selected(anat) == "metadata_bids_anat"
    # no spatial image: no spec
    anat["acqp"]["ACQ_dim"] = 1
    assert _selected(anat) is None


def test_shipped_spec_keys_are_bids_schema_metadata():
    from bidsschematools.schema import load_schema

    names = {v["name"] for v in load_schema().objects.metadata.values()}
    for path in sorted(SPECS.glob("*.yaml")):
        spec = yaml.safe_load(path.read_text()) or {}
        bad = [k for k in spec if not k.startswith("__") and k not in names]
        assert not bad, f"{path.name}: non-schema keys {bad}"
