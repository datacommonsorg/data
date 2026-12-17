# New York Diabetes Data

## 1. Import Overview

This project processes and imports data on the percentage of adults with diagnosed diabetes in New York, provided by the New York State Department of Health. The dataset provides annual county-level estimates for the years 2016, 2018, and 2021.

*   **Source URL**: [https://www.health.ny.gov/statistics/prevention/injury_prevention/information_for_action/](https://www.health.ny.gov/statistics/prevention/injury_prevention/information_for_action/)
*   **Import Type**: Semi-Automated (`dcid:GCPCloudRunSemiAutomaticRefresh` — manual GCS staging + scheduled Cloud Batch pipeline)
*   **Source Data Availability**: Data is available for 2016, 2018, and 2021.
*   **Release Frequency**: No fixed frequency.
*   **Notes**: This dataset provides county-level estimates of the percentage of adults with diagnosed diabetes. The data originates from the Behavioral Risk Factor Surveillance System (BRFSS).

---

## 2. Preprocessing Steps

The import process involves running a processing script on manually downloaded source data to generate the final artifacts for ingestion.

*   **Input files**:
    *   `input_files/`: This directory contains the raw data files for each year (2016, 2018, 2021).
    *   `*_metadata.csv`: Configuration files for the data processing script for each year.
    *   `*_pv_map.csv`: Property-value mapping files used by the processor for each year.
    *   `*_place_resolver.csv`: Files to map place names to DCIDs for each year.

*   **Transformation pipeline**:
    1.  The raw data for each year is manually downloaded and placed in the `input_files/` directory.
    2.  The `stat_var_processor.py` tool is run separately for each year's data.
    3.  The processor uses the corresponding `_metadata.csv`, `_pv_map.csv`, and `_place_resolver.csv` files to generate the final `_output_YYYY.csv` and a common `_output.tmcf` file, placing them in the `output_files/` directory.

*   **Data Quality Checks**:
    *   The `dc_generated/` directory contains `report.json` and `summary_report.html`, which provide validation and summary statistics for the generated data.

---

## 3. Semi-Automated Import & Manual Staging Steps

Refresh mode is **Semi-Automated** (`dcid:GCPCloudRunSemiAutomaticRefresh`). Cloud Batch executes `run.sh` on a schedule and reads CSV inputs exclusively from `gs://unresolved_mcf/nyu_diabetes/adult_diabetes/input_files/*.csv` with no automated external download step. New releases must be manually downloaded, extracted, and staged to GCS.

### Manual Steps
1. Download the latest NY adult diabetes tables/PDFs from `https://www.health.ny.gov/statistics/prevention/injury_prevention/information_for_action/`.
2. Extract the county-level CSV files matching the existing column schema in `input_files/`.
3. Stage the CSV files to GCS so the scheduled Cloud Batch pipeline picks them up:
   ```bash
   gcloud storage cp <local_csv_files> \
     gs://unresolved_mcf/nyu_diabetes/adult_diabetes/input_files/
   ```
4. The scheduled pipeline (or a manual `run.sh` invocation) downloads those CSV files from GCS into local `input_files/` and runs `stat_var_processor.py`.

---

## 4. Script Execution Details

To run the import manually, execute the processing scripts as detailed below.

### Process the Data

These scripts process the input files for each year to generate the final `_output_YYYY.csv` files and the `_output.tmcf` template.

**Usage**:
```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/ny_percentage_of_adults_with_diagnosed_diabetes_by_county_2016_data.csv \
  --pv_map=ny_diabetes_pv_map.csv \
  --config_file=ny_diabetes_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --places_resolved_csv=ny_diabetes_place_resolver.csv \
  --output_path=output_files/ny_percentage_of_adults_with_diagnosed_diabetes_by_county_output_2016

python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/ny_percentage_of_adults_with_diagnosed_diabetes_by_county_2018_data.csv \
  --pv_map=ny_diabetes_pv_map.csv \
  --config_file=ny_diabetes_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --places_resolved_csv=ny_diabetes_place_resolver.csv \
  --output_path=output_files/ny_percentage_of_adults_with_diagnosed_diabetes_by_county_output_2018

python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/ny_percentage_of_adults_with_diagnosed_diabetes_by_county_2021_data.csv \
  --pv_map=ny_diabetes_pv_map.csv \
  --config_file=ny_diabetes_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --places_resolved_csv=ny_diabetes_place_resolver.csv \
  --output_path=output_files/ny_percentage_of_adults_with_diagnosed_diabetes_by_county_output_2021
```

---

### Step 5: Validate the Output Files

This command validates the generated files for formatting and semantic consistency before ingestion.

**Usage**:

Lint takes one TMCF with its CSV files per run; `-o` sets the folder for the report (`report.json` and `summary_report.html`).

```bash
for year in 2016 2018 2021; do
  name=ny_percentage_of_adults_with_diagnosed_diabetes_by_county_output_$year
  java -jar /path/to/datacommons-import-tool.jar lint -o lint_report/$year \
    output_files/$name.csv output_files/$name.tmcf
done
```
This step ensures that the generated artifacts are ready for ingestion into Data Commons.

---

