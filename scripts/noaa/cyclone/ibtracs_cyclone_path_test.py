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
"""Tests for ibtracs_cyclone_path."""

import json
import os
import sys
import tempfile
import unittest

import geopandas as gpd
import pandas as pd

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.append(_SCRIPT_DIR)

import ibtracs_cyclone_path

_GEOJSON_PATH = os.path.join(_SCRIPT_DIR, "test_data", "cyclone_paths.geojson")
_EXPECTED_CSV_PATH = os.path.join(_SCRIPT_DIR, "test_data",
                                  "cyclone_paths_expected.csv")


class IbtracsCyclonePathTest(unittest.TestCase):

    def test_extract_geojsons(self):
        geo_df = gpd.GeoDataFrame(gpd.read_file(_GEOJSON_PATH))
        expected = pd.read_csv(
            _EXPECTED_CSV_PATH,
            names=["SID", "geojson"],
            index_col=False,
            dtype={"SID": object},
        )
        actual = ibtracs_cyclone_path.extract_geojsons(geo_df)
        self.assertEqual(list(actual["SID"]), list(expected["SID"]))
        for actual_gj_str, expected_gj_str in zip(actual["geojson"],
                                                  expected["geojson"],
                                                  strict=True):
            # extract_geojsons double-serializes the GeoJSON geometry string.
            # The first json.loads() parses the GeoJSON string, the second
            # parses the geometry string.
            actual_gj = json.loads(json.loads(actual_gj_str))
            expected_gj = json.loads(expected_gj_str)
            self.assertEqual(actual_gj["type"], expected_gj["type"])
            self.assertEqual(len(actual_gj["coordinates"]),
                             len(expected_gj["coordinates"]))
            for act_line, exp_line in zip(actual_gj["coordinates"],
                                          expected_gj["coordinates"],
                                          strict=True):
                self.assertEqual(len(act_line), len(exp_line))
                for act_pt, exp_pt in zip(act_line, exp_line, strict=True):
                    self.assertAlmostEqual(act_pt[0], exp_pt[0], places=5)
                    self.assertAlmostEqual(act_pt[1], exp_pt[1], places=5)

    def test_process_prefixes_dcid(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_csv = os.path.join(tmp_dir, "cyclone_path.csv")
            ibtracs_cyclone_path.process(_GEOJSON_PATH, out_csv)
            df = pd.read_csv(out_csv, escapechar="\\")
            self.assertEqual(list(df["SID"]),
                             ["cyclone/ibtracs_1", "cyclone/ibtracs_2"])


if __name__ == "__main__":
    unittest.main()
