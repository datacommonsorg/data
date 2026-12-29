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
"""Unit tests for process.py."""

import glob
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest

import pandas as pd

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)

import process


def _load_long_csvs(output_dir: str) -> pd.DataFrame:
    paths = sorted(
        glob.glob(os.path.join(output_dir, 'weather_shard_*_part_*.csv')))
    frames = [pd.read_csv(p, dtype={'date': str}) for p in paths]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _lookup_obs(
    df: pd.DataFrame,
    dcid: str,
    date: str,
    observation_period: str,
    variable_measured: str,
) -> pd.Series | None:
    sub = df[(df['dcid'] == dcid) & (df['date'] == date) &
             (df['observation_period'] == observation_period) &
             (df['variable_measured'] == variable_measured)]
    if sub.empty:
        return None
    return sub.iloc[0]


class ProcessTest(unittest.TestCase):

    def test_monthly_processing_spatial_sum_and_qc_filtering(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_dir = os.path.join(tmpdir, 'input_files')
            output_dir = os.path.join(tmpdir, 'output')
            counters_path = os.path.join(output_dir, 'counters.json')
            os.makedirs(input_dir, exist_ok=True)

            shutil.copyfile(
                os.path.join(_TEST_DIR, 'test_data', 'stations_sample.txt'),
                os.path.join(input_dir, 'ghcnd-stations.txt'),
            )
            with open(
                    os.path.join(_TEST_DIR, 'test_data', '2024_sample.csv'),
                    'rb',
            ) as src, gzip.open(os.path.join(input_dir, '2024.csv.gz'),
                                'wb') as dst:
                shutil.copyfileobj(src, dst)

            places_csv = os.path.join(_TEST_DIR, 'test_data',
                                      'places_sample.csv')

            summary = process.run_pipeline(
                input_dir=input_dir,
                output_dir=output_dir,
                places_file=places_csv,
                start_year=2024,
                end_year=2024,
                num_shards=4,
                parts_per_shard=2,
                max_missing_days_per_month=3,
                output_counters=counters_path,
            )

            self.assertEqual(summary['total_place_period_rows'], 3)
            self.assertTrue(os.path.exists(counters_path))
            with open(counters_path, 'r', encoding='utf-8') as f:
                counters = json.load(f)
            self.assertEqual(counters['total_observations'],
                             summary['total_observations'])
            self.assertEqual(
                sum(counters['metric_observation_counts'].values()),
                counters['total_observations'],
            )
            self.assertEqual(len(counters['part_rows']), 8)

            df = _load_long_csvs(output_dir)
            self.assertEqual(tuple(df.columns), process.CSV_COLUMNS)
            self.assertEqual(len(df), summary['total_observations'])
            self.assertFalse(df.isna().any().any())

            # Cook County 2024-03: TAVG derived as (10 + 0) / 2 = 5.0; Q_FLAG='G' & -9999 dropped.
            expected_cook = [
                ('dcid:Min_Temperature', 'dcs:Celsius', 0.0),
                ('dcid:Max_Temperature', 'dcs:Celsius', 10.0),
                ('dcid:Mean_Temperature', 'dcs:Celsius', 5.0),
                ('dcid:Mean_Rainfall', 'dcs:MillimeterPerDay', 15.0),
                ('dcid:Mean_Snowfall', 'dcs:MillimeterPerDay', 25.0),
                ('dcid:Mean_SnowDepth', 'dcs:Millimeter', 50.0),
                ('dcid:Mean_WindSpeed', 'dcs:MetersPerSecond', 4.5),
                ('dcid:Min_Humidity_RelativeHumidity', 'dcs:Percent', 40.0),
                ('dcid:Max_Humidity_RelativeHumidity', 'dcs:Percent', 80.0),
                ('dcid:Mean_Humidity_RelativeHumidity', 'dcs:Percent', 60.0),
            ]
            for statvar, unit, expected_val in expected_cook:
                row = _lookup_obs(df, 'geoId/17031', '2024-03', 'P1M', statvar)
                self.assertIsNotNone(row, f'Missing {statvar}')
                self.assertEqual(row['unit'], unit)
                self.assertAlmostEqual(float(row['value']), expected_val)

            # Cook County 2024-03 has incomplete days -> no Sum_Precipitation emitted.
            self.assertIsNone(
                _lookup_obs(df, 'geoId/17031', '2024-03', 'P1M',
                            'dcid:Sum_Precipitation'))

            # Portland 2024-01 (only 2 days): Mean_Rainfall=15.0, no Sum_Precipitation.
            pdx_jan_rain = _lookup_obs(df, 'geoId/4159000', '2024-01', 'P1M',
                                       'dcid:Mean_Rainfall')
            self.assertAlmostEqual(float(pdx_jan_rain['value']), 15.0)
            self.assertEqual(pdx_jan_rain['unit'], 'dcs:MillimeterPerDay')
            self.assertIsNone(
                _lookup_obs(df, 'geoId/4159000', '2024-01', 'P1M',
                            'dcid:Sum_Precipitation'))

            # Portland 2024-02 (26 days in leap year 2024 >= 29 - 3 = 26): Sum_Precipitation=26.0.
            pdx_feb_rain = _lookup_obs(df, 'geoId/4159000', '2024-02', 'P1M',
                                       'dcid:Mean_Rainfall')
            pdx_feb_sum = _lookup_obs(df, 'geoId/4159000', '2024-02', 'P1M',
                                      'dcid:Sum_Precipitation')
            self.assertAlmostEqual(float(pdx_feb_rain['value']), 1.0)
            self.assertAlmostEqual(float(pdx_feb_sum['value']), 26.0)
            self.assertEqual(pdx_feb_sum['unit'], 'dcs:Millimeter')

            # Incomplete year -> no P1Y rows.
            self.assertTrue(df[df['observation_period'] == 'P1Y'].empty)

            # Re-running produces identical shard & part placement.
            output_dir2 = os.path.join(tmpdir, 'output2')
            summary2 = process.run_pipeline(
                input_dir=input_dir,
                output_dir=output_dir2,
                places_file=places_csv,
                start_year=2024,
                end_year=2024,
                num_shards=4,
                parts_per_shard=2,
                max_missing_days_per_month=3,
            )
            self.assertEqual(summary['part_rows'], summary2['part_rows'])

    def test_annual_p1y_requires_12_complete_months_and_no_double_counting(
            self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_dir = os.path.join(tmpdir, 'input_files')
            output_dir = os.path.join(tmpdir, 'output')
            os.makedirs(input_dir, exist_ok=True)

            shutil.copyfile(
                os.path.join(_TEST_DIR, 'test_data', 'stations_sample.txt'),
                os.path.join(input_dir, 'ghcnd-stations.txt'),
            )
            # Generate 28 days for every month 1..12 in 2023 across two Cook County stations
            # (10.0 mm and 20.0 mm -> daily spatial mean 15.0 mm/day, avoiding double counting).
            rows = []
            for month in range(1, 13):
                for day in range(1, 29):
                    d_str = f'2023{month:02d}{day:02d}'
                    rows.append(f'USW00094846,{d_str},PRCP,100,,,W,2400\n')
                    rows.append(f'USC00110338,{d_str},PRCP,200,,,7,0800\n')
                    rows.append(f'USW00094846,{d_str},TMAX,200,,,W,2400\n')
                    rows.append(f'USW00094846,{d_str},TMIN,100,,,W,2400\n')
            with gzip.open(os.path.join(input_dir, '2023.csv.gz'), 'wb') as gz:
                gz.write(''.join(rows).encode('utf-8'))

            summary = process.run_pipeline(
                input_dir=input_dir,
                output_dir=output_dir,
                places_file=os.path.join(_TEST_DIR, 'test_data',
                                         'places_sample.csv'),
                start_year=2023,
                end_year=2023,
                num_shards=2,
                parts_per_shard=2,
                max_missing_days_per_month=3,
                place_filter_spec='geoId/17031',
            )
            self.assertEqual(summary['total_place_period_rows'], 13)

            df = _load_long_csvs(output_dir)
            self.assertFalse(df.isna().any().any())

            # 12 months * 28 days * 15.0 mm/day = 5040.0 mm (NOT 10080.0 from 2 stations).
            annual_precip = _lookup_obs(df, 'geoId/17031', '2023', 'P1Y',
                                        'dcid:Sum_Precipitation')
            annual_temp = _lookup_obs(df, 'geoId/17031', '2023', 'P1Y',
                                      'dcid:Mean_Temperature')
            self.assertAlmostEqual(float(annual_precip['value']), 5040.0)
            self.assertEqual(annual_precip['unit'], 'dcs:Millimeter')
            self.assertAlmostEqual(float(annual_temp['value']), 15.0)
            self.assertEqual(annual_temp['unit'], 'dcs:Celsius')
            self.assertIsNone(
                _lookup_obs(df, 'geoId/17031', '2023', 'P1Y',
                            'dcid:Mean_Rainfall'))


if __name__ == '__main__':
    unittest.main()
