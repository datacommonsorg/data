# India_NFHS

- source: https://ndap.niti.gov.in/dataset, It comprises of three dataset 
            NFHS_state: Data on key indicators of NFHS-5 at state level. The National Family Health Survey (NFHS) provides information on population, health, and other many important indicators.
            NFHS_Survey4: The National Family Health Survey (NFHS) provides information on population, health, and other many important indicators. NFHS-4  is the fourth in the NFHS series.
            NFHS_Survey5:The National Family Health Survey (NFHS) provides information on population, health, and other many important indicators. NFHS-5  is the fifth survey in the NFHS series.

- how to download data: 
    Download script (download.py). This script automates the download, preprocessing, and storage of data from the NDAP API. It fetches data for three specified datasets, handles API pagination to ensure all available records are retrieved, and then performs specific data transformations like generating YearCode and DistrictName columns. The processed data is saved as CSV files (NFHS_Survey4.csv, NFHS_Survey5.csv, NFHS_state.csv) in the gcs_output directory.
  
- type of place: Country (India).


- years: 2019.

- Import Type:  Fully Automated

- Source Data Availability: 

- Release Frequency: Yearly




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



Fully Autorefresh:





