import json

import pytest

import brkraw
from brkraw_bids import cli
from brkraw_bids.convert import convert

from test_cli_convert import run
from test_convert import HEAD, T1, T2, T1_REL, FakeLoader, env, sch  # noqa: F401
from test_cli_convert import env as cli_env  # noqa: F401


class SiteLoader(FakeLoader):
    def get_metadata(self, scan, reco=None, spec=None):
        meta = super().get_metadata(scan, reco, spec)
        meta.update({"InstitutionName": "Synthetic Institute", "DeviceSerialNumber": "SYN-1"})
        return meta


def sidecar(env):
    return json.loads((env.bids / T1_REL.replace(".nii.gz", ".json")).read_text())


def desc(env):
    return json.loads((env.bids / "dataset_description.json").read_text())


@pytest.fixture
def site(env, monkeypatch):
    monkeypatch.setattr(brkraw, "load", lambda path: SiteLoader())
    return env


def test_site_fields_default_omitted_and_opt_in(site):
    site.run()
    sc = sidecar(site)
    assert "InstitutionName" not in sc and "DeviceSerialNumber" not in sc
    assert sc["Manufacturer"] == "Bruker"


def test_keep_site_fields(site):
    site.run(keep_site_fields=True)
    sc = sidecar(site)
    assert sc["InstitutionName"] == "Synthetic Institute"
    assert sc["DeviceSerialNumber"] == "SYN-1"


def test_datasheet_site_value_always_written(site):
    site.sheet.write_text(
        HEAD.rstrip("\n") + ",sidecar:InstitutionName\n"
        "s,1,1,anat,T1w,,01,,12,,My Lab\n")
    site.run()
    sc = sidecar(site)
    assert sc["InstitutionName"] == "My Lab"
    assert "DeviceSerialNumber" not in sc


def test_cli_parses_new_options(cli_env, monkeypatch):
    seen = {}

    def fake(*a, **kw):
        seen.update(kw)
        raise ValueError("stop")

    monkeypatch.setattr("brkraw_bids.convert.convert", fake)
    cli_env.run("--keep-site-fields", "--license", "CC0", "--author", "A B", "--author", "C D")
    assert seen["keep_site_fields"] is True
    assert seen["license"] == "CC0"
    assert seen["authors"] == ["A B", "C D"]
    seen.clear()
    cli_env.run()
    assert seen["keep_site_fields"] is False and seen["license"] is None and seen["authors"] is None


def test_dataset_yaml_and_precedence(env):
    (env.sheet.parent / "dataset.yaml").write_text(
        "License: PDDL\nAuthors:\n  - Y One\n  - Y Two\nFunding:\n  - Grant 1\n")
    env.run()
    d = desc(env)
    assert d["License"] == "PDDL" and d["Authors"] == ["Y One", "Y Two"]
    assert d["Funding"] == ["Grant 1"]
    assert "Acknowledgements" not in d
    env2 = env.bids.parent / "bids2"
    convert(env.raw, env.sheet, env2, schema=env.sch, license="CC0", authors=["Z"])
    d2 = json.loads((env2 / "dataset_description.json").read_text())
    assert d2["License"] == "CC0" and d2["Authors"] == ["Z"] and d2["Funding"] == ["Grant 1"]


@pytest.mark.parametrize("text,needle", [
    ("Bogus: 1\n", "Bogus"),
    ("Authors: someone\n", "Authors"),
    ("BIDSVersion: '9'\n", "BIDSVersion"),
])
def test_dataset_yaml_invalid_raises_before_writing(env, text, needle):
    (env.sheet.parent / "dataset.yaml").write_text(text)
    with pytest.raises(ValueError) as exc:
        env.run()
    assert needle in str(exc.value) and "dataset.yaml" in str(exc.value)
    assert not env.bids.exists()


def test_existing_description_merge_keeps_user_keys(env):
    env.run()
    p = env.bids / "dataset_description.json"
    d = json.loads(p.read_text())
    d["Funding"] = ["Mine"]
    p.write_text(json.dumps(d))
    res = env.run(license="CC0")
    d = desc(env)
    assert d["Funding"] == ["Mine"] and d["License"] == "CC0"
    assert "dataset_description.json" in res.written
    res = env.run(license="CC0")
    assert "dataset_description.json" not in res.written
