"""The files brkraw-bids keeps in ``code/brkraw-bids/``, and their names.

A study (a Source of the datasheet) names its own context map. A stem that could meet a name of
our files, ignoring case, is written as ``source-<stem>``; ``source-`` stems are escaped too, so
two studies never meet through this. Every other name stays as earlier versions wrote it.
"""

from __future__ import annotations

__all__ = ["CODE_RELDIR", "OPTIONS_FILE", "FALLBACK_NAME", "SPEC_PREFIX", "map_file_name", "spec_file_name"]

CODE_RELDIR = "code/brkraw-bids"
OPTIONS_FILE = "_options.yaml"  # the options in force
FALLBACK_NAME = "_fallback"
SPEC_PREFIX = "metadata_bids_"
_ESCAPE = "source-"
_RESERVED = ("_", SPEC_PREFIX, _ESCAPE)  # starts of our names (and of escaped ones)


def map_file_name(stem: str) -> str:
    """File name of the context map of a study."""
    return f"{_ESCAPE if stem.casefold().startswith(_RESERVED) else ''}{stem}.yaml"


def spec_file_name(datatype: str) -> str:
    """File name of the metadata spec of a DataType."""
    return f"{SPEC_PREFIX}{datatype}.yaml"
