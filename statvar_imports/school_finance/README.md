#### Copyright 2025 Google LLC
####
#### Licensed under the Apache License, Version 2.0 (the "License");
#### you may not use this file except in compliance with the License.
#### You may obtain a copy of the License at
####
####    https://www.apache.org/licenses/LICENSE-2.0
####
#### Unless required by applicable law or agreed to in writing, software
#### distributed under the License is distributed on an "AS IS" BASIS,
#### WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#### See the License for the specific language governing permissions and
#### limitations under the License.

-----

## US_UrbanSchool_Finances Import

This import ingests school-level finance data from the U.S. Department of Education Office for Civil Rights (OCR) Civil Rights Data Collection (CRDC), covering teacher full-time equivalents (FTE), teacher salaries, total personnel salaries, instructional staff salaries, mean teacher salaries, and non-personnel expenditures funded from state and local (non-federal) sources.

> **Upstream Coverage Note:** CRDC discontinued school finance collection after the 2017–18 cycle (absent from 2020–21, 2021–22, and 2023–24 releases). Historical observations span **2010–2018** across five biennial CRDC releases (2009–10, 2011–12, 2013–14, 2015–16, and 2017–18).

-----
- **Source:** https://civilrightsdata.ed.gov/data
- **Type of Place:** `PublicSchool` (12-character NCES School ID, `nces/<LEAID><SCHID>`)
- **StatVars:** Education / School Finance (6 StatVars)
- **Years:** 2010–2018 (biennial CRDC cycles: 2009–10 → `2010`, 2011–12 → `2012`, 2013–14 → `2014`, 2015–16 → `2016`, 2017–18 → `2018`)
  - 4 continuing StatVars (`FullTimeEquivalent_Count_Teacher`, `Expenditure_EconomicActivity_Salaries_Teacher`, `Expenditure_EconomicActivity_Salaries`, `Expenditure_EconomicActivity_NonPersonnel`): `2010–2018`
  - `Expenditure_EconomicActivity_Salaries_InstructionalStaff`: `2010–2014` (`INST_SALARIES` in 2009–12, `SCH_SAL_INSTR_WOFED` in 2013–14)
  - `Mean_Expenditure_EconomicActivity_Salaries_Teacher`: `2012` (`AVG_TEACH_SALARY` in 2011–12)

### Prerequisites

- Run `./run_tests.sh -r` once from the repository root to initialize `.env` and activate it (`source .env/bin/activate`).
- Live downloads from `https://civilrightsdata.ed.gov` require US-region / US GCP network access (some non-US CloudFront edges return HTTP `403`).

### Important Files

- `download_script.py`: Downloads and extracts the 7 raw CRDC school finance files into `input_files/` without modifying them.
- `preprocess_data.py`: Reads `input_files/` and writes standardized UTF-8 CSVs into `processed_files/`.
- `school_finance_pvmap.csv`: Maps raw 2009–18 CRDC finance columns to the 6 canonical StatVars and filters negative sentinels / suppression markers via `#Filter`.
- `school_finance_metadata.csv`: `stat_var_processor.py` configuration (`header_rows`, `mapped_rows`, `output_columns`, and `recon_property` restricted to DCID-valued schema properties).
- `manifest.json`: Cloud Batch import specification, script execution order, `source_files` retention globs, `import_inputs`, cron schedule, and resource limits.
- `provenance.mcf`: Provenance metadata node (`dc/base/US_UrbanSchool_Finances`) ingested via `import_inputs.node_mcf`.
- `validation_config.json`: Import-specific `SQL_VALIDATOR` rule verifying all 6 StatVars are present with non-null, non-negative `MinValue` and expected `MaxDate` thresholds (`>= 2018` for the 4 continuing StatVars, `>= 2014` for instructional staff salaries, `>= 2012` for mean teacher salary).
- `statvar_test_config.json` & `test_data/`: Hermetic StatVar processor regression test configuration and compact multi-cycle fixtures (including raw 2017–18 CRDC sample `test_data/raw_crdc_2017-18_sample.csv`).

### Workflow

The import pipeline runs three sequential steps: downloading raw CRDC archives, preprocessing into standardized CSVs, and running `stat_var_processor.py`.

#### Step 1: Download Raw Source Data

Run `download_script.py` to download and extract the 7 raw school finance files across the 5 CRDC cycles into `input_files/` without modifying them:

```bash
python3 statvar_imports/school_finance/download_script.py
```

Extracted files:
- 2009–10: 2 `.xlsx` files (`*school_finance*.xlsx`)
- 2011–12: 2 `.xlsx` files (`*school_finance*.xlsx`)
- 2013–14: 1 `.xlsx` file (`crdc_2013-14_16_school_expenditures.xlsx`)
- 2015–16: 1 `.csv` file (`crdc_2015-16_crdc_2015_16_school_data.csv`)
- 2017–18: 1 `.csv` file (`crdc_2017-18_school_expenditures.csv`)

#### Step 2: Preprocess Raw Data

Run `preprocess_data.py` to read `input_files/` and write cleaned CSVs into `processed_files/`:

```bash
python3 statvar_imports/school_finance/preprocess_data.py
```

Preprocessing handles only transformations that `stat_var_processor.py` cannot perform cleanly (`[rule-svp-no-preprocess]`):
1. Decodes mixed `.xlsx` (2009–14) and `latin-1` `.csv` (2015–18) inputs into UTF-8 CSVs and prunes wide tables (1,836 columns in 2015–16) to PVMap-mapped finance columns.
2. Reconstructs 12-character `ncesid` as `LEAID.zfill(7) + SCHID.zfill(5)` (repairing Excel scientific-notation `COMBOKEY` corruption affecting 81% of rows in 2015–16 while preserving alphanumeric charter LEAIDs such as `06CC00100001` and dropping malformed IDs).
3. Injects the 4-digit survey end `year` dynamically extracted from each archive filename (`crdc_YYYY-YY_...`).

Negative CRDC sentinel codes (`-9`, `-9.00`, `-6.00`, `-5`, `-5.00`) and non-numeric suppression markers (`‡`) are filtered natively by `stat_var_processor.py` via `#Filter,Allow=float(value) >= 0` in `school_finance_pvmap.csv`.

#### Step 3: Generate StatVar Observations

Run `stat_var_processor.py` from `statvar_imports/school_finance/`:

```bash
python3 ../../tools/statvar_importer/stat_var_processor.py \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --input_data=processed_files/*.csv \
  --pv_map=school_finance_pvmap.csv \
  --config_file=school_finance_metadata.csv \
  --output_path=output/school_finance_output \
  --output_counters=counters/school_finance_counters.csv \
  --log_level=-2 \
  --log_every_n=1000
```

### Validation & Testing

Run from the repository root:

```bash
# Unit tests for download and preprocessing scripts
python3 -m unittest discover -s statvar_imports/school_finance -p "*_test.py" -v

# StatVar processor regression test
python3 tools/statvar_importer/stat_var_test_runner.py \
  --test_config=statvar_imports/school_finance/statvar_test_config.json

# StatVar imports harness check
python3 statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/school_finance -v
```

### Autorefresh & Schedule

This import runs via GCP Cloud Batch autorefresh on a weekly schedule:

- **Cron Expression:** `0 3 * * 5`
- **Schedule:** Weekly on Friday at 03:00 UTC
