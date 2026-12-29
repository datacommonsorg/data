# BLS Job Openings and Labor Turnover Survey (JOLTS)

## Source

- **Provider:** U.S. Bureau of Labor Statistics (BLS)
- **Dataset page:** https://www.bls.gov/jlt/
- **Download base URL:** https://download.bls.gov/pub/time.series/jt/
- **Files downloaded:**
  - `jt.series` -> `jolts_input_jt_series.csv` (series metadata retained in `input_files/` for raw-source provenance)
  - `jt.data.2.JobOpenings` -> `jolts_input_jt_job_openings.csv`
  - `jt.data.3.Hires` -> `jolts_input_jt_job_hires.csv`
  - `jt.data.4.TotalSeparations` -> `jolts_input_jt_total_separations.csv`
  - `jt.data.5.Quits` -> `jolts_input_jt_total_quits.csv`
  - `jt.data.6.LayoffsDischarges` -> `jolts_input_jt_total_layoffs.csv`
  - `jt.data.7.OtherSeparations` -> `jolts_input_jt_total_other_separations.csv`

## Dataset coverage

- **Place:** United States (`country/USA`)
- **Date range:** Monthly from `2000-12` onward (`observationPeriod: P1M`)
- **Statistical variables:** 336 StatVars covering 6 measures (`JobOpenings`, `Hires`, `TotalSeparations`, `Quits`, `LayoffsDischarges`, `OtherSeparations`) × 28 NAICS/JOLTS industry groupings × 2 seasonal adjustments (`Adjusted`, `Unadjusted`).

## Prerequisites

- Python virtual environment `.env` created from the repository root (`./run_tests.sh -r`).
- `DC_API_KEY` set in the environment for StatVar Processor existence checks and Data Commons import validation.
- Network access to `download.bls.gov` and `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`.

## Working directory

All commands in `manifest.json` run with `statvar_imports/us_bls/jolts/` as the working directory.

## Download and processing

1. **Download (`download.py`):** Fetches the 7 raw tab-separated files from `download.bls.gov` unchanged into `artifacts/BLS_JOLTS/input_files/` using `util/download_util.py` with `User-Agent: support@datacommons.org` (required by BLS, which returns HTTP 403 without a User-Agent header).
2. **StatVar Processor (`stat_var_processor.py`):** Processes the 6 `jolts_input_jt_*_*.csv` data files directly (`input_delimiter: tab`, `header_rows: 1`, `mapped_columns: 1,2,3,5`) with `bls_jolts_pvmap.csv`, `bls_jolts_statvar_processor_config.csv`, and `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` (no pre-processing script):
   - Parses `series_id` with `#Regex` to extract `Seasonal`, `Industry`, `State`, `Area`, `SizeClass`, `DataElement`, and `RateLevel`.
   - Filters with `#Filter` on `value` to keep only national (`State == '00'`), all-size-class (`SizeClass == '00'`), level (`RateLevel == 'L'`) series, dropping state, Census region (`MW`/`NE`/`SO`/`WE`), size-class, and rate series.
   - Drops annual-average (`period:M13`) and preliminary (`footnote_codes:P`) rows with `#IgnoreRow,True`.
   - Formats `observationDate` as `YYYY-MM` from `year` and `period` via `#Eval`.
   - Sets constant `observationAbout: country/USA` and `observationPeriod: P1M` via `DEFAULT_PV`.
   - Maps all 336 national level `series_id` values to their schema properties and reuses existing canonical `dc/base/Schema` StatVar DCIDs from `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`.
3. **Validation (`validation_config.json`):** Enforces `GOLDENS_CHECK` against `golden_data/golden_summary_report.csv` and `SQL_VALIDATOR` (`check_max_date_freshness`) verifying every StatVar's `MaxDate` is within 6 months of the current date, in addition to the default repository rules.

## Important files

- `manifest.json` — import automation specification (`BLS_JOLTS`)
- `download.py` / `download_test.py` — BLS JOLTS raw TSV downloader and unit tests
- `bls_jolts_pvmap.csv` — PV map for `series_id` parsing, filtering, dates, and all 336 StatVars
- `bls_jolts_statvar_processor_config.csv` — StatVar Processor configuration
- `validation_config.json` and `golden_data/golden_summary_report.csv` — import validation rules and golden summary report
- `statvar_test_config.json` and `test_data/` — StatVar Processor regression test config and sample fixtures

## Testing

From the repository root:

```bash
# Downloader unit tests
./run_tests.sh -p statvar_imports/us_bls/jolts

# StatVar Processor regression test
.env/bin/python statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_bls/jolts

# Lint check
./run_tests.sh -l
```

## Refresh procedure

`BLS_JOLTS` refreshes automatically on its `cron_schedule` (`30 02 * * 5`, weekly on Fridays at 02:30 UTC). For an ad-hoc local run from `statvar_imports/us_bls/jolts/`:

```bash
../../../.env/bin/python download.py --output_folder=artifacts/BLS_JOLTS/input_files
../../../.env/bin/python ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data='artifacts/BLS_JOLTS/input_files/jolts_input_jt_*_*.csv' \
  --pv_map=bls_jolts_pvmap.csv \
  --config_file=bls_jolts_statvar_processor_config.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=artifacts/BLS_JOLTS/output/BLSJolts_StatisticalVariables \
  --output_counters=artifacts/BLS_JOLTS/counters/BLSJolts_StatisticalVariables_counters.csv
```
