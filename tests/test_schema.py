import copy
import warnings

import pytest

from brkraw_bids.schema import load_bids_schema, BidsSchema


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


def test_versions(sch):
    assert sch.schema_version and sch.bids_version


def test_entity_order(sch):
    order = sch.entity_order()
    assert order[0] == "sub"
    assert order.index("sub") < order.index("ses") < order.index("task") < order.index("acq")
    assert order.index("acq") < order.index("run") < order.index("echo")


def test_anat_t1w_entities(sch):
    allowed = sch.allowed_entities("anat", "T1w")
    assert allowed["sub"] == "required"
    assert allowed["ses"] == "optional"
    assert "acq" in allowed and "run" in allowed
    assert "task" not in allowed or allowed["task"] != "required"


def test_func_bold_requires_task(sch):
    assert sch.allowed_entities("func", "bold")["task"] == "required"
    with pytest.raises(ValueError, match="task"):
        sch.build_filename({"sub": "01"}, "bold", ".nii.gz", "func")


def test_bad_label(sch):
    with pytest.raises(ValueError, match="sub"):
        sch.build_filename({"sub": "a_b"}, "T1w", ".nii.gz", "anat")
    with pytest.raises(ValueError, match="run"):
        sch.check_label("run", "x1")


def test_unknown_entity(sch):
    with pytest.raises(ValueError, match="bogus"):
        sch.build_filename({"sub": "01", "bogus": "1"}, "T1w", ".nii.gz", "anat")


def test_not_allowed_entity(sch):
    with pytest.raises(ValueError, match="dir"):
        sch.build_filename({"sub": "01", "dir": "AP"}, "T1w", ".nii.gz", "anat")


def test_unknown_datatype_suffix(sch):
    assert sch.is_known("anat", "T1w")
    assert not sch.is_known("anat", "nonsense")
    assert not sch.is_known("nodatatype", "T1w")
    with pytest.raises(ValueError):
        sch.build_filename({"sub": "01"}, "nonsense", ".nii", "anat")


def test_dict_order_does_not_matter(sch):
    a = sch.build_filename({"run": 1, "acq": "x", "sub": "01", "ses": "a"}, "T1w", ".nii.gz", "anat")
    b = sch.build_filename({"sub": "01", "ses": "a", "acq": "x", "run": 1}, "T1w", ".nii.gz", "anat")
    assert a == b == "sub-01_ses-a_acq-x_run-1_T1w.nii.gz"


def test_empty_values_omitted(sch):
    name = sch.build_filename({"sub": "01", "ses": None, "acq": ""}, "T1w", ".nii", "anat")
    assert name == "sub-01_T1w.nii"


def test_out_of_range_version_warns(sch):
    raw = copy.deepcopy(sch._raw)
    raw["bids_version"] = "9.9.9"
    with pytest.warns(UserWarning, match="outside the tested range"):
        BidsSchema(raw)


def test_default_schema_load_is_silent(caplog):
    import logging
    from brkraw_bids.schema import load_bids_schema
    with caplog.at_level(logging.DEBUG):
        load_bids_schema()
    assert not [r for r in caplog.records if "schema path" in r.getMessage().lower()]


def test_func_bold_repetition_time_excludes_volume_timing(sch):
    ents = {"sub": "01", "task": "rest"}
    got = sch.required_sidecar_fields("func", "bold", entities=ents, sidecar={"RepetitionTime": 2.0})
    assert "RepetitionTime" in got or "VolumeTiming" not in got
    assert "VolumeTiming" not in got
    assert "TaskName" in got


def test_func_bold_neither_applies_both_rules(sch):
    got = sch.required_sidecar_fields("func", "bold", entities={"sub": "01", "task": "rest"}, sidecar={})
    assert "RepetitionTime" in got and "VolumeTiming" in got


def test_fmap_phasediff_echo_times(sch):
    got = sch.required_sidecar_fields("fmap", "phasediff", entities={"sub": "01"}, sidecar={})
    assert "EchoTime1" in got and "EchoTime2" in got


def test_unknown_selector_skips_rule():
    raw = {
        "rules": {"sidecars": {"g": {"r": {"selectors": ["bogus(1)"], "fields": {"K": "required"}},
                                     "s": {"selectors": ["suffix == 'x'"], "fields": {"J": "required"}}}},
                  "modalities": {}},
        "objects": {"metadata": {"K": {"name": "K"}, "J": {"name": "J"}}},
    }
    s = BidsSchema.__new__(BidsSchema)
    s._raw = raw
    assert s.required_sidecar_fields("d", "x") == ["J"]
    assert s.required_sidecar_fields("d", "y") == []


def test_sidecar_selector_without_sidecar_skips(sch):
    got = sch.required_sidecar_fields("func", "bold", entities={"sub": "01", "task": "rest"})
    assert "VolumeTiming" not in got and "RepetitionTime" not in got
