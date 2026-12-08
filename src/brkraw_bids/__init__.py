"""brkraw-bids."""

from importlib import metadata as _metadata

try:
    __version__ = _metadata.version("brkraw-bids")
except _metadata.PackageNotFoundError:  # not installed
    __version__ = "0+unknown"
