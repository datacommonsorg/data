# CDC Mortality (`CDCMortality`)

Semi-automated county-level mortality death counts for the United States sourced
from [CDC WONDER](https://wonder.cdc.gov/ucd-icd10-expanded.html) (Database
`D158`: Underlying Cause of Death, `2018`–present, Single Race), paired with
frozen `1999–2017` historical `StatVarObservation` shards in GCS `historic/`.

## Dataset Overview & Coverage

- **Import Name:** `CDCMortality` (`dcid:GCPCloudRunSemiAutomaticRefresh`)
- **Geographic Scope (County-Only Invariant):** US Counties ONLY (`geoId/<5-digit FIPS>` across all 50 states + DC; `0` State rows and `0` Country rows). Preserving county-only observations prevents double-counting in downstream `CDCMortality_AggState` and `CDCMortality_AggState_AggCountry` derived rollups.
- **Active `input0` Temporal Coverage (`2018+`):** `2018` through latest published CDC WONDER `D158` year (`P1Y`, raw integer `Deaths` counts only) across 8 non-race county slices:
  - **All-Cause (4 slices):** `County × Year` across `{Unstratified, Ten-Year Age Groups (D158.V5), Sex (D158.V7), Age × Sex}` (`<= 4` group-bys).
  - **ICD-10 Chapters (4 slices):** `County × Year × ICD Chapter (D158.V2-level1)` across `{Unstratified, Age, Sex, Age × Sex}` (`<= 5` group-bys) covering all 18 existing Data Commons chapters (`A00-B99`..`V01-Y89`, including `R00-R99` → `Count_Death_AbnormalNotClassfied` and `U00-U99` → `Count_Death_SpecialCases`). Chapters `H00-H57` (Eye) and `H60-H93` (Ear) have no existing StatVars in `stat_vars.mcf` and are explicitly `#ignore`d.
- **Frozen `historic/` Coverage (`1999–2017`):** All `7,783,908` historical observations across all `1,816` legacy StatVars (including `1,304` discontinued `CDC_*` / `dc/*` bridged-race StatVars) are stored once as resolved `nodes.mcf` shards in GCS `historic/` and copied automatically into `<version>/historic/genmcf/` by `ImportExecutor._ingest_historic_data`.

## Important Files

| File | Purpose |
| :--- | :--- |
| `download.py` | Default Cloud Batch mode (`--refresh_live=False`) atomically syncs operator-staged `2018+` raw `D158` TSVs from GCS (`gs://unresolved_mcf/cdc/wonder/cdc_mortality/input_files/`, direct children only via `delimiter="/"`) into `input_files/` with stale-file cleanup and zero WONDER network calls. Operator mode (`--refresh_live=True`) scrapes all 8 `D158` county slices across 51 jurisdictions with multi-tier fallback (full range → 2-year → 1-year → 4 multi-value `V_D158.V5` age buckets `a1..a4`, excluding `NS`) and stateful session renewal after `400`/timeouts, saving raw unmodified TSVs. |
| `preprocess.py` | Converts raw CDC WONDER TSV exports in `input_files/*.tsv` into cleaned `staged_input_files/*.csv`, stripping `"---"` caveat footers and `"Notes == Total"` summary rows atomically and removing stale CSVs. |
| `cdc_mortality_pvmap.csv` | Column-scoped PV map mapping `County Code` (`{Number:0>5}`), `Year Code` (`P1Y`), `Deaths`, 18 ICD-10 chapters, 12 Ten-Year Age Groups (`85+ years` → `Years85`, `Not Stated` → `USC_AgeNotStated`), and `Sex` (`Female`/`Male`), while ignoring `H00-H57`, `H60-H93`, `Population`, `Crude Rate` / CIs, and `Notes:Total`. |
| `cdc_mortality_metadata.csv` | StatVar Processor config (`output_columns`, `header_rows=1`, `spell_check=False`). |
| `statvar_dcid_remap.csv` | Remaps the 17 newly observed `Count_MortalityEvent_*` DCIDs from auto-generated `ICD10<code>` suffixes to full ICD-10 chapter names. |
| `provenance.mcf` | Static `Provenance` MCF node (`dc/base/CDCMortality`) listed in `manifest.json` `import_inputs.node_mcf` alongside generated StatVar MCFs (`output/*.mcf`). |
| `manifest.json` | Semi-automated Cloud Batch refresh specification (`cron_schedule: "0 6 * * 6"`, `node_mcf: ["provenance.mcf", "output/*.mcf"]`, `resource_limits: 8 vCPU / 64 GiB RAM / 100 GB disk`). |
| `validation_config.json` | Fail-closed aggregate `SQL_VALIDATOR` rules scoped to active `2018+` non-race `input0` (active SV count `>= 450`, zero `Count_Person*`/race leaks, `2018` start boundary, 3-year rolling freshness on all 11 headline/landing-page StatVars, and `>= 2500` counties coverage). |
| `test_data/` | Representative `D158` slice inputs (`*_input.csv`), local `existing_stat_vars.mcf`, and expected `stat_var_processor` outputs (`*_output.csv`, `*_output.tmcf`). |
| `statvar_test_config.json` | Hermetic StatVar Processor regression test config run by `statvar_imports/statvar_imports_test.py` across all 4 slice fixtures (including `statvar_dcid_remap.csv` coverage). |
| `download_test.py` | Offline unit tests covering GCS sync, all 8 `D158` slices, `"Total"`/`"---"` stripping, `429`/`403`/`400`/permanent-`4xx` handling, year and `a1..a4` age-bucket fallback (including verified empty-bucket markers), atomic multi-chunk publishing, manifest validation, and fail-closed DuckDB SQL validation. |
| `preprocess_test.py` | Offline unit tests covering raw TSV-to-CSV conversion, `"---"` caveat footer and `"Notes == Total"` stripping, empty/soft-404 rejection, and stale CSV cleanup. |

## Additional Processing Beyond Schema Mapping

- `preprocess.py` converts raw CDC WONDER TSV exports (`input_files/*.tsv`) into cleaned CSVs (`staged_input_files/*.csv`), stripping `"---"` query-parameter/caveat footers and `"Notes == Total"` summary rows before writing files atomically (`.tmp` + `os.replace()`). `Notes:Total` is also defensively `#ignore`d in `cdc_mortality_pvmap.csv`.
- **Age-bucket fallback omission of `NS` (`Not Stated`):** When a large state (e.g., Texas) triggers the 4-bucket `V_D158.V5` fallback (`a1..a4` covering `< 1 year` through `85+ years`), `NS` (`Not Stated`) is intentionally omitted because CDC WONDER returns HTTP 500 when `NS` is combined with other age codes and times out (`>120s`) on single-value `NS` queries for large states. Any unsuppressed `Not Stated` county mortality rows in states hitting fallback are therefore omitted; verify during annual live scrapes whether non-suppressed `NS` rows exist in large states. Legitimately empty `a1..a4` buckets record a local `.empty` marker file (never a 0-row `.tsv`) so `--skip_existing=True` resumes cleanly.
- `stat_var_processor.py` runs with `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` to reuse existing `Count_Death*` StatVars and emits only any new StatVar nodes to `output/cdc_mortality_stat_vars.mcf` (matched by `"output/*.mcf"` in `node_mcf`, alongside static `provenance.mcf`).

## Prerequisites & Working Directory

Run all commands below from `statvar_imports/us_cdc/cdc_mortality/` (except `./run_tests.sh`, which runs from the repository root) with the repository virtual environment active (`source ../../../.env/bin/activate`) and authenticated `gcloud` credentials with access to `gs://unresolved_mcf`.

## One-Time GCS Setup (`historic/`, Initial `2018+` Staging & Differ Behavior)

1. **Stage frozen `1999–2017` resolved MCF shards flat (no subfolders)** (`7,783,908` observations across `1,816` StatVars and `3,133` counties with `observationPeriod: P1Y`) into:
   ```text
   gs://<import_bucket>/statvar_imports/us_cdc/cdc_mortality/CDCMortality/historic/
   ```
   Keep shards flat directly under `historic/` (e.g., `nodes_00000_of_00006.mcf`..`nodes_00005_of_00006.mcf`, no subdirectories) so `ImportExecutor._ingest_historic_data` copies `historic/*.mcf*` into `<version>/historic/genmcf/` matching `graph_path: "/*/genmcf/*.mcf*"`.
   Automated Cloud Batch differ compares active `input0` (`2018+`) against the previous active `input0`, while full `1999–2017` vs. `1999–2024+` cutover comparison uses `tools/import_differ/import_differ.py --runner_mode=bigquery` across combined `historic/genmcf/` + `input0/genmcf/`.
2. **Stage initial `2018–2024` raw `D158` TSVs** (see Annual Operator Refresh below) into:
   ```text
   gs://unresolved_mcf/cdc/wonder/cdc_mortality/input_files/
   ```

## Running the Import Locally

1. **Sync staged `2018+` raw TSVs from GCS (default Cloud Batch mode):**
   ```bash
   python3 download.py
   ```
2. **Preprocess raw TSVs into cleaned CSVs:**
   ```bash
   python3 preprocess.py
   ```
3. **Process with StatVar Processor:**
   ```bash
   python3 ../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=staged_input_files/*.csv \
     --pv_map=cdc_mortality_pvmap.csv \
     --config_file=cdc_mortality_metadata.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --statvar_dcid_remap_csv=statvar_dcid_remap.csv \
     --output_path=output/cdc_mortality \
     --output_counters=counters/cdc_mortality_counters.csv
   ```

## Annual Operator Refresh (`2025+`)

When CDC WONDER publishes a new final year in Database `D158`:

1. Scrape all 8 county slices across all 51 jurisdictions (auto-discovers newly published years on `F_D158.V1`; resumable with `--skip_existing=True` or clean with `--noskip_existing`):
   ```bash
   python3 download.py --refresh_live=True --noskip_existing
   ```
2. Stage the freshly scraped raw TSVs to GCS (using `--delete-unmatched-destination-objects` to remove any retired chunk filenames, excluding local `.empty` markers):
   ```bash
   gcloud storage rsync input_files/ \
     gs://unresolved_mcf/cdc/wonder/cdc_mortality/input_files/ \
     --exclude='.*\.empty$' \
     --delete-unmatched-destination-objects
   ```
   *(Never modify `historic/` — the `1999–2017` baseline is frozen.)*
3. The scheduled weekly Cloud Batch job (`0 6 * * 6`, Saturdays at 06:00 UTC) or a manual Cloud Batch trigger syncs the newly staged raw TSVs, runs `preprocess.py` to generate cleaned CSVs, processes active `2018+` `input0`, runs `validation_config.json`, and copies frozen `historic/` shards automatically.

## Testing & Verification

From the repository root:

```bash
./run_tests.sh -p statvar_imports/us_cdc/cdc_mortality
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_cdc/cdc_mortality
./run_tests.sh -l
```
