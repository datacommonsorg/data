# NDAP - India Life Expectancy

> **[Archived]**: This import is no longer refreshed because NDAP (Dataset 7375) has no data after 2020. Historical data (1997–2020) remains live in Data Commons. Archived source files and metadata snapshots are available in the [public archive](https://console.cloud.google.com/storage/browser/datacommons_public/import/archive/statvar_imports/india_ndap/ndap/India_LifeExpectancy/2026_12_23/source_files).

- **Import Name:** `India_LifeExpectancy`
- **Source:** [NDAP Dataset 7375](https://ndap.niti.gov.in/dataset/7375) (Life expectancy of a person in India by gender at state level)
- **Import Type:** Archived (auto-refresh disabled in `manifest.json` via `"disable_import_workflow": true`; no scheduled refreshes)
- **Place Type:** State (`AdministrativeArea1`, resolved by name)
- **StatVars:** Health (`LifeExpectancy_Person`, `LifeExpectancy_Person_Male`, `LifeExpectancy_Person_Female`)
- **Coverage:** 1997 to 2020 (5-year rolling periods `1993-97` through `2016-20`)

## Configuration & Credentials

`download_script.py` queries the NDAP OpenAPI (`https://loadqa.ndapapi.com/v1/openapi`) for dataset 7375 (`ind=I7375_5`, `dim=Country,StateName,StateCode,Year,D7375_3,D7375_4`).

NDAP issues **dataset-scoped** API keys, so dataset 7375 requires its own secret (keys for other NDAP datasets are not interchangeable). Do **not** store API keys in GCS JSON files or commit them to the repository.

### Production / Cloud Batch (GCP Secret Manager)

Store the dataset 7375 API key in GCP Secret Manager under `ndap-api-key-7375` in the runtime project (e.g. `datcom-import-automation-prod` or a dev project) and grant `roles/secretmanager.secretAccessor` only to the import runner service account.

By default, `download_script.py` reads:

```text
projects/<project>/secrets/ndap-api-key-7375/versions/latest
```

where `<project>` resolves in order from `--gcp_project_id`, `GCP_PROJECT_ID`, `GOOGLE_CLOUD_PROJECT`, `PROJECT_ID`, Application Default Credentials (`google.auth.default()`), and finally `datcom-import-automation-prod`.

You can also pass a full Secret Manager resource name via `--ndap_api_key_secret_resource` or the `NDAP_API_KEY_SECRET_RESOURCE` environment variable (format: `projects/<project>/secrets/<secret>/versions/<version>`).

### Local CLI Execution

For local runs only, you may export `NDAP_API_KEY`:

```bash
export NDAP_API_KEY="<your-ndap-dataset-7375-api-key>"
```

Do **not** pass `NDAP_API_KEY` via `ExecutorConfig.user_script_env`.

## How to Run

Run the commands below from `statvar_imports/india_ndap/ndap/`:

### 1. Download Data

```bash
python3 download_script.py
```

This writes `input_files/India_LifeExpectancy_input.csv` (computing `OBS_Year` as the 4-digit end year of each `YYYY-YY` rolling period in `Time period`).

### 2. Process with StatVar Processor

```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/India_LifeExpectancy_input.csv \
  --pv_map=India_LifeExpectancy_pvmap.csv \
  --config_file=India_LifeExpectancy_metadata.csv \
  --output_path=output/India_LifeExpectancy \
  --output_counters=counters/India_LifeExpectancy_data_counters.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

## Key Rotation

This import is archived and no longer runs on a weekly cron schedule. If key rotation is ever needed for manual runs, follow these steps in order (NDAP supports multiple concurrent keys per dataset):

1. Generate a new API key for dataset 7375 from the [NDAP portal](https://ndap.niti.gov.in/) using the shared `support@datacommons.org` account (signup and login require email verification plus CAPTCHA; no phone number or SMS OTP is required):
   - Sign in at https://ndap.niti.gov.in and open dataset 7375 (`https://ndap.niti.gov.in/dataset/7375`).
   - Scroll below the dataset preview and click **Get API** (`https://ndap.niti.gov.in/get-api/7375`).
   - All dimensions are added automatically. Under **Customize > Select Indicator**, confirm `I7375_5` is selected and leave **Filter Location** unselected.
   - Click **Test** if you want to verify the response, then click **Copy** on the API URL and extract the `API_Key` query parameter.
   Keep the currently active key enabled until cutover completes.
2. Add the new key as a new version to the Secret Manager secret:
   ```bash
   printf '%s' "$NEW_NDAP_API_KEY" | gcloud secrets versions add ndap-api-key-7375 \
     --data-file=- \
     --project=<gcp-project>
   ```
3. Verify a download run succeeds using the new secret version with zero `API_Key` values in logs.
4. Disable or destroy the superseded Secret Manager version, and email NDAP support (`adviserdma-niti@gov.in`) to request revocation of the old active key. The NDAP portal does not offer self-service key listing or revocation; older keys remain active until NDAP support invalidates them.

If any confirmed unused or stale keys also exist, request their revocation independently by emailing NDAP support (`adviserdma-niti@gov.in`) without waiting for Step 3.

## Testing

From the repository root:

```bash
./run_tests.sh -p statvar_imports/india_ndap/ndap
```
