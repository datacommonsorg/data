# South Africa Census Data Commons Import (`SouthAfrica_Census`)

## 1. Overview & Dataset Information

- **Source**: [South Africa Data Portal — Open Data for Africa](https://southafrica.opendataforafrica.org/)
- **Originating Agency**: Statistics South Africa (Stats SA) / UN-Habitat (via Open Data for Africa)
- **Import Name**: `SouthAfrica_Census` (`dc/base/SouthAfrica_Census`)
- **Import Type**: `Semi-Automated` (`GCPCloudRunSemiAutomaticRefresh` — Cloudflare Turnstile bot protection on `southafrica.opendataforafrica.org` blocks automated data-center HTTP requests with `HTTP 403`, so browser-exported JSON/XML updates are converted to CSV and staged in GCS `semi_automation_input_files/`)
- **Schedule**: `30 05 * * 1` (Mondays at 05:30 UTC; weekly Cloud Batch schedule)
- **Coverage**: Demographics, Health, Education, Labor, and Urban/Slum indicators (`1983` – `2018-09` baseline; dynamically extensible to future years and quarters)
- **Entity Resolution**:
  - National: `country/ZAF` (all 5 dataset families, including `uylwxab` strictly filtered to `ID_REGION == 'KN.A35'`).
  - Sub-national: `9` South African provinces (`AdministrativeArea1`), `51` district/metropolitan municipalities (`AdministrativeArea2`), `1` historical district (`wikidataId/Q385802`, Motheo), and `1` city (`wikidataId/Q37701`, Bloemfontein), resolved via `places_resolved.csv` and `southafrica_census_pvmap.csv`.

## 2. Directory Layout & Artifacts

| File / Directory | Purpose |
| :--- | :--- |
| `manifest.json` | Import manifest declaring `run.sh`, 5 wildcard `stat_var_processor.py` runs, `import_inputs`, `source_files`, `validation_config_file`, and `cron_schedule` |
| `run.sh` | Semi-automation staging fetch script copying all CSVs from `gs://unresolved_mcf/opendataforafrica/southafrica_census/semi_automation_input_files/*` into `input_files/` |
| `places_resolved.csv` | Unified place resolution table across all South Africa sub-national places and `country/ZAF` (`South Africa`, `KN.A35`) |
| `southafrica_census_pvmap.csv` | Single unified PVMap covering all 8 input datasets across the 5 dataset families (`alndfrg_1..4`, `topryig`, `laxzswd`, `cyaiujd`, `uylwxab`) with column-scoped keys (`COLUMN:value`) to prevent cross-dataset collisions |
| `southafrica_census_metadata.csv` | Single unified StatVar processor config (`url`, `description`, `output_columns`, `header_rows=1`, `mapped_rows=1`, `mapped_columns=13`) shared across all 5 dataset families |
| `validation_config.json` | SQL validation rules enforcing non-empty StatVar counts and scoped `MaxDate` freshness floors across all 5 dataset families |
| `test_data/` | Compact paired `*_input.csv`, `*_output.csv`, and `*_output.tmcf` fixtures for all 5 dataset families |
| `input_files/`, `output/`, `counters/` | Runtime directories (git-ignored; uploaded to GCS via `manifest.json`) |

## 3. Dataset Mapping Index

All 8 constituent tables from both historical production table sets (`output_files_20230719` and `20250317`) are bundled so zero historical series or StatVars are lost:

1. `alndfrg_1` .. `alndfrg_4` (Knoema `alndfrg`, 4 pages): Socio-economic, demographic, health, and education indicators (vital statistics, fertility, child/maternal mortality, tuberculosis, malaria, immunization, school enrollment, and employment ratios) by country, province, and district (`1983` – `2011`).
   - *Filtering & indicator notes*:
     - Continental `Africa` rows (`location.id:AFR`) and sub-national district grouping rows (`Metropolitan districts`, `ISRDP districts`) on `Stillbirth rate` are skipped.
     - National `Count_Person` in `alndfrg_1` is retained for `2001` and deferred to `topryig` for `2002+` to prevent conflicting national population values on `country/ZAF`.
     - `Incidences of malaria` (`1999`–`2007`) is dynamically split by `observationDate`: raw case count years (`1999`, `2000`, `2003`) map to `Count_MedicalConditionIncident_ConditionMalaria`, while per-100,000 incidence rate years (`2001`, `2002`, `2004`–`2007`) map to `Count_MedicalConditionIncident_ConditionMalaria_AsAFractionOf_Count_Person` (`measurementDenominator=dcid:Count_Person`, `scalingFactor=100000`).
     - `Incidences of tuberculosis` and `Death rate associated with tuberculosis` (`1990`–`2007`) both use `measurementDenominator=dcid:Count_Person` and `scalingFactor=100000` (`Count_MedicalConditionIncident_ConditionTuberculosis_AsAFractionOf_Count_Person` and `Count_MortalityEvent_Tuberculosis_AsAFractionOf_Count_Person`).
2. `topryig` (Knoema `topryig`): Mid-year population estimates (MYPE) by province, sex, and 5-year age group (`2002` – `2018`, dynamically extensible via `startDate`).
3. `laxzswd` (Knoema `laxzswd`): National mid-year population estimates by population group (`BlackAfrican`, `SouthAfrica_Coloured`, `Indian__Asian`, `White`), sex, and 5-year age group (`2002` – `2018`, dynamically extensible via `startDate`).
   - *Deduplication note*: The `GRAND TOTAL` row (`Count_Person` on `country/ZAF` for `2002+`) is skipped via `#IgnoreRow` because `topryig` already emits the identical national series.
4. `cyaiujd` (Knoema `cyaiujd`): Quarterly Labour Force Survey (QLFS) working-age population, labor force, employment, unemployment, unemployment rate, and sector employment (`2008-Q1` – `2018-Q3` as `P3M`, dynamically extensible to any `YYYY-QN` via `TIME_PERIOD`).
5. `uylwxab` (Knoema `uylwxab`): National urban population (`Count_Person_Urban`, `1990`–`2007`) and slum-area population (`Count_Person_SlumArea`, `1990`–`2009`), scaled by `#Multiply,1000` per source `unit=thousands`. Strictly scoped to `country/ZAF` (`#Filter_region` requiring `ID_REGION == 'KN.A35'`), dropping all non-South-African country and regional aggregate rows cleanly (`11` observations total).

## 4. Manual Data Download & Semi-Automated Staging Guide

Because `southafrica.opendataforafrica.org` sits behind Cloudflare Turnstile, new data refreshes must be downloaded manually in an interactive browser session, converted to normalized CSVs, and staged to GCS for the semi-automated pipeline.

### 4.1 Upstream Datasets & Output Filenames

| Dataset ID | Dataset Description | Portal Page | Direct Browser API Download URL(s) | Normalized CSV(s) in `input_files/` |
| :--- | :--- | :--- | :--- | :--- |
| `alndfrg` | Socio-economic, demographic, health, and education indicators (country, province, district) | `https://southafrica.opendataforafrica.org/alndfrg` | Page 1 (`alndfrg_1.json`):<br>`https://southafrica.opendataforafrica.org/api/2.0/data?datasetId=alndfrg`<br>Pages 2–4 (`alndfrg_2.json`–`alndfrg_4.json`):<br>`https://southafrica.opendataforafrica.org/api/1.0/data/raw?datasetId=alndfrg&continuationToken=<token>` | `alndfrg_1.csv`, `alndfrg_2.csv`, `alndfrg_3.csv`, `alndfrg_4.csv` |
| `topryig` | Mid-year population estimates by province, sex, and 5-year age group | `https://southafrica.opendataforafrica.org/topryig` | `https://southafrica.opendataforafrica.org/api/2.0/data?datasetId=topryig` (`topryig.json`) | `topryig.csv` |
| `laxzswd` | National mid-year population estimates by population group, sex, and 5-year age group | `https://southafrica.opendataforafrica.org/laxzswd` | `https://southafrica.opendataforafrica.org/api/2.0/data?datasetId=laxzswd` (`laxzswd.json`) | `laxzswd.csv` |
| `cyaiujd` | Quarterly Labour Force Survey (QLFS) employment and unemployment indicators | `https://southafrica.opendataforafrica.org/cyaiujd` | SDMX XML (`cyaiujd.xml`):<br>`https://southafrica.opendataforafrica.org/api/1.0/sdmx/data/cyaiujd` | `cyaiujd.csv` |
| `uylwxab` | Urban population and population living in slum areas by country | `https://southafrica.opendataforafrica.org/uylwxab` | SDMX XML (`uylwxab.xml`):<br>`https://southafrica.opendataforafrica.org/api/1.0/sdmx/data/uylwxab` | `uylwxab.csv` |

### 4.2 Step-by-Step Refresh Procedure

#### Step 1: Download Raw Exports in Browser into `raw_downloads/`
1. Create a local staging folder (for example `raw_downloads/` in your working directory; remove it after uploading the converted CSVs to GCS):
   ```bash
   mkdir -p raw_downloads
   ```
2. Open each Portal Page URL in your browser to clear Cloudflare Turnstile, then open the Direct Browser API Download URL(s) in the same browser session and save each file into `raw_downloads/` with its exact target name:
   - `alndfrg` returns up to `1,000` series per page. Open `https://southafrica.opendataforafrica.org/api/2.0/data?datasetId=alndfrg` and save the response as `raw_downloads/alndfrg_1.json`.
   - Inspect `"continuationToken"` at the top of `alndfrg_1.json`. While `"continuationToken"` is non-null, fetch the next page via `https://southafrica.opendataforafrica.org/api/1.0/data/raw?datasetId=alndfrg&continuationToken=<token>` and save sequentially as `raw_downloads/alndfrg_2.json`, `raw_downloads/alndfrg_3.json`, `raw_downloads/alndfrg_4.json` until `"continuationToken": null`.
   - Save `raw_downloads/topryig.json` and `raw_downloads/laxzswd.json` from `api/2.0/data?datasetId=...` (both are single-page responses with `"continuationToken": null`).
   - Save `raw_downloads/cyaiujd.xml` and `raw_downloads/uylwxab.xml` from `api/1.0/sdmx/data/{cyaiujd,uylwxab}`.

> **Seeding from Archived Baseline CSVs (First-Time Bucket Initialization):** If initializing `gs://unresolved_mcf/opendataforafrica/southafrica_census/semi_automation_input_files/` without exporting fresh files from the portal, the archived raw baseline CSVs can be copied from `gs://datacommons_public/unresolved_mcf/country/southafrica/`:
> - `gs://datacommons_public/unresolved_mcf/country/southafrica/input_files/input_files/alndfrg/southafrica-dataset-alndfrg.csv` -> `alndfrg_1.csv`
> - `gs://datacommons_public/unresolved_mcf/country/southafrica/input_files/input_files/alndfrg/southafrica-dataset-alndfrg-1.csv` -> `alndfrg_2.csv`
> - `gs://datacommons_public/unresolved_mcf/country/southafrica/input_files/input_files/alndfrg/southafrica-dataset-alndfrg-2.csv` -> `alndfrg_3.csv`
> - `gs://datacommons_public/unresolved_mcf/country/southafrica/input_files/input_files/alndfrg/southafrica-dataset-alndfrg-3.csv` -> `alndfrg_4.csv`
> - `gs://datacommons_public/unresolved_mcf/country/southafrica/input_files/input_files/topryig/southafrica-dataset-topryig.csv` -> `topryig.csv`
> - `gs://datacommons_public/unresolved_mcf/country/southafrica/input_files/input_files/laxzswd/southafrica-dataset-laxzswd.csv` -> `laxzswd.csv`
> - `gs://datacommons_public/unresolved_mcf/country/southafrica/20250317/input_files/cyaiujd.csv` -> `cyaiujd.csv`
> - `gs://datacommons_public/unresolved_mcf/country/southafrica/20250317/input_files/uylwxab.csv` -> `uylwxab.csv`

#### Step 2: Convert Downloaded Files to Normalized CSVs (`input_files/`)
From the repository root (with `.env` set up via `./run_tests.sh -r`, and `jq` installed):
```bash
mkdir -p statvar_imports/opendataforafrica/southafrica_census/input_files

# Convert SDMX XML exports (cyaiujd.xml, uylwxab.xml -> cyaiujd.csv, uylwxab.csv)
for ds in cyaiujd uylwxab; do
  .env/bin/python util/xml_to_json.py \
    "raw_downloads/${ds}.xml" \
    "raw_downloads/${ds}.json"
  .env/bin/python scripts/opendataafrica/download_folder/json_to_csv.py \
    "raw_downloads/${ds}.json" \
    "statvar_imports/opendataforafrica/southafrica_census/input_files/${ds}.csv"
done

# Convert Knoema JSON exports (alndfrg_1..4.json, topryig.json, laxzswd.json -> *.csv)
# Note: api/2.0/data & api/1.0/data/raw wrap records under .data; unwrap with jq first.
for ds in alndfrg_1 alndfrg_2 alndfrg_3 alndfrg_4 topryig laxzswd; do
  jq '.data' "raw_downloads/${ds}.json" > "raw_downloads/${ds}_data.json"
  .env/bin/python tools/statvar_importer/json_to_csv.py \
    --input_json="raw_downloads/${ds}_data.json" \
    --csv_output="statvar_imports/opendataforafrica/southafrica_census/input_files/${ds}.csv"
done
```
Verify all 8 files exist in `statvar_imports/opendataforafrica/southafrica_census/input_files/`:
`alndfrg_1.csv`, `alndfrg_2.csv`, `alndfrg_3.csv`, `alndfrg_4.csv`, `topryig.csv`, `laxzswd.csv`, `cyaiujd.csv`, `uylwxab.csv`.

#### Step 3: Stage All 8 CSVs to GCS (`semi_automation_input_files`)
Upload the normalized CSVs to the semi-automation staging prefix:
```bash
gcloud storage cp -r statvar_imports/opendataforafrica/southafrica_census/input_files/*.csv \
  gs://unresolved_mcf/opendataforafrica/southafrica_census/semi_automation_input_files/
```
> **Note on Page Count Changes:** Because `manifest.json` uses wildcard inputs (`alndfrg*.csv`, `topryig*.csv`, `laxzswd*.csv`, `cyaiujd*.csv`, `uylwxab*.csv`), extra pages (such as `alndfrg_5.csv`) are picked up automatically. However, if a dataset's page count ever *decreases* during a future refresh, remove any superseded old page files from `gs://unresolved_mcf/opendataforafrica/southafrica_census/semi_automation_input_files/` (for example via `gcloud storage rm gs://unresolved_mcf/opendataforafrica/southafrica_census/semi_automation_input_files/alndfrg_4.csv`) before uploading so stale pages are not re-ingested.

#### Step 4: How the Semi-Automated Pipeline Executes (& Local Reproduction)
During scheduled weekly Cloud Batch runs (`30 05 * * 1`) or manual executor runs, `manifest.json` runs:
1. `run.sh` — creates `input_files/` and copies `gs://unresolved_mcf/opendataforafrica/southafrica_census/semi_automation_input_files/*` into `input_files/`.
2. **5 wildcard `stat_var_processor.py` runs** (`alndfrg*.csv`, `topryig*.csv`, `laxzswd*.csv`, `cyaiujd*.csv`, `uylwxab*.csv`) with `--pv_map=southafrica_census_pvmap.csv` and `--config_file=southafrica_census_metadata.csv`, writing `output/` and `counters/`.

To reproduce locally from the repository root:
```bash
# 1. Fetch staged CSVs from GCS semi_automation_input_files
bash statvar_imports/opendataforafrica/southafrica_census/run.sh

# 2. Run StatVar Processor for place-resolved datasets (alndfrg, topryig)
.env/bin/python tools/statvar_importer/stat_var_processor.py \
  --input_data="statvar_imports/opendataforafrica/southafrica_census/input_files/alndfrg*.csv" \
  --pv_map=statvar_imports/opendataforafrica/southafrica_census/southafrica_census_pvmap.csv \
  --config_file=statvar_imports/opendataforafrica/southafrica_census/southafrica_census_metadata.csv \
  --places_resolved_csv=statvar_imports/opendataforafrica/southafrica_census/places_resolved.csv \
  --output_path=statvar_imports/opendataforafrica/southafrica_census/output/alndfrg \
  --output_counters=statvar_imports/opendataforafrica/southafrica_census/counters/alndfrg_counters.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf

# 3. Run StatVar Processor for direct-DCID datasets (laxzswd, cyaiujd, uylwxab; see manifest.json for all 5 runs)
.env/bin/python tools/statvar_importer/stat_var_processor.py \
  --input_data="statvar_imports/opendataforafrica/southafrica_census/input_files/cyaiujd*.csv" \
  --pv_map=statvar_imports/opendataforafrica/southafrica_census/southafrica_census_pvmap.csv \
  --config_file=statvar_imports/opendataforafrica/southafrica_census/southafrica_census_metadata.csv \
  --output_path=statvar_imports/opendataforafrica/southafrica_census/output/cyaiujd \
  --output_counters=statvar_imports/opendataforafrica/southafrica_census/counters/cyaiujd_counters.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

## 5. Testing, Validation & Differ

```bash
# Python lint and formatting checks
./run_tests.sh -l

# Generate observation MCFs & summary_report.csv from TMCF + CSV (using datacommons-import-tool)
java -jar datacommons-import-tool.jar genmcf \
  -o statvar_imports/opendataforafrica/southafrica_census/output/genmcf/alndfrg \
  statvar_imports/opendataforafrica/southafrica_census/output/alndfrg.tmcf \
  statvar_imports/opendataforafrica/southafrica_census/output/alndfrg.csv

# Validate each generated summary_report.csv against validation_config.json
.env/bin/python tools/import_validation/runner.py \
  --validation_config=statvar_imports/opendataforafrica/southafrica_census/validation_config.json \
  --stats_summary=statvar_imports/opendataforafrica/southafrica_census/output/genmcf/alndfrg/summary_report.csv \
  --validation_output=statvar_imports/opendataforafrica/southafrica_census/output/validation_alndfrg.csv

# Stage baseline MCFs from GCS and run Import Differ (example: input0 / alndfrg)
mkdir -p statvar_imports/opendataforafrica/southafrica_census/output/prod_baseline_mcf/alndfrg
gcloud storage cp \
  "gs://datcom-import-test/statvar_imports/opendataforafrica/southafrica_census/SouthAfrica_Census/baseline/input0/genmcf/*.mcf" \
  statvar_imports/opendataforafrica/southafrica_census/output/prod_baseline_mcf/alndfrg/

.env/bin/python tools/import_differ/import_differ.py \
  --current_data="$(pwd)/statvar_imports/opendataforafrica/southafrica_census/output/genmcf/alndfrg/*.mcf" \
  --previous_data="$(pwd)/statvar_imports/opendataforafrica/southafrica_census/output/prod_baseline_mcf/alndfrg/*.mcf" \
  --output_location="$(pwd)/statvar_imports/opendataforafrica/southafrica_census/output/differ_vs_prod/alndfrg" \
  --runner_mode=native
```
