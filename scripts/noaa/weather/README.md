# NOAA Observed Historical Weather Imports (`scripts/noaa/weather/`)

This directory consolidates shared utilities and three independent automated
imports derived from public-domain NOAA NCEI land-based weather archives:

| Sub-import | Import Name | Upstream Source | Variables Covered | Schedule (UTC) |
| :--- | :--- | :--- | :--- | :--- |
| [`historical/`](historical/) | `NOAA_GHCN_Historical_Weather` | GHCN-Daily (`noaa-ghcn-pds` S3 / NCEI) | Temperature, Rainfall/Precipitation, Snowfall, SnowDepth, WindSpeed, legacy RelativeHumidity (through 2024-12) | `0 4 * * 1` |
| [`ssodv2/`](ssodv2/) | `NOAA_SSODv2_Historical_Weather` | SSODv2 (`synoptic-summary-of-the-day`) — official daily GSOD successor (00–24 UTC) | Temperature, Rainfall/Precipitation, SnowDepth, WindSpeed, BarometricPressure (sea-level), Visibility | `0 5 * * 1` |
| [`lcdv2/`](lcdv2/) | `NOAA_LCDv2_Historical_Weather` | LCDv2 (`local-climatological-data`) — global hourly + daily `SOD` from GHCNh + GHCNd | Temperature, Rainfall/Precipitation, Snowfall, SnowDepth, WindSpeed, RelativeHumidity, BarometricPressure (sea-level), Visibility | `0 6 * * 1` |

Each import writes its own provenance node and `measurementMethod`
(`dcAggregate/NOAA_GHCN_Daily`, `dcAggregate/NOAA_SSODv2`,
`dcAggregate/NOAA_LCDv2`) so downstream consumers can distinguish daily
national-met-service summaries, synchronous synoptic-day summaries, and
hourly-derived airport/WMO climatological summaries cleanly.

## Shared Modules

| File | Responsibility |
| :--- | :--- |
| `download_common.py` | Retry-bounded `requests.Session`, atomic download with `HEAD` URL/ETag/Last-Modified reuse, gzip/tar.gz/soft-404 integrity validation, NCEI S3 `ListObjectsV2` latest-build discovery, and stale archive cleanup. |
| `export_places.py` | Exports subnational Data Commons `Place` centroids from BigQuery Spanner prod copy (`datcom-store.spanner_dc_graph_prod_DEFAULT` `Node`/`Edge`) to Parquet. |
| `spatial_index.py` | Fixed-width station catalog parser (`ghcnd-stations.txt` / `lcdv2-station-list.txt`), station frame merger, and 50 km ECEF spherical chord `cKDTree` station-to-place builder. |
| `weather_aggregator.py` | Bounded-disk `.tar.gz` CSV batch streaming, 16-bucket DuckDB `station_daily -> place_daily -> P1M/P1Y` aggregation, deterministic place-hashed multi-part long-form CSV sharding, and atomic `counters.json` writer. |
| `backfill_common.py` | Operator driver to generate `1900–2023` resolved `.mcf.gz` historic shards outside scheduled Cloud Batch runs. |

## Prerequisites & Tests

Refresh the shared place centroids Parquet (one-time / annually):

```bash
python3 scripts/noaa/weather/export_places.py \
  --project_id=datcom-store \
  --output_path=gs://unresolved_mcf/noaa/weather/places_centroids.parquet
```

Run all unit tests and linters across the shared library and all sub-imports:

```bash
./run_tests.sh -p scripts/noaa/weather
ruff check scripts/noaa/weather
yapf -r --diff -p --style=google scripts/noaa/weather
python3 tools/lint/absl_flags_lint.py scripts/noaa/weather
python3 tools/lint/provenance_mcf_lint.py scripts/noaa/weather
```
