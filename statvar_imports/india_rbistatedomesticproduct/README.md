India_RBIStateDomesticProduct
source: https://www.rbi.org.in/Scripts/AnnualPublications.aspx?head=Handbook%20of%20Statistics%20on%20Indian%20States

how to download data: Download script (`rbi_sdp_download.py`) followed by preprocessing script (`rbi_sdp_preprocess.py`). Reads `config.json` (resolved relative to the script directory) and writes outputs into `source_files/`.
- Primary path: `rbi_sdp_download.py` downloads all `.xlsx` tables under the `STATE DOMESTIC PRODUCT` section on the RBI Annual Publications page (dynamically bounded by section headers rather than hardcoded table numbers), and `rbi_sdp_preprocess.py` verifies they are present unchanged.
- Fallback path: when RBI publishes a combined Handbook PDF without individual `.xlsx` links on that page (such as the 2025-26 edition released Nov 30, 2026), `rbi_sdp_download.py` downloads and saves the raw Handbook PDF in `source_files/`, and `rbi_sdp_preprocess.py` extracts all `STATE DOMESTIC PRODUCT` tables via `tabula-py` (declared in `requirements.txt`) into multi-sheet `.xlsx` files matching RBI's native workbook layout for `stat_var_processor.py`.

type of place: State.

statvars: EconomicActivity (State Domestic Product / State Value Added)

years: 2011-12 onwards (2012-03 through 2026-03 in the 2025-26 edition).

place_resolution: Places resolved to wikidataId in `state_domestic_product_places_resolved.csv`.

Prerequisites (local runs):
- Python packages from `requirements.txt` (including `tabula-py`) plus `curl_cffi` and `selenium` (for WAF fallback).
- Java / OpenJDK (required by `tabula-py` for combined Handbook PDF extraction).
- Chromium and `chromedriver` (only needed if the headless Selenium WAF fallback is triggered).

Tests (run from the repository root):
```bash
./run_tests.sh -p statvar_imports/india_rbistatedomesticproduct/
```

How to run (run from `statvar_imports/india_rbistatedomesticproduct/`):
```bash
python3 rbi_sdp_download.py
python3 rbi_sdp_preprocess.py
python3 ../../tools/statvar_importer/stat_var_processor.py \
  --input_data=source_files/*.xlsx \
  --pv_map=state_domestic_product_pv_map.csv \
  --config_file=state_domestic_product_metadata.csv \
  --places_resolved_csv=state_domestic_product_places_resolved.csv \
  --output_path=output/state_domestic_product_output \
  --output_counters=counters/state_domestic_product_counters.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --statvar_dcid_remap_csv=statvar_remap.csv
```
