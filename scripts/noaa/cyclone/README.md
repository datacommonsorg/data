# NOAA IBTrACS Cyclone Imports (`CycloneNOAA_Entities`, `CycloneNOAA_Stats`, `CycloneNOAA_Paths`)

## Overview

This directory contains the import pipelines for the NOAA National Centers for Environmental Information (NCEI) **International Best Track Archive for Climate Stewardship (IBTrACS v04r01)** dataset:

1. **`CycloneNOAA_Entities`** (`ibtracs_entity_csv2mcf.py`):
   - Downloads `ibtracs.ALL.list.v04r01.csv` from NOAA NCEI.
   - Generates `CycloneEvent` entity MCF nodes (`dcid:cyclone/ibtracs_<SID>`) with `name`, `startDate`, `endDate`, `maxWindSpeed`, `minPressure`, `maxClassification`, `affectedPlace`, and `location` (`LatLong` and `oceanicBasin/<Basin>`).
2. **`CycloneNOAA_Stats`** (`ibtracs_stats_csv2mcf.py`):
   - Downloads `ibtracs.ALL.list.v04r01.csv` from NOAA NCEI.
   - Generates per-track-point `StatVarObservation` MCF nodes (`Location_CycloneEvent`, `WindSpeed_CycloneEvent`, `BarometricPressure_CycloneEvent`, `DistanceToLand_CycloneEvent`, `Classification_CycloneEvent`) for each `cyclone/ibtracs_<SID>`.
   - Generates yearly (`P1Y`) and monthly (`P1M`) aggregated cyclone counts (`Count_CycloneEvent` and `Count_CycloneEvent_<Type>`) by affected place (`Country`, `AdministrativeArea1`, `AdministrativeArea2`).
3. **`CycloneNOAA_Paths`** (`ibtracs_cyclone_path.py` + `cyclone_path.tmcf`):
   - Downloads and extracts `IBTrACS.ALL.list.v04r01.lines.zip` from NOAA NCEI.
   - Combines per-storm `LineString` track segments into a `MultiLineString` `geoJsonCoordinates` property on each `cyclone/ibtracs_<SID>` node.

## Prerequisites & Validation

- Install `requirements.txt` (`geopandas`).
- Reverse geocoding reads `gs://unresolved_mcf/cyclone/ibtracs_latlon2place_cache_new.csv` by default (`--*_cache_only=true` runs offline without DC API calls; `CycloneNOAA_Stats` runs with `--stats_update_cache=false` in `manifest.json`).
- Validation rules are defined in `validation_config_entities.json` (`CycloneNOAA_Entities`), `validation_config_paths.json` (`CycloneNOAA_Paths`), and `validation_config_stats.json` (`CycloneNOAA_Stats`), merged with the global default validation rules (`tools/import_validation/validation_config.json`, including `DELETED_RECORDS_PERCENT` at `0.1%`).

## Running Tests and Lint

```bash
./run_tests.sh -p scripts/noaa/cyclone
./run_tests.sh -l
```

## Running Locally

Run from `scripts/noaa/cyclone/` (matching executor `cwd` and default paths):

```bash
# 0. Download source files via util/download_util_script.py
python3 ../../../util/download_util_script.py \
  --download_url=https://www.ncei.noaa.gov/data/international-best-track-archive-for-climate-stewardship-ibtracs/v04r01/access/csv/ibtracs.ALL.list.v04r01.csv \
  --output_folder=gcs_output/source_files
python3 ../../../util/download_util_script.py \
  --download_url=https://www.ncei.noaa.gov/data/international-best-track-archive-for-climate-stewardship-ibtracs/v04r01/access/shapefile/IBTrACS.ALL.list.v04r01.lines.zip \
  --output_folder=gcs_output/source_files/ibtracs_all_v04r01_lines \
  --unzip=True

# 1. Generate entity MCF
python3 ibtracs_entity_csv2mcf.py \
  --entity_input_file=gcs_output/source_files/ibtracs.ALL.list.v04r01.csv \
  --entity_output_path=gcs_output/output

# 2. Generate stats MCF
python3 ibtracs_stats_csv2mcf.py \
  --stats_input_file=gcs_output/source_files/ibtracs.ALL.list.v04r01.csv \
  --stats_output_dir=gcs_output/output \
  --stats_update_cache=false

# 3. Generate cyclone path CSV
python3 ibtracs_cyclone_path.py \
  --cyclone_path_input_shapefile=gcs_output/source_files/ibtracs_all_v04r01_lines/IBTrACS.ALL.list.v04r01.lines.shp \
  --cyclone_path_output_path=gcs_output/output/cyclone_path.csv
```

## Refresh SOP & Troubleshooting

### Background & Schedule

- This import replaces the legacy internal Borg feed processor (which stopped advancing `latest_version.txt` after the 2023 auto-refresh runs and a 2025-10-13 manual stats refresh) with direct NOAA NCEI HTTP ingestion under Cloud Batch.
- Runs twice weekly on Monday and Friday (`0 5 * * 1,5` UTC for `CycloneNOAA_Entities`, `0 6 * * 1,5` for `CycloneNOAA_Stats`, `0 7 * * 1,5` for `CycloneNOAA_Paths`).

### One-Time Cache Prerequisite

Ensure the reverse-geocoding cache exists at `gs://unresolved_mcf/cyclone/ibtracs_latlon2place_cache_new.csv` before the first Cloud Batch run so cold-start DC Coordinate Resolution API calls stay minimal (`CycloneNOAA_Entities` updates cache misses with `--entity_update_cache=true`, while `CycloneNOAA_Stats` keeps `--stats_update_cache=false` to avoid concurrent write races).

### Dev Run & Differ Verification

Stage the prior production MCF baselines under `gs://datcom-import-test/scripts/noaa/cyclone/<ImportName>/<baseline_version>/input0/genmcf/*.mcf` with `latest_version.txt` pointing to `<baseline_version>`, then trigger each import from repo root:

```bash
for imp in CycloneNOAA_Entities CycloneNOAA_Stats CycloneNOAA_Paths; do
  ./import-automation/executor/run_import.sh \
    -p datcom-infosys-dev \
    -b datcom-import-test \
    -d dc-test-executor-$USER \
    -i "$imp" \
    -batch scripts/noaa/cyclone/manifest.json
done
```

Inspect each run's `input0/validation/differ_summary.json` and `validation_output.csv` in GCS (verify no unexpected StatVar regressions and confirm any deleted cyclone `SID`s are upstream IBTrACS genesis `SID` re-indexing rather than script truncation).

### Failure Triage

1. **Download failures (`download_util_script.py`)**: Verify NOAA NCEI v04r01 CSV/shapefile zip availability (`provenance_url` in `manifest.json`) and re-run once transient HTTP errors clear.
2. **Coordinate resolution / cache errors**: Check `gs://unresolved_mcf/cyclone/ibtracs_latlon2place_cache_new.csv` access and DC API quota/connectivity; run locally with `--entity_cache_only=true` / `--stats_cache_only=true` to isolate cache vs. API issues.
3. **`genmcf` heap OOM (`CycloneNOAA_Stats`)**: The ~3.2M-node `ibtracs_stats.mcf` (~1 GiB) exceeds 24 GiB JVM heap (`-XX:MaxRAMPercentage=75.0` on 32 GiB VMs); keep `CycloneNOAA_Stats` `resource_limits.memory >= 128` (`n2-highmem-16`).
4. **Validation failures & manual carry-forward / approval**:
   - `check_deleted_entity_count` (`DELETED_ENTITY_COUNT > 0`) on `CycloneNOAA_Entities` or `CycloneNOAA_Paths`, or `check_deleted_records_percent` (`DELETED_RECORDS_PERCENT > 0.1%`) on `CycloneNOAA_Stats`:
     1. Inspect `input0/validation/differ_summary.json`, `differ_summary.csv`, and `nodes-deleted.mcf` against the downloaded `source_files/ibtracs.ALL.list.v04r01.csv` (and shapefile for `Paths`).
     2. Confirm whether deletions are genuine upstream IBTrACS best-track reanalysis (e.g., provisional-to-main track promotions, genesis `SID` re-indexing, or spur removal) rather than a truncated download, mapping bug, or cache/API regression.
     3. **If caused by a regression or transient upstream truncation**: do not promote the run; fix the issue or wait for the next NOAA release and re-trigger the batch job.
     4. **If confirmed as legitimate upstream reanalysis (or a one-time catch-up refresh)**: keep the permanent thresholds strict (`threshold: 0` for `DELETED_ENTITY_COUNT`, default `0.1%` for `DELETED_RECORDS_PERCENT`). If any dropped entities must be retained instead of deleted, carry them forward manually into the candidate MCF from the prior version's `input0/genmcf/*.mcf` before promoting. Otherwise, record the source-file verification in the tracking issue, manually approve the validated version (re-run validation with `ignore_validation_status: true` in `import_config` for that single version, or advance `latest_version.txt` after sign-off), and resume normal scheduled runs.
   - `check_golden_cyclone_entities` / `check_golden_cyclone_paths` (`GOLDENS_CHECK`): Verify that the sample historical storms in `golden_data/golden_entities.mcf` and `golden_data/golden_paths.mcf` were not dropped or renamed; update the golden fixture only after confirming an upstream IBTrACS correction or schema change.
   - `check_active_statvars_freshness` / `check_numeric_statvars_non_negative`: Check `summary_report.csv` for upstream missing/corrupt wind, pressure, or date columns.
