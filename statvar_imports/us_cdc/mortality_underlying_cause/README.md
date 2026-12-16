# CDC WONDER Underlying Cause of Death (`CDC_Mortality_UnderlyingCause`)

Semi-automated import (`dcid:GCPCloudRunSemiAutomaticRefresh`) for US Underlying Cause of Death mortality statistics across the ICD-10 113 Cause List (`1999–present`) from the CDC WONDER online database.

- **Import Name**: `CDC_Mortality_UnderlyingCause`
- **Source Databases**:
  - **1999–2020 Frozen Historical Data (`D76`, `historic/` GCS folder)**: Resolved historical `nodes.mcf` shards originally generated from CDC WONDER `D76` (`https://wonder.cdc.gov/ucd-icd10.html`), stored flat in the import's GCS `historic/` directory (`gs://<import_bucket>/statvar_imports/us_cdc/mortality_underlying_cause/CDC_Mortality_UnderlyingCause/historic/`). Preserves 100% of `1999–2020` national, state, and county observations—including all four discontinued `D76` bridged-race cohorts (`WhiteAlone`, `BlackOrAfricanAmericanAlone`, `AsianOrPacificIslander`, `AmericanIndianOrAlaskaNative`), which CDC permanently ended after `2020`. `ImportExecutor._ingest_historic_data` copies `historic/*.mcf*` into `<version>/historic/genmcf/` automatically without duplicating historical files in Python code.
  - **2021–Present Active Refresh (`D158`, `input0`)**: CDC WONDER Underlying Cause of Death, 2018–Present (`https://wonder.cdc.gov/ucd-icd10-expanded.html`), staged as unmodified raw CSVs in GCS at `gs://unresolved_mcf/cdc/UnderlyingCause/mortality_underlying_cause/input_files/`.
- **Geographic Granularity**: Country (`country/USA`), States (`50` states + DC), and Counties (`~3,051` unsuppressed counties in active `2021–2024` slices; `3,103` total places).
- **Dimensions & Measures (`2021–present` active `D158` slices)**:
  - **Dimensions**: Year (annual series, no `observationPeriod` property to match historical `1999–2020` facets), ICD-10 113 Cause List (`137` GR113 codes, preserving the 8 legacy schema overrides for `Count_Death_*` and `AIDS`), Ten-Year Age Groups (`D158.V5`), and Sex (`D158.V7`).
  - **Measures**:
    - `Deaths` (`populationType: MortalityEvent`, `measuredProperty: count`).
    - `Crude Rate` per 100,000 (`measurementMethod: CrudeRate`, `scalingFactor: 100000`, `measurementDenominator: -causeOfDeath,+populationType=Person`). CDC WONDER enforces confidentiality suppression (`<10` deaths) and NCHS's February 2026 reliability standard (suppressing rates whose 95% CI relative width exceeds 160% of the rate) server-side; non-numeric placeholders (`Suppressed`, `Unreliable`, `Not Applicable`) are skipped automatically by `stat_var_processor.py`. Note: CDC WONDER `D158` omits `Population` and `Crude Rate` for `county_age` queries (`county_age` returns `Deaths` only).
  - **Explicitly Excluded**:
    - `Population` (`Count_Person*` denominators) and 95% confidence interval bounds are ignored in `mortality_underlying_cause_pvmap.csv` (redundant with dedicated Census population imports).
- **Temporal Coverage**: `1999–2020` (frozen `historic/`) + `2021–2024+` (active `input0`, rolling forward automatically as CDC publishes `2025+`).

---

## Prerequisites & Working Directory

Run all commands from this directory (`statvar_imports/us_cdc/mortality_underlying_cause/`) with the repository Python environment (`.env` created via `./run_tests.sh -r` at the repo root) and GCP credentials with read access to `gs://unresolved_mcf`.

---

## Workflow

### Step 1: Acquire Staged Raw `2021+` Inputs (`download.py`)

**Default Cloud Run Semi-Automated Mode (`--refresh_live=False`)**:
```bash
python3 download.py
```
Atomically downloads staged `2021+` unmodified raw `D158` CSVs from `gs://unresolved_mcf/cdc/UnderlyingCause/mortality_underlying_cause/input_files/` into `input_files/` (`.tmp` + `os.replace()`) and removes stale local files. Completes in `< 1` minute without live CDC WONDER rate-limit flakiness.

### Step 2: Schema Mapping (`stat_var_processor.py`)

```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/*.csv \
  --pv_map=mortality_underlying_cause_pvmap.csv \
  --config_file=mortality_underlying_cause_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --statvar_dcid_remap_csv=mortality_underlying_cause_statvar_remap.csv \
  --output_path=output/mortality_underlying_cause \
  --output_counters=counters/mortality_underlying_cause_counters.csv
```
Processes unmodified `input_files/*.csv` directly into `output/mortality_underlying_cause.csv`, `output/mortality_underlying_cause.tmcf`, and any newly encountered StatVar definitions in `output/mortality_underlying_cause_stat_vars.mcf` (matched via `node_mcf: "output/mortality_underlying_cause*_stat_vars.mcf"` in `manifest.json`, excluding auto-generated `*_stat_vars_schema.mcf`). `mortality_underlying_cause_statvar_remap.csv` maps the four newly observed `85+` StatVars (`age: dcid:Years85Onwards`) to Data Commons' canonical `Count_MortalityEvent_85OrMoreYears_*` DCIDs.

---

## Historical `1999–2020` `historic/` Setup & Differ Behavior

Frozen `1999–2020` `D76` observations (national, state, county, including discontinued bridged-race cohorts) are **not** copied or merged in Python scripts. Instead, an operator stages the resolved `1999–2020` MCF shards **flat** (no subfolders, so `graph_path: "/*/genmcf/*.mcf*"` matches all 50 shards) once into the import's GCS `historic/` directory:
```bash
# One-time operator setup (staging bucket or prod bucket as appropriate):
for i in $(seq -f "%05g" 0 27); do
  gcloud storage cp "gs://datacommons_public/unresolved_mcf/cdc/mortality/ucd_states/20230728/nodes.mcf-${i}-of-00028" \
    "gs://<import_bucket>/statvar_imports/us_cdc/mortality_underlying_cause/CDC_Mortality_UnderlyingCause/historic/ucd_states_nodes.mcf-${i}-of-00028"
done
for i in $(seq -f "%05g" 0 21); do
  gcloud storage cp "gs://datacommons_public/unresolved_mcf/cdc/mortality/ucd_county/20231005/nodes.mcf-${i}-of-00022" \
    "gs://<import_bucket>/statvar_imports/us_cdc/mortality_underlying_cause/CDC_Mortality_UnderlyingCause/historic/ucd_county_nodes.mcf-${i}-of-00022"
done
```
*(Note: The `22` county shards in `ucd_county/20231005/` are byte-for-byte identical to the CNS `ucd_county/20261203/` folder referenced by `CDC_Mortality_UnderlyingCause.textproto`, which was re-copied as `nodes.mcf@22` to satisfy `auto2w` `mcf_url` uniformity.)*

During every Cloud Run import execution, `ImportExecutor._ingest_historic_data` automatically copies `historic/*.mcf*` into `<version>/historic/genmcf/` alongside the active `2021+` output in `<version>/input0/genmcf/`. Automated differ compares `input0` (`2021+`) against the previous active `input0` (`2021+`), while full `1999–2020` vs `1999–2024+` comparison uses `tools/import_differ/import_differ.py --runner_mode=bigquery` across combined `historic/genmcf/` + `input0/genmcf/`.

---

## Operator Refresh Procedure (Annual `D158` Update for `2025+`)

When CDC WONDER publishes a new annual release on `D158`:
1. Run the 9-slice live downloader locally:
   ```bash
   python3 download.py --refresh_live=True --years=2021-2026 --output_dir=input_files
   ```
   - `download.py` auto-discovers published years from `F_D158.V1` on the CDC WONDER form, strips `"---"` caveat footers and `"Notes == Total"` summary rows, partitions large states/slices into 2-year or 1-year chunks and age-group buckets (`state_age` across `F_D158.V9=*All*` including `Not Stated` so Connecticut's missing 2022+ county populations never suppress state-level denominators, and large `county_age` states) to stay under WONDER's 75,000-row cap and 120s gateway timeout, handles HTTP `429` with a 31-minute (`1,860s`) cooldown, cleans stale chunk files, and raises a summary `RuntimeError` if any slice/state fails.
   - To retry a specific slice or state:
     ```bash
     python3 download.py --refresh_live=True --slices=county_age --states=48 --years=2025
     ```
2. Verify locally with `stat_var_processor.py` on `input_files/*.csv`.
3. Sync the updated unmodified raw `input_files/` directory to GCS (removing any replaced/split chunk CSVs so stale overlapping chunks are never left behind):
   ```bash
   gcloud storage rsync --delete-unmatched-destination-objects input_files/ gs://unresolved_mcf/cdc/UnderlyingCause/mortality_underlying_cause/input_files/
   ```
   *(Never modify `historic/` — the `1999–2020` `D76` baseline is frozen.)*
4. Trigger or wait for the scheduled weekly Cloud Run import (`cron_schedule: "0 6 * * 6"`, Saturdays at 06:00 UTC).

---

## Validation

In addition to the global defaults in `tools/import_validation/validation_config.json` (`DELETED_RECORDS_PERCENT` at `0.1%`, `EMPTY_IMPORT_CHECK`, `MISSING_REFS_COUNT`, `LINT_ERROR_COUNT`), `validation_config.json` defines four fail-closed `SQL_VALIDATOR` rules scoped to active `2021+` `input0` StatVars in `stats`:
- `check_active_statvar_coverage_and_freshness`: Verifies `COUNT(DISTINCT StatVar) >= 2700`, `0` redundant `Count_Person*` denominator StatVars, `>= 2500` fresh StatVars within a 3-year publication lag, exact `2021` start boundary, and latest year within the 3-year lag window.
- `check_core_active_statvars_freshness`: Verifies all `27` core active mortality and `CrudeRate` StatVars (including legacy `GR113` `Count_Death_*` and `AIDS` overrides) start at `2021` and remain within the 3-year publication lag window.
- `check_major_causes_county_place_coverage`: Verifies 5 major underlying causes (`Count_Death_Neoplasms`, `Count_Death_DiseasesOfTheCirculatorySystem`, `Count_MortalityEvent_DiseasesOfHeart`, `Count_MortalityEvent_CerebrovascularDiseases`, `Count_MortalityEvent_ChronicLowerRespiratoryDiseases`) maintain broad US county coverage (`>= 2,000` places each).
- `check_state_age_crude_rate_completeness`: Verifies senior Heart Disease state-by-age `CrudeRate` StatVars cover all `50` states + DC + `country/USA` (`52` places) across every active year (`NumObservations >= 50 * num_years`), preventing `F_D158.V9` state-batch denominator loss.

---

## Important Files

| File | Description |
|---|---|
| `download.py` | Default GCS staging sync (`--refresh_live=False`) for `2021+` raw `D158` CSVs and 9-slice live `D158` downloader (`--refresh_live=True`). |
| `download_test.py` | Offline unit tests for GCS staging, 9-slice `D158` payloads, `"Total"` row stripping, `429` cooldown, partitioning, error propagation, and DuckDB verification of `validation_config.json`. |
| `mortality_underlying_cause_pvmap.csv` | PV map with column-scoped `Sex`/`Gender`/`Ten-Year Age Groups`, `Deaths` and `Crude Rate` measures, ignored `Population` denominators and 95% CI columns, and all 137 GR113 codes (including 8 legacy overrides). |
| `mortality_underlying_cause_metadata.csv` | `StatVarProcessor` config (`output_columns`, `header_rows`, `spell_check=False`, national `observationAbout=country/USA` default). |
| `mortality_underlying_cause_statvar_remap.csv` | Remaps the four newly observed `85+` StatVars (`Count_MortalityEvent_Years85Onwards_*`) to Data Commons' canonical `Count_MortalityEvent_85OrMoreYears_*` DCIDs. |
| `manifest.json` | Semi-automated import manifest (`cron_schedule: "0 6 * * 6"`, `resource_limits`, `scripts`, `import_inputs`, `source_files`). |
| `validation_config.json` | Import-specific fail-closed DuckDB `SQL_VALIDATOR` coverage, freshness, county-coverage, and state-age `CrudeRate` completeness checks on active `2021+` `input0`. |
| `test_data/` | Paired multi-place-type (`country/USA`, `geoId/10`, `geoId/01`, `geoId/10001`, `geoId/01001`) `StatVarProcessor` input fixtures and expected `.csv`/`.tmcf` outputs (covering leading-zero FIPS padding). |

---

## Testing

From the repository root:
```bash
./run_tests.sh -p statvar_imports/us_cdc/mortality_underlying_cause
./run_tests.sh -l
```
