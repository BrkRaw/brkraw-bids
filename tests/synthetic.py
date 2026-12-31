"""A small ParaVision-like study that brkraw reads and converts (no real data)."""

import struct
from pathlib import Path


def _jcamp(params):
    lines = ["##TITLE=Parameter List, ParaVision 6.0.1", "##JCAMPDX=4.24", "##DATATYPE=Parameter Values",
             "##ORIGIN=Bruker BioSpin MRI GmbH", "##OWNER=nobody"]
    lines += [f"##${key}={value}" for key, value in params]
    return "\n".join(lines + ["##END="]) + "\n"


def _s(text):
    return f"( {max(len(text) + 1, 16)} )\n<{text}>"


def _merged(params):
    return [(key, value) for key, value in dict(params).items() if value is not None]


def make_study(root, scans):
    """Write a study; ``scans`` maps scan id -> dict(method=, frames=[(group, size)], packs=, method_params=[], visu_params=[]).

    A param replaces a default of the same name; None drops it."""
    root = Path(root)
    root.mkdir(parents=True)
    (root / "subject").write_text(_jcamp([
        ("SUBJECT_name_string", _s("synthetic")), ("SUBJECT_id", _s("synthetic")), ("SUBJECT_study_name", _s("study")),
        ("SUBJECT_study_nr", "3"), ("SUBJECT_date", _s("2024-03-15T10:10:10,123-0400")),
        ("SUBJECT_type", "Quadruped"), ("SUBJECT_entry", "SUBJ_ENTRY_HeadFirst"),
        ("SUBJECT_position", "SUBJ_POS_Supine")]))
    for sid, scan in scans.items():
        method = scan.get("method", "FLASH")
        packs = scan.get("packs", 1)
        groups = ([("FG_SLICE", packs)] if packs > 1 else []) + list(scan.get("frames", []))
        count = 1
        for _, size in groups:
            count *= size
        pdir = root / str(sid) / "pdata" / "1"
        pdir.mkdir(parents=True)
        (root / str(sid) / "acqp").write_text(_jcamp([
            ("ACQ_method", _s(f"Bruker:{method}")), ("ACQ_protocol_name", _s(method)), ("ACQ_scan_name", _s(method)),
            ("ACQ_sw_version", _s("PV 6.0.1")), ("NI", "1"), ("NR", "1")]))

        def each(value):
            return f"( {packs} )\n" + " ".join([str(value)] * packs)

        (root / str(sid) / "method").write_text(_jcamp(_merged([
            ("Method", f"<Bruker:{method}>"), ("PVM_EchoTime", "10"), ("PVM_RepetitionTime", "2000"),
            ("PVM_Matrix", "( 2 )\n4 4"), ("PVM_NSPacks", str(packs)), ("PVM_SPackArrNSlices", each(1)),
            ("PVM_SPackArrSliceOrient", each("axial")), ("PVM_SPackArrSliceDistance", each(1)),
            ("PVM_SPackArrSliceGap", each(0)), ("PVM_SliceThick", "1"), *scan.get("method_params", [])])))
        (root / str(sid) / "fid").write_bytes(b"\x00" * 64)
        visu = [
            ("VisuCoreDim", "2"), ("VisuCoreSize", "( 2 )\n4 4"), ("VisuCoreDimDesc", "( 2 )\nspatial spatial"),
            ("VisuCoreFrameCount", str(count)),
            ("VisuCoreFrameType", f"( {count} )\n" + " ".join(["MAGNITUDE_IMAGE"] * count)),
            ("VisuCoreOrientation", f"( {count}, 9 )\n" + " ".join(["1 0 0 0 1 0 0 0 1"] * count)),
            ("VisuCorePosition", f"( {count}, 3 )\n" + " ".join(["-7 -5 2"] * count)),
            ("VisuSubjectType", "Quadruped"), ("VisuSubjectPosition", "Head_Supine"),
            ("VisuCoreWordType", "_16BIT_SGN_INT"), ("VisuCoreByteOrder", "littleEndian"),
            ("VisuCoreExtent", "( 2 )\n20 24"), ("VisuExperimentNumber", str(sid))]
        if groups:
            desc = " ".join(f"({size}, <{name}>, <>, 0, 0)" for name, size in groups)
            visu += [("VisuFGOrderDescDim", str(len(groups))), ("VisuFGOrderDesc", f"( {len(groups)} )\n{desc}")]
        (pdir / "visu_pars").write_text(_jcamp(_merged([*visu, *scan.get("visu_params", [])])))
        (pdir / "reco").write_text(_jcamp([("RECO_size", "( 2 )\n4 4")]))
        (pdir / "2dseq").write_bytes(struct.pack(f"<{16 * count}h", *range(16 * count)))
    return root
