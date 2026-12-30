# OECD Regional Demography — Life Expectancy

Imports life expectancy at birth statistics by sex (`LifeExpectancy_Person`,
`LifeExpectancy_Person_Female`, `LifeExpectancy_Person_Male`) for OECD
countries, large regions (TL2), and small regions (TL3) into Data Commons using
the StatVar Processor.

## Source and coverage

- **Source:** OECD Data Explorer — Regional Demography: Life Expectancy
  (`OECD.CFE.EDS`, `DSD_REG_DEMO@DF_LIFE_EXP`, unversioned latest release).
- **SDMX API endpoint:**
  `https://sdmx.oecd.org/public/rest/data/OECD.CFE.EDS,DSD_REG_DEMO@DF_LIFE_EXP/all?dimensionAtObservation=AllDimensions&format=csvfilewithlabels`
- **Import name:** `OECDRegionalDemography_LifeExpectancy`
- **StatVars:** `LifeExpectancy_Person`, `LifeExpectancy_Person_Female`, and
  `LifeExpectancy_Person_Male` (`populationType: Person`,
  `measuredProperty: lifeExpectancy`, `statType: measuredValue`, `gender` in
  `{omitted, Female, Male}`).
- **Observation properties:** `measurementMethod: OECDRegionalStatistics`,
  `observationPeriod: P1Y`, `unit: Year`.
- **Geographic coverage:** OECD countries (`CTRY`), large regions (`TL2`), and
  small regions (`TL3`) mapped in `../oecd_places_pvmap.csv` (`nuts/`,
  `wikidataId/`, `country/`, `geoId/` DCIDs; 2,697 mapped codes).
- **Temporal coverage:** Annual series starting in `1990` (latest available year
  tracks the latest OECD `DSD_REG_DEMO@DF_LIFE_EXP` release, e.g. `1990`–`2025`).

## Prerequisites

- Python virtual environment set up from the repository root (`./run_tests.sh -r`).
- `DC_API_KEY` set in the environment for StatVar Processor schema lookup.
- GCS read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` when
  running with `--existing_statvar_mcf` (hermetic `statvar_test_config.json`
  tests run offline without GCS or API access).

## Working directory

Run download and processing commands from this directory:

```bash
cd statvar_imports/oecd/regional_demography/life_expectancy
```

Run repository test and lint commands from the repository root.

## Download and processing steps

Runtime artifacts are written under
`artifacts/OECDRegionalDemography_LifeExpectancy/` (gitignored):

1. **Download raw CSV** (unchanged ~32 MiB source file saved under
   `input_files/`):

   ```bash
   ../../../../.env/bin/python download_data.py \
     --output_dir=artifacts/OECDRegionalDemography_LifeExpectancy/input_files
   ```

2. **Process with StatVar Processor**:

   ```bash
   ../../../../.env/bin/python ../../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/OECDRegionalDemography_LifeExpectancy/input_files/REGION_DEMOGR_life_expectancy.csv \
     --pv_map=oecd_life_expectancy_pvmap.csv,REF_AREA:../oecd_places_pvmap.csv \
     --config_file=oecd_life_expectancy_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/OECDRegionalDemography_LifeExpectancy/output/OECD_life_expectancy_cleaned \
     --output_counters=artifacts/OECDRegionalDemography_LifeExpectancy/counters/OECD_life_expectancy_cleaned_counters.csv
   ```

### Filtering and processing behavior

All filtering and schema mapping is handled inside `stat_var_processor.py` (no
custom pre-processing script):

- `REF_AREA,observationAbout,dcid:UNMAPPED` in `oecd_life_expectancy_pvmap.csv`
  provides a default sentinel for unmapped OECD `REF_AREA` rows (overridden by
  the shared column-scoped `REF_AREA:../oecd_places_pvmap.csv` for mapped
  places), so unmapped regions are dropped cleanly by `#Filter` without
  place-resolver warnings or API calls.
- Legacy sex-difference measures (`INF_SEXDIF`, `LIFE_SEXDIF`) are explicitly
  skipped via `#IgnoreRow,True`.
- `#Filter` on `OBS_VALUE` allows only rows with `observationAbout != 'dcid:UNMAPPED'`,
  `FreqMapped == 'Yes'` (`FREQ == 'A'`), `MeasureMapped == 'Yes'`
  (`MEASURE == 'LFEXP'`), `AgeMapped == 'Yes'` (`AGE == 'Y0'`),
  `SexMapped == 'Yes'` (`SEX` in `_T`, `F`, `M`), `UnitMeasureMapped == 'Yes'`
  (`UNIT_MEASURE == 'Y'`), `UnitMultMapped == 'Yes'` (`UNIT_MULT == '0'`), and
  `not (observationAbout == 'nuts/LV00A' and float(value) > 120)`. Guarding
  `FREQ`, `AGE`, `UNIT_MEASURE`, and `UNIT_MULT` prevents future unversioned
  OECD releases from silently emitting non-annual, non-birth-age, or scaled
  series under at-birth `LifeExpectancy_Person*` StatVars. The targeted
  `nuts/LV00A` (Riga, Latvia) check excludes 39 corrupted upstream rows in
  `DSD_REG_DEMO@DF_LIFE_EXP(2.4)` (2011–2023) whose values are roughly doubled
  (`139.3`–`161.7` years vs. Latvia's `75.5`) while allowing valid Riga rows to
  pass automatically if OECD corrects the upstream series.
- `oecd_life_expectancy_statvar_processor_config.csv` sets `header_rows,1`,
  `input_min_columns_per_row,29` (drops truncated rows missing `UNIT_MULT` so
  `#Filter` cannot fail open on `NameError`), `input_columns,29` (reads through
  `UNIT_MULT` and skips trailing unused columns 30–32),
  `mapped_columns,"5,9,13,15,17,19,29"`, deterministic `output_columns`,
  `output_precision_digits,15` (preserves up to 14-decimal life expectancy
  values), and `recon_property` restricted to DCID-valued properties so numeric
  observation values are not queried against the Data Commons API.
- `validation_config.json` adds three import-specific rules on top of the
  repository default validation rules: `check_max_date_freshness`
  (`SQL_VALIDATOR` requiring `TRY_CAST(MaxDate AS INTEGER) IS NOT NULL AND
  TRY_CAST(MaxDate AS INTEGER) >= year(current_date) - 3`), `check_min_value`
  (`MIN_VALUE_CHECK`, `minimum: 0`), and `check_max_value` (`MAX_VALUE_CHECK`,
  `maximum: 120`).

## Important files

- `manifest.json`: Auto-refresh manifest (`cron_schedule: "0 3 * * 0"`), listing
  both generated MCFs (`output/*.mcf`) and `provenance.mcf` in `node_mcf`.
- `provenance.mcf`: Provenance metadata node
  (`dc/base/OECDRegionalDemography_LifeExpectancy`).
- `download_data.py` / `download_data_test.py`: Download entry script (uses
  shared `util/download_util.py` and `util/log_util.py` structured logging,
  writes to a temporary file and atomically promotes via `os.replace` only
  after validating non-empty CSV content, at least one data row, non-HTML/XML
  payload, valid CSV header parsing, and expected SDMX header column positions)
  and unit tests.
- `oecd_life_expectancy_pvmap.csv`: Main PV map (StatVar properties,
  `#IgnoreRow`, `#Filter`, and observation properties).
- `../oecd_places_pvmap.csv`: Shared column-scoped `REF_AREA` code-to-DCID map
  (2,697 places, shared across `oecd/regional_demography/` imports).
- `oecd_life_expectancy_statvar_processor_config.csv`: StatVar Processor config.
- `validation_config.json`: Import-specific validation rules merged with
  `tools/import_validation/validation_config.json`.
- `statvar_test_config.json`: Hermetic StatVar Processor regression test config
  (run by `statvar_imports/statvar_imports_test.py`).
- `test_data/`: Compact sample input (`OECD_life_expectancy_cleaned_input.csv`,
  covering all 3 StatVars, all 4 place namespaces, all 3 territorial levels,
  high-precision decimals, `#IgnoreRow` negative cases, valid and corrupted
  `LV00A` cases, and unmapped `REF_AREA` / non-matching
  `FREQ`/`MEASURE`/`AGE`/`SEX`/`UNIT_MEASURE`/`UNIT_MULT` rows exercising
  `#Filter`), local existing StatVar definitions (`existing_stat_vars.mcf`), and
  expected outputs (`OECD_life_expectancy_cleaned_output.csv`,
  `OECD_life_expectancy_cleaned_output.tmcf`).

## Testing

From the repository root:

```bash
# Unit tests for this import
./run_tests.sh -p statvar_imports/oecd/regional_demography/life_expectancy

# StatVar Processor regression test for this import
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/oecd/regional_demography/life_expectancy

# Lint check
./run_tests.sh -l
```

## Refresh procedure

This import refreshes automatically on Cloud Batch via Airflow every Sunday at
03:00 UTC (`0 3 * * 0`). To run a manual dev test from the repository root:

```bash
import-automation/executor/run_import.sh \
  -p datcom-infosys-dev \
  -d executor-$USER \
  -i OECDRegionalDemography_LifeExpectancy \
  statvar_imports/oecd/regional_demography/life_expectancy/manifest.json \
  -batch
```
