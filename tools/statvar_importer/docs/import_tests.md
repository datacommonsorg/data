# Import tests

An import test runs `stat_var_processor.py` with an import's PV map and config
on a small input, and compares the output with expected files in `test_data/`.
Use this guide to add a test to an import under `statvar_imports/`, or to update
a test after the PV map, the config, or the processor changes.

A passing test shows that the output is unchanged. It doesn't show that the
output is correct. Review the expected files before you commit them.

## Contents

- [Add a test](#add-a-test)
- [Update a test](#update-a-test)
- [Run the tests](#run-the-tests)
- [Test config reference](#test-config-reference)
- [Keep test data small](#keep-test-data-small)
- [Limits](#limits)

## Add a test

Run the commands from the repository root with the repository environment
active (`source .env/bin/activate`). In the commands, `<import-dir>` is the
import's folder, such as `statvar_imports/uae_bayanat/uae_population`, and
`<output>` is the file name in the test config's `output_path`, such as
`uae_population_output`.

Follow these steps. Each step ends with a check that tells you it is done:

1. **Create the test input.** If `<import-dir>/test_data/` already has a test
   input, you can reuse it. Otherwise, follow
   [A test input that covers every StatVar](data_sampler.md#a-test-input-that-covers-every-statvar)
   and save the sample in `<import-dir>/test_data/` with an `_input` suffix,
   such as `<name>_input.csv`. An import that runs the processor several times
   needs one input for each command. Because output-driven sampling drops rows
   that emit no observations, also verify your sample includes boundary and
   negative cases relevant to the import:
   - at least one row mapped to `#ignore` (if the PV map ignores rows or
     categories),
   - missing/placeholder values (such as blank cells or `NA`/`..`) when present
     in source data,
   - boundary numeric values (`0`, decimals, or negatives if applicable), and
   - multiple places and dates (covering each place type the import emits).

   *Done when* the sample's output has the same StatVars and property
   combinations as the full output, and the sample meets the limit in
   [Keep test data small](#keep-test-data-small).

1. **Write the test config.** Create `<import-dir>/statvar_test_config.json`
   with one entry for each `stat_var_processor.py` command in the import's
   `manifest.json` or run script. Copy the flags of the command, with the
   changes in [Processor arguments](#processor-arguments). If a command has
   `--existing_statvar_mcf`, create a local file of existing StatVars for the
   test; see [Existing StatVars](#existing-statvars). *Done when* every PV map
   and config file that the import passes to the processor is in an entry, and
   no entry has a `gs://` path.

1. **Generate the expected output.** Run the test and keep its output:

   ```bash
   python3 tools/statvar_importer/stat_var_test_runner.py \
     --test_config=<import-dir>/statvar_test_config.json \
     --quiet --keep_temp_dir --test_output=/tmp/<output>_test.json
   ```

   This first run exits with code 1 and status `MISSING_EXPECTED`, because the
   expected files don't exist yet. In `/tmp/<output>_test.json`, the
   `output_dir` value of the test is the folder with the output. Copy the CSV,
   the TMCF, and the StatVar MCF into `test_data/`:

   ```bash
   cp <output_dir>/<output>.csv <output_dir>/<output>.tmcf \
     <output_dir>/<output>_stat_vars.mcf <import-dir>/test_data/
   ```

   If `test_data/` has older expected files with other names, delete them.
   Keep the names of the copied files: the TMCF has the name of the output
   file in it. Before committing any checked-in file, strip local workstation
   paths or machine-specific references (such as the `# Auto generated using
   command: ...` first line of generated `.mcf` files).

   *Done when* every `expected_output_file` in the test config exists.

1. **Review the expected output.** Apply the
   [success checks](../README.md#check-the-results) to the files you copied.
   *Done when* every check holds.

1. **Run the test.** Run it two times, because the processor can write rows in
   a different order on each run:

   ```bash
   python3 statvar_imports/statvar_imports_test.py --test_root=<import-dir>
   ```

   *Done when* both runs print `OK` and `git status` shows only the test config
   and changes in `test_data/`.

## Update a test

A test fails when the output differs from the expected files. To find the
difference, run the command of step 3 in [Add a test](#add-a-test) and read
`/tmp/<output>_test.json`. Each output has a `diff_status` from
[Diff status](#diff-status) and a `diff_sample`. The `diff_output` value is the
file with the full difference.

Then take one of these actions:

- **You intended the change.** Repeat steps 3 to 5 of
  [Add a test](#add-a-test), and review the difference in the expected files
  with `git diff` before you commit them.
- **You didn't intend the change.** Fix the PV map, the config, or the code
  until the test passes with the expected files unchanged.

## Run the tests

Use the command for the task:

| Task                                    | Command                                                                                                      |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| Run one test config and show its log    | `python3 tools/statvar_importer/stat_var_test_runner.py --test_config=<import-dir>/statvar_test_config.json` |
| Run the tests of one import or folder   | `python3 statvar_imports/statvar_imports_test.py --test_root=<dir>`                                          |
| Run the tests of all imports            | `./run_tests.sh -p statvar_imports/`                                                                         |

`statvar_imports_test.py` runs every `statvar_test_config*.json` under the
folder, each in its own process. It also fails a test that leaves new,
modified, or deleted files in the import folder.

`stat_var_test_runner.py` exits with code 0 only when every output matches. It
has these options:

- `--quiet` hides the processor's info/debug log while keeping warnings and
  errors visible.
- `--keep_temp_dir` keeps the output, the counters, and the processor's logs
  after the run, and prints the folder.
- `--test_output=<file>` saves the result as JSON.
- `--allow_remote_paths` allows `gs://` or `http(s)://` paths for ad-hoc local
  debugging (rejected by default in hermetic test runs).

## Test config reference

The test config is a JSON list with one entry for each processor command. Name
the file `statvar_test_config.json`. For a second config in the same folder,
add a suffix, such as `statvar_test_config_states.json`.

This example is from
[`uae_population`](../../../statvar_imports/uae_bayanat/uae_population/statvar_test_config.json):

```json
[
  {
    "test_name": "Test_UAE_population",
    "statvar_processor_args": {
      "pv_map": "uae_population_pvmap.csv",
      "config_file": "uae_population_metadata.csv",
      "places_resolved_csv": "uae_population_places_resolved_csv.csv",
      "input_data": "test_data/uae_population_input.xlsx",
      "output_path": "output/uae_population_output"
    },
    "statvar_processor_outputs": [
      {
        "output_name": "UAE_population_output_csv",
        "output_file": "output/uae_population_output.csv",
        "expected_output_file": "test_data/uae_population_output.csv",
        "diff_config": {
          "fingerprint_dcid": 1
        }
      },
      {
        "output_name": "UAE_population_output_tmcf",
        "output_file": "output/uae_population_output.tmcf",
        "expected_output_file": "test_data/uae_population_output.tmcf"
      },
      {
        "output_name": "UAE_population_output_stat_vars",
        "output_file": "output/uae_population_output_stat_vars.mcf",
        "expected_output_file": "test_data/uae_population_output_stat_vars.mcf"
      }
    ]
  }
]
```

Each entry has these keys:

| Key                         | Required | Use                                                                                                                   |
| --------------------------- | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `test_name`                 | Yes      | Name of the test and of its output folder. Use letters, digits, and underscores.                                      |
| `statvar_processor_args`    | Yes      | Command line flags of the processor; see [Processor arguments](#processor-arguments).                                 |
| `statvar_processor_outputs` | Yes      | Output files to compare; see [Outputs](#outputs).                                                                     |
| `statvar_processor_config_override` | No       | Processor settings that override `config_file` and test defaults; see [Processor settings for tests](#processor-settings-for-tests). |
| `expected_error_counters`   | No       | Error counters that the test allows; see [Error counters](#error-counters).                                           |
| `env_file`                  | No       | File with environment variables for the processor.                                                                    |

### Processor arguments

`statvar_processor_args` maps each processor flag to its value, without the
leading `--`. The test runs the processor in the import folder, so write paths
relative to that folder. Copy the flags from the import's command, with these
changes:

- **`input_data`.** Use the test input in `test_data/`, named
  `<name>_input.<ext>` (such as `test_data/<name>_input.csv`). An Excel file
  works. The test writes the CSV files converted from it outside the import
  folder.
- **`output_path`.** Use a relative path ending in `_output` (such as
  `output/<name>_output`), or match the basename in `manifest.json` if you want
  the generated `.tmcf` table name to match production. The test writes the
  output to a temporary folder and rejects `gs://`/`http(s)://` or paths that
  escape the temporary folder (such as `..` or absolute paths).
- **`existing_statvar_mcf`.** Replace a `gs://` path with a local file in
  `test_data/`; see [Existing StatVars](#existing-statvars). A test reads only
  files in the repository.
- **`output_counters`.** Leave it out. The test saves the counters in the
  temporary folder.

Keep every other flag, such as `pv_map`, `config_file`, `places_resolved_csv`,
and `statvar_dcid_remap_csv`.

### Existing StatVars

An import that runs with `--existing_statvar_mcf` reuses the dcids of StatVars
in that file. The file in `gs://unresolved_mcf` has every existing StatVar, and
a test can't read it. Give the test a local file with only the StatVars that
the test input produces:

1. Set `DATA_ROOT` to the repository root, then run the import's command on the
   test input, keeping its other flags (such as `--places_resolved_csv`) and
   the `gs://` path. Add `--output_only_new_statvars=false` so that the
   processor writes every StatVar of the test input, with its existing dcid,
   to the StatVar MCF, and set `--intermediate_dir` so temporary files stay
   outside the import folder:

   ```bash
   export DATA_ROOT=$(git rev-parse --show-toplevel)
   python3 $DATA_ROOT/tools/statvar_importer/stat_var_processor.py \
     --input_data=$DATA_ROOT/<import-dir>/test_data/<name>_input.csv \
     --pv_map=$DATA_ROOT/<import-dir>/<import>_pvmap.csv \
     --config_file=$DATA_ROOT/<import-dir>/<import>_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_only_new_statvars=false \
     --intermediate_dir=/tmp/<output>_existing \
     --output_path=/tmp/<output>_existing/<output> \
     --output_counters=/tmp/<output>_existing/counters.csv
   ```

   The run needs read access to the bucket. Without access, it fails with
   `403 Forbidden`.

1. Copy the StatVar MCF into `test_data/` and strip its `# Auto generated
   using command: ...` first line (and any other local paths) before
   committing:

   ```bash
   cp /tmp/<output>_existing/<output>_stat_vars.mcf \
     $DATA_ROOT/<import-dir>/test_data/existing_stat_vars.mcf
   ```

   If the import's `--config_file` explicitly sets `output_only_new_statvars`,
   it overrides the CLI flag during this manual run; temporarily remove or set
   it to `false` to write all StatVars. (During automated test runs, the test
   runner enforces `output_only_new_statvars: false` in the merged config.)

1. Set the file in `statvar_processor_args` of the test config:

   ```json
   "existing_statvar_mcf": "test_data/existing_stat_vars.mcf"
   ```

Repeat these steps when the test input or the PV map changes the StatVars of
the test.

### Outputs

Each item of `statvar_processor_outputs` compares one output file with its
expected file:

| Key                    | Use                                                                                         |
| ---------------------- | ------------------------------------------------------------------------------------------- |
| `output_name`          | Name of the comparison in the result.                                                       |
| `output_file`          | File that the processor writes, as the `output_path` value followed by the file's ending.   |
| `expected_output_file` | Expected file in `test_data/`.                                                              |
| `diff_config`          | Settings for the comparison.                                                                |

Compare the CSV, the TMCF, and the StatVar MCF. The comparison reads each file
as a set of nodes and ignores comments (including `#input` debug columns in
CSVs) and the order of nodes and properties.

For `StatVarObservation` outputs (including SVObs CSVs), the diff tool enables
`fingerprint_dcid` automatically when it is not specified, pairing each row
with the expected row that has the same properties other than `value` so row
order changes don't fail the test. You can still set `"fingerprint_dcid": 1`
explicitly on a CSV output, or `"fingerprint_dcid": 0` to compare by row
number. Do **not** enable `fingerprint_dcid` on `_stat_vars.mcf`, `.tmcf`, or
entity CSVs with a `dcid` column, because `fingerprint_dcid` ignores `Node` and
`dcid` during comparison.

To ignore a property, list it in `"ignore_property"`. To allow an output file
that intentionally contains 0 nodes or rows (for example, an empty `_stat_vars.mcf`
when `output_only_new_statvars` is overridden to `true`), set
`"allow_empty_output": true` in `diff_config`. `diff_mcf_files()` in
[`mcf_diff.py`](../mcf_diff.py) lists the other settings.

### Diff status

The result of a comparison has one of these statuses, or several joined with
`|`, such as `ADDED|DELETED`:

| Status             | Meaning                                                                             |
| ------------------ | ----------------------------------------------------------------------------------- |
| `MATCHED`          | The output is the same as the expected file.                                        |
| `ADDED`            | The output has nodes that the expected file doesn't have.                           |
| `DELETED`          | The expected file has nodes that the output doesn't have.                           |
| `MODIFIED`         | A node has different properties, such as a different `value`.                       |
| `CONFLICT`         | Conflicting duplicate nodes or duplicate SVObs fingerprints failed to merge.        |
| `EMPTY_OUTPUT`     | Both actual and expected outputs have 0 nodes/rows (unless `allow_empty_output`).   |
| `MISSING_EXPECTED` | The expected file doesn't exist.                                                    |
| `MISSING_ACTUAL`   | The processor didn't write the output file.                                         |
| `INVALID_OUTPUT`   | Reserved/duplicate `output_name` or disallowed remote path in the output config.    |

A test passes only when every output is `MATCHED`.

### Error counters

The processor counts problems that it continues past in counters named
`error-*` / `error_*`, such as `error-unresolved-place`. A test fails when a run
has an error counter above 0, even if every output matches. A test also fails on
dropped observation/row counters: `dropped-svobs-unresolved-place`,
`dropped-svobs-unresolved-date`, `dropped-svobs-invalid`,
`dropped-svobs-with-invalid-statvar`, `dropped-invalid-statvars`,
`dropped-invalid-svobs`, and `input-rows-ignored-too-few-columns`. The result
lists the counters in `error_counters`.

Fix the PV map or the config to remove the error. For a place or other source
text that the import leaves out on purpose, map it to `#ignore` in the PV map;
see
[Ignore places and source text](../README.md#ignore-places-and-source-text).

If the import produces another error on purpose, list the counter in
`expected_error_counters` of the entry, without the stage prefix that the
counters file adds:

```json
"expected_error_counters": ["error-duplicate-statvars"]
```

### Processor settings for tests

A test runs the processor without lookups in the Data Commons API, so that the
result is the same on every run. The test runner overrides these processor
settings for hermetic runs, whatever the import's config file has:

| Setting                                   | Effect in a test                                                                        |
| ----------------------------------------- | --------------------------------------------------------------------------------------- |
| `reconcile_nodes`                         | `false`: keeps generated nodes as they are, without a schema lookup.                    |
| `recon_lookup_api`                        | `false`: skips the API lookup for replaced schema.                                      |
| `resolve_places`                          | `false`: resolves places only with the import's local place files.                      |
| `place_resolver_local_only`               | `true`: blocks all external API calls in `PlaceResolver` and uses only local files.     |
| `output_only_new_statvars`                | `false`: writes every generated StatVar to `_stat_vars.mcf`, without an API call.       |
| `generate_schema_mcf`                     | `false`: writes no schema MCF.                                                          |
| `check_url`                               | `false`: skips live HTTP checks on URLs in StatVars.                                    |
| `schemaless_statvar_comment_undefined_pvs`| `false`: skips DC API checks for undefined PVs on schemaless StatVars.                  |
| `pv_map_drop_undefined_nodes`             | `false`: skips DC API checks when filtering undefined PVMap nodes.                      |
| `data_url`                                | `""`: disables downloading remote input data if a local input is missing.               |
| `parallelism`                             | `0`: runs single-process; `statvar_imports_test.py` parallelizes across imports.        |

The test also removes `DC_API_KEY`, `MAPS_API_KEY`, and `GOOGLE_GENAI_KEY` from
the processor's environment, rejects `gs://` and `http(s)://` paths by default
(unless `--allow_remote_paths` is passed), and stages input files (such as
`input_data`, `places_resolved_csv`, `places_csv`, and `existing_statvar_mcf`,
whether set on the CLI or inside `config_file`) into a temporary directory so
committed files are never modified in place and `config_file` cannot override
staged test inputs or temp output paths.

To override a setting from `config_file` or the test defaults for one test, set
it in `statvar_processor_config_override`:

```json
"statvar_processor_config_override": {
  "reconcile_nodes": true
}
```

A test with a setting turned on depends on the network and on the data in the
API. Turn a setting on only when the import's output is wrong without it.

## Keep test data small

Keep each file in `test_data/` representative and small: target under **100 KB**
and **~100 rows**, with a hard cap of **500 KB** per file.

If the sample that covers every StatVar is larger, split the import's commands
into separate entries, each with its own input. If a file still needs to be
larger, explain why in the pull request.

Commit test files as regular Git files (not Git LFS). The repository stores
other large files with Git LFS, and CI checkouts may not fetch LFS objects.

## Limits

- **Location.** `statvar_imports_test.py` finds test configs only under
  `statvar_imports/`.
- **Expected files.** No command rewrites the expected files. Repeat steps 3 to
  5 of [Add a test](#add-a-test).
- **Counters.** A test fails on `error-*`/`error_*` counters and key dropped
  observation/row counters; see [Error counters](#error-counters). It doesn't
  fail on `warning-*` or other counters, so read `statvar_counters.csv` in the
  temporary folder when you review the output.
- **Existing StatVars.** The local file from
  [Existing StatVars](#existing-statvars) is a copy made when the test was
  created. A test doesn't show a StatVar that Data Commons added or renamed
  later.
- **API lookups.** If a test fails with `429 Too Many Requests` or a network
  error from an unhandled API path, report the lookup instead of adding an API
  key.
