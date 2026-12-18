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

### How to run

Run download, preprocessing, and `stat_var_processor.py` commands from the import directory (`statvar_imports/us_education/new_york_education/`):

```bash
cd statvar_imports/us_education/new_york_education

# 1. Download raw source files (preserves archives/workbooks in raw_source_files/ and metadata/)
python3 download.py

# 2. Preprocess into input_files/english/ and input_files/maths/
python3 preprocess.py

# 3. Generate ELA and Math MCF/CSV outputs via stat_var_processor.py
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/english/*.csv \
  --pv_map=NY_common_pvmap.csv,NY_english_pvmap.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --config_file=NY_common_metadata.csv \
  --places_resolved_csv=place_resolver.csv \
  --output_path=output/english \
  --output_counters=counters/english_counters.csv

python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/maths/*.csv \
  --pv_map=NY_common_pvmap.csv,NY_math_pvmap.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --config_file=NY_common_metadata.csv \
  --places_resolved_csv=place_resolver.csv \
  --output_path=output/math \
  --output_counters=counters/math_counters.csv
```

Run validation and test commands from the repository root (`data/`):

```bash
./run_tests.sh -p statvar_imports/us_education/new_york_education
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_education/new_york_education
```

### Place Resolution (`place_resolver.csv`) & Refresh Procedure

`NY_common_metadata.csv` sets `place_resolver_local_only,True`, so NYC boroughs and school DBNs are resolved strictly from PV maps and `place_resolver.csv` (`place_name,dcid`, e.g., `01M015,nces/360007602087`) without external Maps API calls.

Annual InfoHub releases occasionally introduce newly opened NYC public/charter schools whose DBNs are not yet present in `place_resolver.csv` (for example, 15 newly opened 2024–2026 school DBNs). Their rows are skipped and recorded in `counters/{english,math}_counters.csv` (`dropped-svobs-unresolved-place`). To refresh `place_resolver.csv` once NCES assigns school IDs:

1. Identify unresolved school DBNs by comparing the `DBN` column in `input_files/{english,maths}/*school*.csv` against `place_name` in `place_resolver.csv` (or inspecting `counters/{english,math}_counters.csv`).
2. Cross-reference the unresolved DBNs and school names against the latest NCES Common Core of Data (CCD) Public School Directory to find each school's 12-digit `NCESSCH` identifier (`nces/<NCESSCH>`).
3. Verify each candidate `nces/<NCESSCH>` DCID exists in the Data Commons Knowledge Graph.
4. Append the new `DBN,nces/<NCESSCH>` mappings to `place_resolver.csv` (keeping sorted DBN order) and re-run the unit tests and `statvar_imports_test.py`.

#### Refresh type: Semi Autorefresh
