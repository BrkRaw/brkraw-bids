"""BIDS schema access built on bidsschematools.

Entity order, allowed entities, label formats and datatypes/suffixes all come
from the loaded schema; nothing about BIDS is hard-coded here.
"""

from __future__ import annotations

import copy
import logging
import re
import warnings
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from bidsschematools import schema as _bst_schema

SUPPORTED_BIDS_RANGE = ((1, 10), (1, 11))  # inclusive (major, minor) bounds


_log = logging.getLogger(__name__)


class _Unsupported(Exception):
    """A selector form the small evaluator does not understand."""


_STR = r"""(?:"[^"]*"|'[^']*')"""


def _operand(text: str, ctx: Mapping[str, Any]) -> Any:
    text = text.strip()
    if re.fullmatch(_STR, text):
        return text[1:-1]
    if text == "true":
        return True
    if text == "false":
        return False
    if text == "null":
        return None
    if re.fullmatch(r"-?\d+(\.\d+)?", text):
        return float(text) if "." in text else int(text)
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        parts = re.findall(_STR + r"|[^,\s][^,]*", inner)
        return [_operand(p, ctx) for p in parts]
    if text in ("datatype", "suffix", "extension", "modality"):
        return ctx[text]
    m = re.fullmatch(r"(entities|sidecar)\.(\w+)", text)
    if m:
        scope = ctx[m.group(1)]
        if scope is None:
            raise _Unsupported(f"{m.group(1)} unavailable: {text}")
        return scope.get(m.group(2))
    raise _Unsupported(f"operand {text!r}")


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _eval_selector(expr: str, ctx: Mapping[str, Any]) -> bool:
    expr = expr.strip()
    if expr == "true":
        return True
    if expr == "false":
        return False
    if expr.startswith("!"):
        rest = expr[1:].strip()
        if rest.startswith("(") and rest.endswith(")"):
            rest = rest[1:-1]
        return not _eval_selector(rest, ctx)
    m = re.fullmatch(r"(" + _STR + r")\s+in\s+(entities|sidecar)", expr)
    if m:
        scope = ctx[m.group(2)]
        if scope is None:
            raise _Unsupported("sidecar unavailable")
        return m.group(1)[1:-1] in scope
    m = re.fullmatch(r"intersects\((.+?),\s*(\[.*\])\)", expr)
    if m:
        left = _as_list(_operand(m.group(1), ctx))
        right = _as_list(_operand(m.group(2), ctx))
        return any(x in right for x in left if x is not None)
    m = re.fullmatch(r"match\((\w+),\s*(" + _STR + r")\)", expr)
    if m:
        value = _operand(m.group(1), ctx)
        return value is not None and re.search(m.group(2)[1:-1], str(value)) is not None
    m = re.fullmatch(r"(.+?)\s*(==|!=)\s*(.+)", expr)
    if m:
        left = _operand(m.group(1), ctx)
        right = _operand(m.group(3), ctx)
        same = left == right and type(left) is type(right) if isinstance(left, bool) or isinstance(right, bool) else left == right
        return same if m.group(2) == "==" else not same
    m = re.fullmatch(r"entities\.\w+", expr)
    if m:
        return bool(_operand(expr, ctx))
    raise _Unsupported(f"selector {expr!r}")


__all__ = ["BidsSchema", "apply_overlays", "load_bids_schema", "SUPPORTED_BIDS_RANGE"]


def _parse_version(text: str) -> Optional[tuple]:
    m = re.match(r"^\s*(\d+)\.(\d+)", str(text))
    return (int(m.group(1)), int(m.group(2))) if m else None


class BidsSchema:
    """Query helper over a loaded BIDS schema namespace."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self.schema_version = str(raw["schema_version"])
        self.bids_version = str(raw["bids_version"])
        parsed = _parse_version(self.bids_version)
        low, high = SUPPORTED_BIDS_RANGE
        if parsed is None or not (low <= parsed <= high):
            warnings.warn(
                f"BIDS version {self.bids_version} is outside the tested range "
                f"{low[0]}.{low[1]}-{high[0]}.{high[1]}",
                UserWarning,
                stacklevel=3,
            )
        # short key -> schema entity key, and rules order
        entities = raw["objects"]["entities"]
        self._short_to_long = {entities[k]["name"]: k for k in entities}
        self._long_to_short = {k: v for v, k in self._short_to_long.items()}
        self._order = [self._long_to_short[k] for k in raw["rules"]["entities"]
                       if k in self._long_to_short]
        # (datatype, suffix) -> (hook name, {short entity: level}); filled by with_overlays
        self._overlays: dict = {}

    def with_overlays(self, mappings: Any) -> "BidsSchema":
        """New schema view that also knows the overlay pairs of hook ``mappings``.

        The original is unchanged. Mappings with errors, or without a schema
        overlay file, are skipped. A pair the official schema defines keeps its
        official definition; the overlay entry is ignored.
        """
        view = copy.copy(self)
        view._overlays = dict(self._overlays)
        for m in mappings or []:
            try:
                if getattr(m, "has_error", False) or getattr(m, "schema_overlay", None) is None:
                    continue
                self._read_overlay(view, str(m.name), Path(m.schema_overlay))
            except Exception as exc:  # never fail on a hook file
                _log.debug("overlay of %s skipped: %s", getattr(m, "name", "?"), exc)
        return view

    def _read_overlay(self, view: "BidsSchema", name: str, path: Path) -> None:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        node = data["rules"]["files"]["raw"]
        found: dict = {}

        def walk(n: Mapping) -> None:
            for rule in n.values():
                if not isinstance(rule, Mapping):
                    continue
                if not any(k in rule for k in ("datatypes", "suffixes", "entities", "extensions")):
                    walk(rule)
                    continue
                levels: dict = {}
                for ent, level in dict(rule.get("entities") or {}).items():
                    if isinstance(level, Mapping):
                        level = level.get("level", "optional")
                    short = self._long_to_short.get(str(ent))
                    if short is None and str(ent) in self._short_to_long:
                        short = str(ent)
                    if short is not None:
                        levels[short] = str(level)
                for dt in rule.get("datatypes") or []:
                    for sf in rule.get("suffixes") or []:
                        cur = found.setdefault((str(dt), str(sf)), {})
                        for k, v in levels.items():
                            if cur.get(k) != "required":
                                cur[k] = v

        walk(node)
        for (dt, sf), levels in found.items():
            if self.is_known(dt, sf) or (dt, sf) in view._overlays:
                continue
            view._overlays[(dt, sf)] = (name, levels)

    def overlay_source(self, datatype: str, suffix: str) -> Optional[str]:
        """Name of the hook whose overlay defines the pair, or None."""
        hit = self._overlays.get((datatype, suffix))
        return hit[0] if hit else None

    def entity_order(self) -> list:
        """Short entity keys in schema order."""
        return list(self._order)

    def metadata_field(self, name: str) -> Optional[Any]:
        """Schema definition of metadata (sidecar) field ``name``, or None if unknown."""
        try:
            return self._raw["objects"]["metadata"][name]
        except (KeyError, TypeError, AttributeError):
            return None

    def _modality_of(self, datatype: str) -> Optional[str]:
        try:
            for name, spec in self._raw["rules"]["modalities"].items():
                if datatype in list(spec.get("datatypes", [])):
                    return str(name)
        except (KeyError, TypeError, AttributeError):
            pass
        return None

    def required_sidecar_fields(
        self,
        datatype: str,
        suffix: str,
        *,
        entities: Optional[Mapping[str, Any]] = None,
        sidecar: Optional[Mapping[str, Any]] = None,
        extension: str = ".nii.gz",
    ) -> list:
        """Names of sidecar fields the schema requires for a file (see ``sidecar_fields``)."""
        return self.sidecar_fields(datatype, suffix, entities=entities, sidecar=sidecar,
                                   extension=extension, levels=("required",))

    def sidecar_fields(
        self,
        datatype: str,
        suffix: str,
        *,
        entities: Optional[Mapping[str, Any]] = None,
        sidecar: Optional[Mapping[str, Any]] = None,
        extension: str = ".nii.gz",
        levels: Any = ("required", "recommended"),
    ) -> list:
        """Names of sidecar fields the schema lists for a file at one of ``levels``.

        Every rule of ``rules.sidecars`` applies when all of its selectors
        evaluate true for this file. A selector that cannot be evaluated (an
        unsupported form, or a sidecar selector while ``sidecar`` is None)
        makes the rule not apply.
        """
        ctx = {
            "datatype": datatype,
            "suffix": suffix,
            "extension": extension,
            "modality": self._modality_of(datatype),
            "entities": dict(entities) if entities is not None else {},
            "sidecar": dict(sidecar) if sidecar is not None else None,
        }
        out: list = []
        try:
            groups = self._raw["rules"]["sidecars"]
            metadata = self._raw["objects"]["metadata"]
        except (KeyError, TypeError, AttributeError):
            return out
        for group in groups.values():
            for rule in group.values():
                try:
                    selectors = [str(s) for s in rule.get("selectors", [])]
                    if not all(_eval_selector(s, ctx) for s in selectors):
                        continue
                except _Unsupported as exc:
                    _log.debug("sidecar rule skipped: %s", exc)
                    continue
                for key, level in rule.get("fields", {}).items():
                    if isinstance(level, Mapping):
                        level = level.get("level", "optional")
                    if str(level) not in levels:
                        continue
                    try:
                        name = str(metadata[key]["name"])
                    except (KeyError, TypeError, AttributeError):
                        name = str(key)
                    if name not in out:
                        out.append(name)
        return out

    def _rules(self, datatype: str, suffix: str) -> list:
        out = []
        raw_rules = self._raw["rules"]["files"]["raw"]
        for group in raw_rules.values():
            for rule in group.values():
                if datatype in rule.get("datatypes", []) and suffix in rule.get("suffixes", []):
                    out.append(rule)
        return out

    def is_known(self, datatype: str, suffix: str) -> bool:
        return bool(self._rules(datatype, suffix))

    def allowed_entities(self, datatype: str, suffix: str) -> dict:
        """Map short entity key -> requirement level, in schema entity order."""
        levels: dict = {}
        if not self.is_known(datatype, suffix) and (datatype, suffix) in self._overlays:
            levels = self._overlays[(datatype, suffix)][1]
            return {k: levels[k] for k in self._order if k in levels}
        for rule in self._rules(datatype, suffix):
            for long, level in rule.get("entities", {}).items():
                if isinstance(level, Mapping):
                    level = level.get("level", "optional")
                short = self._long_to_short.get(long)
                if short is None:
                    continue
                if levels.get(short) != "required":
                    levels[short] = str(level)
        return {k: levels[k] for k in self._order if k in levels}

    def check_label(self, entity: str, value: Any) -> None:
        long = self._short_to_long.get(entity)
        if long is None:
            raise ValueError(f"unknown entity {entity!r}")
        spec = self._raw["objects"]["entities"][long]
        text = str(value)
        enum = spec.get("enum")
        if enum is not None and text not in [str(e) for e in enum]:
            raise ValueError(f"invalid value {text!r} for entity {entity!r}: not in {list(enum)}")
        fmt = spec.get("format")
        if fmt is not None:
            pattern = self._raw["objects"]["formats"][fmt]["pattern"]
            if not re.fullmatch(pattern, text):
                raise ValueError(
                    f"invalid {fmt} {text!r} for entity {entity!r} (pattern {pattern})"
                )

    def build_filename(
        self,
        entities: Mapping[str, Any],
        suffix: str,
        extension: str,
        datatype: str,
    ) -> str:
        if not self.is_known(datatype, suffix) and self.overlay_source(datatype, suffix) is None:
            raise ValueError(f"unknown datatype/suffix combination {datatype!r}/{suffix!r}")
        allowed = self.allowed_entities(datatype, suffix)
        given = {k: v for k, v in entities.items() if v is not None and str(v) != ""}
        for key in entities:
            if key not in self._short_to_long:
                raise ValueError(f"unknown entity {key!r}")
        for key in given:
            if key not in allowed:
                raise ValueError(f"entity {key!r} is not allowed for {datatype}/{suffix}")
        for key, level in allowed.items():
            if level == "required" and key not in given:
                raise ValueError(f"missing required entity {key!r} for {datatype}/{suffix}")
        parts = []
        for key in self._order:
            if key in given:
                self.check_label(key, given[key])
                parts.append(f"{key}-{given[key]}")
        parts.append(suffix)
        return "_".join(parts) + extension


def apply_overlays(schema: BidsSchema, overlays: Any = None) -> BidsSchema:
    """``schema`` with hook overlays: ``overlays`` is a list of HookMapping, or None to discover installed hooks."""
    if overlays is None:
        try:
            from .hooks import discover
            overlays = discover(schema)
        except Exception as exc:
            _log.debug("hook discovery failed: %s", exc)
            overlays = []
    return schema.with_overlays(overlays)


def load_bids_schema(source: Union[str, Path, None] = None) -> BidsSchema:
    """Load the installed schema (None) or one from a local path."""
    import logging
    logger = logging.getLogger("bidsschematools")
    old_level = logger.level
    logger.setLevel(logging.CRITICAL + 1)
    try:
        raw = _bst_schema.load_schema() if source is None else _bst_schema.load_schema(Path(source))
    finally:
        logger.setLevel(old_level)
    return BidsSchema(raw)
