# OECD Regional Demography — Deaths

Imports annual death counts by 5-year age group and sex (`Count_Death*`, 63
StatVars across 21 age groups × 3 sex categories) for OECD countries (`CTRY`),
large regions (`TL2`), and small regions (`TL3`) into Data Commons using the
StatVar Processor.

## Source and coverage

- **Source:** OECD Data Explorer — Regional Demography: Deaths by 5-year age
  groups (`OECD.CFE.EDS`, `DSD_REG_DEMO@DF_DEATH_5Y`, unversioned latest
  release).
- **SDMX API endpoint:**
  `https://sdmx.oecd.org/public/rest/data/OECD.CFE.EDS,DSD_REG_DEMO@DF_DEATH_5Y/all?dimensionAtObservation=AllDimensions&format=csvfilewithlabels`
- **Import name:** `OECDRegionalDemography_Deaths`
- **StatVars:** `Count_Death` and 62 age/sex disaggregations
  (`populationType: MortalityEvent`, `measuredProperty: count`,
  `statType: measuredValue`; `gender` in `{omitted, Male, Female}`; 21 `age`
  groups covering total, `[- 4 Years]`, 5-year bands `[5 9 Years]` through
  `[75 79 Years]`, `[80 - Years]`, `[- 14 Years]`, `[15 64 Years]`, and
  `[65 - Years]`). All 63 StatVars reuse existing schema DCIDs via
  `--existing_statvar_mcf`.
- **Observation properties:** `measurementMethod: OECDRegionalStatistics`,
  `observationPeriod: P1Y`.
- **Geographic coverage:** OECD countries (`CTRY`), large regions (`TL2`), and
  small regions (`TL3`) mapped in `../oecd_places_pvmap.csv` (`nuts/`,
  `wikidataId/`, `country/`, `geoId/` DCIDs; 2,697 mapped codes).
- **Temporal coverage:** Annual series starting in `1990` (latest available year
  tracks the latest OECD `DSD_REG_DEMO@DF_DEATH_5Y` release, e.g. `1990`–`2025`
  across all 63 StatVars).

## Prerequisites

- Python virtual environment set up from the repository root (`./run_tests.sh -r`).
- `DC_API_KEY` set in the environment for StatVar Processor schema lookup.
- GCS read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` when
  running with `--existing_statvar_mcf` (hermetic `statvar_test_config.json`
  tests run offline without GCS or API access).

## Working directory

Run download and processing commands from this directory:

```bash
cd statvar_imports/oecd/regional_demography/deaths
```

Run repository test and lint commands from the repository root.

## Download and processing steps

Runtime artifacts are written under
`artifacts/OECDRegionalDemography_Deaths/` (gitignored):

1. **Download raw CSV** (unchanged ~1.17 GB source file saved under
   `input_files/`):

   ```bash
   ../../../../.env/bin/python download_data.py \
     --output_dir=artifacts/OECDRegionalDemography_Deaths/input_files
   ```

2. **Process with StatVar Processor (sharded by `REF_AREA`):**

   ```bash
   PATH="$(cd ../../../.. && pwd)/.env/bin:$PATH" bash run_stat_var_processor.sh
   ```

   Because the raw CSV has ~4.53M rows (~3.21M kept observations),
   `run_stat_var_processor.sh` caches `stat_vars.mcf` once, partitions the input
   by `REF_AREA` using `util/file_sharder.py` (`--records_per_shard=1150000`, 5
   shards), executes 5 parallel `stat_var_processor.py` workers (overrideable
   via `SVP_WORKERS`; fits the default `n2-standard-8` Cloud Batch machine: ~42
   min single-wave wall time including sharding, ~1.64 GiB peak RSS per worker),
   merges the shard CSV/TMCF/MCF outputs atomically into
   `artifacts/OECDRegionalDemography_Deaths/output/OECD_deaths_cleaned.{csv,tmcf}`,
   and removes intermediate shard directories while retaining raw inputs,
   merged outputs, counters, and per-shard logs on local disk (only the raw
   CSV, `counters/*.csv`, PV maps, and processor config are uploaded to GCS
   `source_files/`; on Cloud Batch, per-shard logs stay container-local and the
   last 100 lines print to stderr on failure).

### Filtering and processing behavior

All filtering and schema mapping is handled inside `stat_var_processor.py` (no
custom pre-processing script):

- `REF_AREA,observationAbout,dcid:UNMAPPED` in `oecd_deaths_pvmap.csv` provides
  a default sentinel for unmapped OECD `REF_AREA` rows (overridden by the shared
  column-scoped `REF_AREA:../oecd_places_pvmap.csv` for mapped places), so
  unmapped regions are dropped cleanly by `#Filter` without place-resolver
  warnings or API calls.
- Mortality-rate rows (`UNIT_MEASURE=10P3HB`, covering both `MORT` crude rates
  and `MORT_STANDARD_RATIO` age-adjusted rates) are skipped early via
  `UNIT_MEASURE:10P3HB,#IgnoreRow,True`.
- `#Filter` on `OBS_VALUE` keeps only rows where
  `observationAbout != 'dcid:UNMAPPED'`, `UnitMeasure == 'DT'`,
  `MeasureCode == 'MORT'`, `AgeMapped == 'Yes'`, and `SexMapped == 'Yes'`,
  preventing unmapped regions or future unknown OECD `MEASURE`/`UNIT_MEASURE`/
  `AGE`/`SEX` codes from emitting invalid observations or colliding with
  `Count_Death`.
- All three territorial levels (`CTRY`, `TL2`, `TL3`) present in the OECD
  dataset are preserved, matching production baseline output.
- `oecd_deaths_statvar_processor_config.csv` sets `header_rows,1`,
  `input_columns,23` (ignores trailing unused columns 24–32),
  `mapped_columns,"9,13,15,17,19"`, deterministic `output_columns`, and
  `recon_property` restricted to DCID-valued properties so numeric observation
  values are not queried against the Data Commons API.
- `validation_config.json` adds `check_max_date_freshness` (`SQL_VALIDATOR`
  checking `TRY_CAST(MaxDate AS INTEGER) IS NOT NULL AND TRY_CAST(MaxDate AS INTEGER) >= year(current_date) - 3`)
  on top of the repository default validation rules.

## Important files

- `manifest.json`: Auto-refresh manifest (`cron_schedule: "30 2 * * 4"`), listing
  both generated MCFs (`output/*.mcf`) and `provenance.mcf` in `node_mcf`.
- `provenance.mcf`: Provenance metadata node
  (`dc/base/OECDRegionalDemography_Deaths`).
- `download_data.py` / `download_data_test.py`: Download entry script (uses
  shared `util/download_util.py` and `util/log_util.py` structured logging,
  downloads to a staging file before validating non-empty data rows, HTML/XML
  soft-404s, and expected SDMX header column positions, then atomically moves
  into place) and unit tests.
- `run_stat_var_processor.sh`: Sharded StatVar Processor runner (verifies the
  input CSV via `download_data.validate_downloaded_csv`, splits by `REF_AREA`,
  runs 5 parallel workers, and stages merged CSV/TMCF/MCF outputs atomically
  before publishing).
- `oecd_deaths_pvmap.csv`: Main PV map (StatVar properties, `#IgnoreRow`,
  `#Filter`, and observation properties).
- `../oecd_places_pvmap.csv`: Shared column-scoped `REF_AREA` code-to-DCID map
  (2,697 places, shared across `oecd/regional_demography/` imports).
- `oecd_deaths_statvar_processor_config.csv`: StatVar Processor config.
- `validation_config.json`: Import-specific validation rules merged with
  `tools/import_validation/validation_config.json`.
- `statvar_test_config.json`: Hermetic StatVar Processor regression test config
  (run by `statvar_imports/statvar_imports_test.py`).
- `test_data/`: 71-row sample input (`OECD_deaths_cleaned_input.csv`, covering
  all 63 StatVars, all 4 place namespaces, all 3 territorial levels, negative
  observation value preservation, 2 `#IgnoreRow` `10P3HB` cases, and 6 `#Filter`
  negative cases for `EU28`, unmapped `REF_AREA`, and unknown
  `UNIT_MEASURE`/`MEASURE`/`AGE`/`SEX`), local existing StatVar definitions
  (`existing_stat_vars.mcf`), and expected outputs
  (`OECD_deaths_cleaned_output.csv`, `OECD_deaths_cleaned_output.tmcf`).

## Testing

From the repository root:

```bash
# Unit tests for this import
./run_tests.sh -p statvar_imports/oecd/regional_demography/deaths

# StatVar Processor regression test for this import
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/oecd/regional_demography/deaths

# Lint check
./run_tests.sh -l
```

## Refresh procedure

This import refreshes automatically on Cloud Batch via Airflow every Thursday at
02:30 UTC (`30 2 * * 4`). To run a manual dev test from the repository root:

```bash
import-automation/executor/run_import.sh \
  -p datcom-infosys-dev \
  -d executor-$USER \
  -i OECDRegionalDemography_Deaths \
  statvar_imports/oecd/regional_demography/deaths/manifest.json \
  -batch
```
