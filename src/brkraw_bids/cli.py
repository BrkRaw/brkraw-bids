"""``brkraw bids`` command line: helper and check.

Plugin shape: brkraw core loads entry points of group ``brkraw.cli`` and calls
``register(subparsers)``.
"""
from __future__ import annotations

import argparse
import sys
import warnings
from pathlib import Path
from typing import Any, List, Optional

__all__ = ["register", "cmd_helper", "cmd_check", "cmd_convert", "cmd_validate", "cmd_hooks", "cmd_contextmap"]


def _load_schema(path: Optional[str]):
    from .schema import load_bids_schema
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_bids_schema(path)


def _err(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr)


def _overlays(args: argparse.Namespace) -> Optional[list]:
    """[] when --no-hook-overlays is given, else None (discover installed hooks)."""
    return [] if getattr(args, "no_hook_overlays", False) else None


def cmd_helper(args: argparse.Namespace) -> int:
    from .helper import helper
    entities: List[str] = [e.strip() for e in (args.entities or "").split(",") if e.strip()]
    try:
        schema = _load_schema(args.schema)
        res = helper(args.raw_root, args.output, extra_entities=entities,
                     overwrite=args.overwrite, dry_run=args.dry_run, schema=schema,
                     overlays=_overlays(args), depth=args.depth)
    except (ValueError, FileNotFoundError) as exc:
        _err(str(exc))
        return 2
    verb = "would append" if args.dry_run else "appended"
    for r in res.rows_appended:
        print(f"  {verb}: {r['Source']} scan {r['ScanID']} reco {r['RecoID']} "
              f"{r['DataType'] or '-'}/{r['Suffix'] or '-'} convert={r['Convert']}")
    for key in res.rows_missing:
        print(f"  source missing: {key[0]} scan {key[1]} reco {key[2]}")
    for w in res.warnings:
        print(f"warning: {w}")
    tail = " (dry run, nothing written)" if args.dry_run else f" -> {args.output}"
    print(f"{len(res.rows_appended)} rows {verb}, {len(res.rows_missing)} marked source missing{tail}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from .datasheet import check, read_datasheet
    try:
        schema = _load_schema(args.schema)
        sheet = read_datasheet(args.sheet, schema)
    except (ValueError, FileNotFoundError) as exc:
        _err(str(exc))
        return 2
    from .schema import apply_overlays
    schema = apply_overlays(schema, _overlays(args))
    problems = check(sheet, schema, args.template or None)
    for p in problems:
        where = f"row {p.row}" if p.row is not None else "header"
        col = f" [{p.column}]" if p.column else ""
        print(f"{where}{col}: {p.level}: {p.message}")
    errors = sum(1 for p in problems if p.level == "error")
    warns = len(problems) - errors
    print(f"{len(sheet.rows)} rows checked: {errors} errors, {warns} warnings")
    return 1 if errors else 0


def _run_validate(root: str, schema: Optional[str] = None, json_path: Optional[str] = None,
                  ignore_warnings: bool = False) -> int:
    from .validate import ValidatorUnavailable, validate
    try:
        res = validate(root, schema=schema, json_path=json_path, ignore_warnings=ignore_warnings)
    except ValidatorUnavailable as exc:
        _err(str(exc))
        return 2
    print(f"{res.errors} errors, {res.warnings} warnings")
    groups: dict = {}
    for i in res.issues:
        groups.setdefault((i.code, i.severity), set()).update(i.location or [""])
    for (code, sev), files in sorted(groups.items()):
        print(f"  {code} ({sev}): {len(files)} files")
    return 1 if res.errors else 0


def cmd_validate(args: argparse.Namespace) -> int:
    return _run_validate(args.bids_root, args.schema, args.json, args.ignore_warnings)


def cmd_hooks(args: argparse.Namespace) -> int:
    from .hooks import discover
    try:
        schema = _load_schema(args.schema)
    except (ValueError, FileNotFoundError) as exc:
        _err(str(exc))
        return 2
    mappings = discover(schema)
    if not mappings:
        print("no installed hook declares a BIDS mapping")
        _print_root_report(getattr(args, "root", None))
        return 0
    for m in mappings:
        print(f"{m.name} {m.version}")
        base = m.manifest_path.parent
        for kind in ("context_map", "metadata_spec", "schema_overlay"):
            path = getattr(m, kind)
            if path is not None:
                try:
                    rel = Path(path).relative_to(base).as_posix()
                except ValueError:
                    rel = str(path)
                print(f"  {kind}: {rel}")
        for dt, sf, kind in m.suffixes:
            print(f"  {dt}/{sf}: {kind}")
        for level, msg in m.problems:
            print(f"  {level}: {msg}")
    _print_root_report(getattr(args, "root", None))
    return 1 if any(m.has_error for m in mappings) else 0


def _print_root_report(root: Optional[str]) -> None:
    from .hooks import root_report
    for line in root_report(root):
        print(line)


def cmd_contextmap(args: argparse.Namespace) -> int:
    """Write the context maps and metadata specs of a datasheet; converts nothing."""
    from brkraw.specs.context_map import ContextMapError, validate_context_map
    from .contextmap import (build_context_maps, build_fallback_map, build_metadata_specs, hook_files,
                             missing_required_fields, write_context_maps, write_fallback_map,
                             write_metadata_specs)
    from .datasheet import check, read_datasheet
    raw = Path(args.raw_root)
    if not raw.is_dir():
        _err(f"raw root not found: {raw}")
        return 2
    user_map = Path(args.context_map).expanduser().resolve() if args.context_map else None
    if user_map is not None and not user_map.is_file():
        _err(f"context map not found: {user_map}")
        return 2
    try:
        schema = _load_schema(args.schema)
        sheet = read_datasheet(args.sheet, schema)
    except (ValueError, FileNotFoundError) as exc:
        _err(str(exc))
        return 2
    from .schema import apply_overlays
    schema = apply_overlays(schema, _overlays(args))
    problems = check(sheet, schema)
    for p in problems:
        print(str(p), file=sys.stderr if p.level == "error" else sys.stdout)
    if any(p.level == "error" for p in problems):
        return 1
    hook_maps: List[Path] = []
    hook_specs: List[Path] = []
    if not args.no_hook_overlays:
        hook_maps, hook_specs = hook_files(schema)
    includes = hook_maps + ([user_map] if user_map is not None else [])
    try:
        out = Path(args.output)
        fallback = write_fallback_map(build_fallback_map(sheet, schema), out).resolve()
        maps = build_context_maps(sheet, schema, keep_site_fields=args.keep_site_fields, includes=includes,
                                  fallback=fallback)
        specs = build_metadata_specs(sheet, schema, hook_specs)
        map_paths = write_context_maps(maps, out, raw_name=raw.resolve().name)
        spec_paths = write_metadata_specs(specs, out)
    except (ValueError, OSError) as exc:
        _err(str(exc))
        return 2
    bad = 0
    for path in map_paths:
        try:
            validate_context_map(path)
        except ContextMapError as exc:
            _err(f"{path.name}: {exc}")
            bad += 1
    for path in [fallback] + map_paths + spec_paths:
        print(f"  written: {path}")
    for number, datatype, suffix, fields in missing_required_fields(sheet, schema, specs):
        print(f"warning: row {number} {datatype}/{suffix}: no source for required field(s) "
              f"{', '.join(fields)}; add sidecar:<Field> column(s)")
    print(f"{len(map_paths)} context map(s), {len(spec_paths)} metadata spec(s) -> {out}")
    return 1 if bad else 0


def _is_tty() -> bool:
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


_ASK_PROMPT = "[y]es overwrite / [n]o skip / [a]ll remaining yes / [s]kip all remaining / [q]uit: "


def _ask_item(item: Any) -> str:
    what = "; ".join(item.changes) if item.changes else item.status
    print(f"{item.status}: {item.relpath} ({what})")
    while True:
        answer = input(_ASK_PROMPT).strip().lower()[:1]
        if answer in ("y", "n", "a", "s", "q"):
            return answer
        print("Please answer y, n, a, s or q.")


def cmd_convert(args: argparse.Namespace) -> int:
    from .convert import ContextMapMismatch, IncompleteError, convert
    from .plan import PlanError, format_plan
    explicit = args.existing
    if args.yes and args.skip_existing:
        _err("--yes and --skip-existing conflict")
        return 2
    if (args.yes or args.skip_existing) and explicit is not None:
        _err("--existing conflicts with --yes and --skip-existing")
        return 2
    if args.yes:
        existing = "overwrite"
    elif args.skip_existing:
        existing = "skip"
    elif explicit is not None:
        existing = explicit
    else:
        existing = "ask" if _is_tty() else "skip"
    try:
        schema = _load_schema(args.schema)
        res = convert(args.raw_root, args.sheet, args.output, existing=existing,
                      ask=_ask_item if existing == "ask" else None, prune=args.prune,
                      sidecar_only=args.sidecar_only, dry_run=args.dry_run,
                      allow_incomplete=args.allow_incomplete, schema=schema,
                      overlays=_overlays(args),
                      keep_site_fields=args.keep_site_fields, license=args.license,
                      authors=args.author or None, context_map=args.context_map)
    except PlanError as exc:
        for p in exc.problems:
            text = str(p)
            print(text if text.startswith("error:") else f"error: {text}", file=sys.stderr)
        return 1
    except ContextMapMismatch as exc:
        _err(f"internal error: {exc}")
        return 2
    except IncompleteError as exc:
        lines = exc.lines()
        _err(lines[0])
        for line in lines[1:]:
            print(line, file=sys.stderr)
        return 1
    except (ValueError, FileNotFoundError) as exc:
        _err(str(exc))
        return 2
    for w in res.warnings:
        print(w if str(w).startswith("warning") else f"warning: {w}")
    if args.dry_run:
        sys.stdout.write(format_plan(res.items))
        for e in res.incomplete:
            print(f"incomplete {e['path']} (missing: {', '.join(e['missing'])})")
        print("dry run, nothing written")
        return 1 if res.incomplete and not args.allow_incomplete else 0
    skipped = set(res.skipped)
    entries = [("written", f, "") for f in res.written]
    entries += [("skipped", f, res.skip_reasons.get(f, "")) for f in res.skipped]
    entries += [("pruned", f, "") for f in res.pruned]
    entries += [("incomplete", e["path"], f"(missing: {', '.join(e['missing'])}); added to .bidsignore")
                for e in res.incomplete if e["path"] not in skipped]
    lw = max((len(k) for k, _, _ in entries), default=0)
    for kind, path, note in entries:
        print(f"  {kind:<{lw}}  {path}" + (f"  {note}" if note else ""))
    print(f"{len(res.written)} written, {len(res.skipped)} skipped, {len(res.pruned)} pruned "
          f"-> {args.output}")
    if getattr(args, "validate", False):
        return _run_validate(str(args.output), schema=args.schema)
    print(f"Validate with: brkraw bids validate {args.output}")
    return 0


def register(subparsers: Any) -> argparse.ArgumentParser:
    """Add ``bids`` (with helper, check) to an argparse subparsers object."""
    bids = subparsers.add_parser("bids", help="BIDS datasheet helper and checker.")
    bids.set_defaults(func=lambda args: (bids.print_help(), 2)[1])
    sub = bids.add_subparsers(dest="bids_command", metavar="COMMAND")

    h = sub.add_parser("helper", help="Create or extend a datasheet from a raw dataset root.")
    h.add_argument("raw_root", help="Folder with ParaVision studies (or one study).")
    h.add_argument("-o", "--output", required=True, metavar="SHEET",
                   help="Datasheet to create or extend (.csv or .tsv).")
    h.add_argument("--entities", metavar="LIST",
                   help="Comma-separated extra entity columns, for example acq,ce,dir.")
    h.add_argument("--overwrite", action="store_true", help="Replace an existing datasheet.")
    h.add_argument("--dry-run", action="store_true", help="Print what would be appended; write nothing.")
    h.add_argument("--depth", type=int, default=1, metavar="N",
                   help="Levels to look inside a child folder that is not a study "
                        "(default 1; 0 looks at direct children only).")
    h.add_argument("--schema", metavar="PATH", help="BIDS schema path (default: installed schema).")
    h.add_argument("--no-hook-overlays", action="store_true",
                   help="Ignore schema overlays of installed hooks.")
    h.set_defaults(func=cmd_helper)

    c = sub.add_parser("check", help="Check a datasheet against the BIDS schema.")
    c.add_argument("sheet", help="Datasheet (.csv or .tsv).")
    c.add_argument("--schema", metavar="PATH", help="BIDS schema path (default: installed schema).")
    c.add_argument("--template", action="append", metavar="TPL",
                   help="Name/path template in use (repeatable); reports unused custom columns.")
    c.add_argument("--no-hook-overlays", action="store_true",
                   help="Ignore schema overlays of installed hooks.")
    c.set_defaults(func=cmd_check)
    v = sub.add_parser("convert", help="Convert the scans of a datasheet into a BIDS root.")
    v.add_argument("raw_root", help="Folder with ParaVision studies (or one study).")
    v.add_argument("sheet", help="Datasheet (.csv or .tsv).")
    v.add_argument("-o", "--output", required=True, metavar="BIDS_ROOT", help="BIDS root to write.")
    v.add_argument("--existing", choices=["ask", "skip", "overwrite"], default=None,
                   help="What to do with changed outputs (default: ask on a terminal, else skip).")
    v.add_argument("-y", "--yes", action="store_true", help="Overwrite all changed outputs.")
    v.add_argument("--skip-existing", action="store_true", help="Skip all changed outputs.")
    v.add_argument("--prune", action="store_true", help="Delete outputs no longer in the datasheet.")
    v.add_argument("--sidecar-only", action="store_true", help="Write sidecars only, no images.")
    v.add_argument("--dry-run", action="store_true", help="Print the plan; write nothing.")
    v.add_argument("--keep-site-fields", action="store_true",
                   help="Write InstitutionName and DeviceSerialNumber to sidecars (omitted by default).")
    v.add_argument("--license", metavar="TEXT", help="License for dataset_description.json.")
    v.add_argument("--author", action="append", metavar="NAME",
                   help="Author for dataset_description.json (repeatable).")
    v.add_argument("--allow-incomplete", action="store_true",
                   help="Write outputs that miss required sidecar fields and list them in .bidsignore.")
    v.add_argument("--schema", metavar="PATH", help="BIDS schema path (default: installed schema).")
    v.add_argument("--context-map", metavar="FILE",
                   help="User context map, included after the hook maps (the datasheet still wins).")
    v.add_argument("--validate", action="store_true",
                   help="Run bids-validator-deno on the BIDS root after the convert.")
    v.add_argument("--no-hook-overlays", action="store_true",
                   help="Ignore schema overlays of installed hooks.")
    v.set_defaults(func=cmd_convert)

    d = sub.add_parser("validate", help="Validate a BIDS root with bids-validator-deno.")
    d.add_argument("bids_root", help="BIDS root to validate.")
    d.add_argument("--schema", metavar="S", help="Schema version, path or url, passed through.")
    d.add_argument("--json", metavar="FILE", help="Write the full validator report here.")
    d.add_argument("--ignore-warnings", action="store_true", help="Pass --ignoreWarnings.")
    d.set_defaults(func=cmd_validate)

    m = sub.add_parser("contextmap", help="Write the context maps and metadata specs of a datasheet.")
    m.add_argument("raw_root", help="Folder with ParaVision studies (or one study).")
    m.add_argument("sheet", help="Datasheet (.csv or .tsv).")
    m.add_argument("-o", "--output", required=True, metavar="DIR", help="Folder for the generated files.")
    m.add_argument("--context-map", metavar="FILE", help="User context map, included after the hook maps.")
    m.add_argument("--keep-site-fields", action="store_true",
                   help="Keep InstitutionName and DeviceSerialNumber in sidecars.")
    m.add_argument("--schema", metavar="PATH", help="BIDS schema path (default: installed schema).")
    m.add_argument("--no-hook-overlays", action="store_true",
                   help="Ignore schema overlays, context maps and metadata specs of installed hooks.")
    m.set_defaults(func=cmd_contextmap)

    k = sub.add_parser("hooks", help="List BIDS mappings declared by installed brkraw hooks.")
    k.add_argument("--schema", metavar="PATH", help="BIDS schema path (default: installed schema).")
    k.add_argument("--root", metavar="DIR",
                   help="brkraw config root to check (default: BRKRAW_CONFIG_HOME or ~/.brkraw).")
    k.set_defaults(func=cmd_hooks)
    return bids
