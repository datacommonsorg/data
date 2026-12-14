# USDA Agriculture Survey (`USDA_AgricultureSurvey`) StatVar Import

## 1. Overview & Provenance
* **Import Name:** `USDA_AgricultureSurvey`
* **Source Agency:** U.S. Department of Agriculture (USDA) — National Agricultural Statistics Service (NASS) Quick Stats
* **Provenance URL:** `https://quickstats.nass.usda.gov/api/`
* **Release Frequency / Refresh Schedule:** Weekly check (`30 10 * * 6` — Saturday 10:30 UTC; `P1Y` source release frequency)
* **Date Coverage:**
  * **Historical (`2000–2023`):** Static historical MCF/CSV tables in CNS (`/cns/jv-d/home/datcom/v3_mcf/us_usda/ag_survey/historical_data/` and GCS `historic/`).
  * **Auto-refreshed (`2024+`):** Generated weekly by this pipeline (`download.py` + `preprocess.py` + `stat_var_processor.py`).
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
* `download.py`: Fetches county-level QuickStats `SURVEY` JSON payloads partitioned by `state_alpha` (with automatic county-level and commodity-level fallbacks if a query reaches the 50,000-row API cap) and saves raw JSONs under `input_files/raw/<year>/`.
* `preprocess.py`: Flattens raw QuickStats JSON responses into `input_files/usda_agriculture_survey.csv`, performing JSON-to-CSV flattening, composite `data_item` key normalization, USDA suppression/aggregate filtering, FIPS-based place DCID synthesis, numeric cleanup, and cross-partition deduplication.
* `usda_agriculture_survey_pvmap.csv`: Maps normalized USDA `data_item` keys (`short_desc` and `short_desc%%domaincat_desc` strings from legacy `sv.csv` / `agriculture.mcf`) to Data Commons `StatisticalVariable` properties, units (`dcs:*`), and `observationPeriod: P1Y`.
* `usda_agriculture_survey_metadata.csv`: `stat_var_processor.py` configuration (`header_rows,1`, `mapped_columns,3`, `word_delimiter,""`, `spell_allow_words,greenchop`, fixed `output_columns`).
* `statvar_remap.csv`: Maps 6 legacy Data Commons StatVar DCIDs whose existing schema DCIDs differ from `stat_var_processor.py` auto-generated DCIDs (including active production `AmountFarmInventory_WinterWheatForGrain`).
* `manifest.json` & `validation_config.json`: Auto-refresh schedule, execution commands, artifact retention globs, and freshness/StatVar-count validation rules.
* `download_test.py`, `preprocess_test.py`, `statvar_test_config.json`, & `test_data/`: Unit tests for `download.py` and `preprocess.py`, plus hermetic StatVar Processor regression fixtures (`test_data/usda_agriculture_survey_input.csv`, `test_data/existing_stat_vars.mcf`, and expected outputs `usda_agriculture_survey_output.{csv,tmcf}` and `usda_agriculture_survey_output_stat_vars.mcf`).

---

## 3. Architecture & Transformation Details

1. **Downloader (`download.py`):**
   * Queries `https://quickstats.nass.usda.gov/api/api_GET` with `source_desc=SURVEY`, `agg_level_desc=COUNTY`, partitioned by `state_alpha` from `--start_year=2024` through the current year.
   * Automatically falls back to per-county (`_fetch_state_by_counties`) and then per-commodity (`_fetch_county_by_commodities`) queries whenever a response hits QuickStats' 50,000-row limit (`QueryLimitExceededError` or HTTP `413`).
   * Preserves unmodified raw API JSON payloads under `input_files/raw/<year>/*.json` and archives them via `manifest.json` `source_files`.
2. **Preprocessor (`preprocess.py`):**
   * **Why a separate preprocessing script is required (`[rule-separate-download]` / `[rule-svp-no-preprocess]`):**
     * *Wrapped JSON envelope (`{"data": [...]}`):* `stat_var_processor.py` delegates `.json` inputs to `tools/statvar_importer/json_to_csv.py:file_json_to_csv()`, which iterates rows only when the top-level JSON is a `list` and otherwise flattens a top-level `dict` into a single wide row (`data.0.*`, `data.1.*`, ...). Meanwhile, `[rule-separate-download]` requires `download.py` to save unmodified raw JSON responses under `input_files/raw/<year>/*.json` (`source_files`) without mixing CSV transformation into the downloader.
     * *Cross-partition deduplication:* Overlapping state, county, and commodity API fallback JSON files can emit duplicate records. While `stat_var_processor.py` default mode (`allow_equal_pvs=True` at `stat_var_processor.py:829-843`) already deduplicates identical SVObs silently with `0` error counters and flags `#ErrorDuplicateSVObs` only when duplicate keys carry conflicting values, `preprocess.py` keeps deterministic first-seen deduplication during JSON flattening to mirror legacy `process.py` behavior.
     * *Conditional composite PV-map key + exact matching:* Joins `short_desc` and `domaincat_desc` via `%%` only when `domaincat_desc` is non-empty and not `'NOT SPECIFIED'`, then normalizes into `data_item` so `word_delimiter=""` exact lookup prevents unmapped variants (e.g., `corn grain irrigated acres harvested`) from substring-matching mapped keys (`corn grain acres harvested`).
     * *Suppression, aggregate, and place/value normalization:* Drops USDA suppression tokens (`(D)`, `(Z)`, `(NA)`, `(S)`, `(X)`, `(L)`, `(H)`), skips blank/`"998"` (`OTHER`) county codes, resolves dual-cased `value`/`Value` keys, preserves numeric `0`/`0.0`, strips numeric commas, and synthesizes `geoId/{state}{county}` (or `country/USA` when `state_fips_code` is empty) with `0` StatVar Processor error/dropped counters.
   * Writes the flattened, deduplicated, and sorted `input_files/usda_agriculture_survey.csv` (`observationAbout,observationDate,data_item,obs_value`) for `stat_var_processor.py`, raising `FileNotFoundError` if any requested `raw/<year>/` directory is missing.
   * **Why `preprocess.py` is kept instead of switching `download.py` to `format=CSV` + multi-file PV maps ([Justification Doc](https://docs.google.com/document/d/1pD86OrSGQoz8hzLiclbDQWtnceRSHj1ca9PI6_1vBM4/edit?resourcekey=0-eOE4HCWg5r_uq2JbskF60g)):** Split out from `download.py` per review feedback (`[rule-separate-download]`) so raw QuickStats responses remain unmodified under `input_files/raw/<year>/*.json`. We also evaluated USDA QuickStats `format=CSV` + a 3-namespace PV map (`GLOBAL`, `short_desc`, `domaincat_desc`) with `#Eval`/`#Filter` expressions and default `allow_equal_pvs=True` duplicate handling (avoiding `aggregate_duplicate_svobs,first`, which mutates empty `measurementMethod` to `dcs:DataCommonsAggregate` and hides conflicts) against all `177` files (`92,153` raw rows) from Prod `2026_12_12T02_33_55_123773_08_00`: while both produce `26,342` observations (`0` diffs), direct 39-column CSV processing in `stat_var_processor.py` runs at `~208` rows/sec (`~7.3` min single-process, since `parallelism > 1` shards CSV outputs and breaks cross-file dedup) and requires 3 PV-map files with embedded Python expressions, whereas `preprocess.py` filters `92,153` rows down to `26,342` clean 4-column rows in `< 2` seconds with strict missing-year (`FileNotFoundError`), numeric `0`/`0.0`, and unit-test guarantees (`preprocess_test.py`).
3. **StatVar Processor (`stat_var_processor.py`):**
   * Uses `word_delimiter,""` in `usda_agriculture_survey_metadata.csv` so unmapped QuickStats variants (e.g., `corn grain irrigated acres harvested`) never falsely substring-match shorter mapped keys (`corn grain acres harvested`).
   * Maps `obs_value` to local variable `ObsVal` rather than `value`, so unmapped QuickStats indicators emit zero observations without triggering missing-property errors.
   * Applies `statvar_remap.csv` for 6 legacy DCIDs (`AmountFarmInventory_WinterWheatForGrain`, `Count_1000OnwardsAcre`, `Count_Farm_Upto1000USDollar`, `Count_Farm_100000OnwardsUSDollar`, `Count_Farm_ReceivedGovernmentPayment`, `Mean_NetMeasure_Income_Farm`).
   * Resolves all active StatVars against `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` (`0` new StatVars emitted).

---

## 4. Verification Summary Against Production Baseline

Verified end-to-end on full `2024–2026` raw QuickStats JSON payloads from production GCS (`2026_12_05T02_33_46_831739_08_00`):

| Metric | Production Baseline (`scripts/us_usda/quickstats`) | StatVar Processor (`statvar_imports/us_usda/agriculture_survey`) |
| :--- | :--- | :--- |
| **Total Observations (`2024–2026`)** | `26,342` (`2024`: `9,805`, `2025`: `11,230`, `2026`: `5,307`) | `26,342` (`0` added, `0` modified, `0` deleted) |
| **Active StatVars** | `29` | `29` (all matched in `stat_vars.mcf`) |
| **Unique Places** | `2,958` US counties (`geoId/*`) | `2,958` US counties (`geoId/*`) |
| **Observation Period** | `P1Y` | `P1Y` |

---

## 5. How to Run

From the repository root (`data/`):

1. **Download raw QuickStats JSON responses:**
   ```bash
   .env/bin/python statvar_imports/us_usda/agriculture_survey/download.py \
     --output_dir=statvar_imports/us_usda/agriculture_survey/input_files
   ```

2. **Preprocess raw JSON responses into `input_files/usda_agriculture_survey.csv`:**
   ```bash
   .env/bin/python statvar_imports/us_usda/agriculture_survey/preprocess.py \
     --input_dir=statvar_imports/us_usda/agriculture_survey/input_files \
     --output_csv=statvar_imports/us_usda/agriculture_survey/input_files/usda_agriculture_survey.csv
   ```

3. **Run `stat_var_processor.py`:**
   ```bash
   .env/bin/python tools/statvar_importer/stat_var_processor.py \
     --input_data=statvar_imports/us_usda/agriculture_survey/input_files/usda_agriculture_survey.csv \
     --pv_map=statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_pvmap.csv \
     --config_file=statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_metadata.csv \
     --statvar_dcid_remap_csv=statvar_imports/us_usda/agriculture_survey/statvar_remap.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=statvar_imports/us_usda/agriculture_survey/output_files/ag \
     --output_counters=statvar_imports/us_usda/agriculture_survey/counters/usda_agriculture_survey_counters.csv
   ```

4. **Run unit tests and StatVar regression tests:**
   ```bash
   ./run_tests.sh -p statvar_imports/us_usda/agriculture_survey
   .env/bin/python statvar_imports/statvar_imports_test.py \
     --test_root=statvar_imports/us_usda/agriculture_survey
   ```

5. **Verify `test_data/` fixtures directly with `stat_var_processor.py`:**
   ```bash
   .env/bin/python tools/statvar_importer/stat_var_processor.py \
     --input_data=statvar_imports/us_usda/agriculture_survey/test_data/usda_agriculture_survey_input.csv \
     --pv_map=statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_pvmap.csv \
     --config_file=statvar_imports/us_usda/agriculture_survey/usda_agriculture_survey_metadata.csv \
     --statvar_dcid_remap_csv=statvar_imports/us_usda/agriculture_survey/statvar_remap.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=/tmp/usda_sv_check/usda_agriculture_survey_output \
     --output_counters=/tmp/usda_sv_check/counters.csv
   diff -u <(sort statvar_imports/us_usda/agriculture_survey/test_data/usda_agriculture_survey_output.csv) \
     <(sort /tmp/usda_sv_check/usda_agriculture_survey_output.csv)
   diff -u statvar_imports/us_usda/agriculture_survey/test_data/usda_agriculture_survey_output.tmcf \
     /tmp/usda_sv_check/usda_agriculture_survey_output.tmcf
   ```

---

## 6. Refresh & Cutover Notes
* **Weekly Auto-Refresh:** Runs Saturday at `10:30 UTC` (`30 10 * * 6`) via Cloud Batch, writing outputs to `gs://datcom-prod-imports/statvar_imports/us_usda/agriculture_survey/USDA_AgricultureSurvey/`.
* **Companion `google3` CL on Cutover:** Because the import path moved from `scripts/us_usda/quickstats/` to `statvar_imports/us_usda/agriculture_survey/`, update:
  * `//depot/google3/datacommons/import/mcf/manifest/us_stats/USDA_AgricultureSurvey.textproto`: update `src_latest_version_file` and `metadata_mcf_url` to `statvar_imports/us_usda/agriculture_survey/USDA_AgricultureSurvey/...` while keeping `mapping_path: "/cns/jv-d/home/datcom/v3_mcf/us_usda/ag_survey/latest/ag.tmcf"` (matching `--output_path=output_files/ag` in `manifest.json`, avoiding any pre-submit Guitar `manifest_checker_test` deadlock; leave the `2000–2023` `historical_data` block untouched).
  * `//depot/google3/datacommons/import/mcf/resolved_mcf/import/USDA_AgricultureSurvey.mcf`: change `processingMethod` from `dcs:CustomScript` to `dcid:StatVarProcessor` and update `dataTransformationLogic` to `https://github.com/datacommonsorg/data/blob/master/statvar_imports/us_usda/agriculture_survey/README.md`.
  * Copy `import_metadata_mcf.mcf` and `historic/` from `gs://datcom-prod-imports/scripts/us_usda/quickstats/USDA_AgricultureSurvey/` to `gs://datcom-prod-imports/statvar_imports/us_usda/agriculture_survey/USDA_AgricultureSurvey/` so Prod validation and AutoCopy references resolve before running the first Prod refresh under the new prefix.
