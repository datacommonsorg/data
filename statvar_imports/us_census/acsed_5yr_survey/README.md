# ACSED5YrSurvey — NCES EDGE ACS-ED 5-Year School District Tabulations

Automated Data Commons `StatVarProcessor` import for the **NCES Education Demographic and Geographic Estimates (EDGE) American Community Survey – Education Tabulation (ACS-ED) 5-Year** school district demographic, economic, and housing profiles.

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
   cd statvar_imports/us_census/acsed_5yr_survey
   ```

## Download & Preprocessing (`download.py`)

`download.py` performs the following steps:

1. **Dynamic year discovery**: Queries NCES `DatasetDropdown` to find all published `acsProfile/<year>` 5-year releases (`>= --start_year`, default `2012`; `--end_year=0` auto-discovers through the latest release).
2. **Raw archival**: Exports and downloads full-US school district ZIP archives for all 5 tables per year with bounded timeouts, retries with exponential backoff on transient HTTP (`429`, `5xx`) and network errors, immediate failure on permanent `4xx` errors, soft-404 HTML detection, and ZIP integrity checks. Extracts unaltered source files (`.txt`, `RecordLayouts.xlsx`, `ReadMe_*.pdf`) atomically into `raw_input_files/<year>/`.
3. **Dynamic schema resolution**: Parses each year's `RecordLayouts.xlsx` (pure Python stdlib `zipfile` + `xml.etree.ElementTree`) and resolves all 31 concepts (114 columns) by exact semicolon-delimited description matching. This safely handles Census variable renumbering and label changes across years (such as the 2019 `HOUSEHOLDS BY TYPE` reorganization, 2020 `Married-couple household` rename, 2020 `LANGUAGE SPOKEN AT HOME` column shift, and 2019 `PDP02_37`/`PDP02_38` `"Percent "` prefix removal) and fails loudly if any concept matches 0 or >1 variables.
4. **Normalization**: Outer-joins all 5 pipe-delimited tables per year by `geo_dcid`, writes canonical lowercase column names into `input_files/acsed_5yr_<year>.csv`, and preserves non-numeric source placeholders (`-`, `**`, `***`, `(X)`, `250,000+`) so `stat_var_processor.py` drops them consistently.

### Manual Invocation Examples

```bash
# Download and normalize all published years (2012 through latest)
python3 download.py

# Download and normalize a single year (e.g., 2024)
python3 download.py --years=2024

# Re-normalize already downloaded files under raw_input_files/ without HTTP calls
python3 download.py --skip_download
```

## Processing (`stat_var_processor.py`)

`manifest.json` runs `../../../tools/statvar_importer/stat_var_processor.py` directly across all normalized per-year CSVs (`--input_data=input_files/acsed_5yr_*.csv`):

- `--pv_map=acsed_5yr_pvmap.csv`
- `--config_file=acsed_5yr_metadata.csv`
- `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` (resolves all 114 StatVars by property-value fingerprint to their existing Knowledge Graph DCIDs, including opaque `dc/...` IDs)
- `--output_path=output/acsed_5yr_output` (writes `output/acsed_5yr_output.csv` and `output/acsed_5yr_output.tmcf`)
- `--output_counters=counters/acsed_5yr_counters.csv`

### Manual Invocation Example

```bash
# Run from statvar_imports/us_census/acsed_5yr_survey/
# (Note: quote the wildcard so stat_var_processor.py expands it internally.)
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data="input_files/acsed_5yr_*.csv" \
  --pv_map=acsed_5yr_pvmap.csv \
  --config_file=acsed_5yr_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output/acsed_5yr_output \
  --output_counters=counters/acsed_5yr_counters.csv
```

## Important Files

| File | Purpose |
| --- | --- |
| `download.py` | Discovers available years, downloads unaltered NCES EDGE source files to `raw_input_files/<year>/`, parses `RecordLayouts.xlsx`, and writes normalized CSVs to `input_files/acsed_5yr_<year>.csv`. |
| `download_test.py` | Hermetic unit tests for year discovery, GeoId conversion, multi-era `RecordLayouts.xlsx` resolution (`2017`/`2019`/`2024`), HTTP retry/soft-404 handling, normalization, and config alignment. |
| `acsed_5yr_pvmap.csv` | Property-value map defining `geo_dcid`, `year` (with `measurementMethod: dcs:CensusACS5yrSurveyEducationTabulation`), and all 114 canonical semantic value columns. |
| `acsed_5yr_metadata.csv` | Non-default `stat_var_processor.py` settings (`header_rows`, `mapped_rows`, `mapped_columns`, `word_delimiter`, `output_columns`). |
| `manifest.json` | Auto-refresh Cloud Batch manifest (`import_name: ACSED5YrSurvey`, monthly cron `0 6 1 * *`, direct `download.py` + `stat_var_processor.py` commands, raw/config `source_files`, resource limits). |
| `validation_config.json` | Import-specific validation rules merged with `tools/import_validation/validation_config.json`. |
| `test_data/` | Representative 4-row fixture (`acsed_5yr_input.csv`) covering `2017` and `2024`, top-coded values (`250,000+`, `***`), and suppressed values (`-`, `**`), paired with expected `acsed_5yr_output.csv` and `acsed_5yr_output.tmcf`. |

## Validation (`validation_config.json`)

Merged with the repository defaults (`DELETED_RECORDS_PERCENT <= 0.1%`, `EMPTY_IMPORT_CHECK`, `MISSING_REFS_COUNT == 0`, `LINT_ERROR_COUNT == 0`), `validation_config.json` enforces:

- `check_max_date_freshness` (`SQL_VALIDATOR`): Every StatVar has `CAST(MaxDate AS INTEGER) >= CASE WHEN MONTH(CURRENT_DATE) < 6 THEN YEAR(CURRENT_DATE) - 3 ELSE YEAR(CURRENT_DATE) - 2 END` (allowing the pre-spring Jan–May window before NCES's annual release, and enforcing a 2-year lag from June onward).
- `check_min_date_historical_coverage` (`SQL_VALIDATOR`): Every StatVar has `CAST(MinDate AS INTEGER) <= 2012`.
- `check_statvar_count` (`SQL_VALIDATOR`): Exactly `114` distinct StatVars are present.
- `check_school_district_coverage` (`NUM_PLACES_COUNT`): Every StatVar covers at least `10,000` US school districts.

## Testing

1. **Unit tests** (from repository root):
   ```bash
   ./run_tests.sh -p statvar_imports/us_census/acsed_5yr_survey
   ```
2. **Lint & format check** (from repository root):
   ```bash
   ./run_tests.sh -l
   ```
3. **Verify `test_data/` fixtures with `stat_var_processor.py`** (from `statvar_imports/us_census/acsed_5yr_survey/`):
   ```bash
   python3 ../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=test_data/acsed_5yr_input.csv \
     --pv_map=acsed_5yr_pvmap.csv \
     --config_file=acsed_5yr_metadata.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=/tmp/acsed_test_out/acsed_5yr_output
   diff -u test_data/acsed_5yr_output.csv /tmp/acsed_test_out/acsed_5yr_output.csv
   diff -u test_data/acsed_5yr_output.tmcf /tmp/acsed_test_out/acsed_5yr_output.tmcf
   ```

## Refresh & Migration Procedure

- **Scheduled refresh**: Runs monthly (`0 6 1 * *`) via Cloud Batch (`manifest.json`), automatically discovering and ingesting newly published NCES ACS-ED 5-year releases (typically released annually in spring).
- **Google3 cutover**: Once merged and the first automated Cloud Batch run completes and passes validation/differ checks in GCS, update `//depot/google3/datacommons/import/mcf/manifest/us_census/ACSED5YrSurvey.textproto` to set `import_groups: "auto2w"`, `automated_mcf_generation_by: "auto2w"`, `table.download_config.src_latest_version_file` (pointing to `/bigstore/datcom-prod-imports/statvar_imports/us_census/acsed_5yr_survey/ACSED5YrSurvey/latest_version.txt`), and `metadata_mcf_url`, while keeping the CNS `mcf_url` and `table` paths (per `dc_manifest.proto`).
