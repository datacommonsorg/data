# US Census Gazetteer (`USCensusGeos_SurfaceArea`)

Imports US Census Bureau Gazetteer geographic entities (Pass A) and total surface area (`SurfaceArea` = `ALAND + AWATER` converted from square meters to square miles, Pass B) across all 12 in-scope national Gazetteer levels (`state`, `counties`, `cousubs`, `place`, `tracts`, `120CDs` / `*CDs`, `cbsa`, `elsd`, `scsd`, `unsd`, `sdadm`, `zcta`), combining frozen historical baselines (2018, 2025) with 2026+ Census.gov annual Gazetteer releases.

## Source & License

- **Source:** [US Census Bureau Gazetteer Files](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html) (`https://www2.census.gov/geo/docs/maps-data/data/gazetteer/`)
- **Historical Baselines (frozen in GCS):**
  - `2018`: `gs://unresolved_mcf/census/computed_area/historic/surface_area.csv`
  - `2025`: `gs://unresolved_mcf/census/computed_area/20260929/surface_area.csv`
- **License:** US Census Bureau Open Data (`PublicDomain` — `https://www.census.gov/about/policies/open-gov/open-data.html`)
- **Cron Schedule:** `0 05 15 * *` (monthly on the 15th at 05:00 UTC)

## Prerequisites & Working Directory

- Repository root: `data/` with Python virtual environment (`.env`, created via `./run_tests.sh -r`).
- Import working directory: `statvar_imports/us_census/gazetteer`.

## Download & Processing Steps

1. **`download.py`**:
   - Discovers `{YYYY}_Gazetteer/` directories (`YYYY >= 2026`) on Census.gov (and supports explicit historic years `2012`–`2025` via `--years`).
   - Selects the expected in-scope national ZIP archives per year (12 in 2024+, 9–11 in historic 2012–2023; excluding blocklisted `aiannh*`, `aiannht`, `sldl`, `sldu`, `ua`), verifies ZIP integrity, and rejects soft-404 HTML payloads.
   - Atomically extracts raw `.txt` files unchanged into `artifacts/USCensusGeos_SurfaceArea/input_files/{YYYY}/`.
   - Downloads unchanged 2018 and 2025 baseline CSVs into `artifacts/USCensusGeos_SurfaceArea/input_files/historical/` (disable with `--nodownload_historical`).
2. **`run.sh`**:
   - **Pass A (Places — Pure-SVP MCF Mode)**: Processes the latest Gazetteer year's 12 `.txt` files with `generate_csv=0`, `generate_tmcf=0`, and `drop_statvars_without_svobs=0` to emit canonical Place nodes directly to `artifacts/USCensusGeos_SurfaceArea/output/places_{group}_stat_vars.mcf` (skip with `--pass_b_only`).
   - **Pass B (`SurfaceArea` — SVP Observation Mode)**:
     - Processes `2018` and `2025` historical CSVs via `surface_area_historical_config.csv` and `surface_area_historical_pvmap.csv` (unless `--skip_historical` or a raw `input_files/{year}/` directory exists).
     - Processes each `input_files/{YYYY}/` directory (auto-detecting `|` vs `\t` delimiter and UTF-8 vs `latin-1` encoding for historic years) via `surface_area_statvar_processor_config.csv` and `surface_area_pvmap.csv`, computing `SurfaceArea = round((ALAND + AWATER) / 2589988.11, 4)` in `SquareMile` with `measurementMethod = DataCommonsAggregate`.
     - Remaps generated `Area_Thing` to existing `SurfaceArea` via `gazetteer_statvar_remap.csv` and `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`.
     - Concatenates Pass B CSVs into `artifacts/USCensusGeos_SurfaceArea/output/surface_area.csv` and normalizes table prefixes in `surface_area.tmcf` (outside `stat_var_processor`).

## Important Files

- `manifest.json`: Import specification, inputs, source artifact globs, cron schedule, and `validation_config.json` reference.
- `provenance.mcf`: Provenance metadata (`dcid:dc/base/USCensusGeos_SurfaceArea`).
- `download.py` / `download_test.py`: Census.gov + GCS downloader and hermetic unit tests.
- `run.sh`: Two-pass StatVarProcessor orchestration script.
- `gazetteer_places*_config.csv`, `gazetteer_places_*_pvmap.csv`, `places_*_pvmap.csv`, `us_states_fips_pvmap.csv`: Pass A Place entity configs and PV maps.
- `surface_area_statvar_processor_config.csv`, `surface_area_pvmap.csv`, `surface_area_historical_config.csv`, `surface_area_historical_pvmap.csv`, `gazetteer_statvar_remap.csv`: Pass B `SurfaceArea` configs and PV maps.
- `statvar_test_config.json` and `test_data/`: Hermetic StatVarProcessor regression fixtures covering all 12 Place types, historical 2018/2025 CSVs, and 2026 `SurfaceArea`.
- `validation_config.json` and `golden_data/`: Import validation rules (`DELETED_RECORDS_PERCENT`, `DELETED_ENTITY_COUNT`, `MIN_VALUE_CHECK`, `NUM_PLACES_COUNT`, `GOLDENS_CHECK`, `SQL_VALIDATOR`) and golden CSVs (`golden_summary_report.csv`, `golden_places.csv`).

## Running Locally

```bash
cd statvar_imports/us_census/gazetteer
../../../.env/bin/python download.py
bash run.sh --offline   # or bash run.sh with GCS access
```

## Testing & Validation

From the repository root:

```bash
# Unit tests (download_test.py)
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -p statvar_imports/us_census/gazetteer

# StatVarProcessor regression tests (run twice to verify determinism)
.env/bin/python statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_census/gazetteer
.env/bin/python statvar_imports/statvar_imports_test.py --test_root=statvar_imports/us_census/gazetteer

# Repository lint check
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -l
```

## Refresh Procedure

Automated refreshes run monthly (`0 05 15 * *`) via `download.py` and `run.sh`. New Gazetteer year directories (`YYYY >= 2026`) on Census.gov are discovered automatically without code changes. Validation enforces zero entity or observation deletions, `NumPlaces >= 180000`, freshness (`MaxDate >= EXTRACT(YEAR FROM CURRENT_DATE) - 1`), and golden checks against `golden_data/golden_summary_report.csv` and `golden_data/golden_places.csv`.
