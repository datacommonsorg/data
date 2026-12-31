### NITIIndiaPopulationProjection Import

- Description: Population projection at India country and state level. Country level data is aggregated from state level through pvmap. The dataset are about total population project at state level and total urban population projection at state level whcih are extended to country level as well.

- Source URL: https://ndap.niti.gov.in/dataset/7208, https://ndap.niti.gov.in/dataset/7209

- Import Type: Semi-Automated (`dcid:GCPCloudRunSemiAutomaticRefresh`). See [Checking for New Tables](#checking-for-new-tables).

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

### Checking for New Tables

The weekly run downloads the two tables below without any manual steps. It can't find new tables, because the dataset numbers are fixed in `download_script.py`. NDAP may publish a new set of projections as new tables, so check at least once a year:

1. Open NDAP's [search results for population projections](https://ndap.niti.gov.in/search?query=Population%20Projection). You don't need to log in. The **Recently Added Datasets** tab on the [NDAP home page](https://ndap.niti.gov.in/) also lists new tables.
2. Look for state-level projections that are newer than the ones this import uses. NDAP lists these two under the **Population Census 2011** collection:

   | NDAP table | Dataset | Downloaded file |
   | --- | --- | --- |
   | Population Projections | 7208 | `india_state_population_input.csv` |
   | Population Projections Urban | 7209 | `india_state_urban_population_input.csv` |

3. If there's a new table, log in and open it. Its dataset number is at the end of the page address. Create an API key for it by following step 1 of [Key Rotation](../ndap/README.md#key-rotation), and store the key in a new Secret Manager secret named `ndap-api-key-<dataset>`. The import job's service account needs the Secret Accessor role on that secret.
4. Add the table to `_DATASETS` in `download_script.py`, and update the PV map, metadata, and `manifest.json` to match. If the new projections replace the current ones, remove the old entries.
5. Test the import and send a pull request. After it's merged, check that the next weekly run succeeds and includes the new table.

If NDAP adds rows to a table that's already in the list, the weekly run picks them up. New columns need a change to the query in `download_script.py` and to the PV map.

### Testing

From the repository root, run the unit test suite with:

```bash
./run_tests.sh -p statvar_imports/india_ndap/niti_india_population_projection
```
