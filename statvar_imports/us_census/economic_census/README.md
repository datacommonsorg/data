# US Economic Census (`USEconomicCensus`)

Automates extraction and transformation of U.S. Census Bureau **Economic Census
Sector 00 Economy-Wide Key Statistics (`EWKS`)** into Data Commons
`StatVarObservation` CSV, TMCF, and StatVar MCF artifacts using the StatVar
Processor.

## Source & Coverage

- **Publisher:** U.S. Census Bureau —
  [Economic Census](https://www.census.gov/programs-surveys/economic-census.html)
- **Download root:**
  `https://www2.census.gov/programs-surveys/economic-census/data/<year>/sector00/`
- **Cadence:** Quinquennial (`P5Y`, reference years ending in `2` and `7`, with
  ~2-year publication lag).
- **Historical vs. Auto-Refresh Split:**
  - **Historical (`2002`–`2017`):** Frozen as the historical layer in the
    Google3 manifest (`USEconomicCensus.textproto`). Reproducible on demand via
    `download.py --mode=historical`.
  - **Auto-Refresh (`2022+`):** Automated in Cloud Batch via `manifest.json`
    (`download.py --mode=auto_refresh --start_year=2022`), automatically
    discovering `2022`, `2027`, `2032`, ... as new quinquennial archives are
    published.
- **Metrics:**
  - `ESTAB` — Establishments (`USCEstablishment`, `count`)
  - `RCPTOT` — Receipts / Revenue / Sales / Shipments (6 sector-specific
    subclasses on `USCEstablishment`, scaled by `1000` to `USDollar`)
  - `PAYANN` (`PAYANT` in 2002) — Annual payroll (`USCEstablishment`,
    `wagesAnnual`, scaled by `1000` to `USDollar`)
  - `EMP` — Paid employees (`USCWorker`, `count`)
  - `FIRM` (`2017+`) — Employer firms (`USCFirm`, `count`)
  - Suppressed observations (`S` / `D` flags) are preserved with
    `statType: dcs:measurementResult` and `value: dcs:DataSuppressed` (without
    `unit`), matching existing production StatVar DCIDs.

## Directory Layout

- `download.py`: Downloads raw Sector 00 `.zip` archives using
  `util/download_util_script.py:download_file()`, preserves raw files unchanged
  under `input_files/raw/<year>/`, applies exact legacy geography/contamination
  filters (`places.txt`), decodes `2007` as `latin-1` (`utf-8` for all other
  years), normalizes cross-year schemas, and atomically writes state/year UTF-8
  CSV shards to `input_files/shards/`.
- `process.py`: Stages remote `--existing_statvar_mcf` once locally, runs
  `tools/statvar_importer/stat_var_processor.py` concurrently across shards,
  merges `.csv`, `.tmcf`, `_stat_vars.mcf`, `_stat_vars_schema.mcf`, and
  counters atomically, and fails fast on fatal error/drop counters.
- `us_economic_census_pvmap.csv`: Declarative PV map for all metrics,
  suppression states, `TYPOP`, and `TAXSTAT`.
- `us_economic_census_metadata.csv`: StatVar Processor config.
- `places.txt`: Compact allowlist of 29,574 valid 7-digit US Census place FIPS
  codes for `GEOTYPE=05` filtering.
- `manifest.json`: Cloud Batch auto-refresh specification (`2022+`).
- `validation_config.json`: Import-specific freshness and completeness rules
  merged with `tools/import_validation/validation_config.json`.
- `download_test.py`, `process_test.py`: Hermetic unit tests.
- `test_data/`: Compact representative sample input and expected SVP outputs.

## Prerequisites & Working Directory

Run setup once from the repository root:

```bash
./run_tests.sh -r
source .env/bin/activate
```

All import commands run from `statvar_imports/us_census/economic_census/`.

## Local Execution

### Auto-Refresh Mode (`2022+`)

```bash
cd statvar_imports/us_census/economic_census
python3 download.py --mode=auto_refresh --start_year=2022
python3 process.py \
  --input_glob="input_files/shards/*.csv" \
  --pv_map=us_economic_census_pvmap.csv \
  --config_file=us_economic_census_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output/us_economic_census \
  --output_counters=counters/us_economic_census_counters.csv
```

### One-Time Historical Mode (`2002`–`2017`)

```bash
cd statvar_imports/us_census/economic_census
python3 download.py --mode=historical --end_year=2017
python3 process.py \
  --input_glob="input_files/shards/*.csv" \
  --pv_map=us_economic_census_pvmap.csv \
  --config_file=us_economic_census_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output/us_economic_census_historical \
  --output_counters=counters/us_economic_census_historical_counters.csv
```

## Testing & Verification

Run unit tests and lint from the repository root:

```bash
./run_tests.sh -p statvar_imports/us_census/economic_census
./run_tests.sh -l
```

Verify `test_data/` fixtures against `stat_var_processor.py`:

```bash
cd statvar_imports/us_census/economic_census
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=test_data/us_economic_census_input.csv \
  --pv_map=us_economic_census_pvmap.csv \
  --config_file=us_economic_census_metadata.csv \
  --output_path=/tmp/econ_census_check/us_economic_census_output \
  --output_counters=/tmp/econ_census_check/counters.csv
for ext in .csv .tmcf; do
  diff <(sort /tmp/econ_census_check/us_economic_census_output$ext) \
       <(sort test_data/us_economic_census_output$ext)
done
```
