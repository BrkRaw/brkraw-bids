"""What is left out is told: site fields, header values the image cannot show, and names in code/brkraw-bids."""

from types import SimpleNamespace

import nibabel as nib
import numpy as np
import pytest

import brkraw
import brkraw_bids.options as opt
from brkraw_bids import contextmap as cm
from brkraw_bids.paths import OPTIONS_FILE, map_file_name, spec_file_name

from test_convert import HEAD, env, sch  # noqa: F401
from test_site_fields_description import SiteLoader, sidecar

MAP = """__meta__: {category: context_map, name: mine, version: '1'}
sidecar:
  InstitutionName: {value: From My Map}
"""


@pytest.fixture
def site(env, monkeypatch):
    monkeypatch.setattr(brkraw, "load", lambda path: SiteLoader())
    return env


def told(res):
    return [w for w in res.warnings if "left out of the sidecars on purpose" in w]


def test_site_values_of_the_scan_are_told_once_per_dataset(site):
    res = site.run()
    (line,) = told(res)
    assert line.startswith("InstitutionName, DeviceSerialNumber:") and "--keep-site-fields" in line
    assert "InstitutionName" not in sidecar(site)


def test_a_site_value_of_the_context_map_is_told_and_kept_on_request(site, tmp_path):
    path = tmp_path / "mine.yaml"
    path.write_text(MAP)
    (line,) = told(site.run(context_map=path))
    assert "InstitutionName" in line and "InstitutionName" not in sidecar(site)
    res = site.run(context_map=path, keep_site_fields=True, existing="overwrite")
    assert told(res) == [] and sidecar(site)["InstitutionName"] == "From My Map"


def test_no_site_value_no_line(env):
    assert told(env.run()) == []


def test_every_header_value_is_compared_or_named_as_not_checkable():
    contents = {"qform": np.diag([2.0, 2, 2, 1]).tolist(), "sform": np.eye(4).tolist(), "time_step": 2.0,
                "slope_inter": [2.0, 1.0], "xyzt_unit": ["mm", "sec"], "dim_info": [0, 1, 2], "descrip": "abc"}
    image = nib.Nifti1Image(np.zeros((2, 2, 2, 2), dtype=np.int16), np.eye(4))
    values = {opt.HEADER: contents, "t_units": "msec"}
    left, unchecked = opt.hook_left_out(image, values)
    assert set(left) | set(unchecked) == {"t_units", *contents} - {"sform"}
    header = image.header
    header.set_qform(contents["qform"], 1)
    header.set_sform(contents["sform"], 1)
    header["pixdim"][4] = 2.0
    header.set_slope_inter(2.0, 1.0)
    header.set_xyzt_units("mm", "sec")
    header.set_dim_info(0, 1, 2)
    header["descrip"] = b"abc"
    assert opt.hook_left_out(image, values) == (["t_units"], [])
    assert opt.hook_left_out(image, {opt.HEADER: {"of_a_later_brkraw": 1}}) == ([], ["of_a_later_brkraw"])


def test_an_image_without_a_readable_header_names_every_value():
    values = {"xyz_units": "mm", opt.HEADER: {"dim_info": [0, 1, 2], "cal_max": 1.0}}
    assert opt.hook_left_out(SimpleNamespace(), values) == ([], ["xyz_units", "dim_info", "cal_max"])


OURS = [OPTIONS_FILE, "_fallback.yaml", spec_file_name("anat"), spec_file_name("func")]


@pytest.mark.parametrize("stem", [f(name.rsplit(".", 1)[0]) for name in OURS
                                  for f in (str, str.upper, str.title)] + ["source-_options", "Source-x"])
def test_a_study_never_takes_a_name_of_our_files(stem):
    name = map_file_name(stem).casefold()
    assert name not in [n.casefold() for n in OURS]
    assert name == f"source-{stem}.yaml".casefold()


def test_studies_keep_their_earlier_names_and_never_meet():
    stems = ["s", "study", "a_options", "_options", "source-_options", "_fallback", "source-source-x", "source-x"]
    assert map_file_name("s") == "s.yaml" and map_file_name("a_options") == "a_options.yaml"
    assert len({map_file_name(s).casefold() for s in stems}) == len(stems)


def test_reserved_study_names_do_not_overwrite_our_files(tmp_path):
    names = ["_options", "_Fallback", "metadata_bids_anat"]
    paths = cm.write_context_maps({n: {"__meta__": {"name": n}} for n in names}, tmp_path)
    assert [p.name for p in paths] == [f"source-{n}.yaml" for n in names]


def test_a_file_of_the_user_where_a_map_is_published_is_kept(env):
    target = env.bids / "code" / "brkraw-bids" / "s.yaml"
    target.parent.mkdir(parents=True)
    target.write_text("# mine\n")
    res = env.run()
    assert target.with_name("s.yaml.bak").read_text() == "# mine\n"
    assert any("your file is kept as code/brkraw-bids/s.yaml.bak" in w for w in res.warnings)
    again = env.run(existing="overwrite")
    assert not target.with_name("s.yaml.bak2").exists() and not [w for w in again.warnings if "your file" in w]
