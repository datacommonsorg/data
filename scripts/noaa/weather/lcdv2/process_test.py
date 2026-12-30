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
"""Unit tests for scripts/noaa/weather/lcdv2/process.py."""

import glob
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest

import pandas as pd

_REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..',
                 '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather.lcdv2 import process

_HEADER = (
    'STATION,DATE,LATITUDE,LONGITUDE,REPORT_TYPE,'
    'HourlyDryBulbTemperature,HourlyRelativeHumidity,HourlySeaLevelPressure,'
    'HourlyVisibility,HourlyWindSpeed,'
    'DailyAverageDryBulbTemperature,DailyMaximumDryBulbTemperature,'
    'DailyMinimumDryBulbTemperature,DailyPrecipitation,DailySnowfall,'
    'DailySnowDepth,DailyAverageRelativeHumidity,DailyAverageSeaLevelPressure,'
    'DailyAverageWindSpeed,DailySustainedWindSpeed,DailyPeakWindSpeed\n')


def _lookup(df: pd.DataFrame, dcid: str, date: str, period: str,
            sv: str) -> pd.Series | None:
    sub = df[(df['dcid'] == dcid) & (df['date'] == date) &
             (df['observation_period'] == period) &
             (df['variable_measured'] == sv)]
    return None if sub.empty else sub.iloc[0]


class Lcdv2ProcessTest(unittest.TestCase):

    def test_combines_hourly_and_sod_filters_suspect_and_som(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_dir = os.path.join(tmpdir, 'input_files')
            output_dir = os.path.join(tmpdir, 'output')
            counters_path = os.path.join(output_dir, 'counters.json')
            os.makedirs(input_dir, exist_ok=True)

            # Inline station NOT listed in lcdv2-station-list.txt must still be indexed.
            # Includes corrupt RH=1374, suspect suffix '10.0s', SOM row (ignored), and 'T' trace.
            csv_text = _HEADER + (
                'NEW00000001,2024-03-01T06:00:00,41.9950,-87.9336,FM-15,'
                '2.0,40,1010.0,10.0,3.0,,,,,,,,,,,\n'
                'NEW00000001,2024-03-01T18:00:00,41.9950,-87.9336,FM-15,'
                '8.0,80,1020.0,16.0,7.0,,,,,,,,,,,\n'
                'NEW00000001,2024-03-01T19:00:00,41.9950,-87.9336,FM-12,'
                '10.0s,1374,1015.0s,999.0,5.0,,,,,,,,,,,\n'
                'NEW00000001,2024-03-01T23:59:00,41.9950,-87.9336,SOD,'
                ',,,,,5.0,9.0,1.0,5.2,T,25,60,1015.0,5.0,12.0,15.0\n'
                'NEW00000001,2024-03-31T23:59:00,41.9950,-87.9336,SOM,'
                ',,,,,99.0,99.0,-99.0,999.0,999.0,999,99,999.0,99.0,99.0,99.0\n'
            )
            tar_path = os.path.join(input_dir, 'lcd_2024.tar.gz')
            with tarfile.open(tar_path, 'w:gz') as tf:
                data = csv_text.encode('utf-8')
                info = tarfile.TarInfo(name='LCD_NEW00000001_2024.csv')
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))

            with open(
                    os.path.join(input_dir, 'lcdv2-station-list.txt'),
                    'w',
                    encoding='utf-8',
            ) as f:
                f.write('OLD00000001  30.0000  -90.0000   10.0 OLD STATION\n')

            places_csv = os.path.join(tmpdir, 'places.csv')
            with open(places_csv, 'w', encoding='utf-8') as f:
                f.write('place_dcid,latitude,longitude\n'
                        'geoId/17031,41.8337,-87.8968\n')

            summary = process.run_pipeline(
                input_dir=input_dir,
                output_dir=output_dir,
                places_file=places_csv,
                start_year=2024,
                end_year=2024,
                num_shards=2,
                parts_per_shard=2,
                output_counters=counters_path,
            )
            self.assertEqual(summary['stations_count'], 2)
            with open(counters_path, 'r', encoding='utf-8') as f:
                counters = json.load(f)
            self.assertEqual(counters['total_observations'],
                             summary['total_observations'])

            csvs = sorted(
                glob.glob(os.path.join(output_dir,
                                       'weather_shard_*_part_*.csv')))
            df = pd.concat([pd.read_csv(p, dtype={'date': str}) for p in csvs],
                           ignore_index=True)
            self.assertEqual(tuple(df.columns), process.CSV_COLUMNS)

            checks = [
                ('dcid:Min_Temperature', 'dcs:Celsius', 1.0),
                ('dcid:Max_Temperature', 'dcs:Celsius', 9.0),
                ('dcid:Mean_Temperature', 'dcs:Celsius', 5.0),
                ('dcid:Min_Humidity_RelativeHumidity', 'dcs:Percent', 40.0),
                ('dcid:Max_Humidity_RelativeHumidity', 'dcs:Percent', 80.0),
                ('dcid:Mean_Humidity_RelativeHumidity', 'dcs:Percent', 60.0),
                ('dcid:Min_BarometricPressure', 'dcs:Millibar', 1010.0),
                ('dcid:Max_BarometricPressure', 'dcs:Millibar', 1020.0),
                ('dcid:Mean_BarometricPressure', 'dcs:Millibar', 1015.0),
                ('dcid:Min_Visibility', 'dcs:Kilometer', 10.0),
                ('dcid:Max_Visibility', 'dcs:Kilometer', 16.0),
                ('dcid:Mean_Visibility', 'dcs:Kilometer', 13.0),
                ('dcid:Mean_Rainfall', 'dcs:MillimeterPerDay', 5.2),
                ('dcid:Mean_Snowfall', 'dcs:MillimeterPerDay', 0.0),
                ('dcid:Mean_SnowDepth', 'dcs:Millimeter', 25.0),
                ('dcid:Max_WindSpeed', 'dcs:MetersPerSecond', 15.0),
            ]
            for sv, unit, expected in checks:
                row = _lookup(df, 'geoId/17031', '2024-03', 'P1M', sv)
                self.assertIsNotNone(row, f'Missing {sv}')
                self.assertEqual(row['unit'], unit)
                self.assertAlmostEqual(float(row['value']), expected)


if __name__ == '__main__':
    unittest.main()
