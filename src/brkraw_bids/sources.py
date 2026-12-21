"""Shared resolution of a datasheet ``Source`` against a raw root.

A Source is the path relative to the raw root (POSIX separators); ``"."`` or
``""`` is the raw root itself. It may name a study folder or archive (``.zip``,
``.pvdatasets``) that is a direct child of the raw root or sits inside a child
folder (for example a session dataset folder holding the scanner zip).
helper, contextmap and convert all go through these functions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Tuple, Union

__all__ = ["ARCHIVE_SUFFIXES", "DEFAULT_DEPTH", "resolve_source", "source_present",
           "discover_sources"]

ARCHIVE_SUFFIXES = (".zip", ".pvdatasets")
DEFAULT_DEPTH = 1


def resolve_source(raw_root: Union[str, Path], source: str) -> Path:
    """Path of ``source`` under ``raw_root`` ("" and "." mean the root itself)."""
    root = Path(raw_root)
    return root if source in ("", ".") else root / source


def source_present(raw_root: Union[str, Path], source: str) -> bool:
    """False only when the Source's top-level entry is absent from the raw root.

    A Source inside a folder that exists but is empty (a disconnected dataset
    folder) still counts as present: the content is away, not removed.
    """
    if source in ("", "."):
        return True
    top = Path(source.replace("\\", "/")).parts[:1]
    return bool(top) and (Path(raw_root) / top[0]).exists()


def _entries(folder: Path) -> List[Path]:
    out = []
    for child in sorted(folder.iterdir()):
        if child.name.startswith("."):
            continue
        if child.is_dir() or child.suffix.lower() in ARCHIVE_SUFFIXES:
            out.append(child)
    return out


def discover_sources(
    raw_root: Path,
    load: Callable[[Path], object],
    warns: List[str],
    depth: int = DEFAULT_DEPTH,
) -> List[Tuple[str, object]]:
    """``(Source, loader)`` of every loadable entry under a multi-study root.

    A direct child that loads is a source. One that does not is searched
    ``depth`` levels deep for loadable folders and archives; when it holds
    none, a warning names the child.
    """
    found: List[Tuple[str, object]] = []

    def visit(path: Path, levels: int) -> bool:
        rel = path.relative_to(raw_root).as_posix()
        try:
            found.append((rel, load(path)))
            return True
        except Exception as exc:
            err = exc
        hit = False
        if levels > 0 and path.is_dir():
            for sub in _entries(path):
                hit = visit(sub, levels - 1) or hit
        if not hit:
            warns.append(f"cannot open {rel}: {err}")
        return hit

    for cand in _entries(raw_root):
        visit(cand, max(0, int(depth)))
    return found
