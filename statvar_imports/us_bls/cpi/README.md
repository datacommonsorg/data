# U.S. Bureau of Labor Statistics Consumer Price Index (`BLS_CPI`)

Imports monthly U.S. headline Consumer Price Index (CPI) series from the U.S.
Bureau of Labor Statistics (BLS) into Data Commons using StatVar Processor.

## About the Dataset

- **Source:** U.S. Bureau of Labor Statistics — Consumer Price Index
  (<https://www.bls.gov/cpi/>, <https://www.bls.gov/cpi/data.htm>)
- **Raw flat files:**
  - CPI-U (All Urban Consumers): `https://download.bls.gov/pub/time.series/cu/cu.data.1.AllItems`
  - CPI-W (Urban Wage Earners and Clerical Workers): `https://download.bls.gov/pub/time.series/cw/cw.data.1.AllItems`
  - C-CPI-U (Chained CPI for All Urban Consumers): `https://download.bls.gov/pub/time.series/su/su.data.1.AllItems`
- **Documentation:**
  - Series catalogs:
    - <https://download.bls.gov/pub/time.series/cu/cu.series>
    - <https://download.bls.gov/pub/time.series/cw/cw.series>
    - <https://download.bls.gov/pub/time.series/su/su.series>
  - CPI Handbook of Methods: <https://www.bls.gov/opub/hom/cpi/>
- **License:** Public domain (<https://www.bls.gov/bls/linksite.htm>)

### Coverage

Only U.S. national (`country/USA`) monthly All-Items Not Seasonally Adjusted
headline series are imported:

| Input | Series ID | Description | StatVar DCID | Measurement Method | Unit | Auto-Refresh Date Range |
| --- | --- | --- | --- | --- | --- | --- |
| `cpi_u` | `CUUR0000SA0` | CPI for All Urban Consumers, All Items (Not Seasonally Adjusted) | `dc/x6l3mg60hpe7c` | `BLSUnchained` | `IndexPointBasePeriod1982To1984Equals100` | `1947-01` – present |
| `cpi_w` | `CWUR0000SA0` | CPI for Urban Wage Earners and Clerical Workers, All Items (Not Seasonally Adjusted) | `dc/e4cm4rj4d5fyc` | `BLSUnchained` | `IndexPointBasePeriod1982To1984Equals100` | `1947-01` – present |
| `c_cpi_u` | `SUUR0000SA0` | Chained CPI for All Urban Consumers, All Items (Not Seasonally Adjusted) | `dc/x6l3mg60hpe7c` | `BLSChained` | `IndexPointBasePeriodDecember1999Equals100` | `1999-12` – present |

**Historical data (1913–1946):** Monthly CPI-U and CPI-W observations from
`1913-01` through `1946-12` are retained as frozen historical MCF in GCS under
the import's `historic/` folder and ingested automatically alongside each
refresh. Auto-refresh filters `year > 1946` (`#FilterYear`) to avoid duplicating
those historical observations.

## Prerequisites & Working Directory

- Python virtualenv initialized from the repository root (`./run_tests.sh -r`,
  which installs `absl-py`, `curl_cffi`, `frozendict`, and `retry` from
  `import-automation/executor/requirements.txt`).
- `DC_API_KEY` exported in the environment when running `stat_var_processor.py`
  with reconciliation or running `dc-import genmcf`.
- `gcloud` read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`
  when running with `--existing_statvar_mcf`.
- **Working directory:** Run import commands from `statvar_imports/us_bls/cpi/`
  (matches how the import automation executor runs `manifest.json` scripts).
  Run repository test/lint scripts from the repository root.

## Pipeline & Important Files

There is no custom preprocessing or custom validation script; all
transformation, filtering, and validation are handled declaratively by
`stat_var_processor.py` and `validation_config.json`.

| File | Purpose |
| --- | --- |
| `download.py` | Downloads the 3 raw BLS tab-delimited files unchanged to `artifacts/BLS_CPI/input_files/`. Uses `curl_cffi` (`impersonate="chrome124"`) because `download.bls.gov` returns HTTP 403 to standard `requests` TLS fingerprints. Implements request timeouts, selective retries on HTTP `429`/`5xx` and transient network errors (fast-fail on `4xx`), atomic temp-file writes, per-URL HTTP method/status/outcome logging, and empty/HTML soft-404/header-only validation. |
| `download_test.py` | Unit tests for `download.py` covering success, atomic writes, transient retries, permanent `4xx` fast-fail, timeouts, status logging on HTTP 200 validation failures, and soft-404/header-only rejection. |
| `bls_cpi_common_pvmap.csv` | Shared PV map setting `DEFAULT_PV` (`country/USA`, `ConsumerGoodsAndServices`, `consumerPriceIndex`, `BLSSeasonallyUnadjusted`), `SeriesId`/`Year`/`Month` local variables, `#ignore` for annual (`m13`) and semi-annual (`s01`–`s03`) periods, `{Year}-{Month}` date assembly, and `#FilterYear` (`int(Year) > 1946`). |
| `cpi_u_pvmap.csv` | Series-specific `DEFAULT_PV` for CPI-U (`UrbanConsumer`, `BLSUnchained`, `IndexPointBasePeriod1982To1984Equals100`, `#FilterSeries` for `CUUR0000SA0`). |
| `cpi_w_pvmap.csv` | Series-specific `DEFAULT_PV` for CPI-W (`UrbanWageEarnerAndClericalWorker`, `BLSUnchained`, `IndexPointBasePeriod1982To1984Equals100`, `#FilterSeries` for `CWUR0000SA0`). |
| `c_cpi_u_pvmap.csv` | Series-specific `DEFAULT_PV` for C-CPI-U (`UrbanConsumer`, `BLSChained`, `IndexPointBasePeriodDecember1999Equals100`, `#FilterSeries` for `SUUR0000SA0`). |
| `bls_cpi_statvar_processor_config.csv` | Shared StatVar Processor config (`input_delimiter=tab`, `header_rows=1`, `mapped_columns=3`, explicit `output_columns` ending with `#input`). |
| `manifest.json` | Import specification (`BLS_CPI`), weekly schedule (`30 2 * * 3`, Wednesday 02:30 UTC), download + 3 processor commands, `import_inputs`, `source_files`, and `validation_config_file`. |
| `validation_config.json` | Golden summary report checks (`GOLDENS_CHECK`) for all 3 inputs plus a 3-month rolling `SQL_VALIDATOR` freshness check on `MaxDate`. |
| `golden_data/*.csv` | Golden summary reports for `cpi_u`, `cpi_w`, and `c_cpi_u`. |
| `statvar_test_config.json` | Hermetic StatVar Processor regression test config run by `statvar_imports/statvar_imports_test.py`. |
| `test_data/` | Representative raw input fixtures (`*_input.csv`), local `existing_stat_vars.mcf`, and expected `.csv`, `.tmcf`, and `_stat_vars.mcf` outputs. |

## Running Locally

From `statvar_imports/us_bls/cpi/` with the repository virtualenv active
(`source ../../../.env/bin/activate`):

```bash
# 1. Download raw BLS files unchanged into artifacts/BLS_CPI/input_files/
python3 download.py --output_dir=artifacts/BLS_CPI/input_files

# 2. Run StatVar Processor for each series
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=artifacts/BLS_CPI/input_files/cpi_u.csv \
  --pv_map=bls_cpi_common_pvmap.csv,cpi_u_pvmap.csv \
  --config_file=bls_cpi_statvar_processor_config.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=artifacts/BLS_CPI/output/cpi_u \
  --output_counters=artifacts/BLS_CPI/counters/cpi_u_counters.csv

python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=artifacts/BLS_CPI/input_files/cpi_w.csv \
  --pv_map=bls_cpi_common_pvmap.csv,cpi_w_pvmap.csv \
  --config_file=bls_cpi_statvar_processor_config.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=artifacts/BLS_CPI/output/cpi_w \
  --output_counters=artifacts/BLS_CPI/counters/cpi_w_counters.csv

python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=artifacts/BLS_CPI/input_files/c_cpi_u.csv \
  --pv_map=bls_cpi_common_pvmap.csv,c_cpi_u_pvmap.csv \
  --config_file=bls_cpi_statvar_processor_config.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=artifacts/BLS_CPI/output/c_cpi_u \
  --output_counters=artifacts/BLS_CPI/counters/c_cpi_u_counters.csv
```

## Testing

From the repository root:

```bash
# Downloader unit tests
./run_tests.sh -p statvar_imports/us_bls/cpi

# Hermetic StatVar Processor regression tests
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_bls/cpi

# Repository lint (ruff, yapf, absl_flags_lint)
./run_tests.sh -l
```

## Auto-Refresh Procedure

`BLS_CPI` refreshes automatically every Wednesday at 02:30 UTC
(`cron_schedule: "30 2 * * 3"`). Each scheduled run executes `download.py`,
runs `stat_var_processor.py` for `cpi_u`, `cpi_w`, and `c_cpi_u`, generates
instance MCF via `dc-import genmcf`, ingests the frozen `1913-1946` `historic/`
MCF, diffs against the prior accepted version, and validates outputs against
the merged `validation_config.json` rules before staging and production
ingestion.
