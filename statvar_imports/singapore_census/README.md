# Singapore Census Autorefresh

## Source & Dataset Coverage

- **Source:** Singapore Department of Statistics (SingStat) Table Builder API (`https://tablebuilder.singstat.gov.sg/`)
- **License:** Singapore Open Data Licence (`https://data.gov.sg/open-data-licence`)
- **Place Coverage:** Country (`country/SGP`, assigned directly in PV maps)
- **StatVars:** Demographics (resident and citizen population by age, sex, and ethnicity; population indicators) and Health/Vital Statistics (monthly mortality by ethnic group and sex, death rates, life expectancy, deaths by cause)
- **Temporal Coverage:** `1950`–`2026` (table-dependent: population tables through `2026`, monthly mortality through `2026-09`, vital statistics tables through `2025`)
- **SingStat Tables Downloaded:**
  - `M810001` → `Population_Indicator.csv`
  - `M810011` → `Population_Resident.csv` (paginated across 5,000-cell pages)
  - `M810671` → `Population_Citizens.csv` (paginated across 5,000-cell pages)
  - `M810121` → `Mortality.csv` (paginated across 5,000-cell pages)
  - `M810481` → `Death_DeathRate.csv`
  - `M810501` → `Life_Expectancy.csv`
  - `M810131` → `DeathByCause.csv`

## Prerequisites & Working Directory

Run commands from `statvar_imports/singapore_census/` using the repository Python virtual environment (`.env/bin/python3`).

## Pipeline Steps

1. **Download raw API responses (`download_script.py`):**
   Queries SingStat `/api/table/metadata/{table_id}` to determine total cell and series counts, then paginates `/api/table/tabledata/{table_id}?limit=5000&offset={offset}` until all cells are retrieved. Saves raw unmodified JSON payloads atomically under `input_files/raw/` (`{table_id}_metadata.json` and `{table_id}_page_NNN.json`).
2. **Preprocess paginated JSON into wide CSVs (`preprocess.py`):**
   Preprocessing is required outside `stat_var_processor` because:
   - SingStat enforces a 5,000-cell per-response cap that splits individual data series across multiple JSON page files for `M810011`, `M810671`, and `M810121`.
   - Existing `#Header` PV maps (`Population_Resident_age_pvmap.csv`, `Population_Citizen_age_pvmap.csv`, `mortality_by_ethnicty_sex_pvmap.csv`) depend on rows remaining in strict numeric hierarchical `seriesNo` order (`1 < 1.1 < 1.2 < 1.10 < 2`) with repeated labels (`0 - 4 Years (Number)`, `Chinese (Number)`) preserved per section rather than collapsed.
   `preprocess.py` merges split series by `seriesNo`, validates merged row counts against table metadata, sorts time columns descending, and writes wide CSVs atomically to `input_files/`.
3. **Run `stat_var_processor.py`:**
   Maps each preprocessed CSV using its PV map under `configs/` and `configs/common_metadata.csv`, writing cleaned CSVs/TMCFs under `output_path/` and counter CSVs under `counters/`.

## How to Run Locally

From `statvar_imports/singapore_census/`:

```bash
python3 download_script.py
python3 preprocess.py

python3 ../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/DeathByCause.csv --pv_map=configs/deathbycause_pvmap.csv --config_file=configs/common_metadata.csv --output_path=output_path/DeathByCause --output_counters=counters/DeathByCause_counters.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
python3 ../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/Death_DeathRate.csv --pv_map=configs/death_deathrates_pvmap.csv --config_file=configs/common_metadata.csv --output_path=output_path/Death_DeathRate --output_counters=counters/Death_DeathRate_counters.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
python3 ../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/Life_Expectancy.csv --pv_map=configs/life_expectancy_by_sex_pvmap.csv --config_file=configs/common_metadata.csv --output_path=output_path/LifeExpectancy --output_counters=counters/LifeExpectancy_counters.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
python3 ../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/Mortality.csv --pv_map=configs/mortality_by_ethnicty_sex_pvmap.csv --config_file=configs/common_metadata.csv --output_path=output_path/Mortality --output_counters=counters/Mortality_counters.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
python3 ../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/Population_Indicator.csv --pv_map=configs/Population_Indicator_pvmap.csv --config_file=configs/common_metadata.csv --output_path=output_path/Population_Indicator --output_counters=counters/Population_Indicator_counters.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
python3 ../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/Population_Resident.csv --pv_map=configs/Population_Resident_age_pvmap.csv --config_file=configs/common_metadata.csv --output_path=output_path/Pop_Resident --output_counters=counters/Pop_Resident_counters.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
python3 ../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/Population_Citizens.csv --pv_map=configs/Population_Citizen_age_pvmap.csv --config_file=configs/common_metadata.csv --output_path=output_path/Pop_Citizen --output_counters=counters/Pop_Citizen_counters.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

## Important Files

- `manifest.json` — Import automation specification (weekly Saturday 08:00 UTC schedule, wired to `validation_config.json`).
- `validation_config.json` — DuckDB `SQL_VALIDATOR` date-freshness and 832-StatVar coverage checks on `summary_report.csv`.
- `statvar_test_config.json` — Hermetic `stat_var_processor` regression test configuration for all 7 tables.
- `download_script.py` & `download_script_test.py` — Paginated SingStat API downloader and unit tests.
- `preprocess.py` & `preprocess_test.py` — Raw JSON page merger / wide CSV generator and unit tests.
- `configs/` — Shared `common_metadata.csv` and table-specific PV maps.
- `common_tmcf.tmcf` & `provenance.mcf` — Shared template MCF and provenance node definitions.
- `test_data/` — Sample raw JSON pages, minimal `existing_stat_vars.mcf`, and `stat_var_processor` test fixtures.

## Testing

From the repository root:

```bash
python3 -m unittest discover -s statvar_imports/singapore_census -p '*_test.py' -v
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/singapore_census
```

## Refresh Procedure

Automated refresh runs weekly via Cloud Batch (`cron_schedule: "0 8 * * 6"`). SingStat updates annual population tables around September and monthly mortality tables monthly. Existing PV maps currently define date mappings through `2030`; extend date keys in `configs/*_pvmap.csv` before `2031` data is published.
