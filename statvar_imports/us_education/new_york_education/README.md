# Urban NewYork Education

- source:
  - Historical archives (2006-2023): https://data.cityofnewyork.us/browse?category=Education
  - Live annual releases (2018-present): https://infohub.nyced.org/docs/default-source/default-document-library/{borough,school}-{ela,math}-results-public.xlsx

- how to download and preprocess data:
  - `download.py`: Reads local `config.json`, downloads historical NYC Open Data zips (2006-2023), live NYCPS InfoHub Excel workbooks (2018-present), and data dictionaries; preserves all unmodified raw files in `raw_source_files/` and `metadata/`; validates ZIP/OOXML integrity; and stages extracted files in `source_folder/`.
  - `preprocess.py`: Extracts configured sheets, merges InfoHub new years (`Year > max_frozen_year`) and backfill keys onto frozen 2013-2023 sheets (preserving closed schools), clears exact `'s'` suppression placeholders, and deduplicates on composite keys (`DBN`/`Borough`, `Grade`, `Year`, `Category`/`Demographic`) into `input_files/english/` and `input_files/maths/`.

- PV maps: `NY_common_pvmap.csv` holds all shared mappings across ELA and Math, paired with subject-specific `NY_english_pvmap.csv` and `NY_math_pvmap.csv`.

- type of place: NYC Boroughs and Schools

- statvars: Demographics,Education

- years: 2006 to present (2026+)

- place_resolution: manually via `place_resolver.csv`.

### Release Frequency: P1Y

### How to run:

- Download raw source files:

    `python3 download.py`

- Preprocess into `input_files/english/` and `input_files/maths/`:

    `python3 preprocess.py`

- StatVar Script (ELA and Math):

    `python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/english/*.csv --pv_map=NY_common_pvmap.csv,NY_english_pvmap.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --config_file=NY_common_metadata.csv --places_resolved_csv=place_resolver.csv --output_path=output/english --output_counters=counters/english_counters.csv`

    `python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/maths/*.csv --pv_map=NY_common_pvmap.csv,NY_math_pvmap.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --config_file=NY_common_metadata.csv --places_resolved_csv=place_resolver.csv --output_path=output/math --output_counters=counters/math_counters.csv`

- Validation & tests:

    `./run_tests.sh -p statvar_imports/us_education/new_york_education`
    `python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_education/new_york_education`

#### Refresh type: Semi Autorefresh
