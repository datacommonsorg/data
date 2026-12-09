# CDCWonder_NNDSS_Infectious_Weekly

## Overview
Notifiable Infectious Diseases Data: Weekly tables from CDC WONDER which has the incident counts of different infectious diseases per Previous 52 week that are reported by the 50 states, New York City, the District of Columbia, and the U.S. territories.

## Data Source
**Source URL:**
`https://data.cdc.gov/api/v3/views/x9gk-5huc/export.csv`

## How To Download Input Data
To download and preprocess the data, run `preprocess.py`. It downloads the raw CDC SODA3 export unchanged to `input_files/export.csv`, validates that the response is a non-empty CSV, computes the MMWR week start date into an `observationDate` column (derived from `Current MMWR Year` and `MMWR WEEK`), and atomically writes the transformed input to `input_files/NNDSS_Weekly_Data.csv`.

statvars: Infectious Diseases

## Download the data:
From the `statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly` directory, run:
```bash
python3 preprocess.py
```

## Testing
From the `data` repository root, run the unit tests:
```bash
./run_tests.sh -p statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly
```

## Processing Instructions
To process data and generate statistical variables, use the following command from the `data` directory:

**For Test Data Run**
```bash
python3 tools/statvar_importer/stat_var_processor.py \
  --input_data=statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly/testdata/NNDSS_Weekly_Data.csv \
  --pv_map=statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly/nndss_weekly_pvmap.csv \
  --config_file=statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly/nndss_weekly_metadata.csv \
  --output_path=statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly/testdata/nndss_weekly_output
```

**For Main data run**
```bash
python3 tools/statvar_importer/stat_var_processor.py \
  --input_data=statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly/input_files/NNDSS_Weekly_Data.csv \
  --pv_map=statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly/nndss_weekly_pvmap.csv \
  --config_file=statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly/nndss_weekly_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=statvar_imports/cdc/CDCWonder_NNDSS_Infectious_Weekly/output/nndss_weekly_output
```
