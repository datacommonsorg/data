# Civil Rights Data Collection (CRDC) — Discipline & Attendance (`CRDC_Education_Discipline_Attendance`)

## 1. Overview & Data Coverage

This import processes school-level Civil Rights Data Collection (CRDC) tables published by the U.S. Department of Education Office for Civil Rights (OCR) for **`CRDC_Education_Discipline_Attendance`** (`dc/base/CRDC_Education_Discipline_Attendance`).

- **Source:** U.S. Department of Education CRDC ([https://civilrightsdata.ed.gov/data](https://civilrightsdata.ed.gov/data))
- **Archive URL Template:** `https://civilrightsdata.ed.gov/assets/ocr/docs/{year_range}-crdc-data.zip`
- **Coverage:** Biennial school-year releases from `2009-10` through `2023-24` (`observationDate` `2010`–`2024`), plus automatic discovery for future cycles (`2024+`):
  - **Chronic Absenteeism (`input0`):** `2013-14`, `2017-18`, `2020-21` (`2014`–`2021`). *Note: ED OCR discontinued Chronic Absenteeism in the `2021-22` and `2023-24` CRDC ZIPs, so `input0` remains at `2021`.*
  - **Offenses (`input1`):** `2017-18`, `2020-21`, `2021-22`, `2023-24` (`2018`–`2024`).
  - **Restraint and Seclusion (`input2`):** `2009-10`, `2011-12`, `2013-14`, `2017-18`, `2020-21`, `2021-22`, `2023-24` (`2010`–`2024`).
- **Automation:** Automated weekly Cloud Batch cron (`30 7 * * 3`, Wednesdays at 07:30 UTC; `32` vCPU / `512` GiB RAM / `400` GB disk).

---

## 2. Prerequisites & Environment

- **Python environment:** Repository virtualenv (`.env/`) with dependencies installed via `./run_tests.sh` or `requirements.txt`.
- **GCS access (for full SVP runs):** Read access to `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` (`gcloud auth application-default login` or GCP VM identity).
- **Network region note:** `civilrightsdata.ed.gov` enforces CloudFront geo-restrictions that return HTTP `403` to non-US IPs; run live downloads from a U.S. egress machine or U.S. GCP region (such as Cloud Batch in `us-east4` / `us-central1`).
- **Working directories:**
  - Run download and `stat_var_processor.py` commands from **`statvar_imports/crdc_import/`**.
  - Run unit and SVP regression tests from the **repository root (`data/`)**.

---

## 3. Pipeline Architecture & Processing Steps

### Step 1: Download & Prepare Inputs (`download_script.py`)
`download_script.py` performs the following download and file-preparation steps beyond SVP schema mapping:
1. **Year selection:** Iterates over required published CRDC start years `(2009, 2011, 2013, 2017, 2020, 2021, 2023)` plus dynamic future start years `2024..current_year` (`get_survey_start_years()`).
2. **Soft-404 probing & retries:** Uses a shared `requests.Session` to `HEAD`-probe optional future archives (skipping HTTP `404`/`410` and `text/html` / `application/xml` soft-404 responses cleanly) and retries transient failures with fail-fast exits on permanent `4xx` HTTP errors.
3. **Deterministic discovery & pruning:** Walks extracted archives (`os.walk`), pruning `__MACOSX`, dotfiles (`.*`), Excel lock files (`~$*`), `LEA`-level folders/files, and metadata/documentation files (`layout`, `readme`, `codebook`, `dictionary`), and moves matched school-level `.csv`/`.xlsx` tables into `input_files/{chronic_absenteeism,offenses,restraint_and_seclusion}/` atomically via a staging directory.
4. **End-year column injection:** Inserts `year = <start_year + 1>` atomically (`utf-8-sig` with `latin-1` fallback for CSVs; `openpyxl` for XLSX) before moving files from temporary extraction directories. This import keeps `year` injection in `download_script.py` (pre-existing single-script architecture) to preserve the existing `manifest.json` `input_files/` and `source_files` contract; splitting raw download and preprocessing into separate scripts is left as an explicit follow-up refactor.

### Step 2: StatVar Processor Transformation
Each category runs `../../tools/statvar_importer/stat_var_processor.py` with `--output_counters=counters/*_counters.csv` and scoped `node_mcf` wildcards (`output_files/*_output*.mcf`) under `manifest.json` `import_inputs` (Option 2: retains all suppressed-indicator `-11`/`-5` rows and dynamically emits partial StatVars when absent from `--existing_statvar_mcf`, paired with the canonical google3 schema definitions so zero existing observations or StatVars are deleted):
- **Chronic Absenteeism:** `pv_map/chronic_absenteeism_metadata.csv` + `pv_map/chronic_absenteeism_pvmap.csv`
- **Offenses:** `pv_map/offenses_metadata.csv` + `pv_map/offenses_pvmap.csv` (maps both historical `JJ` and `2023-24` `SCH_JUST` juvenile-justice columns)
- **Restraint & Seclusion:** `pv_map/restraint_and_seclusion_metadata.csv` + `pv_map/restraint_and_seclusion_pvmap.csv` (maps both `JJ`/`SCH_JUST` and historical `_LEP_`/modern `_EL_` English-proficiency columns)

---

## 4. Important Files

| Path | Purpose |
|---|---|
| `manifest.json` | Import specification (`CRDC_Education_Discipline_Attendance`), scripts, `cron_schedule`, `resource_limits`. |
| `download_script.py` | CRDC archive downloader, soft-404 probe, file filter, and atomic `year` column injector. |
| `download_script_test.py` | Unit tests for year selection, discovery/pruning, encoding fallback, retries, and soft-404 skipping. |
| `provenance.mcf` | Provenance node for `dc/base/CRDC_Education_Discipline_Attendance`. |
| `pv_map/*_{pvmap,metadata}.csv` | SVP column mappings and configs for all three CRDC categories. |
| `statvar_test_config.json` | SVP regression test configuration for `statvar_imports/statvar_imports_test.py`. |
| `validation_config.json` | Import-specific date validity and freshness validation rules merged with global defaults. |
| `test_data/` | Flat test fixtures: `<category>_*_input.csv`, `<category>_svp_output.{csv,tmcf,_stat_vars.mcf}`, and `existing_<category>_stat_vars.mcf`. |

---

## 5. Running Locally & Testing

### Download & Process Locally (from `statvar_imports/crdc_import/`)
```bash
python3 download_script.py

python3 ../../tools/statvar_importer/stat_var_processor.py \
  --input_data='input_files/chronic_absenteeism/*.*' \
  --pv_map='pv_map/chronic_absenteeism_pvmap.csv' \
  --config_file='pv_map/chronic_absenteeism_metadata.csv' \
  --output_path='output_files/chronic_absenteeism_output' \
  --output_counters='counters/chronic_absenteeism_counters.csv' \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf

python3 ../../tools/statvar_importer/stat_var_processor.py \
  --input_data='input_files/offenses/*.*' \
  --pv_map='pv_map/offenses_pvmap.csv' \
  --config_file='pv_map/offenses_metadata.csv' \
  --output_path='output_files/offenses_output' \
  --output_counters='counters/offenses_counters.csv' \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf

python3 ../../tools/statvar_importer/stat_var_processor.py \
  --input_data='input_files/restraint_and_seclusion/*.*' \
  --pv_map='pv_map/restraint_and_seclusion_pvmap.csv' \
  --config_file='pv_map/restraint_and_seclusion_metadata.csv' \
  --output_path='output_files/restraint_and_seclusion_output' \
  --output_counters='counters/restraint_and_seclusion_counters.csv' \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

### Unit, SVP Regression, and Lint Checks (from repository root `data/`)
```bash
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -p statvar_imports/crdc_import
.env/bin/python statvar_imports/statvar_imports_test.py --test_root=statvar_imports/crdc_import
./run_tests.sh -l
```

### Refresh & Dev Cloud Batch Testing
- **Production:** Refreshes automatically every Wednesday at `07:30 UTC` (`30 7 * * 3`).
- **Dev Cloud Batch test run** (from repository root `data/` in a U.S. region such as `us-east4`):
  ```bash
  import-automation/executor/run_import.sh \
    -p datcom-infosys-dev \
    -region us-east4 \
    -machine n2-highmem-64 \
    -d executor-$USER \
    -i CRDC_Education_Discipline_Attendance \
    statvar_imports/crdc_import/manifest.json \
    -batch
  ```
