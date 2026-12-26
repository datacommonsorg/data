
# Importing EPA EJSCREEN data

This directory imports data from the [EPA's EJSCREEN](https://www.epa.gov/ejscreen) - a mapping and screening tool developed by the EPA to highlight areas facing environmental justice (EJ) issues. EJSCREEN combines Census demographic data and environmental data from EPA sources. Data is organized by FIPS code and is given on the Census block level. These scripts generate the following files:

`ejscreen_airpollutants.csv`  
`ejscreen.tmcf`

which include the following StatisticalVariables:

- `Mean_Concentration_AirPollutant_DieselPM`  
- `AirPollutant_Cancer_Risk`  
- `AirPollutant_Respiratory_Hazard`  
- `Mean_Concentration_AirPollutant_Ozone`  
- `Mean_Concentration_AirPollutant_PM2.5`

which are a small subset of the available EJSCREEN variables. 

## Usage

To generate `ejscreen_airpollutants.csv` and `ejscreen.tmcf` run the following:  

    `python3 ejscreen.py`

As of July, 2021 this includes data through the end of 2020.

### Unit Tests

To run unit tests:

    `python3 -m unittest discover -v -s ../ -p "*_test.py"`

## Data Download and Documentation

**Refresh Mode: Semi-Automated (`dcid:GCPCloudRunSemiAutomaticRefresh`).** Because EJSCREEN release archive paths and column names vary across years, `download.py` relies on a manually maintained `download_config.json` hosted in GCS (`gs://unresolved_mcf/epa/ejscreen/download_config.json`). When EPA publishes a new EJSCREEN release:

1. Check [EPA EJSCREEN Data Downloads](https://www.epa.gov/ejscreen/download-ejscreen-data) or the Zenodo EJSCREEN archive (`https://zenodo.org/records/14767363`) for the new release year URL and column headers.
2. Update `download_config.json` for the new year:
   - Add the new year to `YEARS`.
   - Add an entry under `FILES_TO_PROCESS[<year>]` with `url_suffix` and `internal_zip_name` matching the new archive (following previous years).
   - Add the column list for the new year under `CSV_COLUMNS_BY_YEAR[<year>]`.
3. Upload the updated `download_config.json` to GCS (and keep the local copy in sync):
   ```bash
   gcloud storage cp download_config.json gs://unresolved_mcf/epa/ejscreen/download_config.json
   ```
