# US_SAT_ACT_Participation_state

State-level and U.S. national public school SAT/ACT participation counts and
percentages disaggregated by sex, race/ethnicity, IDEA disability status, and
English learner status, sourced from the U.S. Department of Education Office
for Civil Rights (OCR) Civil Rights Data Collection (CRDC).

## Source & Coverage

- **Agency:** U.S. Department of Education, Office for Civil Rights (OCR)
- **Portal:** https://civilrightsdata.ed.gov/data
- **Cadence:** Biennial (`P2Y`)
- **Places (52):** 50 U.S. states, District of Columbia (`geoId/01`–`geoId/56`),
  and the U.S. national total (`country/USA`, covering 50 states, DC, and
  Puerto Rico)
- **StatVars (57):** 30 count StatVars + 27 percentage (`_AsAFractionOf_`)
  StatVars across Total, Male, and Female students
- **Temporal coverage:**
  - **2012–2021 (SY 2011–12, 2013–14, 2015–16, 2017–18, 2020–21):** Legacy
    OCR pre-tabulated state-level Excel workbooks (kept unchanged so historical
    observations maintain exact parity with OCR's published tables).
  - **2022, 2024, and future cycles (SY 2021–22, 2023–24, ...):** Dynamically
    discovered CRDC public-use ZIP archives
    (`https://civilrightsdata.ed.gov/assets/ocr/docs/{YYYY-YY}-crdc-data.zip`),
    aggregated from school-level `SCH/SAT and ACT.csv` into state and national
    tables with `measurementMethod: dcs:DataCommonsAggregate`.

## Why Preprocessing Runs Before `stat_var_processor.py`

OCR stopped publishing standalone state-level Excel workbooks after SY 2017–18,
publishing only school-level CRDC public-use ZIP archives for SY 2021–22,
2023–24, and newer cycles. `preprocess_statelevel.py` runs between download and
`stat_var_processor.py` for two reasons that `stat_var_processor.py` cannot
perform directly:

1. Computing the 27 derived percentage StatVars (`_AsAFractionOf_`) requires
   post-aggregation ratios (`100 * sum(subgroup) / sum(sex_total)`).
2. CRDC school CSVs rename columns across cycles (`SCH_SATACT_LEP_*` →
   `SCH_SATACT_EL_*`, `JJ` → `SCH_JUST`, optional `*_X` columns) and encode
   missing/not-applicable/suppressed values as negative sentinel integers
   (`-3`, `-5`, `-6`, `-9`, `-10`, `-11`) that must be excluded prior to
   summation.

## Workflow & Important Files

Run all commands from `statvar_imports/us_urban_school/sat_act_participation/state/`
(with the repository `.env` active):

1. **Download raw files (`download_statelevel.py`):**
   - Downloads the 5 legacy `.xlsx` workbooks unchanged to `input_files_state/`.
   - Probes biennial/future CRDC public-use ZIPs starting from `2021-22` through
     the current calendar year (rejecting `civilrightsdata.ed.gov`'s Angular
     SPA HTTP 200/206 `text/html` soft-404 pages), streams confirmed ZIPs to a
     temp file, and extracts the raw `SAT and ACT.csv` unchanged to
     `input_files_state/crdc_raw/<year>_crdc_sat_act_school.csv`.
2. **Preprocess CRDC school CSVs (`preprocess_statelevel.py`):**
   - Aggregates `input_files_state/crdc_raw/*_crdc_sat_act_school.csv` into
     `staged_inputs/<year>_sat_act_participation.csv` with
     `measurement_method=DataCommonsAggregate`.
3. **StatVar processing (`run_download_process_state.sh`):**
   - Runs `download_statelevel.py`, then `preprocess_statelevel.py`, caches
     `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` once, and invokes
     `tools/statvar_importer/stat_var_processor.py` on both legacy `.xlsx`
     files and staged CRDC `.csv` files into `output_files_state/` with
     counters written to `counters/`.

Key configuration files:

- `manifest.json` — Import specification (`cron_schedule: 0 2 * * 1`), raw and
  staged `source_files`, `import_inputs`, and `validation_config_file`.
- `config/SATorACT_Participation_pvmap.csv` — Shared PV map supporting both
  legacy school-year workbooks (`2011-12`–`2020-21`) and dynamic
  `observation_year` + `DataCommonsAggregate` staged CRDC CSVs.
- `config/SATorACT_Participation_metadata.csv` — `output_columns` and
  `recon_property` configuration.
- `common_output.tmcf` — Shared TMCF template for all `output_*.csv` files.
- `validation_config.json` — Freshness (`MaxDate >= 2024`), historical
  (`MinDate <= 2012`), and place coverage (`NumPlaces >= 52`) validation rules.
- `provenance.mcf` — Provenance metadata (`sourceReleaseFrequency: "P2Y"`).

## Running Locally & Testing

From the repository root:

```bash
# Run full download, aggregation, and StatVar processing
bash statvar_imports/us_urban_school/sat_act_participation/state/run_download_process_state.sh

# Run Python unit tests
python3 -m unittest discover -v \
  -s statvar_imports/us_urban_school/sat_act_participation/state \
  -p '*_test.py'

# Run StatVar Processor fixture tests
python3 statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_urban_school/sat_act_participation/state
```

## Refresh Procedure

This import is fully automated (`cron_schedule: 0 2 * * 1`). When OCR publishes
a new biennial CRDC public-use ZIP (e.g., `2025-26-crdc-data.zip`),
`download_statelevel.py` discovers it automatically on the next scheduled run.
After a new biennial cycle lands in production, update the `MaxDate` floor in
`validation_config.json` accordingly.
