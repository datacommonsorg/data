# USDA Agriculture Survey (`USDA_AgricultureSurvey`) StatVar Import

## 1. Overview & Provenance
* **Import Name:** `USDA_AgricultureSurvey`
* **Source Agency:** U.S. Department of Agriculture (USDA) — National Agricultural Statistics Service (NASS) Quick Stats
* **Provenance URL:** `https://quickstats.nass.usda.gov/api/`
* **Release Frequency / Refresh Schedule:** Weekly check (`30 10 * * 6` — Saturday 10:30 UTC; `P1Y` source release frequency)
* **Date Coverage:**
  * **Historical (`2000–2023`):** Static historical MCF/CSV tables archived separately under the import's `historic/` folder.
  * **Auto-refreshed (`2024+`):** Generated weekly by this pipeline (`download.py` → `stat_var_processor.py`).
* **Geographic Coverage:** `2,958` U.S. Counties (`dcid:geoId/{state_fips}{county_code}` across 2024–2026 verified output).

---

## 2. Prerequisites & Important Files

### Prerequisites
* Python 3 with repository dependencies installed (`./run_tests.sh -r`).
* USDA QuickStats API key (request at `https://quickstats.nass.usda.gov/api/`), resolved in the following order:
  1. `--api_key=/path/to/api_key.json` (`{"api_key": "..."}`) when passed explicitly
  2. `USDA_API_KEY` environment variable
  3. Default GCS config `gs://unresolved_mcf/us_usda/ag_survey/api_key.json`
* Read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` for `stat_var_processor.py` StatVar deduplication.

### Important Files
* `download.py`: Fetches county-level QuickStats `SURVEY` raw CSV responses (`format=CSV`) partitioned by `state_alpha` (with automatic county-level and commodity-level fallbacks if a query reaches the 50,000-row API cap) and saves unmodified CSVs under `input_files/raw/<year>/`.
* `usda_agriculture_survey_pvmap.csv` (`GLOBAL` namespace): Maps QuickStats CSV columns (`domaincat_desc`, `state_fips_code`, `county_code`, `year`, `Value`/`value`) into `StateFips`, `CountyCode`, `DomainKind`, `RawDomain`, `observationDate`, and `ObsVal`.
* `usda_agriculture_survey_short_desc_pvmap.csv` (`short_desc` namespace): Maps 146 normalized USDA `short_desc` strings to Data Commons `StatisticalVariable` properties, units (`dcs:*`), `observationPeriod: P1Y`, `#Filter_Domain`, `#Filter_County`, and `#Eval` `observationAbout` synthesis (`dcid:geoId/{StateFips}{CountyCode}` or `dcid:country/USA`).
* `usda_agriculture_survey_domaincat_pvmap.csv` (`domaincat_desc` namespace): Maps `NOT SPECIFIED` plus the 13 `AREA OPERATED` and `FARM SALES` brackets (`farmSize`, `valueOfSales`, and `DomainKind`) used by `#Filter_Domain`.
* `usda_agriculture_survey_metadata.csv`: `stat_var_processor.py` configuration (`header_rows,1`, `mapped_columns,"[0,0]"`, `word_delimiter,""`, `input_encoding,utf-8-sig`, `spell_allow_words,"greenchop,sugarbeets"`, fixed `output_columns`).
* `statvar_remap.csv`: Maps 6 legacy Data Commons StatVar DCIDs whose existing schema DCIDs differ from `stat_var_processor.py` auto-generated DCIDs (including active production `AmountFarmInventory_WinterWheatForGrain`).
* `manifest.json` & `validation_config.json`: Auto-refresh schedule, execution commands, artifact retention globs, and freshness/StatVar-count validation rules.
* `provenance.mcf`: Data Commons `Provenance` node (`dcid:dc/base/USDA_AgricultureSurvey`) ingested via `manifest.json` (`import_inputs[0].node_mcf`).
* `download_test.py`, `statvar_test_config.json`, & `test_data/`: Unit tests for `download.py`, plus hermetic StatVar Processor regression fixtures (`test_data/usda_agriculture_survey_input.csv` and expected outputs `test_data/ag.csv` and `test_data/ag.tmcf`).

---

## 3. Architecture & Transformation Details

1. **Downloader (`download.py`):**
   * Queries `https://quickstats.nass.usda.gov/api/api_GET` with `source_desc=SURVEY`, `agg_level_desc=COUNTY`, `format=CSV`, partitioned by `state_alpha` from `--start_year=2024` through the current year.
   * Automatically falls back to per-county (`_fetch_state_by_counties`) and then per-commodity (`_fetch_county_by_commodities`) queries whenever a response hits QuickStats' 50,000-row limit (`QueryLimitExceededError` or HTTP `413`).
   * Validates required QuickStats headers (exact-case `short_desc`, `domaincat_desc`, `state_fips_code`, `county_code`, `year`, and either `Value` or `value`), writes unmodified raw CSVs atomically to `input_files/raw/<year>/*.csv`, and archives them via `manifest.json` `source_files`.
2. **StatVar Processor (`stat_var_processor.py`, no custom preprocessor script):**
   * Consumes `input_files/raw/*/*.csv` directly using three PV-map namespaces (`GLOBAL:...`, `short_desc:...`, `domaincat_desc:...`). Setting `mapped_columns,"[0,0]"` restricts PV lookups to header row 1 and columns with dedicated namespaces (`short_desc`, `domaincat_desc`), skipping all other raw columns.
   * Uses `word_delimiter,""` so unmapped QuickStats variants (e.g., `CORN, GRAIN, IRRIGATED - ACRES HARVESTED`) never falsely substring-match shorter mapped keys (`CORN, GRAIN - ACRES HARVESTED`).
   * Maps `Value`/`value` via `ObsVal` with `{Number}` (`ignore_numeric_commas=True` by default), cleanly dropping USDA confidentiality tokens (`(D)`, `(Z)`, `(NA)`, etc.) and preserving numeric `0`.
   * Applies `#Filter_County` to drop blank or `998` (`OTHER`) county codes, `#Filter_Domain` to restrict each `short_desc` to its valid domain category (`NONE`, `AREA_OPERATED`, or `FARM_SALES`), and `#Eval` to emit `dcid:geoId/{StateFips}{CountyCode}` (or `dcid:country/USA` if `StateFips` is empty).
   * Uses default duplicate handling (`allow_equal_pvs=True`), which silently deduplicates identical overlap rows across fallback partitions with `0` error counters and without mutating `measurementMethod` to `dcs:DataCommonsAggregate`.
   * Applies `statvar_remap.csv` for 6 legacy DCIDs (`AmountFarmInventory_WinterWheatForGrain`, `Count_1000OnwardsAcre`, `Count_Farm_Upto1000USDollar`, `Count_Farm_100000OnwardsUSDollar`, `Count_Farm_ReceivedGovernmentPayment`, `Mean_NetMeasure_Income_Farm`) and resolves all active StatVars against `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` (`0` new StatVars emitted).

---

## 4. Verification Summary Against Production Baseline

Verified end-to-end on full `2024–2026` raw QuickStats `SURVEY` datasets from production (`2026_12_12T02_33_55_123773_08_00`, `177` partition files, `92,153` raw rows):

| Metric | Production Baseline (`scripts/us_usda/quickstats`) | StatVar Processor (`statvar_imports/us_usda/agriculture_survey`) |
| :--- | :--- | :--- |
| **Total Observations (`2024–2026`)** | `26,342` (`2024`: `9,805`, `2025`: `11,230`, `2026`: `5,307`) | `26,342` (`0` added, `0` modified, `0` deleted) |
| **Active StatVars** | `29` | `29` (all matched in `stat_vars.mcf`) |
| **Unique Places** | `2,958` US counties (`geoId/*`) | `2,958` US counties (`geoId/*`) |
| **Observation Period** | `P1Y` | `P1Y` |

---

## 5. How to Run

From the repository root (`data/`):

1. **Download raw QuickStats CSV responses:**
   ```bash
   .env/bin/python statvar_imports/us_usda/agriculture_survey/download.py \
     --output_dir=statvar_imports/us_usda/agriculture_survey/input_files
   ```

2. **Run `stat_var_processor.py` directly on raw CSVs:**
   ```bash
   .env/bin/python tools/statvar_importer/stat_var_processor.py \
     --input_data=statvar_imports/us_usda/agriculture_survey/input_files/raw/*/*.csv \
     --pv_map=GLOBAL:statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_pvmap.csv,short_desc:statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_short_desc_pvmap.csv,domaincat_desc:statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_domaincat_pvmap.csv \
     --config_file=statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_metadata.csv \
     --statvar_dcid_remap_csv=statvar_imports/us_usda/agriculture_survey/statvar_remap.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=statvar_imports/us_usda/agriculture_survey/output_files/ag \
     --output_counters=statvar_imports/us_usda/agriculture_survey/counters/usda_agriculture_survey_counters.csv
   ```

3. **Run unit tests and StatVar regression tests:**
   ```bash
   ./run_tests.sh -p statvar_imports/us_usda/agriculture_survey
   .env/bin/python statvar_imports/statvar_imports_test.py \
     --test_root=statvar_imports/us_usda/agriculture_survey
   ```

4. **Verify `test_data/` fixtures directly with `stat_var_processor.py`:**
   ```bash
   .env/bin/python tools/statvar_importer/stat_var_processor.py \
     --input_data=statvar_imports/us_usda/agriculture_survey/test_data/usda_agriculture_survey_input.csv \
     --pv_map=GLOBAL:statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_pvmap.csv,short_desc:statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_short_desc_pvmap.csv,domaincat_desc:statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_domaincat_pvmap.csv \
     --config_file=statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_metadata.csv \
     --statvar_dcid_remap_csv=statvar_imports/us_usda/agriculture_survey/statvar_remap.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=/tmp/usda_sv_check/ag \
     --output_counters=/tmp/usda_sv_check/counters.csv
   diff -u <(sort statvar_imports/us_usda/agriculture_survey/test_data/ag.csv) \
     <(sort /tmp/usda_sv_check/ag.csv)
   diff -u statvar_imports/us_usda/agriculture_survey/test_data/ag.tmcf \
     /tmp/usda_sv_check/ag.tmcf
   ```

---

## 6. Refresh Notes
* **Weekly Auto-Refresh:** Runs Saturday at `10:30 UTC` (`30 10 * * 6`) via the Data Commons import automation workflow (`manifest.json`), emitting `output_files/ag.csv` and `output_files/ag.tmcf` (replacing the legacy `scripts/us_usda/quickstats/manifest.json` workflow).
* **Historical Data:** Static `2000–2023` historical tables are preserved separately from the weekly `2024+` auto-refresh outputs.
