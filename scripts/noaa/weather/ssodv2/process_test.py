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
"""Unit tests for scripts/noaa/weather/ssodv2/process.py."""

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

from scripts.noaa.weather.ssodv2 import process

_HEADER = (
    'STATION,Station_name,DATE,Year,Month,Day,LATITUDE,LONGITUDE,ELEVATION,'
    'mean_temperature,mean_temperature_Measurement_Code,'
    'mean_dew_point_temperature,mean_dew_point_temperature_Measurement_Code,'
    'mean_sea_level_pressure,mean_sea_level_pressure_Measurement_Code,'
    'mean_station_level_pressure,mean_station_level_pressure_Measurement_Code,'
    'mean_visibility,mean_visibility_Measurement_Code,'
    'mean_wind_speed,mean_wind_speed_Measurement_Code,'
    'max_wind_speed,max_wind_gust,max_temperature,max_temperature_Measurement_Code,'
    'min_temperature,min_temperature_Measurement_Code,'
    'total_precipitation,total_precipitation_Measurement_Code,'
    'snow_depth,observed_pres_wx\n')


def _lookup(df: pd.DataFrame, dcid: str, date: str, period: str,
            sv: str) -> pd.Series | None:
    sub = df[(df['dcid'] == dcid) & (df['date'] == date) &
             (df['observation_period'] == period) &
             (df['variable_measured'] == sv)]
    return None if sub.empty else sub.iloc[0]


class Ssodv2ProcessTest(unittest.TestCase):

    def test_extracts_sea_level_pressure_visibility_and_rejects_sentinels(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_dir = os.path.join(tmpdir, 'input_files')
            output_dir = os.path.join(tmpdir, 'output')
            counters_path = os.path.join(output_dir, 'counters.json')
            os.makedirs(input_dir, exist_ok=True)

            # Day 1 valid sea-level pressure (1012.5 hPa), station pressure (828.0 ignored!).
            # Day 2 has -9999.9 sentinels and out-of-bounds temp (92.6).
            csv_text = _HEADER + (
                'USW00003017,DENVER INTL,2024-03-01,2024,3,1,39.8561,-104.6737,1655,'
                '5.0,24,0.0,24,1012.5,24,828.0,24,16.0,24,4.0,24,11.0,15.0,'
                '12.0,*, -2.0,*, 2.5,24, 25.0,000000\n'
                'USW00003017,DENVER INTL,2024-03-02,2024,3,2,39.8561,-104.6737,1655,'
                '-9999.9,0,-9999.9,0,-9999.9,0,825.0,24,-9999.9,0,-9999.9,0,'
                '-9999.9,-9999.9,92.6,*,-9999.9,0,-9999.9,I,-9999.9,000000\n')
            tar_path = os.path.join(input_dir, 'ssod_2024.tar.gz')
            with tarfile.open(tar_path, 'w:gz') as tf:
                data = csv_text.encode('utf-8')
                info = tarfile.TarInfo(name='./SSOD_USW00003017_2024.csv')
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))

            places_csv = os.path.join(tmpdir, 'places.csv')
            with open(places_csv, 'w', encoding='utf-8') as f:
                f.write('place_dcid,latitude,longitude\n'
                        'geoId/08031,39.7392,-104.9903\n')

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
            self.assertEqual(summary['stations_count'], 1)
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

            baro = _lookup(df, 'geoId/08031', '2024-03', 'P1M',
                           'dcid:Mean_BarometricPressure')
            vis = _lookup(df, 'geoId/08031', '2024-03', 'P1M',
                          'dcid:Mean_Visibility')
            ws_max = _lookup(df, 'geoId/08031', '2024-03', 'P1M',
                             'dcid:Max_WindSpeed')
            t_max = _lookup(df, 'geoId/08031', '2024-03', 'P1M',
                            'dcid:Max_Temperature')
            self.assertAlmostEqual(float(baro['value']), 1012.5)
            self.assertEqual(baro['unit'], 'dcs:Millibar')
            self.assertAlmostEqual(float(vis['value']), 16.0)
            self.assertEqual(vis['unit'], 'dcs:Kilometer')
            self.assertAlmostEqual(float(ws_max['value']), 11.0)
            self.assertAlmostEqual(float(t_max['value']), 12.0)
            # No snowfall or humidity in SSODv2.
            self.assertIsNone(
                _lookup(df, 'geoId/08031', '2024-03', 'P1M',
                        'dcid:Mean_Snowfall'))
            self.assertIsNone(
                _lookup(df, 'geoId/08031', '2024-03', 'P1M',
                        'dcid:Mean_Humidity_RelativeHumidity'))


if __name__ == '__main__':
    unittest.main()
