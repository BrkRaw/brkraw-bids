"""participants.tsv and participants.json are merged into an existing dataset (rules P1-P10)."""

import json
import os
import stat
import warnings

import pytest

import brkraw
from brkraw_bids.convert import _merge_participants_tsv, _participants, convert
from brkraw_bids.datasheet import Row
from brkraw_bids.schema import load_bids_schema

HEAD = "Source,ScanID,RecoID,DataType,Suffix,sub,ses,participant:age\n"
HEAD_W = HEAD.replace("\n", ",participant:weight\n")


class FakeImage:
    def to_filename(self, path):
        with open(path, "w") as fh:
            fh.write("x")


class FakeLoader:
    def convert(self, scan, reco=None):
        return FakeImage()

    def get_metadata(self, scan, reco=None, spec=None):
        return {"Manufacturer": "Bruker"}


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


@pytest.fixture
def env(tmp_path, monkeypatch, sch):
    monkeypatch.setattr(brkraw, "load", lambda path: FakeLoader())
    raw = tmp_path / "raw"
    raw.mkdir()
    bids = tmp_path / "bids"
    bids.mkdir()

    class E:
        tsv = bids / "participants.tsv"
        json = bids / "participants.json"

        def run(self, *lines, head=HEAD, **kw):
            sheet = tmp_path / "sheet.csv"
            sheet.write_text(head + "".join(f"{line}\n" for line in lines))
            return convert(raw, sheet, bids, schema=sch, **kw)

    return E()


S01 = "s,1,1,anat,T1w,01,,12"
S02 = "s,2,1,anat,T1w,02,,15"


@pytest.mark.parametrize("existing", ["skip", "overwrite", "ask"])
def test_p1_second_subject_is_added_without_a_question(env, existing):
    env.run(S01)
    asked = []
    res = env.run(S02, existing=existing, ask=lambda item: asked.append(item) or "n")
    assert env.tsv.read_text() == "participant_id\tage\nsub-01\t12\nsub-02\t15\n"
    assert "participants.tsv" in res.written and asked == []


def test_p1_only_given_cells_change(env):
    env.tsv.write_text("participant_id\tage\tsex\nsub-01\t12\tM\nsub-02\t\tF\n")
    env.run("s,1,1,anat,T1w,01,,13", "s,2,1,anat,T1w,02,,", existing="overwrite")
    assert env.tsv.read_text() == "participant_id\tage\tsex\nsub-01\t13\tM\nsub-02\t\tF\n"


def test_p2_column_order_and_unknown_columns(env):
    env.tsv.write_text('participant_id\tnote\tage\nsub-09\t5\' 10"\t40\n')
    env.run("s,1,1,anat,T1w,01,,12,3", head=HEAD_W)
    assert env.tsv.read_text() == (
        'participant_id\tnote\tage\tweight\nsub-09\t5\' 10"\t40\tn/a\nsub-01\tn/a\t12\t3\n')


def test_p3_line_order_and_new_file(env):
    env.tsv.write_text("participant_id\tage\nsub-09\t1\nsub-05\t2\n")
    env.run(S02, S01)
    assert [ln.split("\t")[0] for ln in env.tsv.read_text().splitlines()[1:]] == [
        "sub-09", "sub-05", "sub-01", "sub-02"]
    env.tsv.unlink()
    env.run(S02, S01)
    assert env.tsv.read_bytes() == b"participant_id\tage\nsub-01\t12\nsub-02\t15\n"


def test_p4_json_keeps_present_content_and_gets_new_keys(env):
    env.json.write_text(json.dumps({"age": {"Description": "weeks", "Units": "w"}, "x": 1}))
    res = env.run("s,1,1,anat,T1w,01,,12,3", head=HEAD_W)
    data = json.loads(env.json.read_text())
    assert data["age"] == {"Description": "weeks", "Units": "w"} and data["x"] == 1
    assert "weight" in data and "participant_id" in data
    assert "participants.json" in res.written


@pytest.mark.parametrize("content", [b"{not json", b"[1]", b"\xff\xfe"])
def test_p4_bad_json_is_left_untouched(env, content):
    env.json.write_bytes(content)
    res = env.run(S01, existing="overwrite")
    assert env.json.read_bytes() == content and "participants.json" not in res.written
    assert any(w.startswith("participants.json:") for w in res.warnings)


@pytest.mark.parametrize("content,why", [
    (b"", "first column"),
    (b"subject\tage\nsub-09\t1\n", "first column"),
    (b"participant_id\tage\nsub-09\n", "cells"),
    (b"participant_id\tage\nsub-09\t1\nsub-09\t2\n", "twice"),
    (b"participant_id\tage\nsub-09\t\xff\n", "UTF-8"),
])
def test_p5_unreadable_tsv_is_left_untouched(env, content, why):
    env.tsv.write_bytes(content)
    res = env.run(S01, existing="overwrite")
    assert env.tsv.read_bytes() == content and "participants.tsv" not in res.written
    assert any(w.startswith("participants.tsv:") and why in w and "not added" in w
               for w in res.warnings)


def test_p5_bom_and_crlf_are_read_and_not_written(env):
    env.tsv.write_bytes(b"\xef\xbb\xbfparticipant_id\tage\r\nsub-09\t1\r\n")
    env.run(S01)
    assert env.tsv.read_bytes() == b"participant_id\tage\nsub-09\t1\nsub-01\t12\n"


def test_p6_nothing_to_change_is_not_written(env):
    env.run(S01)
    before = [(p.stat().st_ino, p.read_bytes()) for p in (env.tsv, env.json)]
    res = env.run(S01, existing="overwrite")
    assert "participants.tsv" not in res.written and "participants.json" not in res.written
    assert [(p.stat().st_ino, p.read_bytes()) for p in (env.tsv, env.json)] == before


def test_p6_dry_run_writes_nothing(env):
    env.tsv.write_text("participant_id\tage\nsub-09\t1\n")
    env.run(S01, dry_run=True)
    assert env.tsv.read_text() == "participant_id\tage\nsub-09\t1\n" and not env.json.exists()


def test_p6_quoted_values_are_stable(env):
    line = 's,1,1,anat,T1w,01,,"a ""b""\tc"'
    env.run(line)
    first = env.tsv.read_bytes()
    res = env.run(line, existing="overwrite")
    assert env.tsv.read_bytes() == first and "participants.tsv" not in res.written


def test_p7_prefix_not_doubled_and_case_matters():
    row = Row(number=2, raw={}, key=("s", "1", "1"), entities={"sub": "sub-Ab"},
              participant={"age": "3"}, sidecar={}, custom={}, datatype="anat",
              suffix="T1w", convert_text="")
    cols, subjects = _participants([row], ["participant:age"])
    assert list(subjects) == ["Ab"]
    merged = _merge_participants_tsv(b"participant_id\tage\nsub-ab\t1\n", cols, subjects)
    assert merged == "participant_id\tage\nsub-ab\t1\nsub-Ab\t3\n"
    assert _merge_participants_tsv(b"participant_id\tage\nsub-Ab\t3\n", cols, subjects) is None


@pytest.mark.parametrize("existing", ["skip", "overwrite"])
def test_p8_two_subjects_then_second_session(env, existing):
    env.run("s,1,1,anat,T1w,01,a,12", existing=existing)
    env.run("s,2,1,anat,T1w,02,a,15", existing=existing)
    assert env.tsv.read_text() == "participant_id\tage\nsub-01\t12\nsub-02\t15\n"
    env.tsv.write_text("participant_id\tage\tcage\nsub-01\t12\tA\nsub-02\t15\tB\n")
    data = json.loads(env.json.read_text())
    data["cage"] = {"Description": "by hand"}
    env.json.write_text(json.dumps(data))
    before = env.tsv.read_bytes()
    env.run("s,3,1,anat,T1w,01,b,12", existing=existing)
    assert env.tsv.read_bytes() == before
    assert json.loads(env.json.read_text())["cage"] == {"Description": "by hand"}


PRESENT = {
    "participants.tsv": b"participant_id\tage\nsub-09\t1\n",
    "participants.json": b'{"age": {"Description": "weeks"}}\n',
}


def _check_merged(path):
    assert not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode)
    if path.name == "participants.tsv":
        assert path.read_bytes() == b"participant_id\tage\nsub-09\t1\nsub-01\t12\n"
    else:
        data = json.loads(path.read_text())
        assert data["age"] == {"Description": "weeks"} and "participant_id" in data


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_p10_link_is_replaced_and_its_target_is_not_written(env, tmp_path, name):
    target = tmp_path / "annex-object"
    target.write_bytes(PRESENT[name])
    target.chmod(0o444)
    path = env.tsv.parent / name
    path.symlink_to(target)
    res = env.run(S01)
    assert name in res.written
    _check_merged(path)
    assert path.lstat().st_mode & stat.S_IWUSR  # a link gives no mode to the new file
    assert target.read_bytes() == PRESENT[name]
    assert stat.S_IMODE(target.stat().st_mode) == 0o444


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_p10_read_only_file_is_replaced(env, name):
    path = env.tsv.parent / name
    path.write_bytes(PRESENT[name])
    path.chmod(0o444)
    other_name = path.parent / "hard-link"
    other_name.hardlink_to(path)
    res = env.run(S01)
    assert name in res.written
    _check_merged(path)
    assert other_name.read_bytes() == PRESENT[name]
    if os.name != "nt":  # on Windows the read-only mark belongs to the file, not to the name
        assert stat.S_IMODE(other_name.stat().st_mode) == 0o444


def _read_only(path, content):
    path.write_bytes(content)
    path.chmod(0o444)
    return stat.S_IMODE(path.stat().st_mode)


def _like_windows(monkeypatch):
    """``os.replace`` refuses a destination that is not writable (through a link: its target)."""
    real = os.replace

    def replace(src, dst):
        if os.path.exists(dst) and not os.stat(dst).st_mode & stat.S_IWUSR:
            raise PermissionError(13, "Access is denied", str(dst))
        real(src, dst)

    monkeypatch.setattr(os, "replace", replace)


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_read_only_file_keeps_its_mode(env, name):
    path = env.tsv.parent / name
    mode = _read_only(path, PRESENT[name])
    res = env.run(S01)
    assert name in res.written
    _check_merged(path)
    assert stat.S_IMODE(path.stat().st_mode) == mode


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_read_only_file_is_replaced_on_windows(env, monkeypatch, name):
    path = env.tsv.parent / name
    mode = _read_only(path, PRESENT[name])
    _like_windows(monkeypatch)
    res = env.run(S01)
    assert name in res.written
    _check_merged(path)
    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert not list(path.parent.glob(".tmp-*"))


@pytest.mark.parametrize("windows", [False, True])
def test_read_only_files_are_replaced_again_by_a_second_conversion(env, monkeypatch, windows):
    modes = {p: _read_only(p, PRESENT[p.name]) for p in (env.tsv, env.json)}
    if windows:
        _like_windows(monkeypatch)
    env.run(S01)
    res = env.run("s,2,1,anat,T1w,02,,15,3", head=HEAD_W)
    assert {"participants.tsv", "participants.json"} <= set(res.written)
    assert "sub-02" in env.tsv.read_text() and "weight" in json.loads(env.json.read_text())
    for path, mode in modes.items():
        assert stat.S_IMODE(path.stat().st_mode) == mode


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_read_only_file_is_kept_when_the_replace_fails_for_good(env, monkeypatch, name):
    path = env.tsv.parent / name
    mode = _read_only(path, PRESENT[name])
    real = os.replace
    refused = []

    def replace(src, dst):
        if os.path.basename(dst) == name:
            refused.append(dst)
            raise PermissionError(13, "Access is denied", str(dst))
        real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises(PermissionError):
        env.run(S01)
    assert len(refused) == 2
    assert path.read_bytes() == PRESENT[name]
    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert not list(path.parent.glob(".tmp-*"))


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_refused_replace_of_a_link_leaves_the_mode_of_its_target(env, tmp_path, monkeypatch, name):
    target = tmp_path / "annex-object"
    mode = _read_only(target, PRESENT[name])
    path = env.tsv.parent / name
    path.symlink_to(target)
    _like_windows(monkeypatch)
    with pytest.raises(PermissionError):
        env.run(S01)
    assert path.is_symlink() and target.read_bytes() == PRESENT[name]
    assert stat.S_IMODE(target.stat().st_mode) == mode
    assert not list(path.parent.glob(".tmp-*"))


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_link_that_takes_the_place_of_a_read_only_file_keeps_the_mode_of_its_target(
        env, tmp_path, monkeypatch, name):
    target = tmp_path / "annex-object"
    mode = _read_only(target, PRESENT[name])
    path = env.tsv.parent / name
    _read_only(path, PRESENT[name])
    real = os.replace
    refused = []

    def replace(src, dst):
        if os.path.basename(dst) != name:
            return real(src, dst)
        refused.append(dst)
        os.rename(dst, tmp_path / "moved-away")  # Windows renames a read-only file but does not remove it
        os.symlink(target, dst)
        raise PermissionError(13, "Access is denied", str(dst))

    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises(PermissionError):
        env.run(S01)
    assert len(refused) == 1
    assert path.is_symlink() and target.read_bytes() == PRESENT[name]
    assert stat.S_IMODE(target.stat().st_mode) == mode
    assert not list(path.parent.glob(".tmp-*"))


@pytest.mark.parametrize("name", sorted(PRESENT))
def test_link_that_takes_the_place_of_the_new_file_keeps_the_mode_of_its_target(
        env, tmp_path, monkeypatch, name):
    target = tmp_path / "annex-object"
    target.write_bytes(PRESENT[name])
    target.chmod(0o644)
    mode = stat.S_IMODE(target.stat().st_mode)
    path = env.tsv.parent / name
    _read_only(path, PRESENT[name])
    real = os.replace
    swapped = []

    def replace(src, dst):
        real(src, dst)
        if os.path.basename(dst) == name:
            os.remove(dst)
            os.symlink(target, dst)
            swapped.append(dst)

    monkeypatch.setattr(os, "replace", replace)
    env.run(S01)
    assert len(swapped) == 1
    assert path.is_symlink() and target.read_bytes() == PRESENT[name]
    assert stat.S_IMODE(target.stat().st_mode) == mode


@pytest.mark.parametrize("existing", ["skip", "overwrite"])
@pytest.mark.parametrize("name", sorted(PRESENT))
def test_p10_dangling_link_is_left_untouched(env, tmp_path, name, existing):
    target = tmp_path / "not-fetched"
    path = env.tsv.parent / name
    path.symlink_to(target)
    before = os.readlink(path)
    res = env.run(S01, existing=existing)
    assert path.is_symlink() and os.readlink(path) == before and not target.exists()
    assert name not in res.written
    assert any(w.startswith(f"{name}: left untouched") and "target is not there" in w
               for w in res.warnings)


def test_p10_empty_cell_never_clears_a_value(env):
    env.tsv.write_bytes(PRESENT["participants.tsv"])
    res = env.run("s,1,1,anat,T1w,09,,", existing="overwrite")
    assert env.tsv.read_bytes() == PRESENT["participants.tsv"]
    assert "participants.tsv" not in res.written


def test_p9_other_files_are_unchanged_after_a_second_subject(env):
    env.run(S01)
    root = env.tsv.parent
    (root / "README").write_text("mine\n")
    ignore = root / ".bidsignore"
    ignore.write_text(ignore.read_text() + "my/pattern\n")
    desc = root / "dataset_description.json"
    desc.write_text('{"Name": "mine", "BIDSVersion": "1.0.0"}')
    paths = [desc, root / "README", root / ".bidsignore"]
    before = [p.read_bytes() for p in paths]
    res = env.run(S02, existing="skip")
    assert [p.read_bytes() for p in paths] == before
    assert not {p.name for p in paths} & set(res.written)
