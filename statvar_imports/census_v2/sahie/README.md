# US Census Small Area Health Insurance Estimates (SAHIE)

## 1. Import Overview

This project processes and imports the Small Area Health Insurance Estimates (SAHIE) data from the US Census Bureau. The dataset provides annual state- and county-level estimates of health insurance coverage, disaggregated by demographic characteristics such as age, race, sex, and income.

* **Source URL**: [https://www.census.gov/programs-surveys/sahie.html](https://www.census.gov/programs-surveys/sahie.html)
* **Import Type**: Automated
* **Source Data Availability**: Annual releases from the US Census Bureau.
* **Release Frequency**: Annual
* **Notes**: This dataset provides annual state- and county-level estimates of health insurance coverage. Each row represents a specific demographic breakdown for a given county or state.

---

## 2. Preprocessing Steps

The import process is divided into two main stages: downloading the raw data and then processing it to generate the final artifacts for ingestion.

* **Input files**:
  * `download_script.py`: Discovers published annual SAHIE archives from the Census directory index (with hardened ZIP-signature / CDN cache-buster fallback probing), downloads and unzips them into `raw_files/`, and writes header-cleaned UTF-8 CSVs to `input_files/`.
  * `run.sh`: Runs `stat_var_processor.py` in parallel across yearly CSVs (`input_files/sahie_*.csv`, bounded by `MAX_PARALLEL=8`) using a single local copy of `stat_vars.mcf`, then merges shard CSVs, normalizes the TMCF table name (`census_sahie`), and conditionally merges any new StatVar/schema MCFs into `output_files/`.
  * `census_sahie_metadata.csv`: Configuration file for the data processing script.
  * `census_sahie_pv_map.csv`: Property-value mapping file used by the processor.
  * `validation_config.json`: Validation rules for consistency and date freshness checks.

* **Transformation pipeline**:
  1. `download_script.py` discovers available annual releases from 2018 onward, downloads and unzips them into `raw_files/`, and writes the header-cleaned CSV files to `input_files/`.
  2. `run.sh` runs `stat_var_processor.py` in parallel across each yearly CSV in `input_files/`, writing per-year counters to `counters/` and merging the outputs into `output_files/census_sahie.csv`, `output_files/census_sahie.tmcf`, and (when new StatVars are produced) `output_files/census_sahie_stat_vars.mcf`.

* **Data Quality Checks**:
  * Linting is performed on the generated output files using the DataCommons import tool.
  * Automated import validation checks `MAX_DATE_CONSISTENT` and date freshness via `validation_config.json`.

---

## 3. Autorefresh

This import is designed to be autorefreshed.

* **Steps**:
  1. A Cloud Scheduler job, defined in `manifest.json`, runs weekly on Thursday at 11:00 UTC (`0 11 * * 4`).
  2. The job first executes `download_script.py` to discover, download, and clean all available annual data releases.
  3. It then runs `run.sh`, which executes `stat_var_processor.py` in parallel across yearly CSVs (`MAX_PARALLEL=8`) and merges the final artifacts into `output_files/`.
  4. The final, validated output files are uploaded to a GCS bucket for ingestion into the Data Commons Knowledge Graph.

---

## 4. Script Execution Details

To run the import manually, follow these steps in order.

### Step 1: Download and Clean Raw Data

This script downloads all available annual data files, unzips them, and cleans their headers.

**Usage**:
```bash
python3 download_script.py
```
The cleaned source files will be located in `input_files/`.

---


### Step 2: Process the Data

This wrapper script processes all cleaned yearly CSVs in parallel (`MAX_PARALLEL=8`) and merges them into `output_files/census_sahie.csv`, `output_files/census_sahie.tmcf`, and (if any new StatVars are generated) `output_files/census_sahie_stat_vars.mcf`, with per-year counters in `counters/`.

**Usage**:
```bash
bash run.sh
```

---


### Step 3: Validate the Output Files

This command validates the generated files for formatting and semantic consistency before ingestion.

**Usage**:

Lint takes the generated TMCF, MCF, and CSV files per run; `-o` sets the folder for the report (`report.json` and `summary_report.html`).

```bash
java -jar /path/to/datacommons-import-tool.jar lint -o lint_report \
  output_files/census_sahie.csv output_files/census_sahie.tmcf output_files/*.mcf
```
This step ensures that the generated artifacts are ready for ingestion into Data Commons.

---


### Step 4: Run Unit Tests

This script runs unit tests for the `download_script.py` to verify its functionality.

**Usage**:
```bash
python3 download_script_test.py
```
