# India NSS Health Ailments

## 1. Import Overview

This project processes and imports health ailment data from the **National Sample Survey (NSS) Report No. 556 on Health in India**. The dataset provides a profile of ailments, healthcare facility usage, and expenditures based on a survey.

* **Source URL**: [https://ndap.niti.gov.in/dataset/7300](https://ndap.niti.gov.in/dataset/7300)
* **Import Type**: Semi-Automated (weekly cron in `manifest.json`: `0 10 * * 6`). See [Checking for New Tables](#checking-for-new-tables).
* **Source Data Availability**: Released by NDAP (NITI Aayog) based on periodic NSS survey rounds. Not updated on a regular cadence.
* **Release Frequency**: Ad-hoc (typically once every 5 years)
* **Notes**: The dataset includes metrics on various ailments as reported during NSS rounds. Each row represents health-related observations per ailment per state per year.

---

## 2. Preprocessing Steps

Before ingestion, the following preprocessing is done:

* **Input files**:

  * `india_nss_health_ailments.csv`: Raw input data
  * `india_nss_health_ailments_pvmap.csv`: Property-value mapping
  * `india_nss_health_ailments_place_resolved.csv`: Geo resolution data for Indian states/UTs
  * `india_nss_health_ailments_metadata.csv`: StatVar metadata (used by `stat_var_processor.py`)
* **Transformation pipeline**:

  * Columns are cleaned and standardized to match StatVar expectations.
  * StatVars are generated using `stat_var_processor.py`.
  * Output is written to `output/IndiaNSS_HealthAilments_output.csv` and corresponding `output/IndiaNSS_HealthAilments_output.tmcf`.
* **Data Quality Checks**:

  * Linting is performed using the DataCommons import tool JAR
  * Known warnings:

    * Missing values in `unit` and `scalingFactor` columns for rows 2–31. These must be validated and fixed manually.

---

## 3. Autorefresh Type

**Semi-Automated** (`dcid:GCPCloudRunSemiAutomaticRefresh`)

* **Steps** (run on the weekly schedule in `manifest.json`):

  1. Download raw data using `download_script.py`
  2. Preprocess using `stat_var_processor.py`
  3. Run linting and validation
* **When a manual change is needed**:

  * If NDAP publishes a table for a new survey round, add it (see below).
  * If NDAP changes the indicators or dimensions of dataset 7300, update `_QUERY_PARAMS` in `download_script.py`.
  * If the NDAP API key stops working, replace it (see Section 5).

### Checking for New Tables

The weekly run downloads dataset 7300 without any manual steps. It can't find new tables, because the dataset number is fixed in `download_script.py`. NDAP publishes each NSS survey round as new tables, and this import only covers Round 75, so check for a later round at least once a year:

1. Open NDAP's [search results for the survey](https://ndap.niti.gov.in/search?query=National%20Sample%20Survey). You don't need to log in. The **Recently Added Datasets** tab on the [NDAP home page](https://ndap.niti.gov.in/) also lists new tables.
2. Look for a **Social Consumption - Health** collection from a later round. In it, find the table that matches the one this import uses:

   | NDAP table | Dataset |
   | --- | --- |
   | National Sample Survey (NSS) Round 75 - Social Consumption - Health - Broad Ailment Category | 7300 |

3. If there's a new table, log in and open it. Its dataset number is at the end of the page address. Create an API key for it by following step 1 of [Key Rotation](../ndap/README.md#key-rotation), and store the key in a new Secret Manager secret named `ndap-api-key-<dataset>`. The import job's service account needs the Secret Accessor role on that secret.
4. Change `download_script.py` to download the new table as well as dataset 7300, and update the PV map to match.
5. Test the import and send a pull request. After it's merged, check that the next weekly run succeeds and includes the new round.

---

## 4. Script Execution Details

### Script 1: `download_script.py`

**Usage**:

```bash
python3 download_script.py
```

**Output**: `india_nss_health_ailments.csv`

**Purpose**: Downloads the raw data from the NDAP API and saves it as `india_nss_health_ailments.csv`. It reads the NDAP API key from Secret Manager.

---

### Script 2: `stat_var_processor.py`

**Usage**:

```bash
python3 stat_var_processor.py \
  --input_data='india_nss_health_ailments.csv' \
  --pv_map='india_nss_health_ailments_pvmap.csv' \
  --places_resolved_csv='india_nss_health_ailments_place_resolved.csv' \
  --config_file='india_nss_health_ailments_metadata.csv' \
  --output_path=output/IndiaNSS_HealthAilments_output \
  --output_counters=counters/IndiaNSS_HealthAilments_counters.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

**Purpose**: Generates StatVar MCF and cleaned observation CSV (`output/IndiaNSS_HealthAilments_output.csv`, `output/IndiaNSS_HealthAilments_output.tmcf`)

---

### Script 3: Java Linting Tool

**Usage**:

```bash
java -jar '/path/to/datacommons-import-tool.jar' lint \
  'output/IndiaNSS_HealthAilments_output.csv' \
  'output/IndiaNSS_HealthAilments_output.tmcf'
```

**Purpose**: Validates final CSV+TMCF for formatting and semantic consistency before ingestion

---

## 5. Configuration & Troubleshooting

### NDAP API Key

NDAP issues a separate API key for each dataset. `download_script.py` reads the key for dataset 7300 from the Secret Manager secret `ndap-api-key-7300`, in the GCP project the job runs in.

For local runs, set `GOOGLE_CLOUD_PROJECT` to a project whose secret you can read, or set the key directly:

```bash
export NDAP_API_KEY_7300="<your-ndap-dataset-7300-api-key>"
```

Do **not** store the key in GCS, in the repository, or in `user_script_env`.

### Replacing the API Key

If the download script fails with `Invalid API Key`, follow [Key Rotation](../ndap/README.md#key-rotation) using dataset 7300 and the secret `ndap-api-key-7300`.
