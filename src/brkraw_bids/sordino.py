"""SORDINO and ZTE scans: a series without NPro."""

from __future__ import annotations

from typing import Any, Optional

from .mrs import _param, _text

__all__ = ["lacks_npro"]


def _number(params: Any, key: str) -> Optional[float]:
    try:
        return float(_text(_param(params, key)))
    except ValueError:
        return None


def lacks_npro(loader: Any, scan_id: int) -> bool:
    """Whether the scan is a SORDINO or ZTE series whose volume TR cannot be computed for want of NPro."""
    try:
        params = loader.get_scan(scan_id).method
        name = _text(_param(params, "Method")).lower()
    except Exception:
        return False
    if "sordino" not in name and "zte" not in name:
        return False
    volumes, spokes = _number(params, "PVM_NRepetitions"), _number(params, "NPro")
    return volumes is not None and volumes > 1 and not (spokes is not None and spokes > 0)
