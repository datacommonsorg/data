# FEMA National Risk Index (`USFEMA_NationalRiskIndex`)

This directory imports the [FEMA National Risk Index (NRI)](https://hazards.fema.gov/nri/) dataset into Data Commons using StatVar Processor.

## Source and Dataset Coverage

- **Source:** Federal Emergency Management Agency (FEMA) National Risk Index ([data resources](https://hazards.fema.gov/nri/data-resources)), fetched via public paginated ArcGIS FeatureServer REST APIs:
  - Counties: `https://services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services/National_Risk_Index_Counties/FeatureServer/0/query`
  - Census Tracts: `https://services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services/National_Risk_Index_Census_Tracts/FeatureServer/0/query`
- **Geographic coverage:** All U.S. counties and territories (`geoId/<5-digit STCOFIPS>`) and U.S. census tracts (`geoId/<11-digit TRACTFIPS>`).
- **Variables:** 59 existing Data Commons StatisticalVariables across 79 source columns covering composite metrics (`RISK_VALUE`, `RISK_SCORE`, `EAL_SCORE`, `EAL_VALT`, `SOVI_SCORE`, `RESL_SCORE`, `CRF_VALUE`) and 18 individual natural hazards (`AVLN`, `CFLD`, `CWAV`, `DRGT`, `ERQK`, `HAIL`, `HWAV`, `HRCN`, `ISTM`, `LNDS`, `LTNG`, `IFLD`, `SWND`, `TRND`, `TSUN`, `VLCN`, `WFIR`, `WNTW`), each with Expected Annual Loss (`_EALT` in `USDollar`, `_EALS` in `FemaNationalRiskScore`), Risk Index Value (`_RISKV`, unitless), and Risk Index Score (`_RISKS` in `FemaNationalRiskScore`).
- **Temporal coverage:** Latest published FEMA NRI snapshot (`NRI_VER`, parsed from `"Month YYYY"` to `YYYY-MM`, e.g., `2025-12`). FEMA publishes NRI updates roughly every 1–2 years.
- **License:** Public Domain ([FEMA copyright notice](https://www.fema.gov/about/website-information#copyright)).

## Prerequisites

- Repository Python virtual environment created from the repository root (`./run_tests.sh -r`).
- `DC_API_KEY` environment variable set when running `stat_var_processor.py` with live schema reconciliation or `dc-import`.
- Read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` for `--existing_statvar_mcf`.

## Working Directory

Run all download and `stat_var_processor.py` commands below from this directory:

```bash
cd statvar_imports/us_fema/national_risk_index
```

Run repository test and lint commands from the repository root (`../../../`).

## Download and Processing Steps

No pre-processing script is used; all transformations are handled in `stat_var_processor.py` via PV maps and config.

1. **Download source CSVs** (writes `NRI_Table_Counties.csv` and `NRI_Table_CensusTracts.csv` atomically into `artifacts/USFEMA_NationalRiskIndex/input_files/`, following ArcGIS `exceededTransferLimit` pagination with structured logging and transient error retries):

   ```bash
   ../../../.env/bin/python download_data.py \
     --output_dir=artifacts/USFEMA_NationalRiskIndex/input_files
   ```

2. **Process county-level observations** (`STCOFIPS` zero-padded to 5 digits, `NRI_VER` formatted via `format_date(Data, '%Y-%m')`):

   ```bash
   ../../../.env/bin/python ../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/USFEMA_NationalRiskIndex/input_files/NRI_Table_Counties.csv \
     --pv_map=us_fema_nri_pvmap.csv,us_fema_nri_counties_places_pvmap.csv \
     --config_file=us_fema_nri_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/USFEMA_NationalRiskIndex/output/fema_nri_counties \
     --output_counters=artifacts/USFEMA_NationalRiskIndex/counters/fema_nri_counties_counters.csv
   ```

3. **Process census-tract-level observations** (`TRACTFIPS` zero-padded to 11 digits, `NRI_VER` formatted via `format_date(Data, '%Y-%m')`; uses a separate places PV map so `STCOFIPS` is ignored):

   ```bash
   ../../../.env/bin/python ../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/USFEMA_NationalRiskIndex/input_files/NRI_Table_CensusTracts.csv \
     --pv_map=us_fema_nri_pvmap.csv,us_fema_nri_tracts_places_pvmap.csv \
     --config_file=us_fema_nri_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/USFEMA_NationalRiskIndex/output/fema_nri_counties_tracts \
     --output_counters=artifacts/USFEMA_NationalRiskIndex/counters/fema_nri_counties_tracts_counters.csv
   ```

### Important Processing Notes

- **Two sequential commands, one `import_inputs` entry:** Counties and Tracts share `us_fema_nri_pvmap.csv`, `us_fema_nri_statvar_processor_config.csv`, and identical `output_columns` (`observationAbout,observationDate,variableMeasured,value,unit,#input`), writing `fema_nri_counties.tmcf`, `fema_nri_counties.csv`, and `fema_nri_counties_tracts.csv` under `artifacts/USFEMA_NationalRiskIndex/output/`.
- **Header-only PV mapping (`header_rows,1` + `mapped_rows,1`):** Because all PV map keys are row-1 column headers (`STCOFIPS`, `TRACTFIPS`, `NRI_VER`, and the 79 metrics), `mapped_rows,1` avoids per-row PV-map lookups and does not depend on column positions.
- **Full float64 precision (`output_precision_digits,None`):** Disables default 5-decimal rounding so tiny hazard risk/loss values (down to ~`1e-22`) remain exact.
- **Reconciliation scope (`recon_property`):** Restricts schema reconciliation to schema/StatVar properties (`variableMeasured,unit,populationType,measuredProperty,naturalHazardType,measurementQualifier`) so numeric values and ~88k place DCIDs are not queried against the Data Commons API.
- **Validation:** `validation_config.json` merges with `tools/import_validation/validation_config.json` to check `DELETED_RECORDS_PERCENT` (global default `<= 0.1%`), `LINT_ERROR_COUNT` (`<= 50`, covering 2 Northern Mariana Islands census tracts absent from the KG), `MAX_DATE_CONSISTENT`, `SQL_VALIDATOR` date freshness (`MaxDate` year within 2 years of current year), and `GOLDENS_CHECK` against `golden_data/golden_summary_report.csv` and `golden_data/golden_observations.csv`.

## Important Files

- `manifest.json`: Automated refresh specification (`USFEMA_NationalRiskIndex`, weekly Thursday 06:30 UTC).
- `download_data.py` / `download_data_test.py`: Paginated ArcGIS FeatureServer downloader with `exceededTransferLimit` handling, structured logging, transient JSON error retries, atomic CSV writes, and unit tests.
- `us_fema_nri_pvmap.csv`: Shared topic PV map mapping `NRI_VER` and 79 composite/hazard columns to 59 existing StatVars.
- `us_fema_nri_counties_places_pvmap.csv` / `us_fema_nri_tracts_places_pvmap.csv`: Place PV maps for 5-digit county FIPS (`STCOFIPS`) and 11-digit tract FIPS (`TRACTFIPS`).
- `us_fema_nri_statvar_processor_config.csv`: Shared StatVar Processor config for Counties and Census Tracts.
- `provenance.mcf`: Provenance metadata node `dc/base/USFEMA_NationalRiskIndex`.
- `validation_config.json` and `golden_data/`: Import validation overrides and golden reference sets.
- `statvar_test_config.json` and `test_data/`: Hermetic StatVar Processor test configuration and compact 3-row fixtures covering all 59 StatVars and 79 columns.

## Testing

From the repository root:

```bash
export PYTHON_REQUIREMENTS_INSTALLED=true
./run_tests.sh -p statvar_imports/us_fema/national_risk_index
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_fema/national_risk_index
./run_tests.sh -l
```

## Refresh Procedure

The import runs automatically on the weekly cron schedule (`30 6 * * 4`, Thursday 06:30 UTC) via Cloud Batch / Airflow with default worker sizing (`n2-standard-8`). When FEMA publishes a new NRI edition (for example moving `NRI_VER` from `December 2025` to a new release date), all observations shift to the new `observationDate`, which triggers `check_deleted_records_percent` (`100%` previous-date replacement) and `check_goldens_summary_report` (since `golden_data/golden_summary_report.csv` pins `MinDate` and `NumPlaces`). Review the validation report, refresh `golden_data/golden_summary_report.csv` (and `golden_data/golden_observations.csv` only if covered place DCIDs in `observationAbout` change, not when metric values change), and manually accept the new version once verified.
