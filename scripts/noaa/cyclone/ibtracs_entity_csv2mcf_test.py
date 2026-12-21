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
"""Tests for ibtracs_entity_csv2mcf."""

import csv
import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.append(_SCRIPT_DIR)

import ibtracs_entity_csv2mcf
import ibtracs_utils

_CSV = os.path.join(_SCRIPT_DIR, "test_data", "ibtracs_all_test.csv")
_MCF = os.path.join(_SCRIPT_DIR, "test_data", "ibtracs_entity_expected.mcf")


class IbtracsEntityCsv2McfTest(unittest.TestCase):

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
            with ibtracs_entity_csv2mcf.Processor(_CSV, out_path,
                                                  self.resolver) as proc:
                proc.process_file()

            with open(out_path, "r",
                      encoding="utf-8") as out, open(_MCF,
                                                     "r",
                                                     encoding="utf-8") as exp:
                expected_mcf = exp.read()
                actual_mcf = out.read()
                self.assertEqual(expected_mcf, actual_mcf)

    def test_longitude_wrap_zero_coords_and_missing_pressure(self):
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
            # Units row (skipped by Processor)
            make_row(SID=" "),
            # Storm 1: first storm with missing pressure, equator/antimeridian
            # first recorded coord (0.0, 190.0 -> -170.0), and equator landfall
            # (0.0, 0.0) followed by another landfall (5.0, 10.0).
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
                LAT="5.0",
                LON="10.0",
                TRACK_TYPE="main",
                DIST2LAND="0",
                WMO_WIND="45",
            ),
            # Storm 2: no landfall; first recorded at (0.0, 190.0 -> -170.0)
            # must not be overwritten by second point (12.0, 195.0).
            make_row(
                SID="2020002S00190",
                BASIN="SP",
                SUBBASIN="MM",
                NAME="BETA",
                ISO_TIME="2020-02-01 00:00:00",
                NATURE="TS",
                LAT="0.0",
                LON="190.0",
                TRACK_TYPE="main",
                DIST2LAND="200",
                WMO_WIND="35",
                WMO_PRES="995",
            ),
            make_row(
                SID="2020002S00190",
                BASIN="SP",
                SUBBASIN="MM",
                NAME="BETA",
                ISO_TIME="2020-02-01 06:00:00",
                NATURE="TS",
                LAT="12.0",
                LON="195.0",
                TRACK_TYPE="main",
                DIST2LAND="150",
                WMO_WIND="45",
                WMO_PRES="990",
            ),
        ]

        with tempfile.TemporaryDirectory() as tmp_dir:
            in_path = os.path.join(tmp_dir, "edge_cases.csv")
            out_path = os.path.join(tmp_dir, "actual.mcf")
            with open(in_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)

            with ibtracs_entity_csv2mcf.Processor(in_path, out_path,
                                                  self.resolver) as proc:
                proc.process_file()

            with open(out_path, "r", encoding="utf-8") as f:
                actual_mcf = f.read()

        self.assertNotIn("minPressure: [Millibar 1000000]", actual_mcf)
        self.assertIn("location: [LatLong 0.0 0.0]", actual_mcf)
        self.assertIn("location: [LatLong 0.0 -170.0]", actual_mcf)
        self.assertIn("minPressure: [Millibar 990]", actual_mcf)
        self.resolver.prefetch.assert_called_once_with([(0.0, 0.0),
                                                        (5.0, 10.0)])

    def test_north_atlantic_basin_subbasin_mapping(self):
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

        cases = [
            ("2020010N15285", "NA", "CS", "CARIB", "CaribbeanSea"),
            ("2020011N25270", "NA", "GM", "GULF", "GulfOfMexico"),
            ("2020012N30300", "NA", "NA", "NOT_NAMED", "NorthAtlantic"),
            ("2020013N32310", "NA", "MM", "LEGACY", "NorthAtlantic"),
        ]
        rows = [make_row(SID=" ")]
        for sid, basin, subbasin, name, _ in cases:
            rows.append(
                make_row(
                    SID=sid,
                    BASIN=basin,
                    SUBBASIN=subbasin,
                    NAME=name,
                    ISO_TIME="2020-08-01 00:00:00",
                    NATURE="TS",
                    LAT="20.0",
                    LON="-70.0",
                    TRACK_TYPE="main",
                    DIST2LAND="500",
                    WMO_WIND="65",
                    WMO_PRES="985",
                ))

        with tempfile.TemporaryDirectory() as tmp_dir:
            in_path = os.path.join(tmp_dir, "na_basins.csv")
            out_path = os.path.join(tmp_dir, "actual.mcf")
            with open(in_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)

            with ibtracs_entity_csv2mcf.Processor(in_path, out_path,
                                                  self.resolver) as proc:
                proc.process_file()

            with open(out_path, "r", encoding="utf-8") as f:
                actual_mcf = f.read()

        for sid, _, _, name, expected_basin in cases:
            self.assertIn(f"dcid:oceanicBasin/{expected_basin}", actual_mcf)
            if name == "NOT_NAMED":
                self.assertIn(
                    f'name: "Unnamed {expected_basin} Cyclone ({sid})"',
                    actual_mcf)


if __name__ == "__main__":
    unittest.main()
