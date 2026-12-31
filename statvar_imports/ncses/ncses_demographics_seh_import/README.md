# NCSES Demographics SEH Autorefresh

1. Import Overview
    - Source URL: [https://ncses.nsf.gov/surveys/graduate-students-postdoctorates-s-e](https://ncses.nsf.gov/surveys/graduate-students-postdoctorates-s-e)
    - Import Type: Automated web scrape + Excel download (`download.py`).
    - Source Data Availability: Annual survey data starting from 2021 (2017–2020 historical data is ingested separately).
    - Release Frequency: P1Y
    - How to download data: Run `download.py`, which iterates survey years from 2021 onward and dynamically locates the *"Demographic characteristics of graduate students, postdoctoral appointees, and doctorate-holding nonfaculty researchers in science, engineering, and health"* table by title (handling NCSES's 2024+ renumbering from Table 2-1 to Table 2-5, with ZIP archive fallback).

2. Autorefresh Type
    - Fully Autorefresh: Cloud Batch job scheduled via `manifest.json` (`30 7 * * 6` — weekly on Saturday at 07:30 UTC).

3. Script Execution Details
    - `download.py` - Dynamically discovers and downloads each available year's demographics XLSX file by table title into `input_files/` (storing fallback ZIP archives in `source_files/`).
    - `stat_var_processor.py` - Transforms `input_files/nsf*.xlsx` using `ncses_demographics_seh_import_pv_map.csv`, `ncses_demographics_seh_import_metadata.csv`, and `ncses_demographics_seh_import_remap.csv`.

### How to run
```bash
python3 download.py

python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/nsf*.xlsx \
  --pv_map=ncses_demographics_seh_import_pv_map.csv \
  --config_file=ncses_demographics_seh_import_metadata.csv \
  --statvar_dcid_remap_csv=ncses_demographics_seh_import_remap.csv \
  --output_path=output/ncses_demographics_seh_import \
  --output_counters=counters/ncses_demographics_seh_import.csv
```

### How to test
From the repository root:
```bash
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -p statvar_imports/ncses/ncses_demographics_seh_import
```
