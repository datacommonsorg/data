# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Aggregates NOAA LCDv2 hourly and daily (SOD) archives into sharded place CSVs."""

from datetime import datetime
from datetime import timezone
import os
import sys
import tempfile

from absl import app
from absl import flags
from absl import logging
import duckdb
import pandas as pd

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather import spatial_index
from scripts.noaa.weather import weather_aggregator
from util import log_util

CSV_COLUMNS = weather_aggregator.CSV_COLUMNS
METRIC_SPECS = weather_aggregator.METRIC_SPECS

_DEFAULT_BATCH_SIZE = 500
_NUM_RE = r'^-?[0-9]+(\.[0-9]+)?$'

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        'input_dir',
        os.path.join(_MODULE_DIR, 'input_files'),
        'Directory containing lcdv2-station-list.txt and lcd_YYYY.tar.gz archives.',
    )
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_MODULE_DIR, 'output'),
        'Directory where sharded weather_shard_*.csv files are written.',
    )
    flags.DEFINE_string(
        'places_file',
        spatial_index.DEFAULT_PLACES_FILE,
        'Path to place centroids Parquet or CSV (local or gs://).',
    )
    flags.DEFINE_integer(
        'start_year',
        2024,
        'First calendar year (inclusive) to process.',
    )
    flags.DEFINE_integer(
        'end_year',
        0,
        'Last calendar year (inclusive) to process. 0 uses the current UTC year.',
    )
    flags.DEFINE_integer(
        'num_shards',
        8,
        'Number of deterministic place-hashed output CSV shards.',
    )
    flags.DEFINE_integer(
        'parts_per_shard',
        4,
        'Number of deterministic sub-part CSV files emitted per shard.',
    )
    flags.DEFINE_float(
        'radius_km',
        spatial_index.DEFAULT_RADIUS_KM,
        'Maximum spherical chord radius (km) from place centroid to station.',
    )
    flags.DEFINE_integer(
        'max_missing_days_per_month',
        3,
        'Maximum missing days allowed in a month before cumulative P1M sum is omitted.',
    )
    flags.DEFINE_integer(
        'batch_size',
        _DEFAULT_BATCH_SIZE,
        'Number of CSV files extracted per temporary batch.',
    )
    flags.DEFINE_string(
        'place_filter',
        '',
        'Optional comma-separated place DCIDs or path to a newline-delimited filter file.',
    )
    flags.DEFINE_string(
        'output_counters',
        os.path.join(_MODULE_DIR, 'output', 'counters.json'),
        'Path to write processing counters JSON (empty string disables).',
    )
    flags.DEFINE_string(
        'temp_dir',
        '',
        'Optional working directory for intermediate Parquet shards.',
    )


def _col_expr(existing_cols: set[str], name: str) -> str:
    return f'"{name}"' if name in existing_cols else 'CAST(NULL AS VARCHAR)'


def _strict_num(expr: str, allow_trace: bool = False) -> str:
    if allow_trace:
        return (f"CASE WHEN UPPER(TRIM({expr})) = 'T' THEN 0.0 "
                f"WHEN {expr} IS NOT NULL "
                f"AND regexp_matches(TRIM({expr}), '{_NUM_RE}') "
                f"THEN TRY_CAST(TRIM({expr}) AS DOUBLE) END")
    return (f"CASE WHEN {expr} IS NOT NULL "
            f"AND regexp_matches(TRIM({expr}), '{_NUM_RE}') "
            f"THEN TRY_CAST(TRIM({expr}) AS DOUBLE) END")


def _bound(expr: str, lo: float, hi: float) -> str:
    return f'CASE WHEN ({expr}) BETWEEN {lo} AND {hi} THEN ({expr}) END'


def _min_non_null(a: str, b: str) -> str:
    return (f'CASE WHEN {a} IS NULL THEN {b} '
            f'WHEN {b} IS NULL THEN {a} '
            f'ELSE LEAST({a}, {b}) END')


def _max_non_null(a: str, b: str) -> str:
    return (f'CASE WHEN {a} IS NULL THEN {b} '
            f'WHEN {b} IS NULL THEN {a} '
            f'ELSE GREATEST({a}, {b}) END')


def extract_lcdv2_year(
    con: duckdb.DuckDBPyConnection,
    year: int,
    tar_gz_path: str,
    station_daily_parquet: str,
    stations_parquet: str,
    batch_size: int = _DEFAULT_BATCH_SIZE,
) -> tuple[int, pd.DataFrame]:
    """Extracts canonical station_daily Parquet and inline stations from one LCDv2 tarball."""
    if not os.path.exists(tar_gz_path):
        raise FileNotFoundError(
            f'LCDv2 archive not found for {year}: {tar_gz_path}')

    year_str = f'{year:04d}'
    con.execute("""
    CREATE OR REPLACE TEMP TABLE lcd_daily_raw (
      station_id VARCHAR,
      obs_date VARCHAR,
      year_month VARCHAR,
      hr_tmin DOUBLE,
      hr_tmax DOUBLE,
      hr_tavg DOUBLE,
      hr_rh_min DOUBLE,
      hr_rh_max DOUBLE,
      hr_rh_avg DOUBLE,
      hr_pres_min DOUBLE,
      hr_pres_max DOUBLE,
      hr_pres_avg DOUBLE,
      hr_vis_min DOUBLE,
      hr_vis_max DOUBLE,
      hr_vis_avg DOUBLE,
      hr_wind_min DOUBLE,
      hr_wind_max DOUBLE,
      hr_wind_avg DOUBLE,
      sod_tmin DOUBLE,
      sod_tmax DOUBLE,
      sod_tavg DOUBLE,
      sod_prcp DOUBLE,
      sod_snow DOUBLE,
      sod_snwd DOUBLE,
      sod_rh_avg DOUBLE,
      sod_pres_avg DOUBLE,
      sod_wind_avg DOUBLE,
      sod_wind_sust DOUBLE,
      sod_wind_peak DOUBLE
    )
    """)
    con.execute("""
    CREATE OR REPLACE TEMP TABLE lcd_stations_raw (
      station_id VARCHAR,
      latitude DOUBLE,
      longitude DOUBLE
    )
    """)

    total_files = 0
    for batch_dir, count in weather_aggregator.iter_tar_gz_csv_batches(
            tar_gz_path, batch_size=batch_size):
        total_files += count
        glob_sql = weather_aggregator.sql_quote(os.path.join(
            batch_dir, '*.csv'))
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE raw_batch AS
        SELECT * FROM read_csv(
          {glob_sql},
          header=true,
          all_varchar=true,
          union_by_name=true,
          null_padding=true,
          strict_mode=false
        )
        """)
        existing_cols = {
            row[0] for row in con.execute('DESCRIBE raw_batch').fetchall()
        }
        st_col = _col_expr(existing_cols, 'STATION')
        dt_col = _col_expr(existing_cols, 'DATE')
        lat_col = _col_expr(existing_cols, 'LATITUDE')
        lon_col = _col_expr(existing_cols, 'LONGITUDE')
        rt_col = _col_expr(existing_cols, 'REPORT_TYPE')

        hr_temp = _bound(
            _strict_num(_col_expr(existing_cols, 'HourlyDryBulbTemperature')),
            -100.0, 70.0)
        hr_rh = _bound(
            _strict_num(_col_expr(existing_cols, 'HourlyRelativeHumidity')),
            0.0, 100.0)
        hr_pres = _bound(
            _strict_num(_col_expr(existing_cols, 'HourlySeaLevelPressure')),
            850.0, 1100.0)
        hr_vis = _bound(
            _strict_num(_col_expr(existing_cols, 'HourlyVisibility')), 0.0,
            200.0)
        hr_wind = _bound(
            _strict_num(_col_expr(existing_cols, 'HourlyWindSpeed')), 0.0,
            120.0)

        sod_tmin = _bound(
            _strict_num(
                _col_expr(existing_cols, 'DailyMinimumDryBulbTemperature')),
            -100.0, 70.0)
        sod_tmax = _bound(
            _strict_num(
                _col_expr(existing_cols, 'DailyMaximumDryBulbTemperature')),
            -100.0, 70.0)
        sod_tavg = _bound(
            _strict_num(
                _col_expr(existing_cols, 'DailyAverageDryBulbTemperature')),
            -100.0, 70.0)
        sod_prcp = _bound(
            _strict_num(_col_expr(existing_cols, 'DailyPrecipitation'),
                        allow_trace=True), 0.0, 2000.0)
        sod_snow = _bound(
            _strict_num(_col_expr(existing_cols, 'DailySnowfall'),
                        allow_trace=True), 0.0, 3000.0)
        sod_snwd = _bound(
            _strict_num(_col_expr(existing_cols, 'DailySnowDepth'),
                        allow_trace=True), 0.0, 15000.0)
        sod_rh = _bound(
            _strict_num(_col_expr(existing_cols,
                                  'DailyAverageRelativeHumidity')), 0.0, 100.0)
        sod_pres = _bound(
            _strict_num(_col_expr(existing_cols,
                                  'DailyAverageSeaLevelPressure')), 850.0,
            1100.0)
        sod_wind_avg = _bound(
            _strict_num(_col_expr(existing_cols, 'DailyAverageWindSpeed')), 0.0,
            120.0)
        sod_wind_sust = _bound(
            _strict_num(_col_expr(existing_cols, 'DailySustainedWindSpeed')),
            0.0, 120.0)
        sod_wind_peak = _bound(
            _strict_num(_col_expr(existing_cols, 'DailyPeakWindSpeed')), 0.0,
            120.0)

        con.execute(f"""
        INSERT INTO lcd_stations_raw
        SELECT DISTINCT
          TRIM({st_col}) AS station_id,
          TRY_CAST(TRIM({lat_col}) AS DOUBLE) AS latitude,
          TRY_CAST(TRIM({lon_col}) AS DOUBLE) AS longitude
        FROM raw_batch
        WHERE {st_col} IS NOT NULL
          AND TRIM({st_col}) != ''
          AND TRY_CAST(TRIM({lat_col}) AS DOUBLE) BETWEEN -90.0 AND 90.0
          AND TRY_CAST(TRIM({lon_col}) AS DOUBLE) BETWEEN -180.0 AND 180.0
          AND NOT (
            TRY_CAST(TRIM({lat_col}) AS DOUBLE) = 0.0
            AND TRY_CAST(TRIM({lon_col}) AS DOUBLE) = 0.0
          )
        """)

        con.execute(f"""
        INSERT INTO lcd_daily_raw
        WITH cleaned AS (
          SELECT
            TRIM({st_col}) AS station_id,
            SUBSTR(TRIM({dt_col}), 1, 10) AS obs_date,
            SUBSTR(TRIM({dt_col}), 1, 7) AS year_month,
            UPPER(TRIM(COALESCE({rt_col}, ''))) = 'SOD' AS is_sod,
            {hr_temp} AS hr_temp,
            {hr_rh} AS hr_rh,
            {hr_pres} AS hr_pres,
            {hr_vis} AS hr_vis,
            {hr_wind} AS hr_wind,
            {sod_tmin} AS sod_tmin,
            {sod_tmax} AS sod_tmax,
            {sod_tavg} AS sod_tavg,
            {sod_prcp} AS sod_prcp,
            {sod_snow} AS sod_snow,
            {sod_snwd} AS sod_snwd,
            {sod_rh} AS sod_rh,
            {sod_pres} AS sod_pres,
            {sod_wind_avg} AS sod_wind_avg,
            {sod_wind_sust} AS sod_wind_sust,
            {sod_wind_peak} AS sod_wind_peak
          FROM raw_batch
          WHERE {st_col} IS NOT NULL
            AND TRIM({st_col}) != ''
            AND UPPER(TRIM(COALESCE({rt_col}, ''))) != 'SOM'
            AND regexp_matches(SUBSTR(TRIM({dt_col}), 1, 10), '^{year_str}-[0-9]{{2}}-[0-9]{{2}}$')
            AND TRY_STRPTIME(SUBSTR(TRIM({dt_col}), 1, 10), '%Y-%m-%d') IS NOT NULL
        )
        SELECT
          station_id,
          obs_date,
          year_month,
          MIN(CASE WHEN NOT is_sod THEN hr_temp END) AS hr_tmin,
          MAX(CASE WHEN NOT is_sod THEN hr_temp END) AS hr_tmax,
          AVG(CASE WHEN NOT is_sod THEN hr_temp END) AS hr_tavg,
          MIN(CASE WHEN NOT is_sod THEN hr_rh END) AS hr_rh_min,
          MAX(CASE WHEN NOT is_sod THEN hr_rh END) AS hr_rh_max,
          AVG(CASE WHEN NOT is_sod THEN hr_rh END) AS hr_rh_avg,
          MIN(CASE WHEN NOT is_sod THEN hr_pres END) AS hr_pres_min,
          MAX(CASE WHEN NOT is_sod THEN hr_pres END) AS hr_pres_max,
          AVG(CASE WHEN NOT is_sod THEN hr_pres END) AS hr_pres_avg,
          MIN(CASE WHEN NOT is_sod THEN hr_vis END) AS hr_vis_min,
          MAX(CASE WHEN NOT is_sod THEN hr_vis END) AS hr_vis_max,
          AVG(CASE WHEN NOT is_sod THEN hr_vis END) AS hr_vis_avg,
          MIN(CASE WHEN NOT is_sod THEN hr_wind END) AS hr_wind_min,
          MAX(CASE WHEN NOT is_sod THEN hr_wind END) AS hr_wind_max,
          AVG(CASE WHEN NOT is_sod THEN hr_wind END) AS hr_wind_avg,
          MIN(CASE WHEN is_sod THEN sod_tmin END) AS sod_tmin,
          MAX(CASE WHEN is_sod THEN sod_tmax END) AS sod_tmax,
          AVG(CASE WHEN is_sod THEN sod_tavg END) AS sod_tavg,
          AVG(CASE WHEN is_sod THEN sod_prcp END) AS sod_prcp,
          AVG(CASE WHEN is_sod THEN sod_snow END) AS sod_snow,
          AVG(CASE WHEN is_sod THEN sod_snwd END) AS sod_snwd,
          AVG(CASE WHEN is_sod THEN sod_rh END) AS sod_rh_avg,
          AVG(CASE WHEN is_sod THEN sod_pres END) AS sod_pres_avg,
          AVG(CASE WHEN is_sod THEN sod_wind_avg END) AS sod_wind_avg,
          MAX(CASE WHEN is_sod THEN sod_wind_sust END) AS sod_wind_sust,
          MAX(CASE WHEN is_sod THEN sod_wind_peak END) AS sod_wind_peak
        FROM cleaned
        GROUP BY station_id, obs_date, year_month
        """)
        con.execute('DROP TABLE IF EXISTS raw_batch')

    daily_tmp = f'{station_daily_parquet}.tmp'
    wind_mean_expr = 'COALESCE(sod_wind_avg, hr_wind_avg)'
    wind_max_expr = _max_non_null(
        _max_non_null('hr_wind_max', 'sod_wind_sust'),
        _max_non_null('sod_wind_peak', wind_mean_expr),
    )
    rh_mean_expr = 'COALESCE(sod_rh_avg, hr_rh_avg)'
    pres_mean_expr = 'COALESCE(sod_pres_avg, hr_pres_avg)'

    con.execute(f"""
    COPY (
      WITH collapsed AS (
        SELECT
          station_id,
          obs_date,
          year_month,
          MIN(hr_tmin) AS hr_tmin,
          MAX(hr_tmax) AS hr_tmax,
          AVG(hr_tavg) AS hr_tavg,
          MIN(hr_rh_min) AS hr_rh_min,
          MAX(hr_rh_max) AS hr_rh_max,
          AVG(hr_rh_avg) AS hr_rh_avg,
          MIN(hr_pres_min) AS hr_pres_min,
          MAX(hr_pres_max) AS hr_pres_max,
          AVG(hr_pres_avg) AS hr_pres_avg,
          MIN(hr_vis_min) AS hr_vis_min,
          MAX(hr_vis_max) AS hr_vis_max,
          AVG(hr_vis_avg) AS hr_vis_avg,
          MIN(hr_wind_min) AS hr_wind_min,
          MAX(hr_wind_max) AS hr_wind_max,
          AVG(hr_wind_avg) AS hr_wind_avg,
          MIN(sod_tmin) AS sod_tmin,
          MAX(sod_tmax) AS sod_tmax,
          AVG(sod_tavg) AS sod_tavg,
          AVG(sod_prcp) AS sod_prcp,
          AVG(sod_snow) AS sod_snow,
          AVG(sod_snwd) AS sod_snwd,
          AVG(sod_rh_avg) AS sod_rh_avg,
          AVG(sod_pres_avg) AS sod_pres_avg,
          AVG(sod_wind_avg) AS sod_wind_avg,
          MAX(sod_wind_sust) AS sod_wind_sust,
          MAX(sod_wind_peak) AS sod_wind_peak
        FROM lcd_daily_raw
        GROUP BY station_id, obs_date, year_month
      ),
      merged_temps AS (
        SELECT
          *,
          COALESCE(sod_tmin, hr_tmin) AS tmin_raw,
          COALESCE(sod_tmax, hr_tmax) AS tmax_raw
        FROM collapsed
      )
      SELECT
        station_id,
        obs_date,
        year_month,
        CASE WHEN tmax_raw IS NOT NULL AND tmin_raw IS NOT NULL AND tmax_raw < tmin_raw THEN NULL ELSE tmin_raw END AS tmin,
        CASE WHEN tmax_raw IS NOT NULL AND tmin_raw IS NOT NULL AND tmax_raw < tmin_raw THEN NULL ELSE tmax_raw END AS tmax,
        COALESCE(
          sod_tavg,
          hr_tavg,
          CASE
            WHEN tmax_raw IS NOT NULL AND tmin_raw IS NOT NULL AND tmax_raw >= tmin_raw
            THEN (tmax_raw + tmin_raw) / 2.0
          END
        ) AS tavg,
        sod_prcp AS prcp,
        sod_snow AS snow,
        sod_snwd AS snwd,
        {_min_non_null('hr_wind_min', wind_mean_expr)} AS wind_min,
        {wind_max_expr} AS wind_max,
        {wind_mean_expr} AS wind_mean,
        {_min_non_null('hr_rh_min', rh_mean_expr)} AS rh_min,
        {_max_non_null('hr_rh_max', rh_mean_expr)} AS rh_max,
        {rh_mean_expr} AS rh_mean,
        {_min_non_null('hr_pres_min', pres_mean_expr)} AS pres_min,
        {_max_non_null('hr_pres_max', pres_mean_expr)} AS pres_max,
        {pres_mean_expr} AS pres_mean,
        hr_vis_min AS vis_min,
        hr_vis_max AS vis_max,
        hr_vis_avg AS vis_mean
      FROM merged_temps
      WHERE tmin_raw IS NOT NULL
         OR tmax_raw IS NOT NULL
         OR sod_tavg IS NOT NULL
         OR hr_tavg IS NOT NULL
         OR sod_prcp IS NOT NULL
         OR sod_snow IS NOT NULL
         OR sod_snwd IS NOT NULL
         OR {wind_mean_expr} IS NOT NULL
         OR {wind_max_expr} IS NOT NULL
         OR {rh_mean_expr} IS NOT NULL
         OR {pres_mean_expr} IS NOT NULL
         OR hr_vis_avg IS NOT NULL
    ) TO {weather_aggregator.sql_quote(daily_tmp)} (FORMAT PARQUET, COMPRESSION ZSTD)
    """)
    os.replace(daily_tmp, station_daily_parquet)

    stations_df = con.execute("""
    SELECT station_id, latitude, longitude
    FROM (
      SELECT *, ROW_NUMBER() OVER (PARTITION BY station_id ORDER BY station_id) AS rn
      FROM lcd_stations_raw
    )
    WHERE rn = 1
    """).fetchdf()
    st_tmp = f'{stations_parquet}.tmp'
    stations_df.to_parquet(st_tmp, index=False)
    os.replace(st_tmp, stations_parquet)

    daily_cnt = int(
        con.execute(
            f'SELECT COUNT(*) FROM read_parquet({weather_aggregator.sql_quote(station_daily_parquet)})'
        ).fetchone()[0])
    logging.info(
        'LCDv2 %s extracted %d station CSVs -> %d station-days, %d unique inline stations.',
        year_str,
        total_files,
        daily_cnt,
        len(stations_df),
    )
    con.execute('DROP TABLE IF EXISTS lcd_daily_raw')
    con.execute('DROP TABLE IF EXISTS lcd_stations_raw')
    return daily_cnt, stations_df


def run_pipeline(
    input_dir: str,
    output_dir: str,
    places_file: str,
    start_year: int = 2024,
    end_year: int = 0,
    num_shards: int = 8,
    parts_per_shard: int = 4,
    radius_km: float = spatial_index.DEFAULT_RADIUS_KM,
    max_missing_days_per_month: int = 3,
    batch_size: int = _DEFAULT_BATCH_SIZE,
    place_filter_spec: str = '',
    output_counters: str = '',
    temp_dir: str = '',
) -> dict:
    """Executes LCDv2 extraction, spatial indexing, DuckDB aggregation, and CSV sharding."""
    current_year = datetime.now(timezone.utc).year
    resolved_end = current_year if end_year == 0 else end_year
    if resolved_end < start_year:
        raise ValueError(
            f'end_year ({resolved_end}) must be >= start_year ({start_year}).')

    place_filter = weather_aggregator.load_place_filter(place_filter_spec)
    places_df = spatial_index.load_places(places_file,
                                          place_filter=place_filter)

    def _execute_in_workdir(workdir: str) -> dict:
        db_path = os.path.join(workdir, 'lcdv2.duckdb')
        con = duckdb.connect(database=db_path)
        daily_parquets: dict[int, str] = {}
        station_frames: list[pd.DataFrame] = []
        yearly_counts: dict[str, int] = {}
        yearly_parquets: list[str] = []

        try:
            for year in range(start_year, resolved_end + 1):
                tar_path = os.path.join(input_dir, f'lcd_{year}.tar.gz')
                daily_pq = os.path.join(workdir,
                                        f'station_daily_{year}.parquet')
                st_pq = os.path.join(workdir, f'stations_{year}.parquet')
                daily_cnt, st_df = extract_lcdv2_year(
                    con=con,
                    year=year,
                    tar_gz_path=tar_path,
                    station_daily_parquet=daily_pq,
                    stations_parquet=st_pq,
                    batch_size=batch_size,
                )
                if daily_cnt > 0:
                    daily_parquets[year] = daily_pq
                if not st_df.empty:
                    station_frames.append(st_df)

            # Inline stations take precedence over the older static catalog.
            station_list_path = os.path.join(input_dir,
                                             'lcdv2-station-list.txt')
            if os.path.exists(station_list_path):
                station_frames.append(
                    spatial_index.parse_ghcnd_stations(station_list_path))

            stations_df = spatial_index.merge_station_frames(station_frames)
            s2p_parquet = os.path.join(workdir, 'station2places.parquet')
            s2p_df = spatial_index.build_station_to_places(
                stations_df=stations_df,
                places_df=places_df,
                radius_km=radius_km,
                output_parquet=s2p_parquet,
            )
            if s2p_df.empty:
                raise RuntimeError(
                    'Spatial index produced 0 station-place pairs; check stations and places inputs.'
                )

            for year in range(start_year, resolved_end + 1):
                daily_pq = daily_parquets.get(year)
                if not daily_pq:
                    yearly_counts[str(year)] = 0
                    continue
                con.execute(
                    f'CREATE OR REPLACE TEMP VIEW station_daily_view AS '
                    f'SELECT * FROM read_parquet({weather_aggregator.sql_quote(daily_pq)})'
                )
                out_pq = os.path.join(workdir, f'weather_{year}.parquet')
                cnt = weather_aggregator.aggregate_station_daily_year(
                    con=con,
                    year=year,
                    station_daily_table='station_daily_view',
                    station_places_parquet=s2p_parquet,
                    max_missing_days_per_month=max_missing_days_per_month,
                    out_parquet=out_pq,
                )
                yearly_counts[str(year)] = cnt
                if cnt > 0:
                    yearly_parquets.append(out_pq)

            if not yearly_parquets:
                raise RuntimeError(
                    f'No LCDv2 observations produced across {start_year}..{resolved_end}.'
                )

            shard_counts, part_counts, metric_counts = (
                weather_aggregator.write_sharded_csvs(
                    con=con,
                    parquet_files=yearly_parquets,
                    output_dir=output_dir,
                    num_shards=num_shards,
                    parts_per_shard=parts_per_shard,
                    metric_specs=METRIC_SPECS,
                ))
        finally:
            con.close()

        total_observations = sum(shard_counts.values())
        if total_observations == 0:
            raise RuntimeError('Total observation rows across all shards is 0.')

        summary = {
            'start_year': start_year,
            'end_year': resolved_end,
            'stations_count': len(stations_df),
            'places_count': len(places_df),
            'station_place_pairs': len(s2p_df),
            'total_place_period_rows': sum(yearly_counts.values()),
            'total_rows': total_observations,
            'total_observations': total_observations,
            'yearly_rows': yearly_counts,
            'shard_rows': shard_counts,
            'part_rows': part_counts,
            'metric_observation_counts': metric_counts,
        }
        weather_aggregator.write_counters(output_counters, summary)
        return summary

    if temp_dir:
        os.makedirs(temp_dir, exist_ok=True)
        return _execute_in_workdir(temp_dir)
    with tempfile.TemporaryDirectory() as tmpdir:
        return _execute_in_workdir(tmpdir)


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    summary = run_pipeline(
        input_dir=_FLAGS.input_dir,
        output_dir=_FLAGS.output_dir,
        places_file=_FLAGS.places_file,
        start_year=_FLAGS.start_year,
        end_year=_FLAGS.end_year,
        num_shards=_FLAGS.num_shards,
        parts_per_shard=_FLAGS.parts_per_shard,
        radius_km=_FLAGS.radius_km,
        max_missing_days_per_month=_FLAGS.max_missing_days_per_month,
        batch_size=_FLAGS.batch_size,
        place_filter_spec=_FLAGS.place_filter,
        output_counters=_FLAGS.output_counters,
        temp_dir=_FLAGS.temp_dir,
    )
    logging.info(
        'Completed LCDv2 processing (%d total observations across %d shards / %d part files).',
        summary['total_observations'],
        len(summary['shard_rows']),
        len(summary['part_rows']),
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
