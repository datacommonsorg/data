<!--
Copyright 2025 Google LLC

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

     https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
-->

# US_SAT_ACT_Participation_state

State-level and U.S. national public school SAT/ACT participation counts and
percentages by sex, race/ethnicity, IDEA disability status, and English learner
status, sourced from the U.S. Department of Education Office for Civil Rights
(OCR) Civil Rights Data Collection (CRDC).

## Source & Coverage

- **Portal:** https://civilrightsdata.ed.gov/data (Biennial, `P2Y`)
- **Places (52):** 50 U.S. states, DC (`geoId/01`–`geoId/56`), and `country/USA`
  (50 states, DC, and Puerto Rico, matching OCR's national rollup)
- **StatVars (57):** 30 count + 27 percentage (`_AsAFractionOf_`) StatVars
  across Total, Male, and Female students
- **Temporal coverage:**
  - **2012–2021 (SY 2011–12..2020–21):** Legacy OCR pre-tabulated state `.xlsx`
    workbooks (kept unchanged for exact parity with production).
  - **2022, 2024, and future cycles:** Dynamically discovered CRDC public-use
    ZIPs (`https://civilrightsdata.ed.gov/assets/ocr/docs/{YYYY-YY}-crdc-data.zip`),
    aggregated from school-level `SCH/SAT and ACT.csv` with
    `measurementMethod: dcs:DataCommonsAggregate`.

## Why Preprocessing Runs Before `stat_var_processor.py`

OCR stopped publishing standalone state-level SAT/ACT workbooks after SY
2017–18, providing only school-level `SCH/SAT and ACT.csv` files inside biennial
CRDC ZIPs. `preprocess_statelevel.py` runs between download and
`stat_var_processor.py` because this import emits 27 derived percentage StatVars
(`_AsAFractionOf_`) requiring post-aggregation ratios
(`100 * sum(subgroup) / sum(sex_total)`). `stat_var_processor.py` can sum counts
for a single StatVar via `#Aggregate`, filter negative sentinels, and alias
renamed columns, but cannot divide one aggregated StatVar by another. Emitting
a compact state/national CSV matching the legacy Excel layout lets
`stat_var_processor.py` reuse `config/SATorACT_Participation_pvmap.csv` for all
57 StatVars.

## Workflow & Key Files

1. `download_statelevel.py` — Downloads the 5 legacy `.xlsx` files to
   `input_files_state/` and probes/extracts raw `SAT and ACT.csv` from 2021–22+
   CRDC ZIPs to `input_files_state/crdc_raw/<year>_crdc_sat_act_school.csv`.
2. `preprocess_statelevel.py` — Aggregates raw CRDC school CSVs (excluding `< 0`
   CRDC sentinels and handling `LEP`→`EL` and optional `*_X` columns) into
   `staged_inputs/<year>_sat_act_participation.csv`.
3. `run_download_process_state.sh` — Runs download → preprocess →
   `stat_var_processor.py` (with cached `stat_vars.mcf` and `--output_counters`)
   and atomically publishes `output_files_state/`.
4. `manifest.json`, `config/SATorACT_Participation_pvmap.csv`,
   `config/SATorACT_Participation_metadata.csv`, `common_output.tmcf`,
   `provenance.mcf`, `validation_config.json`.

## Running & Testing

Running `run_download_process_state.sh` fetches
`gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` via `util/file_util.py` and
therefore requires GCP credentials with read access to `gs://unresolved_mcf`
(unit tests and `statvar_imports_test.py` run hermetically without GCS).

From the repository root (with `.env` active):

```bash
bash statvar_imports/us_urban_school/sat_act_participation/state/run_download_process_state.sh
python3 -m unittest discover -v -s statvar_imports/us_urban_school/sat_act_participation/state -p '*_test.py'
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_urban_school/sat_act_participation/state
```

## Known Limitations

- `common_output.tmcf` intentionally omits `unit` and `scalingFactor` to match
  the pre-existing production schema for 2012–2021 percentage observations
  (adding them changes observation facets across all historical years and
  requires a separate coordinated update).

## Refresh Procedure

Fully automated (`cron_schedule: 0 2 * * 1`). Future biennial CRDC ZIPs (e.g.,
`2025-26-crdc-data.zip`) are discovered automatically, and
`validation_config.json` enforces a relative freshness lag (`>= GREATEST(2024,
CURRENT_DATE year - 4)`).
