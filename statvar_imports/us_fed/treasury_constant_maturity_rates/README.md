# U.S. Federal Reserve Treasury Constant Maturity Rates (`USFed_ConstantMaturityRates`)

Daily U.S. Treasury nominal constant maturity interest rates from the Federal Reserve Statistical Release H.15, processed with StatVar Processor.

## Source & Dataset Coverage

- **Source:** Board of Governors of the Federal Reserve System — [Selected Interest Rates (Daily) - H.15](https://www.federalreserve.gov/releases/h15/)
- **Download endpoint:** Federal Reserve Data Download Program (`rel=H15`, package `bf17364827e38702b42a58cf8eaa3f78`, CSV format, series-as-columns layout)
- **Geographic coverage:** United States (`country/USA`)
- **Temporal coverage:** Daily business days from `1962-01-02` to present (series start dates vary by maturity; for example, 1-month Treasury bill starts `2001-07-31`, 3- and 6-month start `1981-09-01`, 2-year starts `1976-06-01`, 7-year starts `1969-07-01`, 30-year starts `1977-02-15`)
- **Cadence:** Daily auto-refresh (`15 3 * * *`)
- **Variables (11 StatisticalVariables, unit `Percent`, `measurementMethod: ConstantMaturityRate`):**
  - `InterestRate_TreasuryBill_1Month` (`RIFLGFCM01_N.B`)
  - `InterestRate_TreasuryBill_3Month` (`RIFLGFCM03_N.B`)
  - `InterestRate_TreasuryBill_6Month` (`RIFLGFCM06_N.B`)
  - `InterestRate_TreasuryBill_1Year` (`RIFLGFCY01_N.B`)
  - `InterestRate_TreasuryNote_2Year` (`RIFLGFCY02_N.B`)
  - `InterestRate_TreasuryNote_3Year` (`RIFLGFCY03_N.B`)
  - `InterestRate_TreasuryNote_5Year` (`RIFLGFCY05_N.B`)
  - `InterestRate_TreasuryNote_7Year` (`RIFLGFCY07_N.B`)
  - `InterestRate_TreasuryNote_10Year` (`RIFLGFCY10_N.B`)
  - `InterestRate_TreasuryBond_20Year` (`RIFLGFCY20_N.B`)
  - `InterestRate_TreasuryBond_30Year` (`RIFLGFCY30_N.B`)

## Prerequisites

- Python environment configured from the `datacommonsorg/data` repository root (`.env/` via `./run_tests.sh` or executor dependencies).
- Network access to `https://www.federalreserve.gov`.
- Access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` (or a local copy passed via `--existing_statvar_mcf`) and `DC_API_KEY` when running `stat_var_processor.py` with Data Commons API lookups.
- **Schema prerequisite (for production cutover):** All 11 `InterestRate_Treasury{Bill,Note,Bond}_{N}{Month|Year}` `StatisticalVariable` definitions must exist in the Data Commons schema (`dc/base/Schema`) as part of production cutover, because `stat_var_processor.py` runs with default `output_only_new_statvars=True` and omits StatVars already present in the live Knowledge Graph.

## Working Directory

Run all commands below from this import directory:

```bash
cd statvar_imports/us_fed/treasury_constant_maturity_rates
```

All generated files are written under `artifacts/USFed_ConstantMaturityRates/`, which is ignored by Git (`statvar_imports/.gitignore`).

## Download & Processing Steps

This import has **no custom preprocessing stage**: `stat_var_processor.py` reads the raw downloaded H.15 CSV directly. `download.py` performs download-time soft-404, expected-series-column, and minimum-row-count truncation checks before atomically publishing `FRB_H15.csv`, while post-processing data and freshness checks live in `validation_config.json`.

1. **Download raw source CSV** (`download.py`):
   ```bash
   python3 download.py --output_dir=artifacts/USFed_ConstantMaturityRates/input_files
   ```
   - Fetches `FRB_H15.csv` unchanged via `util/download_util.py` (`User-Agent: Python-Pandas`, 60 s timeout, 3 retries).
   - Performs soft-404, expected 11-series column header, and minimum-row-count truncation validation (`Time Period` matched case-insensitively and all 11 `RIFLGFC*_N.B` codes in row 6, `>= 1,000` data rows) before atomically publishing to `artifacts/USFed_ConstantMaturityRates/input_files/FRB_H15.csv`.

2. **Process with StatVar Processor** (`tools/statvar_importer/stat_var_processor.py`):
   ```bash
   python3 ../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/USFed_ConstantMaturityRates/input_files/FRB_H15.csv \
     --pv_map=treasury_constant_maturity_rates_pvmap.csv \
     --config_file=treasury_constant_maturity_rates_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/USFed_ConstantMaturityRates/output/treasury_constant_maturity_rates \
     --output_counters=artifacts/USFed_ConstantMaturityRates/counters/treasury_constant_maturity_rates_counters.csv
   ```
   - `treasury_constant_maturity_rates_statvar_processor_config.csv` skips the 5 metadata rows (`skip_rows=5`), uses row 6 (`header_rows=6`, `mapped_rows=6`) containing the Federal Reserve series codes (`RIFLGFC*_N.B`) as column headers, and writes `treasury_constant_maturity_rates.csv` and `treasury_constant_maturity_rates.tmcf`.
   - `treasury_constant_maturity_rates_pvmap.csv` maps each series code to its explicit `variableMeasured` DCID (`InterestRate_Treasury{Bill,Note,Bond}_{N}{Month|Year}`), `populationType`, and `maturity`, with shared `DEFAULT_PV` defaults (`observationAbout=country/USA`, `measuredProperty=interestRate`, `measurementMethod=ConstantMaturityRate`, `unit=Percent`). Non-numeric `ND` holiday cells are automatically dropped by `{Number}` matching.

## Validation

`validation_config.json` extends the repository default validation rules with:

- `check_date_freshness` (`SQL_VALIDATOR`): verifies all 11 StatVars have `MaxDate` within 14 days of the run date.
- `check_goldens_summary_report` (`GOLDENS_CHECK`): verifies all 11 StatVars, place counts, start dates, units, and measurement methods against `golden_data/golden_summary_report.csv`.
- `check_goldens_output_csv` (`GOLDENS_CHECK`): verifies `country/USA` is present in the output CSV against `golden_data/golden_observations.csv`.

## Important Files

- `manifest.json`: auto-refresh manifest specification for `USFed_ConstantMaturityRates`.
- `download.py` / `download_test.py`: raw H.15 downloader and hermetic unit tests.
- `treasury_constant_maturity_rates_pvmap.csv`: StatVar Processor PV map for the 11 series.
- `treasury_constant_maturity_rates_statvar_processor_config.csv`: StatVar Processor metadata config.
- `provenance.mcf`: provenance MCF (`processingMethod: dcid:StatVarProcessor`).
- `validation_config.json`: import-specific validation rules.
- `golden_data/golden_summary_report.csv`, `golden_data/golden_observations.csv`: golden validation fixtures.
- `statvar_test_config.json` and `test_data/`: StatVar Processor import test fixtures covering all 11 series, zero boundary values, and holiday `ND` rows.

## Testing

Run from the `datacommonsorg/data` repository root:

```bash
# Downloader unit tests
./run_tests.sh -p statvar_imports/us_fed/treasury_constant_maturity_rates

# Lint / formatting check
./run_tests.sh -l

# StatVar Processor import test
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_fed/treasury_constant_maturity_rates
```

## Refresh Procedure

- **Automated:** Runs daily via Cloud Batch / Airflow on `cron_schedule: "15 3 * * *"` using default machine resources (`n2-standard-8`, 8 vCPU / 32 GiB RAM).
- **Manual / Dev Verification:** Run from the repository root:
  ```bash
  import-automation/executor/run_import.sh \
    -p datcom-infosys-dev \
    -d executor-$USER \
    -i USFed_ConstantMaturityRates \
    statvar_imports/us_fed/treasury_constant_maturity_rates/manifest.json \
    -batch
  ```
