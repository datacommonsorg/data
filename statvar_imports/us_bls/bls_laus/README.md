# BLS Local Area Unemployment Statistics (`BLS_LAUS`)

## Overview

Automated Data Commons `stat_var_processor` import for the U.S. Bureau of Labor
Statistics (BLS) Local Area Unemployment Statistics (LAUS) dataset, covering
monthly (`P1M`) and annual average (`P1Y`) labor force, employment,
unemployment, and unemployment rate observations across US states, metropolitan
statistical areas, counties, and cities/towns.

- **Source**: [BLS LAUS](https://www.bls.gov/lau/)
  (`https://download.bls.gov/pub/time.series/la/`)
- **Raw Source Files**: `la.area`, `la.data.2.AllStatesU`,
  `la.data.3.AllStatesS`, `la.data.60.Metro`, `la.data.64.County`,
  `la.data.65.City`
- **Active Live Window (`2021–present`)**: Downloaded fresh and processed on
  every scheduled run (`--start_year=2021`, no upper year cutoff). Because BLS
  annual April benchmark revisions only update the preceding 5 calendar years,
  setting `start_year=2021` covers the full active revision window and all
  future releases. Non-numeric suppressed placeholders (`"-"`) are skipped by
  the live pipeline so `dc-import genmcf` passes `check_lint_error_count` with
  `0` lint errors.
- **Historical Archive (`1976–2020` + prior suppressed records)**: Frozen,
  pre-resolved historical MCF shards (`11,084,472` observations for `1976–2020`
  plus `28,056` pre-resolved `2025-10` `DataSuppressed` observations, totaling
  `11,112,528` archived observations) are stored in the import automation GCS
  `historic/` folder and copied automatically into `<version>/historic/genmcf/`
  during each import run. If an extraordinary historical revision ever occurs,
  pass `--start_year=1976` to `download.py` to stage the complete numeric
  history.

## Prerequisites

- Repository virtual environment (`.env`) created from the repository root with
  `./run_tests.sh -r` (installs `requirements_all.txt`, including `curl_cffi`
  declared in `import-automation/executor/requirements.txt`).
- Authenticated `gcloud` credentials with read access to
  `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` when running
  `run_processor.sh` with the default `--existing_statvar_mcf`. (For offline
  local runs, override `EXISTING_STATVAR_MCF=""`.)

## Important Files

| File | Purpose |
|---|---|
| `download.py` | Downloads raw BLS LAUS TSVs into `input_files/raw/` and stages wide place-sharded CSVs into `input_files/staged/`. |
| `run_processor.sh` | Caches `--existing_statvar_mcf` once locally and runs `tools/statvar_importer/stat_var_processor.py` across staged shards in parallel, writing `output_files/` and `counters/`. |
| `bls_laus_pvmap.csv` | StatVar Processor PV map mapping staged columns to the 4 existing numeric StatisticalVariables. |
| `bls_laus_metadata.csv` | Minimal non-default StatVar Processor configuration (`header_rows`, `mapped_rows`, `recon_property`, `output_columns`). |
| `bls_laus_places_override.csv` | Explicit BLS `area_code` -> canonical KG `geoId/*` overrides for 249 `CS*` county subdivisions (10-digit `CensusCountyDivision`), 7 consolidated city-counties, and 1 duplicate skip (`CT1836000000000`). |
| `manifest.json` | Import automation specification (`BLS_LAUS`, monthly schedule `0 16 20 * *`, `node_mcf` wildcard, `source_files`, `resource_limits`). |
| `validation_config.json` | Import validation rules layered over the global defaults (`MAX_DATE_CONSISTENT`, freshness, coverage, numeric bounds). |
| `download_test.py` | Unit tests for `download.py`, overrides, and manifest/config contracts. |
| `test_data/` | Representative raw samples (`sample_la.area`, `sample_la.data.tsv`) and StatVar Processor fixture pair (`bls_laus_input.csv`, `bls_laus_output.csv`, `bls_laus_output.tmcf`). |

## Place Coverage & Area Mapping

`download.py` parses `la.area` and maps the 5 supported LAUS `area_type_code`
types to Data Commons `geoId/*` DCIDs:

| `area_type_code` | Geography | Mapping from 15-char `area_code` |
|---|---|---|
| `A` | US State / DC / PR | `geoId/{area_code[2:4]}` |
| `B` | Metropolitan Statistical Area | `geoId/C{area_code[4:9]}` |
| `F` | County / Equivalent | `geoId/{area_code[2:7]}` |
| `G`, `H` | City / Town | `geoId/{area_code[2:9]}` (with `bls_laus_places_override.csv` mapping 249 `CS*` county subdivisions to 10-digit `CensusCountyDivision` DCIDs, 7 consolidated city-counties to canonical KG `City` DCIDs, and skipping duplicate `CT1836000000000` already covered by `CT1836003000000` / `CN1809700000000`) |

## Mapped StatisticalVariables

All 4 active numeric StatisticalVariables already exist in Data Commons
(`gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`):

| BLS Measure Code | StatisticalVariable DCID |
|---|---|
| `03` | `UnemploymentRate_Person` |
| `04` | `Count_Person_Unemployed` |
| `05` | `Count_Person_Employed` |
| `06` | `Count_Person_InLaborForce` |

- **Seasonal Adjustment (`measurementMethod`)**: `U` ->
  `BLSSeasonallyUnadjusted`, `S` -> `BLSSeasonallyAdjusted`.
- **Observation Period (`observationPeriod`)**: `M01`–`M12` -> `YYYY-MM`
  (`P1M`); `M13` -> `YYYY` (`P1Y`).
- **Suppressed Placeholders**: Raw `"-"` placeholders are filtered out in
  `download.py` so `dc-import genmcf` produces `0` `Sanity_SVObs_Value_NotANumber`
  lint errors while preserving all existing historical `DataSuppressed` records
  in GCS `historic/`.

## Pipeline Architecture & Additional Processing Beyond Schema Mapping

1. **`download.py`** (download and pre-staging before `stat_var_processor`):
   - Downloads all 6 unmodified raw BLS TSV files atomically into
     `input_files/raw/` using a shared `curl_cffi` session
     (`impersonate="chrome124"`, needed because `download.bls.gov` WAF blocks
     standard Python `requests` TLS fingerprints on GCP VMs) with bounded
     exponential-backoff retries, structured URL/status logging, soft-404 and
     header/data-row validation.
   - **Additional processing beyond schema mapping**:
     - Filters observations to `year >= --start_year` (default `2021`, no upper
       cap) and supported area types (`A,B,F,G,H`) and measures (`03,04,05,06`).
     - Resolves `area_code` values to canonical KG `geoId/*` DCIDs using
       `la.area` plus `bls_laus_places_override.csv`.
     - Explicitly filters out raw `"-"` suppressed placeholders (no conversion
       to `0`).
     - Strips trailing `.0` from integer-valued floats (`0.0` -> `0`, `3.0` ->
       `3`) for parity with historical resolved MCF values.
     - Pivots the 4 measures per `(place, date, period, seasonal)` into wide
       rows and partitions places deterministically (`crc32 % 8`) into 8 shards
       under `input_files/staged/bls_laus_shard_*.csv` for parallel processing.
   - Structural/format guards in `download.py` check download integrity and
     in-file key uniqueness; all statistical, coverage, freshness, and bounds
     data validations live in `validation_config.json`.
2. **`run_processor.sh`** (core StatVar transformation):
   - Downloads `--existing_statvar_mcf` once to a temporary directory (when on
     `gs://`) and executes `tools/statvar_importer/stat_var_processor.py` in
     parallel across staged CSV shards using `bls_laus_pvmap.csv` and
     `bls_laus_metadata.csv`.
   - Verifies all per-shard TMCFs share identical schema, consolidates them into
     `output_files/bls_laus.tmcf`, deduplicates any newly emitted StatVar or
     schema MCFs atomically, and writes per-shard counters to `counters/`.
3. **`manifest.json`**: Runs monthly (`0 16 20 * *`, 20th at 16:00 UTC) with
   `import_inputs` referencing `output_files/bls_laus.tmcf`,
   `output_files/*.mcf`, and `output_files/bls_laus_shard_*.csv`.

## Running Locally

Activate the repository `.env` from the repo root, then change into the import
directory (`statvar_imports/us_bls/bls_laus/`):

```bash
source .env/bin/activate
cd statvar_imports/us_bls/bls_laus
python3 download.py
./run_processor.sh
```

To reuse already-downloaded raw files or reprocess a custom year range:

```bash
python3 download.py --skip_download --start_year=2021
```

## Testing & `test_data/`

Run unit tests from the repository root:

```bash
./run_tests.sh -p statvar_imports/us_bls/bls_laus
```

Sample raw BLS files (`test_data/sample_la.area`, `test_data/sample_la.data.tsv`),
staged wide input (`test_data/bls_laus_input.csv`), and expected StatVar
Processor output (`test_data/bls_laus_output.csv`,
`test_data/bls_laus_output.tmcf`) cover all 5 area types (`A,B,F,G,H`), an
overridden `CS*` county subdivision, all 4 numeric StatVars, both seasonal
adjustments, both periods (`P1M`, `P1Y`), integer float normalization, and
filtering of suppressed `"-"` rows.

To verify that `stat_var_processor.py` matches the committed `test_data/`
fixtures (from `statvar_imports/us_bls/bls_laus/`):

```bash
TMP_CHECK="$(mktemp -d)"
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=test_data/bls_laus_input.csv \
  --pv_map=bls_laus_pvmap.csv \
  --config_file=bls_laus_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path="${TMP_CHECK}/bls_laus_output" \
  --output_counters="${TMP_CHECK}/counters.csv"
for ext in .csv .tmcf; do
  diff <(sort "${TMP_CHECK}/bls_laus_output${ext}") \
    <(sort "test_data/bls_laus_output${ext}") && echo "Same: bls_laus_output${ext}"
done
rm -rf "${TMP_CHECK}"
```

## Validation

`validation_config.json` keeps all global defaults enabled — including
`check_lint_error_count` (`0`), `check_empty_import`, `check_missing_refs_count`
(`0`), and `check_deleted_records_percent` (`0.1%`) — and adds:

- `MAX_DATE_CONSISTENT` across all 4 StatVars
- `SQL_VALIDATOR` freshness check within a 3-month publication lag
- `SQL_VALIDATOR` uniform place coverage (`>= 7,000` places) starting at `2021`
- `SQL_VALIDATOR` numeric bounds (`>= 0`, `UnemploymentRate_Person <= 100`)

## Refresh Procedure

- **Routine Monthly Auto-Refresh**: Cloud Composer runs `BLS_LAUS` on the 20th
  of each month at 16:00 UTC (`0 16 20 * *`). Each run downloads fresh raw BLS
  files, stages `2021–present`, processes all 8 shards, runs `dc-import genmcf`
  + BigQuery differ + `validation_config.json`, and automatically copies frozen
  `historic/*.mcf` shards into `<version>/historic/genmcf/`.
- **Annual April Benchmark Revisions**: BLS revises only the trailing 5 calendar
  years each April, which is covered automatically by `--start_year=2021`.
- **Extraordinary Historical Backfill**: If BLS ever revises data prior to 2021,
  run `python3 download.py --start_year=1976`, regenerate the `1976–2020` MCF
  shards in `gs://<bucket>/statvar_imports/us_bls/bls_laus/BLS_LAUS/historic/`,
  and re-run validation.
- **New `la.area` Geographies**: If BLS introduces a new `CS*` county
  subdivision or consolidated city-county whose default `geoId/{area_code[2:9]}`
  does not exist in Data Commons, `check_lint_error_count` (`Existence_MissingReference_observationAbout`)
  will catch it; add the verified canonical KG DCID mapping to
  `bls_laus_places_override.csv` and re-run.
