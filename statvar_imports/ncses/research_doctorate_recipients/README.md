# NCSES Research Doctorate Recipients Import

**Import Name:** `NCSES_Research_Doctorate_Recipients_Import`  
**Dataset Provider:** National Center for Science and Engineering Statistics (NCSES), National Science Foundation (NSF)  
**Survey:** Survey of Earned Doctorates (SED)  
**Source Landing Page:** https://ncses.nsf.gov/surveys/earned-doctorates  
**Target Tables:**
- Table 1-9: *"Male research doctorate recipients, by ethnicity, race, and citizenship status"* (`tab001-009.xlsx`)
- Table 1-10: *"Female research doctorate recipients, by ethnicity, race, and citizenship status"* (`tab001-010.xlsx`)

## Dataset Overview
- **Type of Place:** Country (`country/USA`)
- **StatVars:** 72 existing Education / Demographic StatVars (36 Male, 36 Female)
- **Years:** 2011 to present (currently 2011–2025; PV maps support through 2035)
- **Place Resolution:** Direct mapping to `country/USA` in PV maps

## Rolling 11-Year Window Merge & Discovery
NCSES SED data tables publish a rolling 11-year window per edition (for example, SED 2021 `nsf23300` covers 2011–2021, whereas SED 2025 `nsf26326` covers 2015–2025 and drops 2011–2014).

`download_and_process.py` handles this before `stat_var_processor.py` runs:
1. **Historical baseline (2011–2021):** Fetches the frozen SED 2021 tables (`nsf23300-tab001-009.xlsx` and `nsf23300-tab001-010.xlsx`) into `source_files/`.
2. **Dynamic discovery (2023+ editions):** Scrapes `https://ncses.nsf.gov/surveys/earned-doctorates` for `/surveys/earned-doctorates/<year>` links (`year >= 2023`), sorted ascending, and resolves the Male and Female `.xlsx` URLs on each edition page by matching `data-table-modal-slug` table titles (with slug regex fallback).
3. **Schema guardrail & merge:** Verifies rows 5–41 Column A labels match identically across all editions, strips any footnote suffixes on row 4 year headers (`YEAR_HEADER_PATTERN`), merges columns in ascending edition order (newer editions overwrite overlapping years with official NSF revisions while preserving 2011–2014 from the 2021 baseline), and atomically writes `input_files/tab001-009.xlsx` and `input_files/tab001-010.xlsx`.

## How to Run

### 1. Download & Merge Source Files
```bash
python3 download_and_process.py
```

### 2. Process Male Table
```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/tab001-009.xlsx \
  --pv_map=config/research_doctorate_male_pvmap.csv \
  --config_file=config/common_metadata.csv \
  --output_path=output_path/research_doctorate_male \
  --output_counters=counters/research_doctorate_male.csv \
  --statvar_dcid_remap_csv=config/statvar_remap.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

### 3. Process Female Table
```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/tab001-010.xlsx \
  --pv_map=config/research_doctorate_female_pvmap.csv \
  --config_file=config/common_metadata.csv \
  --output_path=output_path/research_doctorate_female \
  --output_counters=counters/research_doctorate_female.csv \
  --statvar_dcid_remap_csv=config/statvar_remap.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

## Validation & Testing
- `validation_config.json` inherits the default `DELETED_RECORDS_PERCENT` (`<= 0.1%`) check and enforces historical `MinDate = '2011'`, annual freshness lag (`<= 2` years), `NumPlaces = 1`, and non-negative counts for core doctorate recipient StatVars.
- Unit tests: `python3 -m unittest discover -v -s . -p '*_test.py'`
- Format check: `yapf --diff --style=google download_and_process.py download_and_process_test.py`
