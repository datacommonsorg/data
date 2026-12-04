# Feeding America: Map the Meal Gap (`FeedingAmerica_MapMealGap`)

## 1. Overview
- **Import Name:** `FeedingAmerica_MapMealGap`
- **Import Type:** `CustomScript` (`scripts/feeding_america/map_meal_gap/process.py` + static `feedingamerica_mapmealgap.tmcf`)
- **Source:** Feeding America — Map the Meal Gap (`https://map.feedingamerica.org/`)
- **API Endpoint:** `GET https://map.feedingamerica.org/mapdata?maptype=county&year=<YYYY>&type={overall,child}`
- **Geographic Coverage:** 51 US States (including DC, `geoId/01`–`geoId/56`) and US Counties (`geoId/01001`–`geoId/56045`) — `3,204` unique places
- **Date Coverage:** `2018`–`2024+` (preserves `2018–2019` historical baseline verbatim and fetches `2020+` live from the Map the Meal Gap JSON endpoint, dynamically discovering newly published years from `https://map.feedingamerica.org/`)
- **StatVars Covered (`9`):**
  - `Count_Person_FoodInsecure`
  - `Count_Person_FoodInsecure_EligibleForAllFederalBenefits`
  - `Count_Person_FoodInsecure_EligibleForSomeFederalBenefits` (`2018–2020`)
  - `Count_Person_FoodInsecure_IneligibleForFederalBenefits`
  - `Count_Child_FoodInsecure`
  - `Count_Child_FoodInsecure_EligibleForManyChildNutritionBenefits`
  - `Count_Child_FoodInsecure_IneligibleForChildNutritionBenefits`
  - `Mean_MealCost_Person_FoodSecure` (`USDollar`)
  - `Annual_FoodBudgetShortfall` (`USDollar`)

---

## 2. Files
- `process.py`: Ensures the immutable `2018–2019` historical baseline CSV exists locally (downloading from `gs://unresolved_mcf/feeding_america/map_meal_gap/latest/input_files/FeedingAmerica_MMG_baseline_2018_2019.csv` via `util/file_util.py` if absent), preserves baseline numeric strings verbatim, discovers available years (`>= 2020`) from `https://map.feedingamerica.org/`, fetches `overall` and `child` JSON payloads with bounded exponential-backoff retries and permanent-4xx fail-fast, atomically archives exact unmodified raw HTTP response bytes to `raw_data/mapdata_{year}_county_{dtype}.json`, restores `0.0` complementary bands when the API serializes `0%` as `null`, computes benefit-band counts (`population * band`), and atomically writes the final cleaned CSV to `output/feedingamerica_mapmealgap.csv`.
- `feedingamerica_mapmealgap.tmcf`: Static 9-node template MCF (`E0`–`E8`) directly referencing `output/feedingamerica_mapmealgap.csv` columns, omitting `unit` on the 7 count StatVars and setting `unit: dcs:USDollar` on the 2 dollar StatVars (`Mean_MealCost_Person_FoodSecure`, `Annual_FoodBudgetShortfall`).
- `process_test.py`: Hermetic unit tests for `process.py`, including raw JSON atomic byte archival checks and byte-for-byte end-to-end fixture verification.
- `test_data/`:
  - `raw_json/mapdata_2024_county_{overall,child}.json`: Authentic trimmed raw `/mapdata` JSON payloads preserving all 15 source columns for State `1` (Alabama) and Counties `1001` (Autauga) and `1011` (Bullock).
  - `sample_baseline_2018_2019.csv`: 3-row `2018–2019` baseline sample covering state (`geoId/01`) and counties (`geoId/01001`, `geoId/01009`), including `Count_Person_FoodInsecure_EligibleForSomeFederalBenefits` and verbatim `.0` baseline values (e.g., `2060.0`).
  - `expected_output.csv`: Expected cleaned CSV produced by `process.py` from `test_data/raw_json/` + `test_data/sample_baseline_2018_2019.csv`.
- `manifest.json`: Import automation manifest running `process.py`, supplying `feedingamerica_mapmealgap.tmcf` + `output/feedingamerica_mapmealgap.csv` via `import_inputs`, and archiving unmodified `raw_data/*.json`, `input_files/FeedingAmerica_MMG_baseline_2018_2019.csv`, and `validation_config.json` via `source_files`.
- `validation_config.json`: Import validation rules (non-negative check, active StatVar place/observation/freshness checks, and `2018–2020` historical `EligibleForSomeFederalBenefits` coverage check).

---

## 3. Data Diffs & Refresh Summary (`differ_summary.json`)

Comparison against the legacy production `FeedingAmerica_MapMealGap` baseline (`/cns/jv-d/home/datcom/v3_mcf/feeding_america/map_meal_gap/`):

| Metric | Count | Explanation |
| :--- | :---: | :--- |
| **Previous Observations (`2018–2019`)** | `55,507` | Legacy CNS baseline covering `2018–2019` across `3,193` states and counties |
| **Current Observations (`2018–2024`)** | `185,217` | Refreshed `2018–2024` output across `3,204` states and counties (`22,359` CSV rows) |
| **Added Observations (`2020–2024`)** | `+129,710` | Net-new `2020–2024` observations (`2020`: `27,558`; `2021`: `25,540`; `2022`: `25,558`; `2023`: `25,508`; `2024`: `25,546`) |
| **Modified Observations** | `0` | Exact parity across all `55,507` `2018–2019` baseline observations (eliminated the `5,292` trailing `.0`-only diffs from `stat_var_processor.py`) |
| **Deleted Observations** | `0` (`0.0%`) | Zero historical deletions (`DELETED_RECORDS_PERCENT == 0.0%`) |
| **Lint Errors / Missing Refs** | `0` / `0` | `0` lint errors, `0` missing refs, `0` `StrSplit_EmptyToken_unit` warnings, `7/7` validation rules passed |

---

## 4. Automation, Schedule & Baseline Staging

- **Manifest:** `manifest.json`
- **Cron Schedule:** `0 09 1 * *` (monthly on the 1st at 09:00 UTC)
- **Historical Baseline (`2018–2019`):** Staged in GCS at `gs://unresolved_mcf/feeding_america/map_meal_gap/latest/input_files/FeedingAmerica_MMG_baseline_2018_2019.csv` (`456,391` bytes, matching the legacy CNS CSV). `process.py` downloads it automatically to `input_files/FeedingAmerica_MMG_baseline_2018_2019.csv` via `util/file_util.py` if absent locally, and `manifest.json` archives it alongside `raw_data/*.json` under `source_files/`.
- **Schema & StatVars:** All 9 StatVars and supporting schema nodes already exist in the canonical Data Commons schema, so `node_mcf` is omitted from `manifest.json` to avoid double-ingestion.

---

## 5. How to Run

1. **Download raw JSONs and generate cleaned CSV (`2018–2019` GCS baseline + `2020+` live API):**
   ```bash
   cd scripts/feeding_america/map_meal_gap
   ../../../.env/bin/python process.py
   ```
   This archives unmodified `/mapdata` responses under `raw_data/mapdata_{year}_county_{dtype}.json` and writes `output/feedingamerica_mapmealgap.csv`.

2. **Run unit tests and Python lint/format checks (from repository root):**
   ```bash
   ./run_tests.sh -p scripts/feeding_america/map_meal_gap
   .env/bin/ruff check scripts/feeding_america/map_meal_gap
   .env/bin/yapf -r --diff -p --style=google scripts/feeding_america/map_meal_gap
   ```

3. **Validate TMCF + CSV with `dc-import lint` and `dc-import genmcf`:**
   ```bash
   # Full output validation
   cd scripts/feeding_america/map_meal_gap
   dc-import lint feedingamerica_mapmealgap.tmcf output/feedingamerica_mapmealgap.csv
   dc-import genmcf -o /tmp/feedingamerica_mmg_genmcf feedingamerica_mapmealgap.tmcf output/feedingamerica_mapmealgap.csv

   # Test fixture validation (stage expected_output.csv as feedingamerica_mapmealgap.csv to match TMCF table name)
   mkdir -p /tmp/feedingamerica_mmg_fixture
   cp test_data/expected_output.csv /tmp/feedingamerica_mmg_fixture/feedingamerica_mapmealgap.csv
   dc-import lint feedingamerica_mapmealgap.tmcf /tmp/feedingamerica_mmg_fixture/feedingamerica_mapmealgap.csv
   dc-import genmcf -o /tmp/feedingamerica_mmg_fixture_genmcf feedingamerica_mapmealgap.tmcf /tmp/feedingamerica_mmg_fixture/feedingamerica_mapmealgap.csv
   ```
