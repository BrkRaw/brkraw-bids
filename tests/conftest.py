"""Shared test setup.

brkraw-bids hands brkraw's context map engine the same scan information brkraw's
own convert uses (``brkraw.core.layout.load_layout_info_parts``). The fake loaders
of these tests have no ParaVision files behind them, so that reader is replaced by
a fixed synthetic study/scan information.
"""

import pytest


@pytest.fixture(autouse=True)
def _synthetic_layout_info(monkeypatch):
    from brkraw.core import layout

    def info(loader, scan_id, *, root=None, reco_id=None, **kwargs):
        return {"Study": {"ID": 1}, "Subject": {"ID": "synthetic"}}, {}

    monkeypatch.setattr(layout, "load_layout_info_parts", info)
