# US Census PEP: Annual Population Count (`USCensusPEP_Annual_Population`)

## About the Dataset

This import ingests annual total population estimates (`Count_Person`,
`measurementMethod: CensusPEPSurvey`, `observationPeriod: P1Y`) from the U.S.
Census Bureau's Population Estimates Program (PEP) across four geographic
levels:

- **National:** `country/USA` (`2010`–present)
- **State:** 50 U.S. states, District of Columbia, and Puerto Rico (`geoId/XX`,
  `2010`–present; Puerto Rico from `2021`–present)
- **County:** U.S. counties and Connecticut planning regions (`geoId/XXXXX`,
  `2010`–present, including legacy Connecticut counties for `2020`–`2021`)
- **City / Incorporated Place:** `SUMLEV=162` (`PLACE != 99990`, `geoId/XXXXXXX`,
  `2010`–present)

Pre-2010 estimates (`1900`–`2009`) are frozen in the import's GCS `historic/`
MCF folder and are not re-downloaded during automated refreshes.

## Source & Download

- **Source:** U.S. Census Bureau Population Estimates Program
  (`https://www2.census.gov/programs-surveys/popest/`)
- **Download script:** `download.py` (uses shared
  `statvar_imports/us_census/pep/download_util.py` with polite retries, WAF soft-404
  HTML detection, and retry-only cache-busting).
- **Static URLs (`input_url.json`):** 6 `2010+` baseline files
  (`nst-est2020.csv`, `co-est2020.csv`, `SUB-EST2020_ALL.csv`,
  `NST-EST2021-POP.xlsx`, `co-est2021-pop.xlsx`, `sub-est2021_all.csv`).
- **Dynamic future-year probing:** `download.py` probes `current_year + 1` down
  to baseline year (`2025` / `2023`) via `HEAD` requests to automatically pick up
  new annual releases (`sub-est{YEAR}.csv`, `co-est{YEAR}-alldata.csv`,
  `NST-EST{YEAR}-POP.xlsx`, `NST-EST{YEAR}-POPCHG2020_{YEAR}.csv`).
- **Historic split (`--historic_before=2010`):** Skips frozen pre-2010 Census
  URLs; pre-2010 observations are served from GCS `historic/`.

## Processing (StatVar Processor 2-Step Chain)

All transformation logic runs in `tools/statvar_importer/stat_var_processor.py`
with **no custom pre-processing script**:

1. **Step 1 (Per-layout extraction into `artifacts/USCensusPEP_Annual_Population/tmp_output/`):**
   10 processor commands (`01_nat_2020` through `10_nst_latest`) map each CSV
   and Excel layout to `Count_Person` using:
   - `annual_population_common_pvmap.csv` (shared `DEFAULT_PV` properties)
   - `national_csv_pvmap.csv`, `county_state_csv_pvmap.csv`, `city_csv_pvmap.csv`
   - `nst_2021_excel_pvmap.csv`, `nst_latest_excel_pvmap.csv`, `co_2021_excel_pvmap.csv`
   - `us_census_state_names_pvmap.csv` and `us_census_county_names_pvmap.csv`
   - `annual_population_statvar_processor_config.csv` and `annual_population_excel_config.csv`
2. **Step 2 (Cross-vintage deduplication chain into `artifacts/USCensusPEP_Annual_Population/output/usa_annual_population.{csv,tmcf}`):**
   A final processor command reads `tmp_output/0*.csv,tmp_output/1*.csv` in
   deterministic vintage-prefixed path order with `aggregate_duplicate_svobs,last`
   (`annual_population_merge_config.csv` and `annual_population_merge_pvmap.csv`).
   Newer Census vintages supersede earlier estimates for overlapping
   `(observationAbout, observationDate)` pairs while retaining places present
   only in earlier vintages (such as legacy Connecticut counties in `2020`–`2021`
   and dissolved municipalities) and keeping `measurementMethod: CensusPEPSurvey`
   unchanged.

## Important Files

- `manifest.json` — Automation manifest (`USCensusPEP_Annual_Population`)
- `download.py`, `download_test.py`, `input_url.json` — Raw file downloader and tests
- `*_pvmap.csv`, `*_config.csv` — StatVar Processor PV maps and configs
- `statvar_test_config.json`, `test_data/` — Hermetic StatVar Processor import tests
- `validation_config.json`, `golden_data/` — Post-genmcf validation rules and goldens
- `provenance.mcf` — Provenance node metadata

## Running Locally

Run all commands from the repository root with `.env` active, or from
`statvar_imports/us_census/pep/annual_population/` (the working directory used by
`manifest.json`):

```bash
cd statvar_imports/us_census/pep/annual_population
../../../../.env/bin/python download.py \
  --historic_before=2010 \
  --output_dir=artifacts/USCensusPEP_Annual_Population/input_files
```

Then run the `stat_var_processor.py` commands listed in `manifest.json` in order.

## Running Tests

From the repository root:

```bash
export PYTHON_REQUIREMENTS_INSTALLED=true
./run_tests.sh -p statvar_imports/us_census/pep/annual_population
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_census/pep/annual_population
```
