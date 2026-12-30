# NOAA SSODv2 Historical Observed Weather (`NOAA_SSODv2_Historical_Weather`)

Automated Cloud Batch import of monthly (`P1M`) and annual (`P1Y`) subnational
weather observations aggregated from NOAA NCEI Synoptic Summary of the Day v2
([SSODv2](https://www.ncei.noaa.gov/oa/synoptic-summary-of-the-day/index.html)),
the official daily successor to discontinued GSOD (synchronous `00–24 UTC` day
derived from GHCNh).

Shared utilities live in [`scripts/noaa/weather/`](../).

- **Import Name:** `NOAA_SSODv2_Historical_Weather`
- **Schedule:** Weekly on Monday at 05:00 UTC (`0 5 * * 1`)
- **Upstream Source:** `https://www.ncei.noaa.gov/oa/synoptic-summary-of-the-day/` (latest `_cYYYYMMDD` yearly tarballs discovered dynamically via S3 `ListObjectsV2`)
- **Documentation:** `https://www.ncei.noaa.gov/oa/synoptic-summary-of-the-day/v2/doc/ssodv2_DOCUMENTATION.pdf`

## Element & StatVar Mapping

All `-9999.9` sentinels and non-numeric values are dropped before physical
bounds filtering. Only `mean_sea_level_pressure` (hPa = `Millibar`) is used for
`BarometricPressure` so high-elevation stations do not mix station pressure and
sea-level pressure datums.

| SSODv2 Column | Raw Unit | Output Unit | Bounds | StatVars Emitted (`P1M` / `P1Y`) |
| :--- | :--- | :--- | :--- | :--- |
| `min_temperature`, `max_temperature`, `mean_temperature` | °C | `Celsius` | `[-100, 70]` | `Min/Max/Mean_Temperature` (`P1M`, `P1Y`) |
| `total_precipitation` | `mm` | `MillimeterPerDay` / `Millimeter` | `[0, 2000]` | `Min/Max_Rainfall` (`Millimeter`, `P1M`), `Mean_Rainfall` (`MillimeterPerDay`, `P1M`), `Sum_Precipitation` (`Millimeter`, `P1M`, `P1Y`) |
| `snow_depth` | `mm` | `Millimeter` | `[0, 15000]` | `Min/Max/Mean_SnowDepth` (`P1M`); `Max/Mean_SnowDepth` (`P1Y`) |
| `mean_wind_speed`, `max_wind_speed` | `m/s` | `MetersPerSecond` | `[0, 120]` | `Min/Max/Mean_WindSpeed` (`P1M`); `Mean_WindSpeed` (`P1Y`) |
| `mean_sea_level_pressure` | `hPa` | `Millibar` | `[850, 1100]` | `Min/Max/Mean_BarometricPressure` (`P1M`) |
| `mean_visibility` | `km` | `Kilometer` | `[0, 200]` | `Min/Max/Mean_Visibility` (`P1M`) |

SSODv2 does not include snowfall or direct relative humidity columns; use
[`historical/`](../historical/) for authoritative national-met-service
snowfall/temperature/precipitation and [`lcdv2/`](../lcdv2/) for direct global
relative humidity.

## Commands

```bash
# Tests & linters (from repo root)
./run_tests.sh -p scripts/noaa/weather/ssodv2
python3 tools/lint/provenance_mcf_lint.py scripts/noaa/weather/ssodv2

# Historic backfill (1900–2023)
python3 scripts/noaa/weather/ssodv2/backfill_historic.py \
  --work_dir=/tmp/ssodv2_historic_backfill \
  --places_file=gs://unresolved_mcf/noaa/weather/places_centroids.parquet \
  --import_tool_jar=/path/to/import-tool.jar
```
