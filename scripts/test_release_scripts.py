from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_release_prep_touches_only_expected_files(tmp_path, monkeypatch):
    mod = _load("release_prep")
    init = tmp_path / "__init__.py"
    init.write_text("from importlib.metadata import version\n", encoding="utf-8")
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "x"\nversion = "0.1.0"\n'
        'classifiers = [\n    "Development Status :: 3 - Alpha",\n]\n',
        encoding="utf-8",
    )
    readme = tmp_path / "README.md"
    readme.write_text("brkraw-bids (v0.1.0)\n", encoding="utf-8")
    notes = tmp_path / "RELEASE_NOTES.md"
    monkeypatch.setattr(mod, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(mod, "PYPROJECT_PATH", pyproject)
    monkeypatch.setattr(mod, "README_PATH", readme)
    monkeypatch.setattr(mod, "RELEASE_NOTES_PATH", notes)
    monkeypatch.setattr(sys, "argv", ["release_prep.py", "--version", "0.2.0"])
    assert not hasattr(mod, "update_init_version")
    mod.main()
    assert 'version = "0.2.0"' in pyproject.read_text(encoding="utf-8")
    assert "(v0.2.0)" in readme.read_text(encoding="utf-8")
    assert notes.read_text(encoding="utf-8").startswith("# Release v0.2.0")
    assert init.read_text(encoding="utf-8") == "from importlib.metadata import version\n"


def test_tag_and_push_reads_pyproject_version(tmp_path, monkeypatch):
    mod = _load("tag_and_push")
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "x"\nversion = "1.2.3b4"\n', encoding="utf-8")
    monkeypatch.setattr(mod, "PYPROJECT_PATH", pyproject)
    assert mod.get_version() == "1.2.3b4"
