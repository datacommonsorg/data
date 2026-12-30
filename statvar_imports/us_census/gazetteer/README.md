# US Census Gazetteer (`USCensusGeos_SurfaceArea` & `USCensusGazetteer_Places`)

Imports US Census Bureau Gazetteer geographic Place entities (`USCensusGazetteer_Places`) and total surface area observations (`USCensusGeos_SurfaceArea`: `SurfaceArea` = `ALAND + AWATER` converted from square meters to square miles) across all 12 in-scope national Gazetteer levels (`state`, `counties`, `cousubs`, `place`, `tracts`, `120CDs` / `*CDs`, `cbsa`, `elsd`, `scsd`, `unsd`, `sdadm`, `zcta`).

Splitting the Place and Stats specifications prevents duplicate Place ingestion across `BaseGeos` (`dc/base/Place`) and `StatisticsProvenance` (`dc/base/USCensusGeos_SurfaceArea`), and allows `USCensusGeos_SurfaceArea` to drop observations for new Gazetteer GEOIDs not yet defined in prod KG until `USCensusGazetteer_Places` lands in prod.

## Source & License

- **Source:** [US Census Bureau Gazetteer Files](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html) (`https://www2.census.gov/geo/docs/maps-data/data/gazetteer/`)
- **Historical Baselines for `USCensusGeos_SurfaceArea` (frozen in GCS):**
  - `2018`: `gs://unresolved_mcf/census/computed_area/historic/surface_area.csv`
  - `2025`: `gs://unresolved_mcf/census/computed_area/20260929/surface_area.csv`
- **License:** US Census Bureau Open Data (`PublicDomain` — `https://www.census.gov/about/policies/open-gov/open-data.html`)
- **Cron Schedule:** `0 05 15 * *` (monthly on the 15th at 05:00 UTC)

## Prerequisites & Working Directory

- Repository root: `data/` with Python virtual environment (`.env`, created via `./run_tests.sh -r`).
- Import working directory: `statvar_imports/us_census/gazetteer`.

## Import Architecture & Processing Steps

1. **Shared Downloader (`download.py`)**:
   - Discovers `{YYYY}_Gazetteer/` directories (`YYYY >= 2026`) on Census.gov (and supports explicit historic years `2012`–`2025` via `--years`).
   - Selects the expected in-scope national ZIP archives per year (excluding blocklisted `aiannh*`, `aiannht`, `sldl`, `sldu`, `ua`), verifies ZIP integrity, and rejects soft-404 HTML payloads.
   - Atomically extracts raw `.txt` files unchanged into `<base_dir>/input_files/{YYYY}/`.
   - For `USCensusGeos_SurfaceArea`, also downloads unchanged 2018 and 2025 baseline CSVs into `artifacts/USCensusGeos_SurfaceArea/input_files/historical/` (disabled for `USCensusGazetteer_Places` via `--nodownload_historical`).

2. **Place Import (`USCensusGazetteer_Places` — Custom TMCF + SVP CSV, currently disabled for prod)**:
   - `run.sh --pass_a_only --base_dir=artifacts/USCensusGazetteer_Places` runs `stat_var_processor.py` across the latest Gazetteer year's 12 `.txt` files in CSV mode (`generate_csv=1`, `generate_tmcf=0`, `generate_statvar_mcf=0`) using `gazetteer_places*_config.csv` and `gazetteer_places_*_pvmap.csv` / `places_*_pvmap.csv`.
   - `merge_places_csv.py` normalizes StatVarProcessor quoting for bracketed/multi-valued MCF expressions (`[SquareMeter ...]`, `[LatLong ...]`, `typeOf`, `overlapsWith`) and merges the 12 geography CSVs into `artifacts/USCensusGazetteer_Places/output/gazetteer_places.csv`, paired with custom TMCF `gazetteer_places.tmcf` and `USCensusGazetteer_Places_provenance.mcf`.
   - **Disabled in prod for now (`config_override.exclude_import_workflow: true`, `config_override.skip_prod_ingestion: true`, no `cron_schedule`):** Excluded from prod Airflow DAG generation and production Spanner ingestion until follow-up work lands to incorporate USGS `FederalCodes_National.txt` multi-county `containedInPlace` and historical Last-Writer-Wins / `alternateName` carry-forward (matching `BaseGeos/census_gazetteer/`), and to split `census_gazetteer/` out of `BaseGeos.textproto`.

3. **Stats Import (`USCensusGeos_SurfaceArea` — Stats-Only + Undefined-Place Filter)**:
   - `run.sh --pass_b_only --filter_undefined_places` runs `stat_var_processor.py` on frozen `2018`/`2025` historical CSVs and `2026+` Census `.txt` files (`SurfaceArea = round((ALAND + AWATER) / 2589988.11, 4)` in `SquareMile` with `measurementMethod: DataCommonsAggregate`), remaps `Area_Thing` to `SurfaceArea` via `gazetteer_statvar_remap.csv`, and concatenates outputs into `artifacts/USCensusGeos_SurfaceArea/output/surface_area.csv` + `surface_area.tmcf`.
   - `filter_undefined_places.py` (invoked by `--filter_undefined_places`) checks unique `observationAbout` DCIDs via `dc_api_wrapper.dc_api_is_defined_dcid` (reusing `mcf_file_util.strip_namespace` and `mcf_file_util.load_mcf_nodes`) and drops rows for places not yet defined in the target Data Commons KG so `dc-import genmcf` produces zero missing references (`Existence_MissingReference* = 0`).
   - Once `USCensusGazetteer_Places` is ingested in production ahead of `USCensusGeos_SurfaceArea`, `--filter_undefined_places` can be removed from `USCensusGeos_SurfaceArea`'s `scripts` entry in `manifest.json`.
   - **Production ingestion disabled for now (`config_override.skip_prod_ingestion: true`):** Automated runs execute ET, validation, and staging ingestion first before enabling production Spanner ingestion.

## Important Files

- `manifest.json`: Dual import specifications (`USCensusGeos_SurfaceArea` and `USCensusGazetteer_Places`).
- `USCensusGeos_SurfaceArea_provenance.mcf`: Provenance metadata (`dcid:dc/base/USCensusGeos_SurfaceArea`, `StatisticsProvenance`).
- `USCensusGazetteer_Places_provenance.mcf`: Provenance metadata (`dcid:dc/base/USCensusGazetteer_Places`, `PlaceProvenance`).
- `download.py` / `download_test.py`: Census.gov + GCS downloader and hermetic unit tests.
- `run.sh`: Orchestration script supporting `--pass_a_only`, `--pass_b_only`, `--filter_undefined_places`, `--skip_historical`, and `--offline`.
- `gazetteer_places.tmcf`, `merge_places_csv.py`, `merge_places_csv_test.py`: Custom TMCF and CSV merger/tests for `USCensusGazetteer_Places`.
- `filter_undefined_places.py`, `filter_undefined_places_test.py`: DC API place existence filter and hermetic unit tests for `USCensusGeos_SurfaceArea`.
- `gazetteer_places*_config.csv`, `gazetteer_places_*_pvmap.csv`, `places_*_pvmap.csv`, `us_states_fips_pvmap.csv`: Place SVP configs and PV maps.
- `surface_area_statvar_processor_config.csv`, `surface_area_pvmap.csv`, `surface_area_historical_config.csv`, `surface_area_historical_pvmap.csv`, `gazetteer_statvar_remap.csv`: `SurfaceArea` SVP configs and PV maps.
- `statvar_test_config.json` and `test_data/`: Hermetic StatVarProcessor regression fixtures for all 12 Place CSV tables, historical 2018/2025 CSVs, and 2026 `SurfaceArea`.
- `validation_config.json` (`USCensusGeos_SurfaceArea`), `places_validation_config.json` (`USCensusGazetteer_Places`), and `golden_data/`: Validation configs and goldens (`golden_summary_report.csv`, `golden_places.csv`).

## Running Locally

```bash
cd statvar_imports/us_census/gazetteer

# Stats import (USCensusGeos_SurfaceArea)
../../../.env/bin/python download.py
bash run.sh --pass_b_only --filter_undefined_places

# Place import (USCensusGazetteer_Places)
../../../.env/bin/python download.py --nodownload_historical --output_dir=artifacts/USCensusGazetteer_Places/input_files
bash run.sh --pass_a_only --base_dir=artifacts/USCensusGazetteer_Places
```

## Testing & Validation

From the repository root:

```bash
# Unit tests (download_test.py, merge_places_csv_test.py, filter_undefined_places_test.py)
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -p statvar_imports/us_census/gazetteer

# StatVarProcessor regression tests (run twice to verify determinism)
.env/bin/python statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_census/gazetteer
.env/bin/python statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_census/gazetteer

# Repository lint check
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -l
```

## Refresh Procedure

Automated refreshes run monthly (`0 05 15 * *`) via `download.py` and `run.sh`. New Gazetteer year directories (`YYYY >= 2026`) on Census.gov are discovered automatically without code changes.
