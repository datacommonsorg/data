# NOAA LCDv2 Historical Observed Weather (`NOAA_LCDv2_Historical_Weather`)

Automated Cloud Batch import of monthly (`P1M`) and annual (`P1Y`) subnational
weather observations aggregated from NOAA NCEI Local Climatological Data v2
([LCDv2](https://www.ncei.noaa.gov/products/land-based-station/local-climatological-data)),
combining global hourly observations and daily Summary-of-Day (`SOD`) reports in
SI metric units derived from GHCNh and GHCNd.

Shared utilities live in [`scripts/noaa/weather/`](../).

- **Import Name:** `NOAA_LCDv2_Historical_Weather`
- **Schedule:** Weekly on Monday at 06:00 UTC (`0 6 * * 1`)
- **Upstream Source:** `https://www.ncei.noaa.gov/oa/local-climatological-data/` (latest `_cYYYYMMDD` yearly tarballs discovered dynamically via S3 `ListObjectsV2`, ~3.1–3.9 GB/year compressed)
- **Documentation:** `https://www.ncei.noaa.gov/oa/local-climatological-data/v2/doc/lcdv2_DOCUMENTATION.pdf`

## Processing & Data Quality Rules

- **Bounded Streaming Extraction:** Each yearly `.tar.gz` is streamed via `gzip -dc` in batches of `500` CSV files into temporary storage so peak scratch disk remains well under 1 GB.
- **Strict Quality Filtering:** Suspect/erroneous values (`s`, `*` suffixes) and non-numeric strings are rejected; trace `'T'` values on daily precipitation/snowfall/snow depth map to `0.0`; `SOM` (monthly summary) rows are excluded.
- **Physical Bounds:** Temperature `[-100, 70]` °C, Relative Humidity `[0, 100]` %, Sea-Level Pressure `[850, 1100]` hPa (= `Millibar`), Visibility `[0, 200]` km, Wind Speed `[0, 120]` m/s, Daily Precipitation `[0, 2000]` mm, Daily Snowfall `[0, 3000]` mm, Daily Snow Depth `[0, 15000]` mm.
- **No Double Counting:** Precipitation, snowfall, and snow depth use `SOD` rows only (never summing overlapping hourly/synoptic rows). Barometric pressure uses sea-level pressure only to avoid mixing elevation datums.
- **Inline Station Precedence:** Coordinates extracted directly from station CSVs take precedence over the static `lcdv2-station-list.txt` catalog so newly added stations are included.

## Element & StatVar Mapping

Emits all 26 weather StatVars in `weather_aggregator.METRIC_SPECS` under
`measurementMethod: dcid:dcAggregate/NOAA_LCDv2`:

- `Min/Max/Mean_Temperature` (`Celsius`, `P1M`, `P1Y`)
- `Min/Max_Rainfall` (`Millimeter`, `P1M`), `Mean_Rainfall` (`MillimeterPerDay`, `P1M`), `Sum_Precipitation` (`Millimeter`, `P1M`, `P1Y`)
- `Min/Max_Snowfall` (`Millimeter`, `P1M`), `Mean_Snowfall` (`MillimeterPerDay`, `P1M`), `Sum_Snowfall` (`Millimeter`, `P1M`, `P1Y`)
- `Min/Max/Mean_SnowDepth` (`Millimeter`, `P1M`; `Max/Mean` `P1Y`)
- `Min/Max/Mean_WindSpeed` (`MetersPerSecond`, `P1M`; `Mean` `P1Y`)
- `Min/Max/Mean_Humidity_RelativeHumidity` (`Percent`, `P1M`)
- `Min/Max/Mean_BarometricPressure` (`Millibar`, `P1M`)
- `Min/Max/Mean_Visibility` (`Kilometer`, `P1M`)

## Commands

```bash
# Tests & linters (from repo root)
./run_tests.sh -p scripts/noaa/weather/lcdv2
python3 tools/lint/provenance_mcf_lint.py scripts/noaa/weather/lcdv2

# Historic backfill (1900–2023)
python3 scripts/noaa/weather/lcdv2/backfill_historic.py \
  --work_dir=/tmp/lcdv2_historic_backfill \
  --places_file=gs://unresolved_mcf/noaa/weather/places_centroids.parquet \
  --import_tool_jar=/path/to/import-tool.jar
```
