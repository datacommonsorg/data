# NOAA GHCN-Daily Historical Observed Weather (`NOAA_GHCN_Historical_Weather`)

Automated Cloud Batch import of monthly (`P1M`) and annual (`P1Y`) subnational weather observations aggregated directly from NOAA NCEI Global Historical Climatology Network Daily ([GHCN-Daily](https://www.ncei.noaa.gov/products/land-based-station/global-historical-climatology-network-daily)) public archives.

This import replaces the legacy internal observed historical weather pipeline (`NOAA_EPA_Observed_Historical_Weather`) with a decoupled, 100% public-domain pipeline under 17 U.S.C. § 105.

- **Import Name:** `NOAA_GHCN_Historical_Weather`
- **Schedule:** Weekly on Monday at 04:00 UTC (`0 4 * * 1`)
- **Primary Source:** AWS Open Data `https://noaa-ghcn-pds.s3.amazonaws.com/` (`csv.gz/by_year/{YYYY}.csv.gz`, `ghcnd-stations.txt`, `ghcnd-version.txt`)
- **Fallback Mirror:** NOAA NCEI HTTPS `https://www.ncei.noaa.gov/pub/data/ghcn/daily/`
- **Citation:** Menne, M.J., I. Durre, B. Korzeniewski, S. McNeill, K. Thomas, X. Yin, S. Anthony, R. Ray, R.S. Vose, B.E. Gleason, and T.G. Houston, 2012: Global Historical Climatology Network - Daily (GHCN-Daily), Version 3. NOAA National Climatic Data Center. https://doi.org/10.7289/V5D21VHZ.

---

## GHCN-Daily Element & StatVar Mapping

All values with non-empty `Q_FLAG` or `-9999` sentinels are dropped before unit conversion and physical bounds filtering.

| GHCN Element | Raw Unit & Scale | Output Unit | Bounds | StatVars Emitted (`P1M` / `P1Y`) |
| :--- | :--- | :--- | :--- | :--- |
| `TMIN`, `TMAX`, `TAVG` | Tenths of °C (`÷ 10`) | `Celsius` | `[-100, 70]` | `Min_Temperature`, `Max_Temperature`, `Mean_Temperature` (`P1M`, `P1Y`) |
| `PRCP` | Tenths of mm (`÷ 10`) | `MillimeterPerDay` / `Millimeter` | `[0, 2000]` | `Min_Rainfall`, `Max_Rainfall` (`Millimeter`, `P1M`), `Mean_Rainfall` (`MillimeterPerDay`, `P1M`), `Sum_Precipitation` (`Millimeter`, `P1M`, `P1Y`) |
| `SNOW` | `mm` (`× 1`) | `MillimeterPerDay` / `Millimeter` | `[0, 3000]` | `Min_Snowfall`, `Max_Snowfall` (`Millimeter`, `P1M`), `Mean_Snowfall` (`MillimeterPerDay`, `P1M`), `Sum_Snowfall` (`Millimeter`, `P1M`, `P1Y`) |
| `SNWD` | `mm` (`× 1`) | `Millimeter` | `[0, 15000]` | `Min_SnowDepth`, `Max_SnowDepth`, `Mean_SnowDepth` (`P1M`); `Max_SnowDepth`, `Mean_SnowDepth` (`P1Y`) |
| `AWND` | Tenths of m/s (`÷ 10`) | `MetersPerSecond` | `[0, 120]` | `Min_WindSpeed`, `Max_WindSpeed`, `Mean_WindSpeed` (`P1M`); `Mean_WindSpeed` (`P1Y`) |
| `RHMN`, `RHMX`, `RHAV` | `%` (`× 1`) | `Percent` | `[0, 100]` | `Min_Humidity_RelativeHumidity`, `Max_Humidity_RelativeHumidity`, `Mean_Humidity_RelativeHumidity` (`P1M`, through `2024-12`) |

> **Note on Relative Humidity (`RHMN`, `RHMX`, `RHAV`):** Upstream GHCN-Daily station reports for relative humidity end in `2024-12`. Freshness rules in `validation_config.json` therefore scope recent-date checks to the active meteorological variables (`Temperature`, `Rainfall`/`Precipitation`, `Snowfall`, `SnowDepth`).

### Excluded GHCN-Daily Elements

- **Multi-day accumulations (`MDPR`, `MDSF`, `MDTN`, `MDTX`, `DAPR`, `DASF`, `DATN`, `DATX`, `DWPR`):** Multi-day totals/counts cannot be assigned to a single calendar day or cleanly summed without distorting daily rates and monthly totals.
- **Weather-type & binary flags (`WT*`, `WV*`):** Categorical weather occurrence flags rather than continuous place-level physical measurements.
- **Niche/sparse elements (`SN*`/`SX*` soil temperature, `EVAP`, `MNPN`/`MXPN`, `THIC`, `WESD`/`WESF` water equivalent, `WSF*`/`WDF*` directional gusts, `TOBS`, `PSUN`/`TSUN`):** Excluded to keep schema focused on standard surface weather observations.

---

## Spatial & Temporal Aggregation Math

1. **50 km ECEF Spherical Chord Join (`spatial_index.py`):**
   - Station coordinates from `ghcnd-stations.txt` and Data Commons subnational `Place` centroids (`City`, `County`, `CensusZipCodeTabulationArea`, `CensusCountyDivision`, `IPCCPlace_50`, `AdministrativeArea2`, `AdministrativeArea3`, `EurostatNUTS2`, `EurostatNUTS3`) are projected onto a 3D sphere (`R = 6371.01 km`).
   - All `(station_id, place_dcid)` pairs with chord distance `< 2 * R * sin(50 / (2 * R))` are indexed via `scipy.spatial.cKDTree`.
2. **Daily Station Normalization (`process.py`):**
   - If `TAVG` is missing for a station-day and both `TMAX` and `TMIN` are valid (`TMAX >= TMIN`), daily mean temperature is `(TMAX + TMIN) / 2.0`.
   - When `RHAV` is missing and valid `RHMN`/`RHMX` exist (`RHMX >= RHMN`), daily mean humidity is `(RHMN + RHMX) / 2.0`.
3. **Monthly (`P1M`) Aggregation:**
   - **Rates & Extremes (`Temperature`, `Mean/Min/Max_Rainfall`, `Mean/Min/Max_Snowfall`, `SnowDepth`, `WindSpeed`, `RelativeHumidity`):** Aggregated (`MIN`, `MAX`, `AVG`) across all reporting station-days within 50 km in the month. `Mean_Rainfall` and `Mean_Snowfall` use daily rate unit `MillimeterPerDay`.
   - **Cumulative Totals (`Sum_Precipitation`, `Sum_Snowfall`):** First averages station values per `(place_dcid, obs_date)` to avoid multi-station double-counting, then sums across days in the month only when `reporting_days >= days_in_month - 3` (`--max_missing_days_per_month=3`).
4. **Annual (`P1Y`) Aggregation:**
   - `Sum_Precipitation` and `Sum_Snowfall` sum the 12 monthly `P1M` cumulative totals when all 12 months are complete.
   - `Min/Max/Mean_Temperature`, `Max/Mean_SnowDepth`, and `Mean_WindSpeed` aggregate across the full year only when all 12 calendar months have valid observations.
5. **Long-Form Multi-Part CSV Output (`process.py` & `historical_weather.tmcf`):**
   - Non-null observations are unpivoted in DuckDB into 6-column long-form CSVs (`dcid,date,observation_period,variable_measured,unit,value`) with zero empty `value` cells, mapped via a single `E:Weather->E0` template node in `historical_weather.tmcf`.
   - Output is deterministically place-hashed across `8` shards × `4` sub-parts (`32` files: `output/weather_shard_<0..7>_part_<0..3>.csv`), enabling 4-thread parallel `genmcf` resolution per `import_inputs` entry.

---

## Architecture, Files & Historic Split

| File | Purpose |
| :--- | :--- |
| `download.py` | Atomic, retry-bounded downloader with AWS S3 primary, NCEI HTTPS mirror fallback, `HEAD` `ETag`/`Last-Modified` conditional reuse, gzip integrity checks, HTML soft-404 rejection, and stale archive cleanup. |
| `export_places.py` | Exports target subnational `Place` centroids from the BigQuery Spanner prod copy (`datcom-store.spanner_dc_graph_prod_DEFAULT` `Node`/`Edge`) to `places_centroids.parquet`. |
| `spatial_index.py` | Builds the deterministic 50 km `cKDTree` station-to-place lookup table. |
| `process.py` | Year-by-year DuckDB aggregator unpivoting non-null observations into 32 deterministic place-hashed long-form CSV files (`output/weather_shard_<i>_part_<j>.csv`) and `output/counters.json`. |
| `backfill_historic.py` | Operator utility to generate `1900–2023` resolved `.mcf.gz` shards for `gs://<bucket>/scripts/noaa/historical_weather/NOAA_GHCN_Historical_Weather/historic/`. |
| `historical_weather.tmcf` | Unified 1-node long-form TMCF mapping all 20 `P1M`/`P1Y` StatVars with `measurementMethod: dcid:dcAggregate/NOAA_GHCN_Daily`. |
| `schema.mcf` | Net-new non-StatVar schema definitions (`Dataset`, `MillimeterPerDay`, `snowDepth`, `NOAA_GHCN_Daily`). |
| `stat_vars.mcf` | Net-new `StatisticalVariable` definitions (`Sum_Precipitation`, `Sum_Snowfall`, `Min/Max/Mean_SnowDepth`, `Min/Max_WindSpeed`). |
| `provenance.mcf` | Provenance node `dcid:dc/base/NOAA_GHCN_Historical_Weather`. |
| `manifest.json` | Cloud Batch configuration (`--start_year=2024`, 8 shards × 4 parts, `16` vCPU / `128 GiB` RAM / `200 GB` disk). |
| `validation_config.json` | Automated validation rules (freshness, physical bounds, and `GOLDENS_CHECK`). |
| `golden_data/golden_summary_report.csv` | Expected StatVar metadata golden set verified against `summary_report.csv`. |

---

## Prerequisites & Local Testing

### 1. Stage `places_centroids.parquet` (One-Time / Annual Refresh)

```bash
python3 export_places.py \
  --project_id=datcom-store \
  --output_path=gs://unresolved_mcf/noaa/historical_weather/places_centroids.parquet
```

### 2. Run Unit Tests & Linters

From the repository root:

```bash
./run_tests.sh -p scripts/noaa/historical_weather
ruff check scripts/noaa/historical_weather
yapf -r --diff -p --style=google scripts/noaa/historical_weather
python3 tools/lint/absl_flags_lint.py scripts/noaa/historical_weather
python3 tools/lint/provenance_mcf_lint.py scripts/noaa/historical_weather
```

### 3. Historic Backfill (`1900–2023`)

Scheduled runs process `2024–present` (`--start_year=2024`, fixed anchor so calendar-year rollovers do not drop `2024`). Stage earlier years (`1900–2023`) once in `historic/`:

```bash
python3 backfill_historic.py \
  --work_dir=/tmp/ghcn_historic_backfill \
  --places_file=gs://unresolved_mcf/noaa/historical_weather/places_centroids.parquet \
  --import_tool_jar=/path/to/import-tool.jar \
  --start_year=1900 \
  --end_year=2023 \
  --num_shards=16 \
  --parts_per_shard=4
```

After review, upload `/tmp/ghcn_historic_backfill/historic/*.mcf.gz` to `gs://<bucket>/scripts/noaa/historical_weather/NOAA_GHCN_Historical_Weather/historic/`.

### 4. Dev Cloud Batch Verification

```bash
./import-automation/executor/run_import.sh \
  -d dc-test-executor-$USER \
  -p datcom-infosys-dev \
  -b datcom-import-test \
  -batch scripts/noaa/historical_weather/manifest.json
```

---

## Schema Registration & Post-Merge Cleanup (`datacommonsorg/schema`)

Before production cutover, ensure the net-new schema nodes from `schema.mcf` and `stat_vars.mcf` are registered in canonical schema (`datacommonsorg/schema`):

1. **`core/dcschema.mcf`:** Add `Node: dcid:MillimeterPerDay` (`typeOf: dcs:UnitOfMeasure`).
2. **`core/climate.mcf`:** Add `Node: dcid:snowDepth` (`typeOf: schema:Property`).
3. **`core/measurement_methods.mcf`:** Add `Node: dcid:NOAA_GHCN_Daily` (`typeOf: dcs:MeasurementMethodEnum`).
4. **`stat_vars/climate_stat_vars.mcf`:** Add `Sum_Precipitation`, `Sum_Snowfall`, `Min_SnowDepth`, `Max_SnowDepth`, `Mean_SnowDepth`, `Min_WindSpeed`, and `Max_WindSpeed` (`Mean_WindSpeed` already exists), and register them in `golden_svg.textproto`.
5. **Post-schema cleanup in `manifest.json`:** Once those schema nodes are live in canonical schema, remove `schema.mcf` and `stat_vars.mcf` from all `import_inputs[*].node_mcf` entries in `manifest.json` (leaving only `"node_mcf": "provenance.mcf"` on `input0`) to avoid re-ingesting canonical schema nodes as instance MCF.

---

## Recommended Follow-Up Imports (Variables Outside GHCN-Daily)

Legacy NOAA GSOD (which supplied global barometric pressure, visibility, and broader relative humidity) was discontinued in 2025. To preserve clean per-source provenance, keep those datasets as separate imports rather than mixing them into `NOAA_GHCN_Historical_Weather`:

1. **`NOAA_GHCNh_Historical_Weather` (Recommended for Global Pressure, Visibility & Humidity):**
   - **Source:** NOAA NCEI GHCN-Hourly (`https://noaa-ghcnh-pds.s3.us-east-1.amazonaws.com/hourly/archive/`).
   - **Coverage:** Global land stations replacing GSOD for `Mean_BarometricPressure`, `Max_BarometricPressure`, `Mean_Visibility`, and broad `Humidity_RelativeHumidity`.
2. **`EPA_AirData_Historical_Weather` (Recommended for US EPA Meteorological Stations):**
   - **Source:** US EPA AirData (`https://aqs.epa.gov/aqsweb/airdata/download_files.html` — `daily_PRESS_{YYYY}.zip`, `daily_RH_DP_{YYYY}.zip`, `daily_TEMP_{YYYY}.zip`, `daily_WIND_{YYYY}.zip`).
   - **Coverage:** US counties, cities, and ZCTAs for `BarometricPressure`, `Humidity_RelativeHumidity`, `Temperature`, and `WindSpeed`.
