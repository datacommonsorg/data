# Dynamic World V1 Flood Import (`DynamicWorld_Floods`)

## Overview
This custom-script import extracts monthly (`P1M`) flooded area observations (`Area_FloodEvent`, `SquareKilometer`, `measurementMethod: DataCommonsAggregate`) per S2 Level-13 cell (`s2CellId/...`) directly from Google Earth Engine's Dynamic World V1 near-real-time land cover dataset, matching the production schema defined in `flood-svobs.tmcf`:

- **Dataset Catalog**: [GOOGLE/DYNAMICWORLD/V1](https://developers.google.com/earth-engine/datasets/catalog/GOOGLE_DYNAMICWORLD_V1)
- **Earth Engine Collection ID**: `GOOGLE/DYNAMICWORLD/V1`
- **Land Mask Asset**: `UMD/hansen/global_forest_change_2025_v1_13` (`datamask == 1`)
- **Temporal Coverage**: Complete calendar months YTD by default (`YYYY-01-01` through first day of current month; full prior calendar year in January), with automatic carry-forward of prior cached years across February year rollovers (`YYYY-MM`, period `P1M`)
- **Spatial Coverage**: Global (`-60,-180,84,180`, covering the full Sentinel-2 / Dynamic World V1 latitude envelope including Arctic floods above `75°N`) at S2 Level-13 cell granularity
- **Statistical Variable**: Canonical `Area_FloodEvent` (`SquareKilometer`, `measurementMethod: DataCommonsAggregate`)
- **Processing Method**: `dcid:CustomScript` (static `dynamic_world_flood_output.tmcf` directly over the consolidated CSV, without invoking `stat_var_processor.py`)
- **Refresh Schedule**: Monthly on the 2nd at 08:00 UTC (`0 8 2 * *`), using the default `ExecutorConfig.user_script_timeout` (`86400` seconds / 24 hours)

---

## Earth Engine IAM & `--ee_project` Setup
`download_script.py` authenticates via Application Default Credentials (ADC) with scopes `earthengine` and `cloud-platform`. The GCP project used for Earth Engine requests is resolved in order:
1. `--ee_project` flag (if explicitly provided)
2. `GOOGLE_CLOUD_PROJECT` environment variable
3. ADC default quota/billing project
4. Fallback `datcom-import-automation-prod`

The executing user or Cloud Run service account must have Earth Engine API access (`roles/earthengine.viewer` and `roles/serviceusage.serviceUsageConsumer`) on the resolved project.

---

## Data Acquisition & Processing Architecture

1. **Direct Earth Engine Download, Monthly Raster Caching & S2 Consolidation (`download_script.py`)**:
   - Cleans stale local intermediate directories (`input_files/geotiff/`, `input_files/raster_csv/`, `input_files/events/`) and stale outputs (`output/dynamic_world_flood_output.csv`, `output/dynamic_world_flood_s2_places.mcf`) on startup unless `--skip_existing=True` is passed.
   - Queries `ee.ImageCollection('GOOGLE/DYNAMICWORLD/V1')` month-by-month over `[start_date, end_date)` (defaulting to complete YTD calendar months).
   - Resolves each month's S2 Level-13 raster CSV (`dw_flood_YYYY-MM.csv`) in order: (1) local `input_files/raster_csv/` (when `--skip_existing=True`), (2) persistent executor-mounted cache `gcs_folder/raster_csv/` (`import_cache/DynamicWorld_Floods`, when `--use_gcs_cache=True` and global bounds), (3) object-only bootstrap from legacy production raster CSVs (`gs://datcom-prod-imports/scripts/floods/raster_csv/`), and (4) direct Google Earth Engine download (`water >= 0.7`, monthly `max()`, masked against `UMD/hansen/global_forest_change_2025_v1_13`, unmasked to `0`, skipping dry 4°×4° tiles) via parallel `getDownloadURL()` + `util/download_util_script.download_file()` (reusing per-thread `requests.Session` objects) and a single glob-based `scripts/earthengine/raster_to_csv.py` call (`dw_flood_<YYYY-MM-01>_*.tif`, avoiding `ARG_MAX` limits).
   - Persists full-YTD annual S2 SVObs CSVs to `gcs_folder/annual_svobs/` (only on default YTD runs) and carries forward prior automated years automatically across February year rollovers, inspecting the actual `YYYY-MM` months present in each `annual_svobs` file so a partial annual snapshot (e.g., Jan–Nov after a failed January run) never shadows uncovered monthly files in `gcs_folder/raster_csv/`.
   - Writes deterministic output directly to `output/dynamic_world_flood_output.csv` atomically via a PID-suffixed temp file (raising `ValueError` on conflicting duplicate keys), mapped directly by static `dynamic_world_flood_output.tmcf` without running `stat_var_processor.py`.
2. **S2 Place Node MCF (`output/dynamic_world_flood_s2_places.mcf`) — KG Existence Filtering & Spanner `genmcf` Scope**:
   - Before writing `output/dynamic_world_flood_s2_places.mcf` (configurable via `--places_mcf` and `--filter_existing_kg_places=True`), `download_script.py` queries the Data Commons v2 node API (`->typeOf`) in parallel batches and skips any `S2CellLevel13` cell already defined in external KG provenances (such as `dc/base/Place`), caching confirmed external KG cells in `gcs_folder/known_kg_s2_cells.txt` across refreshes. Only genuinely missing `S2CellLevel13` cells (or cells owned exclusively by `dc/base/DynamicWorld_Floods`) are emitted with their Level-10 `containedInPlace` parent, preventing double-ingestion of existing KG places while eliminating `Existence_MissingReference_observationAbout` lint errors.
   - **Important (`auto2w` vs. Spanner `genmcf`)**: In Google3, `DynamicWorld_Floods.textproto` is a `STATS` import defining only `table` entries (`csv_path` + `mapping_path`) and does not ingest `node_mcf`. Therefore `output/dynamic_world_flood_s2_places.mcf` targets Cloud Run / Spanner `import-tool.jar genmcf` existence validation only. If Google3 KG `auto2w` also needs newly flooded 2026+ `S2CellLevel13` place nodes, wire `dynamic_world_flood_s2_places.mcf` into the dedicated `PLACE` import `FloodsS2Cells.textproto` (in `import_groups: "place"`).
3. **Validation (`validation_config.json`)**:
   - Configures import-specific `check_deleted_entity_count` (`threshold: 0`, protecting emitted `S2CellLevel13` place nodes), companion `check_golden_s2_places` (`GOLDENS_CHECK` over `golden_data/golden_s2_places.mcf` vs. `output/dynamic_world_flood_s2_places.mcf`), `check_max_date_consistent`, and month-level `check_flood_data_freshness` (`MaxDate` within 2 calendar months of `CURRENT_DATE`), merged with the global default validation rules (`check_deleted_records_percent` at `0.1%`, `check_empty_import`, `check_missing_refs_count`, `check_lint_error_count` at `0`).

---

## Output CSV Schema

`output/dynamic_world_flood_output.csv` (mapped by `dynamic_world_flood_output.tmcf`):

| Column | Description | Example |
| --- | --- | --- |
| `observationAbout` | S2 Level-13 cell DCID | `dcid:s2CellId/0x5b267c8c00000000` |
| `observationDate` | Observation month (`YYYY-MM`) | `2026-10` |
| `observationPeriod` | ISO-8601 observation period | `P1M` |
| `area` | Flooded area in `SquareKilometer` (`Area_FloodEvent`) | `0.214031` |

---

## Historical Table Handling, Multi-Year Scaling & 2022–2025 Gap

- **Retained 2015–2022 production data**: In Google3 (`DynamicWorld_Floods.textproto`), historical observations for `2015-07` through `2022-10` (`17,112,494` production S2 Level-13 observations) are preserved in a dedicated static historical `table` + `mcf_proto_url` block (`flood-svobs.tmcf` + `/cns/jv-d/home/datcom/v3_mcf/floods/dynamic_world/csv/*.csv`), while the automated `auto2w` Cloud Run table serves `2026+` observations via `src_latest_version_file`.
- **2022-11 through 2025-12 gap**: `36` of the `38` monthly raster CSVs (`2022-11`..`2025-10`) already exist under `gs://datcom-prod-imports/scripts/floods/raster_csv/` (only `2025-11` and `2025-12` are missing). Backfilling `2022-11`..`2025-12` into the static historical table is tracked with `b/525695626` owners as a separate follow-up so the live CNS historical corpus is not mutated unapproved.
- **Multi-year carry-forward scaling**: Dropping `stat_var_processor.py` in favor of static `dynamic_world_flood_output.tmcf` removes ~50 min of single-threaded per-row SVP overhead at ~3M rows, and the default `ExecutorConfig.user_script_timeout` (`86400` seconds / 24 hours) accommodates cold multi-month Earth Engine downloads. As automated years (`2026`, `2027`, …) accumulate in `gcs_folder/annual_svobs/`, completed years can be frozen into an immutable static historical `table` block in `DynamicWorld_Floods.textproto` (and removed from `import_cache/DynamicWorld_Floods/annual_svobs/` and `raster_csv/`) to keep monthly runtimes bounded.

---

## Directory Structure

- `manifest.json`: Import automation specification (`scripts: ["download_script.py"]`, static `dynamic_world_flood_output.tmcf`, `output/dynamic_world_flood_output.csv`, `output/dynamic_world_flood_s2_places.mcf`, retained `source_files`, resource limits, and cron schedule `0 8 2 * *`).
- `dynamic_world_flood_output.tmcf`: Static Template MCF mapping `output/dynamic_world_flood_output.csv` directly to `Area_FloodEvent` (`SquareKilometer`, `measurementMethod: dcs:DataCommonsAggregate`).
- `download_script.py`: Automated `absl` downloader querying Google Earth Engine directly, building consolidated S2 Level-13 SVObs CSVs (`output/dynamic_world_flood_output.csv`), and writing `output/dynamic_world_flood_s2_places.mcf`.
- `download_script_test.py`: Unit tests (auto-discovered via `scripts/floods/__init__.py`).
- `validation_config.json`: Import-specific validation rules (`check_deleted_entity_count`, `check_golden_s2_places`, `check_max_date_consistent`, month-level `check_flood_data_freshness`), merged with the global defaults (`check_deleted_records_percent` at `0.1%`, `check_empty_import`, `check_missing_refs_count`, `check_lint_error_count`).
- `golden_data/golden_s2_places.mcf`: Concise sample of 50 emitted `S2CellLevel13` place nodes verified by `GOLDENS_CHECK`.
- `test_data/`: Hermetic sample raster input (`sample_raster_2026_10.csv`) and expected consolidated outputs (`expected_output.csv`, `expected_places.mcf`).
- `requirements.txt`: Python dependencies for Earth Engine, GCS, and raster/S2 processing.

---

## Manual Execution & Testing

Run from the repository root (`data/`):

```bash
# 1. Run unit tests (auto-discovered via scripts/floods/__init__.py)
./run_tests.sh -p scripts/floods/dynamicworld_floods
# Or verify scripts/floods/ auto-discovery:
./run_tests.sh -p scripts/floods

# 2. Download/refresh YTD globally (reusing cached monthly raster CSVs where available)
python3 scripts/floods/dynamicworld_floods/download_script.py

# 3. Custom regional / single-month test run
python3 scripts/floods/dynamicworld_floods/download_script.py \
  --start_date=2026-10-01 \
  --end_date=2026-11-01 \
  --bounds=24.72,83.83,26.06,88.26
```
