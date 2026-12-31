# BLS Current Population Survey (CPS) Import

Automated StatVar Processor import for national U.S. labor force statistics from
the Bureau of Labor Statistics (BLS) Current Population Survey (CPS).

## Source and Coverage

- **Source:** [BLS Current Population Survey (CPS)](https://www.bls.gov/cps/)
- **Raw Data URL:** `https://download.bls.gov/pub/time.series/ln/ln.data.1.AllData`
- **Geography:** United States (`country/USA`)
- **Measurement Method:** `BLSSeasonallyAdjusted`
- **Time Coverage:** Monthly (`P1M`) and quarterly (`P3M`) from `1948-01` to the
  latest BLS release (published monthly, typically on the first Friday of each
  month).
- **Series and StatVars:**

| BLS Series ID | Observation Period | Scaling | StatisticalVariable |
|---|---|---|---|
| `LNS11000000` | `P1M` | `x1000` | `Count_Person_InLaborForce` |
| `LNS11000000Q` | `P3M` | `x1000` | `Count_Person_InLaborForce` |
| `LNS12000000` | `P1M` | `x1000` | `Count_Person_Employed` |
| `LNS12000000Q` | `P3M` | `x1000` | `Count_Person_Employed` |
| `LNS13000000` | `P1M` | `x1000` | `Count_Person_Unemployed` |
| `LNS13000000Q` | `P3M` | `x1000` | `Count_Person_Unemployed` |
| `LNS14000000` | `P1M` | `1` | `UnemploymentRate_Person` |
| `LNS14000000Q` | `P3M` | `1` | `UnemploymentRate_Person` |

## Prerequisites

From the repository root, initialize the Python virtual environment:

```bash
./run_tests.sh -r
```

## Pipeline Overview

All commands below assume the working directory is `statvar_imports/us_bls/bls_cps/`.

1. **Download and Filter (`download.py`):**
   - Downloads `ln.data.1.AllData` unchanged into `input_files/raw/ln.data.1.AllData`.
   - Uses `curl_cffi` (`impersonate="chrome124"`) because `download.bls.gov`
     blocks standard Python `requests` TLS fingerprints with HTTP 403 on GCP
     virtual machines.
   - Uses `@retry` exponential backoff (`tries=3`, `delay=5s`, `backoff=2`,
     `max_delay=60s`) on transient failures while failing immediately on
     permanent HTTP errors (e.g., 404). Validates HTTP status,
     non-HTML/non-soft-404 response content, `Content-Length`, required TSV
     columns, and non-empty data rows before atomically replacing the raw file.
   - Filters `input_files/raw/ln.data.1.AllData` (~376 MB, ~9.37M rows across
     ~200k+ series) in bounded chunks with `pandas` to keep only the 8 target
     `LNS*` series (~5,048 rows), trimming fixed-width TSV padding and writing
     `input_files/staged/bls_cps_input.csv` atomically. (`stat_var_processor.py`
     supports enumerated denylisting via `#IgnoreRow`, not an allowlist
     pre-filter across hundreds of thousands of arbitrary unmapped series IDs.)
   - Uses `util/log_util.py` (`configure_logging`, `install_redacting_filter`,
     `log_struct`) and `util/redaction/` (`redact_url`) for structured logging
     and credential-safe URL redaction.
   - Supports `--skip_download` to re-run `filter_bls_cps_file` locally against
     an already-downloaded `input_files/raw/ln.data.1.AllData` without
     re-downloading from BLS.
   - Fails fast if any of the 8 expected series is absent or if a target row is
     malformed. Preserves `"-"` missing-value placeholders verbatim so
     `stat_var_processor.py` drops non-numeric values without converting them to
     `0`.

2. **Schema Mapping and StatVar Processing (`stat_var_processor.py`):**
   - Reads `input_files/staged/bls_cps_input.csv` with `bls_cps_pvmap.csv`,
     `bls_cps_metadata.csv`, and `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`.
   - Performs all schema mapping (`series_id` -> StatVar PVs, `country/USA`,
     `BLSSeasonallyAdjusted`, `P1M`/`P3M`), ISO `YYYY-MM` date assembly
     (`M01`..`M12` and `Q01`..`Q04` -> `03`/`06`/`09`/`12`), `1000x` count
     scaling via `#Multiply`, and dropping of `"-"` placeholders.
   - Outputs `output_files/bls_cps.csv`, `output_files/bls_cps.tmcf`, any new
     StatVars to `output_files/*.mcf`, and processing counters to
     `counters/bls_cps_counters.csv`.

### Running Locally

From `statvar_imports/us_bls/bls_cps/`:

```bash
../../../.env/bin/python download.py
# Or re-run filtering only against an existing input_files/raw/ln.data.1.AllData:
../../../.env/bin/python download.py --skip_download
../../../.env/bin/python ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/staged/bls_cps_input.csv \
  --pv_map=bls_cps_pvmap.csv \
  --config_file=bls_cps_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output_files/bls_cps \
  --output_counters=counters/bls_cps_counters.csv
```

## Important Files

- `download.py`: Downloads unmodified `ln.data.1.AllData` with `curl_cffi` and
  exponential backoff (`@retry`), then filters to the 8 `LNS*` series with
  chunked `pandas` (supports `--skip_download` for local filter-only reruns).
- `bls_cps_pvmap.csv`: PV map for series, periods, dates, place, and scaling.
- `bls_cps_metadata.csv`: Non-default `stat_var_processor.py` configuration.
- `provenance.mcf`: Provenance metadata node (`dc/base/BLS_CPS`) included in
  `manifest.json` `import_inputs.node_mcf`.
- `manifest.json`: Auto-refresh import specification (`BLS_CPS`).
- `validation_config.json`: Custom consistency, freshness, coverage, and value
  bounds validation rules.
- `statvar_test_config.json`: Hermetic `stat_var_processor.py` regression test
  configuration for `statvar_imports/statvar_imports_test.py`.
- `download_test.py`: Unit tests for download, structured logging/redaction,
  `--skip_download`, and pandas filtering logic.
- `test_data/`: Small raw sample, staged input, minimal local
  `existing_stat_vars.mcf`, and expected `stat_var_processor` CSV and TMCF
  outputs.

## Testing

From the repository root:

```bash
./run_tests.sh -p statvar_imports/us_bls/bls_cps
.env/bin/python statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_bls/bls_cps
./run_tests.sh -l
```

To verify `test_data/` against `stat_var_processor.py` (writing outputs outside
the repo):

```bash
./.env/bin/python tools/statvar_importer/stat_var_processor.py \
  --input_data=statvar_imports/us_bls/bls_cps/test_data/bls_cps_input.csv \
  --pv_map=statvar_imports/us_bls/bls_cps/bls_cps_pvmap.csv \
  --config_file=statvar_imports/us_bls/bls_cps/bls_cps_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=/tmp/bls_cps_check/bls_cps_output \
  --output_counters=/tmp/bls_cps_check/counters.csv
```

## Refresh Procedure

This import is configured for automated weekly refresh in `manifest.json`
(`0 16 * * 5`, Fridays at 16:00 UTC, following the monthly first-Friday BLS
Employment Situation release). Each run fetches a fresh copy of
`ln.data.1.AllData`, archives raw and staged inputs plus counters in GCS
`source_files/`, and validates output consistency, freshness, coverage, and
bounds against `validation_config.json`.
