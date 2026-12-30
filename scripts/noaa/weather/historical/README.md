# NOAA GHCN-Daily Historical Observed Weather (`NOAA_GHCN_Historical_Weather`)

Automated Cloud Batch import of monthly (`P1M`) and annual (`P1Y`) subnational
weather observations aggregated directly from NOAA NCEI Global Historical
Climatology Network Daily
([GHCN-Daily](https://www.ncei.noaa.gov/products/land-based-station/global-historical-climatology-network-daily))
public archives.

Shared download, BigQuery place centroid export, 50 km ECEF spatial indexing,
DuckDB aggregation/sharding, and historic backfill utilities live in the parent
directory [`scripts/noaa/weather/`](../). Sibling imports covering
`BarometricPressure`, `Visibility`, and active `RelativeHumidity` live in
[`../ssodv2/`](../ssodv2/) and [`../lcdv2/`](../lcdv2/).

- **Import Name:** `NOAA_GHCN_Historical_Weather`
- **Schedule:** Weekly on Monday at 04:00 UTC (`0 4 * * 1`)
- **Primary Source:** AWS Open Data `https://noaa-ghcn-pds.s3.amazonaws.com/`
- **Fallback Mirror:** NOAA NCEI HTTPS `https://www.ncei.noaa.gov/pub/data/ghcn/daily/`
- **Citation:** Menne, M.J., I. Durre, B. Korzeniewski, S. McNeill, K. Thomas, X. Yin, S. Anthony, R. Ray, R.S. Vose, B.E. Gleason, and T.G. Houston, 2012: Global Historical Climatology Network - Daily (GHCN-Daily), Version 3. NOAA National Climatic Data Center. https://doi.org/10.7289/V5D21VHZ.

## GHCN-Daily Element & StatVar Mapping

All values with non-empty `Q_FLAG` or `-9999` sentinels are dropped before unit
conversion and physical bounds filtering.

| GHCN Element | Raw Unit & Scale | Output Unit | Bounds | StatVars Emitted (`P1M` / `P1Y`) |
| :--- | :--- | :--- | :--- | :--- |
| `TMIN`, `TMAX`, `TAVG` | Tenths of °C (`÷ 10`) | `Celsius` | `[-100, 70]` | `Min_Temperature`, `Max_Temperature`, `Mean_Temperature` (`P1M`, `P1Y`) |
| `PRCP` | Tenths of mm (`÷ 10`) | `MillimeterPerDay` / `Millimeter` | `[0, 2000]` | `Min_Rainfall`, `Max_Rainfall` (`Millimeter`, `P1M`), `Mean_Rainfall` (`MillimeterPerDay`, `P1M`), `Sum_Precipitation` (`Millimeter`, `P1M`, `P1Y`) |
| `SNOW` | `mm` (`× 1`) | `MillimeterPerDay` / `Millimeter` | `[0, 3000]` | `Min_Snowfall`, `Max_Snowfall` (`Millimeter`, `P1M`), `Mean_Snowfall` (`MillimeterPerDay`, `P1M`), `Sum_Snowfall` (`Millimeter`, `P1M`, `P1Y`) |
| `SNWD` | `mm` (`× 1`) | `Millimeter` | `[0, 15000]` | `Min_SnowDepth`, `Max_SnowDepth`, `Mean_SnowDepth` (`P1M`); `Max_SnowDepth`, `Mean_SnowDepth` (`P1Y`) |
| `AWND` | Tenths of m/s (`÷ 10`) | `MetersPerSecond` | `[0, 120]` | `Min_WindSpeed`, `Max_WindSpeed`, `Mean_WindSpeed` (`P1M`); `Mean_WindSpeed` (`P1Y`) |
| `RHMN`, `RHMX`, `RHAV` | `%` (`× 1`) | `Percent` | `[0, 100]` | `Min_Humidity_RelativeHumidity`, `Max_Humidity_RelativeHumidity`, `Mean_Humidity_RelativeHumidity` (`P1M`, through `2024-12`) |

> **Note on Relative Humidity (`RHMN`, `RHMX`, `RHAV`):** Upstream GHCN-Daily
> station reports for relative humidity end in `2024-12`. Current global
> relative humidity is provided by [`NOAA_LCDv2_Historical_Weather`](../lcdv2/).

## Commands

```bash
# Tests & linters (from repo root)
./run_tests.sh -p scripts/noaa/weather/historical
python3 tools/lint/provenance_mcf_lint.py scripts/noaa/weather/historical

# Historic backfill (1900–2023)
python3 scripts/noaa/weather/historical/backfill_historic.py \
  --work_dir=/tmp/ghcn_historic_backfill \
  --places_file=gs://unresolved_mcf/noaa/weather/places_centroids.parquet \
  --import_tool_jar=/path/to/import-tool.jar

# Dev Cloud Batch run
./import-automation/executor/run_import.sh \
  -d dc-test-executor-$USER \
  -p datcom-infosys-dev \
  -b datcom-import-test \
  -batch scripts/noaa/weather/historical/manifest.json
```
