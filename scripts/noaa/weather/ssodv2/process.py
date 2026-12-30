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
"""Aggregates NOAA SSODv2 station archives into sharded place CSVs."""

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
_SSOD_METRIC_NAMES = frozenset({
    'temp_min',
    'temp_max',
    'temp_mean',
    'rainfall_min',
    'rainfall_max',
    'rainfall_mean',
    'precip_sum',
    'snow_depth_min',
    'snow_depth_max',
    'snow_depth_mean',
    'wind_speed_min',
    'wind_speed_max',
    'wind_speed_mean',
    'barometer_min',
    'barometer_max',
    'barometer_mean',
    'visibility_min',
    'visibility_max',
    'visibility_mean',
})
METRIC_SPECS = tuple(spec for spec in weather_aggregator.METRIC_SPECS
                     if spec[0] in _SSOD_METRIC_NAMES)

_DEFAULT_BATCH_SIZE = 500
_NUM_RE = r'^-?[0-9]+(\.[0-9]+)?$'

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        'input_dir',
        os.path.join(_MODULE_DIR, 'input_files'),
        'Directory containing ssod_YYYY.tar.gz archives.',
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


def _strict_num(expr: str) -> str:
    return (f"CASE WHEN {expr} IS NOT NULL "
            f"AND regexp_matches(TRIM({expr}), '{_NUM_RE}') "
            f"AND TRY_CAST(TRIM({expr}) AS DOUBLE) > -999.0 "
            f"THEN TRY_CAST(TRIM({expr}) AS DOUBLE) END")


def _bound(expr: str, lo: float, hi: float) -> str:
    return f'CASE WHEN ({expr}) BETWEEN {lo} AND {hi} THEN ({expr}) END'


def extract_ssod_year(
    con: duckdb.DuckDBPyConnection,
    year: int,
    tar_gz_path: str,
    station_daily_parquet: str,
    stations_parquet: str,
    batch_size: int = _DEFAULT_BATCH_SIZE,
) -> tuple[int, pd.DataFrame]:
    """Extracts canonical station_daily Parquet and inline stations from one SSODv2 tarball."""
    if not os.path.exists(tar_gz_path):
        raise FileNotFoundError(
            f'SSODv2 archive not found for {year}: {tar_gz_path}')

    year_str = f'{year:04d}'
    con.execute("""
    CREATE OR REPLACE TEMP TABLE ssod_daily_raw (
      station_id VARCHAR,
      obs_date VARCHAR,
      year_month VARCHAR,
      tmin DOUBLE,
      tmax DOUBLE,
      tavg DOUBLE,
      prcp DOUBLE,
      snow DOUBLE,
      snwd DOUBLE,
      wind_min DOUBLE,
      wind_max DOUBLE,
      wind_mean DOUBLE,
      rh_min DOUBLE,
      rh_max DOUBLE,
      rh_mean DOUBLE,
      pres_min DOUBLE,
      pres_max DOUBLE,
      pres_mean DOUBLE,
      vis_min DOUBLE,
      vis_max DOUBLE,
      vis_mean DOUBLE
    )
    """)
    con.execute("""
    CREATE OR REPLACE TEMP TABLE ssod_stations_raw (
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
        station_col = _col_expr(existing_cols, 'STATION')
        date_col = _col_expr(existing_cols, 'DATE')
        lat_col = _col_expr(existing_cols, 'LATITUDE')
        lon_col = _col_expr(existing_cols, 'LONGITUDE')

        t_mean_num = _bound(
            _strict_num(_col_expr(existing_cols, 'mean_temperature')), -100.0,
            70.0)
        t_max_num = _bound(
            _strict_num(_col_expr(existing_cols, 'max_temperature')), -100.0,
            70.0)
        t_min_num = _bound(
            _strict_num(_col_expr(existing_cols, 'min_temperature')), -100.0,
            70.0)
        prcp_num = _bound(
            _strict_num(_col_expr(existing_cols, 'total_precipitation')), 0.0,
            2000.0)
        snwd_num = _bound(_strict_num(_col_expr(existing_cols, 'snow_depth')),
                          0.0, 15000.0)
        ws_mean_num = _bound(
            _strict_num(_col_expr(existing_cols, 'mean_wind_speed')), 0.0,
            120.0)
        ws_max_num = _bound(
            _strict_num(_col_expr(existing_cols, 'max_wind_speed')), 0.0, 120.0)
        # Sea-level pressure only (hPa == Millibar) to avoid elevation datum mixing.
        slp_num = _bound(
            _strict_num(_col_expr(existing_cols, 'mean_sea_level_pressure')),
            850.0, 1100.0)
        vis_num = _bound(
            _strict_num(_col_expr(existing_cols, 'mean_visibility')), 0.0,
            200.0)

        con.execute(f"""
        INSERT INTO ssod_stations_raw
        SELECT DISTINCT
          TRIM({station_col}) AS station_id,
          TRY_CAST(TRIM({lat_col}) AS DOUBLE) AS latitude,
          TRY_CAST(TRIM({lon_col}) AS DOUBLE) AS longitude
        FROM raw_batch
        WHERE {station_col} IS NOT NULL
          AND TRIM({station_col}) != ''
          AND TRY_CAST(TRIM({lat_col}) AS DOUBLE) BETWEEN -90.0 AND 90.0
          AND TRY_CAST(TRIM({lon_col}) AS DOUBLE) BETWEEN -180.0 AND 180.0
          AND NOT (
            TRY_CAST(TRIM({lat_col}) AS DOUBLE) = 0.0
            AND TRY_CAST(TRIM({lon_col}) AS DOUBLE) = 0.0
          )
        """)

        con.execute(f"""
        INSERT INTO ssod_daily_raw
        WITH cleaned AS (
          SELECT
            TRIM({station_col}) AS station_id,
            TRIM({date_col}) AS obs_date,
            SUBSTR(TRIM({date_col}), 1, 7) AS year_month,
            {t_min_num} AS tmin_raw,
            {t_max_num} AS tmax_raw,
            {t_mean_num} AS tavg_raw,
            {prcp_num} AS prcp,
            {snwd_num} AS snwd,
            {ws_mean_num} AS ws_mean,
            {ws_max_num} AS ws_max,
            {slp_num} AS slp,
            {vis_num} AS vis
          FROM raw_batch
          WHERE {station_col} IS NOT NULL
            AND TRIM({station_col}) != ''
            AND regexp_matches(TRIM({date_col}), '^{year_str}-[0-9]{{2}}-[0-9]{{2}}$')
            AND TRY_STRPTIME(TRIM({date_col}), '%Y-%m-%d') IS NOT NULL
        )
        SELECT
          station_id,
          obs_date,
          year_month,
          CASE WHEN tmax_raw IS NOT NULL AND tmin_raw IS NOT NULL AND tmax_raw < tmin_raw THEN NULL ELSE tmin_raw END AS tmin,
          CASE WHEN tmax_raw IS NOT NULL AND tmin_raw IS NOT NULL AND tmax_raw < tmin_raw THEN NULL ELSE tmax_raw END AS tmax,
          COALESCE(
            tavg_raw,
            CASE
              WHEN tmax_raw IS NOT NULL AND tmin_raw IS NOT NULL AND tmax_raw >= tmin_raw
              THEN (tmax_raw + tmin_raw) / 2.0
            END
          ) AS tavg,
          prcp,
          CAST(NULL AS DOUBLE) AS snow,
          snwd,
          ws_mean AS wind_min,
          CASE
            WHEN ws_max IS NOT NULL AND ws_mean IS NOT NULL THEN GREATEST(ws_max, ws_mean)
            ELSE COALESCE(ws_max, ws_mean)
          END AS wind_max,
          ws_mean AS wind_mean,
          CAST(NULL AS DOUBLE) AS rh_min,
          CAST(NULL AS DOUBLE) AS rh_max,
          CAST(NULL AS DOUBLE) AS rh_mean,
          slp AS pres_min,
          slp AS pres_max,
          slp AS pres_mean,
          vis AS vis_min,
          vis AS vis_max,
          vis AS vis_mean
        FROM cleaned
        WHERE tmin_raw IS NOT NULL
           OR tmax_raw IS NOT NULL
           OR tavg_raw IS NOT NULL
           OR prcp IS NOT NULL
           OR snwd IS NOT NULL
           OR ws_mean IS NOT NULL
           OR ws_max IS NOT NULL
           OR slp IS NOT NULL
           OR vis IS NOT NULL
        """)
        con.execute('DROP TABLE IF EXISTS raw_batch')

    daily_tmp = f'{station_daily_parquet}.tmp'
    con.execute(f"""
    COPY (
      SELECT
        station_id,
        obs_date,
        year_month,
        MIN(tmin) AS tmin,
        MAX(tmax) AS tmax,
        AVG(tavg) AS tavg,
        AVG(prcp) AS prcp,
        CAST(NULL AS DOUBLE) AS snow,
        AVG(snwd) AS snwd,
        MIN(wind_min) AS wind_min,
        MAX(wind_max) AS wind_max,
        AVG(wind_mean) AS wind_mean,
        CAST(NULL AS DOUBLE) AS rh_min,
        CAST(NULL AS DOUBLE) AS rh_max,
        CAST(NULL AS DOUBLE) AS rh_mean,
        MIN(pres_min) AS pres_min,
        MAX(pres_max) AS pres_max,
        AVG(pres_mean) AS pres_mean,
        MIN(vis_min) AS vis_min,
        MAX(vis_max) AS vis_max,
        AVG(vis_mean) AS vis_mean
      FROM ssod_daily_raw
      GROUP BY station_id, obs_date, year_month
    ) TO {weather_aggregator.sql_quote(daily_tmp)} (FORMAT PARQUET, COMPRESSION ZSTD)
    """)
    os.replace(daily_tmp, station_daily_parquet)

    stations_df = con.execute("""
    SELECT station_id, latitude, longitude
    FROM (
      SELECT *, ROW_NUMBER() OVER (PARTITION BY station_id ORDER BY station_id) AS rn
      FROM ssod_stations_raw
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
        'SSODv2 %s extracted %d station CSVs -> %d station-days, %d unique stations.',
        year_str,
        total_files,
        daily_cnt,
        len(stations_df),
    )
    con.execute('DROP TABLE IF EXISTS ssod_daily_raw')
    con.execute('DROP TABLE IF EXISTS ssod_stations_raw')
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
    """Executes SSODv2 extraction, spatial indexing, DuckDB aggregation, and CSV sharding."""
    current_year = datetime.now(timezone.utc).year
    resolved_end = current_year if end_year == 0 else end_year
    if resolved_end < start_year:
        raise ValueError(
            f'end_year ({resolved_end}) must be >= start_year ({start_year}).')

    place_filter = weather_aggregator.load_place_filter(place_filter_spec)
    places_df = spatial_index.load_places(places_file,
                                          place_filter=place_filter)

    def _execute_in_workdir(workdir: str) -> dict:
        db_path = os.path.join(workdir, 'ssodv2.duckdb')
        con = duckdb.connect(database=db_path)
        daily_parquets: dict[int, str] = {}
        station_frames: list[pd.DataFrame] = []
        yearly_counts: dict[str, int] = {}
        yearly_parquets: list[str] = []

        try:
            for year in range(start_year, resolved_end + 1):
                tar_path = os.path.join(input_dir, f'ssod_{year}.tar.gz')
                daily_pq = os.path.join(workdir,
                                        f'station_daily_{year}.parquet')
                st_pq = os.path.join(workdir, f'stations_{year}.parquet')
                daily_cnt, st_df = extract_ssod_year(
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
                    f'No SSODv2 observations produced across {start_year}..{resolved_end}.'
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
        'Completed SSODv2 processing (%d total observations across %d shards / %d part files).',
        summary['total_observations'],
        len(summary['shard_rows']),
        len(summary['part_rows']),
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
