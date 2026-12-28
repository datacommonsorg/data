### South Korea Statistics Import
This project is designed to process and import various statistics from South Korea.

1. Import Overview
This project imports data from the National Statistical Office of South Korea (KOSIS).

`Source URL:` https://kosis.kr/eng/statisticsList/statisticsListIndex.do

`Import Type:` Automated KOSIS download (`demographics`, `education`, `health` via shared `kosis_download.py`); semi-automated GCS copy (`employment` via `run.sh`).

`Source Data Availability:` Varies by dataset. Data is collected from various years and is updated regularly.

`Type of Place:` Provinces, cities, and other administrative divisions of South Korea.

`StatVars:` Varies by dataset. This project may include statistics on population, economy, society and education.

2. Preprocessing Steps
This section will detail the specific preprocessing steps required for the chosen dataset.

**Input files:**

raw_data.csv: Raw data downloaded from the source.

pv_map.csv: Property-value mapping file.

metadata.csv: StatVar metadata file.

places_resolved.csv: Place resolution file.

Transformation pipeline:
`demographics`, `education`, and `health` download raw CSVs directly from KOSIS using each directory's `download.py` (no manual download or separate preprocessing script). Only `employment` still requires manually staged CSVs in GCS.

The data is processed using the stat_var_processor.py script, which is the same process used for the OECD template, to transform it into the final CSV and TMCF formats.

3. Autorefresh Type
`demographics`, `education`, and `health` are fully automated via each directory's `download.py` (backed by `kosis_download.py`). `employment` remains semi-automated and copies staged CSVs from GCS via `run.sh`. See each subdirectory's `README.md` for exact commands.

4. Script Execution Details

Script 1 (automated imports: `demographics`, `education`, `health`):
python3 download.py --output_dir=source_files --noenable_cloud_logging

(`--enable_cloud_logging` defaults to `True` for GCP runs; see each directory's `README.md` and `manifest.json` for exact commands.)

Script 1 (semi-automated import: `employment` only):
../run.sh gs://unresolved_mcf/country/southkorea/employment/source_files/

Make sure to run from respective folder paths.

Script 2: stat_var_processor.py (Data Processing)
Usage:

python3 stat_var_processor.py --input_data=source_files/raw_data.csv --pv_map=pvmap.csv --config_file=metadata.csv --output_path=output/

## Education Data

For processing education data use the below format (the place resolver is a separate pvmap as we are using `#Header` in it; the example below runs from `statvar_imports/southkorea_statistics/`):

python3 ../../tools/statvar_importer/stat_var_processor.py --input_data='education/source_files/<dataset>_*.csv' --pv_map='education/<dataset>_pvmap.csv,education/places_resolved.csv' --config_file=education/<dataset>_metadata.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output_directory_path

**Note: For each import (e.g., demographics, health, education, and employment), be sure to use the corresponding data, pvmap, and metadata files located in their respective folders.**

Purpose: Generates the cleaned CSV and TMCF files for ingestion.
