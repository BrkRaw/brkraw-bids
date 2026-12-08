# brkraw-bids

brkraw-bids is a plugin for brkraw that converts Bruker ParaVision data to
BIDS. It registers the `brkraw bids` command through the `brkraw.cli` entry
point group.

How it works:

1. `brkraw bids helper` reads the raw studies and writes a datasheet (csv or
   tsv) with one row per scan and reconstruction. It guesses the BIDS datatype
   and suffix from the ParaVision method and never guesses unknown methods.
2. You edit the datasheet.
3. `brkraw bids check` tests the datasheet against the BIDS schema and reports
   every problem at once.
4. `brkraw bids convert` writes the images, sidecars, `dataset_description.json`,
   `README`, `participants.tsv`, `participants.json` and `.bidsignore`, and keeps
   a record of what it wrote in `.brkraw-bids/state.json` so that later runs
   are incremental.
5. `brkraw bids validate` runs `bids-validator-deno` on the result.

Raw data is never modified, and nothing is written outside the BIDS root.

The BIDS rules come from the official schema (`bidsschematools`). Installed
brkraw hooks can add suffixes through a schema overlay; see
[hooks.md](hooks.md).

## Contents

- [usage.md](usage.md)
    - Subcommands: helper, check, convert, validate, hooks
    - Datasheet columns
    - Incremental use
    - Incomplete outputs
    - Non-standard and extra rows
    - Schema version
    - Exit codes
    - Sidecar fields per datatype
- [hooks.md](hooks.md)
    - The `bids:` manifest section
    - Schema overlays
    - `--no-hook-overlays` and `brkraw bids hooks`
    - Value precedence (planned)
- [../RELEASE_NOTES.md](../RELEASE_NOTES.md)
