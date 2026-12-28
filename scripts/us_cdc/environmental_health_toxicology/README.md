## Importing CDC Air Quality and Precipitation Index Data
Author: Padma Gundapaneni @padma-g

## Table of Contents
1. [About the Dataset](#about-the-dataset)
    1. [Download URL](#download-url)
    2. [Overview](#overview)
    3. [Notes and Caveats](#notes-and-caveats)
    4. [License](#license)
    5. [Dataset Documentation and Relevant Links](#dataset-documentation-and-relevant-links)
2. [About the Import](#about-the-import)
    1. [Artifacts](#artifacts)
    2. [Import Procedure](#import-procedure)
3. [Source ID Maintenance & Recent Updates](#source-id-maintenance--recent-updates)
    1. [Recent Updates (2021-2022 Census Tract Shards)](#recent-updates-2021-2022-census-tract-shards)
    2. [Current Socrata Resource IDs (4 `CDC_*` Imports)](#current-socrata-resource-ids-4-cdc_-imports)
    3. [Checklist When a Source ID Changes or New Years Are Published](#checklist-when-a-source-id-changes-or-new-years-are-published)

## About the Dataset

### Download URL
The air quality data can be downloaded from [the CDC website](https://data.cdc.gov/browse?category=Environmental+Health+%26+Toxicology&sortBy=last_modified&page=1).

The precipitation index data can be downloaded from the following links:
* [Palmer Drought Severity Index](https://data.cdc.gov/Environmental-Health-Toxicology/Palmer-Drought-Severity-Index-1895-2016/en5r-5ds4)
* [Standardized Precipitation Evapotranspiration Index](https://data.cdc.gov/Environmental-Health-Toxicology/Standardized-Precipitation-Evapotranspiration-Inde/6nbv-ifib)
* [Standardized Precipitation Index](https://data.cdc.gov/Environmental-Health-Toxicology/Standardized-Precipitation-Index-1895-2016/xbk2-5i4e)

All the downloaded data is in .csv format. 

### Overview
The air quality data comes from the CDC and the EPA. The datasets contain "modeled predictions of PM2.5 and ozone levels from the EPA's Downscaler model". According to the CDC, "these data are used by the CDC's National Environmental Public Health Tracking Network to generate air quality measures."

The precipitation index data comes from the CDC and the Cooperative Institute for Climate and Satellites. The datasets contain "monthly Standardized Precipitation Evapotranspiration Index (SPEI) data from 1895-2016 provided by the Cooperative Institute for Climate and Satellites - North Carolina". According to the CDC, "these data are used by the CDC's National Environmental Public Health Tracking Network to generate drought measures."

In this effort, we imported the census tract-level and county-level PM2.5 and ozone level data for the years 2001-2022. We also imported at the county level the Palmer Drought Severity Index (PDSI) for years 1895-2016, the Standardized Precipitation Evapotranspiration Index (SPEI) for years 1895-2016, and the Standardized Precipitation Index (SPI) for years 1895-2016.

Among the air quality datasets, census tract-level datasets contain estimates of the mean predicted concentration and associated standard error, while county-level datasets contain estimates of the mean predicted concentration, the median predicted concentration, the maximum predicted concentration, and the population-weighted predicted concentration.

The precipitation index datasets contain precipitation index data for a given year, month, and county.

### Notes and Caveats

**Refresh Mode: Semi-Automated (`dcid:GCPCloudRunSemiAutomaticRefresh`) for Air Quality imports (`CDC_PM25CensusTract`, `CDC_OzoneCensusTract`, `CDC_PM25County`, `CDC_OzoneCounty`).** These four imports read fixed Socrata resource URLs from a GCS-hosted `import_configs.json` rather than discovering new datasets automatically (unlike `CDCPM25`). When CDC publishes new air-quality releases, operators must manually update the configuration:

1. Check [data.cdc.gov Environmental Health & Toxicology](https://data.cdc.gov/browse?category=Environmental+Health+%26+Toxicology&sortBy=last_modified&page=1) for new Socrata resource IDs/URLs for the PM2.5 and Ozone county/census-tract datasets.
2. Update `import_configs.json` with the new download URLs and output filenames.
3. Upload the updated config to GCS so the scheduled Cloud Batch runs pick up the new URLs:
   ```bash
   gcloud storage cp import_configs.json gs://unresolved_mcf/cdc/environmental/import_configs.json
   ```

### License
The data is made available for public-use by the [CDC](https://www.cdc.gov/nchs/data_access/ftp_data.htm). Users of CDC National Center for Health Statistics Data must comply with the CDC's [data use agreement](https://www.cdc.gov/nchs/data_access/restrictions.htm).

### Dataset Documentation and Relevant Links
These data were collected as part of the [CDC National Environment Public Health Tracking Network](https://ephtracking.cdc.gov/). The documentation for the air quality datasets is accessible [here](https://www.cdc.gov/nceh/tracking/topics/AirQuality.htm). The documentation for the drought data sets is accessible [here](https://www.cdc.gov/nceh/tracking/topics/Drought.htm).

## About the Import

### Artifacts

#### Scripts
[`parse_air_quality.py`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/parse_air_quality.py)

[`parse_precipitation_index.py`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/parse_precipitation_index.py)

#### Test Scripts
[`parse_air_quality_test.py`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/parse_air_quality_test.py)

[`parse_precipitation_index_test.py`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/parse_precipitation_index_test.py)

#### Test Files
[`small_Ozone_County.csv`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/test_data/small_Ozone_County.csv)

[`small_Ozone_County_expected.csv`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/test_data/small_Ozone_County_expected.csv)

[`small_Palmer.csv`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/test_data/small_Palmer.csv)

[`small_Palmer_expected.csv`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/test_data/small_Palmer_expected.csv)

#### tMCFs
* [`OzoneCountyPollution.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCountyPollution.tmcf)
* [`PM25CountyPollution.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CountyPollution.tmcf)
* [`CDCPM25.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/CDCPM25.tmcf)
* **Sharded PM2.5 Census Tract tMCFs:** [`PM25CensusTractPollution_part1.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CensusTractPollution_part1.tmcf), [`part2`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CensusTractPollution_part2.tmcf), [`part3`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CensusTractPollution_part3.tmcf), [`part4`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CensusTractPollution_part4.tmcf), [`PM25CensusTractPollution.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CensusTractPollution.tmcf) (shard 4 / 2021-2022)
* **Sharded Ozone Census Tract tMCFs:** [`OzoneCensusTractPollution_part1.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCensusTractPollution_part1.tmcf), [`part2`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCensusTractPollution_part2.tmcf), [`part3`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCensusTractPollution_part3.tmcf), [`part4`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCensusTractPollution_part4.tmcf), [`OzoneCensusTractPollution.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCensusTractPollution.tmcf) (shard 4 / 2021-2022)
* [`PalmerDroughtSeverityIndex.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PalmerDroughtSeverityIndex.tmcf)
* [`StandardizedPrecipitationEvapotranspirationIndex.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/StandardizedPrecipitationEvapotranspirationIndex.tmcf)
* [`StandardizedPrecipitationIndex.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/StandardizedPrecipitationIndex.tmcf)

### Import Procedure

#### Processing Steps

To clean the air quality data files, run:

1. Import name: CDC_PM25CensusTract
 
 To download the air quality data files, run:
```
    python3 download_files.py CDC_PM25CensusTract
```
   Command to process the file
   ===========================
```
   $ python3 scripts/us_cdc/environmental_health_toxicology/parse_air_quality.py CDC_PM25CensusTract
```
2. Import name: CDC_OzoneCensusTract

    To download the air quality data files, run:
```
    python3 download_files.py CDC_OzoneCensusTract
```
   Command to process the file
   ===========================
```
   $ python3 scripts/us_cdc/environmental_health_toxicology/parse_air_quality.py CDC_OzoneCensusTract
```
3. Import name: CDC_PM25County

    To download the air quality data files, run:
```
    python3 download_files.py CDC_PM25County
```
   Command to process the file
   ===========================
```
   $ python3 scripts/us_cdc/environmental_health_toxicology/parse_air_quality.py CDC_PM25County
```
4. Import name: CDC_OzoneCounty

    To download the air quality data files, run:
```
    python3 download_files.py CDC_OzoneCounty
```
   Command to process the file
   ===========================
```bash
   $ python3 scripts/us_cdc/environmental_health_toxicology/parse_air_quality.py CDC_OzoneCounty
```
5. Import name: `CDCPM25` (Daily County-Level Mean PM2.5 Concentrations, `2001–present`, StatVar `dc/fq3eh9gc5xc4h` with `measurementMethod: dcid:CDCHealthTracking`)

    From `scripts/us_cdc/environmental_health_toxicology/` (with `.env` activated from the repository root via `./run_tests.sh -r && source .env/bin/activate`), run:
```bash
   $ python3 download_files.py --config_file=import_configs.json CDCPM25
   $ python3 parse_air_quality.py --config_file=import_configs.json CDCPM25
```
   **Additional processing performed for `CDCPM25`:**
   - **Dynamic Socrata Dataset Discovery with Fallback**: `download_files.py` queries the Socrata Catalog API (`https://api.us.socrata.com/api/catalog/v1?domains=data.cdc.gov&only=datasets&q=Daily+County-Level+PM2.5+Concentrations`), archives the raw JSON catalog response to `input_files/socrata_catalog_pm25_county.json`, and selects the newest non-archived CDC County PM2.5 dataset matching the required schema (falling back to `https://data.cdc.gov/resource/53mz-4zqd.csv` in `import_configs.json`), then downloads the full dataset in deterministic `$order=:id` pages verifying per-page row counts. Record-count API responses are saved to `input_files/<input_stem>_record_count.json`, and raw response bodies from failed HTTP or validation attempts are retained as flat `*.error` files (plus `*.partial` for already-downloaded pages of an interrupted paginated download) under `input_files/` so `source_files: ["input_files/*"]` in `manifest.json` copies them to GCS for troubleshooting without exposing incomplete data as the final input CSV.
   - **Date & County FIPS Normalization**: `parse_air_quality.py` converts `%d%b%Y` dates (`01JAN2001`) to ISO `YYYY-MM-DD`, validates and zero-pads state/county FIPS codes into `dcid = geoId/XXXXX` (supporting both 1–3 digit county sub-codes and 5-digit state+county FIPS codes), drops non-numeric `pm25_mean_pred` placeholders (such as `.`), and preserves exact numeric decimal strings.
   - **Deterministic 5-Year Sharding**: Writes `output/CDCPM25_0.csv` (`2001–2005`), `output/CDCPM25_1.csv` (`2006–2010`), `output/CDCPM25_2.csv` (`2011–2015`), and `output/CDCPM25_3.csv` (`2016+`, accumulating `2023+` on future refreshes so historical shards do not shift rows), mapped via `CDCPM25.tmcf` and validated with `validation_config_cdcpm25.json`.
   - **Auto-Refresh Schedule**: Configured in `manifest.json` (`cron_schedule`: `30 5 * * 0`, weekly Sunday `05:30 UTC`; commit footer `SCHEDULES=scripts/us_cdc/environmental_health_toxicology:CDCPM25`).

### Note:
=========
=> "import_configs.json" file is uploaded on the GCP which includes the configurations of the import such as source urls, input and output filenames.
    GCP location: "unresolved_mcf/cdc/environmental/import_configs.json"
    download_files.py and parse_air_quality.py scripts reads this config file for download and process the files respectively (`CDCPM25` reads the version-controlled `import_configs.json` directly via `--config_file=import_configs.json` and auto-discovers newer CDC County PM2.5 Socrata dataset IDs).
    Future urls should be include in this config file for processing the upcoming data.
=> Downloaded files are available in "input_files" directory.
=> Output files are generated on "output" directory.
#### Testing

##### Test Air Quality Download and Cleaning Scripts

From the repository root, run:

```bash
$ ./run_tests.sh -p scripts/us_cdc/environmental_health_toxicology
$ ./run_tests.sh -l
```

##### Test Precipitation Index Data Cleaning Script

To test the precipitation index data cleaning script, run:

```bash
$ python3 parse_precipitation_index_test.py
```

The expected output of this test can be found in [`small_Palmer_expected.csv`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/test_data/small_Palmer_expected.csv).

#### Processing Steps

To clean the precipitation index data files, run: 

```bash
$ python3 parse_precipitation_index.py input_file_name output_file_name
```

## Source ID Maintenance & Recent Updates

### Recent Updates (2021-2022 Census Tract Shards)

CDC publishes County and Census Tract air quality updates differently on `data.cdc.gov`:

* **County imports (`CDC_PM25County`, `CDC_OzoneCounty`)** are released as a single consolidated Socrata dataset spanning `2001–latest` (`53mz-4zqd` for PM2.5, `3vxk-q2jk` for Ozone).
* **Census Tract imports (`CDC_PM25CensusTract`, `CDC_OzoneCensusTract`)** are split into multi-year Socrata datasets. CDC froze the `2016–2020` datasets (`96sd-hxdt`, `hf2a-3ebq`) and published **`2021–2022` under net-new Socrata resource IDs** (`vpk8-vfhm` for PM2.5, `b72x-p96c` for Ozone; `61,156,480` rows each).

Because the four `CDC_*` imports read explicit Socrata URLs from `gs://unresolved_mcf/cdc/environmental/import_configs.json`, weekly scheduled runs continued downloading only `2001–2020`, observed zero diff in BigQuery differ, and exited with `ET SKIP`.

**What changed to ingest `2021–2022` (shard 4):**
1. **Runtime GCS config (`gs://unresolved_mcf/cdc/environmental/import_configs.json`):** Appended shard 4 (`vpk8-vfhm.csv` → `PM2.5CensusTract_4.csv` for `CDC_PM25CensusTract`; `b72x-p96c.csv` → `Census_Tract_Level_Ozone_Concentrations_4.csv` for `CDC_OzoneCensusTract`). No script changes were required because `download_files.py` already paginates `"CensusTract"` imports with `$order=:id` and `parse_air_quality.py` processes all entries in `files`.
2. **`manifest.json`:** Added `input4` (`PM25CensusTractPollution.tmcf` + `output/PM2.5CensusTract_4.csv` and `OzoneCensusTractPollution.tmcf` + `output/Census_Tract_Level_Ozone_Concentrations_4.csv`) for `CDC_PM25CensusTract` and `CDC_OzoneCensusTract`.
3. **Provenance MCFs:** Appended `https://data.cdc.gov/resource/vpk8-vfhm.csv` to `CDC_PM25CensusTract_provenance.mcf` and `https://data.cdc.gov/resource/b72x-p96c.csv` to `CDC_OzoneCensusTract_provenance.mcf`.
4. **Config scope note:** The four `CDC_*` imports read `gs://unresolved_mcf/cdc/environmental/import_configs.json` at runtime (`--config_file` default in `download_files.py` and `parse_air_quality.py`), whereas `CDCPM25` reads the checked-in `import_configs.json` directly via `--config_file=import_configs.json`.

### Current Socrata Resource IDs (4 `CDC_*` Imports)

Active runtime URLs in `gs://unresolved_mcf/cdc/environmental/import_configs.json`:

| Import Name | Release Pattern | Years | Socrata Resource ID | Output CSV(s) | Provenance MCF |
| --- | --- | --- | --- | --- | --- |
| `CDC_PM25CensusTract` | Multi-year shards (append new ID) | `2001–2005` | `v5qq-ktfc` | `output/PM2.5CensusTract_0.csv` | `CDC_PM25CensusTract_provenance.mcf` |
| `CDC_PM25CensusTract` | Multi-year shards (append new ID) | `2006–2010` | `ujra-cbx5` | `output/PM2.5CensusTract_1.csv` | `CDC_PM25CensusTract_provenance.mcf` |
| `CDC_PM25CensusTract` | Multi-year shards (append new ID) | `2011–2015` | `qjxm-7fny` | `output/PM2.5CensusTract_2.csv` | `CDC_PM25CensusTract_provenance.mcf` |
| `CDC_PM25CensusTract` | Multi-year shards (append new ID) | `2016–2020` | `96sd-hxdt` | `output/PM2.5CensusTract_3.csv` | `CDC_PM25CensusTract_provenance.mcf` |
| `CDC_PM25CensusTract` | Multi-year shards (append new ID) | `2021–2022` | `vpk8-vfhm` | `output/PM2.5CensusTract_4.csv` | `CDC_PM25CensusTract_provenance.mcf` |
| `CDC_OzoneCensusTract` | Multi-year shards (append new ID) | `2001–2005` | `v76h-zdce` | `output/Census_Tract_Level_Ozone_Concentrations_0.csv` | `CDC_OzoneCensusTract_provenance.mcf` |
| `CDC_OzoneCensusTract` | Multi-year shards (append new ID) | `2006–2010` | `xm94-zmtx` | `output/Census_Tract_Level_Ozone_Concentrations_1.csv` | `CDC_OzoneCensusTract_provenance.mcf` |
| `CDC_OzoneCensusTract` | Multi-year shards (append new ID) | `2011–2015` | `847z-pxin` | `output/Census_Tract_Level_Ozone_Concentrations_2.csv` | `CDC_OzoneCensusTract_provenance.mcf` |
| `CDC_OzoneCensusTract` | Multi-year shards (append new ID) | `2016–2020` | `hf2a-3ebq` | `output/Census_Tract_Level_Ozone_Concentrations_3.csv` | `CDC_OzoneCensusTract_provenance.mcf` |
| `CDC_OzoneCensusTract` | Multi-year shards (append new ID) | `2021–2022` | `b72x-p96c` | `output/Census_Tract_Level_Ozone_Concentrations_4.csv` | `CDC_OzoneCensusTract_provenance.mcf` |
| `CDC_PM25County` | Single consolidated ID (replace ID) | `2001–2022` | `53mz-4zqd` | `output/PM25county_0.csv` – `_3.csv` | `CDC_PM25County_provenance.mcf` |
| `CDC_OzoneCounty` | Single consolidated ID (replace ID) | `2001–2022` | `3vxk-q2jk` | `output/OzoneCounty.csv` | `CDC_OzoneCounty_provenance.mcf` |

### Checklist When a Source ID Changes or New Years Are Published

Follow these steps whenever CDC publishes a new year block or replaces a Socrata resource ID for any of the four `CDC_*` imports (`CDC_PM25CensusTract`, `CDC_OzoneCensusTract`, `CDC_PM25County`, `CDC_OzoneCounty`):

#### 1. Check `data.cdc.gov` for New or Replaced Resource IDs
Query the Socrata Catalog API (paginate with `offset` whenever `resultSetSize > limit`, as Census Tract queries return ~90 results):

```bash
curl -s "https://api.us.socrata.com/api/catalog/v1?domains=data.cdc.gov&only=datasets&q=Daily+Census+Tract-Level+PM2.5+Concentrations&limit=100&offset=0"
```

Queries by import:
* `CDC_PM25CensusTract`: `Daily Census Tract-Level PM2.5 Concentrations`
* `CDC_OzoneCensusTract`: `Daily Census Tract-Level Ozone Concentrations`
* `CDC_PM25County`: `Daily County-Level PM2.5 Concentrations`
* `CDC_OzoneCounty`: `Daily County-Level Ozone Concentrations`

Compare non-archived dataset IDs against `gs://unresolved_mcf/cdc/environmental/import_configs.json`:
* **Census Tract:** New years are typically published as a **net-new resource ID** while prior 5-year blocks stay frozen. Append the new ID as a new shard (`_N.csv`); do not overwrite historical shards unless CDC explicitly replaced an older year block.
* **County:** New years are typically published as a **replacement consolidated ID** covering `2001–<latest>`. Verify the new ID still starts at `2001` before replacing the existing URL.

#### 2. Verify the New Socrata Endpoint & Schema Before Updating Configs
For each new or changed `<id>`, check:
1. **HTTP 200 & row count:**
   `https://data.cdc.gov/resource/<id>.csv?$query=select%20count(*)%20as%20COLUMN_ALIAS_GUARD__count`
2. **Date range & format (`?$limit=5` plus `min(year)` / `max(year)`):**
   * `date` must match `%d%b%Y` (e.g., `01JAN2023`), parsed by `format_date_column()` in `parse_air_quality.py`.
   * Confirm there is no date overlap with existing shards (Census Tract) and no dropped historical years back to `2001` (County).
3. **Exact CSV headers expected by `parse_air_quality.py` and the tMCFs:**
   * `CDC_PM25CensusTract`: `year`, `date`, `statefips`, `countyfips`, `ctfips` (11-digit padded tract FIPS), `latitude`, `longitude`, `ds_pm_pred`, `ds_pm_stdd`
   * `CDC_OzoneCensusTract`: `year`, `date`, `statefips`, `countyfips`, `ctfips`, `latitude`, `longitude`, `ds_o3_pred`, `ds_o3_stdd`
   * `CDC_PM25County`: `year`, `date`, `statefips`, `countyfips`, `pm25_mean_pred`, `pm25_med_pred`, `pm25_max_pred`, `pm25_pop_pred`
   * `CDC_OzoneCounty`: `year`, `date`, `statefips`, `countyfips`, `o3_mean_pred`, `o3_med_pred`, `o3_max_pred`, `o3_pop_pred`
4. **Download & filename routing rules:**
   * `download_files.py` uses deterministic `$order=:id` pagination (`4,000,000` rows/page) when `"CensusTract"` is in the import name, and single-stream download (`$limit=<count>&$offset=0`) for County imports.
   * `parse_air_quality.py` routes cleaning by `input_file_name` substrings (`"County"` + `"PM"` → 4 equal-row shards; `"County"` + `"Ozone"` → single CSV; `"Census"` + `"PM2.5"` / `"Ozone"` → tract melt), so keep the existing filename naming conventions.

#### 3. Update Runtime Config, Manifest, Provenance & Docs
1. **Runtime GCS config (`gs://unresolved_mcf/cdc/environmental/import_configs.json`):** Back up the current GCS file, then append the new shard entry (Census Tract) or update the `url` (County).
2. **`manifest.json`:**
   * **Census Tract (new shard):** Append a new entry to `import_inputs` (`template_mcf` + `output/<stem>_N.csv`). Because all `PM25CensusTractPollution*.tmcf` and `OzoneCensusTractPollution*.tmcf` files are byte-identical across shards, reusing `PM25CensusTractPollution.tmcf` / `OzoneCensusTractPollution.tmcf` (or adding a matching `_partN.tmcf`) requires no schema changes.
   * **County (replaced consolidated ID):** No `import_inputs` change is required unless shard count changes. Note that `CDC_PM25County` currently splits rows equally across 4 shards (`PM25county_0.csv`–`_3.csv`), so adding new years shifts row boundaries across `input0`–`input3`—inspect aggregate observation counts across all 4 shards in BigQuery differ (not just per-shard deletions/additions).
3. **Provenance MCF (`CDC_<Import>_provenance.mcf`):** Append or update `sourceDataUrl` (and `descriptionUrl`/`description` if the year range is stated) and verify syntax with `tools.statvar_importer.mcf_file_util.load_mcf_nodes()`.
4. **`README.md`:** Update the year coverage, sharded tMCF list, and the Socrata Resource ID table above.
5. **`validation_config_*.json`:** Check whether `latest_date` or deletion thresholds need adjustment.

#### 4. Verify & Roll Out Safely
1. **Local checks:** Run `./run_tests.sh -p scripts/us_cdc/environmental_health_toxicology/`, `./run_tests.sh -p import-automation/workflow`, and `./run_tests.sh -l`.
2. **Dev Cloud Batch run (`datcom-infosys-dev` / `gs://datcom-import-test`):** Confirm `status: "STAGING"`, all checks passing in `validation_output.csv` (`missing_refs_count: 0`, `lint_error_count: 0`), expected `min_date`/`max_date` and observation counts, and zero unexpected changes on unchanged historical shards.
3. **Staging-first rollout:** Keep `"config_override": {"skip_prod_ingestion": true}` while merging import config updates so Staging executes the full BigQuery differ against `gs://datcom-prod-imports/.../latest_version.txt` first. Removing `skip_prod_ingestion: true` must be done in a separate post-Staging infra/workflow PR that also updates `import-automation/workflow/import_automation_workflow_test.py`.


