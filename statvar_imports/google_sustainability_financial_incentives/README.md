# Sustainability Financial Incentives Data Import

This directory contains tools and processes for importing sustainability financial incentives data into the Data Commons platform.

## Refresh Mode (Semi-Automated)

This import is **Semi-Automated** (`dcid:GCPCloudRunSemiAutomaticRefresh`). `download_and_convert.py` makes no external HTTP downloads; instead, it scans `gs://datacommons_public/source_csv/sustainability_financial_incentives/` for the latest dated `YYYY_MM_DD` subdirectory and converts the staged JSON file (`financial_incentives_prod_data.json`) to CSV for `stat_var_processor.py`.

### Manual Refresh Steps
1. Obtain/prepare the updated `financial_incentives_prod_data.json` source export.
2. Upload it under a new `YYYY_MM_DD` dated folder in GCS:
   ```bash
   gcloud storage cp financial_incentives_prod_data.json \
     gs://datacommons_public/source_csv/sustainability_financial_incentives/<YYYY_MM_DD>/financial_incentives_prod_data.json
   ```
3. The scheduled pipeline (or `run.sh`) picks up the latest dated folder automatically on the next run.

## Prerequisites

1. **Google Cloud Authentication**: Ensure you have proper GCS access credentials configured
2. **Python Dependencies**: Install required packages:
   ```bash
   pip install -r requirements_all.txt
   ```

## Data Download and Conversion

The `download_and_convert.py` script downloads the latest sustainability financial incentives data from Google Cloud Storage and converts it from JSON to CSV format for Data Commons ingestion.

### Overview

The script performs the following operations:
1. **Discovers the latest data**: Finds the most recent dated folder (YYYY_MM_DD format) in the GCS bucket
2. **Downloads JSON data**: Retrieves the financial incentives JSON file from GCS
3. **Converts to CSV**: Transforms the JSON data to CSV format using the Data Commons json_to_csv utility

### Usage

**Basic usage:**
```bash
python download_and_convert.py
```

**With custom output file:**
```bash
python download_and_convert.py --output_csv=latest_incentives.csv
```


### Output

The script generates:
- **JSON file**: Downloaded to the input_files directory
- **CSV file**: Converted data ready for Data Commons ingestion
- **Detailed logs**: Processing status and file locations

## Testing

Run the unit tests:
```bash
python -m unittest download_and_convert_test.py
```

## Import to Data Commons

To generate the StatVar observations from the CSV, run the following command:

```bash
python  ../../tools/statvar_importer/stat_var_processor.py --input_data=input_files/financial_incentives_data.csv --output_path=output/financial_incentives --config_file=financial_incentives_metadata.csv  --places_resolved_csv=financial_incentives_places_resolved.csv  --pv_map=financial_incentives_pvmap.csv
```

## Troubleshooting

**Common Issues:**
- **Authentication errors**: Ensure GCS credentials are properly configured
- **Permission errors**: Check read permissions on the GCS bucket
- **File not found**: Verify the JSON filename exists in the latest dated folder
