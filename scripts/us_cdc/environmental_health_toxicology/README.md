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

In this effort, we imported the census tract-level and county-level PM2.5 and ozone level data for the years 2001-2016. We also imported at the county level the Palmer Drought Severity Index (PDSI) for years 1895-2016, the Standardized Precipitation Evapotranspiration Index (SPEI) for years 1895-2016, and the Standardized Precipitation Index (SPI) for years 1895-2016.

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
* **Sharded PM2.5 Census Tract tMCFs:** [`PM25CensusTractPollution_part1.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CensusTractPollution_part1.tmcf), [`part2`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CensusTractPollution_part2.tmcf), [`part3`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CensusTractPollution_part3.tmcf), [`part4`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/PM25CensusTractPollution_part4.tmcf)
* **Sharded Ozone Census Tract tMCFs:** [`OzoneCensusTractPollution_part1.tmcf`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCensusTractPollution_part1.tmcf), [`part2`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCensusTractPollution_part2.tmcf), [`part3`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCensusTractPollution_part3.tmcf), [`part4`](https://github.com/datacommonsorg/data/blob/master/scripts/us_cdc/environmental_health_toxicology/OzoneCensusTractPollution_part4.tmcf)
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

