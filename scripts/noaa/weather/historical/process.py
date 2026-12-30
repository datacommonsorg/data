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
import os
import sys
import tempfile

from absl import app
from absl import flags
from absl import logging
import duckdb

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather import spatial_index
from scripts.noaa.weather import weather_aggregator
from util import log_util

CSV_COLUMNS = weather_aggregator.CSV_COLUMNS
METRIC_SPECS = weather_aggregator.METRIC_SPECS[:20]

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
        'Number of deterministic sub-part CSV files emitted per shard for parallel genmcf.',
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


def _load_ghcn_station_daily(
    con: duckdb.DuckDBPyConnection,
    year: int,
    csv_gz_path: str,
    station_places_parquet: str,
) -> None:
    """Loads one GHCN-Daily YYYY.csv.gz into canonical temp table `station_daily`."""
    year_str = f'{year:04d}'
    csv_sql = weather_aggregator.sql_quote(csv_gz_path)
    s2p_sql = weather_aggregator.sql_quote(station_places_parquet)

    con.execute(f"""
    CREATE OR REPLACE TEMP TABLE station_daily AS
    WITH active_stations AS (
      SELECT DISTINCT station_id FROM read_parquet({s2p_sql})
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
      awnd AS wind_min,
      awnd AS wind_max,
      awnd AS wind_mean,
      COALESCE(rhmn, rhav) AS rh_min,
      COALESCE(rhmx, rhav) AS rh_max,
      COALESCE(
        rhav,
        CASE
          WHEN rhmn IS NOT NULL AND rhmx IS NOT NULL AND rhmx >= rhmn
          THEN (rhmn + rhmx) / 2.0
        END
      ) AS rh_mean,
      CAST(NULL AS DOUBLE) AS pres_min,
      CAST(NULL AS DOUBLE) AS pres_max,
      CAST(NULL AS DOUBLE) AS pres_mean,
      CAST(NULL AS DOUBLE) AS vis_min,
      CAST(NULL AS DOUBLE) AS vis_max,
      CAST(NULL AS DOUBLE) AS vis_mean
    FROM station_pivoted
    """)


def process_year(
    con: duckdb.DuckDBPyConnection,
    year: int,
    csv_gz_path: str,
    station_places_parquet: str,
    max_missing_days_per_month: int,
    out_parquet: str,
    num_buckets: int = weather_aggregator.DEFAULT_JOIN_BUCKETS,
) -> int:
    """Processes one GHCN-Daily YYYY.csv.gz archive into monthly & annual Parquet."""
    if not os.path.exists(csv_gz_path):
        raise FileNotFoundError(
            f'GHCN-Daily archive not found for {year}: {csv_gz_path}')
    _load_ghcn_station_daily(con, year, csv_gz_path, station_places_parquet)
    return weather_aggregator.aggregate_station_daily_year(
        con=con,
        year=year,
        station_daily_table='station_daily',
        station_places_parquet=station_places_parquet,
        max_missing_days_per_month=max_missing_days_per_month,
        out_parquet=out_parquet,
        num_buckets=num_buckets,
    )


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
    place_filter = weather_aggregator.load_place_filter(place_filter_spec)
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
