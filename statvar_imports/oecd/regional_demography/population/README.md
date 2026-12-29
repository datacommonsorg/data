# OECD Regional Demography — Population

Imports population counts by age group and sex (`Count_Person*`, 72 mapped
StatVars across 24 age groups × 3 sex categories, 66 active in current OECD
data) for OECD countries, large regions (TL2), and small regions (TL3) into
Data Commons using the StatVar Processor.

## Source and coverage

- **Source:** OECD Data Explorer — Regional Demography: Population by 5-year age
  groups (`OECD.CFE.EDS`, `DSD_REG_DEMO@DF_POP_5Y`, unversioned latest release).
- **SDMX API endpoint:**
  `https://sdmx.oecd.org/public/rest/data/OECD.CFE.EDS,DSD_REG_DEMO@DF_POP_5Y/all?dimensionAtObservation=AllDimensions&format=csvfilewithlabels`
- **Import name:** `OECDRegionalDemography_Population`
- **StatVars:** `Count_Person` and 71 age/sex disaggregations
  (`populationType: Person`, `measuredProperty: count`,
  `statType: measuredValue`; `gender` in `{omitted, Male, Female}`; 24 `age`
  groups covering total, `[- 4 Years]`, 5-year bands `[5 9 Years]` through
  `[75 79 Years]`, `[80 - Years]`, `[- 14 Years]`, `[15 64 Years]`,
  `[65 - Years]`, `[20 64 Years]`, `[25 54 Years]`, and `[55 64 Years]`).
- **Observation properties:** `measurementMethod: OECDRegionalStatistics`,
  `observationPeriod: P1Y`.
- **Geographic coverage:** OECD countries (`CTRY`), large regions (`TL2`), and
  small regions (`TL3`) mapped in `../oecd_places_pvmap.csv` (`nuts/`,
  `wikidataId/`, `country/`, `geoId/` DCIDs; 2,639 mapped codes).
- **Temporal coverage:** Annual series starting in `1990` (latest available year
  tracks the latest OECD `DSD_REG_DEMO@DF_POP_5Y` release, e.g. `1990`–`2025`
  for standard cohorts and up to `2026` for the three broad working-age
  cohorts).

## Prerequisites

- Python virtual environment set up from the repository root (`./run_tests.sh -r`).
- `DC_API_KEY` set in the environment for StatVar Processor schema lookup.
- GCS read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` when
  running with `--existing_statvar_mcf` (hermetic `statvar_test_config.json`
  tests run offline without GCS or API access).

## Working directory

Run download and processing commands from this directory:

```bash
cd statvar_imports/oecd/regional_demography/population
```

Run repository test and lint commands from the repository root.

## Download and processing steps

Runtime artifacts are written under
`artifacts/OECDRegionalDemography_Population/` (gitignored):

1. **Download raw CSV** (unchanged ~2.24 GB source file saved under
   `input_files/`):

   ```bash
   ../../../../.env/bin/python download_data.py \
     --output_dir=artifacts/OECDRegionalDemography_Population/input_files
   ```

2. **Process with StatVar Processor (sharded by `REF_AREA`):**

   ```bash
   PATH="$(cd ../../../.. && pwd)/.env/bin:$PATH" bash run_stat_var_processor.sh
   ```

   Because the raw CSV has ~8.40M rows (~4.41M kept observations),
   `run_stat_var_processor.sh` caches `stat_vars.mcf` once, partitions the input
   by `REF_AREA` using `util/file_sharder.py` (`--records_per_shard=1400000`, 6
   shards), executes 6 parallel `stat_var_processor.py` workers (fits the
   default `n2-standard-8` Cloud Batch machine: ~55 min wall time, ~1.76 GB peak
   RSS per worker), merges the shard CSV/TMCF/MCF outputs into
   `artifacts/OECDRegionalDemography_Population/output/OECD_population_cleaned.{csv,tmcf}`,
   and removes intermediate shard directories while retaining raw inputs,
   merged outputs, counters, and per-shard logs.

### Filtering and processing behavior

All filtering and schema mapping is handled inside `stat_var_processor.py` (no
custom pre-processing script):

- `REF_AREA,observationAbout,dcid:UNMAPPED` in `oecd_population_pvmap.csv`
  provides a default sentinel for unmapped OECD `REF_AREA` rows (overridden by
  the shared column-scoped `REF_AREA:../oecd_places_pvmap.csv` for mapped
  places), so unmapped regions are dropped cleanly by `#Filter` without
  place-resolver warnings or API calls.
- Non-count `UNIT_MEASURE` rows (`PT_POP`, `PT_POP_Y20T64`, `PT_POP_Y15T64`,
  `PS_KM2`) and unmapped `AGE=Y15T24` rows are skipped via `#IgnoreRow,True`.
- `#Filter` on `OBS_VALUE` allows only rows with `observationAbout != 'dcid:UNMAPPED'`,
  `UnitMeasure == 'PS'`, `AgeMapped == 'Yes'`, and `SexMapped == 'Yes'`,
  preventing unmapped regions or future unknown OECD `AGE`/`SEX` codes from
  emitting invalid observations or colliding with `Count_Person`.
- `oecd_population_statvar_processor_config.csv` sets `header_rows,1`,
  `input_columns,23` (ignores trailing unused columns 24–32),
  `mapped_columns,"9,15,17,19"`, deterministic `output_columns`,
  `output_precision_digits,15` (preserves up to 12-decimal population
  estimates), and `recon_property` restricted to DCID-valued properties so
  numeric observation values are not queried against the Data Commons API.
- `validation_config.json` enforces two `SQL_VALIDATOR` freshness rules
  (`MaxDate >= 2025` for broad working-age cohorts and `MaxDate >= 2025` for
  standard demographic cohorts) on top of repository default validation rules.

## Important files

- `manifest.json`: Auto-refresh manifest (`cron_schedule: "0 3 * * 4"`), listing
  both generated MCFs (`output/*.mcf`) and `provenance.mcf` in `node_mcf`.
- `provenance.mcf`: Provenance metadata node (`dc/base/OECDRegionalDemography_Population`).
- `download_data.py` / `download_data_test.py`: Download entry script (uses
  shared `util/download_util.py` and `util/log_util.py` structured logging,
  validates non-empty CSV output against HTML/XML soft-404s and expected SDMX
  header column positions) and unit tests.
- `run_stat_var_processor.sh`: Sharded StatVar Processor runner (verifies CSV
  header column positions, splits by `REF_AREA`, runs 6 workers, and stages
  merged CSV/TMCF/MCF outputs atomically before publishing).
- `oecd_population_pvmap.csv`: Main PV map (StatVar properties, `#IgnoreRow`,
  `#Filter`, and observation properties).
- `../oecd_places_pvmap.csv`: Shared column-scoped `REF_AREA` code-to-DCID map
  (2,639 places, shared across `oecd/regional_demography/` imports).
- `oecd_population_statvar_processor_config.csv`: StatVar Processor config.
- `validation_config.json`: Import-specific validation rules merged with
  `tools/import_validation/validation_config.json`.
- `statvar_test_config.json`: Hermetic StatVar Processor regression test config
  (run by `statvar_imports/statvar_imports_test.py`).
- `test_data/`: 75-row sample input (`OECD_population_cleaned_input.csv`,
  covering all 66 active StatVars, all 4 place namespaces, all 3 territorial
  levels, high-precision decimals, 5 `#IgnoreRow` negative cases, and 4
  unmapped `REF_AREA` / unknown `UNIT_MEASURE`/`AGE`/`SEX` rows exercising
  `#Filter`), local existing StatVar
  definitions (`existing_stat_vars.mcf`), and expected outputs
  (`OECD_population_cleaned_output.csv`, `OECD_population_cleaned_output.tmcf`).

## Testing

From the repository root:

```bash
# Unit tests for this import
./run_tests.sh -p statvar_imports/oecd/regional_demography/population

# StatVar Processor regression test for this import
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/oecd/regional_demography/population

# Lint check
./run_tests.sh -l
```

## Refresh procedure

This import refreshes automatically on Cloud Batch via Airflow every Thursday at
03:00 UTC (`0 3 * * 4`). To run a manual dev test from the repository root:

```bash
import-automation/executor/run_import.sh \
  -p datcom-infosys-dev \
  -d executor-$USER \
  -i OECDRegionalDemography_Population \
  statvar_imports/oecd/regional_demography/population/manifest.json \
  -batch
```
