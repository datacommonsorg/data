# OECD Regional Demography — Population Density

Imports population density statistics (`Count_Person_PerArea`) for OECD
countries, large regions (TL2), and small regions (TL3) into Data Commons using
the StatVar Processor.

## Source and coverage

- **Source:** OECD Data Explorer — Regional Demography: Population Density
  (`OECD.CFE.EDS`, `DSD_REG_DEMO@DF_DENSITY`, version `2.0`).
- **SDMX API endpoint:**
  `https://sdmx.oecd.org/public/rest/data/OECD.CFE.EDS,DSD_REG_DEMO@DF_DENSITY,2.0/all?dimensionAtObservation=AllDimensions&format=csvfilewithlabels`
- **Import name:** `OECDRegionalDemography_PopulationDensity`
- **StatVar:** `Count_Person_PerArea` (`populationType: Person`,
  `measuredProperty: count`, `statType: measuredValue`,
  `measurementDenominator: area`)
- **Observation properties:** `measurementMethod: OECDRegionalStatistics`,
  `observationPeriod: P1Y`, `unit: PersonPerSquareKilometer`
- **Geographic coverage:** OECD countries (`CTRY`), large regions (`TL2`), and
  small regions (`TL3`) mapped in `oecd_places_pvmap.csv` (`nuts/`,
  `wikidataId/`, `country/`, `geoId/` DCIDs).
- **Temporal coverage:** Annual series starting in `1990` (latest available year
  depends on OECD releases; typically a 3-year publication lag).

## Prerequisites

- Python virtual environment set up from the repository root (`./run_tests.sh -r`).
- `DC_API_KEY` set in the environment for StatVar Processor schema lookup.
- GCS read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` when
  running with `--existing_statvar_mcf` (omit that flag for offline test runs).

## Working directory

Run all download, processing, and test-data commands from this directory:

```bash
cd statvar_imports/oecd/regional_demography/pop_density
```

Run repository test and lint commands from the repository root.

## Download and processing steps

Runtime artifacts are written under
`artifacts/OECDRegionalDemography_PopulationDensity/` (gitignored):

1. **Download raw CSV** (unchanged source file saved under `input_files/`):

   ```bash
   ../../../../.env/bin/python download_data.py \
     --output_dir=artifacts/OECDRegionalDemography_PopulationDensity/input_files
   ```

2. **Process with StatVar Processor**:

   ```bash
   ../../../../.env/bin/python ../../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/OECDRegionalDemography_PopulationDensity/input_files/REGION_DEMOGR_pop_density.csv \
     --pv_map=oecd_pop_density_pvmap.csv,REF_AREA:oecd_places_pvmap.csv \
     --config_file=oecd_pop_density_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/OECDRegionalDemography_PopulationDensity/output/OECD_pop_density_cleaned \
     --output_counters=artifacts/OECDRegionalDemography_PopulationDensity/counters/OECD_pop_density_cleaned_counters.csv
   ```

### Filtering and processing behavior

All filtering is handled inside `stat_var_processor.py` (no custom
pre-processing script):

- Rows with `UNIT_MEASURE=PS` (raw population counts rather than density) are
  skipped via `UNIT_MEASURE:PS,#IgnoreRow,True` in `oecd_pop_density_pvmap.csv`.
- `#Filter` on `OBS_VALUE` keeps only rows where `UNIT_MEASURE == 'PS_KM2'` and
  `MEASURE == 'POP'`.
- `REF_AREA` is mapped through the column-scoped `REF_AREA:oecd_places_pvmap.csv`
  with no fallback mapping, so unmapped OECD region codes lack
  `observationAbout` and are dropped automatically (`dropped-svobs-unresolved-place`).
- `validation_config.json` adds `check_max_date_freshness` (`SQL_VALIDATOR`
  checking `TRY_CAST(MaxDate AS INTEGER) >= year(current_date) - 3`) on top of
  the repository default validation rules.

## Important files

- `manifest.json`: Auto-refresh manifest (`cron_schedule: "0 2 * * 3"`).
- `download_data.py` / `download_data_test.py`: Download entry script and unit
  tests (uses shared `../download.py`).
- `oecd_pop_density_pvmap.csv`: Main PV map (StatVar properties, `#IgnoreRow`,
  `#Filter`, and observation defaults).
- `oecd_places_pvmap.csv`: Column-scoped `REF_AREA` code-to-DCID map.
- `oecd_pop_density_statvar_processor_config.csv`: StatVar Processor config
  (`header_rows`, `mapped_columns`, `output_columns`).
- `validation_config.json`: Import-specific validation rules merged with
  `tools/import_validation/validation_config.json`.
- `test_data/`: Sample input CSV (`OECD_pop_density_cleaned_input.csv`) and
  expected outputs (`OECD_pop_density_cleaned_output.csv`,
  `OECD_pop_density_cleaned_output.tmcf`).

## Testing

From the repository root:

```bash
# Unit tests for this import and its shared downloader
./run_tests.sh -p statvar_imports/oecd/regional_demography

# Lint check
./run_tests.sh -l
```

To verify `test_data/` fixtures from this directory:

```bash
../../../../.env/bin/python ../../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=test_data/OECD_pop_density_cleaned_input.csv \
  --pv_map=oecd_pop_density_pvmap.csv,REF_AREA:oecd_places_pvmap.csv \
  --config_file=oecd_pop_density_statvar_processor_config.csv \
  --output_path=/tmp/oecd_pop_density_check/OECD_pop_density_cleaned_output \
  --output_counters=/tmp/oecd_pop_density_check/counters.csv
```

Compare the generated `.csv` and `.tmcf` against
`test_data/OECD_pop_density_cleaned_output.csv` and
`test_data/OECD_pop_density_cleaned_output.tmcf`.

## Refresh procedure

This import refreshes automatically on Cloud Batch via Airflow every Wednesday
at 02:00 UTC (`0 2 * * 3`). To run a manual dev test from the repository root:

```bash
import-automation/executor/run_import.sh \
  -p datcom-infosys-dev \
  -d executor-$USER \
  -i OECDRegionalDemography_PopulationDensity \
  statvar_imports/oecd/regional_demography/pop_density/manifest.json \
  -batch
```
