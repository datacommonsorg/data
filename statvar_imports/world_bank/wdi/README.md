# World Bank World Development Indicators (WDI)

Auto-refresh StatVar Processor import (`WorldDevelopmentIndicators`) for the
World Bank's World Development Indicators dataset.

## Source and Dataset Coverage

- **Source:** [World Bank World Development Indicators](https://datacatalog.worldbank.org/dataset/world-development-indicators/)
- **API Endpoints:**
  - Primary per-country CSV ZIP: `http://api.worldbank.org/v2/en/country/{ISO3}?downloadformat=csv`
  - Fallback per-country Excel workbook (used when the CSV ZIP lacks a `_DS2_` WDI file or contains zero numeric observations): `http://api.worldbank.org/v2/en/country/{ISO3}?downloadformat=excel`
- **Indicators / StatVars:** 80 WDI indicator codes mapped to 79 existing Data
  Commons StatisticalVariables across demographics, education, health, child
  malnutrition, labor force, economy (GDP, GNI, expenditure, stocks,
  remittances), energy, emissions, and technology (`SH.XPD.CHEX.PP.CD` in
  `InternationalDollar` and `SH.XPD.CHEX.PC.CD` in `USDollar` share one
  StatVar with distinct units).
- **Places:** 218 ISO 3166 alpha-3 entries listed in `WorldBankCountries.csv`
  (215 standard `country/{ISO3}` mappings plus `XKX -> country/XKS`,
  `WLD -> Earth`, and `CHI -> ChannelIslands`).
- **Temporal coverage:** Annual observations (`YYYY`) from 1960 through the
  latest published year (PV map year headers future-proofed through 2050).
- **Historic frozen data:** Pre-1990 electricity/energy observations (1960–1989,
  `table_mcf_nodes_historical_data.mcf`) and 903 historical observations
  removed by World Bank in July 2026 (`table_mcf_nodes_deleted_rows_07_2026.mcf`)
  are stored as resolved MCF under the import's GCS `historic/` prefix
  (`gs://datcom-prod-imports/statvar_imports/world_bank/wdi/WorldDevelopmentIndicators/historic/`)
  and copied automatically into each version's `historic/genmcf/` directory.
  During cutover from the legacy `scripts/world_bank/wdi/` prefix, ensure both
  MCF files are present under the new `historic/` prefix in dev and prod and
  verify `historic_data_size > 0` in `import_summary.json`.

## Prerequisites

- Repository virtual environment initialized from the repository root
  (`./run_tests.sh -r`).
- Read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` via
  `gcloud` (copied once locally into `artifacts/WorldDevelopmentIndicators/`).
- `DC_API_KEY` exported in the environment for StatVar reconciliation and
  `genmcf` reference checks.

## Working Directory

All import scripts in `manifest.json` run with `statvar_imports/world_bank/wdi`
as the working directory and write all runtime artifacts under
`artifacts/WorldDevelopmentIndicators/` (git-ignored).

## Download and Processing Steps

1. **Download (`download.py`):**
   - Reads the 218 ISO 3166 alpha-3 codes from `WorldBankCountries.csv` and the
     80 configured indicator codes (`KeepIndicator=1`) from `wdi_pvmap.csv`.
   - Fetches each country's CSV ZIP using a shared `requests.Session` with
     per-request timeouts, exponential retry on transient network/429/5xx errors
     (failing immediately on permanent 4xx errors), and structured URL/status
     logging via `util/log_util.py`.
   - Extracts the raw `API_*_DS2_*.csv` file unchanged into
     `artifacts/WorldDevelopmentIndicators/input_files/csv/` via atomic
     temp-file replacement.
   - If the ZIP lacks a `_DS2_` file or yields zero numeric observations, falls
     back to the Excel endpoint, verifies `Content-Disposition` contains `_DS2_`
     when a filename is present, validates non-empty numeric observations on
     sheet `Data`, and writes the raw `.xls` file unchanged to
     `artifacts/WorldDevelopmentIndicators/input_files/xls/`.
   - Fails loudly if any country yields zero numeric observations or matches
     zero configured WDI indicators.
   - Removes stale files from previous runs when downloading the full country
     list.

2. **StatVar Processor (`run.sh`):**
   - Copies `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` fresh via atomic
     temp-file replacement to `artifacts/WorldDevelopmentIndicators/stat_vars.mcf`.
   - Verifies all downloaded files in `input_files/csv/` and `input_files/xls/`
     match expected WDI filename patterns, partitions the sorted per-country CSV
     files into 12 `Country Code`-disjoint batches (so rows sharing
     `(StatVar, observationAbout, observationDate)` always stay in the same
     shard), and runs `tools/statvar_importer/stat_var_processor.py` across up
     to 6 parallel workers (`MAX_WORKERS=6`, configurable for local runs).
   - Conditionally invokes `stat_var_processor.py` with
     `wdi_xls_statvar_processor_config.csv` (`skip_rows=3`, `header_rows=4`,
     `input_xls=Data`, `intermediate_dir=artifacts/WorldDevelopmentIndicators/intermediate`)
     only when `input_files/xls/` contains fallback `.xls`/`.xlsx` files, then
     cleans up temporary directories via an `EXIT` trap.
   - Verifies every launched shard produced non-empty CSV/TMCF outputs with
     matching headers and TMCFs, stages the merged `WorldBank.csv`, shared
     `WorldBank.tmcf`, and any non-empty generated StatVar/schema MCFs (merged
     sorted without comment-header artifacts via `mcf_file_util`), atomically
     publishes them into `artifacts/WorldDevelopmentIndicators/output/`, and
     cleans up temporary shard outputs.
   - **Transformations handled natively in StatVar Processor (no Stage 2
     preprocessing scripts):**
     - `skip_rows` / `header_rows` / `mapped_columns="2,4"` / `merged_cells=0`
       for WDI title rows and trailing empty column.
     - Column-scoped indicator keys (`Indicator Code:<CODE>`) paired with
       `#Filter` (`Allow=KeepIndicator == '1'`) to filter ~1,497 WDI indicators
       to the 80 configured codes without substring collisions or missing-property
       errors.
     - `#Multiply,0.01` on the 29 percentage-as-fraction indicators.
     - `output_precision_digits,10` to preserve 10-decimal precision.
     - Explicit `observationPeriod,P1Y` on 78 indicators and omitted on
       `SP.DYN.TFRT.IN` (`FertilityRate_Person_Female`) and `SP.DYN.LE00.IN`
       (`LifeExpectancy_Person`).
     - `recon_property,"variableMeasured,observationAbout,unit,measurementMethod"`
       so `reconcile_nodes` stays enabled while avoiding DC API lookups on
       numeric observation values.
     - `spell_allow_words,"expensor,gini,olds,renewables"` for 4 canonical KG
       schema terms while keeping `spell_check` enabled.

## Important Files

| File | Purpose |
| --- | --- |
| `manifest.json` | Auto-refresh specification (`WorldDevelopmentIndicators`, schedule `0 11 * * 2`, `import_inputs`, `source_files`, `validation_config_file`). |
| `download.py` | Raw per-country WDI CSV ZIP downloader with conditional Excel `.xls` fallback and fail-loudly validation. |
| `download_test.py` | Hermetic unit tests covering CSV saving, Excel fallback, retries, permanent 4xx handling, soft-404 ZIP checks, and zero-indicator guards. |
| `run.sh` | Sharded StatVar Processor runner (12 CSV batches + conditional Excel fallback) and output merger. |
| `WorldBankCountries.csv` | List of 218 ISO 3166 alpha-3 codes downloaded by `download.py`. |
| `wdi_pvmap.csv` | Schema, `#Filter`, `#Multiply`, SVObs property, and year-header (1960–2050) PV map for all 80 WDI indicators. |
| `wdi_places_pvmap.csv` | 4-row place PV map (`Country Code` ISO3 pattern plus `XKX`, `WLD`, and `CHI` overrides). |
| `wdi_csv_statvar_processor_config.csv` | StatVar Processor config for raw WDI CSV files (`skip_rows=4`, `header_rows=5`). |
| `wdi_xls_statvar_processor_config.csv` | StatVar Processor config for Excel fallback files (`skip_rows=3`, `header_rows=4`, `input_xls=Data`). |
| `provenance.mcf` | Provenance node `dc/base/WorldDevelopmentIndicators` (`processingMethod: dcid:StatVarProcessor`). |
| `validation_config.json` | Custom `SQL_VALIDATOR` date-freshness rule (`check_max_date_freshness`) merged with base validation rules. |
| `statvar_test_config.json` | Hermetic StatVar Processor test config covering both CSV (`Test_WDI_CSV`, all 80 indicators) and Excel (`Test_WDI_XLS`) layouts. |
| `test_data/` | Small representative CSV and Excel sample inputs, shared `existing_stat_vars.mcf`, and expected outputs. |

## Testing

Run from the repository root with `.env` installed:

```bash
export PYTHON_REQUIREMENTS_INSTALLED=true
# Unit tests for download.py
./run_tests.sh -p statvar_imports/world_bank/wdi
# Hermetic StatVar Processor regression tests (CSV and Excel layouts)
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/world_bank/wdi
# Repository lint / formatting check
./run_tests.sh -l
```

## Refresh Procedure

- **Automated schedule:** Runs weekly on Tuesdays at 11:00 UTC (`0 11 * * 2`)
  on the default Cloud Batch machine (`n2-standard-8`, 8 CPUs / 32 GB RAM; no
  `resource_limits` override required).
- **Local end-to-end run** (from `statvar_imports/world_bank/wdi`):
  ```bash
  ../../../.env/bin/python download.py \
    --output_dir=artifacts/WorldDevelopmentIndicators/input_files
  ./run.sh
  ```
- **Validation & historic data notes:**
  - `validation_config.json` checks that active StatVars remain within 3 years
    of the current year (`check_max_date_freshness`).
  - Before the first migrated dev or prod run under
    `statvar_imports/world_bank/wdi/WorldDevelopmentIndicators/`, copy the
    existing baseline and `historic/table_mcf_nodes_historical_data.mcf` from
    the legacy prefix and upload `table_mcf_nodes_deleted_rows_07_2026.mcf` into
    `historic/`, then confirm `historic_data_size > 0` in `import_summary.json`.
  - If World Bank later restores any of the 903 historical observations stored
    in `historic/` (`table_mcf_nodes_deleted_rows_07_2026.mcf`), prune those
    restored rows from `historic/` to avoid duplicate observations between
    `input0` and `historic/`.
