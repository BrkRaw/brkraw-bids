# brkraw-bids

BIDS conversion for [brkraw](https://github.com/BrkRaw/brkraw). It adds the
`brkraw bids` command, which turns Bruker ParaVision studies into a BIDS
dataset through a datasheet that you can read and edit.

All BIDS rules (entities, entity order, label formats, datatypes, suffixes,
required sidecar fields) are read from the official BIDS schema through
`bidsschematools`. Nothing about BIDS is hard-coded in the package.

Sidecars leave out site identity fields (`InstitutionName`,
`DeviceSerialNumber`) unless you opt in with `--keep-site-fields`;
`License` and `Authors` for `dataset_description.json` come from `--license`,
`--author` or a `dataset.yaml`.

## Install

```bash
pip install brkraw-bids
```

To write `.bval` and `.bvec` files for `dwi` scans, install the diffusion
plugin as well:

```bash
pip install brkraw-dti
```

Without `brkraw-dti`, `brkraw bids convert` still writes the dwi image and
sidecar and prints a warning that the `.bval`/`.bvec` files are missing.

`brkraw-bids` needs Python 3.11 or newer and brkraw 0.6.1rc2 or newer (below
0.7). It depends on `bidsschematools` and `bids-validator-deno`.

## Quick start

```bash
# 1. Scan the raw data and write a datasheet (one row per scan and reconstruction).
brkraw bids helper /path/to/raw -o sheet.csv

# 2. Open sheet.csv in a spreadsheet editor and fix the rows
#    (labels, run numbers, Convert, sidecar:<Field> values ...).

# 3. Check the datasheet against the BIDS schema.
brkraw bids check sheet.csv

# 4. Convert; see what would happen first with --dry-run.
brkraw bids convert /path/to/raw sheet.csv -o /path/to/bids --dry-run
brkraw bids convert /path/to/raw sheet.csv -o /path/to/bids

# 5. Validate the result with bids-validator-deno.
brkraw bids validate /path/to/bids
```

Run `brkraw bids <command> --help` for every flag.

## Documentation

- [docs/index.md](docs/index.md): overview and table of contents.
- [docs/usage.md](docs/usage.md): every subcommand and flag, the datasheet
  columns, incremental use, incomplete outputs, exit codes and the sidecar
  fields that are written.
- [docs/hooks.md](docs/hooks.md): how a brkraw hook can add BIDS metadata and
  schema overlays.
- [RELEASE_NOTES.md](RELEASE_NOTES.md): changes per version.

## Citation

See [CITATION.cff](CITATION.cff). If you use converted data, please cite
brkraw.
