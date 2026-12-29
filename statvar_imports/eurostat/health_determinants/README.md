# Eurostat Health Determinants (EHIS) — StatVar Processor Imports

This directory contains the StatVar Processor configurations, property-value (PV) maps, StatVar DCID remap tables, validation configs, and regression tests for all six Eurostat European Health Interview Survey (EHIS) health determinants imports:

1. **`EuroStatHealth_AlcoholConsumption`** (`alcohol_consumption/`, 13 Eurostat tables → 3 processor commands)
2. **`EuroStatHealth_BodyMassIndex`** (`bmi/`, 8 Eurostat tables → 1 processor command)
3. **`EuroStatHealth_FruitsAndVegetables`** (`fruits_vegetables/`, 20 Eurostat tables → 9 processor commands)
4. **`EuroStatHealth_PhysicalActivity`** (`physical_activity/`, 18 Eurostat tables → 6 processor commands)
5. **`EuroStatHealth_SocialEnvironment`** (`social_environment/`, 7 Eurostat tables → 3 processor commands)
6. **`EurostatHealth_Tobacco_Consumption`** (`tobacco_consumption/`, 17 Eurostat tables → 6 processor commands)

## Source Data

All 83 source tables are downloaded directly from the Eurostat SDMX 2.1 dissemination bulk endpoint in `SDMX-CSV` format:

```
https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/hlth_ehis_<code>?format=SDMX-CSV&compressed=true
```

- **Download script:** `common/download.py` (with table inventory in `common/import_download_details.py`), invoked as the first step in each import's `scripts` array in `manifest.json`:
  ```bash
  python3 common/download.py \
    --import_name=<import_key> \
    --output_folder=artifacts/<ImportName>/input_files
  ```
- **Coverage:** 32 European countries (`EL` mapped to `country/GRC`, `UK` mapped to `country/GBR`; EU aggregates `EU27_2020`, `EU28`, `EA*`, `EEA`, and `EFTA` are ignored). Survey waves cover `2008` (`de1`–`de10`), `2014`, and `2019`.
- **Units and filtering:** Only `age == 'TOTAL'` rows and valid country observations are kept. All emitted observations have `unit: Percent`, `scalingFactor: 100`, and `measurementMethod: EurostatRegionalStatistics` (overridden to `EurostatRegionalStatistics_LowReliability` for `OBS_FLAG=u` and `EurostatRegionalStatistics_DefinitionDiffers` for `OBS_FLAG=d`).

## Directory Structure

```
statvar_imports/eurostat/health_determinants/
├── manifest.json                           # All 6 import specifications
├── *_provenance.mcf                        # Per-import provenance metadata linked in import_inputs[0].node_mcf
├── eurostat_places_pvmap.csv               # Eurostat aggregate #IgnoreRow entries (paired with util/country_alpha2_pvmap.csv)
├── eurostat_common_pvmap.csv               # Shared dimensions (age filter, sex, education, income, residence, nativity, citizenship, activity limitation, OBS_FLAG)
├── eurostat_statvar_processor_config.csv   # Shared StatVar Processor config (header_rows, default_svobs_pvs, output_columns)
├── common/
│   ├── download.py                         # Stage 1 SDMX-CSV downloader CLI
│   ├── download_test.py                    # Unit tests for common/download.py
│   ├── import_download_details.py          # 83 Eurostat table definitions across all 6 imports
│   └── ignore_*_total_pvmap.csv            # Reusable overlays dropping overlapping TOTAL stratifiers on secondary tables
├── golden_data/
│   ├── golden_observations_Tobacco_Consumption.csv
│   └── golden_summary_report_Tobacco_Consumption.csv
├── validation_config_*.json                # Per-import validation rules (date freshness + Tobacco goldens)
├── alcohol_consumption/                    # PV maps, overlays, remap CSV (84 rows), test_data/, statvar_test_config.json
├── bmi/                                    # PV map, remap CSV (63 rows), test_data/, statvar_test_config.json
├── fruits_vegetables/                      # PV maps, overlays, remap CSV (132 rows), test_data/, statvar_test_config.json
├── physical_activity/                      # PV maps, overlays, test_data/, statvar_test_config.json (0 remap rows needed)
├── social_environment/                     # PV maps, overlays, remap CSV (36 rows), test_data/, statvar_test_config.json
└── tobacco_consumption/                    # PV maps, overlays, tobacco_sk5e_config.json, remap CSV (66 rows), test_data/, statvar_test_config.json
```

## Design Notes

- **Canonical `TOTAL` ownership (zero duplicates):** Multiple Eurostat tables for the same health metric repeat the unstratified `TOTAL` slice. Each metric assigns exactly one canonical owner table (`*e` education tables across Alcohol, BMI [`bm1e`/`de1`], Fruits & Vegetables [`fv1e`], Physical Activity [`pe1e`/`pe2e`/`pe3e`/`pe9e`], and Social Environment [`ss1e`/`ic1e`]; `de3` for 2008 and `sk4u` for `sk4` in Tobacco). Secondary tables drop their `TOTAL` stratifier via `common/ignore_*_total_pvmap.csv` (`bmi:TOTAL` in `fv_bmi_denom_overlay_pvmap.csv`).
- **Grouped commands:** Tables within an import sharing an identical `--pv_map` stack are passed together as comma-separated `--input_data=...` lists to `stat_var_processor.py`, minimizing repeated `stat_vars.mcf` load overhead (28 commands total across all 83 tables).
- **Per-row `OBS_FLAG` mapping:** Each observation's `measurementMethod` reflects its true Eurostat `OBS_FLAG` (`u` → `EurostatRegionalStatistics_LowReliability`, `d` → `EurostatRegionalStatistics_DefinitionDiffers`, empty → `EurostatRegionalStatistics`), without cross-year flag propagation.
- **BMI-stratified denominators (`fv1m`, `fv3m`, `fv7m`, `pe2m`):** These tables compute explicit `measurementDenominator` DCIDs (`dcs:Count_Person[_Female|_Male]_{BMI}`) via `#Eval` using the `SexPrefix` and `BmiVal` helper properties.
- **StatVar DCID remapping:** All 5 imports with StatVars absent from the `stat_vars.mcf` snapshot commit a per-import `--statvar_dcid_remap_csv` file (381 total mappings across Alcohol, BMI, Fruits & Vegetables, Social Environment, and Tobacco; Physical Activity resolves all 819 StatVars directly).
- **Tobacco `sk5e` config override (`tobacco_consumption/tobacco_sk5e_config.json`):** Sets `statvar_diff_config.output_nodes_with_additions: false` so the 12 already-existing `LessThan1Year` (`Y_LT1` → `[- 1 Years]`) StatVars are not re-emitted against legacy graph properties. Remove this override file (and its `--config_file` reference in `manifest.json` and `tobacco_consumption/statvar_test_config.json`) after the first migrated Tobacco production run clears the legacy `YearUpto1` property.

## Prerequisites

- **Python environment:** From the repository root, initialize `.env` with `./run_tests.sh -r` (Python 3.11+ with dependencies from `requirements_all.txt`).
- **Data Commons API key:** Export `DC_API_KEY` when running `stat_var_processor.py` with schema reconciliation or `dc-import genmcf` locally.
- **Schema prerequisite (`EuroStatHealth_BodyMassIndex`):** Before cutting over production to the migrated BMI import, ensure the 63 import-only BMI StatVars (60 EU27 nativity/citizenship and 3 `PreObese` ISCED-97 `TertiaryEducationStageOneOrTertiaryEducationStageTwo`) exist in `third_party/datacommons/schema/stat_vars/`.

## Running Locally & Testing

From the repository root:

1. **Run unit tests for the download module:**
   ```bash
   ./run_tests.sh -p statvar_imports/eurostat/health_determinants/common
   ```
2. **Run all 6 StatVar Processor regression test suites (28 grouped tests covering all 83 tables):**
   ```bash
   .env/bin/python statvar_imports/statvar_imports_test.py \
     --test_root=statvar_imports/eurostat/health_determinants
   ```
3. **Run an import end-to-end (example for `EurostatHealth_Tobacco_Consumption`):**
   ```bash
   cd statvar_imports/eurostat/health_determinants
   ../../../.env/bin/python common/download.py \
     --import_name=tobacco_consumption \
     --output_folder=artifacts/EurostatHealth_Tobacco_Consumption/input_files
   # Then run the stat_var_processor.py commands listed for EurostatHealth_Tobacco_Consumption in manifest.json.
   ```

## Refresh Procedure

All six imports run automatically via Cloud Composer (`autogit`) on weekly UTC schedules defined in `manifest.json`:

| Import | `cron_schedule` | Schedule (UTC) |
| --- | --- | --- |
| `EuroStatHealth_FruitsAndVegetables` | `0 0 * * 3` | Wednesday 00:00 |
| `EurostatHealth_Tobacco_Consumption` | `30 0 * * 3` | Wednesday 00:30 |
| `EuroStatHealth_AlcoholConsumption` | `30 0 * * 4` | Thursday 00:30 |
| `EuroStatHealth_PhysicalActivity` | `0 1 * * 4` | Thursday 01:00 |
| `EuroStatHealth_BodyMassIndex` | `0 1 * * 0` | Sunday 01:00 |
| `EuroStatHealth_SocialEnvironment` | `30 1 * * 0` | Sunday 01:30 |

Each Cloud Batch run executes `common/download.py` followed by the import's grouped `stat_var_processor.py` commands, runs `dc-import genmcf`, diffs against `latest_version.txt`, and runs the default validation rules plus `validation_config_<Import>.json`.

- **First migrated run approval:** The global `check_deleted_records_percent` threshold remains at `0.1%`. On the first migrated run of each import, per-row `OBS_FLAG` cleanup (`LowReliability`/`DefinitionDiffers` → `EurostatRegionalStatistics`, `0.19%`–`2.91%` per import) triggers `VALIDATION`; verify the 1-to-1 `measurementMethod` shift in `differ_summary.json` / `nodes-deleted.mcf` and manually approve that one-time refresh. Subsequent runs with unchanged Eurostat data end in `SKIP`.
