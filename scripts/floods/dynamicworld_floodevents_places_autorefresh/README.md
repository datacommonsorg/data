# Dynamic World V1 Flood Events Places AutoRefresh (`DynamicWorld_FloodEvents_Places_AutoRefresh`)

## Overview
This import extracts monthly (`P1M`) and annual (`P1Y`) flood event area (`Area_FloodEvent`) and count (`Count_FloodEvent`) observations across S2 level-10 cells (`s2CellId/...`) and aggregated places (`Earth`, continents, `country/*`, `wikidataId/*`, `nuts/*`, `usc/*`, `geoId/*`, `zip/*`) directly from Google Earth Engine's Dynamic World V1 near-real-time land cover dataset:

- **Dataset Catalog**: [GOOGLE/DYNAMICWORLD/V1](https://developers.google.com/earth-engine/datasets/catalog/GOOGLE_DYNAMICWORLD_V1)
- **Earth Engine Collection ID**: `GOOGLE/DYNAMICWORLD/V1`
- **Land Mask Boundary**:
  - Historical `2015`–`2025` annual `place_svobs` CSVs (legacy `2025` ends at `2025-10`) and legacy `2026-01`..`2026-09` monthly raster CSVs are bootstrapped from `gs://datcom-prod-imports/scripts/floods/` and were originally generated with `UMD/hansen/global_forest_change_2015` (preserved verbatim for production parity).
  - Newly downloaded `2026-10+` monthly rasters use `UMD/hansen/global_forest_change_2025_v1_13` (`datamask == 1`).
- **Temporal Coverage**: Full historical series from `2015` through the latest complete calendar month (`P1M` and `P1Y` rollups), partitioned into 6 chronological splits (`2015_2017`, `2018_2019`, `2020_2021`, `2022_2023`, `2024_2025`, `2026_onwards`).
- **Spatial Coverage**: Global (`-60,-180,75,180`) with `place_properties_cache_with_s2_10.pkl` place rollups matching `scripts/floods/flood_events_pipeline_config.py`.
- **Statistical Variables**: Canonical `Area_FloodEvent` (`dcs:SquareKilometer`) and `Count_FloodEvent`, mapped directly via static `dynamicworld_floodevents_places.tmcf` (both StatVars already exist in the Data Commons schema, so `manifest.json` omits `node_mcf`).
- **Refresh Schedule**: Monthly on the 1st at 05:00 UTC (`0 5 1 * *`).

---

## Earth Engine IAM & `--ee_project` Setup
`download_script.py` authenticates via Application Default Credentials (ADC) with scopes `earthengine` and `cloud-platform`. The GCP project used for Earth Engine requests is resolved in order:
1. `--ee_project` flag (if explicitly provided)
2. `GOOGLE_CLOUD_PROJECT` environment variable
3. ADC default quota/billing project
4. Fallback `datcom-import-automation-prod`

The executing user or Cloud Batch service account must have Earth Engine API access (`roles/earthengine.viewer` and `roles/serviceusage.serviceUsageConsumer`) on the resolved project, plus read access to:
- `gs://datcom-prod-imports/place_cache/place_properties_cache_with_s2_10.pkl`
- `gs://datcom-prod-imports/scripts/floods/events/place_svobs/DynamicWorldFloods-events-{2015..2025}-place_svobs.csv`
- `gs://datcom-prod-imports/scripts/floods/raster_csv/`

---

## Data Acquisition & Processing Architecture

Download and preprocessing are separated into two sequential scripts in `manifest.json` (`download_script.py`, then `preprocess.py`):

1. **Source Data Acquisition (`download_script.py`)**:
   - Fetches and saves raw source artifacts under `--input_dir` (`input_files/` by default: `geotiff/<YYYY-MM>/`, `raster_csv/`, `place_svobs/`, `cache/`), cleaning stale local download directories on startup unless `--skip_existing=True` is passed.
   - Defaults to all complete calendar months YTD (`default_ytd_date_range()`) so every monthly refresh preserves prior months (`P1M`) and supports cumulative annual rollups (`P1Y`) with zero unintended deletions.
   - Downloads `place_properties_cache_with_s2_10.pkl` into `input_files/cache/` via atomic object-only GCS read.
   - On default global YTD runs (`--start_date` and `--end_date` unset, global default bounds):
     - Bootstraps historical `2015`–`2025` annual `place_svobs` CSVs from `gcs_folder/place_svobs/` or `gs://datcom-prod-imports/scripts/floods/events/place_svobs/DynamicWorldFloods-events-{2015..2025}-place_svobs.csv` into `input_files/place_svobs/` (verifying completeness through `YYYY-12`, or `2025-10` for legacy `2025`, and writing through to `gcs_folder/place_svobs/`).
     - Checks every `2026+` prior year in `range(history_start_year, min_active_year)` across February year rollovers: copies complete cached annual CSVs into `input_files/place_svobs/`, or queues all 12 calendar months of any missing/incomplete prior year for download so `preprocess.py` can recompute it.
   - For each queued month, resolves source data in order: (1) local `input_files/raster_csv/dw_flood_YYYY-MM.csv` (when `--skip_existing=True`), (2) persistent executor-mounted cache `gcs_folder/raster_csv/` (`import_cache/DynamicWorld_FloodEvents_Places_AutoRefresh`, when `--use_gcs_cache=True` and global default bounds), (3) object-only bootstrap from legacy production raster CSVs (`gs://datcom-prod-imports/scripts/floods/raster_csv/`), and (4) direct Google Earth Engine GeoTIFF tile download (`ee.ImageCollection('GOOGLE/DYNAMICWORLD/V1')`, `water >= 0.7`, monthly `max()`, masked against `UMD/hansen/global_forest_change_2025_v1_13`, unmasked to `0`, skipping empty all-zero 4°×4° tiles) into `input_files/geotiff/<YYYY-MM>/*.tif` via parallel `getDownloadURL()` + `util/download_util_script.download_file()` (with per-thread `requests.Session` reuse).
2. **Raster Conversion, Event Aggregation & Chronological Splitting (`preprocess.py`)**:
   - Cleans stale `input_files/events/` and prior split CSVs in `--output_dir` (`output/` by default) on startup unless `--skip_existing=True` is passed.
   - Converts any newly downloaded `input_files/geotiff/<YYYY-MM>/*.tif` directories via `scripts/earthengine/raster_to_csv.py` using an isolated temporary symlink staging directory containing only the exact downloaded tile list (preventing stale GeoTIFF pickup while avoiding Linux `ARG_MAX` limits), and persists non-empty global monthly raster CSVs to `gcs_folder/raster_csv/`.
   - Runs `scripts/earthengine/process_events.py` across non-empty monthly raster CSVs per active year (and any missing/incomplete `2026+` prior year on rollovers) with the settings from `scripts/floods/flood_events_pipeline_config.py` (`s2_level=10`, `max_overlap_place_hop=2`, `max_event_interval_days=45`, `output_place_svobs_dates=['YYYY-MM-DD', 'YYYY-MM', 'YYYY']`, `aggregate_by_contained_in_place=True`).
   - On default global YTD runs:
     - Persists full-YTD and recomputed prior-year annual `place_svobs` CSVs to `gcs_folder/place_svobs/`.
     - Loads bootstrapped/carried-forward historical annual CSVs from `input_files/place_svobs/` (or `gcs_folder/place_svobs/`), verifies every prior year in `[history_start_year, min_active_year)` is complete through its terminal month (`YYYY-12`, or `2025-10` for legacy `2025`, raising `RuntimeError` otherwise), and consolidates deterministic output into 6 chronological split CSVs under `output/` (`dynamicworld_floodevents_places_{2015_2017,2018_2019,2020_2021,2022_2023,2024_2025,2026_onwards}.csv`), raising an error on conflicting duplicate keys or empty splits.
   - Custom `--start_date` / `--end_date` or regional `--bounds` runs skip historical bootstrap, prior-year carry-forward, and annual cache writes, writing only the single `--consolidated_csv` under `--output_dir`.
3. **Static Template MCF Mapping (`dynamicworld_floodevents_places.tmcf`)**:
   - Maps each split CSV directly to canonical `dcs:Area_FloodEvent` (`unit: dcs:SquareKilometer`) and `dcs:Count_FloodEvent` `StatVarObservation` nodes during `genmcf`.
4. **Validation (`validation_config.json`)**:
   - Configures import-specific `check_max_date_consistent` and `check_flood_data_freshness_and_history` (verifying `MinDate <= '2015'` on the `2015_2017` split, expected historical bounds across `2015`–`2025`, `MinDate` year `= '2026'` on the `2026_onwards` split, and month-level `MaxDate` freshness within 2 calendar months of `CURRENT_DATE` on the `2026_onwards` split), merged with global default validation rules (`check_deleted_records_percent` at `0.1%`, `check_empty_import`, `check_missing_refs_count`, `check_lint_error_count`).

---

## Output CSV Schema

`output/dynamicworld_floodevents_places_<split>.csv`:

| Column | Description | Example |
| --- | --- | --- |
| `observationAbout` | Place or S2 Level-10 cell DCID | `country/IND`, `s2CellId/0x39ed540000000000` |
| `observationDate` | Month (`YYYY-MM`) or Year (`YYYY`) | `2026-11`, `2026` |
| `observationPeriod` | ISO-8601 observation period | `P1M`, `P1Y` |
| `area` | Flooded area in `SquareKilometer` (`Area_FloodEvent`) | `142.35` |
| `count` | Number of flood events (`Count_FloodEvent`) | `3` |

---

## Important Files

- `download_script.py`: Fetches and caches Earth Engine GeoTIFF tiles, legacy/cached S2-13 raster CSVs, historical annual `place_svobs` CSVs, and the S2 place-properties cache under `input_files/`.
- `preprocess.py`: Converts downloaded GeoTIFFs via `raster_to_csv.py`, aggregates flood events & place rollups via `process_events.py`, verifies prior-year completeness, and writes deterministic split CSVs under `output/`.
- `dynamicworld_floodevents_places.tmcf`: Static Template MCF mapping `area` -> `dcs:Area_FloodEvent` and `count` -> `dcs:Count_FloodEvent`.
- `manifest.json`: Auto-refresh manifest (`DynamicWorld_FloodEvents_Places_AutoRefresh`) wiring `download_script.py` -> `preprocess.py`, the 6 split CSVs with `dynamicworld_floodevents_places.tmcf`, `source_files` (`input_files/geotiff/**/*.tif`, `input_files/raster_csv/dw_flood_*.csv`, `validation_config.json`), and monthly schedule.
- `validation_config.json`: Import-specific consistency, history, and freshness rules.
- `download_script_test.py`, `preprocess_test.py` & `test_data/`: Hermetic unit tests and representative fixtures covering all 9 place types (`Earth`, continents, `country/*`, `s2CellId/*`, `wikidataId/*`, `nuts/*`, `usc/*`, `geoId/*`, `zip/*`).

---

## Chronological Split Layout & Resource Sizing

Because the full `2015`–`2026+` dataset contains ~29M+ observations across 12+ years, `manifest.json` partitions `import_inputs` into 6 bounded chronological splits (`2015_2017`, `2018_2019`, `2020_2021`, `2022_2023`, `2024_2025`, `2026_onwards`, ~2.8M–5.6M observations per split) and requests `resource_limits: {"cpu": 16, "memory": 128, "disk": 300}` (`n2-highmem-16` on Cloud Batch). Each split stays well within local `ImportDiffer` and `genmcf` memory budgets while retaining 100% of `2015`–present observations under automated refresh.

---

## Manual Execution & Testing

Run from the repository root (`data/`):

```bash
# 1. Run unit tests (auto-discovered via __init__.py)
./run_tests.sh -p scripts/floods/dynamicworld_floodevents_places_autorefresh

# 2. Download source data and preprocess full 2015-present splits globally
python3 scripts/floods/dynamicworld_floodevents_places_autorefresh/download_script.py
python3 scripts/floods/dynamicworld_floodevents_places_autorefresh/preprocess.py

# 3. Custom regional / single-month test run (no historical bootstrap or cache writes)
python3 scripts/floods/dynamicworld_floodevents_places_autorefresh/download_script.py \
  --start_date=2026-10-01 \
  --end_date=2026-11-01 \
  --bounds=24.72,83.83,26.06,88.26
python3 scripts/floods/dynamicworld_floodevents_places_autorefresh/preprocess.py \
  --start_date=2026-10-01 \
  --end_date=2026-11-01 \
  --bounds=24.72,83.83,26.06,88.26
```
