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
"""Shared DuckDB station-to-place weather aggregator and multi-part CSV sharder."""

from collections.abc import Iterator
from contextlib import contextmanager
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
from typing import Sequence

from absl import logging
import duckdb

CSV_COLUMNS = (
    'dcid',
    'date',
    'observation_period',
    'variable_measured',
    'unit',
    'value',
)

CANONICAL_STATION_DAILY_COLS = (
    'station_id',
    'obs_date',
    'year_month',
    'tmin',
    'tmax',
    'tavg',
    'prcp',
    'snow',
    'snwd',
    'wind_min',
    'wind_max',
    'wind_mean',
    'rh_min',
    'rh_max',
    'rh_mean',
    'pres_min',
    'pres_max',
    'pres_mean',
    'vis_min',
    'vis_max',
    'vis_mean',
)

METRIC_SPECS = (
    ('temp_min', 'dcid:Min_Temperature', 'dcs:Celsius'),
    ('temp_max', 'dcid:Max_Temperature', 'dcs:Celsius'),
    ('temp_mean', 'dcid:Mean_Temperature', 'dcs:Celsius'),
    ('rainfall_min', 'dcid:Min_Rainfall', 'dcs:Millimeter'),
    ('rainfall_max', 'dcid:Max_Rainfall', 'dcs:Millimeter'),
    ('rainfall_mean', 'dcid:Mean_Rainfall', 'dcs:MillimeterPerDay'),
    ('precip_sum', 'dcid:Sum_Precipitation', 'dcs:Millimeter'),
    ('snowfall_min', 'dcid:Min_Snowfall', 'dcs:Millimeter'),
    ('snowfall_max', 'dcid:Max_Snowfall', 'dcs:Millimeter'),
    ('snowfall_mean', 'dcid:Mean_Snowfall', 'dcs:MillimeterPerDay'),
    ('snowfall_sum', 'dcid:Sum_Snowfall', 'dcs:Millimeter'),
    ('snow_depth_min', 'dcid:Min_SnowDepth', 'dcs:Millimeter'),
    ('snow_depth_max', 'dcid:Max_SnowDepth', 'dcs:Millimeter'),
    ('snow_depth_mean', 'dcid:Mean_SnowDepth', 'dcs:Millimeter'),
    ('wind_speed_min', 'dcid:Min_WindSpeed', 'dcs:MetersPerSecond'),
    ('wind_speed_max', 'dcid:Max_WindSpeed', 'dcs:MetersPerSecond'),
    ('wind_speed_mean', 'dcid:Mean_WindSpeed', 'dcs:MetersPerSecond'),
    ('humidity_min', 'dcid:Min_Humidity_RelativeHumidity', 'dcs:Percent'),
    ('humidity_max', 'dcid:Max_Humidity_RelativeHumidity', 'dcs:Percent'),
    ('humidity_mean', 'dcid:Mean_Humidity_RelativeHumidity', 'dcs:Percent'),
    ('barometer_min', 'dcid:Min_BarometricPressure', 'dcs:Millibar'),
    ('barometer_max', 'dcid:Max_BarometricPressure', 'dcs:Millibar'),
    ('barometer_mean', 'dcid:Mean_BarometricPressure', 'dcs:Millibar'),
    ('visibility_min', 'dcid:Min_Visibility', 'dcs:Kilometer'),
    ('visibility_max', 'dcid:Max_Visibility', 'dcs:Kilometer'),
    ('visibility_mean', 'dcid:Mean_Visibility', 'dcs:Kilometer'),
)

DEFAULT_JOIN_BUCKETS = 16


def load_place_filter(spec: str) -> set[str] | None:
    """Loads optional comma-separated place DCIDs or newline-delimited file."""
    if not spec or not spec.strip():
        return None
    if os.path.isfile(spec):
        with open(spec, 'r', encoding='utf-8') as f:
            vals = {line.strip() for line in f if line.strip()}
        return vals or None
    vals = {part.strip() for part in spec.split(',') if part.strip()}
    return vals or None


def sql_quote(path: str) -> str:
    """Quotes a string literal safely for DuckDB SQL."""
    return "'" + path.replace("'", "''") + "'"


@contextmanager
def _open_tar_stream(tar_gz_path: str) -> Iterator[tarfile.TarFile]:
    """Streams a .tar.gz via external gzip -dc when available for speed."""
    gzip_bin = shutil.which('gzip')
    if gzip_bin:
        proc = subprocess.Popen(
            [gzip_bin, '-dc', tar_gz_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            assert proc.stdout is not None
            with tarfile.open(fileobj=proc.stdout, mode='r|') as tf:
                yield tf
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
            stderr_bytes = proc.stderr.read(
            ) if proc.stderr is not None else b''
            if proc.stderr is not None:
                proc.stderr.close()
            rc = proc.wait()
            if rc != 0:
                err_msg = stderr_bytes.decode('utf-8', errors='replace').strip()
                raise RuntimeError(
                    f'gzip -dc failed for {tar_gz_path} (exit {rc}): {err_msg}')
    else:
        with tarfile.open(tar_gz_path, 'r|gz') as tf:
            yield tf


def iter_tar_gz_csv_batches(
    tar_gz_path: str,
    batch_size: int = 500,
) -> Iterator[tuple[str, int]]:
    """Extracts .csv members from a .tar.gz in bounded temporary batches.

    Writes sequential safe filenames (`000000.csv`, ...) inside a temporary
    directory to avoid path traversal and keep peak disk usage bounded.
    Yields `(batch_dir, file_count)` and clears files before the next batch.
    """
    if not os.path.exists(tar_gz_path):
        raise FileNotFoundError(f'Archive not found: {tar_gz_path}')
    if batch_size <= 0:
        raise ValueError(f'batch_size must be > 0, got: {batch_size}')

    with tempfile.TemporaryDirectory(prefix='noaa_tar_batch_') as batch_dir:
        written = 0
        with _open_tar_stream(tar_gz_path) as tf:
            for member in tf:
                if not member.isfile() or not member.name.lower().endswith(
                        '.csv'):
                    continue
                src = tf.extractfile(member)
                if src is None:
                    continue
                out_path = os.path.join(batch_dir, f'{written:06d}.csv')
                with src, open(out_path, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
                written += 1
                if written >= batch_size:
                    yield batch_dir, written
                    for entry in os.listdir(batch_dir):
                        os.remove(os.path.join(batch_dir, entry))
                    written = 0
        if written > 0:
            yield batch_dir, written


def aggregate_station_daily_year(
    con: duckdb.DuckDBPyConnection,
    year: int,
    station_daily_table: str,
    station_places_parquet: str,
    max_missing_days_per_month: int,
    out_parquet: str,
    num_buckets: int = DEFAULT_JOIN_BUCKETS,
) -> int:
    """Aggregates a canonical station_daily table into monthly (P1M) & annual (P1Y) Parquet."""
    if max_missing_days_per_month < 0:
        raise ValueError(
            f'max_missing_days_per_month must be >= 0, got: {max_missing_days_per_month}'
        )
    if num_buckets <= 0:
        raise ValueError(f'num_buckets must be > 0, got: {num_buckets}')

    year_str = f'{year:04d}'
    s2p_sql = sql_quote(station_places_parquet)
    out_tmp = f'{out_parquet}.tmp'
    out_tmp_sql = sql_quote(out_tmp)

    con.execute(f"""
    CREATE OR REPLACE TEMP TABLE s2p_bucketed AS
    SELECT
      station_id,
      place_dcid,
      CAST(('0x' || SUBSTR(md5(place_dcid), 1, 8)) AS UBIGINT) % {num_buckets} AS bucket_id
    FROM read_parquet({s2p_sql})
    """)

    con.execute("""
    CREATE OR REPLACE TEMP TABLE year_agg_rows (
      dcid VARCHAR,
      date VARCHAR,
      observation_period VARCHAR,
      temp_min DOUBLE,
      temp_max DOUBLE,
      temp_mean DOUBLE,
      rainfall_min DOUBLE,
      rainfall_max DOUBLE,
      rainfall_mean DOUBLE,
      precip_sum DOUBLE,
      snowfall_min DOUBLE,
      snowfall_max DOUBLE,
      snowfall_mean DOUBLE,
      snowfall_sum DOUBLE,
      snow_depth_min DOUBLE,
      snow_depth_max DOUBLE,
      snow_depth_mean DOUBLE,
      wind_speed_min DOUBLE,
      wind_speed_max DOUBLE,
      wind_speed_mean DOUBLE,
      humidity_min DOUBLE,
      humidity_max DOUBLE,
      humidity_mean DOUBLE,
      barometer_min DOUBLE,
      barometer_max DOUBLE,
      barometer_mean DOUBLE,
      visibility_min DOUBLE,
      visibility_max DOUBLE,
      visibility_mean DOUBLE
    )
    """)

    for bucket_id in range(num_buckets):
        con.execute(f"""
        INSERT INTO year_agg_rows
        WITH joined AS (
          SELECT
            s2p.place_dcid,
            sd.obs_date,
            sd.year_month,
            sd.tmin,
            sd.tmax,
            sd.tavg,
            sd.prcp,
            sd.snow,
            sd.snwd,
            sd.wind_min,
            sd.wind_max,
            sd.wind_mean,
            sd.rh_min,
            sd.rh_max,
            sd.rh_mean,
            sd.pres_min,
            sd.pres_max,
            sd.pres_mean,
            sd.vis_min,
            sd.vis_max,
            sd.vis_mean
          FROM {station_daily_table} sd
          JOIN s2p_bucketed s2p
            ON sd.station_id = s2p.station_id
          WHERE s2p.bucket_id = {bucket_id}
        ),
        place_daily AS (
          SELECT
            place_dcid,
            obs_date,
            year_month,
            MIN(tmin) AS tmin_min,
            MAX(tmax) AS tmax_max,
            SUM(tavg) AS tavg_sum,
            COUNT(tavg) AS tavg_cnt,
            MIN(prcp) AS prcp_min,
            MAX(prcp) AS prcp_max,
            SUM(prcp) AS prcp_sum,
            COUNT(prcp) AS prcp_cnt,
            AVG(prcp) AS daily_prcp,
            MIN(snow) AS snow_min,
            MAX(snow) AS snow_max,
            SUM(snow) AS snow_sum,
            COUNT(snow) AS snow_cnt,
            AVG(snow) AS daily_snow,
            MIN(snwd) AS snwd_min,
            MAX(snwd) AS snwd_max,
            SUM(snwd) AS snwd_sum,
            COUNT(snwd) AS snwd_cnt,
            MIN(wind_min) AS wind_min,
            MAX(wind_max) AS wind_max,
            SUM(wind_mean) AS wind_sum,
            COUNT(wind_mean) AS wind_cnt,
            MIN(rh_min) AS rh_min,
            MAX(rh_max) AS rh_max,
            SUM(rh_mean) AS rh_sum,
            COUNT(rh_mean) AS rh_cnt,
            MIN(pres_min) AS pres_min,
            MAX(pres_max) AS pres_max,
            SUM(pres_mean) AS pres_sum,
            COUNT(pres_mean) AS pres_cnt,
            MIN(vis_min) AS vis_min,
            MAX(vis_max) AS vis_max,
            SUM(vis_mean) AS vis_sum,
            COUNT(vis_mean) AS vis_cnt
          FROM joined
          GROUP BY place_dcid, obs_date, year_month
        ),
        monthly_stats AS (
          SELECT
            place_dcid,
            year_month,
            MIN(tmin_min) AS temp_min,
            MAX(tmax_max) AS temp_max,
            SUM(tavg_sum) AS tavg_sum,
            SUM(tavg_cnt) AS tavg_cnt,
            MIN(prcp_min) AS rainfall_min,
            MAX(prcp_max) AS rainfall_max,
            SUM(prcp_sum) / NULLIF(SUM(prcp_cnt), 0) AS rainfall_mean,
            CASE
              WHEN COUNT(daily_prcp) >= DAY(LAST_DAY(STRPTIME(year_month || '-01', '%Y-%m-%d'))) - {max_missing_days_per_month}
              THEN SUM(daily_prcp)
            END AS precip_sum,
            MIN(snow_min) AS snowfall_min,
            MAX(snow_max) AS snowfall_max,
            SUM(snow_sum) / NULLIF(SUM(snow_cnt), 0) AS snowfall_mean,
            CASE
              WHEN COUNT(daily_snow) >= DAY(LAST_DAY(STRPTIME(year_month || '-01', '%Y-%m-%d'))) - {max_missing_days_per_month}
              THEN SUM(daily_snow)
            END AS snowfall_sum,
            MIN(snwd_min) AS snow_depth_min,
            MAX(snwd_max) AS snow_depth_max,
            SUM(snwd_sum) AS snwd_sum,
            SUM(snwd_cnt) AS snwd_cnt,
            MIN(wind_min) AS wind_speed_min,
            MAX(wind_max) AS wind_speed_max,
            SUM(wind_sum) AS wind_sum,
            SUM(wind_cnt) AS wind_cnt,
            MIN(rh_min) AS humidity_min,
            MAX(rh_max) AS humidity_max,
            SUM(rh_sum) / NULLIF(SUM(rh_cnt), 0) AS humidity_mean,
            MIN(pres_min) AS barometer_min,
            MAX(pres_max) AS barometer_max,
            SUM(pres_sum) / NULLIF(SUM(pres_cnt), 0) AS barometer_mean,
            MIN(vis_min) AS visibility_min,
            MAX(vis_max) AS visibility_max,
            SUM(vis_sum) / NULLIF(SUM(vis_cnt), 0) AS visibility_mean
          FROM place_daily
          GROUP BY place_dcid, year_month
        ),
        monthly_rows AS (
          SELECT
            place_dcid AS dcid,
            year_month AS date,
            'P1M' AS observation_period,
            ROUND(temp_min, 4) AS temp_min,
            ROUND(temp_max, 4) AS temp_max,
            ROUND(tavg_sum / NULLIF(tavg_cnt, 0), 4) AS temp_mean,
            ROUND(rainfall_min, 4) AS rainfall_min,
            ROUND(rainfall_max, 4) AS rainfall_max,
            ROUND(rainfall_mean, 4) AS rainfall_mean,
            ROUND(precip_sum, 4) AS precip_sum,
            ROUND(snowfall_min, 4) AS snowfall_min,
            ROUND(snowfall_max, 4) AS snowfall_max,
            ROUND(snowfall_mean, 4) AS snowfall_mean,
            ROUND(snowfall_sum, 4) AS snowfall_sum,
            ROUND(snow_depth_min, 4) AS snow_depth_min,
            ROUND(snow_depth_max, 4) AS snow_depth_max,
            ROUND(snwd_sum / NULLIF(snwd_cnt, 0), 4) AS snow_depth_mean,
            ROUND(wind_speed_min, 4) AS wind_speed_min,
            ROUND(wind_speed_max, 4) AS wind_speed_max,
            ROUND(wind_sum / NULLIF(wind_cnt, 0), 4) AS wind_speed_mean,
            ROUND(humidity_min, 4) AS humidity_min,
            ROUND(humidity_max, 4) AS humidity_max,
            ROUND(humidity_mean, 4) AS humidity_mean,
            ROUND(barometer_min, 4) AS barometer_min,
            ROUND(barometer_max, 4) AS barometer_max,
            ROUND(barometer_mean, 4) AS barometer_mean,
            ROUND(visibility_min, 4) AS visibility_min,
            ROUND(visibility_max, 4) AS visibility_max,
            ROUND(visibility_mean, 4) AS visibility_mean
          FROM monthly_stats
        ),
        annual_rows AS (
          SELECT
            place_dcid AS dcid,
            '{year_str}' AS date,
            'P1Y' AS observation_period,
            ROUND(CASE WHEN COUNT(temp_min) = 12 THEN MIN(temp_min) END, 4) AS temp_min,
            ROUND(CASE WHEN COUNT(temp_max) = 12 THEN MAX(temp_max) END, 4) AS temp_max,
            ROUND(CASE WHEN COUNT(CASE WHEN tavg_cnt > 0 THEN 1 END) = 12 THEN SUM(tavg_sum) / SUM(tavg_cnt) END, 4) AS temp_mean,
            CAST(NULL AS DOUBLE) AS rainfall_min,
            CAST(NULL AS DOUBLE) AS rainfall_max,
            CAST(NULL AS DOUBLE) AS rainfall_mean,
            ROUND(CASE WHEN COUNT(precip_sum) = 12 THEN SUM(precip_sum) END, 4) AS precip_sum,
            CAST(NULL AS DOUBLE) AS snowfall_min,
            CAST(NULL AS DOUBLE) AS snowfall_max,
            CAST(NULL AS DOUBLE) AS snowfall_mean,
            ROUND(CASE WHEN COUNT(snowfall_sum) = 12 THEN SUM(snowfall_sum) END, 4) AS snowfall_sum,
            CAST(NULL AS DOUBLE) AS snow_depth_min,
            ROUND(CASE WHEN COUNT(snow_depth_max) = 12 THEN MAX(snow_depth_max) END, 4) AS snow_depth_max,
            ROUND(CASE WHEN COUNT(CASE WHEN snwd_cnt > 0 THEN 1 END) = 12 THEN SUM(snwd_sum) / SUM(snwd_cnt) END, 4) AS snow_depth_mean,
            CAST(NULL AS DOUBLE) AS wind_speed_min,
            CAST(NULL AS DOUBLE) AS wind_speed_max,
            ROUND(CASE WHEN COUNT(CASE WHEN wind_cnt > 0 THEN 1 END) = 12 THEN SUM(wind_sum) / SUM(wind_cnt) END, 4) AS wind_speed_mean,
            CAST(NULL AS DOUBLE) AS humidity_min,
            CAST(NULL AS DOUBLE) AS humidity_max,
            CAST(NULL AS DOUBLE) AS humidity_mean,
            CAST(NULL AS DOUBLE) AS barometer_min,
            CAST(NULL AS DOUBLE) AS barometer_max,
            CAST(NULL AS DOUBLE) AS barometer_mean,
            CAST(NULL AS DOUBLE) AS visibility_min,
            CAST(NULL AS DOUBLE) AS visibility_max,
            CAST(NULL AS DOUBLE) AS visibility_mean
          FROM monthly_stats
          GROUP BY place_dcid
          HAVING COUNT(temp_min) = 12
             OR COUNT(temp_max) = 12
             OR COUNT(CASE WHEN tavg_cnt > 0 THEN 1 END) = 12
             OR COUNT(precip_sum) = 12
             OR COUNT(snowfall_sum) = 12
             OR COUNT(snow_depth_max) = 12
             OR COUNT(CASE WHEN snwd_cnt > 0 THEN 1 END) = 12
             OR COUNT(CASE WHEN wind_cnt > 0 THEN 1 END) = 12
        )
        SELECT * FROM monthly_rows
        UNION ALL
        SELECT * FROM annual_rows
        """)

    non_null_clause = ' OR '.join(
        f'{col} IS NOT NULL' for col, _, _ in METRIC_SPECS)
    os.makedirs(os.path.dirname(os.path.abspath(out_parquet)), exist_ok=True)
    con.execute(f"""
    COPY (
      SELECT *
      FROM year_agg_rows
      WHERE {non_null_clause}
    ) TO {out_tmp_sql} (FORMAT PARQUET, COMPRESSION ZSTD)
    """)
    os.replace(out_tmp, out_parquet)
    row_count = int(
        con.execute(
            f'SELECT COUNT(*) FROM read_parquet({sql_quote(out_parquet)})').
        fetchone()[0])
    logging.info('Year %s produced %d monthly/annual place rows.', year_str,
                 row_count)
    return row_count


def write_sharded_csvs(
    con: duckdb.DuckDBPyConnection,
    parquet_files: list[str],
    output_dir: str,
    num_shards: int,
    parts_per_shard: int = 4,
    metric_specs: Sequence[tuple[str, str, str]] = METRIC_SPECS,
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """Writes long-form place-hashed multi-part CSV shards and returns counts."""
    if num_shards <= 0:
        raise ValueError(f'num_shards must be > 0, got: {num_shards}')
    if parts_per_shard <= 0:
        raise ValueError(f'parts_per_shard must be > 0, got: {parts_per_shard}')
    if not parquet_files:
        raise ValueError('No yearly Parquet files were generated.')

    os.makedirs(output_dir, exist_ok=True)
    for entry in os.listdir(output_dir):
        if entry.startswith('weather_shard_') and entry.endswith('.csv'):
            os.remove(os.path.join(output_dir, entry))

    con.execute("""
    CREATE OR REPLACE TEMP TABLE metric_meta (
      metric VARCHAR,
      variable_measured VARCHAR,
      unit VARCHAR
    )
    """)
    con.executemany(
        'INSERT INTO metric_meta VALUES (?, ?, ?)',
        list(metric_specs),
    )

    metric_cols = tuple(col for col, _, _ in metric_specs)
    sources_sql = '[' + ', '.join(sql_quote(p) for p in parquet_files) + ']'
    metric_cols_sql = ', '.join(metric_cols)

    count_exprs = ', '.join(f'COUNT({col}) AS {col}' for col in metric_cols)
    metric_row = con.execute(
        f'SELECT {count_exprs} FROM read_parquet({sources_sql})').fetchone()
    metric_counts = {
        col: int(val)
        for col, val in zip(metric_cols, metric_row)
        if int(val) > 0
    }

    part_count_expr = ' + '.join(f'COUNT({col})' for col in metric_cols)
    shard_counts: dict[str, int] = {}
    part_counts: dict[str, int] = {}

    for shard_id in range(num_shards):
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE shard_wide AS
        SELECT
          *,
          CAST(('0x' || SUBSTR(md5(dcid), 1, 8)) AS UBIGINT) AS place_hash
        FROM read_parquet({sources_sql})
        WHERE CAST(('0x' || SUBSTR(md5(dcid), 1, 8)) AS UBIGINT) % {num_shards} = {shard_id}
        """)

        shard_total = 0
        for part_id in range(parts_per_shard):
            part_name = f'weather_shard_{shard_id}_part_{part_id}.csv'
            part_path = os.path.join(output_dir, part_name)
            tmp_path = f'{part_path}.tmp'
            tmp_sql = sql_quote(tmp_path)
            part_filter = f'(place_hash // {num_shards}) % {parts_per_shard} = {part_id}'

            query = f"""
            COPY (
              WITH unpivoted AS (
                UNPIVOT (
                  SELECT dcid, date, observation_period, {metric_cols_sql}
                  FROM shard_wide
                  WHERE {part_filter}
                )
                ON {metric_cols_sql}
                INTO NAME metric VALUE value
              )
              SELECT
                u.dcid,
                u.date,
                u.observation_period,
                m.variable_measured,
                m.unit,
                u.value
              FROM unpivoted u
              JOIN metric_meta m
                ON u.metric = m.metric
              WHERE u.value IS NOT NULL
              ORDER BY u.dcid, u.date, u.observation_period, m.variable_measured
            ) TO {tmp_sql} (FORMAT CSV, HEADER true, NULL '')
            """
            con.execute(query)
            os.replace(tmp_path, part_path)

            cnt = int(
                con.execute(
                    f'SELECT COALESCE({part_count_expr}, 0) FROM shard_wide '
                    f'WHERE {part_filter}').fetchone()[0])
            part_counts[part_name] = cnt
            shard_total += cnt

        shard_counts[f'weather_shard_{shard_id}'] = shard_total

    con.execute('DROP TABLE IF EXISTS shard_wide')
    return shard_counts, part_counts, metric_counts


def write_counters(output_counters: str, summary: dict) -> None:
    """Atomically writes processing counters JSON when output_counters is non-empty."""
    if not output_counters:
        return
    os.makedirs(os.path.dirname(os.path.abspath(output_counters)),
                exist_ok=True)
    tmp_counters = f'{output_counters}.tmp'
    with open(tmp_counters, 'w', encoding='utf-8') as f:
        json.dump(summary, f, indent=2, sort_keys=True)
    os.replace(tmp_counters, output_counters)
    logging.info('Wrote processing counters to %s', output_counters)
