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
"""Aggregates NOAA GHCN-Daily station records into sharded place CSVs."""

from datetime import datetime
from datetime import timezone
import json
import os
import sys
import tempfile

from absl import app
from absl import flags
from absl import logging
import duckdb

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..'))
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

import spatial_index

from util import log_util

CSV_COLUMNS = (
    'dcid',
    'date',
    'observation_period',
    'variable_measured',
    'unit',
    'value',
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
)

_METRIC_COLUMNS = tuple(col for col, _, _ in METRIC_SPECS)
_DEFAULT_JOIN_BUCKETS = 16

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    flags.DEFINE_string(
        'input_dir',
        os.path.join(_MODULE_DIR, 'input_files'),
        'Directory containing ghcnd-stations.txt and YYYY.csv.gz files.',
    )
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_MODULE_DIR, 'output'),
        'Directory where sharded weather_shard_*.csv files are written.',
    )
    flags.DEFINE_string(
        'places_file',
        'gs://unresolved_mcf/noaa/historical_weather/places_centroids.parquet',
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
        'Number of deterministic sub-part CSV files emitted per shard for parallel genmcf.',
    )
    flags.DEFINE_float(
        'radius_km',
        50.0,
        'Maximum spherical chord radius (km) from place centroid to station.',
    )
    flags.DEFINE_integer(
        'max_missing_days_per_month',
        3,
        'Maximum missing days allowed in a month before cumulative P1M sum is omitted.',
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


def _load_place_filter(spec: str) -> set[str] | None:
    if not spec or not spec.strip():
        return None
    if os.path.isfile(spec):
        with open(spec, 'r', encoding='utf-8') as f:
            vals = {line.strip() for line in f if line.strip()}
        return vals or None
    vals = {part.strip() for part in spec.split(',') if part.strip()}
    return vals or None


def _sql_quote(path: str) -> str:
    return "'" + path.replace("'", "''") + "'"


def process_year(
    con: duckdb.DuckDBPyConnection,
    year: int,
    csv_gz_path: str,
    station_places_parquet: str,
    max_missing_days_per_month: int,
    out_parquet: str,
    num_buckets: int = _DEFAULT_JOIN_BUCKETS,
) -> int:
    """Processes one GHCN-Daily YYYY.csv.gz archive into monthly & annual Parquet."""
    if not os.path.exists(csv_gz_path):
        raise FileNotFoundError(
            f'GHCN-Daily archive not found for {year}: {csv_gz_path}')
    if max_missing_days_per_month < 0:
        raise ValueError(
            f'max_missing_days_per_month must be >= 0, got: {max_missing_days_per_month}'
        )

    year_str = f'{year:04d}'
    csv_sql = _sql_quote(csv_gz_path)
    s2p_sql = _sql_quote(station_places_parquet)
    out_tmp = f'{out_parquet}.tmp'
    out_tmp_sql = _sql_quote(out_tmp)

    # 1. Materialize station2places bucketed by place_dcid hash and active stations.
    con.execute(f"""
    CREATE OR REPLACE TEMP TABLE s2p_bucketed AS
    SELECT
      station_id,
      place_dcid,
      CAST(('0x' || SUBSTR(md5(place_dcid), 1, 8)) AS UBIGINT) % {num_buckets} AS bucket_id
    FROM read_parquet({s2p_sql})
    """)

    # 2. Read, clean, pivot, and semi-join station-day observations once per year.
    con.execute(f"""
    CREATE OR REPLACE TEMP TABLE station_daily AS
    WITH active_stations AS (
      SELECT DISTINCT station_id FROM s2p_bucketed
    ),
    raw AS (
      SELECT ID, DATE, ELEMENT, DATA_VALUE
      FROM read_csv(
        {csv_sql},
        header=false,
        delim=',',
        quote='"',
        compression='gzip',
        columns={{
          'ID': 'VARCHAR',
          'DATE': 'VARCHAR',
          'ELEMENT': 'VARCHAR',
          'DATA_VALUE': 'INTEGER',
          'M_FLAG': 'VARCHAR',
          'Q_FLAG': 'VARCHAR',
          'S_FLAG': 'VARCHAR',
          'OBS_TIME': 'VARCHAR'
        }},
        null_padding=true,
        strict_mode=false
      )
      WHERE (Q_FLAG IS NULL OR TRIM(Q_FLAG) = '')
        AND DATA_VALUE IS NOT NULL
        AND DATA_VALUE != -9999
        AND ELEMENT IN ('TMAX', 'TMIN', 'TAVG', 'PRCP', 'SNOW', 'SNWD', 'AWND', 'RHAV', 'RHMN', 'RHMX')
        AND regexp_matches(DATE, '^{year_str}[0-9]{{4}}$')
        AND TRY_STRPTIME(DATE, '%Y%m%d') IS NOT NULL
    ),
    cleaned AS (
      SELECT
        TRIM(r.ID) AS station_id,
        r.DATE AS obs_date,
        SUBSTR(r.DATE, 1, 4) || '-' || SUBSTR(r.DATE, 5, 2) AS year_month,
        r.ELEMENT AS element,
        CASE
          WHEN r.ELEMENT IN ('TMAX', 'TMIN', 'TAVG', 'PRCP', 'AWND') THEN r.DATA_VALUE / 10.0
          ELSE CAST(r.DATA_VALUE AS DOUBLE)
        END AS val
      FROM raw r
      SEMI JOIN active_stations a
        ON TRIM(r.ID) = a.station_id
    ),
    bounded AS (
      SELECT station_id, obs_date, year_month, element, val
      FROM cleaned
      WHERE (element IN ('TMAX', 'TMIN', 'TAVG') AND val BETWEEN -100.0 AND 70.0)
         OR (element = 'PRCP' AND val BETWEEN 0.0 AND 2000.0)
         OR (element = 'SNOW' AND val BETWEEN 0.0 AND 3000.0)
         OR (element = 'SNWD' AND val BETWEEN 0.0 AND 15000.0)
         OR (element = 'AWND' AND val BETWEEN 0.0 AND 120.0)
         OR (element IN ('RHAV', 'RHMN', 'RHMX') AND val BETWEEN 0.0 AND 100.0)
    ),
    station_pivoted AS (
      SELECT
        station_id,
        obs_date,
        year_month,
        MAX(CASE WHEN element = 'TMAX' THEN val END) AS tmax_raw,
        MIN(CASE WHEN element = 'TMIN' THEN val END) AS tmin_raw,
        AVG(CASE WHEN element = 'TAVG' THEN val END) AS tavg_raw,
        AVG(CASE WHEN element = 'PRCP' THEN val END) AS prcp,
        AVG(CASE WHEN element = 'SNOW' THEN val END) AS snow,
        AVG(CASE WHEN element = 'SNWD' THEN val END) AS snwd,
        AVG(CASE WHEN element = 'AWND' THEN val END) AS awnd,
        AVG(CASE WHEN element = 'RHAV' THEN val END) AS rhav,
        MIN(CASE WHEN element = 'RHMN' THEN val END) AS rhmn,
        MAX(CASE WHEN element = 'RHMX' THEN val END) AS rhmx
      FROM bounded
      GROUP BY station_id, obs_date, year_month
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
      snow,
      snwd,
      awnd,
      COALESCE(rhmn, rhav) AS rh_min,
      COALESCE(rhmx, rhav) AS rh_max,
      COALESCE(
        rhav,
        CASE
          WHEN rhmn IS NOT NULL AND rhmx IS NOT NULL AND rhmx >= rhmn
          THEN (rhmn + rhmx) / 2.0
        END
      ) AS rh_mean
    FROM station_pivoted
    """)

    # 3. Process place-hash buckets to keep join hash tables small in RAM.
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
      humidity_mean DOUBLE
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
            sd.awnd,
            sd.rh_min,
            sd.rh_max,
            sd.rh_mean
          FROM station_daily sd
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
            MIN(awnd) AS awnd_min,
            MAX(awnd) AS awnd_max,
            SUM(awnd) AS awnd_sum,
            COUNT(awnd) AS awnd_cnt,
            MIN(rh_min) AS rh_min,
            MAX(rh_max) AS rh_max,
            SUM(rh_mean) AS rh_sum,
            COUNT(rh_mean) AS rh_cnt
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
            MIN(awnd_min) AS wind_speed_min,
            MAX(awnd_max) AS wind_speed_max,
            SUM(awnd_sum) AS awnd_sum,
            SUM(awnd_cnt) AS awnd_cnt,
            MIN(rh_min) AS humidity_min,
            MAX(rh_max) AS humidity_max,
            SUM(rh_sum) / NULLIF(SUM(rh_cnt), 0) AS humidity_mean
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
            ROUND(awnd_sum / NULLIF(awnd_cnt, 0), 4) AS wind_speed_mean,
            ROUND(humidity_min, 4) AS humidity_min,
            ROUND(humidity_max, 4) AS humidity_max,
            ROUND(humidity_mean, 4) AS humidity_mean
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
            ROUND(CASE WHEN COUNT(CASE WHEN awnd_cnt > 0 THEN 1 END) = 12 THEN SUM(awnd_sum) / SUM(awnd_cnt) END, 4) AS wind_speed_mean,
            CAST(NULL AS DOUBLE) AS humidity_min,
            CAST(NULL AS DOUBLE) AS humidity_max,
            CAST(NULL AS DOUBLE) AS humidity_mean
          FROM monthly_stats
          GROUP BY place_dcid
          HAVING COUNT(temp_min) = 12
             OR COUNT(temp_max) = 12
             OR COUNT(CASE WHEN tavg_cnt > 0 THEN 1 END) = 12
             OR COUNT(precip_sum) = 12
             OR COUNT(snowfall_sum) = 12
             OR COUNT(snow_depth_max) = 12
             OR COUNT(CASE WHEN snwd_cnt > 0 THEN 1 END) = 12
             OR COUNT(CASE WHEN awnd_cnt > 0 THEN 1 END) = 12
        )
        SELECT * FROM monthly_rows
        UNION ALL
        SELECT * FROM annual_rows
        """)

    con.execute(f"""
    COPY (
      SELECT *
      FROM year_agg_rows
      WHERE temp_min IS NOT NULL
         OR temp_max IS NOT NULL
         OR temp_mean IS NOT NULL
         OR rainfall_min IS NOT NULL
         OR rainfall_max IS NOT NULL
         OR rainfall_mean IS NOT NULL
         OR precip_sum IS NOT NULL
         OR snowfall_min IS NOT NULL
         OR snowfall_max IS NOT NULL
         OR snowfall_mean IS NOT NULL
         OR snowfall_sum IS NOT NULL
         OR snow_depth_min IS NOT NULL
         OR snow_depth_max IS NOT NULL
         OR snow_depth_mean IS NOT NULL
         OR wind_speed_min IS NOT NULL
         OR wind_speed_max IS NOT NULL
         OR wind_speed_mean IS NOT NULL
         OR humidity_min IS NOT NULL
         OR humidity_max IS NOT NULL
         OR humidity_mean IS NOT NULL
    ) TO {out_tmp_sql} (FORMAT PARQUET, COMPRESSION ZSTD)
    """)
    os.replace(out_tmp, out_parquet)
    row_count = int(
        con.execute(
            f'SELECT COUNT(*) FROM read_parquet({_sql_quote(out_parquet)})').
        fetchone()[0])
    logging.info('Year %s produced %d monthly/annual place rows.', year_str,
                 row_count)
    return row_count


def _write_sharded_csvs(
    con: duckdb.DuckDBPyConnection,
    parquet_files: list[str],
    output_dir: str,
    num_shards: int,
    parts_per_shard: int = 4,
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """Writes long-form place-hashed multi-part CSV shards and returns counts."""
    if num_shards <= 0:
        raise ValueError(f'num_shards must be > 0, got: {num_shards}')
    if parts_per_shard <= 0:
        raise ValueError(f'parts_per_shard must be > 0, got: {parts_per_shard}')
    if not parquet_files:
        raise ValueError('No yearly Parquet files were generated.')

    os.makedirs(output_dir, exist_ok=True)
    # Remove any pre-existing shard CSVs to avoid stale extra shards/parts.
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
        list(METRIC_SPECS),
    )

    sources_sql = '[' + ', '.join(_sql_quote(p) for p in parquet_files) + ']'
    metric_cols_sql = ', '.join(_METRIC_COLUMNS)

    count_exprs = ', '.join(f'COUNT({col}) AS {col}' for col in _METRIC_COLUMNS)
    metric_row = con.execute(
        f'SELECT {count_exprs} FROM read_parquet({sources_sql})').fetchone()
    metric_counts = {
        col: int(val) for col, val in zip(_METRIC_COLUMNS, metric_row)
    }

    part_count_expr = ' + '.join(f'COUNT({col})' for col in _METRIC_COLUMNS)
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
            tmp_sql = _sql_quote(tmp_path)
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


def run_pipeline(
    input_dir: str,
    output_dir: str,
    places_file: str,
    start_year: int = 2024,
    end_year: int = 0,
    num_shards: int = 8,
    parts_per_shard: int = 4,
    radius_km: float = 50.0,
    max_missing_days_per_month: int = 3,
    place_filter_spec: str = '',
    output_counters: str = '',
    temp_dir: str = '',
) -> dict:
    """Executes spatial index construction, yearly DuckDB aggregation, and CSV sharding."""
    current_year = datetime.now(timezone.utc).year
    resolved_end = current_year if end_year == 0 else end_year
    if resolved_end < start_year:
        raise ValueError(
            f'end_year ({resolved_end}) must be >= start_year ({start_year}).')

    stations_path = os.path.join(input_dir, 'ghcnd-stations.txt')
    stations_df = spatial_index.parse_ghcnd_stations(stations_path)
    place_filter = _load_place_filter(place_filter_spec)
    places_df = spatial_index.load_places(places_file,
                                          place_filter=place_filter)

    def _execute_in_workdir(workdir: str) -> dict:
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

        db_path = os.path.join(workdir, 'weather.duckdb')
        con = duckdb.connect(database=db_path)
        yearly_counts: dict[str, int] = {}
        yearly_parquets: list[str] = []
        try:
            for year in range(start_year, resolved_end + 1):
                csv_gz = os.path.join(input_dir, f'{year}.csv.gz')
                out_pq = os.path.join(workdir, f'weather_{year}.parquet')
                cnt = process_year(
                    con=con,
                    year=year,
                    csv_gz_path=csv_gz,
                    station_places_parquet=s2p_parquet,
                    max_missing_days_per_month=max_missing_days_per_month,
                    out_parquet=out_pq,
                )
                yearly_counts[str(year)] = cnt
                if cnt > 0:
                    yearly_parquets.append(out_pq)

            if not yearly_parquets:
                raise RuntimeError(
                    f'No weather observations produced across {start_year}..{resolved_end}.'
                )

            shard_counts, part_counts, metric_counts = _write_sharded_csvs(
                con=con,
                parquet_files=yearly_parquets,
                output_dir=output_dir,
                num_shards=num_shards,
                parts_per_shard=parts_per_shard,
            )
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

        if output_counters:
            os.makedirs(os.path.dirname(os.path.abspath(output_counters)),
                        exist_ok=True)
            tmp_counters = f'{output_counters}.tmp'
            with open(tmp_counters, 'w', encoding='utf-8') as f:
                json.dump(summary, f, indent=2, sort_keys=True)
            os.replace(tmp_counters, output_counters)
            logging.info('Wrote processing counters to %s', output_counters)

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
        place_filter_spec=_FLAGS.place_filter,
        output_counters=_FLAGS.output_counters,
        temp_dir=_FLAGS.temp_dir,
    )
    logging.info(
        'Completed GHCN-Daily processing (%d total observations across %d shards / %d part files).',
        summary['total_observations'],
        len(summary['shard_rows']),
        len(summary['part_rows']),
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
