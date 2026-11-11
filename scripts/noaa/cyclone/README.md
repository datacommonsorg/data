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

## Running Tests

```bash
./run_tests.sh -p scripts/noaa/cyclone
```

## Running Locally

```bash
# 1. Generate entity MCF
python3 scripts/noaa/cyclone/ibtracs_entity_csv2mcf.py \
  --entity_input_file=gcs_output/source_files/ibtracs.ALL.list.v04r01.csv \
  --entity_output_path=gcs_output/output

# 2. Generate stats MCF
python3 scripts/noaa/cyclone/ibtracs_stats_csv2mcf.py \
  --stats_input_file=gcs_output/source_files/ibtracs.ALL.list.v04r01.csv \
  --stats_output_dir=gcs_output/output

# 3. Generate cyclone path CSV
python3 scripts/noaa/cyclone/ibtracs_cyclone_path.py \
  --cyclone_path_input_shapefile=gcs_output/source_files/ibtracs_all_v04r01_lines/IBTrACS.ALL.list.v04r01.lines.shp \
  --cyclone_path_output_path=gcs_output/output/cyclone_path.csv
```
