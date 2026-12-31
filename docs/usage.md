# Usage

All commands are subcommands of `brkraw bids`. `brkraw bids` alone prints the
help and exits with 2.

```text
brkraw bids helper   RAW_ROOT -o SHEET [flags]
brkraw bids check    SHEET [flags]
brkraw bids convert  RAW_ROOT SHEET -o BIDS_ROOT [flags]
brkraw bids validate BIDS_ROOT [flags]
brkraw bids hooks    [flags]
brkraw bids contextmap RAW_ROOT SHEET -o DIR [flags]
```

## Conversion flow

```text
raw root + datasheet (+ optional user context map)
  -> generated context maps (one per Source) + metadata specs (one per DataType)
     + _fallback.yaml, written to BIDS_ROOT/code/brkraw-bids/
  -> conversion: brkraw's context map engine decides convert, sidecar and
     output path of every scan; brkraw-bids writes the files
```

`brkraw bids convert` translates the datasheet into brkraw context maps and
metadata specs and converts through them. The generated files are kept with
the dataset in `code/brkraw-bids/` (`<source name>.yaml` per Source, one
metadata spec per DataType, and `_fallback.yaml`), so they document how the
dataset was made and can be reused.

`_fallback.yaml` is the lowest map: for every sidecar field the datasheet
sets (and `TaskName` where required) it keeps the scan's metadata value when
no other map gives one. Published maps include it by file name.

Sidecar value precedence: datasheet row (`sidecar:<Field>` cells) > user
context map (`--context-map`) > hook context map > metadata (the fallback
and the metadata specs).

### contextmap

Write the generated files without converting anything:

```text
brkraw bids contextmap RAW_ROOT SHEET -o DIR [--context-map FILE]
    [--keep-site-fields] [--schema PATH] [--no-hook-overlays]
```

It checks the datasheet (errors stop it with exit 1), writes
`_fallback.yaml`, the context maps and the metadata specs into `DIR`,
validates each map and prints the files and a count. It warns for rows with
no source for a required sidecar field (add `sidecar:<Field>` columns).

`--context-map FILE` is a user context map, included after the hook maps; the
datasheet still wins. The same flag exists on `brkraw bids convert`.

### Reuse with brkraw convert -M

The maps in `code/brkraw-bids/` are ordinary brkraw context maps. Passed to
core brkraw with `brkraw convert -M`, they give the same folder structure and
file names, for example
`brkraw convert <study> -M <bids_root>/code/brkraw-bids/<source>.yaml -o <folder> -c`
(`-c` writes JSON sidecars). Keep `_fallback.yaml` in the same folder, because
maps include it by file name. An embedded `mrsref` row is not part of the
maps, so core brkraw does not write its reference file.

The sidecars written by `brkraw convert -M` are not BIDS sidecars. In core
brkraw the metadata spec is chosen by its config rules, not by the context map,
which only sets or removes sidecar fields after it. The sidecar content
therefore follows brkraw's own metadata rules, not the BIDS metadata specs or
schema. This is enough for cases that need no BIDS. To make a BIDS dataset,
with BIDS metadata specs and schema applied, use `brkraw bids convert`.

## Subcommands

### helper

Create or extend a datasheet from a raw dataset root.

`RAW_ROOT` is a folder with ParaVision studies, or one study (a study folder,
`.zip` or `.pvdatasets` archive). If `RAW_ROOT` itself loads as a study, it is
the only source (`Source` is `.`); otherwise each subfolder or archive that
loads is one source (`Source` is its path relative to `RAW_ROOT`). A path that
cannot be opened becomes a warning.

#### Session folders

A child folder that does not load as a study is searched one level deeper
(`--depth`, default 1): each loadable folder or archive (`.zip`, `.pvdatasets`)
inside it is a source. This fits a raw layout with one session folder (for
example a DataLad dataset) per scanner session, holding the scanner zip as is:

```text
RAW_ROOT/
  20261210_143100_sub-G01_ses-01/            session folder (does not load)
    20261210_143100_sub-G01_ses-01.zip       source
  20261212_132117_sub-G02_ses-01/
    20261212_132117_sub-G02_ses-01.zip       source
  study_a/                                   direct child that loads: source
```

`Source` is the path relative to `RAW_ROOT` including the archive name, with
`/` separators, for example
`20261210_143100_sub-G01_ses-01/20261210_143100_sub-G01_ses-01.zip`, so keys
stay unique and stable. A direct child that loads is still a source of its own
(`Source` is its name, as before), so existing sheets keep working. Names that
start with `.` are skipped. A child folder that holds nothing loadable gives the
warning `cannot open <child>: ...`. `--depth 0` looks at direct children only
(the 0.1.0 behaviour). `helper` discovers the sources with this rule and
`convert` resolves `Source` under `RAW_ROOT` (a path relative to it), so a sheet
written by `helper` converts unchanged. `contextmap` reads no raw data; it only
names its map file from `Source` (`/` becomes `_`).

Append mode keeps its guarantees with session folders: existing lines stay byte
for byte and rows of new sources are added. A source whose top-level folder is
still present but empty (a disconnected, uninstalled dataset folder) is not
marked `source missing`; its rows stay as they are.

| Flag | Meaning |
| --- | --- |
| `-o`, `--output SHEET` | Datasheet to create or extend. Required. Must end in `.csv` or `.tsv`. |
| `--entities LIST` | Comma-separated extra entity columns, for example `acq,ce,dir`. Each must be an entity of the BIDS schema, else the command fails. |
| `--overwrite` | Replace an existing datasheet instead of appending. |
| `--dry-run` | Print what would be appended; write nothing. |
| `--depth N` | Levels to look inside a child folder that is not a study (default 1; 0 looks at direct children only). See "Session folders". |
| `--schema PATH` | BIDS schema path (default: the installed schema). |
| `--no-hook-overlays` | Ignore schema overlays of installed hooks. |

What it writes per scan and reconstruction:

- `sub` from the subject ID (else the subject name) and `ses` from the study
  ID. Characters other than letters and digits are removed (with a warning).
- `DataType` and `Suffix` from the ParaVision method (vendor prefix removed,
  case ignored): `epi` func/bold; `dtiepi` and `dtistandard` dwi/dwi; `flash`
  anat/T1w; `rare` and `turborare` anat/T2w; `mge` anat/MEGRE; `msme`
  anat/MESE; `fieldmap` fmap/fieldmap; `press`, `steam` and `slaser` mrs/svs
  (see "MRS"). Localizer and tripilot scans get empty
  DataType and Suffix, `Convert=no` and the note `localizer`. Any other method
  gets empty DataType and Suffix, `Convert=no` and the note `TODO classify
  (<method>)`. Unknown methods are never guessed.
- Extra reconstructions of a scan (second and later `RecoID`) get
  `Convert=no` and a note explaining how to include them.
- A `run` entity is numbered per group (same sub, ses, datatype, suffix and
  other entities) when the group has more than one row. A `task` column is
  added when a func row exists (left empty: fill it in).

Append mode (the datasheet exists and `--overwrite` is not given): every
existing line is kept byte for byte. Scans whose `(Source, ScanID, RecoID)` is
not yet in the sheet are added at the end with the note `new <date>`; run
numbers continue after the runs already used. Added rows (and every row of a new sheet) whose sidecar lacks required
fields get the note `missing required: <field>, <field>` (joined to an existing
note with `; `) and a warning. `TaskName` is left out of this list, since
`task` is filled in by hand. Rows that are not `Convert=yes` or have an unknown
datatype/suffix are not checked.
A row whose source folder is gone
gets `source missing` added to its Note (this needs a `Note` column, else a
warning). A new value whose column is not in the existing header is dropped
with a warning.

### check

Check a datasheet against the BIDS schema. All problems are printed at once,
as `row N [column]: error|warning: message` (`row` is the physical file line
on which the row starts; the header is line 1), then `N rows checked: E errors, W warnings`.

| Flag | Meaning |
| --- | --- |
| `SHEET` | Datasheet (`.csv` or `.tsv`). |
| `--schema PATH` | BIDS schema path (default: the installed schema). |
| `--template TPL` | A name/path template in use (repeatable). Custom columns not referenced as `{bids.<name>}` in any template are reported as unused (warning). |
| `--raw-root DIR` | Also check against the scans in this folder; writes nothing. |
| `--no-hook-overlays` | Ignore schema overlays of installed hooks. |

Checks: Convert is empty, `yes` or `no`; row keys are unique; sidecar cells
parse as their schema type; participant values agree per subject; and, for rows
with Convert enabled: DataType and Suffix are present; entities are allowed for
the datatype/suffix, required entities are given and labels are valid; the
resulting file name is unique per subject, session and datatype. A
datatype/suffix the schema does not know is a warning, not an error (see
"Non-standard and extra rows").

A quoted cell that spans several lines moves the following rows down by those
lines, so `row N` always matches the line in a text editor; it is not a count
of records (before 0.1.1 it was).

Without `--raw-root`, `check` reads only the datasheet and the schema, not the
raw data. A DataType/scan mismatch or a missing stored reference is therefore
not found by `check` then; the `convert` preflight finds it (see "Scan and
DataType guard" and "Water reference").

With `--raw-root`, `check` also does a dry run of `convert` over the scans and
prints what it finds, warnings and incomplete outputs included.

### convert

Convert the scans of a datasheet into a BIDS root.

| Flag | Meaning |
| --- | --- |
| `RAW_ROOT` | Folder with ParaVision studies (or one study). |
| `SHEET` | Datasheet (`.csv` or `.tsv`). |
| `-o`, `--output BIDS_ROOT` | BIDS root to write. Required. |
| `--existing {ask,skip,overwrite}` | What to do with changed outputs. Default: `ask` on a terminal, else `skip`. |
| `-y`, `--yes` | Overwrite all changed outputs. |
| `--skip-existing` | Skip all changed outputs. |
| `--prune` | Delete outputs that are no longer in the datasheet. |
| `--sidecar-only` | Write sidecars only, no images. |
| `--dry-run` | Print the plan; write nothing. |
| `--allow-incomplete` | Write outputs that miss required sidecar fields and list them in `.bidsignore`. |
| `--schema PATH` | BIDS schema path (default: the installed schema). |
| `--validate` | Run `bids-validator-deno` on the BIDS root after the convert. |
| `--no-hook-overlays` | Ignore schema overlays of installed hooks. |
| `--keep-site-fields` | Write `InstitutionName` and `DeviceSerialNumber` into sidecars. |
| `--license TEXT` | License for `dataset_description.json`. |
| `--author NAME` | Author for `dataset_description.json`. Repeatable; order is kept. |

`--yes` and `--skip-existing` conflict with each other and with `--existing`
(exit 2). When `ask` is in effect each changed output is shown with its changes
and you answer `y` (overwrite), `n` (skip), `a` (overwrite all remaining), `s`
(skip all remaining) or `q` (quit).

A datasheet with check errors stops the run before anything is written; every
problem is printed to stderr and the exit code is 1.

A converter hook that brkraw finds for the scan converts it; without one the
scanner's image is converted. A scan with neither (raw data only and no hook)
is left out: `convert` warns, lists the output as `skipped` with the reason
(`no converter hook and no image of the scanner`) and converts the others.

What it writes (an existing `dataset_description.json` or `README` is kept
unless the mode is `overwrite`, apart from the given keys described under
"dataset_description.json"; `participants.tsv` and `participants.json` are
merged in every mode, see "participants.tsv and participants.json";
`.bidsignore` is merged and the datasheet copy follows the sheet):
`dataset_description.json` (Name is the folder name, BIDSVersion
from the schema, DatasetType `raw`, GeneratedBy brkraw-bids), `README`,
`participants.tsv`, `participants.json`, `.bidsignore`, a copy of the
datasheet as `.brkraw-bids/datasheet.csv` (or `.tsv`), and for each planned
output `sub-<sub>[/ses-<ses>]/<datatype>/<name>.nii.gz` plus `<name>.json`. dwi
scans with suffix `dwi` also plan `.bval` and `.bvec`; these are written only
when `brkraw-dti` is installed, else a warning is printed. All writes go to a
temporary file and are moved into place. A scan that cannot be read is skipped with a
warning. Scans with several slice packs are described in "Several slice packs".

Site fields: by default sidecars omit `InstitutionName` and
`DeviceSerialNumber`, because they identify the site and the scanner;
`--keep-site-fields` writes them. A datasheet `sidecar:InstitutionName` or
`sidecar:DeviceSerialNumber` value is always written. Changing only this flag
does not rewrite outputs whose datasheet row is unchanged; use
`--existing overwrite` to rewrite them.

Refusals before anything is written (0.1.1):

- Non-writable output: when an output folder (or the nearest existing folder
  above a file to write, or the one for `.brkraw-bids/state.json`) is not
  writable, the plan is refused with `output folder <path> is not writable
  (<file>); nothing was written` (the `(<file>)` part is absent for the state
  folder) and exit code 1.
- Absent raw content: a converting row whose raw content cannot be opened (for
  example a disconnected dataset folder) is an error of the run. Convert prints
  `N converting row(s) have absent raw content; nothing was written`, one line
  per row (`row N  <output>  raw content of source <Source> is absent or
  unreadable: <reason>`) and exits with 2. Rows with nothing to write
  (unchanged outputs, changes skipped by `--existing skip`) and rows with
  `Convert` set to `no` are not looked at, so `Convert=no` limits a run to the
  rows you choose. With `--dry-run` this is a warning and the plan is printed.

After a normal run convert prints counts and, unless `--validate` was given,
`Validate with: brkraw bids validate <BIDS_ROOT>`.

#### participants.tsv and participants.json

A missing file is written from the converting rows of the sheet. An existing
file is merged with them in every mode (`ask`, `skip`, `overwrite`); it is not
written when nothing changes, and `--dry-run` writes nothing.

`participants.tsv`:

- A subject of the sheet that has no line gets one at the end. A
  `participant:<Column>` column that the file does not have is added at the
  end, with `n/a` in the lines that get no value.
- A non-empty value of the sheet replaces the value of that subject and column.
  An empty cell of the sheet clears nothing.
- No line and no column is removed or reordered, so subjects of earlier runs
  and columns written by hand stay.

`participants.json`: descriptions are added for keys that the file does not
have. Existing entries, including descriptions written by hand, are not
changed.

A file that cannot be read is left untouched with a warning, and the run goes
on. This covers a git-annex link whose content is not there (fetch it and run
again), a `participants.tsv` that is not UTF-8, does not start with the column
`participant_id`, repeats a column or a subject, or has a line with a different
number of cells than the header, and a `participants.json` that is not a JSON
object. When a change is written, a link with content or a read-only file is
replaced by a regular file; the target of the link is not changed.

#### dataset_description.json

Built-in fields: `Name` (the BIDS root folder name), `BIDSVersion` (from the
schema), `DatasetType` (`raw`) and `GeneratedBy` (brkraw-bids and its
version).

An optional `dataset.yaml` next to the datasheet adds more fields. It must be
a mapping; allowed keys:

- Lists of strings: `Authors`, `Funding`, `EthicsApprovals`,
  `ReferencesAndLinks`, `Keywords`.
- Strings: `License`, `Acknowledgements`, `HowToAcknowledge`, `DatasetDOI`,
  `HEDVersion`, `Name`.

```yaml
License: CC0-1.0
Authors:
  - First Author
  - Second Author
```

Precedence, lowest first: built-in, `dataset.yaml`, command line (`--license`,
`--author`). `BIDSVersion`, `DatasetType` and `GeneratedBy` never come from
the file. A field that is given nowhere stays absent. If
`dataset_description.json` already exists (and the mode is not `overwrite`),
its other keys are kept and only the given keys are updated. An unknown key or
a value of the wrong type stops the run before anything is written.

### validate

Validate a BIDS root with `bids-validator-deno` and print a short summary.

| Flag | Meaning |
| --- | --- |
| `BIDS_ROOT` | BIDS root to validate. |
| `--schema S` | Schema version, path or URL, passed through to the validator. |
| `--json FILE` | Write the full validator report here. |
| `--ignore-warnings` | Pass `--ignoreWarnings` to the validator. |

Output: `E errors, W warnings`, then one line per issue code and severity with
the number of files. The validator is looked up next to the Python executable
first, then on `PATH`. If it is missing or gives no JSON report the command
exits with 2.

### hooks

List the BIDS mappings declared by installed brkraw hooks. Flag: `--schema
PATH` (BIDS schema path, default: the installed schema). See
[hooks.md](hooks.md).

## Datasheet columns

A datasheet is a `.csv` or `.tsv` file with a header row and one row per scan
and reconstruction. Fully empty lines are ignored. A UTF-8 byte order mark is
accepted. If a header appears twice, the last one wins.

Column order is free. `helper` writes the fixed columns first, then the entity
columns in schema order.

| Group | Columns | Meaning |
| --- | --- | --- |
| Key columns | `Source`, `ScanID`, `RecoID` | Identify the scan: source folder or archive relative to `RAW_ROOT` (`.` for a single study), ParaVision scan number, reconstruction number (may be empty). The triple must be unique. |
| Type columns | `DataType`, `Suffix` | BIDS datatype (`anat`, `func`, `dwi`, `fmap`, ...) and suffix. DataType `extra` marks an output outside BIDS. |
| Entity columns | any short entity key of the schema, for example `sub`, `ses`, `task`, `acq`, `ce`, `dir`, `rec`, `run`, `echo` | Filename entities. `sub` is always required. Empty cells are skipped. Which entities are allowed or required comes from the schema for the row's datatype/suffix. |
| Sidecar columns | `sidecar:<Field>` | Value for the JSON sidecar field `<Field>`; it replaces the value derived from the raw data. The cell is converted to the schema type of the field: integer, number, boolean (`true` or `false`) or array (a JSON array). Other fields stay strings. Empty cells are skipped. |
| Participant columns | `participant:<Column>` | Column `<Column>` of `participants.tsv`. Per subject the first non-empty value is used; two different values for one subject are an error. Missing values are written as `n/a`. |
| Custom columns | any other header | Not an entity and not fixed. Kept in the sheet for your own use and for name/path templates (`{bids.<name>}`). `check --template` warns about unused ones. |
| `Convert` | `Convert` | Empty or `yes`: convert. `no`: skip the row. Any other value is a check error (an unknown value is treated as yes by the converter). |
| `Note` | `Note` | Free text. `helper` writes notes here. |

`TaskName` for func rows is taken from `sidecar:TaskName` if given, else from
the `task` entity. A row that has neither is an error.

Unknown columns are never an error. A header that is not a fixed column, not a
`sidecar:` or `participant:` column and not a schema entity is a custom column.

## Incremental use

Each run of `convert` compares the plan with `<BIDS_ROOT>/.brkraw-bids/state.json`
(append mode: the BIDS root can already hold earlier output). For every planned
output the state holds the row key, a hash of the row, the metadata spec
version, the schema version, the kind and the files written. Each output is
classified:

| Status | Meaning |
| --- | --- |
| `new` | Not in the state and no file on disk. Written. |
| `unchanged` | In the state and nothing differs. Not touched. |
| `changed` | The key, row hash, spec version, schema version or file list differs, a recorded file is missing, or a file exists without a record. Handled by `--existing`. |
| `orphan` | In the state but no longer in the datasheet. Deleted only with `--prune`. |

Flags for changed outputs and orphans:

- `--existing ask|skip|overwrite`: the policy. The default is `ask` when both
  stdin and stdout are a terminal, else `skip`.
- `--yes` is `--existing overwrite`; `--skip-existing` is `--existing skip`.
- `--prune`: also remove orphans (their recorded files), asking per the same
  policy. Without it orphans are only reported.
- `--sidecar-only`: write sidecar JSON files and no images; useful after
  changing only `sidecar:` columns or metadata. An output written this way is
  recorded in the state as image-absent: a later normal run plans it as `new`
  and writes the image, also with `--existing skip`.
- `--dry-run`: print one line per file with its status and the reason for a
  change, then totals (`new`, `unchanged`, `changed`, `orphan`). Nothing is
  written. The exit code is 1 only if there are incomplete outputs and
  `--allow-incomplete` is not set.

Adding a row of a source that already has outputs (a new scan or a new
session label of the same `Source`) leaves the existing outputs of that
source `unchanged` when the generated context map applies the same way to
their scan, so `--existing skip` does not skip or rewrite them. The hash of an
output covers only the map items of its own scan. State written by 0.1.0 still
compares as before (all its outputs stay `unchanged`).

## Several slice packs

A scan that yields more than one slice pack is written as one image per pack,
named with the BIDS `chunk` entity: `chunk-1`, `chunk-2`, and so on, each with
its own `.json` sidecar (same content). For `dwi` outputs the `.bval` and
`.bvec` files follow the same names. The planned output of the row (without
`chunk`) stays the key in `.brkraw-bids/state.json`; its record lists the
written files and a `chunks` list, and `.brkraw-bids/report.json` lists the
chunk files under `written`.

The chunk files are written only when the BIDS schema allows the `chunk`
entity for the row's datatype and suffix. The scan is skipped with a warning
(and listed under `skipped` in the report) when:

- the row already sets a `chunk` entity (a user-set chunk), or
- the schema has no `chunk` entity for that datatype and suffix.

With `--sidecar-only` the sidecars of the chunks recorded in the state are
rewritten and no image is touched. With `--prune`, an orphan is removed with
all its recorded files, chunk files included.

## Incomplete outputs

Before writing, convert builds the sidecar of every standard output it is about
to write (metadata only, no image conversion, a preflight) and compares it with
the fields the schema requires for that datatype/suffix.

- Without `--allow-incomplete`: if any output misses required fields, convert
  writes nothing, names each row, path and missing field, and exits 1. Fix it
  by filling the field in a `sidecar:<Field>` column, setting the row's
  DataType to `extra`, or passing `--allow-incomplete`.
- With `--allow-incomplete`: the outputs are written anyway. The exact files of
  each written incomplete output are added to `.bidsignore`, each preceded by a
  `# brkraw-bids: incomplete: missing required <fields> (row key <key>)`
  comment, so the validator skips them. The outputs are also listed in
  `.brkraw-bids/report.json`.
- `--dry-run` lists them as `incomplete <path> (missing: ...)`.

`.brkraw-bids/report.json` is written at the end of a run that wrote, skipped
or pruned something. It holds `version`, `spec_version`, `schema_version`,
`written`, `skipped`, `pruned`, `incomplete` (path, missing fields, row key),
`kinds` (the kind of each output) and `ignored` (each `.bidsignore` line owned
by brkraw-bids with its reason).

`.bidsignore` lines owned by brkraw-bids are always added after a comment
starting `# brkraw-bids:`; lines you add yourself are kept.

## Non-standard and extra rows

Every output has a kind, listed in `report.json`:

| Kind | When | Name and place | `.bidsignore` |
| --- | --- | --- | --- |
| `standard` | DataType/Suffix is in the BIDS schema | Name built by the schema | none |
| `overlay` | Not in the schema but defined by a hook overlay | Name built by the schema | `**/*_<suffix>.*` |
| `nonstandard` | Not in the schema and not in any overlay | Entities in schema order, then the suffix | `**/*_<suffix>.*` |
| `extra` | DataType is `extra` | Same as nonstandard, in `sub-<sub>/[ses-<ses>/]extra/` | `**/extra/` |

A `nonstandard` row produces a check warning (`non-standard datatype/suffix`)
but still converts. The directory `.brkraw-bids/` is always listed in
`.bidsignore`. Only `standard` outputs are checked for required sidecar fields.

## MRS (single-voxel spectroscopy)

brkraw-bids converts single-voxel MRS scans (ParaVision methods PRESS, STEAM
and SLASER) into the BIDS `mrs` datatype.

### brkraw-mrs is required

The image is a NIfTI-MRS file written by the converter hook `mrs` of
brkraw-mrs; brkraw-bids does not re-encode it. Without that hook MRS rows
cannot be converted. Install it with:

```text
pip install brkraw-mrs
brkraw hook install mrs
```

Without the hook installed:

- `brkraw bids check` reports an error for each `mrs` row, with the two
  install commands above.
- `brkraw bids convert` treats those rows as incomplete: without
  `--allow-incomplete` nothing is written and the exit code is 1; with it the
  other rows are converted, the `mrs` rows are skipped and their files are
  added to `.bidsignore`. Rows of other datatypes are not affected.

### Datasheet rows

`helper` classifies the methods `press`, `steam` and `slaser` as DataType
`mrs`, Suffix `svs`. Suffixes `svs` and `mrsref` are valid for `mrs` rows. The
output is `sub-<sub>/[ses-<ses>/]mrs/sub-<sub>_..._svs.nii.gz` with a `.json`
sidecar.

```text
Source,ScanID,RecoID,DataType,Suffix,sub,ses
.,<scan>,1,mrs,svs,01,01
```

### Water reference

A water reference is an `mrsref` row (DataType `mrs`, Suffix `mrsref`). There
are two cases.

- A separately acquired water scan: give it its own `mrsref` row on its own
  scan. This is unchanged.
- A reference stored in the water-suppressed scan itself (embedded): add an
  `mrsref` row with the same Source, ScanID and RecoID as the `svs` row. The
  hook argument `reference` of brkraw-mrs writes the stored reference for that
  row.

```text
Source,ScanID,RecoID,DataType,Suffix,sub,ses
.,<scan>,1,mrs,svs,01,01
.,<scan>,1,mrs,mrsref,01,01
```

The sidecar of an embedded reference starts from the matching `svs` row's
sidecar, so values set on the `svs` row (cells, overlays) carry over to the
`mrsref` file; `WaterSuppression` is false.

The NIfTI-MRS header extension of each file carries `SourceDataSHA256`, a hash of the source samples, for comparing files by hand.

If the scan stores no reference, the preflight reports the row as incomplete
with the message `no water reference stored in scan <ScanID>` and stops before
writing. `--allow-incomplete` writes the other outputs and lists the row as
incomplete (see "Incomplete outputs").

brkraw writes the water reference stored in the scan as is; it
does not check where or when it was acquired.

### Sidecar fields

The sidecar comes from `metadata_bids_mrs.yaml` (units follow the BIDS schema;
a field with no ParaVision value is omitted):

| Field | ParaVision source | Unit |
| --- | --- | --- |
| `ResonantNucleus` | acqp `NUCLEUS` | nucleus name |
| `SpectrometerFrequency` | acqp `BF1` | MHz |
| `SpectralWidth` | method `PVM_SpecSWH` (fallbacks `PVM_NavSWh`, `PVM_EffSWh`) | Hz |
| `EchoTime` | method `PVM_EchoTime` | s |
| `RepetitionTime` | method `PVM_RepetitionTime` | s |
| `NumberOfSpectralPoints` | method `PVM_SpecMatrix` (first element) minus the pre-echo points: `PVM_DigShift` when present, else `floor(ACQ_RxFilterInfo[0][0])` on PV 360 (e.g. 2048 and 76.083 give 1972); equals the written data length | count |
| `NumberOfTransients` | method `PVM_NAverages` | count |
| `FlipAngle` | acqp `ACQ_flip_angle` | degrees |
| `MixingTime` | method `StTM`, STEAM only | s |
| `WaterSuppression` | method `PVM_WsMode`, `PVM_WsOnOff` | true or false |
| `AcquisitionVoxelSize` | method `PVM_VoxArrSize` | mm |
| `PulseSequenceType` | method `Method` | PRESS, STEAM or SLASER |

`ResonantNucleus`, `SpectrometerFrequency`, `SpectralWidth` and `EchoTime`
are required by the schema; the rest are recommended. As for other
datatypes, a `sidecar:<Field>` cell overrides a value.

### Scan and DataType guard

Before writing anything, `convert` checks each row against its scan, also
with `--allow-incomplete`, and refuses the run (exit 1) when:

- a row with DataType `mrs` is on a scan that is not single-voxel
  spectroscopy (`PVM_EncSpectroscopy` is not `Yes`, or the method is not
  PRESS, STEAM or SLASER), or
- a row with any other DataType (except `extra`) is on a spectroscopy scan.

`check` reads only the datasheet and does not open scans, so it cannot report
this. MRSI (CSI) scans are not converted as `mrs`; they are not matched by the
anat rule either.

## Schema version

`--schema PATH` on `helper`, `check`, `convert` and `hooks` loads a BIDS schema
from a local path instead of the installed `bidsschematools` schema. The
tested BIDS range is 1.10 to 1.11 (a schema outside it only gives a warning); the schema version is recorded in
the state, and a change of schema version marks outputs as `changed`.

`validate --schema S` accepts a version tag, a path or a URL and passes it to
the validator. Without it `validate` uses the schema file of the installed
`bidsschematools`, the same schema `convert` uses by default. With
`convert --validate`, the same `--schema` value is passed on. A local path
given to `validate` is turned into a `file://` URL (a folder with a
`schema.json` resolves to that file). If you use a non-default schema in
`convert`, pass the same value to `validate`.

## Exit codes

| Command | 0 | 1 | 2 |
| --- | --- | --- | --- |
| `helper` | done | not used | bad input (unknown entity, bad extension, missing raw root, empty datasheet) |
| `check` | no errors (warnings allowed) | one or more errors | unreadable datasheet or schema |
| `convert` | done | check errors, incomplete outputs without `--allow-incomplete`, or (with `--validate`) validator errors | conflicting flags, unreadable input, or validator unavailable |
| `validate` | no errors | the validator reported errors | validator missing or no JSON report |
| `hooks` | no mapping has an error | a mapping has an error | schema could not be loaded |

`brkraw bids` without a subcommand prints help and exits with 2.

## Sidecar fields

The sidecar JSON is built from the metadata specs in
`src/brkraw_bids/specs/metadata_bids_*.yaml` (ParaVision 360), then
overridden by the row's `sidecar:<Field>` cells. A field that cannot be derived
with certainty is omitted, never guessed. Times are in seconds (ParaVision
stores milliseconds), angles in degrees, field strength in Tesla. The datatype
picks the spec: `anat`, `dwi` and `func` have their own; any other datatype
uses the common spec.

Not written in this version: `ScanningSequence`, `SequenceVariant`,
`MultibandAccelerationFactor`, `SliceEncodingDirection`,
`PhaseEncodingDirection`, `SliceTiming`, `VolumeTiming`, `AcquisitionDuration`.
Set them in a `sidecar:<Field>` column if you need them.

The shipped specs carry only fields defined by the BIDS schema; a field that
the schema does not define for the datatype is not written by default.

### Common (all datatypes; anat, dwi and func include these)

| Field | Source parameter | Unit |
| --- | --- | --- |
| `Manufacturer` | constant `Bruker` | |
| `ManufacturersModelName` | visu_pars `VisuStation` | |
| `DeviceSerialNumber` | visu_pars `VisuSystemOrderNumber` | |
| `SoftwareVersions` | visu_pars `VisuAcqSoftwareVersion` | |
| `MagneticFieldStrength` | visu_pars `VisuAcqImagingFrequency` divided by 42.577478 MHz/T, snapped to the nearest nominal field (4.7 to 21.1 T) within 2 percent, else rounded to 0.1 T | T |
| `ReceiveCoilName` | visu_pars `VisuCoilReceiveName` (omitted when absent) | |
| `InstitutionName` | visu_pars `VisuInstitution` | |
| `SequenceName` | visu_pars `VisuAcquisitionProtocol`, fallback acqp `ACQ_protocol_name` | |
| `PulseSequenceDetails` | acqp `PULPROG` without brackets and `.ppg` | |
| `EchoTime` | visu_pars `VisuAcqEchoTime` (several echoes stay a list); left out when 0, no value is invented | s |
| `RepetitionTime` | visu_pars `VisuAcqRepetitionTime`, first element (images with one volume keep this TR of the sequence); func SORDINO and ZTE series with more than one volume: method `NPro` x `PVM_RepetitionTime` (old scans: `RepetitionTime`), left out with a warning without `NPro` | s |
| `FlipAngle` | visu_pars `VisuAcqFlipAngle`, first element | degrees |
| `InversionTime` | visu_pars `VisuAcqInversionTime`, only when present and above 0 | s |
| `PartialFourier` | visu_pars `VisuAcqPartialFourier`: fraction acquired (product of the elements is the reduction factor, so 1.6 gives 0.625); omitted when all 1 | fraction |
| `ParallelReductionFactorInPlane` | method `PVM_EncPpi`, phase element, when above 1 | factor |

### anat

Common fields plus:

| Field | Source parameter | Unit |
| --- | --- | --- |
| `MRAcquisitionType` | visu_pars `VisuCoreDim`, fallback acqp `ACQ_dim`: 2 gives `2D`, 3 gives `3D` | |

### dwi

Common fields plus:

| Field | Source parameter | Unit |
| --- | --- | --- |
| `MRAcquisitionType` | as for anat | |
| `NumberShots` | method `PVM_EpiNShots` | |
| `EffectiveEchoSpacing` | method `PVM_EpiEchoSpacing` / 1000 / `PVM_EncPpi` phase element / `PVM_EpiNShots`; omitted when `PVM_EpiEchoSpacing` is absent | s |
| `TotalReadoutTime` | `EffectiveEchoSpacing` times (matrix size along the phase axis minus 1); phase axis is the index of `phase_enc` in visu_pars `VisuAcqGradEncoding`, applied to visu_pars `VisuCoreSize`, fallback method `PVM_Matrix` | s |

The `.bval` and `.bvec` files are not part of the sidecar; `brkraw-dti`
writes them.

### func

Common fields plus:

| Field | Source parameter | Unit |
| --- | --- | --- |
| `MRAcquisitionType` | as for anat | |
| `NumberOfVolumesDiscardedByScanner` | method `PVM_DummyScans` (written also when 0) | volumes |
| `NumberShots` | method `PVM_EpiNShots` | |
| `EffectiveEchoSpacing` | as for dwi | s |
| `TotalReadoutTime` | as for dwi | s |
| `TaskName` | `sidecar:TaskName` cell, else the `task` entity; omitted when both are empty | |

`TaskName` is added by the converter, not by the metadata spec. For rows that
use another datatype (for example `fmap`) only the common fields are written.
