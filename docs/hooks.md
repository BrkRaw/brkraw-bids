# Hook BIDS mapping

A brkraw hook can describe how its data maps to BIDS. brkraw-bids reads this
from the hook manifest (`brkraw_hook.yaml`) of every installed hook; hooks
without a `bids:` section are ignored.

## The `bids:` section

```yaml
bids:
  version: 1
  context_map: context_maps/bids.yaml
  metadata_spec: specs/metadata_bids.yaml
  schema_overlay: bids_overlay.yaml
```

| Key | Meaning |
| --- | --- |
| `version` | Required, must be `1`. Anything else is an error and the rest of the section is not read. |
| `context_map` | Relative path to the hook's context map. |
| `metadata_spec` | Relative path to a metadata spec. |
| `schema_overlay` | Relative path to a schema overlay (see below). |

All three paths are optional, must be relative, must stay inside the hook's
package directory and must point to an existing file; otherwise the mapping
has an error. The reader never raises: every defect is reported as a problem on
the mapping (`brkraw bids hooks` prints them).

`context_map` and `metadata_spec` files must also be listed in the manifest
under `context_maps` and `specs` respectively, or `brkraw hook install` will
not install them (a warning is reported when they are not). The overlay is not
listed in a separate section.

## Schema overlay

An overlay lets a hook add suffixes that the BIDS schema does not define, so
brkraw-bids can name and place such files like standard ones. It is a YAML
file of this shape:

```yaml
objects:
  suffixes:
    mysuffix:
      value: mysuffix
rules:
  files:
    raw:
      mygroup:
        datatypes: [anat]
        suffixes: [mysuffix]
        extensions: [.nii.gz, .json]
        entities:
          subject: required
          session: optional
          run: optional
```

Rules:

- `objects.suffixes` must be a mapping and each suffix needs a `value`.
- `rules.files.raw` must be a mapping. A rule is a mapping with `datatypes`,
  `suffixes` and `extensions` (lists) and `entities` (a mapping of entity to
  level, such as `required` or `optional`). Rules may be grouped in nested
  mappings.
- Only existing entities may be used (by long name or by short key). A new
  entity is an error: new entities are refused.
- The official schema wins. If a datatype/suffix pair is already defined by the
  BIDS schema, the overlay entry is ignored and `brkraw bids hooks` reports a
  warning (`the official definition wins`).
- A mapping with an error is skipped completely.

Rows that use an overlay pair have kind `overlay` in the plan; they are named
by the schema rules and checked for allowed and required entities like
standard rows. Their suffix is added to `.bidsignore` (`**/*_<suffix>.*`,
with a `# brkraw-bids:` comment naming the hook) because the validator does not
know it. See [usage.md](usage.md), "Non-standard and extra rows".

## `--no-hook-overlays`

`helper`, `check` and `convert` accept `--no-hook-overlays`. It ignores the
overlays of all installed hooks; only the official schema is used. Without the
flag, installed hooks are discovered and their overlays applied.

## `brkraw bids hooks`

Lists every installed hook that declares a `bids:` section, sorted by name:

```text
<hook name> <hook version>
  context_map: <path relative to the hook package>
  metadata_spec: <path>
  schema_overlay: <path>
  <datatype>/<suffix>: overlay | standard
  warning: <message>
  error: <message>
```

If no hook declares a mapping it prints `no installed hook declares a BIDS
mapping` and exits 0. Exit code 1 if any mapping has an error. Use `--schema
PATH` to read the overlay against another schema.

## Value precedence

The order for a sidecar value is applied: datasheet row, then user context
map (`--context-map`), then hook context map, then metadata (the generated
`_fallback.yaml` and the bids-base metadata spec of brkraw-bids). The
`context_map` and `metadata_spec` of an installed hook are included in the
generated maps and specs, which are written to `code/brkraw-bids/` in the
BIDS root. `--no-hook-overlays` ignores them.

## Sidecar ownership

brkraw-bids is the final decider of the BIDS sidecar. The layers are:

- The context map decides the layout: whether a scan is converted, its
  folder and its file name.
- The sidecar comes from the metadata spec the rule chooses.
- Every BIDS overlay rule of the installed bids hook (priority 100) sets
  `sidecar: only`, so the overlay makes that sidecar BIDS: only the fields of
  the BIDS spec are written, whatever hook spec is the base.

Therefore `brkraw convert -c -M <bids_root>/code/brkraw-bids/<source>.yaml`
writes the same sidecar as `brkraw bids convert`. `bids convert` is the
convenience tool over that flow (datasheet, checks, state, `.bidsignore`).

Hook packages such as brkraw-mrs and brkraw-dti keep their own metadata (for
example the NIfTI-MRS header extension) and need no BIDS knowledge; BIDS
overlays are the only place that uses `sidecar: only`. For MRS, the image comes
from the `mrs` hook of brkraw-mrs and the sidecar from brkraw-bids; see
[usage.md](usage.md), "MRS".
