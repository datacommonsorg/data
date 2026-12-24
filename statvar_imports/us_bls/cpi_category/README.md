# BLS CPI Category Data Importer

Downloads, preprocesses, and imports U.S. Consumer Price Index (CPI) data by expenditure category from the Bureau of Labor Statistics (BLS).

- **Import Name**: `BLS_CPI_Category`
- **Source**: [BLS CPI Supplemental Files](https://www.bls.gov/cpi/tables/supplemental-files/)
- **Datasets Covered**:
  - **CPI-U** (`cpi-u`, Urban Consumers, unchained): Indexes, MoM, and YoY percent change (2011–present).
  - **CPI-W** (`cpi-w`, Urban Wage Earners & Clerical Workers, unchained): Indexes, MoM, and YoY percent change (2011–present).
  - **C-CPI-U** (`c-cpi-u`, Chained CPI-U): Indexes, MoM, and YoY percent change (Nov 2021–present).
- **Place Type**: Country (`country/USA`)
- **Release Schedule**: Monthly (BLS publishes mid-month around 12:30–13:30 UTC); auto-refresh runs weekly on Thursdays at 18:00 UTC (`0 18 * * 4`).

## Prerequisites & Working Directory

Run all commands from the import directory:

```bash
cd statvar_imports/us_bls/cpi_category
```

Python dependencies (`curl_cffi`, `pandas`, `openpyxl`, `xlrd`, `absl-py`) are installed in the repository virtual environment (`.env`) and in `import-automation/executor/requirements.txt`.

## Processing Pipeline

### 1. Download Raw Source Files

Fetches yearly archive ZIPs (2012–prior year, with per-month `.xlsx` fallback when an archive ZIP is not yet published; fails loudly if any expected historical year has zero files for a category and warns on partial historical years) and individual monthly `.xlsx` workbooks for the current year across all three categories (`cpi-u`, `cpi-w`, `c-cpi-u`):

```bash
python3 cpi_category_download.py --all_months
```

Raw unmodified files are saved under `input_data/{cpi-u,cpi-w,c-cpi-u}/`.

> Note: `statvar_imports/us_bls/us_cpi` also invokes `cpi_category_download.py` without `--all_months` (keeping its legacy January + latest subset behavior unchanged).

### 2. Preprocess Excel Workbooks into Tidy CSVs

`preprocess.py` converts Sheet 0 (U.S. city average) of each raw `.xls`/`.xlsx` workbook into normalized 4-column CSVs (`Category,Metric,observationDate,Value`) under `preprocessed_data/{cpi-u,cpi-w,c-cpi-u}/`:

```bash
python3 preprocess.py
```

**Why preprocessing is required beyond `stat_var_processor`:**
1. **C-CPI-U baseline vs. target headers**: BLS places the target period in Row 4 (`Unadjusted percent change to Nov. 2026 from--`) and the baseline period in Row 5 (`Nov. 2025` / `Oct. 2026`). `preprocess.py` derives `observationDate` from the target month and classifies YoY (12-month span) vs. MoM (1-month span) explicitly.
2. **CPI-U / CPI-W range headers**: Percent-change columns use ranges (`Nov. 2025- Nov. 2026`, dotless `May 2024- May 2025`) alongside `Relative importance <prev_month> <year>` in Column C. Extracting range-end `YYYY-MM` dates eliminates prior-month inheritance bugs and removes hardcoded year tables from all three PVMaps.
3. **Sheet and column filtering**: Reads Sheet 0 only (excluding CPI-U's `Regional` sheet), ignores non-imported `Relative importance` / `One Month` / `Twelve Month` statistical columns and non-numeric placeholders (`–`, `-`), and logs a warning if a recognized index or percent-change group header yields an unparseable or unexpected column.
4. **Chronological deduplication**: Processes workbooks chronologically so later BLS revisions overwrite earlier estimates (`last` semantics), while placeholders never overwrite valid prior values. For `c-cpi-u` (uniform `December 1999=100` unit), dynamic quarterly revision footnote markers such as `(1)` are stripped; for `cpi-u` and `cpi-w`, footnote markers are preserved because they select base-period units in the PVMap (and `preprocess.py` logs a warning for any category label absent from its PVMap, highlighting footnote-only mismatches).

### 3. Run `stat_var_processor.py`

```bash
../../../tools/statvar_importer/stat_var_processor.py \
  --input_data='preprocessed_data/cpi-w/*.csv' \
  --pv_map='cpi_w_pvmap.csv' \
  --config_file='cpi_w_metadata.csv' \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path='output/cpi_w/cpi_w' \
  --output_counters='counters/cpi_w_counters.txt'

../../../tools/statvar_importer/stat_var_processor.py \
  --input_data='preprocessed_data/c-cpi-u/*.csv' \
  --pv_map='c_cpi_u_pvmap.csv' \
  --config_file='c_cpi_u_metadata.csv' \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path='output/c_cpi_u/c_cpi_u' \
  --output_counters='counters/c_cpi_u_counters.txt'

../../../tools/statvar_importer/stat_var_processor.py \
  --input_data='preprocessed_data/cpi-u/*.csv' \
  --pv_map='cpi_u_pvmap.csv' \
  --config_file='cpi_u_metadata.csv' \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path='output/cpi_u/cpi_u' \
  --output_counters='counters/cpi_u_counters.txt'
```

## Important Files

- `manifest.json`: Auto-refresh import specification (`BLS_CPI_Category`).
- `cpi_category_download.py`: Raw BLS Excel/ZIP downloader.
- `preprocess.py`: Excel-to-CSV date/header normalizer.
- `cpi_u_pvmap.csv`, `cpi_w_pvmap.csv`, `c_cpi_u_pvmap.csv`: Schema mappings for each sub-dataset.
- `cpi_u_metadata.csv`, `cpi_w_metadata.csv`, `c_cpi_u_metadata.csv`: `stat_var_processor` configs.
- `provenance.mcf`: Provenance metadata node (`dc/base/BLS_CPI_Category`).
- `validation_config.json`: Deleted-records guard, golden checks, and SQL freshness checks across CPI-U, CPI-W, and C-CPI-U (Index, MoM, YoY).
- `golden_data/`: Golden summary report and observation place fixtures.
- `statvar_test_config.json` & `test_data/`: Hermetic `stat_var_processor` regression fixtures and raw Excel samples.

## Testing

From the repository root (`data/`):

```bash
# Unit tests for downloader and preprocessor
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -p statvar_imports/us_bls/cpi_category

# StatVar processor regression tests (run twice to verify determinism)
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_bls/cpi_category
```

## Refresh & Validation Notes

- Auto-refresh runs automatically on `0 18 * * 4` via Cloud Batch / Airflow.
- `validation_config.json` enforces freshness across CPI-U, CPI-W, and `BLSChained`-only C-CPI-U Index, MoM, and YoY StatVars (requiring `MaxDate` within 2 months of the current date).
- One-time migration note: The initial run after switching to `preprocess.py` re-dates historical YoY and C-CPI-U MoM/YoY observations (~0.69% deleted / ~4.37% modified vs. prior prod, with 0 Index deletions and 0 missing StatVars), which slightly exceeds the standing 0.6% `DELETED_RECORDS_PERCENT` threshold and requires one-time differ review/approval without permanently relaxing the threshold.
