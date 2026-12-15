# US CDC PRAMS Maternal and Child Health Indicators (`US_CDC_PRAMS`)

Imports the **Pregnancy Risk Assessment Monitoring System (PRAMS) Maternal and
Child Health (MCH) Indicators** dataset published by the US Centers for Disease
Control and Prevention (CDC) into Data Commons using the StatVar Processor.

## Source & Access

- **Landing page:**
  [CDC PRAMS MCH Indicators by Site](https://www.cdc.gov/prams/php/data-research/mch-indicators-by-site.html)
- **Source workbook (example):**
  `https://www.cdc.gov/prams/media/files/2024/08/PRAMS-MCH-Indicators-2016-2022-508.xlsx`
  (discovered dynamically from the landing page by `download.py`).
- **Authentication / API keys:** None required for source download.

## Dataset Coverage

- **Geography:** 50 PRAMS reporting jurisdictions across 4 place types:
  - National aggregate (`country/USA` from `Sites aggregated*` / `All Sites`)
  - 45 US states plus District of Columbia (`geoId/11`) and New York State (`geoId/36`)
  - 1 city: New York City (`geoId/3651000`)
  - 2 US territories: Puerto Rico (`geoId/72`) and Northern Mariana Islands (`geoId/69`)
  - Additional US states and territories are proactively mapped in `cdc_prams_places_pvmap.csv` for future PRAMS participation.
- **Temporal coverage:** Annual observations from `2016` through `2022` (7 years; `cdc_prams_pvmap.csv` pre-populates year keys through `2035` for automatic refreshes).
- **StatisticalVariables (168 total = 42 base indicators × 4 stat types):**
  - 14 indicator topics: Nutrition (1), Pre-Pregnancy Weight (3), Substance Use — Tobacco & Other (7), Intimate Partner Violence (2), Depression (3), Health Care Services & Oral Health (5), Pregnancy Intention (4), Postpartum Family Planning (5), Health Insurance One Month Before Pregnancy (3), Health Insurance for Prenatal Care (3), Health Insurance Postpartum (3), Infant Sleep Practices (1), and Breastfeeding Practices (2).
  - 4 `statType`s per indicator (`populationType: LiveBirthPregnancyEvent`, `measuredProperty: count`):
    - `sampleSize` (no `measurementDenominator`, no `scalingFactor`)
    - `measuredValue` (`measurementDenominator: Count_BirthEvent_LiveBirth`, `scalingFactor: 100`)
    - `confidenceIntervalLowerLimit` (`measurementDenominator: Count_BirthEvent_LiveBirth`, `scalingFactor: 100`)
    - `confidenceIntervalUpperLimit` (`measurementDenominator: Count_BirthEvent_LiveBirth`, `scalingFactor: 100`)
  - **Total observations (2016–2022 baseline):** `45,524`.
  - The 42 unweighted numerator (`n (Numerator) Unweighted Frequency`) sub-columns are intentionally ignored via `value,{Number},#ignore` in `cdc_prams_pvmap.csv`, matching production scope and preventing merged Row 4 header properties from leaking into row-level PVs.
  - The 1-column `Footnotes` sheet is automatically skipped by StatVar Processor's default `input_min_columns_per_row=2`.

## Prerequisites & Working Directory

1. Create and activate the repository Python environment from the repo root:
   ```bash
   ./run_tests.sh -r
   source .env/bin/activate
   ```
2. Run all import commands below from this import directory:
   `statvar_imports/cdc_prams/`.

## Download & Processing Steps

No custom pre-processing script or custom Python validation script is used.
`download.py` saves the raw CDC Excel workbook unchanged, and
`stat_var_processor.py` performs the entire tabular-to-SVObs transformation
directly from `.xlsx`.

1. **Download the raw workbook** into `artifacts/US_CDC_PRAMS/input_files/`:
   ```bash
   python3 download.py --download_directory=artifacts/US_CDC_PRAMS
   ```
2. **Run the StatVar Processor:**
   ```bash
   python3 ../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/US_CDC_PRAMS/input_files/*.xlsx \
     --pv_map=cdc_prams_pvmap.csv,cdc_prams_places_pvmap.csv \
     --config_file=cdc_prams_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --intermediate_dir=artifacts/US_CDC_PRAMS/intermediate \
     --output_path=artifacts/US_CDC_PRAMS/output/PRAMS \
     --output_counters=artifacts/US_CDC_PRAMS/counters/PRAMS_counters.csv
   ```
   - All 168 StatVars already exist in `datacommonsorg/schema` (`cdc_stat_vars.mcf`) and `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`, so all 168 production DCIDs are reused automatically with zero remap rows.
   - Outputs land under gitignored `artifacts/US_CDC_PRAMS/output/` (`PRAMS.csv`, `PRAMS.tmcf`) and `artifacts/US_CDC_PRAMS/counters/PRAMS_counters.csv`.
3. **Optional local GenMCF & validation check:**
   ```bash
   ../../import-automation/executor/scripts/run_import_tool.sh \
     -o artifacts/US_CDC_PRAMS/input0/genmcf genmcf \
     artifacts/US_CDC_PRAMS/output/PRAMS.tmcf \
     artifacts/US_CDC_PRAMS/output/PRAMS.csv
   PYTHONPATH=../.. python3 -m tools.import_validation.runner \
     --validation_config=validation_config.json \
     --stats_summary=artifacts/US_CDC_PRAMS/input0/genmcf/summary_report.csv \
     --lint_report=artifacts/US_CDC_PRAMS/input0/genmcf/report.json \
     --validation_output=artifacts/US_CDC_PRAMS/input0/validation/validation_output.csv
   ```

## Important Files

| File | Purpose |
| :--- | :--- |
| `download.py` | Dynamically discovers the latest multi-year PRAMS `.xlsx` URL from CDC, validates ZIP/XLSX magic bytes and size, and saves the raw workbook atomically. |
| `download_test.py` | Hermetic unit tests for `download.py`. |
| `cdc_prams_pvmap.csv` | Lowercase PV map covering Row 1 year keys (`2016`–`2035`), Row 3 insurance topic keys (`{InsuranceVal}`), Row 4 indicator keys (all 42 indicators), and Row 5 subheaders (including `value,{Number},#ignore` on unweighted numerators). |
| `cdc_prams_places_pvmap.csv` | Lowercase US place name mappings for all 50 states, DC, NYC, NY State, territories, and `Sites aggregated*` / `All Sites` (`country/USA`). |
| `cdc_prams_statvar_processor_config.csv` | StatVar Processor metadata and non-default layout settings (`header_rows=5`, `mapped_columns=1`, explicit `output_columns`). |
| `manifest.json` | Cloud Batch auto-refresh specification (`US_CDC_PRAMS`, weekly Thursday schedule `0 0 * * 4`). |
| `validation_config.json` | Import-specific validation rules (`MaxDate >= 2022` freshness SQL check and `MAX_DATE_CONSISTENT`). |
| `statvar_test_config.json` | Hermetic StatVar Processor regression test config run by `statvar_imports/statvar_imports_test.py`. |
| `test_data/` | Compact 3-sheet / 4-row sample workbook (`PRAMS_input.xlsx` covering all 168 StatVars, all 4 place types, `Footnotes`, `0`, and blank cells), shared `existing_stat_vars.mcf` (used as both `--existing_statvar_mcf` and expected StatVar MCF), and expected SVP CSV/TMCF outputs (`PRAMS_output.csv`, `PRAMS_output.tmcf`). |

## Testing & Regenerating Fixtures

- **Unit tests and lint (from repo root):**
  ```bash
  ./run_tests.sh -p statvar_imports/cdc_prams
  ./run_tests.sh -l
  ```
- **Hermetic StatVar Processor regression test (from repo root):**
  ```bash
  python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/cdc_prams
  ```
- **Regenerate `test_data/` expected outputs (from repo root):**
  ```bash
  python3 tools/statvar_importer/stat_var_test_runner.py \
    --test_config=statvar_imports/cdc_prams/statvar_test_config.json \
    --quiet --keep_temp_dir --test_output=/tmp/prams_test.json
  ```

## Refresh Procedure

- **Schedule:** Automated weekly on Thursday at 00:00 UTC (`0 0 * * 4`) via Cloud Batch (`n2-standard-8` default machine).
- **Annual CDC releases:** When CDC publishes a new consolidated multi-year workbook (e.g., `PRAMS-MCH-Indicators-2016-2023-508.xlsx`), `download.py` automatically discovers the higher year range and `stat_var_processor.py` ingests all year sheets without hardcoded year sheet filters.
- **Validation updates:** After a newer annual release is ingested, optionally raise the `MaxDate >= 2022` floor in `validation_config.json` to match the new latest release year.
