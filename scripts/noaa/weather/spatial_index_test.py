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
"""Unit tests for spatial_index.py."""

import os
import sys
import tempfile
import unittest

import pandas as pd

_REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather import spatial_index

_SAMPLE_STATIONS = """\
USW00094846  41.9950  -87.9336  201.8 IL CHICAGO OHARE INTL AP
USC00110338  41.8781  -87.6298  182.0 IL CHICAGO LOOP
USW00014819  41.7861  -87.7522  186.5 IL CHICAGO MIDWAY AP
USW00024229  45.5958 -122.6092    5.8 OR PORTLAND INTL AP
BAD00000001  99.0000  -80.0000   10.0 XX INVALID LAT
ZERO0000001   0.0000    0.0000    0.0 XX ZERO ISLAND
"""

_SAMPLE_PLACES = """place_dcid,latitude,longitude
geoId/17031,41.8337,-87.8968
geoId/4159000,45.5152,-122.6784
"""


class SpatialIndexTest(unittest.TestCase):

    def test_parse_ghcnd_stations_filters_invalid_and_zero_island(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stations_path = os.path.join(tmpdir, 'stations.txt')
            with open(stations_path, 'w', encoding='utf-8') as f:
                f.write(_SAMPLE_STATIONS)
            df = spatial_index.parse_ghcnd_stations(stations_path)
        self.assertEqual(
            set(df['station_id']),
            {'USW00094846', 'USC00110338', 'USW00014819', 'USW00024229'},
        )

    def test_parse_ghcnd_stations_raises_on_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            empty_path = os.path.join(tmpdir, 'empty.txt')
            with open(empty_path, 'w', encoding='utf-8') as f:
                f.write('BAD00000001  99.0000  -80.0000   10.0\n')
            with self.assertRaises(ValueError):
                spatial_index.parse_ghcnd_stations(empty_path)

    def test_merge_station_frames_dedup_and_bounds(self):
        f1 = pd.DataFrame(
            [
                ('ST1', 41.0, -87.0),
                ('BAD', 95.0, -87.0),
                ('ZERO', 0.0, 0.0),
            ],
            columns=['station_id', 'latitude', 'longitude'],
        )
        f2 = pd.DataFrame(
            [
                ('ST1', 42.0, -88.0),
                ('ST2', 45.5, -122.6),
            ],
            columns=['station_id', 'latitude', 'longitude'],
        )
        merged = spatial_index.merge_station_frames([f1, f2])
        self.assertEqual(list(merged['station_id']), ['ST1', 'ST2'])
        # keep='first' preserves f1 coordinates for ST1.
        self.assertAlmostEqual(
            float(merged.loc[merged['station_id'] == 'ST1',
                             'latitude'].iloc[0]), 41.0)

    def test_build_station_to_places_respects_50km_boundary(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stations_path = os.path.join(tmpdir, 'stations.txt')
            places_path = os.path.join(tmpdir, 'places.csv')
            with open(stations_path, 'w', encoding='utf-8') as f:
                f.write(_SAMPLE_STATIONS)
            with open(places_path, 'w', encoding='utf-8') as f:
                f.write(_SAMPLE_PLACES)
            stations_df = spatial_index.parse_ghcnd_stations(stations_path)
            places_df = spatial_index.load_places(places_path)

            out_pq = os.path.join(tmpdir, 's2p.parquet')
            s2p = spatial_index.build_station_to_places(
                stations_df,
                places_df,
                radius_km=50.0,
                output_parquet=out_pq,
            )
            self.assertTrue(os.path.exists(out_pq))
            pairs = set(zip(s2p['station_id'], s2p['place_dcid']))
            self.assertEqual(
                pairs,
                {
                    ('USW00094846', 'geoId/17031'),
                    ('USC00110338', 'geoId/17031'),
                    ('USW00014819', 'geoId/17031'),
                    ('USW00024229', 'geoId/4159000'),
                },
            )

    def test_strict_chord_threshold_49_9_vs_50_1_km(self):
        # 1 deg latitude ~ 111.195 km; 0.4488 deg ~ 49.90 km, 0.4506 deg ~ 50.10 km.
        stations_df = pd.DataFrame(
            [
                ('ST_IN', 0.4488, 10.0),
                ('ST_OUT', 0.4506, 10.0),
            ],
            columns=['station_id', 'latitude', 'longitude'])
        places_df = pd.DataFrame(
            [
                ('geoId/TEST', 0.0, 10.0),
            ],
            columns=['place_dcid', 'latitude', 'longitude'])

        s2p = spatial_index.build_station_to_places(stations_df,
                                                    places_df,
                                                    radius_km=50.0)
        self.assertEqual(list(s2p['station_id']), ['ST_IN'])


if __name__ == '__main__':
    unittest.main()
