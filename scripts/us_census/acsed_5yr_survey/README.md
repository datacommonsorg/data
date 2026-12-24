# ACSED5YrSurvey — NCES EDGE ACS-ED 5-Year School District Tabulations

Automated Data Commons import for the **NCES Education Demographic and Geographic Estimates (EDGE) American Community Survey – Education Tabulation (ACS-ED) 5-Year** school district demographic, economic, and housing profiles.

## Source & Dataset Coverage

- **Source**: [NCES EDGE American Community Survey – Education Tabulation (ACS-ED)](https://nces.ed.gov/programs/edge/Demographic/ACS)
- **API Endpoints**:
  - Release discovery: `POST https://nces.ed.gov/programs/edge/TableViewer/DatasetDropdown` (`{"sListType": "tables"}`)
  - Full-US school district table export: `POST https://nces.ed.gov/programs/edge/TableViewer/TableExportToCSV`
- **Tables**:
  - `CDP02` (pop `105`): Public school children — household type, disability status, language spoken at home.
  - `CDP03` (pop `105`): Public school children — median household/family income, SNAP/food stamps, health insurance coverage, family poverty percentage.
  - `CDP04` (pop `105`): Public school children — housing tenure (owner-occupied, renter-occupied).
  - `PDP02` (pop `205`): Parents of children enrolled in public school — educational attainment (25 years and over).
  - `PDP03` (pop `205`): Parents of children enrolled in public school — employment status and occupation (16 years and over).
- **Geography**: All US school districts (`USSchoolDistrictAll`, mapped from NCES `GeoId` `9700000US<LEAID>` to `dcid:geoId/sch<LEAID>`, ~11,300–12,100 districts per release).
- **Temporal Coverage**: 5-year ACS-ED releases from **2012** (`2008-2012`) through the **latest published release** (auto-discovered at runtime, e.g., `2024` for `2020-2024`, automatically picking up `2025`, `2026`, `2027+`).
  - `2012` is the earliest release containing all 31 whitelisted concepts across all 5 tables (`2009` omits `PDP02`/`PDP03`; `2010`–`2011` omit disability and health insurance coverage).
- **Statistical Variables**: 31 concepts producing **114 existing Data Commons `StatisticalVariable` nodes** (count/percent estimates, margins of error, and USD median household/family incomes with `measurementMethod: dcs:CensusACS5yrSurveyEducationTabulation`).

## Prerequisites & Working Directory

1. From the repository root, create the Python virtual environment and install dependencies:
   ```bash
   ./run_tests.sh -r
   source .env/bin/activate
   ```
2. Run import scripts from this import directory:
   ```bash
   cd scripts/us_census/acsed_5yr_survey
   ```

## Pipeline Overview

### 1. Download (`download.py`)

`download.py` performs source discovery and unaltered raw archival only:

1. Queries NCES `DatasetDropdown` to find all published `acsProfile/<year>` 5-year releases (`>= --start_year`, default `2012`; `--end_year=0` auto-discovers through the latest release) and saves the unmodified JSON response to `raw_input_files/metadata/dataset_dropdown.json`.
2. Exports and downloads full-US school district ZIP archives for all 5 tables per year with bounded timeouts, retries with exponential backoff on transient HTTP (`429`, `5xx`) and network errors, immediate failure on permanent `4xx` errors, soft-404 HTML detection, and ZIP integrity checks. Saves each unmodified `TableExportToCSV` JSON response to `raw_input_files/metadata/<year>_<table>_<pop>_export.json`.
3. Writes raw response bodies from failed HTTP attempts (transient, permanent, soft-404 HTML, empty, or invalid/non-object JSON) to `raw_input_files/errors/<name>.attempt_<n>.error`, and invalid or unextractable ZIP payloads to `raw_input_files/errors/<year>_<table>_<pop>.zip.error`, outside the per-year staging directory so they survive cleanup for troubleshooting.
4. Extracts all unaltered non-directory source files from each ZIP (`.txt`, `RecordLayouts.xlsx`, `ReadMe_*.pdf`, and any other metadata/non-data files) atomically as flat files into `raw_input_files/<year>/`. All files under `raw_input_files/*/*` (data, metadata, non-data, and error artifacts) are covered by `source_files` in `manifest.json` for GCS archival.

### 2. Processing (`process.py`)

`process.py` reads `raw_input_files/<year>/` with no network calls:

1. Parses each year's `RecordLayouts.xlsx` (pure Python stdlib `zipfile` + `xml.etree.ElementTree`) and resolves all 31 concepts (114 columns) by exact semicolon-delimited description matching. This absorbs Census variable renumbering and label changes across years (such as the 2019 `HOUSEHOLDS BY TYPE` reorganization, 2020 `Married-couple household` rename, 2020 `LANGUAGE SPOKEN AT HOME` column shift, and 2019 `PDP02_37`/`PDP02_38` `"Percent "` prefix removal) and fails loudly if any concept matches 0 or >1 variables.
2. Converts `GeoId` values (e.g., `9700000US0622710` -> `dcid:geoId/sch0622710`), outer-joins all 5 pipe-delimited tables per year on `geo_dcid`, and blanks out non-numeric Census placeholders (`-`, `**`, `***`, `(X)`, `250,000+`, etc.) while logging cleared-cell counts.
3. Streams all years sorted by `(year, geo_dcid)` atomically into `output/acsed_5yr_output.csv`, paired directly with the checked-in static wide template `acsed_5yr_output.tmcf` (no `stat_var_processor.py` step required).

### Manual Invocation Examples

```bash
# Download and process all published years (2012 through latest)
python3 download.py
python3 process.py

# Download and process a single year (e.g., 2024)
python3 download.py --years=2024
python3 process.py --years=2024
```

## Important Files

| File | Purpose |
| --- | --- |
| `download.py` | Discovers available years, archives raw API metadata and failed response payloads under `raw_input_files/metadata/` and `raw_input_files/errors/`, and extracts all unaltered NCES EDGE source files into `raw_input_files/<year>/`. |
| `process.py` | Parses `RecordLayouts.xlsx`, resolves the 114 canonical columns, converts `GeoId`, blanks non-numeric placeholders, and writes `output/acsed_5yr_output.csv`. |
| `acsed_5yr_output.tmcf` | Checked-in static wide template mapping all 114 canonical columns directly to their pinned existing Data Commons `StatisticalVariable` DCIDs using the `dcid:` prefix (`dcs:` for core schema elements such as `typeOf: dcs:StatVarObservation`, `measurementMethod: dcs:CensusACS5yrSurveyEducationTabulation`, and `unit: dcs:USDollar` on the 4 median income nodes). |
| `manifest.json` | Auto-refresh Cloud Batch manifest (`import_name: ACSED5YrSurvey`, monthly cron `0 6 1 * *`, sequential `download.py` and `process.py` scripts, `import_inputs`, `source_files` including `raw_input_files/*/*`, resource limits). |
| `validation_config.json` | Import-specific validation rules merged with `tools/import_validation/validation_config.json`. |
| `golden_data/golden_summary_report.csv` | Golden summary rows pinning all 114 expected StatVar DCIDs, `MinDate`, `MeasurementMethods`, and `Units` for `GOLDENS_CHECK`. |
| `download_test.py` | Hermetic unit tests for year discovery, metadata and error-response archival, HTTP retry/soft-404 handling, and ZIP extraction/publication. |
| `process_test.py` | Hermetic unit tests for `GeoId` conversion, numeric cleaning, multi-era `RecordLayouts.xlsx` resolution (`2017`/`2019`/`2024`), multi-table joining, end-to-end `test_data/` fixture verification, and TMCF/golden/manifest alignment. |
| `test_data/input/` | Representative per-year raw input fixtures for `2017` and `2024` (each containing `RecordLayouts.xlsx` and the 5 pipe-delimited table `.txt` files with top-coded `250,000+`/`***`, suppressed `-`/`**`, and distractor columns) paired with `test_data/acsed_5yr_output.csv`. |
| `test_data/acsed_5yr_output.csv` | Expected 4-row cleaned wide CSV produced by running `process.py` on `test_data/input/`. |

## Validation (`validation_config.json`)

Merged with the repository defaults (`DELETED_RECORDS_PERCENT <= 0.1%`, `EMPTY_IMPORT_CHECK`, `MISSING_REFS_COUNT == 0`, `LINT_ERROR_COUNT == 0`), `validation_config.json` enforces:

- `check_max_date_freshness` (`SQL_VALIDATOR`): Every StatVar has `CAST(MaxDate AS INTEGER) >= CASE WHEN MONTH(CURRENT_DATE) < 6 THEN YEAR(CURRENT_DATE) - 3 ELSE YEAR(CURRENT_DATE) - 2 END`.
- `check_min_date_historical_coverage` (`SQL_VALIDATOR`): Every StatVar has `CAST(MinDate AS INTEGER) <= 2012`.
- `check_goldens_summary_report` (`GOLDENS_CHECK`): All 114 exact StatVar DCIDs listed in `golden_data/golden_summary_report.csv` are present with expected `MinDate`, `MeasurementMethods`, and `Units`. (Uses `../../../../golden_data/golden_summary_report.csv` relative to the merged config written by Cloud Batch under `ACSED5YrSurvey/<version>/input0/validation/`.)
- `check_statvar_count` (`SQL_VALIDATOR`): Exactly `114` distinct StatVars are present (preventing unexpected extras alongside `GOLDENS_CHECK`).
- `check_school_district_coverage` (`NUM_PLACES_COUNT`): Every StatVar covers at least `10,000` US school districts.

## Testing

1. **Unit tests** (from repository root):
   ```bash
   ./run_tests.sh -p scripts/us_census/acsed_5yr_survey
   ```
2. **Lint & format check** (from repository root):
   ```bash
   ./run_tests.sh -l
   ```
3. **Verify `test_data/` fixtures manually** (from `scripts/us_census/acsed_5yr_survey/`):
   ```bash
   python3 process.py --raw_dir=test_data/input --output_csv=/tmp/acsed_5yr_output.csv
   diff -u test_data/acsed_5yr_output.csv /tmp/acsed_5yr_output.csv
   ```

## Refresh & Migration Procedure

- **Scheduled refresh**: Runs monthly (`0 6 1 * *`) via Cloud Batch (`manifest.json`), automatically discovering and ingesting newly published NCES ACS-ED 5-year releases (typically released annually in spring).
- **Google3 cutover**: Once merged and the first automated Cloud Batch run completes and passes validation/differ checks in GCS, update `//depot/google3/datacommons/import/mcf/manifest/us_census/ACSED5YrSurvey.textproto` to set `import_groups: "auto2w"`, `automated_mcf_generation_by: "auto2w"`, `table.download_config.src_latest_version_file` (pointing to `/bigstore/datcom-prod-imports/scripts/us_census/acsed_5yr_survey/ACSED5YrSurvey/latest_version.txt`), and `metadata_mcf_url`, while keeping the CNS `mcf_url` and `table` paths (per `dc_manifest.proto`).
