"""MRS guard: a row's DataType must match the scan (offline, synthetic scans)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import brkraw
from brkraw_bids import mrs as mrs_mod
from brkraw_bids.convert import ScanMismatchError, convert

from test_convert import FakeLoader, sch  # noqa: F401
from test_mrs import HEAD

METHODS = {
    4: {"Method": "<Bruker:STEAM>", "PVM_EncSpectroscopy": "Yes"},
    5: {"Method": "<Bruker:EPI>", "PVM_EncSpectroscopy": "No"},
    6: {"Method": "<Bruker:FieldMap>"},
    7: {"Method": "<Bruker:RARE>"},
}


class ScanLoader(FakeLoader):
    def get_scan(self, scan_id):
        return SimpleNamespace(method=METHODS[scan_id])

    def get_metadata(self, scan, reco=None, spec=None):
        meta = super().get_metadata(scan, reco, spec)
        meta.update({"ResonantNucleus": "1H", "SpectrometerFrequency": 300.3,
                     "SpectralWidth": 4000.0, "EchoTime": 0.02})
        return meta


def _run(tmp_path, monkeypatch, sch, rows, **kw):  # noqa: F811
    monkeypatch.setattr(brkraw, "load", lambda path: ScanLoader())
    monkeypatch.setattr(mrs_mod, "_entry_points", lambda: [SimpleNamespace(name="mrs")])
    raw = tmp_path / "raw"
    raw.mkdir()
    sheet = tmp_path / "sheet.csv"
    sheet.write_text(HEAD + "".join(rows))
    bids = tmp_path / "bids"
    return convert(raw, sheet, bids, schema=sch, **kw), bids


@pytest.mark.parametrize("scan", [5, 6])
@pytest.mark.parametrize("allow", [False, True])
def test_mrs_row_on_imaging_scan_is_refused(tmp_path, monkeypatch, sch, scan, allow):  # noqa: F811
    rows = [f"s,{scan},1,mrs,svs,,01,\n", "s,7,1,anat,T1w,,01,\n"]
    with pytest.raises(ScanMismatchError) as exc:
        _run(tmp_path, monkeypatch, sch, rows, allow_incomplete=allow)
    msg = str(exc.value)
    assert "row 2: DataType mrs" in msg and f"scan {scan} is not single-voxel" in msg
    assert not (tmp_path / "bids").exists()


def test_anat_row_on_spectroscopy_scan_is_refused(tmp_path, monkeypatch, sch):  # noqa: F811
    with pytest.raises(ScanMismatchError) as exc:
        _run(tmp_path, monkeypatch, sch, ["s,4,1,anat,T1w,,01,\n"])
    assert "use DataType mrs" in str(exc.value)
    assert not (tmp_path / "bids").exists()


def test_matching_rows_pass(tmp_path, monkeypatch, sch):  # noqa: F811
    res, bids = _run(tmp_path, monkeypatch, sch, ["s,4,1,mrs,svs,,01,\n", "s,7,1,anat,T1w,,01,\n"])
    assert (bids / "sub-01/mrs/sub-01_svs.nii.gz").is_file()
    assert "sub-01/anat/sub-01_T1w.nii.gz" in res.written
