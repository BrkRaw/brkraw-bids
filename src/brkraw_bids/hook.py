"""brkraw converter hook entry point of brkraw-bids.

The hook only installs specs, rules and transforms (see ``brkraw_hook.yaml``); it
does not override the converter, so ``HOOK`` is empty.
"""
from __future__ import annotations

HOOK: dict = {}

__all__ = ["HOOK"]
