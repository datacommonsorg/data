# Feeding America: Food Insecurity (`FeedingAmerica_FoodInsecurity`)

## 1. Overview
- **Import Name:** `FeedingAmerica_FoodInsecurity`
- **Import Type:** `CustomScript` (`scripts/feeding_america/food_insecurity/process.py` + static `feedingamerica_foodinsecurity.tmcf`)
- **Source:** Feeding America — Map the Meal Gap (`https://map.feedingamerica.org/`)
- **API Endpoint:** `GET https://map.feedingamerica.org/mapdata?maptype={county,district}&year=<YYYY>&type={overall,child,black,hispanic,white}`
- **Geographic Coverage:**
  - `51` US States (including DC, `geoId/01`–`geoId/56`)
  - US Counties (`geoId/01001`–`geoId/56045`)
  - `436` US Congressional Districts (`435` voting districts across `50` states + DC At-Large `geoId/1198`, served explicitly by `maptype=district` as 4-digit zero-padded FIPS `geoId/0101`–`geoId/5600`)
  - `3,648` unique places across `2019–2024`
- **Date Coverage:** `2019`–`2024+` (preserves `2019–2021` historical baseline verbatim and fetches `2022+` live from the Map the Meal Gap JSON endpoint, dynamically discovering newly published years from `https://map.feedingamerica.org/`)
- **Refresh Schedule:** Monthly check (`0 09 1 * *`); upstream publication cadence is annual (`P1Y`)
- **StatVars Covered (`16`):**
  - `Count_Person_FoodInsecure_AsAFractionOf_Count_Person` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_FoodInsecure`
  - `Count_Person_FoodInsecure_Black_AsAFractionOf_Count_Person_Black` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_HispanicOrLatino_FoodInSecure_AsAFractionOf_Count_Person_HispanicOrLatino` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_NotHispanicOrLatino_FoodInSecure_White_AsAFractionOf_Count_Person_NotHispanicOrLatino_White` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_FoodInsecure_HouseholdIncomeAtOrBelowStateLowThreshold_AsAFractionOf_Count_Person_FoodInsecure` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_FoodInsecure_HouseholdIncomeAboveStateLowThresholdAndBelowOrEqualStateHighThreshold_AsAFractionOf_Count_Person_FoodInsecure` (`2019–2020`, `Percent`, `scalingFactor: 100`)
  - `Count_Person_FoodInsecure_HouseholdIncomeAboveStateHighThreshold_AsAFractionOf_Count_Person_FoodInsecure` (`2019–2020`, `Percent`, `scalingFactor: 100`)
  - `Count_Person_FoodInsecure_HouseholdIncomeAboveStateLowThreshold_AsAFractionOf_Count_Person_FoodInsecure` (`Percent`, `scalingFactor: 100`)
  - `Count_Child_FoodInsecure_AsAFractionOf_Count_Child` (`Percent`, `scalingFactor: 100`)
  - `Count_Child_FoodInsecure`
  - `Count_Child_FoodInsecure_HouseholdIncomeBelow185PercentOfFederalPovertyLine_AsAFractionOf_Count_Child_FoodInsecure` (`Percent`, `scalingFactor: 100`)
  - `Count_Child_FoodInsecure_HouseholdIncomeAbove185PercentOfFederalPovertyLine_AsAFractionOf_Count_Child_FoodInsecure` (`Percent`, `scalingFactor: 100`)
  - `Mean_CostPerMeal_Person_FoodInSecure` (State & County, `USDollar`)
  - `Weekly_WeightedFoodSpendAmount_Person_FoodInSecure` (State & County, `USDollar`)
  - `Annual_WeightedBudgetShortfall_Food` (State & County, `USDollar`)

---

## 2. Files
- `process.py`: Loads the immutable `2019–2021` historical baseline CSV from GCS (`gs://unresolved_mcf/feeding_america/food_insecurity/input_files/FeedingAmerica_FoodInsecurity_baseline_2019_2021.csv`, overridable via `--baseline_path`) using `util/file_util.py`, discovers available years (`>= 2022`) from `https://map.feedingamerica.org/`, fetches `county` and `district` JSON payloads across `overall`, `child`, `black`, `hispanic`, and `white` splits (using a stateless session with bounded retries and permanent-4xx fail-fast), atomically saves exact unmodified raw HTTP response bytes to `raw_data/mapdata_{year}_{maptype}_{dtype}.json` (`--raw_data_dir`), restores `0.0%` complementary bands when the API serializes `0%` as `null`, derives `Weekly_WeightedFoodSpendAmount_Person_FoodInSecure = money_needed / (population * 52 * 7 / 12)`, skips all-empty territory placeholders (e.g., `7298`), and atomically writes the final cleaned CSV to `output/feedingamerica_foodinsecurity.csv` (`--output_csv`).
- `feedingamerica_foodinsecurity.tmcf`: Static 16-node template MCF (`E0`–`E15`) directly referencing `output/feedingamerica_foodinsecurity.csv` columns with `unit` and `scalingFactor` set only on the StatVars that require them (avoiding empty-token warnings and omitting `node_mcf` since all 16 StatVars already exist in the Data Commons schema).
- `process_test.py`: Hermetic unit tests for `process.py`, including raw JSON atomic archival checks and byte-for-byte end-to-end fixture verification across states, counties, and congressional districts.
- `test_data/`:
  - `raw_json/mapdata_2024_{county,district}_{overall,child,black,hispanic,white}.json`: Authentic trimmed raw `/mapdata` JSON payloads preserving all 15 source columns for State `1` (Alabama), Counties `1001` (Autauga) and `1011` (Bullock), Congressional Districts `101` (AL-01) and `1198` (DC At-Large), plus empty territory placeholder `7298` (filtered out).
  - `sample_baseline_2020.csv`: 3-row `2020` baseline sample covering state (`geoId/01`), county (`geoId/01001`), and congressional district (`geoId/0101`), including the `2019–2020` SNAP high-threshold StatVars.
  - `expected_output.csv`: Expected cleaned CSV produced by `process.py` from `test_data/raw_json/` + `test_data/sample_baseline_2020.csv`.
- `manifest.json`: Import automation manifest running `process.py`, supplying `feedingamerica_foodinsecurity.tmcf` + `output/feedingamerica_foodinsecurity.csv` via `import_inputs`, and archiving unmodified `raw_data/*.json` and `validation_config.json` via `source_files`.
- `validation_config.json`: Import validation rules (non-negative values, `<= 100` for percent StatVars, active StatVar relative freshness/coverage, and `2019–2020` historical SNAP threshold coverage).

---

## 3. Data Diffs & Refresh Summary (`differ_summary.json`)

Comparison against the legacy `FeedingAmerica_FoodInsecurity` baseline (`2019–2021`):

| Metric | Count | Explanation |
| :--- | :---: | :--- |
| **Previous Observations (`2019–2021`)** | `150,729` | Legacy baseline across `3,630` states, counties, and congressional districts |
| **Current Observations (`2019–2024`)** | `289,904` | Refreshed `2019–2024` output across `3,648` states, counties, and congressional districts |
| **Added Observations** | `+139,175` | Net-new `2022–2024` observations (`2022`: `46,434`; `2023`: `46,325`; `2024`: `46,416`) |
| **Modified Observations** | `0` | Exact parity across all `150,729` preserved `2019–2021` observations |
| **Deleted Observations** | `0` (`0.0%`) | Zero historical deletions (`DELETED_RECORDS_PERCENT == 0.0%`) |
| **Lint Errors / Missing Refs** | `0` / `0` | `0` missing refs, `0` lint errors, `0` `StrSplit_EmptyToken_unit`/`scalingFactor` warnings, all validation rules passed |

---

## 4. Local Run Summary (`2019–2024`)

| Metric | Value |
| :--- | :---: |
| **Archived Raw JSON Files (`raw_data/`)** | `30` (`3 years × 2 maptypes × 5 demographics` for `2022–2024`) |
| **Cleaned CSV Rows (`2019–2024`)** | `21,782` (`10,889` baseline + `3 × 3,631` live API) |
| **Generated SVObs (`dc-import genmcf`)** | `289,904` (`2019`: `52,323`; `2020`: `52,169`; `2021`: `46,237`; `2022`: `46,434`; `2023`: `46,325`; `2024`: `46,416`) |
| **Unique Places (`observationAbout`)** | `3,648` (`51` states/DC, counties, `436` congressional districts including DC `geoId/1198`) |
| **Unique StatVars (`variableMeasured`)** | `16` |
| **Unique Dates (`observationDate`)** | `6` (`2019`–`2024`) |
| **Missing References / Lint Errors** | `0` / `0` |
| **`2019–2021` Baseline Parity** | `150,729 / 150,729` (`0` missing, `0` numerical diffs) |

---

## 5. How to Run

Prerequisites: Repository Python virtual environment (`.env`) created via `./run_tests.sh -r`, read access to `gs://unresolved_mcf/feeding_america/food_insecurity/input_files/FeedingAmerica_FoodInsecurity_baseline_2019_2021.csv`, and Data Commons Import Tool (`dc-import` / `import-tool.jar`) for local lint/genmcf verification.

1. **Download raw JSONs and generate cleaned CSV (`2019–2021` GCS baseline + `2022+` live API):**
   ```bash
   cd scripts/feeding_america/food_insecurity
   ../../../.env/bin/python process.py
   ```
   This archives unmodified `/mapdata` responses under `raw_data/mapdata_{year}_{maptype}_{dtype}.json` and writes `output/feedingamerica_foodinsecurity.csv`.

2. **Run unit tests and lint/format checks (from repository root):**
   ```bash
   ./run_tests.sh -p scripts/feeding_america/food_insecurity
   .env/bin/ruff check scripts/feeding_america/food_insecurity
   .env/bin/yapf -r --diff -p --style=google scripts/feeding_america/food_insecurity
   ```

3. **Validate TMCF + CSV with `dc-import lint` and `dc-import genmcf`:**
   ```bash
   # Full output validation
   cd scripts/feeding_america/food_insecurity
   dc-import lint feedingamerica_foodinsecurity.tmcf output/feedingamerica_foodinsecurity.csv
   dc-import genmcf -o /tmp/feedingamerica_genmcf feedingamerica_foodinsecurity.tmcf output/feedingamerica_foodinsecurity.csv

   # Test fixture validation (stage expected_output.csv as feedingamerica_foodinsecurity.csv to match TMCF table name)
   mkdir -p /tmp/feedingamerica_fixture_check
   cp test_data/expected_output.csv /tmp/feedingamerica_fixture_check/feedingamerica_foodinsecurity.csv
   dc-import lint feedingamerica_foodinsecurity.tmcf /tmp/feedingamerica_fixture_check/feedingamerica_foodinsecurity.csv
   dc-import genmcf -o /tmp/feedingamerica_fixture_genmcf feedingamerica_foodinsecurity.tmcf /tmp/feedingamerica_fixture_check/feedingamerica_foodinsecurity.csv
   ```
