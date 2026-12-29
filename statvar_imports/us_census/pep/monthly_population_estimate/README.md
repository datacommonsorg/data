# US Census PEP: Monthly National Population Estimates

## About the Dataset

This import ingests monthly national population estimates for the United States
(`country/USA`) from the U.S. Census Bureau Population Estimates Program (PEP),
covering six population series from April 2010 onward (`observationPeriod: P1M`):

- `Count_Person_USResident` (`CensusPEPSurvey`)
- `Count_Person_USResidentOrInUSArmedForcesOverseas` (`CensusPEPSurvey`)
- `Count_Person_Civilian` (`CensusPEPSurvey`)
- `Count_Person_Civilian_NonInstitutionalized` (`CensusPEPSurvey`)
- `Count_Person_ResidesInHousehold` (`CensusPEPSurvey`)
- `Count_Person_InUSArmedForcesOverseas` (`dcAggregate/CensusPEPSurvey`,
  computed as `Resident Population Plus Armed Forces Overseas` minus
  `Resident Population`)

Pre-2010 monthly estimates (`1980-04` to `2010-03`) are frozen upstream and
served from GCS `historic/historic_pre_2010.mcf` (and the historical table in
the internal config).

## Source URLs

- 2010–2019 vintage (`input_url.json`):
  `https://www2.census.gov/programs-surveys/popest/tables/2010-2019/national/totals/na-est2019-01.xlsx`
- 2020+ vintage (auto-discovered by `download.py` via `HEAD` probe from
  `current_year + 1` down to `2025`):
  `https://www2.census.gov/programs-surveys/popest/tables/2020-{YEAR}/national/totals/NA-EST{YEAR}-POP.xlsx`

## Prerequisites & Working Directory

Run all commands from the import directory:
`statvar_imports/us_census/pep/monthly_population_estimate/`

Python dependencies are listed in `import-automation/executor/requirements.txt`
(`requests`, `absl-py`, `openpyxl`, `pandas`).

## Download & Processing Steps

1. **Download (`download.py`):** Fetches the raw `.xlsx` files unchanged into
   `artifacts/USCensusPEP_MonthlyPopulation/input_files/` using polite retries,
   WAF HTML-error detection, and rate limiting from
   `statvar_imports/us_census/pep/download_util.py`. Passes
   `--historic_before=2010` to skip frozen pre-2010 URLs.
2. **StatVar Processor (4 commands, no pre-processing script):**
   - `monthly_population_common_pvmap.csv`: sets constant `country/USA`, `P1M`,
     `CensusPEPSurvey`, carries year section headers (`2010`..`2045`) via
     `#Header,Year`, maps `.January 1`..`.December 1` to `YYYY-MM`, and ignores
     bottom footnote/citation rows.
   - `monthly_population_pvmap.csv`: maps the 5 direct StatVar columns.
   - `monthly_population_armed_forces_pvmap.csv`: computes
     `Count_Person_InUSArmedForcesOverseas` via `#Multiply,-1` on
     `Resident Population` and `#Aggregate,sum` with
     `Resident Population Plus Armed Forces Overseas` (automatically producing
     `dcAggregate/CensusPEPSurvey`).
   - `na_est2019_filter_pvmap.csv`: applies
     `DEFAULT_PV,#Filter,"Allow=observationDate < '2020-04'"` to the two
     `na-est2019-01.xlsx` commands to drop overlapping 2020 months without
     using Excel file-name PV map keys (workaround for b/594756884).
   - `monthly_population_statvar_processor_config.csv`: skips title rows 1–2,
     sets `header_rows,3`, `mapped_columns,1`, and fixes `output_columns` so all
     4 CSVs (`USA_Population_Count*.csv`) share `USA_Population_Count.tmcf`.
   - Note (b/594756884): running `stat_var_processor.py` directly on `.xlsx`
     files writes temporary `artifacts_*.csv` files to the working directory;
     remove them after local runs so they are not committed.

## Important Files

- `manifest.json`: automation spec (weekly schedule `0 16 * * 0`, 5 commands,
  `import_inputs`, `source_files`, `validation_config_file`).
- `download.py`, `download_test.py`, `input_url.json`: raw file downloader and
  unit tests.
- `monthly_population_common_pvmap.csv`, `monthly_population_pvmap.csv`,
  `monthly_population_armed_forces_pvmap.csv`, `na_est2019_filter_pvmap.csv`,
  `monthly_population_statvar_processor_config.csv`: StatVar Processor inputs.
- `provenance.mcf`: provenance node (`processingMethod: dcid:StatVarProcessor`).
- `validation_config.json`, `golden_data/`: `MAX_DATE_LATEST` freshness check
  and golden summary/observation checks.
- `statvar_test_config.json`, `test_data/`: hermetic StatVar Processor import
  tests covering all 4 commands.

## Testing

From the repository root:

```bash
export PYTHON_REQUIREMENTS_INSTALLED=true
./run_tests.sh -p statvar_imports/us_census/pep
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_census/pep/monthly_population_estimate
```

## Refresh Procedure

Automated runs execute weekly (`0 16 * * 0`) via Airflow / Cloud Batch. When
the U.S. Census Bureau publishes a new `NA-EST{YEAR}-POP.xlsx` vintage,
`download.py` discovers it automatically via its `HEAD` probe.
