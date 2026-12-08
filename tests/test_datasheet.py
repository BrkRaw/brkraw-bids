import warnings

import pytest

from brkraw_bids.datasheet import (
    check, converted_sidecar, planned_filename, read_datasheet,
)
from brkraw_bids.schema import load_bids_schema


@pytest.fixture(scope="module")
def sch():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema()


def write(tmp_path, text, name="d.csv"):
    p = tmp_path / name
    p.write_text(text)
    return p


HEAD = "Source,ScanID,RecoID,DataType,Suffix,sub,task,run\n"


def msgs(problems, level=None):
    return [str(p) for p in problems if level is None or p.level == level]


def test_read_csv_and_tsv_order_independent(tmp_path, sch):
    a = write(tmp_path, "sub,Suffix,DataType,RecoID,ScanID,Source\n01,T1w,anat,1,3,s1\n")
    b = write(tmp_path, "Source\tScanID\tRecoID\tDataType\tSuffix\tsub\ns1\t3\t1\tanat\tT1w\t01\n",
              "d.tsv")
    ra = read_datasheet(a, sch).rows[0]
    rb = read_datasheet(b, sch).rows[0]
    assert ra.key == rb.key == ("s1", "3", "1")
    assert ra.entities == rb.entities == {"sub": "01"}
    assert read_datasheet(a, sch).headers[0] == "sub"
    assert ra.raw["sub"] == "01"
    assert planned_filename(ra, sch) == "sub-01_T1w.nii.gz"


def test_column_classes(tmp_path, sch):
    p = write(tmp_path, "Source,ScanID,RecoID,DataType,Suffix,sub,participant:age,"
                        "sidecar:RepetitionTime,Group\ns,1,1,anat,T1w,01,30,2.5,ctl\n")
    sheet = read_datasheet(p, sch)
    r = sheet.rows[0]
    assert r.entities == {"sub": "01"}
    assert r.participant == {"age": "30"}
    assert r.sidecar == {"RepetitionTime": "2.5"}
    assert r.custom == {"Group": "ctl"}
    assert converted_sidecar(r, sch) == {"RepetitionTime": 2.5}
    assert r.convert is True
    probs = check(sheet, sch)
    assert [p.column for p in probs] == ["Group"]
    assert probs[0].level == "warning"
    assert check(sheet, sch, templates=["{bids.Group}"]) == []


def test_clean_sheet(tmp_path, sch):
    p = write(tmp_path, HEAD + "s,1,1,func,bold,01,rest,1\ns,2,1,anat,T1w,01,,\n")
    assert check(read_datasheet(p, sch), sch) == []


def test_all_problems_at_once(tmp_path, sch):
    allowed = sch.allowed_entities("anat", "T1w")
    bad = next(e for e in sch.entity_order() if e not in allowed)
    p = write(tmp_path, HEAD.rstrip("\n") + "," + bad + "\n"
              "s,1,1,func,bold,01,,1,\n"            # missing task
              "s,2,1,anat,T1w,a_b,,,\n"             # bad label
              "s,3,1,anat,T1w,01,,,x1\n"            # entity not allowed
              "s,4,1,anat,T1w,02,,,\n"              # duplicate key (next row)
              "s,4,1,anat,T1w,03,,,\n"
              )
    probs = check(read_datasheet(p, sch), sch)
    text = "\n".join(msgs(probs, "error"))
    assert "missing required entity 'task'" in text
    assert "invalid" in text and "'sub'" in text
    assert "'%s' is not allowed" % bad in text
    assert "duplicate row key" in text
    assert len(probs) >= 4


def test_non_standard_warning_and_extra(tmp_path, sch):
    p = write(tmp_path, HEAD + "s,1,1,anat,weird,01,,\ns,2,1,extra,whatever,01,,\n")
    probs = check(read_datasheet(p, sch), sch)
    assert len(probs) == 1
    assert probs[0].level == "warning" and probs[0].row == 2
    assert "non-standard" in probs[0].message


def test_participant_conflict(tmp_path, sch):
    p = write(tmp_path, "Source,ScanID,RecoID,DataType,Suffix,sub,run,participant:age\n"
                        "s,1,1,anat,T1w,01,1,30\ns,2,1,anat,T1w,01,2,31\ns,3,1,anat,T1w,02,1,31\n")
    probs = check(read_datasheet(p, sch), sch)
    assert len(probs) == 1
    assert "row 2" in probs[0].message and "30" in probs[0].message and "31" in probs[0].message


def test_sidecar_type_errors(tmp_path, sch):
    p = write(tmp_path, "Source,ScanID,RecoID,DataType,Suffix,sub,"
                        "sidecar:RepetitionTime,sidecar:EchoTime,sidecar:Custom\n"
                        "s,1,1,anat,T1w,01,abc,,whatever\n")
    probs = check(read_datasheet(p, sch), sch)
    assert len(probs) == 1
    assert probs[0].column == "sidecar:RepetitionTime"


def test_sidecar_array_json(tmp_path, sch):
    p = write(tmp_path, 'Source,ScanID,RecoID,DataType,Suffix,sub,sidecar:SliceTiming\n'
                        's,1,1,anat,T1w,01,"[0.0, 0.5]"\ns,2,1,anat,T1w,02,0.5\n')
    sheet = read_datasheet(p, sch)
    assert converted_sidecar(sheet.rows[0], sch) == {"SliceTiming": [0.0, 0.5]}
    probs = check(sheet, sch)
    assert len(probs) == 1 and probs[0].row == 3


def test_same_filename(tmp_path, sch):
    p = write(tmp_path, HEAD + "s,1,1,anat,T1w,01,,\ns,2,1,anat,T1w,01,,\n")
    probs = check(read_datasheet(p, sch), sch)
    assert len(probs) == 1 and "also produced by row 2" in probs[0].message


def test_convert_no_skips_names(tmp_path, sch):
    p = write(tmp_path, HEAD.rstrip() + ",Convert\ns,1,1,func,bold,01,,1,no\n"
                        "s,2,1,anat,T1w,01,,,no\ns,3,1,anat,T1w,01,,,yes\n")
    sheet = read_datasheet(p, sch)
    assert [r.convert for r in sheet.rows] == [False, False, True]
    assert check(sheet, sch) == []


def test_bad_convert_and_extension(tmp_path, sch):
    p = write(tmp_path, HEAD.rstrip() + ",Convert\ns,1,1,anat,T1w,01,,,maybe\n")
    probs = check(read_datasheet(p, sch), sch)
    assert any(x.column == "Convert" for x in probs)
    with pytest.raises(ValueError):
        read_datasheet(write(tmp_path, "a", "d.xlsx"), sch)
