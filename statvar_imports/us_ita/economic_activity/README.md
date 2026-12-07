# US ITA TradeStats Express Merchandise Trade (`US_ITA_Economic_Activity`)

## 1. Overview & Dataset Coverage

- **Source:** U.S. International Trade Administration (ITA) — [TradeStats Express National and State Trade Data](https://www.trade.gov/report/tradestats-express-national-and-state-trade-data)
  - Partner Country Tableau view: https://www.trade.gov/data-visualization/tradestats-express-us-trade-product
  - Product / Geographic Region Tableau view: https://www.trade.gov/data-visualization/tradestats-express-us-trade-products
- **Import Name:** `US_ITA_Economic_Activity`
- **Schedule:** `0 6 * * 1` (weekly on Mondays at 06:00 UTC via `manifest.json`)
- **Time Coverage:** `2009–2025+` (annual series; `download.py` dynamically discovers all available years in the live Tableau export and writes long-format `Year`/`Value` rows mapped dynamically by `us_ita_common_pvmap.csv` without any hardcoded year limit)
- **Flows (`4`):** `Exports`, `Imports`, `Trade Balance`, and `Two-Way Trade`
- **Product Categories (`34` NAICS-3 slices):** `0--All Merchandise` plus 33 NAICS-3 product categories (mapped across 35 product rows because `920` and `930` both map to `NAICS/453310` Used or Second-Hand Merchandise; `NAICS/511` Publishing Industries covers `2009–2011` and `NAICS/115` Agriculture & Forestry Support Activities starts in `2022`)
- **Places (`247` unique Data Commons DCIDs):**
  - Country table (`us_ita_country_*.csv`): `236` places (`235` countries/territories/historical entities + `dcid:Earth` for `World`; non-geographic `Transshipments` rows are ignored)
  - Geographic Region table (`us_ita_geo_region_*.csv`): `12` places (`11` world regions + `dcid:Earth` for `World`)
- **StatisticalVariables (`136` total):** `4` flows × `34` NAICS categories — all `136` resolve to existing canonical StatVars in Data Commons (`dc/base/Schema`), with unit `USDollar`

---

## 2. Directory Layout & Key Files

| File / Directory | Purpose |
| :--- | :--- |
| `manifest.json` | Import automation specification (`US_ITA_Economic_Activity`), scripts, `import_inputs`, `source_files`, `validation_config_file`, and `cron_schedule` |
| `validation_config.json` | Custom `SQL_VALIDATOR`, `UNIT_CONSISTENCY_CHECK`, and `MIN_VALUE_CHECK` rules merged with `tools/import_validation/validation_config.json` |
| `download.py` | Downloads the 8 raw ITA long-format CSVs (4 flows × `{country, geo_region}`) from embedded Tableau VizQL dashboards |
| `download_test.py` | Hermetic unit tests for `download.py` (`Mock`-based VizQL session, retry/backoff, soft-404, CSV parsing, and atomic write tests) |
| `us_ita_common_pvmap.csv` | Shared PV map for trade flows (`measuredProperty`), NAICS-3 products, `Millions of USD` → `USDollar` (`#Multiply: 1000000`), and dynamic `Year`/`Value` columns |
| `us_ita_places_pvmap.csv` | Curated place mapping (`252` `observationAbout` entries using `dcid:` prefixes, plus `transshipments,#ignore`) |
| `us_ita_country_metadata.csv` | `stat_var_processor.py` metadata config for `us_ita_country` (`mapped_columns,4`, `recon_property,variableMeasured`) |
| `us_ita_geo_region_metadata.csv` | `stat_var_processor.py` metadata config for `us_ita_geo_region` (`mapped_columns,5`, `recon_property,variableMeasured`) |
| `statvar_remap.csv` | `28` StatVar DCID overrides (4 flows × 7 NAICS codes) mapping generated DCIDs onto canonical existing Data Commons StatVars |
| `test_data/` | Sample fixtures (`{country,geo_region}_sample_{input.csv,output.csv,output.tmcf}`) verifying PV mapping, places, and remaps |
| `README.md` | This documentation |
| `source_files/`, `output/`, `counters/` | Runtime-generated directories (raw downloads, processed CSV/TMCF/MCF files, processor counters; excluded from committed source) |

---

## 3. Prerequisites & Working Directory

- **Python:** Python `3.11+` using the repository virtual environment (`.env`, created via `./run_tests.sh -r` or `uv pip install -r requirements_all.txt`)
- **Java:** Required only when running `import-automation/executor/scripts/run_import_tool.sh` (`dc-import` `lint` / `genmcf`)
- **API Key (optional locally):** Set `DC_API_KEY` if running `stat_var_processor.py` locally with live `--existing_statvar_mcf` / schema reconciliation lookups enabled, or `dc-import` with existence checks enabled (`-e=true`)
- **Working Directory:** Commands in Section 4 assume your shell is in `statvar_imports/us_ita/economic_activity/` unless noted otherwise.

---

## 4. Download & Processing Pipeline

### Stage 1: Download Raw Data (`download.py`)

```bash
python3 download.py --output_dir=source_files
```

- **Why a custom downloader is required (`util/download_util.py` cannot be used):** ITA TradeStats Express serves its tables through embedded Tableau Server workbooks rather than static CSV URLs. `download.py` maintains a persistent `requests.Session` (needed for Tableau VizQL sticky session cookies across `startSession` → `bootstrapSession` → `commands/tabdoc` calls) and submits `application/x-www-form-urlencoded` form payloads. Using `util/download_util.py` fails because `request_url()` is stateless, sends JSON bodies, and enables global `requests_cache`, while `download_util_script.py` only handles single-file `GET` requests.
- **Reliability & safety behavior:** Discovers embedded Tableau `<iframe>` URLs dynamically from the `trade.gov` pages, discovers future years automatically from the Tableau export, validates HTTP status and soft-404 bodies, retries transient failures with exponential backoff, and publishes all 8 CSVs atomically into `source_files/` (`us_ita_{country,geo_region}_{exports,imports,trade_balance,two_way_trade}.csv`).

### Stage 2: Transform to Clean CSV & TMCF (`stat_var_processor.py`)

Country tables (`413,318` observations across `236` places and `136` StatVars in `2009–2025`):

```bash
../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=source_files/us_ita_country_*.csv \
  --pv_map=us_ita_common_pvmap.csv,us_ita_places_pvmap.csv \
  --config_file=us_ita_country_metadata.csv \
  --statvar_dcid_remap_csv=statvar_remap.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output/us_ita_country \
  --output_counters=counters/us_ita_country_counters.csv
```

Geographic region tables (`26,205` observations across `12` places and `136` StatVars in `2009–2025`):

```bash
../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=source_files/us_ita_geo_region_*.csv \
  --pv_map=us_ita_common_pvmap.csv,us_ita_places_pvmap.csv \
  --config_file=us_ita_geo_region_metadata.csv \
  --statvar_dcid_remap_csv=statvar_remap.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output/us_ita_geo_region \
  --output_counters=counters/us_ita_geo_region_counters.csv
```

*(Note: Both processor invocations are identical to those configured in `manifest.json`. Running locally without GCS access or `DC_API_KEY` quota can omit `--existing_statvar_mcf` or set `recon_lookup_api,False` in temporary config flags if needed.)*

#### Transformations, Filtering & Mapping Beyond Basic Schema Mapping
- **Unit scaling:** Converts ITA source values from `Millions of USD` to exact dollars (`unit: USDollar`) via `#Multiply: 1000000` in `us_ita_common_pvmap.csv`.
- **Non-numeric placeholders:** Literal `%null%` placeholders in the raw Tableau tables are retained verbatim in the long-format `source_files/` CSVs and dropped by `stat_var_processor.py` rather than converted to `0` (truly blank Tableau cells are omitted when emitting long-format `(Year, Value)` rows).
- **Non-geographic row filtering:** `Transshipments` rows in the country CSVs are explicitly excluded with `#ignore` in `us_ita_places_pvmap.csv`.
- **Place DCID prefixing:** All `observationAbout` entries in `us_ita_places_pvmap.csv` use explicit `dcid:` prefixes so `stat_var_processor.py`'s `is_place_dcid()` check accepts continent/region DCIDs without slashes (`Earth`, `africa`, `Caribbean`, etc.) and `undata-geo/G00151000`.
- **StatVar remapping (`statvar_remap.csv`):** Remaps `28` generated StatVar DCIDs (covering NAICS `115`, `323`, `335`, `423930`, `453310`, `980`, and `990` across all 4 flows) onto the existing canonical Data Commons StatVars. Note that Two-Way Trade StatVars use `measuredProperty: twoWayTrade` (capital `W`) matching `dc/base/Schema`.
- **Shared `World` (`dcid:Earth`) rows:** `World` appears identically in both country and geo-region source tables (`2,204` observations across 4 flows × 34 StatVars) and deduplicates cleanly on observation `dcid` during `dc-import genmcf`.

---

## 5. Validation & Diff Notes

### Validation Rules (`validation_config.json`)
`manifest.json` sets `"validation_config_file": "validation_config.json"`, which merges with `tools/import_validation/validation_config.json` (preserving global defaults such as `DELETED_RECORDS_PERCENT` <= `0.1%`, `EMPTY_IMPORT_CHECK`, `MISSING_REFS_COUNT` = `0`, and `LINT_ERROR_COUNT` = `0`) and adds three import-specific checks:
1. **`check_statvar_count_and_date_freshness` (`SQL_VALIDATOR`):** Confirms all `136` StatVars are present, all `132` active StatVars share the same latest year within the expected annual lag (`>= current year - 2`), and the `4` discontinued `NAICS/511` (`PublishingIndustriesExceptInternet`) StatVars retain history through `2011`.
2. **`check_unit_consistency` (`UNIT_CONSISTENCY_CHECK`):** Confirms every StatVar uses the same unit (`USDollar`).
3. **`check_non_negative_trade_flows` (`MIN_VALUE_CHECK`):** Verifies zero negative values across `Annual_Exports_*`, `Annual_Imports_*`, and `Annual_TwoWayTrade_*` (`TradeBalance` is excluded since deficits are negative).

### Initial Baseline Diff Notes (vs. 2024 CNS Snapshot)
When comparing this automated pipeline against the legacy 2024 CNS snapshot (`/cns/jv-d/home/datcom/v3_mcf/us_ita/US_ITA/nodes.mcf-*`), a one-time initial deletion rate above `0.1%` is expected:
- **Retiring `17` orphaned slash StatVars (`~89.6%` of deletions):** Legacy `NAICS/<code>_Country/USA` StatVars migrate onto canonical `dc/base/Schema` IDs with zero data loss.
- **Precision upgrade:** Old CNS values were rounded to whole millions (`000000`); the automated pipeline retains full 6-decimal precision from ITA (e.g., `18,503,000,000` → `18,502,659,274`), alongside official ITA revisions to preliminary 2021–2022 numbers and new `2023–2025` observations.
- **Upstream 2021–2022 ITA gaps (`~10.4%` of deletions) & `country/ANT` (`9` rows):** Blank/`%null%` cells in ITA's 2021–2022 portal tables (mostly prior `0` values) and post-2011 blanks for dissolved `Netherlands Antilles` (`country/ANT`) account for the remaining deletions.
- Because future annual refreshes against this baseline should not delete > `0.1%` of observations, `validation_config.json` keeps `DELETED_RECORDS_PERCENT` at the default `0.1%`; approve the initial migration refresh manually rather than raising the threshold permanently.

### Running `dc-import` & Validation Locally

From `statvar_imports/us_ita/economic_activity/`:

```bash
# 1. Generate resolved MCF & report.json / summary_report.csv
../../../import-automation/executor/scripts/run_import_tool.sh genmcf \
  -o=output/dc_generated \
  output/us_ita_country.tmcf output/us_ita_country.csv

../../../import-automation/executor/scripts/run_import_tool.sh genmcf \
  -o=output/dc_generated_region \
  output/us_ita_geo_region.tmcf output/us_ita_geo_region.csv
```

From the repository root (`data/`):

```bash
# 2. Merge default + import validation configs, then validate both genmcf outputs
# (pass --differ_output=statvar_imports/us_ita/economic_activity/output/differ
#  if checking deleted-record thresholds against an import_differ run)
.env/bin/python3 - << 'EOF'
from tools.import_validation.validation_config import merge_and_save_config
merge_and_save_config(
    "tools/import_validation/validation_config.json",
    "statvar_imports/us_ita/economic_activity/validation_config.json",
    "/tmp/us_ita_val",
)
EOF

.env/bin/python3 -m tools.import_validation.runner \
  --validation_config=/tmp/us_ita_val/merged_validation_config.json \
  --stats_summary=statvar_imports/us_ita/economic_activity/output/dc_generated/summary_report.csv \
  --lint_report=statvar_imports/us_ita/economic_activity/output/dc_generated/report.json \
  --validation_output=/tmp/us_ita_val/us_ita_country_validation.json

.env/bin/python3 -m tools.import_validation.runner \
  --validation_config=/tmp/us_ita_val/merged_validation_config.json \
  --stats_summary=statvar_imports/us_ita/economic_activity/output/dc_generated_region/summary_report.csv \
  --lint_report=statvar_imports/us_ita/economic_activity/output/dc_generated_region/report.json \
  --validation_output=/tmp/us_ita_val/us_ita_geo_region_validation.json
```

*(Run `tools/import_differ/import_differ.py --runner_mode=native` when comparing against a prior `genmcf` version directory; note that legacy 2024 CNS MCFs serialized `unit: "USDollar"` instead of `unit: dcid:USDollar`, so comparing directly against the 2024 dump requires normalizing `unit` first.)*

---

## 6. Testing

Run the Python unit tests from the repository root (`data/`):

```bash
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -p statvar_imports/us_ita
```

Verify the `test_data/` processor fixtures from `statvar_imports/us_ita/economic_activity/` (outputs written to `/tmp/` so no runtime files dirty the tree):

```bash
../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=test_data/country_sample_input.csv \
  --pv_map=us_ita_common_pvmap.csv,us_ita_places_pvmap.csv \
  --config_file=us_ita_country_metadata.csv \
  --statvar_dcid_remap_csv=statvar_remap.csv \
  --output_path=/tmp/country_sample_check

../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=test_data/geo_region_sample_input.csv \
  --pv_map=us_ita_common_pvmap.csv,us_ita_places_pvmap.csv \
  --config_file=us_ita_geo_region_metadata.csv \
  --statvar_dcid_remap_csv=statvar_remap.csv \
  --output_path=/tmp/geo_region_sample_check
```

---

## 7. Refresh Procedure

- **Automated refresh:** Executed on Cloud Batch according to `manifest.json` (`0 6 * * 1`), which downloads fresh ITA CSVs via `download.py`, runs both `stat_var_processor.py` commands, generates resolved MCF via `dc-import genmcf`, and runs `validation_config.json` merged with `tools/import_validation/validation_config.json`.
- **Manual refresh:** From `statvar_imports/us_ita/economic_activity/`, run Stage 1 (`download.py --output_dir=source_files`), run both Stage 2 `stat_var_processor.py` commands, and generate `output/dc_generated` + `output/dc_generated_region` with `dc-import genmcf`. In `counters/*.csv`, expect `252` `1:process_input_warning-svobs-missing-place` warnings on full country data (`12` on the `test_data/` fixture; `0` for `geo_region`) and `1:process_input_ignored-svobs-pvs = 42` (`2` on the `test_data/` fixture) due to intentionally ignored `Transshipments` rows (`us_ita_places_pvmap.csv`); confirm no real places were dropped by checking `1:process_input_ignored-svobs-pvs` and the place counts in `summary_report.csv` / `counters/*.csv` (`236` places for country, `12` for geo-region). Finally, from the repository root (`data/`), merge the default and import validation configs and run `.env/bin/python3 -m tools.import_validation.runner` for both `output/dc_generated` and `output/dc_generated_region` to verify all checks pass.
