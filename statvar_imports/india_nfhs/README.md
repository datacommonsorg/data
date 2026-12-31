# India_NFHS

- source: https://ndap.niti.gov.in/dataset, It comprises of three dataset 
            NFHS_state: Data on key indicators of NFHS-5 at state level. The National Family Health Survey (NFHS) provides information on population, health, and other many important indicators.
            NFHS_Survey4: The National Family Health Survey (NFHS) provides information on population, health, and other many important indicators. NFHS-4  is the fourth in the NFHS series.
            NFHS_Survey5:The National Family Health Survey (NFHS) provides information on population, health, and other many important indicators. NFHS-5  is the fifth survey in the NFHS series.

- how to download data: 
    Download script (download.py). This script automates the download, preprocessing, and storage of data from the NDAP API. It fetches data for three specified datasets, handles API pagination to ensure all available records are retrieved, and then performs specific data transformations like generating YearCode and DistrictName columns. The processed data is saved as CSV files (NFHS_Survey4.csv, NFHS_Survey5.csv, NFHS_state.csv) in the gcs_output directory.
  
- type of place: Country (India).


- years: 2019.

- Import Type: Semi-Automated (`dcid:GCPCloudRunSemiAutomaticRefresh`). See [Checking for new tables](#checking-for-new-tables).

- Source Data Availability: 

- Release Frequency: About every five years, with each NFHS round




#### NDAP API keys

NDAP issues a separate API key for each dataset. `download.py` reads the keys from these Secret Manager secrets, in the GCP project the job runs in:

- `ndap-api-key-7034` (NFHS_Survey4)
- `ndap-api-key-6821` (NFHS_state)
- `ndap-api-key-6822` (NFHS_Survey5)

For local runs, set `GOOGLE_CLOUD_PROJECT` to a project whose secrets you can read, or set `NDAP_API_KEY_7034`, `NDAP_API_KEY_6821`, and `NDAP_API_KEY_6822` directly.

Do **not** store the keys in GCS, in the repository, or in `user_script_env`. To replace a key, follow [Key Rotation](../india_ndap/ndap/README.md#key-rotation) using the dataset and secret above.

#### Processing

If processing from current import folder :

"download.py","../../tools/statvar_importer/stat_var_processor.py --input_data=gcs_output/NFHS_state.csv --pv_map=NFHS-Statepvmap.csv --config_file=metadata.csv --places_resolved_csv=NFHS-Stateplace_resolver.csv --output_path=output/NFHS_output"


#### Checking for new tables

The weekly run downloads the three tables below without any manual steps. It can't find new tables, because the dataset numbers are fixed in `download.py`. NDAP publishes each survey round as new tables, so check for the next round (NFHS-6) at least once a year:

1. Open NDAP's [search results for the survey](https://ndap.niti.gov.in/search?query=National%20Family%20Health%20Survey). You don't need to log in. The **Recently Added Datasets** tab on the [NDAP home page](https://ndap.niti.gov.in/) also lists new tables.
2. Under the **National Family Health Survey (NFHS)** collection, look for a table that this import doesn't use yet:

   | NDAP table | Dataset | Downloaded file |
   | --- | --- | --- |
   | National Family Health Survey - 4 : District | 7034 | `NFHS_Survey4.csv` |
   | National Family Health Survey - 4 & 5: State | 6821 | `NFHS_state.csv` |
   | National Family Health Survey-5 : District | 6822 | `NFHS_Survey5.csv` |

3. If there's a new table, log in and open it. Its dataset number is at the end of the page address. Create an API key for it by following step 1 of [Key Rotation](../india_ndap/ndap/README.md#key-rotation), and store the key in a new Secret Manager secret named `ndap-api-key-<dataset>`. The import job's service account needs the Secret Accessor role on that secret.
4. Add the table to `main` in `download.py`, create a PV map for it, and add a processing step for it to `manifest.json`.
5. Test the import and send a pull request. After it's merged, check that the next weekly run succeeds and includes the new table.

If NDAP adds rows to a table that's already in the list, the weekly run picks them up. New columns need a change to the query in `download.py` and to the PV map.
