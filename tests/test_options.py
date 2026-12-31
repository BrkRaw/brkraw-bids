"""Conversion options of brkraw: preset files, option: columns, identity (real brkraw on a synthetic study)."""

import gzip
import json
import warnings
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from brkraw.cli.main import main as brkraw_main
from brkraw.specs.context_map import load_context_map

import brkraw_bids.options as opt
from brkraw_bids.convert import IncompleteError, convert
from brkraw_bids.datasheet import read_datasheet
from brkraw_bids.plan import PlanError, load_state
from brkraw_bids.schema import load_bids_schema

import baseline
from synthetic import make_study

HEAD = "Source,ScanID,RecoID,DataType,Suffix,Convert,sub,echo"
T1, MGE, T2, EPI = "s,1,1,anat,T1w,yes,01,", "s,2,1,extra,mge,yes,02,", "s,3,1,anat,T2w,yes,03,", "s,4,1,extra,epi,yes,04,"
T1_REL, MGE_REL = "sub-01/anat/sub-01_T1w.nii.gz", "sub-02/extra/sub-02_mge.nii.gz"
EPI_REL = "sub-04/extra/sub-04_epi.nii.gz"
T2_RELS = [f"sub-03/anat/sub-03_chunk-{n}_T2w.nii.gz" for n in (1, 2)]
OPTIONS = "code/brkraw-bids/_options.yaml"


@pytest.fixture(autouse=True)
def _synthetic_layout_info(monkeypatch, tmp_path):
    """The real scan information (conftest replaces it) and a config folder of its own."""
    for name in ("BRKRAW_CONVERT_SPACE", "BRKRAW_CONVERT_OVERRIDE_SUBJECT_POSE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BRKRAW_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


@pytest.fixture(scope="module")
def raw(tmp_path_factory):
    root = tmp_path_factory.mktemp("data") / "raw"
    make_study(root / "s", {
        1: {},
        2: {"method": "MGE", "frames": [("FG_ECHO", 2), ("FG_CYCLE", 3)]},
        3: {"method": "RARE", "packs": 2},
        4: {"method": "EPI", "frames": [("FG_CYCLE", 5)]},
        5: {"method": "DtiEpi", "frames": [("FG_DIFFUSION", 3)], "method_params": [("PVM_DwNDiffDir", "3")]},
        6: {"method": "PRESS"},
        7: {"method": "RARE", "packs": 2, "frames": [("FG_CYCLE", 3)]},
    })
    return root


class Env:
    def __init__(self, tmp, raw, sch):
        self.tmp, self.raw, self.sch = tmp, raw, sch
        self.path, self.bids = tmp / "sheet.csv", tmp / "bids"

    def sheet(self, *rows, head=HEAD):
        self.path.write_text("\n".join([head, *rows]) + "\n")

    def preset(self, data, name="p.yaml"):
        path = self.tmp / name
        path.write_text(data if isinstance(data, str) else yaml.safe_dump(data))
        return path

    def run(self, **kw):
        return convert(self.raw, self.path, self.bids, schema=self.sch, **kw)

    def errors(self, **kw):
        with pytest.raises(PlanError) as exc:
            self.run(**kw)
        assert not self.bids.exists()
        return "\n".join(str(p) for p in exc.value.problems)

    def core(self, scan, *flags):
        """Files of ``brkraw convert`` for one scan, in order."""
        out = self.tmp / f"core-{len(list(self.tmp.glob('core-*')))}"
        assert brkraw_main(["convert", str(self.raw / "s"), "-s", str(scan), "-r", "1", "--no-context-map",
                            "-o", f"{out}/", *map(str, flags)]) == 0
        return sorted(out.rglob("*.nii.gz"))


@pytest.fixture
def env(tmp_path, raw, sch):
    return Env(tmp_path, raw, sch)


def nii(path):
    return gzip.decompress(Path(path).read_bytes())


def images(root):
    return {p.relative_to(root).as_posix(): nii(p) for p in root.rglob("*.nii.gz")}


def statuses(res):
    return [i.status for i in res.items]


# ---------------------------------------------------------------- the image of brkraw convert (B3)

CASES = [
    (1, {"space": "raw"}, ["--space", "raw"]),
    (1, {"space": "scanner"}, ["--space", "scanner"]),
    (1, {"override_subject_pose": "Head_Prone"}, ["--override-subject-pose", "Head_Prone"]),
    (1, {"override_subject_type": "Biped"}, ["--override-subject-type", "Biped"]),
    (1, {"override-subject-pose": "Foot_Left", "override_subject_type": "Phantom"},
     ["-P", "Foot_Left", "-T", "Phantom"]),
    (2, {"flatten_fg": True}, ["--flatten-fg"]),
    (2, {"axis": "echo", "frames": 1}, ["--axis", "echo", "--frames", "1"]),
    (2, {"axis": 4, "frames": [2, 0]}, ["--axis", "4", "--frames", "2,0"]),
    (4, {"frames": "1:3"}, ["--frames", "1:3"]),
    (4, {"cycle_index": 1, "cycle_count": 2}, ["--cycle-index", "1", "--cycle-count", "2"]),
    (4, {"cycle_count": 2}, ["--cycle-count", "2"]),
    (1, {"xyz_units": "micron", "t_units": "msec"}, ["--xyz-units", "micron", "--t-units", "msec"]),
    (4, {"flatten_fg": False}, []),
]
ROWS = {1: (T1, T1_REL), 2: (MGE, MGE_REL), 4: (EPI, EPI_REL)}


@pytest.mark.parametrize("scan,options,flags", CASES)
def test_image_equals_brkraw_convert(env, scan, options, flags):
    row, rel = ROWS[scan]
    env.sheet(row)
    env.run(presets=[env.preset({"options": options})])
    (want,) = env.core(scan, *flags)
    assert nii(env.bids / rel) == nii(want)
    if flags:
        (plain,) = env.core(scan)
        assert nii(want) != nii(plain)


@pytest.mark.parametrize("name", ["header", "override_header"])
def test_header_values(env, name):
    values = {"descrip": "made by a test", "cal_max": 12.5, "qform_code": 2, "pixdim": [1.0, 2.0, 3.0]}
    path = env.preset(values, "h.yaml")
    env.sheet(T1)
    res = env.run(presets=[env.preset({"options": {name: "h.yaml" if name == "header" else values}})])
    (want,) = env.core(1, "--header", path)
    assert nii(env.bids / T1_REL) == nii(want) and b"made by a test" in nii(want)
    # brkraw uses qform_code only together with qform: told, not dropped in silence
    assert [w for w in res.warnings if "does not carry" in w and "carry qform_code as given" in w] == res.warnings != []


def test_slice_packs_follow_the_option(env):
    env.sheet(T2)
    env.run(presets=[env.preset({"options": {"override_subject_pose": "Head_Prone"}})])
    want = env.core(3, "-P", "Head_Prone")
    assert len(want) == 2 and [nii(env.bids / r) for r in T2_RELS] == [nii(p) for p in want]


def test_without_options_the_image_is_brkraws_default(env):
    env.sheet(T1, T2)
    res = env.run()
    assert nii(env.bids / T1_REL) == nii(env.core(1)[0])
    assert [nii(env.bids / r) for r in T2_RELS] == [nii(p) for p in env.core(3)]
    assert res.options == {} and res.presets == [] and res.warnings == []
    assert not (env.bids / OPTIONS).exists()
    for rec in load_state(env.bids)["outputs"].values():
        assert not {"options", "options_when", "split"} & set(rec)


@pytest.mark.parametrize("name", ["plain", "map"])
def test_without_options_every_file_equals_the_one_of_0_1_2rc1(tmp_path, monkeypatch, sch, name):
    if sch.schema_version != baseline.SCHEMA_VERSION:
        pytest.skip(f"the list was made with BIDS schema {baseline.SCHEMA_VERSION}, here is {sch.schema_version}")
    baseline.portable(monkeypatch, tmp_path)
    root = baseline.write_dataset(tmp_path, name == "map")
    assert baseline.file_hashes(root, tmp_path) == baseline.HASHES[name]


# ---------------------------------------------------------------- converter hooks (B3, B7)

def _hooks(monkeypatch, tmp_path):
    import brkraw.core.entrypoints as points
    import brkraw.specs.hook.logic as logic
    from nibabel.nifti1 import Nifti1Image

    def dti(scan, dataobj, affine, **kwargs):
        """Like brkraw-dti: b-vectors in the frame of the written affine."""
        image = Nifti1Image(dataobj[0], affine[0])
        save = image.to_filename

        def to_filename(name):
            save(name)
            stem = str(name)[: -len(".nii.gz")]
            np.savetxt(stem + ".bvec", np.sign(np.asarray(affine[0])[:3, :3]), fmt="%.6f")
            np.savetxt(stem + ".bval", np.zeros((1, 3)), fmt="%.0f")

        image.to_filename = to_filename
        return image

    def mrs_data(self, reco_id=None, reference=False):
        return np.full((1, 1, 1, 8), 2 if reference else 1, dtype="complex64")

    def mrs_affine(self, reco_id=None, *, space=None, override_subject_type=None, override_subject_pose=None,
                   decimals=None):
        return np.eye(4)

    def mrs(self, dataobj, affine, **kwargs):
        return Nifti1Image(dataobj[0], affine[0])

    hooks = {"dti": {"convert": dti}, "mrs": {"get_dataobj": mrs_data, "get_affine": mrs_affine, "convert": mrs}}
    entries = [SimpleNamespace(name=n, load=lambda h=h: h) for n, h in hooks.items()]

    def listed(group, name=None):
        return [e for e in entries if name is None or e.name == name]

    monkeypatch.setattr(points, "list_entry_points", listed)
    monkeypatch.setattr(logic, "list_entry_points", listed)
    monkeypatch.setattr("brkraw_bids.mrs._entry_points", lambda: entries)
    rules = tmp_path / "config" / "rules"
    rules.mkdir(parents=True)

    def rule(name, method):
        return {"name": f"{name}-hook", "use": name, "if": {"regex": ["$m", method]},
                "when": {"m": {"sources": [{"file": "method", "key": "Method"}]}}}

    (rules / "hooks.yaml").write_text(yaml.safe_dump({"converter_hook": [rule("dti", "DtiEpi"), rule("mrs", "PRESS")]}))


DWI, DWI_REL = "s,5,1,dwi,dwi,yes,05,", "sub-05/dwi/sub-05_dwi.nii.gz"


def test_b_vectors_and_hook_arguments_equal_brkraw_convert(env, monkeypatch):
    _hooks(monkeypatch, env.tmp)
    env.sheet(DWI)
    env.run(presets=[env.preset({"options": {"override_subject_pose": "Head_Prone",
                                             "hook_args_by_name": {"dti": {"flip_y": True}}}})])
    (want,) = env.core(5, "-P", "Head_Prone", "-H", "dti:flip_y=true")
    (supine,) = env.core(5)

    def vectors(path):
        return Path(str(path)[: -len(".nii.gz")] + ".bvec").read_text()

    assert nii(env.bids / DWI_REL) == nii(want) != nii(env.core(5, "-P", "Head_Prone")[0])
    assert vectors(env.bids / DWI_REL) == vectors(want) != vectors(supine)


def test_hook_arguments_merge_over_every_level_and_spelling(env, monkeypatch):
    _hooks(monkeypatch, env.tmp)
    env.sheet(DWI + ",brkraw-dti:flip_x=true", head=HEAD + ",option:hook_arg")
    env.run(presets=[env.preset({"options": {"hook_args_by_name": {"dti": {"flip_x": False, "flip_z": True}}}})])
    assert load_state(env.bids)["outputs"][DWI_REL]["options"] == {
        "hook_args_by_name": {"dti": {"flip_x": True, "flip_z": True}}}
    assert nii(env.bids / DWI_REL) == nii(env.core(5, "-H", "dti:flip_x=true", "-H", "dti:flip_z=true")[0])


def test_selected_frames_of_dwi_tell_about_the_b_values(env, monkeypatch):
    _hooks(monkeypatch, env.tmp)
    env.sheet(DWI)
    res = env.run(presets=[env.preset({"options": {"frames": "0:2"}})])
    assert any("2 volume(s) but 3 b-values" in w for w in res.warnings)


@pytest.fixture
def mrs(env, monkeypatch):
    _hooks(monkeypatch, env.tmp)
    monkeypatch.setattr("brkraw_bids.convert.scan_datatype_error", lambda row, method: None)
    env.sheet(T1, "s,6,1,mrs,svs,yes,06,")

    def run(options):
        return env.run(presets=[env.preset({"select": [{"when": {"ScanID": 6}, "options": options}]})],
                       allow_incomplete=True)

    return run


MRS_REL = "sub-06/mrs/sub-06_svs.nii.gz"

# every option of B3 on every kind of scan of B7: option -> what is given and the flags of brkraw convert
KINDS = {  # kind -> scan, rows, frame axis, hook argument, images
    "image": (2, [MGE], "echo", "dti:flip_y=true", "*.nii.gz"),
    "slice packs": (7, ["s,7,1,anat,T2w,yes,07,"], "cycle", "dti:flip_y=true", "*.nii.gz"),
    "b-vectors": (5, [DWI], "diffusion", "dti:flip_y=true", "*.nii.gz"),
    "mrs": (6, ["s,6,1,mrs,svs,yes,06,"], "3", "mrs:reference=true", "*svs.nii.gz"),
    "embedded reference": (6, ["s,6,1,mrs,svs,yes,06,", "s,6,1,mrs,mrsref,yes,06,"], "3", "mrs:x=1", "*mrsref.nii.gz"),
}
EVERY = {
    "space": ({"space": "scanner"}, "--space scanner"),
    "override_subject_type": ({"override_subject_type": "Biped"}, "--override-subject-type Biped"),
    "override_subject_pose": ({"override_subject_pose": "Head_Prone"}, "--override-subject-pose Head_Prone"),
    "flatten_fg": ({"flatten_fg": True}, "--flatten-fg"),
    "axis": ({"axis": "AXIS", "frames": 1}, "--axis AXIS --frames 1"),
    "frames": ({"axis": "AXIS", "frames": "0:1"}, "--axis AXIS --frames 0:1"),
    "cycle_index": ({"cycle_index": 1}, "--cycle-index 1"),
    "cycle_count": ({"cycle_index": 0, "cycle_count": 2}, "--cycle-index 0 --cycle-count 2"),
    "hook arguments": ({"hook_arg": "HOOK"}, "--hook-arg HOOK"),
    "header values": ({"header": {"descrip": "made"}}, "--header HEADER"),
    "xyz_units": ({"xyz_units": "micron"}, "--xyz-units micron"),
    "t_units": ({"t_units": "msec"}, "--t-units msec"),
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("option", EVERY)
def test_every_option_on_every_kind_of_scan_equals_brkraw_convert(env, monkeypatch, option, kind):
    _hooks(monkeypatch, env.tmp)
    monkeypatch.setattr("brkraw_bids.convert.scan_datatype_error", lambda row, method: None)
    monkeypatch.setattr("brkraw_bids.convert.stored_reference", lambda *args, **kwargs: True)
    scan, rows, axis, hook, images_of_kind = KINDS[kind]
    given, flags = EVERY[option]
    given = {k: {"AXIS": axis, "HOOK": hook}.get(v, v) if isinstance(v, str) else v for k, v in given.items()}
    header = env.preset({"descrip": "made"}, "h.yaml")
    flags = [{"AXIS": axis, "HOOK": hook, "HEADER": str(header)}.get(f, f) for f in flags.split()]
    reference = ["-H", "mrs:reference=true"] if kind == "embedded reference" else []
    env.sheet(*rows)
    res = env.run(presets=[env.preset({"options": given})], allow_incomplete=True)
    want, plain = env.core(scan, *flags, *reference), env.core(scan, *reference)
    done = sorted(env.bids.rglob(images_of_kind))
    assert [nii(p) for p in done] == [nii(p) for p in want] != []

    def vectors(paths):
        found = [Path(str(p)[: -len(".nii.gz")] + ".bvec") for p in paths]
        return [p.read_text() for p in found if p.exists()]

    assert vectors(done) == vectors(want) and len(vectors(done)) == (kind == "b-vectors")
    if [nii(p) for p in want] == [nii(p) for p in plain]:
        # an option that changes nothing is told; flatten_fg holds already for an image with one frame axis
        assert res.warnings or option == "flatten_fg"


@pytest.mark.parametrize("given,flags", [
    *EVERY.values(),
    ({"frames": "0:1"}, "--frames 0:1"),
    ({"cycle_count": 2}, "--cycle-count 2"),
])
def test_brkraw_gets_the_arguments_that_brkraw_convert_hands_over(env, monkeypatch, given, flags):
    """A hook may look at every argument, also at one that is None."""
    import functools
    import inspect
    from brkraw.apps.loader import BrukerLoader
    real, calls = BrukerLoader.convert, []
    named = {k: p.default for k, p in inspect.signature(real).parameters.items() if k != "kwargs"}

    @functools.wraps(real)  # brkraw-bids reads the signature
    def spy(self, scan_id, reco_id=None, **kwargs):
        # an argument the loader names is the same whether it is left out or given as its default
        calls.append({k: v for k, v in kwargs.items() if k not in named or (v != named[k] and v != {})})
        return real(self, scan_id, reco_id, **kwargs)

    _hooks(monkeypatch, env.tmp)
    monkeypatch.setattr(BrukerLoader, "convert", spy)
    names = {"AXIS": "cycle", "HOOK": "dti:flip_y=true", "HEADER": str(env.preset({"descrip": "made"}, "h.yaml"))}
    given = {k: names.get(v, v) if isinstance(v, str) else v for k, v in given.items()}
    env.sheet(EPI)
    env.run(presets=[env.preset({"options": given})], allow_incomplete=True)
    env.core(4, *(names.get(f, f) for f in flags.split()))
    ours, brkraws = calls
    assert ours == brkraws


def cuts_hook_data():
    """brkraw 0.6.1 gives a hook that names no ``frames`` the whole scan; 0.6.2 cuts what the hook returns."""
    import brkraw
    return tuple(int(n) for n in brkraw.__version__.split(".")[:2] + [brkraw.__version__.split(".")[2][:1]]) >= (0, 6, 2)


@pytest.mark.parametrize("option", EVERY)
def test_every_option_on_a_raw_only_scan_equals_brkraw_convert_or_is_told(tmp_path, monkeypatch, sch, option):
    """A scan without pdata: brkraw (from 0.6.2) hands it to a hook that says raw_only; the image shows what it got."""
    import shutil
    import brkraw.apps.loader.helper as helper
    import brkraw.core.entrypoints as points
    import brkraw.specs.hook.logic as logic
    from nibabel.nifti1 import Nifti1Image
    if not hasattr(helper, "hook_declares_raw_support"):
        pytest.skip("this brkraw converts no scan that has raw data only")

    def recon(scan, dataobj=None, affine=None, **kwargs):
        got = np.frombuffer(repr(sorted(kwargs.items())).encode(), dtype="uint8")
        return Nifti1Image(got.reshape(-1, 1, 1), np.eye(4))

    entry = SimpleNamespace(name="recon", load=lambda: {"convert": recon, "raw_only": True})
    for module in (points, logic):
        monkeypatch.setattr(module, "list_entry_points", lambda group, name=None: [entry] if name in (None, "recon") else [])
    rules = tmp_path / "config" / "rules"
    rules.mkdir(parents=True)
    (rules / "hooks.yaml").write_text(yaml.safe_dump({"converter_hook": [
        {"name": "recon-hook", "use": "recon", "if": {"regex": ["$m", "UTE"]},
         "when": {"m": {"sources": [{"file": "method", "key": "Method"}]}}}]}))
    make_study(tmp_path / "raw" / "s", {1: {}, 8: {"method": "UTE"}})
    shutil.rmtree(tmp_path / "raw" / "s" / "8" / "pdata")
    env = Env(tmp_path, tmp_path / "raw", sch)
    env.sheet("s,8,,extra,ute,yes,08,")
    given, flags = EVERY[option]
    given = {k: {"AXIS": "3", "HOOK": "recon:x=1"}.get(v, v) if isinstance(v, str) else v for k, v in given.items()}
    header = env.preset({"descrip": "made"}, "h.yaml")
    flags = [{"AXIS": "3", "HOOK": "recon:x=1", "HEADER": str(header)}.get(f, f) for f in flags.split()]
    res = env.run(presets=[env.preset({"options": given})], allow_incomplete=True)

    def core(*more):
        out = tmp_path / f"raw-{len(more)}"
        assert brkraw_main(["convert", str(env.raw / "s"), "-s", "8", "--no-context-map", "-o", f"{out}/", *more]) == 0
        return [nii(q) for q in out.rglob("*.nii.gz")]

    want, plain = core(*flags), core()
    assert list(images(env.bids).values()) == want and len(want) == 1
    if want == plain:
        assert any("scan 8 (s)" in w and "raw data only" in w and "p.yaml line" in w for w in res.warnings)


def test_mrs_says_which_options_do_nothing(env, mrs):
    res = mrs({"override_subject_pose": "Head_Prone", "t_units": "msec"})
    text = "\n".join(res.warnings)
    assert "override_subject_pose changes nothing" in text and "does not carry t_units" in text
    assert MRS_REL in res.written


def test_frames_of_a_hook_that_reads_the_data_are_applied_or_told(env, mrs):
    res = mrs({"frames": "2:5"})
    (want,), (whole,) = env.core(6, "--frames", "2:5"), env.core(6)
    assert nii(env.bids / MRS_REL) == nii(want)
    applied = nii(want) != nii(whole)
    assert applied == cuts_hook_data()
    assert any("takes no frames" in w for w in res.warnings) != applied


@pytest.mark.parametrize("options,said", [
    ({"frames": 99}, "cannot use frames"),
    ({"cycle_index": 20}, "keeps no data of the scan"),
    ({"cycle_index": 2, "cycle_count": 9}, "is out of range"),
])
def test_an_unusable_selection_of_hook_data_writes_nothing(env, mrs, options, said):
    if not cuts_hook_data():
        assert any("not applied" in w for w in mrs(options).warnings)
        return
    with pytest.raises(PlanError) as exc:
        mrs(options)
    text = str(exc.value.problems[0])
    assert said in text and "row 3" in text and "scan 6 (s)" in text and "p.yaml line" in text
    assert not env.bids.exists()


@pytest.mark.parametrize("axis", ["nope", 9])
def test_an_axis_the_hook_data_lacks_is_told(env, mrs, axis):
    res = mrs({"axis": axis, "frames": "0:2"})
    said = "axis is not applied" if cuts_hook_data() else "takes no axis, frames: not applied"
    assert any(said in w for w in res.warnings)
    assert nii(env.bids / MRS_REL) == nii(env.core(6, "--axis", axis, "--frames", "0:2")[0])


def test_raw_only_scan_tells_every_option_its_hook_does_not_get():
    def recon(self, dataobj=None, affine=None, *, t_units=None, reco_id=None):
        raise AssertionError("not called")

    scan = SimpleNamespace(raw_only=True, avail={}, scan_id=7, converter_func=recon, _converter_hook={"convert": recon},
                           _converter_hook_name="recon")
    loader = SimpleNamespace(_prep_scan=lambda scan_id, reco_id: scan)
    row = SimpleNamespace(key=("s", "7", ""), part=None)
    error, notes, _ = opt.judge_scan(loader, row, {
        "space": "raw", "override_subject_pose": "Head_Prone", "frames": 0, "flatten_fg": True, "t_units": "msec"})
    assert error is None and len(notes) == 1
    assert "'recon' flatten_fg, frames, override_subject_pose, space: not applied" in notes[0]


def test_embedded_reference_keeps_the_given_hook_arguments():
    kwargs = opt.brkraw_kwargs({"hook_args_by_name": {"brkraw-mrs": {"x": 1}}, "space": "raw"})
    done = opt.with_reference(kwargs)
    assert done["hook_args_by_name"]["mrs"] == {"x": 1, "reference": True} and done["space"] == "raw"
    assert opt.with_reference({}) == {"hook_args_by_name": {"mrs": {"reference": True}}}


def test_unused_hook_arguments_are_told(env, monkeypatch):
    _hooks(monkeypatch, env.tmp)
    env.sheet(T1)
    res = env.run(presets=[env.preset({"options": {"hook_args_by_name": {"dti": {"flip_x": True}}}})])
    assert any("no scan to convert uses the converter hook 'dti'" in w for w in res.warnings)


# ---------------------------------------------------------------- presets, columns, precedence (B1, B2)

def test_precedence(env):
    head = HEAD + ",option:space"
    env.sheet(T1 + ",", MGE + ",subject_ras", EPI + ",", head=head)
    env.preset({"options": {"space": "scanner", "t_units": "msec"}}, "brkraw-bids.yaml")
    one = env.preset({"options": {"t_units": "usec"}, "select": [
        {"when": {"ScanID": 2, "Suffix": "mg*"}, "options": {"space": "raw", "xyz_units": "micron"}},
        {"when": {"Source": "?", "sub": "0[24]"}, "options": {"xyz_units": "meter"}}]}, "one.yaml")
    two = env.preset({"options": {"space": "raw"}}, "two.yaml")
    res = env.run(presets=[one, two])
    assert [Path(p).name for p in res.presets] == ["brkraw-bids.yaml", "one.yaml", "two.yaml"]
    assert res.options == {
        T1_REL: {"space": "raw", "t_units": "usec"},
        MGE_REL: {"space": "subject_ras", "t_units": "usec", "xyz_units": "meter"},
        EPI_REL: {"space": "raw", "t_units": "usec", "xyz_units": "meter"}}


def test_when_compares_the_text_as_written(env):
    env.sheet(T1, "s,2,,extra,mge,yes,1,")
    preset = env.preset("select:\n  - when: {sub: 01, Convert: yes}\n    options: {space: raw}\n"
                        "  - when: {RecoID: ''}\n    options: {space: scanner}\n")
    assert env.run(presets=[preset]).options == {
        T1_REL: {"space": "raw"}, "sub-1/extra/sub-1_mge.nii.gz": {"space": "scanner"}}


def test_null_gives_brkraws_default_back(env):
    env.sheet(T1, MGE)
    preset = env.preset({"options": {"space": "raw"}, "select": [{"when": {"ScanID": 1}, "options": {"space": None}}]})
    assert list(env.run(presets=[preset]).options) == [MGE_REL]


def test_cells_hold_every_kind_of_value(env):
    head = "\t".join((HEAD + ",option:frames,option:axis,option:flatten_fg,option:override_header").split(","))
    env.path = env.tmp / "sheet.tsv"
    env.path.write_text(head + "\n" + "\t".join(MGE.split(",")) + '\t2,0\tcycle\tyes\t{descrip: hello}\n')
    env.run()
    header = env.preset({"descrip": "hello"}, "h.yaml")
    assert nii(env.bids / MGE_REL) == nii(env.core(2, "--axis", "cycle", "--frames", "2,0", "-F", "--header", header)[0])


def test_helper_keeps_option_columns_and_writes_none(env):
    from brkraw_bids.helper import helper
    out = env.tmp / "helped.csv"
    helper(env.raw, out, schema=env.sch)
    assert "option:" not in out.read_text()


# ---------------------------------------------------------------- brkraw judges (B3, B5)

def test_wrong_names_and_values_quote_brkraw_with_file_and_line(env):
    env.sheet(T1 + ",Head_Up", head=HEAD + ",option:override_subject_pose")
    text = env.errors(presets=[env.preset(
        "options:\n  spce: raw\n  override_subject_type: Mouse\n  frames: 1,x\n  prefix: a\n"
        "  hook_args_by_name: {nohook: {a: 1}}\n  header: {foo: 1}\nselect:\n"
        "  - when: {Sub: 1}\n    options:\n      t_units: hour\nother: 1\n")])
    for part in ("p.yaml line 2: all scans: option spce: brkraw convert: unrecognized arguments: --spce",
                 "p.yaml line 3: all scans: option override_subject_type: argument -T/--override-subject-type: "
                 "invalid choice: 'Mouse'",
                 "p.yaml line 4: all scans: option frames: --frames '1,x'", "p.yaml line 5: all scans: option prefix",
                 "p.yaml line 6: all scans: option hook_args_by_name: Converter hook not found: 'nohook'",
                 "p.yaml line 7: all scans: option header: Unknown NIfTI header fields: ['foo']",
                 "p.yaml line 9: when: the datasheet has no column 'Sub'",
                 "p.yaml line 11: no scan (when matches none): option t_units: argument --t-units: invalid choice: 'hour'",
                 "p.yaml line 12: unknown key 'other'",
                 "row 2 [option:override_subject_pose]: scan 1 (s): argument -P/--override-subject-pose: invalid choice"):
        assert part in text, part


def test_a_wrong_value_names_the_scans_it_is_meant_for(env):
    env.sheet(T1, MGE, EPI, "s,3,1,anat,T2w,no,03,")
    text = env.errors(presets=[env.preset(
        "options: {t_units: hour}\nselect:\n  - when: {Suffix: '*'}\n    options:\n      space: mars\n"
        "  - when: {ScanID: 4}\n    options: {frames: x}\n")])
    assert "p.yaml line 1: all scans: option t_units" in text
    assert "p.yaml line 5: scan 1, 2, 4 (s): option space: argument -S/--space: invalid choice: 'mars'" in text
    assert "p.yaml line 7: scan 4 (s): option frames" in text


def test_unknown_column_is_an_error_even_when_empty(env):
    env.sheet(T1 + ",", head=HEAD + ",option:spce")
    assert "header [option:spce]: brkraw convert: unrecognized arguments: --spce" in env.errors()


@pytest.mark.parametrize("options,said", [
    ({"axis": "cycle"}, "axis needs frames"),
    ({"frames": 1, "cycle_index": 1}, "not both"),
    ({"space": "raw", "override_subject_pose": "Head_Prone"}, "only supported when space='subject_ras'"),
    ({"axis": "echo", "frames": 0}, "no axis 'echo'"),
    ({"frames": 9}, "frame 9 out of range for 5 frames"),
    ({"cycle_index": 7}, "cycle_index 7 out of range"),
])
def test_unusable_combinations_name_scan_and_place(env, options, said):
    env.sheet(EPI)
    text = env.errors(presets=[env.preset({"options": options})])
    assert said in text and "row 2" in text and "scan 4 (s)" in text and "p.yaml line" in text


def test_select_without_a_match_is_told(env):
    env.sheet(T1)
    res = env.run(presets=[env.preset({"select": [{"when": {"ScanID": 99}, "options": {"space": "raw"}}]})])
    assert any("p.yaml line 2: when matches no converting row" in w for w in res.warnings)


def test_an_option_of_a_later_brkraw_needs_no_change_here(monkeypatch):
    import brkraw.apps.loader.helper as helper
    import brkraw.cli.commands.convert as core
    real, image = core.register, helper.get_nifti1image

    def register(subparsers):
        real(subparsers)
        subparsers.choices["convert"].add_argument("--new-option", choices=["a", "b"], default="a")

    def get_nifti1image(self, reco_id, dataobjs, affines, *, new_option="a", **kwargs):
        return image(self, reco_id, dataobjs, affines, **kwargs)

    caches = (opt._brkraw_parser, opt._accepted)
    monkeypatch.setattr(core, "register", register)
    for cache in caches:
        cache.cache_clear()
    try:
        with pytest.raises(ValueError, match="takes no such argument"):
            opt.canonical("new_option", "b", Path("."))
        monkeypatch.setattr(helper, "get_nifti1image", get_nifti1image)
        opt._accepted.cache_clear()
        assert opt.canonical("new_option", "b", Path(".")) == ("new_option", "b")
        with pytest.raises(ValueError, match="invalid choice: 'c'"):
            opt.canonical("new_option", "c", Path("."))
        assert opt.brkraw_kwargs({"new_option": "b"})["new_option"] == "b"
    finally:
        monkeypatch.undo()
        for cache in caches:
            cache.cache_clear()


def test_missing_preset_file(env):
    env.sheet(T1)
    with pytest.raises(FileNotFoundError):
        env.run(presets=[env.tmp / "nope.yaml"])


def test_cli_check_and_dry_run(env, capsys):
    env.sheet(EPI)
    good = env.preset({"options": {"override_subject_pose": "Head_Prone"}})
    base = ["bids", "convert", str(env.raw), str(env.path), "-o", str(env.bids)]
    assert brkraw_main([*base, "--preset", str(good), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert f"preset: {good}" in out and "(scan 4, s): override_subject_pose=Head_Prone" in out
    assert not env.bids.exists()
    scan_only = env.preset({"options": {"axis": "echo", "frames": 0}}, "scan.yaml")
    assert brkraw_main(["bids", "check", str(env.path), "--preset", str(scan_only)]) == 0
    assert brkraw_main(["bids", "check", str(env.path), "--preset", str(scan_only), "--raw-root", str(env.raw)]) == 1
    assert "row 2: error: scan 4 (s): split: no axis 'echo'" in capsys.readouterr().out
    bad = env.preset({"options": {"space": "mars"}}, "brkraw-bids.yaml")
    assert brkraw_main(["bids", "check", str(env.path)]) == 1
    assert "brkraw-bids.yaml line 2: error: all scans: option space: argument -S/--space: invalid choice: 'mars'" in \
        capsys.readouterr().out
    bad.unlink()


# ---------------------------------------------------------------- identity and record (B6)

def test_options_belong_to_the_identity_of_an_output(env):
    env.sheet(T1, MGE)
    env.run()
    plain = images(env.bids)
    assert statuses(env.run()) == ["unchanged"] * 2
    prone = env.preset({"select": [{"when": {"ScanID": 1}, "options": {"override_subject_pose": "Head_Prone"}}]})
    res = env.run(presets=[prone])
    assert statuses(res) == ["changed", "unchanged"] and res.items[0].changes == ["options"]
    assert res.skipped == [T1_REL] and images(env.bids) == plain
    res = env.run(presets=[prone], existing="overwrite")
    assert T1_REL in res.written and MGE_REL not in res.written
    assert images(env.bids)[T1_REL] != plain[T1_REL]
    again = env.run(presets=[prone])
    assert statuses(again) == ["unchanged"] * 2 and again.written == []
    res = env.run(existing="overwrite")
    assert statuses(res) == ["changed", "unchanged"] and images(env.bids) == plain
    assert yaml.safe_load((env.bids / OPTIONS).read_text()) == {"select": []}


def test_an_empty_option_column_changes_nothing(env):
    env.sheet(T1, MGE)
    env.run()
    env.sheet(T1 + ",", MGE + ",raw", head=HEAD + ",option:space")
    assert statuses(env.run()) == ["unchanged", "changed"]


def test_recorded_options_make_the_dataset_again(env):
    env.sheet(T1 + ",raw", MGE + ",", head=HEAD + ",option:space")
    env.preset({"cal_max": 3.0}, "h.yaml")
    env.run(presets=[env.preset({"options": {"header": "h.yaml"}})])
    side = json.loads((env.bids / T1_REL.replace(".nii.gz", ".json")).read_text())
    assert not {"options", "space", "header"} & set(side)
    kept = env.tmp / "kept.yaml"
    kept.write_bytes((env.bids / OPTIONS).read_bytes())
    first = images(env.bids)
    env.sheet(T1, MGE)
    env.bids = env.tmp / "again"
    env.run(presets=[kept])
    assert images(env.bids) == first


MINE = "# mine\nselect: []\n"


def write_mine(env, text=MINE):
    path = env.bids / OPTIONS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_the_users_options_file_is_left_alone(env):
    mine = write_mine(env)
    env.sheet(T1, MGE)
    res = env.run(existing="overwrite")  # no options: nothing to write and nothing to tell
    assert mine.read_text() == MINE and res.warnings == [] and OPTIONS not in load_state(env.bids)["code_files"]
    raw_space = env.preset({"options": {"space": "raw"}})
    dry = env.run(presets=[raw_space], dry_run=True)
    assert any(w.startswith(OPTIONS) and "not written by brkraw-bids" in w for w in dry.warnings)
    env.sheet(T1, MGE, EPI)
    res = env.run(presets=[raw_space])
    assert EPI_REL in res.written and mine.read_text() == MINE
    assert any(w.startswith(OPTIONS) and "left as it is" in w for w in res.warnings)
    assert load_state(env.bids)["outputs"][EPI_REL]["options"] == {"space": "raw"}


def test_overwrite_keeps_the_users_options_file_under_another_name(env):
    mine = write_mine(env)
    older, kept = (mine.with_name(f"_options.yaml.{end}") for end in ("bak", "bak2"))
    older.write_text("older")
    env.sheet(T1)
    raw_space = env.preset({"options": {"space": "raw"}})
    res = env.run(presets=[raw_space], existing="overwrite")
    assert any("your file is kept as code/brkraw-bids/_options.yaml.bak2" in w for w in res.warnings)
    assert kept.read_text() == MINE and older.read_text() == "older"
    ours = mine.read_text()
    assert yaml.safe_load(ours)["select"][0]["options"] == {"space": "raw"}
    assert env.run(presets=[raw_space], existing="overwrite").warnings == []
    assert mine.read_text() == ours and len(list(mine.parent.glob("_options*"))) == 3


@pytest.mark.parametrize("answer,replaced", [("y", True), ("n", False), ("q", False)])
def test_the_users_options_file_is_asked_about(env, answer, replaced):
    mine = write_mine(env)
    env.sheet(T1)
    asked = []

    def ask(item):
        asked.append(item.relpath)
        return answer

    res = env.run(presets=[env.preset({"options": {"space": "raw"}})], existing="ask", ask=ask)
    assert asked == [OPTIONS] and (mine.read_text() != MINE) == replaced
    assert (T1_REL in res.written) == (answer != "q")


def test_our_options_file_changed_by_hand_is_the_users(env):
    raw_space = env.preset({"options": {"space": "raw"}})
    env.sheet(T1)
    env.run(presets=[raw_space])
    path = env.bids / OPTIONS
    text = path.read_text() + "# a note\n"
    path.write_text(text)
    env.sheet(T1, MGE)
    res = env.run(presets=[raw_space])
    assert MGE_REL in res.written and path.read_text() == text
    assert any(w.startswith(OPTIONS) and "changed since" in w for w in res.warnings)
    env.run(existing="overwrite")  # the options are gone: the file is still not ours to change
    assert any(p.read_text() == text for p in path.parent.glob("_options*"))


def test_our_options_file_is_made_again(env):
    env.sheet(T1)
    env.run(presets=[env.preset({"options": {"space": "raw"}})])
    path = env.bids / OPTIONS
    first = path.read_text()
    scanner = env.preset({"options": {"space": "scanner"}})
    res = env.run(presets=[scanner], existing="overwrite")
    second = path.read_text()
    assert res.warnings == [] and "space: scanner" in second and second != first
    path.unlink()
    env.run(presets=[scanner])
    assert path.read_text() == second
    assert [p.name for p in path.parent.glob("_options*")] == ["_options.yaml"]


def test_sidecar_only_does_not_claim_new_options_for_an_old_image(env):
    env.sheet(T1)
    env.run()
    raw_space = env.preset({"options": {"space": "raw"}})
    env.run(presets=[raw_space], existing="overwrite", sidecar_only=True)
    assert statuses(env.run(presets=[raw_space])) == ["changed"]


# ---------------------------------------------------------------- user context map (B4)

def user_map(env, body, **meta):
    return env.preset({"__meta__": {"category": "context_map", "name": "u", "version": "1", **meta}, **body}, "map.yaml")


ECHOES = [{"axis": "echo", "frames": n, "bids": {"echo": n + 1}, "sidecar": {"EchoTime": 0.01 * (n + 1)}} for n in (0, 1)]
MEGRE = "s,2,1,anat,MEGRE,yes,02,"
ECHO_RELS = [f"sub-02/anat/sub-02_echo-{n}_MEGRE.nii.gz" for n in (1, 2)]


def test_split_gives_the_images_of_brkraw_convert(env):
    env.sheet(MEGRE)
    umap = user_map(env, {"bids": {}, "split": [{"value": ECHOES}]})
    res = env.run(context_map=umap)
    assert [r for r in res.written if r.endswith(".nii.gz")] == ECHO_RELS and res.incomplete == []
    for n, rel in enumerate(ECHO_RELS):
        assert nii(env.bids / rel) == nii(env.core(2, "--axis", "echo", "--frames", n)[0])
        assert json.loads((env.bids / rel.replace(".nii.gz", ".json")).read_text())["EchoTime"] == 0.01 * (n + 1)
    again = env.run(context_map=umap)
    assert statuses(again) == ["unchanged"] * 2 and again.written == []
    # the published map gives brkraw convert -M the same files
    out = env.tmp / "core-m"
    published = env.bids / "code/brkraw-bids/s.yaml"
    load_context_map(published)
    assert brkraw_main(["convert", str(env.raw / "s"), "-M", str(published), "-o", str(out)]) == 0
    assert images(out) == images(env.bids)


def test_split_with_an_option(env):
    env.sheet(MEGRE)
    env.run(context_map=user_map(env, {"bids": {}, "split": [{"value": ECHOES}]}),
            presets=[env.preset({"options": {"override_subject_pose": "Head_Prone", "axis": "cycle", "frames": 0}})])
    want = env.core(2, "--axis", "echo", "--frames", 1, "-P", "Head_Prone")
    assert nii(env.bids / ECHO_RELS[1]) == nii(want[0])  # a part wins over --axis/--frames, as in brkraw


def test_a_selection_replaced_by_a_split_part_is_told_and_not_recorded(env, capsys):
    env.sheet(MEGRE + ",0", head=HEAD + ",option:frames")
    umap = user_map(env, {"bids": {}, "split": [{"value": ECHOES}]})
    preset = env.preset({"options": {"override_subject_pose": "Head_Prone", "axis": "cycle"}})
    told = [f"row 2: scan 2 (s): axis=cycle (set in p.yaml line 2), frames=0 (set in option:frames) not used for {rel}: "
            f"split part {n + 1} of the context map takes axis=echo, frames={n}" for n, rel in enumerate(ECHO_RELS)]
    flags = ["--context-map", str(umap), "--preset", str(preset)]
    assert brkraw_main(["bids", "check", str(env.path), "--raw-root", str(env.raw), *flags]) == 0
    out = capsys.readouterr().out
    assert all(t in out for t in told), out
    base = ["bids", "convert", str(env.raw), str(env.path), "-o", str(env.bids), *flags]
    assert brkraw_main([*base, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert all(t in out for t in told), out
    for n, rel in enumerate(ECHO_RELS):
        assert f"options   {rel} (scan 2, s): axis=echo, frames={n}, override_subject_pose=Head_Prone" in out
    assert brkraw_main(base) == 0
    out = capsys.readouterr().out
    assert all(t in out for t in told), out
    for n, rel in enumerate(ECHO_RELS):
        rec = load_state(env.bids)["outputs"][rel]
        assert rec["options"] == {"axis": "echo", "frames": n, "override_subject_pose": "Head_Prone"}
        assert f"#   {rel}: axis=echo, frames={n}\n" in (env.bids / OPTIONS).read_text()
    (item,) = yaml.safe_load((env.bids / OPTIONS).read_text())["select"]
    assert item["options"] == {"override_subject_pose": "Head_Prone"}
    # the recorded file with the same map asks for the same images, without the unused selection
    env.sheet(MEGRE)
    again = env.run(context_map=umap, presets=[env.preset((env.bids / OPTIONS).read_text(), "kept.yaml")])
    assert statuses(again) == ["unchanged"] * 2 and again.warnings == []


def test_a_split_without_options_shows_its_frames(env):
    env.sheet(MEGRE)
    res = env.run(context_map=user_map(env, {"bids": {}, "split": [{"value": ECHOES}]}))
    assert res.options == {rel: {"axis": "echo", "frames": n} for n, rel in enumerate(ECHO_RELS)}
    assert res.warnings == [] and yaml.safe_load((env.bids / OPTIONS).read_text()) == {"select": []}


def test_split_parts_with_one_name_are_refused(env):
    env.sheet("s,2,1,anat,MEGRE,yes,02,1")
    parts = [{"axis": "echo", "frames": 0}, {"axis": "echo", "frames": 1}]
    text = env.errors(context_map=user_map(env, {"bids": {}, "split": [{"value": parts}]}))
    assert "output name collision" in text and "own bids values" in text


def test_bad_split_names_the_scan(env):
    env.sheet(EPI)
    assert "row 2: context map, scan 4 (s): split: no axis 'echo'" in env.errors(
        context_map=user_map(env, {"bids": {}, "split": [{"value": ECHOES}]}))


def test_convert_false_skips_and_says_so(env):
    env.sheet(T1, MGE)
    res = env.run(context_map=user_map(env, {"convert": [{"when": {"ScanID": 1}, "value": False}, {"value": True}]}))
    assert [i.relpath for i in res.items] == [MGE_REL]
    assert any("scan 1 (s): not converted, the context map says convert: false" in w for w in res.warnings)


def test_bids_values_fill_empty_cells_and_the_sheet_wins(env):
    env.sheet("s,1,1,,,yes,01,", T2)
    res = env.run(context_map=user_map(env, {"bids": {
        "acq": {"from": "ScanID", "map": {1: "one", 3: "three"}}, "sub": "99", "datatype": "anat", "suffix": "T1w",
        "aqc": "typo"}}))
    assert [i.relpath for i in res.items] == [
        "sub-01/anat/sub-01_acq-one_T1w.nii.gz", "sub-03/anat/sub-03_acq-three_T2w.nii.gz"]
    assert (env.bids / "sub-03/anat/sub-03_acq-three_chunk-2_T2w.nii.gz").is_file()
    text = "\n".join(res.warnings)
    assert "bids.aqc is not a BIDS entity" in text and "bids.sub is not used for row 2, 3" in text


def test_layout_template_that_follows_bids(env):
    env.sheet(T1, T2)
    template = "sub-{bids.sub}/anat/sub-{bids.sub}_acq-{my.name}[_chunk-{utils.slicepack}]_{bids.suffix}"
    umap = user_map(env, {"bids": {}, "my": {"name": "x"}}, layout_template=template)
    env.run(context_map=umap)
    assert sorted(images(env.bids)) == ["sub-01/anat/sub-01_acq-x_T1w.nii.gz"] + [
        f"sub-03/anat/sub-03_acq-x_chunk-{n}_T2w.nii.gz" for n in (1, 2)]
    assert statuses(env.run(context_map=umap)) == ["unchanged"] * 2


def test_a_name_bids_forbids_is_refused_with_the_rule_and_can_be_chosen(env):
    env.sheet(T1, T2)
    umap = user_map(env, {"bids": {}},
                    layout_template="sub-{bids.sub}/{bids.datatype}/sub-{bids.sub}[_sp{utils.slicepack}]_{bids.suffix}")
    with pytest.raises(IncompleteError) as exc:
        env.run(context_map=umap)
    assert "row 3" in str(exc.value) and "'sp1' is not an entity" in str(exc.value) and "row 2" not in str(exc.value)
    assert not env.bids.exists()
    env.run(context_map=umap, allow_incomplete=True)
    names = [f"sub-03/anat/sub-03_sp{n}_T2w.nii.gz" for n in (1, 2)]
    assert set(images(env.bids)) == {T1_REL, *names}
    ignored = (env.bids / ".bidsignore").read_text().splitlines()
    assert set(names) <= set(ignored) and T1_REL not in ignored
    assert statuses(env.run(context_map=umap)) == ["unchanged"] * 2


@pytest.mark.parametrize("meta,names", [
    ({"on_collision": "suffix", "layout_template": "sub-{bids.sub}/x/{bids.suffix}"}, ["T1w", "T1w_2"]),
    ({"layout_template": "sub-{bids.sub}/x/{bids.suffix}-{utils.counter}"}, ["T1w-1", "T1w-2"]),
])
def test_collision_rules_of_the_map(env, meta, names):
    env.sheet(T1, "s,4,1,anat,T1w,yes,01,")
    umap = user_map(env, {"bids": {}}, **meta)
    env.run(context_map=umap, allow_incomplete=True)
    assert sorted(images(env.bids)) == [f"sub-01/x/{n}.nii.gz" for n in names]
    assert statuses(env.run(context_map=umap)) == ["unchanged"] * 2


def test_cli_check_with_a_context_map(env, capsys):
    env.sheet(MEGRE)
    umap = user_map(env, {"bids": {}, "split": [{"value": ECHOES}]})
    argv = ["bids", "check", str(env.path)]
    assert brkraw_main(argv) == 1  # the sheet alone lacks the echo entity
    assert brkraw_main([*argv, "--context-map", str(umap)]) == 2
    assert brkraw_main([*argv, "--context-map", str(umap), "--raw-root", str(env.raw)]) == 0
    capsys.readouterr()


def test_option_cells_are_not_custom_columns(env):
    env.sheet(T1 + ",raw", head=HEAD + ",option:space")
    sheet = read_datasheet(env.path, env.sch)
    assert sheet.custom_columns == [] and sheet.rows[0].options == {"space": "raw"}
