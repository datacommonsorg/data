### NITIIndiaPopulationProjection Import

- Description: Population projection at India country and state level. Country level data is aggregated from state level through pvmap. The dataset are about total population project at state level and total urban population projection at state level whcih are extended to country level as well.

- Source URL: https://ndap.niti.gov.in/dataset/7208, https://ndap.niti.gov.in/dataset/7209

- Import Type: Automated

- Data Availability: 2011 to 2026

- Release Frequency: P1Y

### Preprocessing and Data Acquisition

`download_script.py` downloads the raw datasets from the NDAP OpenAPI.

#### NDAP API Keys

NDAP issues a separate API key for each dataset. The script reads the keys from these Secret Manager secrets, in the GCP project the job runs in:

- `ndap-api-key-7208` (state population)
- `ndap-api-key-7209` (state urban population)

For local runs, set `GOOGLE_CLOUD_PROJECT` to a project whose secrets you can read, or set the keys directly:

```bash
export NDAP_API_KEY_7208="<your-ndap-dataset-7208-api-key>"
export NDAP_API_KEY_7209="<your-ndap-dataset-7209-api-key>"
```

Do **not** store the keys in GCS, in the repository, or in `user_script_env`. To replace a key, follow [Key Rotation](../ndap/README.md#key-rotation) using the dataset and secret above.

#### Download

Run the download and processing commands below from the import directory (`statvar_imports/india_ndap/niti_india_population_projection/`).

```bash
python3 download_script.py
```

### Data Processing

After the files are downloaded to `input_files/`, the data is processed from `statvar_imports/india_ndap/niti_india_population_projection/` using `stat_var_processor.py`:

 * India State Population

```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --input_data=input_files/india_state_population_input.csv \
  --pv_map=india_state_population_pvmap.csv \
  --config_file=india_state_population_metadata.csv \
  --output_path=output/india_state_population \
  --output_counters=counters/india_state_population_counters.csv
```

 * India State Urban Population

```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --input_data=input_files/india_state_urban_population_input.csv \
  --pv_map=india_state_urban_population_pvmap.csv \
  --config_file=india_state_urban_population_metadata.csv \
  --output_path=output/india_state_urban_population \
  --output_counters=counters/india_state_urban_population_counters.csv
```

### Testing

From the repository root, run the unit test suite with:

```bash
./run_tests.sh -p statvar_imports/india_ndap/niti_india_population_projection
```
