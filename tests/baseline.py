"""A dataset without any conversion option, and the sha256 of its files as brkraw-bids 0.1.2rc1 wrote them.

The lists were made with the code of commit 4425ae0 on the synthetic study. To make them again, unpack
that commit somewhere and run ``PYTHONPATH=<it>/src:tests python tests/baseline.py`` with brkraw 0.6.1.

Newer than 0.1.2rc1, made in the same way with the code of 0.1.2: ``code/brkraw-bids/metadata_bids_*.yaml``,
whose rules leave out an EchoTime of 0 and (func) give a SORDINO or ZTE series the RepetitionTime of a
volume and the dummies of such a series in volumes, ``.brkraw-bids/state.json``, which holds the
fingerprints of these files, and the ``spec_version`` of ``.brkraw-bids/report.json``. Nothing else in
them differs.
"""

import gzip
import hashlib
import json
from pathlib import Path

import yaml

from synthetic import make_study

# fields that hold a version (no file holds a time but the gzip header of an image)
LEFT_OUT = {"dataset_description.json": ("BIDSVersion", "GeneratedBy.Version")}

SCHEMA_VERSION = "2.0.1"  # of the BIDS schema the lists were made with: another schema asks for other fields

SHEET = """\
Source,ScanID,RecoID,DataType,Suffix,Convert,Note,sub,ses,task,run,participant:sex,sidecar:EchoTime,sidecar:Instructions
s,1,1,anat,T1w,yes,,01,a,,,M,,
s,2,1,extra,mge,yes,,02,,,,F,,
s,3,1,anat,T2w,yes,packs,03,,,,,0.02,
s,4,1,func,bold,yes,,04,,rest,1,,,lie still
s,4,,func,bold,yes,no reco,04,,rest,2,,,
s,5,1,dwi,dwi,yes,,05,,,,F,,
s,6,1,mrs,svs,yes,no hook,06,,,,,,
s,7,1,anat,T1w,no,,07,,,,,,
s,8,1,anat,odd,yes,not in BIDS,08,,,,,,
"""

USER_MAP = """\
__meta__: {category: context_map, name: site, version: "1"}
sidecar:
  InstitutionalDepartmentName: imaging
  Instructions: from the map
"""


def write_dataset(tmp, with_map):
    """Convert the synthetic study without any option and return the BIDS root."""
    from brkraw_bids.convert import convert
    tmp = Path(tmp)
    make_study(tmp / "raw" / "s", {
        1: {},
        2: {"method": "MGE", "frames": [("FG_ECHO", 2), ("FG_CYCLE", 3)]},
        3: {"method": "RARE", "packs": 2},
        4: {"method": "EPI", "frames": [("FG_CYCLE", 5)]},
        5: {"method": "DtiEpi", "frames": [("FG_DIFFUSION", 3)], "method_params": [("PVM_DwNDiffDir", "3")]},
        6: {"method": "PRESS", "method_params": [("PVM_EncSpectroscopy", "Yes")]}, 7: {}, 8: {},
    })
    (tmp / "sheet.csv").write_text(SHEET, newline="")
    (tmp / "dataset.yaml").write_text("License: CC0\nAuthors: [A. Nobody]\n", newline="")
    (tmp / "map.yaml").write_text(USER_MAP, newline="")
    convert(tmp / "raw", tmp / "sheet.csv", tmp / "bids", allow_incomplete=True, overlays=[],
            context_map=tmp / "map.yaml" if with_map else None)
    return tmp / "bids"


def portable(monkeypatch, tmp):
    """Take the folder brkraw-bids is installed in, and the test's own, out of the fingerprints of the state."""
    import brkraw_bids.convert as module
    digest = module._digest

    def without_folders(*parts):
        return digest(*[_no_folders(p if isinstance(p, str) else json.dumps(p, sort_keys=True, default=str), tmp)
                        for p in parts])

    monkeypatch.setattr(module, "_digest", without_folders)
    monkeypatch.setattr("brkraw_bids.mrs._entry_points", lambda: [])  # the same without and with an installed hook


def _no_folders(text, tmp):
    from brkraw_bids.convert import SPECS_DIR
    return text.replace(str(SPECS_DIR.resolve().parent), "<brkraw_bids>").replace(str(Path(tmp).resolve()), "<tmp>")


def file_hashes(root, tmp):
    """``{relative path: sha256}`` of every file; images are unpacked first, LEFT_OUT fields are removed."""
    out = {}
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel, data = path.relative_to(root).as_posix(), path.read_bytes()
        if rel.endswith(".gz"):
            data = gzip.decompress(data)
        elif rel == ".brkraw-bids/state.json":  # 0.1.2 also remembers the files under code/brkraw-bids
            state = json.loads(data)
            state.pop("code_files", None)
            data = (json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        elif rel in LEFT_OUT:
            fields = json.loads(data)
            for name in LEFT_OUT[rel]:
                top, _, sub = name.partition(".")
                if not sub:
                    del fields[top]
                else:
                    for entry in fields[top]:
                        del entry[sub]
            data = json.dumps(fields, indent=2, sort_keys=True).encode()
        elif rel.startswith("code/"):
            text = data.decode("utf-8")
            if _no_folders(text, tmp) != text:  # where a line is broken depends on the length of the folder names
                data = yaml.safe_dump(yaml.safe_load(_no_folders(text, tmp)), sort_keys=False).encode("utf-8")
        out[rel] = hashlib.sha256(data).hexdigest()
    return out


HASHES = \
{'map': {'.bidsignore': 'b2a738325bdb314796e9c0584693c553b0358d895a3deb2c870d2adb7fbaac19',
         '.brkraw-bids/datasheet.csv': '03719ab884013801af1e8c3e1eb46a66bbacfc42771d0172f537ebd6073e4902',
         '.brkraw-bids/report.json': '959784e57d042ab2eec897fc692f87beb7166054e1410311e53d92074b5391f3',
         '.brkraw-bids/state.json': '93c99f8d99ea92242c37ad9da66b328a5b6c53fe2d746ea2a964ae967a185c65',
         'README': '07c19c0d8c264adcc4945ce9b649e2b1f138ff5625004bac3fb91220cd5753e5',
         'code/brkraw-bids/_fallback.yaml': 'd70f1fe6b96ed2379cb3838c1f2da2ff3d93c31f92508589149ec9878e689dd2',
         'code/brkraw-bids/metadata_bids_anat.yaml': 'a35d5882145bcbe5ae7350ab10171615c8805c0c1cbb3e15ffa6d5c0c540a35b',
         'code/brkraw-bids/metadata_bids_dwi.yaml': '403624d9adebd869c957b1544392824594e4fba4801cbb31b316b9fc64dfaa6b',
         'code/brkraw-bids/metadata_bids_extra.yaml': '9571906f1d63587e8ea46163b44e9bb8215a9fa1e628f43987eae9cb484dcefc',
         'code/brkraw-bids/metadata_bids_func.yaml': 'aed4a76fc8e012a5a9ebe4ab555eea8859efb35ad2442ee138c98f0b6240e712',
         'code/brkraw-bids/metadata_bids_mrs.yaml': '655a1118795fc1fdd4bd4cc5ef1972616b4cb3f0aaa7640cff75dcde40ea5ef1',
         'code/brkraw-bids/s.yaml': '218f5c0fa741db1d1730b004310568db92f20b4811260eaac4b15f7011a6c82e',
         'dataset_description.json': '64ee52e4e893fa847c48fb4b1696fc88076b28b9e5baf04646ed1de52ea01ba6',
         'participants.json': '874a67c209e7315c80592e3dec96288d915c07a0825243f806bf32a3fe486fd2',
         'participants.tsv': '101450cc9cd3c9a215495fe8b8643590b896cb070ae9884fa7ea32e3432de93c',
         'sub-01/ses-a/anat/sub-01_ses-a_T1w.json': 'd0476e50fcfaffa9e50abc08aa0b29a27aefcbf52bbfdca815499bc5e4e6f67a',
         'sub-01/ses-a/anat/sub-01_ses-a_T1w.nii.gz': '914c0d76d08d878820c083c46cf3b7ca9853395255c43d66d9106e6b7983c567',
         'sub-02/extra/sub-02_mge.json': '0586472503f1a46a5bafea3a9fe3cdad3abbcc4d00ff0d6074b9ae391e3d79cb',
         'sub-02/extra/sub-02_mge.nii.gz': '06fa9d60da90715bf841d8964ccf7cda77dacd8f8767ee9eaa4dcd17a03384d5',
         'sub-03/anat/sub-03_chunk-1_T2w.json': 'c4f3ffe24143b42a3da9480540263cef914be19dc21d8ff163c81f6b8aaa2b81',
         'sub-03/anat/sub-03_chunk-1_T2w.nii.gz': '914c0d76d08d878820c083c46cf3b7ca9853395255c43d66d9106e6b7983c567',
         'sub-03/anat/sub-03_chunk-2_T2w.json': 'c4f3ffe24143b42a3da9480540263cef914be19dc21d8ff163c81f6b8aaa2b81',
         'sub-03/anat/sub-03_chunk-2_T2w.nii.gz': 'aa79d9218e3b49ad5eae8896b7030f90fc62056c2b3a43ebb1649bedc940900b',
         'sub-04/func/sub-04_task-rest_run-1_bold.json': '3fd3338d8288d76273f04c655a29fab39a8550273cda0bc20d812a7ac999ef5f',
         'sub-04/func/sub-04_task-rest_run-1_bold.nii.gz': 'c3fc9ef09c02e34a0ffb398a5272428cd7a6114c5f4d3654d53d259090154e36',
         'sub-04/func/sub-04_task-rest_run-2_bold.json': '9e6a8a168cfa7d0d171602f0a3d469edc1b407af33488ee246fb19c3353be450',
         'sub-04/func/sub-04_task-rest_run-2_bold.nii.gz': 'c3fc9ef09c02e34a0ffb398a5272428cd7a6114c5f4d3654d53d259090154e36',
         'sub-05/dwi/sub-05_dwi.json': '1e61f2ade2679102151e280fbf533b85d82751c8d02d864da783fd1cd06ad98c',
         'sub-05/dwi/sub-05_dwi.nii.gz': 'ffb731c2eee6371bad7eb7687536ec4ccc72748cb9bdcd757f34fbed4d9058cd',
         'sub-08/anat/sub-08_odd.json': 'd0476e50fcfaffa9e50abc08aa0b29a27aefcbf52bbfdca815499bc5e4e6f67a',
         'sub-08/anat/sub-08_odd.nii.gz': '914c0d76d08d878820c083c46cf3b7ca9853395255c43d66d9106e6b7983c567'},
 'plain': {'.bidsignore': 'b2a738325bdb314796e9c0584693c553b0358d895a3deb2c870d2adb7fbaac19',
           '.brkraw-bids/datasheet.csv': '03719ab884013801af1e8c3e1eb46a66bbacfc42771d0172f537ebd6073e4902',
           '.brkraw-bids/report.json': '959784e57d042ab2eec897fc692f87beb7166054e1410311e53d92074b5391f3',
           '.brkraw-bids/state.json': '80cf844d8b43f02e583c5819cc5995435464b370a62ca279d2ec847bd26cf331',
           'README': '07c19c0d8c264adcc4945ce9b649e2b1f138ff5625004bac3fb91220cd5753e5',
           'code/brkraw-bids/_fallback.yaml': 'd70f1fe6b96ed2379cb3838c1f2da2ff3d93c31f92508589149ec9878e689dd2',
           'code/brkraw-bids/metadata_bids_anat.yaml': 'a35d5882145bcbe5ae7350ab10171615c8805c0c1cbb3e15ffa6d5c0c540a35b',
           'code/brkraw-bids/metadata_bids_dwi.yaml': '403624d9adebd869c957b1544392824594e4fba4801cbb31b316b9fc64dfaa6b',
           'code/brkraw-bids/metadata_bids_extra.yaml': '9571906f1d63587e8ea46163b44e9bb8215a9fa1e628f43987eae9cb484dcefc',
           'code/brkraw-bids/metadata_bids_func.yaml': 'aed4a76fc8e012a5a9ebe4ab555eea8859efb35ad2442ee138c98f0b6240e712',
           'code/brkraw-bids/metadata_bids_mrs.yaml': '655a1118795fc1fdd4bd4cc5ef1972616b4cb3f0aaa7640cff75dcde40ea5ef1',
           'code/brkraw-bids/s.yaml': '26fb6d2cb0a09576113e68c3440a22c5c79dbded6a8d941bea8b84f608abff35',
           'dataset_description.json': '64ee52e4e893fa847c48fb4b1696fc88076b28b9e5baf04646ed1de52ea01ba6',
           'participants.json': '874a67c209e7315c80592e3dec96288d915c07a0825243f806bf32a3fe486fd2',
           'participants.tsv': '101450cc9cd3c9a215495fe8b8643590b896cb070ae9884fa7ea32e3432de93c',
           'sub-01/ses-a/anat/sub-01_ses-a_T1w.json': '4e9cc730a75dc37ec8ed9e78e20c9c0c4375f8500c28460b0530a6e52c1049f2',
           'sub-01/ses-a/anat/sub-01_ses-a_T1w.nii.gz': '914c0d76d08d878820c083c46cf3b7ca9853395255c43d66d9106e6b7983c567',
           'sub-02/extra/sub-02_mge.json': '3d05729cd9d71a6d899b573e5685b8e5c55a486dae86c392cbfb609abec0eddb',
           'sub-02/extra/sub-02_mge.nii.gz': '06fa9d60da90715bf841d8964ccf7cda77dacd8f8767ee9eaa4dcd17a03384d5',
           'sub-03/anat/sub-03_chunk-1_T2w.json': '12910b20768ccab146513100e74caa3ed2c39ad059df38f2dc0247cc0757adae',
           'sub-03/anat/sub-03_chunk-1_T2w.nii.gz': '914c0d76d08d878820c083c46cf3b7ca9853395255c43d66d9106e6b7983c567',
           'sub-03/anat/sub-03_chunk-2_T2w.json': '12910b20768ccab146513100e74caa3ed2c39ad059df38f2dc0247cc0757adae',
           'sub-03/anat/sub-03_chunk-2_T2w.nii.gz': 'aa79d9218e3b49ad5eae8896b7030f90fc62056c2b3a43ebb1649bedc940900b',
           'sub-04/func/sub-04_task-rest_run-1_bold.json': '39df864a9ae6f4f8373a4b9ae26a6205f9e9bf06bea679d73818cbd71b63ff5c',
           'sub-04/func/sub-04_task-rest_run-1_bold.nii.gz': 'c3fc9ef09c02e34a0ffb398a5272428cd7a6114c5f4d3654d53d259090154e36',
           'sub-04/func/sub-04_task-rest_run-2_bold.json': '30cdbb6c447e44fc995673c967e096987c53510912fb6d14cb50889c8b4a2cc2',
           'sub-04/func/sub-04_task-rest_run-2_bold.nii.gz': 'c3fc9ef09c02e34a0ffb398a5272428cd7a6114c5f4d3654d53d259090154e36',
           'sub-05/dwi/sub-05_dwi.json': '322d787e359c6e006d3cbcf46bf09fed112be34809ee9404df8c04b30dedd28e',
           'sub-05/dwi/sub-05_dwi.nii.gz': 'ffb731c2eee6371bad7eb7687536ec4ccc72748cb9bdcd757f34fbed4d9058cd',
           'sub-08/anat/sub-08_odd.json': '4e9cc730a75dc37ec8ed9e78e20c9c0c4375f8500c28460b0530a6e52c1049f2',
           'sub-08/anat/sub-08_odd.nii.gz': '914c0d76d08d878820c083c46cf3b7ca9853395255c43d66d9106e6b7983c567'}}


if __name__ == "__main__":
    import os
    import pprint
    import tempfile

    from pytest import MonkeyPatch

    import brkraw_bids
    from brkraw_bids.schema import load_bids_schema
    print(f"# {brkraw_bids.__file__}, BIDS schema {load_bids_schema().schema_version}")
    made = {}
    for name in ("plain", "map"):
        with tempfile.TemporaryDirectory() as folder, MonkeyPatch.context() as patch:
            patch.setenv("BRKRAW_CONFIG_HOME", os.path.join(folder, "config"))
            portable(patch, folder)
            root = write_dataset(folder, name == "map")
            made[name] = file_hashes(root, folder)
            if os.environ.get("SHOW"):
                os.system(f"cd {root} && find . -type f | sort && cat .brkraw-bids/*.json code/brkraw-bids/* *.json *.tsv")
    pprint.pprint(made, width=130)
