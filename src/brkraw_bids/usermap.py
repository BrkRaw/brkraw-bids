"""What a user context map decides per scan: convert, split, namespace values and file names.

``brkraw convert -M`` evaluates a map for every scan and writes what the map says.
``apply_user_map`` does the same for the rows of a datasheet, with brkraw's own functions,
before the plan is made:

- ``convert: false`` leaves the scan out;
- ``bids: {<entity>: ...}``, ``bids.datatype`` and ``bids.suffix`` fill the empty cells of a row
  (a filled cell wins);
- every part of ``split`` becomes an output of its own; its ``bids`` values win over the row;
- ``layout_template``, ``on_collision`` and the ``utils`` values name the files.

A name that BIDS does not allow is kept with the rule it breaks (``Row.rule``); convert
refuses it unless incomplete outputs are allowed. Sidecar fields are not handled here: the
map is included in the generated maps and brkraw's engine applies them.

Nothing the map gives is left out in silence: a field nobody reads, a value something else
wins over and a rule about a name no scan has become notes that name the scans (``Told``).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from .datasheet import Datasheet, Problem, Row
from .options import scans_text
from .plan import PlanError, _name, _plan_row
from .schema import BidsSchema

__all__ = ["Expanded", "References", "Told", "apply_user_map", "map_entities", "map_layout", "name_the_map", "needs_scans",
           "unread_everywhere"]

NAMESPACE = "bids"


@dataclass
class Expanded:
    """The datasheet after the user map: ``maps`` for the generated maps, ``plan`` for the outputs."""

    maps: Datasheet
    plan: Datasheet
    notes: List[str] = field(default_factory=list)
    exact_names: bool = True  # False: on_collision/utils.counter may change a rendered name


def needs_scans(user: Mapping[str, Any]) -> bool:
    """Whether the map decides something the plan depends on (not only sidecar fields)."""
    return any(k in user for k in ("convert", "split", NAMESPACE)) or bool(user["__meta__"].get("layout_template")) \
        or "TaskName" in (user.get("sidecar") or {}) or user["__meta__"].get("on_collision") == "suffix"


def map_layout(user: Mapping[str, Any]) -> Dict[str, Optional[str]]:
    """``layout_template`` and ``on_collision`` of the map, as arguments of ``build_context_maps``."""
    meta = user["__meta__"]
    return {"layout_template": meta.get("layout_template"), "on_collision": meta.get("on_collision")}


def map_entities(user: Mapping[str, Any], schema: BidsSchema) -> List[str]:
    """Entities the map can set: fields of ``bids``, also inside split parts."""
    found = set(user.get(NAMESPACE) or {})

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                if key == NAMESPACE and isinstance(value, Mapping):
                    found.update(value)
                walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)

    walk(user.get("split"))
    return [k for k in schema.entity_order() if k in found]


class Told:
    """Notes about what is left out: one line per text, with the scans it holds for."""

    def __init__(self) -> None:
        self.rows: Dict[str, List[Row]] = {}

    def add(self, text: str, row: Row) -> None:
        self.rows.setdefault(text, []).append(row)

    def notes(self) -> List[str]:
        return [f"context map: {scans_text(rows)}: {text}" for text, rows in self.rows.items()]


def _items(spec: Any) -> List[Any]:
    return spec if isinstance(spec, list) else [spec]


def _namespaces(user: Mapping[str, Any]) -> List[str]:
    from brkraw.specs.context_map import RESERVED
    return [k for k in user if k not in RESERVED and k != "__meta__"]


def _rules(user: Mapping[str, Any]) -> Iterator[Tuple[str, Any]]:
    """``(place, value spec)`` of every rule in the map."""
    for block in (*_namespaces(user), "sidecar"):
        for name, spec in (user.get(block) or {}).items():
            yield f"{block}.{name}", spec
    for block in ("convert", "split"):
        if block in user:
            yield block, user[block]


def _tags(user: Mapping[str, Any]) -> Set[str]:
    from brkraw.specs.context_map.output import template_tags
    template = user["__meta__"].get("layout_template")
    return set(template_tags(template)) if template else set()


def _split_parts(user: Mapping[str, Any]) -> Iterator[Tuple[int, Mapping[str, Any]]]:
    """``(number, part)`` of every split part in every rule form, whether a scan takes it or not."""
    for item in _items(user.get("split")):
        if not isinstance(item, Mapping):
            continue
        table = item.get("map")
        for parts in (item.get("value"), item.get("default"), *(table.values() if isinstance(table, Mapping) else ())):
            for number, part in enumerate(parts if isinstance(parts, (list, tuple)) else (), start=1):
                if isinstance(part, Mapping):
                    yield number, part


class _Readers:
    """Who reads a namespace field: BIDS names, the layout_template, or a rule that refers to it."""

    def __init__(self, user: Mapping[str, Any], entities: Sequence[str]) -> None:
        self.known = {f"{NAMESPACE}.{k}" for k in (*entities, "datatype", "suffix")}
        self.tags = _tags(user)
        self.refs: Set[str] = set()
        for _, spec in _rules(user):
            for item in _items(spec):
                if isinstance(item, Mapping):
                    self.refs.update(str(r) for r in (item.get("from"), *(item.get("when") or {})) if r is not None)

    def unread(self, space: str, name: Any, part: Optional[int] = None) -> str:
        """Why nobody reads a field ("" when somebody does); rules never see the values of a split part."""
        field_name = f"{space}.{name}"
        if field_name in self.known or field_name in self.tags or (part is None and field_name in self.refs):
            return ""
        where = f"{field_name} of split part {part}" if part is not None else field_name
        if space == NAMESPACE:
            return f"{where} is not a BIDS entity and no layout_template uses it: not applied"
        return f"{where} is used by no layout_template{'' if part is not None else ' and no rule'}: not applied"


def unread_everywhere(user: Mapping[str, Any], entities: Sequence[str], sheet: Datasheet,
                      seen: Sequence[str] = ()) -> List[str]:
    """Notes about names in the map that no scan needs to be read for; ``seen`` are texts told with their scans."""
    readers = _Readers(user, entities)
    found: List[str] = []
    for space in _namespaces(user):
        for name in user[space] or {}:
            found.append(readers.unread(space, name))
    for number, part in _split_parts(user):
        for space, values in part.items():
            if space not in ("axis", "frames", "sidecar") and isinstance(values, Mapping):
                found.extend(readers.unread(space, name, number) for name in values)
    given = {f"{space}.{name}" for space in _namespaces(user) for name in user[space] or {}}
    given |= {f"{space}.{name}" for _, part in _split_parts(user) for space, values in part.items()
              if isinstance(values, Mapping) for name in values}
    given |= {f"{NAMESPACE}.{name}" for name in (*sheet.entity_columns, *sheet.custom_columns, "sub", "datatype", "suffix")}
    notes = [f"context map: {text} (no scan to convert takes a value from it)" if "split" in user or NAMESPACE in user
             else f"context map: every scan: {text}" for text in dict.fromkeys(found) if text and text not in seen]
    return notes + [f"context map: every scan: layout_template asks for {{{tag}}}, which neither the map nor the datasheet "
                    "gives: it stays empty" for tag in sorted(readers.tags - readers.known - given)
                    if not tag.startswith("utils.")]


def name_the_map(problems: Sequence[Problem], sheet: Datasheet) -> List[Problem]:
    """``problems`` of the plan with the scan of each row; the value of a cell may come from the map."""
    rows = {r.number: r for r in sheet.rows}
    out: List[Problem] = []
    for p in problems:
        row = rows.get(p.row) if p.row is not None else None
        if row is not None and not p.file and not p.message.startswith(("scan ", "context map")):
            tail = " (the context map decides here too)" if p.column else ""
            p = replace(p, message=f"{scans_text([row])}: {p.message}{tail}")
        out.append(p)
    return out


class References:
    """Names in ``from`` and ``when`` that no scan has: such a rule never applies."""

    def __init__(self, user: Mapping[str, Any], blocks: Sequence[str]) -> None:
        self.asked: List[Tuple[str, str, bool]] = []
        spaces = _namespaces(user)
        given = {f"{space}.{name}" for space in spaces for name in user[space] or {}}
        for place, spec in _rules(user):
            if place.split(".")[0] not in blocks:
                continue
            for item in _items(spec):
                if not isinstance(item, Mapping):
                    continue
                refs = [*(item.get("when") or {}), *([item["from"]] if "from" in item and "default" not in item else [])]
                self.asked.extend((place, str(r), place.split(".")[0] in spaces) for r in refs
                                  if str(r) not in given and str(r) != "Session.ID")
        self.asked = list(dict.fromkeys(self.asked))
        self.found: Set[Tuple[str, str, bool]] = set()
        self.rows: List[Row] = []

    def look(self, row: Row, info: Mapping[str, Any], layered: Mapping[str, Any]) -> None:
        """Look the names up as brkraw does: a namespace field in ``info``, every other rule in ``layered``."""
        from brkraw.specs.context_map.logic import MISSING, resolve_ref
        self.rows.append(row)
        for entry in self.asked:
            if entry not in self.found and resolve_ref(entry[1], info if entry[2] else layered, _ids(row)) is not MISSING:
                self.found.add(entry)

    def notes(self) -> List[str]:
        return [f"context map: {scans_text(self.rows)}: {place} asks for {ref!r}, which no scan has: the rule never applies"
                for place, ref, _ in self.asked if (place, ref, _) not in self.found] if self.rows else []


def _ids(row: Row) -> Dict[str, Any]:
    scan, reco = int(row.key[1]), int(row.key[2]) if row.key[2] != "" else None
    return {"scanid": scan, "scan_id": scan, "recoid": reco, "reco_id": reco}


def _text(value: Any) -> str:
    """The text brkraw's template engine writes for a value."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "-".join(str(v) for v in value if v is not None and v != "")
    return str(value)


class _Conflicts:
    """Cells of the sheet that win over another value of the map, counted per column."""

    def __init__(self) -> None:
        self.rows: Dict[str, List[Row]] = {}

    def add(self, column: str, row: Row) -> None:
        self.rows.setdefault(column, []).append(row)

    def notes(self) -> List[str]:
        return [f"context map: {NAMESPACE}.{c} is not used for row {', '.join(str(r.number) for r in rows)}: "
                f"the datasheet gives a value ({scans_text(rows)})" for c, rows in self.rows.items()]


def _with_values(row: Row, values: Mapping[str, Any], entities: Sequence[str], *, over: bool,
                 conflicts: Optional[_Conflicts] = None) -> Row:
    """``row`` with the map's ``bids`` values in its empty cells.

    ``over`` (a split part): in all cells, and an empty value empties the cell, as in ``brkraw convert -M``.
    """
    ents = dict(row.entities)
    pair = {"datatype": row.datatype, "suffix": row.suffix}
    for key, value in values.items():
        text = _text(value)
        target = pair if key in pair else ents if key in entities else None
        if target is None or (text == "" and not over):
            continue
        if over or not target.get(key):
            target[key] = text
        elif target[key] != text and conflicts is not None:
            conflicts.add(key, row)
    return replace(row, entities=ents, datatype=pair["datatype"], suffix=pair["suffix"])


def _standard(row: Row, schema: BidsSchema) -> Tuple[Optional[str], str]:
    """``(path without extension, "")`` as the plan names the row, or ``(None, why not)``."""
    try:
        out, problem = _plan_row(replace(row, path=None), schema)
    except ValueError as exc:
        return None, str(exc)
    if out is None:
        return None, problem.message if problem is not None else ""
    return out.relpath[: -len(".nii.gz")], ""


def _read_name(path: str, schema: BidsSchema) -> Tuple[Dict[str, str], str, str]:
    """``(entities, datatype, suffix)`` of a BIDS path without extension; ValueError names the broken rule."""
    parts = path.split("/")
    if len(parts) < 3:
        raise ValueError("a BIDS file lies in sub-<label>[/ses-<label>]/<datatype>/")
    tokens = parts[-1].split("_")
    entities: Dict[str, str] = {}
    for token in tokens[:-1]:
        key, dash, value = token.partition("-")
        if not dash or not value:
            raise ValueError(f"{token!r} is not an entity (<key>-<label>)")
        entities[key] = value
    datatype, suffix = parts[-2], tokens[-1]
    stem = schema.build_filename(entities, suffix, "", datatype)
    if "sub" not in entities:
        raise ValueError("missing required entity 'sub'")
    want = [f"sub-{entities['sub']}"] + ([f"ses-{entities['ses']}"] if entities.get("ses") else []) + [datatype, stem]
    if parts != want:
        raise ValueError(f"BIDS writes this file as {'/'.join(want)}")
    return entities, datatype, suffix


@dataclass
class _Item:
    row: Row
    names: List[str]
    standard: Optional[str]
    why: str  # why the row has no standard name
    base: str = ""  # name of the output record when the scan has several slice packs


def apply_user_map(sheet: Datasheet, schema: BidsSchema, user: Mapping[str, Any],
                   loader_of: Callable[[str], Any]) -> Expanded:
    """The rows of ``sheet`` as the user map decides them (see module docs).

    ``loader_of`` gives the brkraw loader of a Source. Raises PlanError for map errors.
    """
    from brkraw.cli.commands import convert as core
    from brkraw.core import layout as layout_core
    from brkraw.specs.context_map import ContextMapError, plan_scan
    from brkraw.specs.context_map.logic import evaluate

    order = schema.entity_order()
    namespaces = _namespaces(user)
    template = user["__meta__"].get("layout_template")
    mode = str(user["__meta__"].get("on_collision") or "error")
    tags = _tags(user)
    readers = _Readers(user, order)
    references = References(user, [*namespaces, "convert", "split"])
    told = Told()
    conflicts = _Conflicts()
    notes: List[str] = []

    def unread(values: Mapping[str, Any], row: Row, part: Optional[int] = None) -> None:
        for space, fields in values.items():
            if space in namespaces and isinstance(fields, Mapping):
                for name, value in fields.items():
                    why = readers.unread(space, name, part)
                    if why and (part is not None or _text(value) != ""):
                        told.add(why, row)

    map_rows: List[Row] = []
    plan_rows: List[Row] = []
    items: List[_Item] = []
    problems: List[Problem] = []
    for row in sheet.rows:
        if not row.convert:
            map_rows.append(row)
            plan_rows.append(row)
            continue
        scan, reco = int(row.key[1]), int(row.key[2]) if row.key[2] != "" else None
        where = f"scan {scan} ({row.key[0] or '.'})"
        loader = loader_of(row.key[0])
        try:
            info, _ = layout_core.load_layout_info_parts(loader, scan, reco_id=reco)
            # the rules of convert and split see the metadata they see in "brkraw convert -M"
            meta = core._metadata_for_rules(loader, scan, reco, strict=False)
            plan = plan_scan(info, user, scan_id=scan, reco_id=reco, metadata=meta)
            layered = {**info, **meta, **plan.namespaces}
            references.look(row, info, layered)
            wanted = evaluate(user["convert"], layered, _ids(row)) if "convert" in user else None
            if wanted is not None and not isinstance(wanted, bool):
                told.add(f"convert: {wanted!r} is neither true nor false: the scan is converted", row)
            if not plan.convert:
                notes.append(f"{where}: not converted, the context map says convert: false")
                off = replace(row, convert_text="no")
                map_rows.append(off)
                plan_rows.append(off)
                continue
            parts: List[Tuple[Optional[int], Optional[Dict[str, Any]]]] = [(None, None)]
            if plan.split is not None and row.embedded:
                notes.append(f"{where}: the split of the context map is not used for the embedded water reference")
            elif plan.split is not None:
                core._check_split(loader, scan, reco, plan.split, namespaces)
                parts = [(n, dict(p)) for n, p in enumerate(plan.split, start=1)]
        except ContextMapError as exc:
            problems.append(Problem(row.number, None, f"context map, {where}: {exc}"))
            continue
        base = _with_values(row, plan.namespaces.get(NAMESPACE) or {}, order, over=False, conflicts=conflicts)
        map_rows.append(base)
        unread(plan.namespaces, row)
        packs = core._pack_count(loader, scan, reco) if template else 1
        for number, part in parts:
            new = base
            if part is not None:
                own = part.get(NAMESPACE) or {}
                new = replace(_with_values(base, own, order, over=True), part=part, part_no=number)
                unread(part, row, number)
                cells = {**row.entities, "datatype": row.datatype, "suffix": row.suffix}
                for name in own:
                    if cells.get(name) and _text(own[name]) != cells[name]:
                        told.add(f"{name}={cells[name]} of the datasheet is not used for split part {number}: "
                                 f"the map gives {_text(own[name]) or 'an empty value'}", row)
            task = ((part or {}).get("sidecar") or {}).get("TaskName") or plan.sidecar.get("TaskName")
            if task and "TaskName" in {*(user.get("sidecar") or {}), *((part or {}).get("sidecar") or {})} \
                    and not new.sidecar.get("TaskName") and not new.entities.get("task"):
                new = replace(new, sidecar={**new.sidecar, "TaskName": str(task)})
            standard, why = _standard(new, schema)
            item = _Item(new, [], standard, why)
            if template:
                item.why = ""  # the rule is told about the name the template gives
                values = core._flatten(info)
                values.update(core._flatten(core._namespaces_for_part(plan, part)))
                values.update({f"{NAMESPACE}.{k}": v for k, v in new.custom.items() if v != ""})
                values.update({f"{NAMESPACE}.{k}": v for k, v in new.entities.items() if v != ""})
                values.update({f"{NAMESPACE}.datatype": new.datatype, f"{NAMESPACE}.suffix": new.suffix})
                taken = {n for i in items for n in i.names}

                def empty(warning: str, row: Row = row, number: Optional[int] = number) -> None:
                    told.add(f"layout_template{f' for split part {number}' if number else ''}: {warning}", row)

                for pack in range(1, packs + 1):
                    item.names.append(_render(template, values, tags, taken | set(item.names), schema, standard,
                                              pack if packs > 1 else None, number, empty if pack == 1 else None))
                if packs > 1:
                    item.base = _render(template, values, tags, set(), schema, standard, None, number)
            elif standard is not None:
                item.names = [standard]
            elif new.entities.get("sub") and new.datatype and new.suffix and (
                    part is not None or new.entities != row.entities
                    or (new.datatype, new.suffix) != (row.datatype, row.suffix)):
                item.names = [_generic(new, schema)]  # the name the map asks for; the rule is told below
            items.append(item)
            plan_rows.append(new)
    if problems:
        raise PlanError(problems)

    _settle_names(items, plan_rows, schema, mode)
    notes.extend([*conflicts.notes(), *told.notes(), *references.notes(),
                  *unread_everywhere(user, order, sheet, list(told.rows))])
    columns = [c for c in order if c in {*sheet.entity_columns, *map_entities(user, schema)}]
    return Expanded(replace(sheet, rows=map_rows), replace(sheet, rows=plan_rows, entity_columns=columns), notes,
                    exact_names=mode == "error" and "utils.counter" not in tags)


def _generic(row: Row, schema: BidsSchema) -> str:
    from brkraw.cli.commands.convert import _sanitize_filename
    folder = f"sub-{row.entities['sub']}" + (f"/ses-{row.entities['ses']}" if row.entities.get("ses") else "")
    return _sanitize_filename(f"{folder}/{row.datatype}/{_name(row, schema)}").replace("\\", "/")


def _render(template: str, values: Mapping[str, Any], tags: set, taken: set, schema: BidsSchema,
            standard: Optional[str], pack: Optional[int], part: Optional[int],
            empty: Optional[Callable[[str], None]] = None) -> str:
    """One name from the map's template, cleaned as ``brkraw convert`` cleans it."""
    from brkraw.cli.commands.convert import _sanitize_filename
    from brkraw.specs.context_map.output import render_template, utils_values
    name = ""
    for counter in range(1, 10000):
        filled = {**values, **utils_values(slicepack=pack, split=part)}
        if "utils.counter" in tags:
            filled["utils.counter"] = counter
        try:
            name, warned = render_template(template, filled)
        except ValueError as exc:
            raise ValueError(f"context map layout_template: {exc}") from exc
        for text in warned if empty is not None and counter == 1 else ():
            empty(text)
        try:
            _read_name(name, schema)
        except ValueError:
            if name != standard:
                name = _sanitize_filename(name).replace("\\", "/")
        if "utils.counter" not in tags or name not in taken:
            break
    return name


def _settle_names(items: List[_Item], plan_rows: List[Row], schema: BidsSchema, mode: str) -> None:
    """Collisions by the map's rule, then each name either as BIDS entities or with the rule it breaks."""
    from brkraw.specs.context_map.output import resolve_names

    def label(item: _Item, pack: int) -> str:
        return (f"row {item.row.number} (scan {item.row.key[1]}"
                + (f" part {item.row.part_no}" if item.row.part_no else "")
                + (f" pack {pack}" if len(item.names) > 1 else "") + ")")

    flat = [(label(i, n), name) for i in items for n, name in enumerate(i.names, start=1)]
    try:
        final = iter(resolve_names(flat, mode=mode, taken=set(), exists=lambda name: False))
    except ValueError as exc:
        hint = ""
        if any(i.row.part_no for i in items):
            hint = "; give every split part its own bids values, for example bids: {echo: 1}"
        raise PlanError([Problem(None, None, f"{exc}{hint}", file="context map")]) from exc
    position = {id(row): n for n, row in enumerate(plan_rows)}
    for item in items:
        if not item.names:
            continue
        names = [next(final) for _ in item.names]
        row, rules = item.row, []
        for name in names:
            try:
                if name != item.standard:
                    _read_name(name, schema)
            except ValueError as exc:
                part = f", split part {row.part_no}" if row.part_no else ""
                rules.append(f"the context map gives {name} (scan {row.key[1]}{part}), "
                             f"BIDS does not allow it: {item.why or exc}")
        base = names[0] if len(names) == 1 else item.base
        new = copy.copy(row)
        if len(names) > 1:
            new.pack_paths = names
        if base != item.standard:
            try:
                new.entities, new.datatype, new.suffix = _read_name(base, schema)
            except ValueError:
                new.path = base
        new.rule = rules[0] if rules else ""
        plan_rows[position[id(row)]] = new
