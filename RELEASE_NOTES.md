# Release notes

# Release v0.1.2rc1

Date: 2026-12-26

- `convert` into a dataset that is already there now adds the new subjects of
  the sheet to `participants.tsv`, in every `--existing` mode. Before (0.1.0,
  0.1.1) the file was not updated with `skip` (or `ask`), so the new subject
  was missing; with `overwrite` it was written again from the current sheet
  only, so the subjects of earlier runs were lost.
- To repair such a dataset, run `convert` again with this version on the same
  `BIDS_ROOT`, with a sheet that has the rows of the missing subjects
  (`Convert` not `no`; one earlier sheet after another also works). Their lines
  are added. `--skip-existing` leaves changed outputs as they are; do not give
  `--prune` with a sheet that lists only a part of the dataset. Values and
  descriptions written by hand that an `overwrite` run removed are not restored
  from anywhere: enter them again. Without a sheet for a subject, add its line
  to `participants.tsv` by hand (`sub-<label>`, one tab-separated cell per
  column, `n/a` where unknown).
- The merge removes no line. An empty cell of the sheet clears nothing (a value
  in the sheet does replace the one in the file). Columns and descriptions
  written by hand stay. A file that cannot be read, or a git-annex link whose
  content is not there, is left alone with a warning. When a change is needed,
  a link with content or a read-only file is replaced by a regular file; the
  link target is not changed.
- A sidecar has no `EchoTime` when the echo time in the header is 0 (SORDINO
  and ZTE scans), also when the metadata spec of a hook gives it, because the
  BIDS validator reports `EchoTime: 0` as an error. A value typed into the
  datasheet is written as typed.
- A scan with raw data only and no converter hook is left out with the reason,
  and the other scans are converted (before, brkraw 0.6.2 stopped the whole
  run).
- `RepetitionTime` of a func SORDINO or ZTE series with more than one volume is
  `NPro` x `PVM_RepetitionTime` (before: the TR of one spoke). Without `NPro`
  it is left out with a warning. `convert --existing overwrite` renews the
  sidecars of a dataset that is already there.

# Release v0.1.1

- Session-folder discovery: a child folder of `RAW_ROOT` that does not load as a
  study is searched for loadable folders and `.zip`/`.pvdatasets` archives.
  `Source` is the path relative to `RAW_ROOT` including the archive name, for
  example `<session>/<session>.zip`. `brkraw bids helper --depth N` sets how
  many levels are searched (default 1; 0 is the 0.1.0 behavior). `helper`
  discovers sources with this rule and `convert` resolves `Source` under
  `RAW_ROOT`; `contextmap` names its map file from `Source` only. Append mode keeps
  existing lines byte for byte; a source whose top folder is present but empty
  (disconnected dataset) is not marked `source missing`. Hidden names are
  skipped.
- `convert` refuses a non-writable output folder in the plan, with
  `output folder <path> is not writable ...; nothing was written` and exit
  code 1, before anything is written (before: an uncaught `PermissionError`).
- `convert` with `--existing skip`: adding a row of an existing `Source` (new
  scan or session label) no longer marks the existing outputs of that source
  `changed`. Outputs of 0.1.0 state stay `unchanged`.
- `convert --sidecar-only` records its outputs as image-absent; a later normal
  run writes the image.
- `convert`: a converting row over absent raw content is an error of the run
  (`N converting row(s) have absent raw content; nothing was written`, exit
  code 2, nothing written); with `--dry-run` it is a warning. Rows with
  `Convert=no`, unchanged outputs and skipped changes are not looked at.
- `check` messages report the physical file line of a row; a quoted newline in
  a cell no longer shifts later row numbers.

# Release v0.1.0

Date: 2026-12-09

First final release on PyPI. It carries the full 0.1.0rc1 content below.

- Embedded MRS water reference: an `mrsref` row with the same Source, ScanID
  and RecoID as an `svs` row writes the reference stored in the scan (sidecar
  `WaterSuppression` false). A scan with no stored reference is reported by the
  preflight as incomplete. The NIfTI-MRS header extension of each MRS file
  carries `SourceDataSHA256` (written by brkraw-mrs 0.3.0rc3), a hash of the
  source samples, for comparing files by hand. brkraw-bids needs
  `brkraw>=0.6.1`.
- `brkraw bids helper`: create a datasheet from a raw dataset root, or append
  new scans to an existing one (existing lines are kept; rows whose source
  vanished get a `source missing` note). Supports `--entities`, `--overwrite`,
  `--dry-run`, `--schema` and `--no-hook-overlays`.
- `brkraw bids check`: check a datasheet against the BIDS schema; every
  problem is reported at once with its row and column.
- `brkraw bids convert`: write a BIDS root from a datasheet. Incremental: each
  output is compared with `.brkraw-bids/state.json` and is new, unchanged,
  changed or orphan. Flags: `--existing`, `--yes`, `--skip-existing`,
  `--prune`, `--sidecar-only`, `--dry-run`, `--allow-incomplete`, `--schema`,
  `--validate`, `--no-hook-overlays`. Writes are atomic.
- Incomplete outputs: a preflight finds outputs that miss required sidecar
  fields and stops before writing anything; `--allow-incomplete` writes them,
  lists their files in `.bidsignore` and records them in
  `.brkraw-bids/report.json`.
- Scans with several slice packs are written as `chunk-<i>` outputs (image,
  sidecar, and bval/bvec for dwi) when the schema allows `chunk`; a user-set
  `chunk` or a schema without `chunk` skips the scan with a warning. Chunk
  files are tracked in the state files and the report, and handled by
  `--sidecar-only` and `--prune`.
- Site identity fields (`InstitutionName`, `DeviceSerialNumber`) are no longer
  written to sidecars by default; `brkraw bids convert --keep-site-fields`
  writes them.
- `License` and `Authors` for `dataset_description.json` via
  `brkraw bids convert --license` and `--author`, or an optional
  `dataset.yaml` next to the datasheet.
- `brkraw bids helper`: added rows whose sidecar lacks required fields get the
  note `missing required: ...` (`TaskName` is not listed).
- Non-standard datatype/suffix rows are converted with a warning and listed in
  `.bidsignore`; rows with DataType `extra` go to an `extra` folder that is
  also ignored.
- `brkraw bids validate`: run `bids-validator-deno` with the same schema that
  convert used and print a short summary of the issues.
- `brkraw bids hooks`: list the BIDS mappings declared by installed brkraw
  hooks and any problems in them.
- Hook BIDS mapping (manifest `bids:` section, version 1): context map,
  metadata spec and schema overlay. Overlays can add suffixes for existing
  entities only; the official schema always wins.
- BIDS sidecar metadata specs for anat, dwi and func (see
  [docs/usage.md](docs/usage.md)). `.bval`/`.bvec` for dwi need `brkraw-dti`.
- Conversion runs through generated brkraw context maps (one per Source),
  metadata specs (one per DataType) and `_fallback.yaml`, kept in
  `code/brkraw-bids/` of the BIDS root and reusable with `brkraw convert -M`.
- `brkraw bids contextmap`: write those files from a raw root and datasheet
  without converting. `--context-map FILE` (also on `convert`) adds a user
  context map.
- Value precedence is applied: datasheet row > user context map > hook
  context map > metadata. Hook context maps and metadata specs are used.
