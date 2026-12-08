"""MRS support helpers: detect the ``mrs`` converter hook of brkraw-mrs.

brkraw-bids never encodes NIfTI-MRS itself; the image of an ``mrs`` row is
the one the converter hook named ``mrs`` writes.
"""

from __future__ import annotations

import importlib.metadata
import re

__all__ = ["HOOK_GROUP", "HOOK_NAME", "MISSING_HOOK_MESSAGE", "is_mrs_row", "mrs_hook_installed", "scan_datatype_error"]

HOOK_GROUP = "brkraw.converter_hook"
HOOK_NAME = "mrs"
MISSING_HOOK_MESSAGE = (
    "MRS conversion needs the converter hook 'mrs' of brkraw-mrs, which is not installed: "
    "pip install brkraw-mrs, then brkraw hook install mrs"
)


def _entry_points():
    return importlib.metadata.entry_points(group=HOOK_GROUP)


def mrs_hook_installed() -> bool:
    """True when a converter hook entry point named ``mrs`` is installed."""
    try:
        points = _entry_points()
    except Exception:
        return False
    return any(getattr(ep, "name", None) == HOOK_NAME for ep in points)


def is_mrs_row(row) -> bool:
    return row.datatype == "mrs"


_SVS_METHOD = re.compile(r"(?i)PRESS|STEAM|SLASER")


def _param(params, key):
    for getter in (lambda: params.get(key), lambda: params[key], lambda: getattr(params, key)):
        try:
            value = getter()
        except Exception:
            continue
        if value is not None:
            return value
    return None


def _text(value) -> str:
    while isinstance(value, (list, tuple)) and value:
        value = value[0]
    return str(value if value is not None else "").strip().strip("<>")


def scan_datatype_error(row, method) -> "str | None":
    """Why the row's DataType does not match the scan, or None when it does.

    ``method`` is the scan's method parameter file. A single-voxel spectroscopy scan has
    PVM_EncSpectroscopy Yes and a PRESS, STEAM or SLASER method (the bids-mrs rule selector).
    """
    name = _text(_param(method, "Method"))
    spec = _text(_param(method, "PVM_EncSpectroscopy"))
    is_svs = spec == "Yes" and bool(_SVS_METHOD.search(name))
    scan = row.key[1]
    if row.datatype == "mrs":
        if not is_svs:
            return (f"row {row.number}: DataType mrs but scan {scan} is not single-voxel spectroscopy "
                    f"(Method {name or 'unknown'}, PVM_EncSpectroscopy {spec or 'No'})")
    elif row.datatype and row.datatype != "extra" and spec == "Yes":
        return (f"row {row.number}: DataType {row.datatype} but scan {scan} is a spectroscopy scan "
                f"(Method {name or 'unknown'}, PVM_EncSpectroscopy Yes); use DataType mrs")
    return None


def _has_value(value) -> bool:
    if value is None:
        return False
    try:
        return len(value) > 0
    except TypeError:
        return True


FID_REFSCAN = "fid_refscan.64"


def stored_reference(loader, scan: int, reco: "int | None") -> bool:
    """Whether the scan stores a water reference.

    A reference is stored when PVM_RefScanYN is not No and the scan holds method PVM_RefScan or
    pdata/<reco>/fid_refscan.64 (the same order the ``mrs`` hook reads them).
    """
    scan_obj = loader.get_scan(scan)
    method = scan_obj.method
    if _text(_param(method, "PVM_RefScanYN")).lower() == "no":
        return False
    has_method = _has_value(_param(method, "PVM_RefScan"))
    reco_obj = None
    has_fid = False
    try:
        recos = scan_obj.avail
        rid = reco if reco is not None else (sorted(recos)[0] if recos else None)
        if rid is not None:
            reco_obj = scan_obj.get_reco(rid)
            has_fid = FID_REFSCAN in reco_obj.listdir()
    except Exception:
        reco_obj, has_fid = None, False
    if not (has_method or has_fid):
        return False
    return True
