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
    Google3 manifest (`USEconomicCensus.textproto`) and pre-staged once as
    resolved `table_mcf_nodes_*.mcf` files under
    `gs://datcom-prod-imports/statvar_imports/us_census/economic_census/USEconomicCensus/historic/`
    (mirroring `FBIGovCrime/historic/`) for automatic Cloud Batch `historic/`
    ingestion. Reproducible on demand via `download.py --mode=historical`.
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
  years), normalizes cross-year schemas, and atomically writes deterministic
  year-independent UTF-8 CSV shards (`<division>__<state_fips>.csv`) to
  `input_files/shards/` so multi-year `(place, StatVar)` time series remain
  co-located in a single shard.
- `process.py`: Two-pass parallel StatVar Processor wrapper: stages and
  pre-filters `--existing_statvar_mcf` to PV-map `populationType`s once,
  registers any unmapped 7/8-digit NAICS codes in Pass 1 worker memory so
  `statvar_dcid_generator` produces clean `NAICS<code>` DCIDs without `/`
  fallbacks, balances oversized state shards by `LOCATION_DCID` hash, runs
  `tools/statvar_importer/stat_var_processor.py` concurrently across isolated
  worker directories without per-shard DC API calls (clearing `dc_api_key` so
  `resolve_places` stays `False`), then deduplicates StatVars, verifies no
  malformed `/` StatVar DCIDs were emitted, and runs existing-node filtering
  and provisional schema generation once in Pass 2. Emits 9 deterministic US
  Census Division `.csv`/`.tmcf` shards (`--shard_output_by_division=True`,
  default) plus shared `_stat_vars.mcf`, `_stat_vars_schema.mcf`, and merged
  counters atomically, and fails fast on fatal error/drop counters.
- `us_economic_census_pvmap.csv`: Declarative PV map for all metrics,
  suppression states, `TYPOP`, and `TAXSTAT`.
- `us_economic_census_metadata.csv`: StatVar Processor config (`header_rows=1`,
  `mapped_columns="4,5"`, `word_delimiter=""`).
- `places.txt`: Compact allowlist of 29,574 valid 7-digit US Census place FIPS
  codes for `GEOTYPE=05` filtering.
- `manifest.json`: Cloud Batch auto-refresh specification (`2022+`) with 9
  deterministic US Census Division `import_inputs` shards so `genmcf`, `differ`,
  and `validation` run per division shard.
- `validation_config.json`: Import-specific freshness and key-metric
  completeness rules merged with
  `tools/import_validation/validation_config.json`, plus the
  `check_lint_error_count` override required because `ImportExecutor` runs
  `dc-import genmcf` without `--allow-non-numeric-obs-values` while suppressed
  observations store `dcs:DataSuppressed` in `value`.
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
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=/tmp/econ_census_check/us_economic_census_output \
  --output_counters=/tmp/econ_census_check/counters.csv
for ext in .csv .tmcf; do
  diff <(sort /tmp/econ_census_check/us_economic_census_output$ext) \
       <(sort test_data/us_economic_census_output$ext)
done
```

Verify a generated division shard with `dc-import genmcf` (pass
`--allow-non-numeric-obs-values` to validate `dcs:DataSuppressed` rows with
zero lint errors):

```bash
cd statvar_imports/us_census/economic_census
DC_IMPORT_JAVA_OPTS="-Xmx32g" ../../../import-automation/executor/scripts/run_import_tool.sh \
  genmcf --allow-non-numeric-obs-values -n=8 -o=output/dc_generated \
  output/us_economic_census_div1_new_england.tmcf \
  output/us_economic_census_div1_new_england.csv \
  output/us_economic_census_stat_vars.mcf \
  output/us_economic_census_stat_vars_schema.mcf
```
