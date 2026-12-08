"""Reader for the ``bids:`` section of brkraw hook manifests.

Never raises on bad input: every defect becomes a problem on the mapping.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, List, Mapping, Optional, Tuple

import yaml

__all__ = ["HookMapping", "read_mapping", "discover", "root_report"]


@dataclass
class HookMapping:
    name: str
    version: str
    manifest_path: Path
    context_map: Optional[Path] = None
    metadata_spec: Optional[Path] = None
    schema_overlay: Optional[Path] = None
    suffixes: List[Tuple[str, str, str]] = field(default_factory=list)
    problems: List[Tuple[str, str]] = field(default_factory=list)

    @property
    def has_error(self) -> bool:
        return any(level == "error" for level, _ in self.problems)


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _resolve(base: Path, key: str, value: Any, problems: list) -> Optional[Path]:
    if not isinstance(value, str) or not value:
        problems.append(("error", f"bids.{key}: must be a relative path string"))
        return None
    if value.startswith(("/", "\\")) or Path(value).is_absolute() or (len(value) > 1 and value[1] == ":"):
        problems.append(("error", f"bids.{key}: absolute path not allowed: {value}"))
        return None
    full = base / value
    try:
        full.resolve().relative_to(base.resolve())
    except ValueError:
        problems.append(("error", f"bids.{key}: path escapes the package directory: {value}"))
        return None
    if not full.is_file():
        problems.append(("error", f"bids.{key}: file not found: {value}"))
        return None
    return full


def _listed(manifest: Mapping[str, Any], section: str, value: Any) -> bool:
    try:
        target = Path(str(value)).as_posix()
        return any(Path(str(x)).as_posix() == target for x in _as_list(manifest.get(section)))
    except Exception:
        return False


def _entity_names(schema: Any) -> set:
    names: set = set()
    try:
        for key, spec in schema._raw["objects"]["entities"].items():
            names.add(str(key))
            try:
                names.add(str(spec["name"]))
            except Exception:
                pass
    except Exception:
        pass
    return names


def _check_overlay(path: Path, schema: Any, name: str, problems: list, suffixes: list) -> None:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        problems.append(("error", f"schema_overlay: cannot read {path.name}: {exc}"))
        return
    if not isinstance(data, Mapping):
        problems.append(("error", "schema_overlay: must be a mapping"))
        return
    objects = data.get("objects")
    if not isinstance(objects, Mapping) or not isinstance(objects.get("suffixes"), Mapping):
        problems.append(("error", "schema_overlay: objects.suffixes must be a mapping"))
        return
    for sname, sdef in objects["suffixes"].items():
        if not isinstance(sdef, Mapping) or "value" not in sdef:
            problems.append(("error", f"schema_overlay: objects.suffixes.{sname} must be a mapping with 'value'"))
    rules = data.get("rules")
    raw = rules.get("files") if isinstance(rules, Mapping) else None
    raw = raw.get("raw") if isinstance(raw, Mapping) else None
    if not isinstance(raw, Mapping):
        problems.append(("error", "schema_overlay: rules.files.raw must be a mapping"))
        return
    known_entities = _entity_names(schema)
    pairs: list = []

    def walk(node: Mapping, keypath: str) -> None:
        for key, rule in node.items():
            kp = f"{keypath}.{key}"
            if not isinstance(rule, Mapping):
                problems.append(("error", f"schema_overlay: {kp} must be a mapping"))
                continue
            if not any(k in rule for k in ("datatypes", "suffixes", "entities", "extensions")):
                walk(rule, kp)
                continue
            ok = True
            for fld, typ, word in (("datatypes", list, "list"), ("suffixes", list, "list"),
                                   ("entities", Mapping, "mapping"), ("extensions", list, "list")):
                if not isinstance(rule.get(fld), typ):
                    problems.append(("error", f"schema_overlay: {kp}.{fld} must be a {word}"))
                    ok = False
            if not ok:
                continue
            for ent in rule["entities"]:
                if str(ent) not in known_entities:
                    problems.append(("error", f"schema_overlay: {kp}.entities: new entity "
                                              f"{ent!r} is not in the BIDS schema (new entities are refused)"))
            for dt in rule["datatypes"]:
                for sf in rule["suffixes"]:
                    pairs.append((str(dt), str(sf)))

    walk(raw, "rules.files.raw")
    seen = set()
    for dt, sf in pairs:
        if (dt, sf) in seen:
            continue
        seen.add((dt, sf))
        try:
            known = bool(schema.is_known(dt, sf))
        except Exception:
            known = False
        if known:
            suffixes.append((dt, sf, "standard"))
            problems.append(("warning", f"{dt}/{sf}: the official definition wins over the overlay of {name}"))
        else:
            suffixes.append((dt, sf, "overlay"))


def read_mapping(name: str, version: str, manifest_path: Any, schema: Any) -> Optional[HookMapping]:
    mp = Path(manifest_path)
    m = HookMapping(name=str(name), version=str(version), manifest_path=mp)
    try:
        manifest = yaml.safe_load(mp.read_text(encoding="utf-8"))
    except Exception as exc:
        m.problems.append(("error", f"cannot read manifest {mp}: {exc}"))
        return m
    if not isinstance(manifest, Mapping) or "bids" not in manifest:
        return None
    section = manifest["bids"]
    if not isinstance(section, Mapping):
        m.problems.append(("error", "bids: must be a mapping"))
        return m
    ver = section.get("version")
    if ver != 1 or isinstance(ver, bool):
        m.problems.append(("error", f"bids.version must be 1, got {ver!r}"))
        return m
    base = mp.parent
    for key, listing in (("context_map", "context_maps"), ("metadata_spec", "specs"), ("schema_overlay", None)):
        if section.get(key) is None:
            continue
        path = _resolve(base, key, section[key], m.problems)
        setattr(m, key, path)
        if path is not None and listing and not _listed(manifest, listing, section[key]):
            m.problems.append(("warning", f"bids.{key} {section[key]} is not listed under {listing}; "
                                          f"brkraw hook install will not install it"))
    if m.schema_overlay is not None:
        try:
            _check_overlay(m.schema_overlay, schema, m.name, m.problems, m.suffixes)
        except Exception as exc:  # defensive: never raise
            m.problems.append(("error", f"schema_overlay: unexpected failure: {exc}"))
    return m


def _core_hooks() -> list:
    from brkraw.apps.hook import core
    out: list = []
    for hook in core.list_hooks():
        manifest: Optional[Path] = None
        err: Optional[str] = None
        try:
            dist = hook.get("dist")
            if dist is None:
                err = "hook distribution not available"
            else:
                manifest = core._find_manifest(dist, packages=hook.get("packages"))
                if manifest is None:
                    err = "no hook manifest found"
        except Exception as exc:
            err = f"cannot locate hook manifest: {exc}"
        out.append((str(hook.get("name")), str(hook.get("version") or ""), manifest, err))
    return out


def discover(schema: Any, hooks: Optional[Iterable[Tuple[str, str, Any]]] = None) -> List[HookMapping]:
    if hooks is None:
        try:
            items = _core_hooks()
        except Exception as exc:
            return [HookMapping("brkraw", "", Path("."), problems=[("error", f"cannot list hooks: {exc}")])]
    else:
        items = [(n, v, p, None) for n, v, p in hooks]
    result: List[HookMapping] = []
    for name, version, path, err in items:
        if path is None:
            result.append(HookMapping(name, version, Path("."),
                                      problems=[("error", err or "no hook manifest found")]))
            continue
        try:
            m = read_mapping(name, version, path, schema)
        except Exception as exc:
            m = HookMapping(name, version, Path(path), problems=[("error", f"cannot read manifest: {exc}")])
        if m is not None:
            result.append(m)
    return sorted(result, key=lambda x: x.name)


def _rule_entries(root: Path) -> List[Mapping[str, Any]]:
    """metadata_spec rule entries of every rule file under ``<root>/rules`` (never raises)."""
    entries: List[Mapping[str, Any]] = []
    rules_dir = root / "rules"
    try:
        files = sorted(list(rules_dir.rglob("*.yaml")) + list(rules_dir.rglob("*.yml")))
    except Exception:
        return entries
    for path in files:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        items = data.get("metadata_spec") if isinstance(data, Mapping) else None
        if isinstance(items, list):
            entries.extend(i for i in items if isinstance(i, Mapping))
    return entries


def _is_default_rule(entry: Mapping[str, Any]) -> bool:
    use = entry.get("use")
    return entry.get("name") == "metadata-dicom" or (
        isinstance(use, str) and Path(use).name == "metadata_dicom.yaml")


def root_report(root: Any = None) -> List[str]:
    """Report lines on the config root: are the BIDS rules installed, does the default rule have a priority."""
    try:
        from brkraw.core import config as config_core
        base = config_core.resolve_root(root)
    except Exception as exc:
        return [f"config root: cannot resolve ({exc})"]
    entries = _rule_entries(base)
    lines = [f"config root: {base}"]
    installed = any(str(e.get("name", "")).startswith("bids-") for e in entries)
    lines.append("  brkraw-bids rules: " + ("installed" if installed else
                                           "not installed (run: brkraw hook install brkraw-bids)"))
    defaults = [e for e in entries if _is_default_rule(e)]
    if not defaults:
        lines.append("  default metadata rule: not found")
        return lines
    priority = defaults[0].get("priority")
    has_priority = isinstance(priority, int) and not isinstance(priority, bool)
    lines.append("  default metadata rule: " + (f"priority {priority}" if has_priority else "no priority"))
    if not has_priority:
        lines.append("  warning: the default metadata rule has no priority, so BIDS base specs lose to it; "
                     "add 'priority: -100' to that entry in <root>/rules/00_default.yaml")
    return lines
