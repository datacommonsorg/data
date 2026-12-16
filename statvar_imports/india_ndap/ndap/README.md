# India Life Expectancy (`India_LifeExpectancy`)

## Overview & Source

- **Import Name:** `India_LifeExpectancy`
- **Source:** Reserve Bank of India (RBI) *Handbook of Statistics on Indian States* — **Table 7: State-wise Life Expectancy**, which compiles the official Sample Registration System (SRS) Based Abridged Life Tables published by the Office of the Registrar General & Census Commissioner, India (ORGI).
- **Portal URL:** `https://www.rbi.org.in/Scripts/AnnualPublications.aspx?head=Handbook%20of%20Statistics%20on%20Indian%20States`
- **Geographic Coverage:** All India (`country/IND`) and 22 Indian States / Union Territories (`AdministrativeArea1`, including `Jammu & Kashmir` mapped to `wikidataId/Q66278313`).
- **StatVars (`3`):**
  - `LifeExpectancy_Person` (`unit: Year`, `observationPeriod: P4Y`)
  - `LifeExpectancy_Person_Male` (`unit: Year`, `observationPeriod: P4Y`)
  - `LifeExpectancy_Person_Female` (`unit: Year`, `observationPeriod: P4Y`)
- **Temporal Coverage:** `1997` (`1993-97`) through `2024` (`2020-24`) in 5-year rolling windows (`P4Y` span between start and end year, keyed by the 4-digit end year).
- **Schedule:** Weekly on Tuesday at `01:00 UTC` (`0 1 * * 2`).

> **Migration Note:** This import previously pulled from NITI Aayog's NDAP QA API (Dataset `7375`), which froze at `2016-20` (`2020`), dropped Jammu & Kashmir observations, and contained corrupted duplicate `68.5` values across 17 states for `2012-16` Female life expectancy. Because `censusindia.gov.in` is geo-fenced from GCP VMs, this pipeline dynamically discovers and downloads Table 7 from the GCP-reachable RBI Handbook portal, preserving 100% of existing `1997–2020` series (zero deletions) while repairing the 19 NDAP errors and adding `2021–2024`, Jammu & Kashmir (`2002–2024`), and All India (`1997–2024`).

## Prerequisites

Install repository dependencies plus the per-import `pypdf` requirement:

```bash
pip install -r import-automation/executor/requirements.txt
pip install -r statvar_imports/india_ndap/ndap/requirements.txt
```

## Important Files

- `config.json`: Version-controlled RBI Handbook index URL and relative directory configuration (no GCS API key required).
- `download_script.py`: Fetches the RBI Annual Publications HTML index, dynamically locates the `State-wise Life Expectancy` row (independent of table number), downloads the unmodified `.xlsx` (preferred if available), per-table `.pdf`, or combined Handbook `.pdf` with WAF fallbacks (`requests` -> `curl_cffi` -> headless Chromium), validates file integrity, archives the unmodified raw HTML and PDF/XLSX in `source_files/`, and extracts raw table cells into `input_files/India_LifeExpectancy_input.csv` (because `stat_var_processor.py` cannot read multi-page PDF tables natively). No separate preprocessing script is used; all rolling-period `observationDate` parsing, place mapping, and StatVar generation happen declaratively inside `stat_var_processor.py`.
- `India_LifeExpectancy_pvmap.csv` & `India_LifeExpectancy_metadata.csv`: `stat_var_processor` PV map and config. Uses `#Regex` + `#Eval` on `Time period` (`YYYY-YY` and `YYYY-YYYY`, including century rollovers like `1996-00` -> `2000`) to compute `observationDate` dynamically for all current and future SRS periods without hardcoded years.
- `manifest.json`: Cloud Batch auto-refresh specification (`download_script.py` -> `stat_var_processor.py`).
- `validation_config.json` & `golden_data/`: Validation rules enforcing consistent `MaxDate` (`>= 2024` and within 3 years of the current year) and golden summary/place checks.
- `statvar_test_config.json` & `test_data/`: Hermetic `stat_var_processor` regression test configuration, representative CSV/TMCF/MCF fixtures, and raw RBI HTML/Table 7 layout samples (`rbi_handbook_index_sample.html`, `rbi_table7_page7_sample.txt`).
- `download_script_test.py`: Hermetic unit tests covering link discovery, retries, WAF/integrity guards, PDF/Excel table extraction, and end-to-end download output.

## How to Run Locally

Run from `statvar_imports/india_ndap/ndap/`:

```bash
cd statvar_imports/india_ndap/ndap

# 1. Download raw RBI index HTML + Table 7 PDF/XLSX to source_files/ and extract CSV
python3 download_script.py

# 2. Run stat_var_processor
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/India_LifeExpectancy_input.csv \
  --pv_map=India_LifeExpectancy_pvmap.csv \
  --config_file=India_LifeExpectancy_metadata.csv \
  --output_path=output/India_LifeExpectancy \
  --output_counters=counters/India_LifeExpectancy_data_counters.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

## Running Tests & Lint

From the repository root:

```bash
# Unit tests for download_script.py
./run_tests.sh -p statvar_imports/india_ndap/ndap

# stat_var_processor regression test
python3 statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/india_ndap/ndap

# Lint & formatting checks
./run_tests.sh -l
```

## Refresh Procedure

Refreshes run automatically on the weekly Tuesday `01:00 UTC` Cloud Batch schedule (`manifest.json`). When RBI publishes a new annual edition of the *Handbook of Statistics on Indian States*, `download_script.py` dynamically discovers the updated `State-wise Life Expectancy` file link (regardless of URL hash or table-number shifts) and extracts all newly appended 5-year rolling periods for `stat_var_processor.py`.
