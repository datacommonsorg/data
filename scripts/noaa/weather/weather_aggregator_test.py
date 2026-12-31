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
"""Unit tests for weather_aggregator.py."""

import glob
import io
import os
import sys
import tarfile
import tempfile
import unittest

import duckdb
import pandas as pd

_REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather import weather_aggregator


def _lookup(df: pd.DataFrame, dcid: str, date: str, period: str,
            sv: str) -> pd.Series | None:
    sub = df[(df['dcid'] == dcid) & (df['date'] == date) &
             (df['observation_period'] == period) &
             (df['variable_measured'] == sv)]
    return None if sub.empty else sub.iloc[0]


class WeatherAggregatorTest(unittest.TestCase):

    def test_iter_tar_gz_csv_batches_and_safe_names(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tar_path = os.path.join(tmpdir, 'sample.tar.gz')
            with tarfile.open(tar_path, 'w:gz') as tf:
                for name in ('../evil/a.csv', 'sub/b.csv', 'c.csv', 'skip.txt'):
                    data = b'col\n1\n'
                    info = tarfile.TarInfo(name=name)
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))

            batches = []
            for batch_dir, count in weather_aggregator.iter_tar_gz_csv_batches(
                    tar_path, batch_size=2):
                files = sorted(os.listdir(batch_dir))
                batches.append((count, files))
            self.assertEqual(batches, [(2, ['000000.csv', '000001.csv']),
                                       (1, ['000000.csv'])])

    def test_aggregates_pressure_visibility_humidity_and_annual(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            s2p_pq = os.path.join(tmpdir, 's2p.parquet')
            pd.DataFrame(
                [('S1', 'geoId/TEST'), ('S2', 'geoId/TEST')],
                columns=['station_id', 'place_dcid'],
            ).to_parquet(s2p_pq, index=False)

            rows = []
            for month in range(1, 13):
                for day in range(1, 29):
                    obs_date = f'2024-{month:02d}-{day:02d}'
                    ym = f'2024-{month:02d}'
                    rows.append(('S1', obs_date, ym, 10.0, 20.0, 15.0, 10.0,
                                 None, None, 2.0, 8.0, 5.0, 40.0, 80.0, 60.0,
                                 1005.0, 1015.0, 1010.0, 5.0, 20.0, 12.0))
                    rows.append(('S2', obs_date, ym, 12.0, 22.0, 17.0, 20.0,
                                 None, None, 3.0, 9.0, 6.0, 50.0, 90.0, 70.0,
                                 1007.0, 1017.0, 1012.0, 6.0, 22.0, 14.0))

            daily_df = pd.DataFrame(
                rows, columns=weather_aggregator.CANONICAL_STATION_DAILY_COLS)
            out_pq = os.path.join(tmpdir, 'year_2024.parquet')
            out_dir = os.path.join(tmpdir, 'out')

            con = duckdb.connect()
            try:
                con.register('daily_view', daily_df)
                cnt = weather_aggregator.aggregate_station_daily_year(
                    con=con,
                    year=2024,
                    station_daily_table='daily_view',
                    station_places_parquet=s2p_pq,
                    max_missing_days_per_month=3,
                    out_parquet=out_pq,
                )
                self.assertEqual(cnt, 13)
                shard_counts, part_counts, metric_counts = (
                    weather_aggregator.write_sharded_csvs(
                        con=con,
                        parquet_files=[out_pq],
                        output_dir=out_dir,
                        num_shards=2,
                        parts_per_shard=2,
                    ))
            finally:
                con.close()

            self.assertEqual(sum(shard_counts.values()),
                             sum(part_counts.values()))
            self.assertEqual(sum(metric_counts.values()),
                             sum(shard_counts.values()))
            self.assertIn('barometer_mean', metric_counts)
            self.assertIn('visibility_mean', metric_counts)
            self.assertIn('humidity_mean', metric_counts)
            self.assertNotIn('snowfall_mean', metric_counts)

            csvs = sorted(
                glob.glob(os.path.join(out_dir, 'weather_shard_*_part_*.csv')))
            df = pd.concat([pd.read_csv(p, dtype={'date': str}) for p in csvs],
                           ignore_index=True)
            self.assertEqual(tuple(df.columns), weather_aggregator.CSV_COLUMNS)

            baro = _lookup(df, 'geoId/TEST', '2024-03', 'P1M',
                           'dcid:Mean_BarometricPressure')
            vis = _lookup(df, 'geoId/TEST', '2024-03', 'P1M',
                          'dcid:Mean_Visibility')
            rh = _lookup(df, 'geoId/TEST', '2024-03', 'P1M',
                         'dcid:Mean_Humidity_RelativeHumidity')
            self.assertAlmostEqual(float(baro['value']), 1011.0)
            self.assertEqual(baro['unit'], 'dcs:Millibar')
            self.assertAlmostEqual(float(vis['value']), 13.0)
            self.assertEqual(vis['unit'], 'dcs:Kilometer')
            self.assertAlmostEqual(float(rh['value']), 65.0)
            self.assertEqual(rh['unit'], 'dcs:Percent')

            # Pressure/visibility/humidity are P1M-only (no P1Y rows).
            self.assertIsNone(
                _lookup(df, 'geoId/TEST', '2024', 'P1Y',
                        'dcid:Mean_BarometricPressure'))
            self.assertIsNone(
                _lookup(df, 'geoId/TEST', '2024', 'P1Y',
                        'dcid:Mean_Visibility'))
            # Annual Sum_Precipitation = 12 * 28 * 15.0 (spatial mean avoids double counting).
            p1y_precip = _lookup(df, 'geoId/TEST', '2024', 'P1Y',
                                 'dcid:Sum_Precipitation')
            self.assertAlmostEqual(float(p1y_precip['value']), 5040.0)


if __name__ == '__main__':
    unittest.main()
