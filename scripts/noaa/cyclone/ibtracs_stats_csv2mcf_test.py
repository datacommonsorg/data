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
"""Tests for ibtracs_stats_csv2mcf."""

import csv
import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.append(_SCRIPT_DIR)

import ibtracs_stats_csv2mcf
import ibtracs_utils

_CSV = os.path.join(_SCRIPT_DIR, "test_data", "ibtracs_all_test.csv")
_MCF = os.path.join(_SCRIPT_DIR, "test_data", "ibtracs_stats_expected.mcf")


class IbtracsStatsCsv2McfTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.resolver = mock.create_autospec(ibtracs_utils.PlaceResolver,
                                             instance=True)

        def side_effect(lat, lng):
            if (lat > 9 and lat < 9.3) and (lng > -90 and lng < -80):
                return ["country/PAN"]
            elif (lat > 10 and lat < 22) and (lng > -122 and lng < -110):
                return ["country/CRI"]
            else:
                return []

        self.resolver.resolve = side_effect

    def test_processor_csv_2_mcf(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = os.path.join(tmp_dir, "actual.mcf")
            with ibtracs_stats_csv2mcf.Processor(_CSV, out_path,
                                                 self.resolver) as proc:
                proc.process_file()
                proc.weather_event_yearly_counts()
                proc.weather_event_monthly_counts()

            with open(out_path, "r",
                      encoding="utf-8") as out, open(_MCF,
                                                     "r",
                                                     encoding="utf-8") as exp:
                expected_mcf = exp.read()
                actual_mcf = out.read()
                self.assertEqual(expected_mcf, actual_mcf)

    def test_longitude_wrap_and_zero_coords(self):
        agency_cols = [
            f"{a}_{suffix}" for a in ibtracs_utils._AGENCIES
            for suffix in ("WIND", "PRES")
        ]
        fieldnames = [
            "SID",
            "BASIN",
            "SUBBASIN",
            "NAME",
            "ISO_TIME",
            "NATURE",
            "LAT",
            "LON",
            "TRACK_TYPE",
            "DIST2LAND",
        ] + agency_cols

        def make_row(**overrides):
            row = {col: "" for col in fieldnames}
            row.update(overrides)
            return row

        rows = [
            make_row(SID=" "),
            make_row(
                SID="2020001S00190",
                BASIN="SP",
                SUBBASIN="MM",
                NAME="ALPHA",
                ISO_TIME="2020-01-01 00:00:00",
                NATURE="TS",
                LAT="0.0",
                LON="190.0",
                TRACK_TYPE="main",
                DIST2LAND="100",
                WMO_WIND="40",
            ),
            make_row(
                SID="2020001S00190",
                BASIN="SP",
                SUBBASIN="MM",
                NAME="ALPHA",
                ISO_TIME="2020-01-01 06:00:00",
                NATURE="TS",
                LAT="0.0",
                LON="0.0",
                TRACK_TYPE="main",
                DIST2LAND="0",
                WMO_WIND="50",
            ),
            make_row(
                SID="2020001S00190",
                BASIN="SP",
                SUBBASIN="MM",
                NAME="ALPHA",
                ISO_TIME="2020-01-01 12:00:00",
                NATURE="TS",
                LAT="1.0",
                LON="1.0",
                TRACK_TYPE="main",
                DIST2LAND="50",
                WMO_WIND="-99",
            ),
        ]

        with tempfile.TemporaryDirectory() as tmp_dir:
            in_path = os.path.join(tmp_dir, "edge_cases.csv")
            out_path = os.path.join(tmp_dir, "actual.mcf")
            with open(in_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)

            with ibtracs_stats_csv2mcf.Processor(in_path, out_path,
                                                 self.resolver) as proc:
                proc.process_file()
                proc.weather_event_yearly_counts()
                proc.weather_event_monthly_counts()

            with open(out_path, "r", encoding="utf-8") as f:
                actual_mcf = f.read()

        self.assertIn("value: [LatLong 0.0 -170.0]", actual_mcf)
        self.assertIn("value: [LatLong 0.0 0.0]", actual_mcf)
        self.assertNotIn("-99", actual_mcf)
        self.resolver.prefetch.assert_called_once_with([(0.0, 0.0)])


if __name__ == "__main__":
    unittest.main()
