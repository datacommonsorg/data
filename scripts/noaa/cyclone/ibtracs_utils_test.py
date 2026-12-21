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
"""Tests for ibtracs_utils."""

import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.append(_SCRIPT_DIR)

import ibtracs_utils


class IbtracsUtilsTest(unittest.TestCase):

    def test_replace_date(self):
        input_date = "1842-10-25 03:00:00"
        expected_date = "1842-10-25T03:00:00"
        actual_date = ibtracs_utils.reformat_date(input_date)
        self.assertEqual(expected_date, actual_date)

    def test_place_resolver_cache_read_and_write(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_path = os.path.join(tmp_dir, "cache.csv")
            with open(cache_path, "w", encoding="utf-8") as f:
                f.write("9.14992,-82.5001,country/PAN\n")

            resolver = ibtracs_utils.PlaceResolver(cache_file=cache_path,
                                                   cache_only=False)
            self.assertEqual(resolver.resolve(9.14992, -82.5001),
                             ["country/PAN"])

            with mock.patch.object(
                    ibtracs_utils.dc_api_wrapper,
                    "dc_api_resolve_latlng",
                    return_value={
                        "placeCoordinates": [{
                            "latitude":
                                15.5,
                            "longitude":
                                -85.0,
                            "placeDcids": [
                                "country/HND",
                                "zip/12345",
                                "wikidataId/Q4043",
                            ],
                            "places": [
                                {
                                    "dcid": "country/HND",
                                    "dominantType": "Country"
                                },
                                {
                                    "dcid":
                                        "zip/12345",
                                    "dominantType":
                                        "CensusZipCodeTabulationArea"
                                },
                                {
                                    "dcid": "wikidataId/Q4043",
                                    "dominantType": "AdministrativeArea1"
                                },
                            ],
                        }]
                    },
            ):
                resolved = resolver.resolve(15.5, -85.0)
                self.assertEqual(resolved, ["country/HND", "wikidataId/Q4043"])
                resolver.save_cache()

            resolver2 = ibtracs_utils.PlaceResolver(cache_file=cache_path,
                                                    cache_only=True)
            self.assertEqual(resolver2.resolve(15.5, -85.0),
                             ["country/HND", "wikidataId/Q4043"])

    def test_place_resolver_prefetch_and_concurrent_save(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_path = os.path.join(tmp_dir, "cache.csv")
            with open(cache_path, "w", encoding="utf-8") as f:
                f.write("9.14992,-82.5001,country/PAN\n")

            resolver = ibtracs_utils.PlaceResolver(cache_file=cache_path,
                                                   cache_only=False)
            with open(cache_path, "a", encoding="utf-8") as f:
                f.write("10.0,20.0,country/TCD\n")

            with mock.patch.object(
                    ibtracs_utils.dc_api_wrapper,
                    "dc_api_resolve_latlng",
                    return_value={
                        "placeCoordinates": [
                            {
                                "latitude":
                                    15.5,
                                "longitude":
                                    -85.0,
                                "places": [{
                                    "dcid": "country/HND",
                                    "dominantType": "Country",
                                }],
                            },
                            {
                                "latitude": 0.0,
                                "longitude": 0.0,
                                "places": [],
                            },
                        ]
                    },
            ) as mock_resolve:
                resolver.prefetch([(9.14992, -82.5001), (15.5, -85.0),
                                   (15.5, -85.0), (0.0, 0.0)])
                mock_resolve.assert_called_once_with(
                    [{
                        "latitude": 15.5,
                        "longitude": -85.0
                    }, {
                        "latitude": 0.0,
                        "longitude": 0.0
                    }],
                    return_v1_response=True,
                )
                self.assertEqual(resolver.resolve(0.0, 0.0), [])
                resolver.save_cache()

            reloaded = ibtracs_utils.PlaceResolver(cache_file=cache_path,
                                                   cache_only=True)
            self.assertEqual(reloaded.resolve(10.0, 20.0), ["country/TCD"])
            self.assertEqual(reloaded.resolve(15.5, -85.0), ["country/HND"])
            self.assertEqual(reloaded.resolve(0.0, 0.0), [])

    def test_place_resolver_read_error_propagates_and_preserves_cache(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_path = os.path.join(tmp_dir, "cache.csv")
            with open(cache_path, "w", encoding="utf-8") as f:
                f.write("9.14992,-82.5001,country/PAN\n")

            with mock.patch.object(ibtracs_utils.file_util,
                                   "FileIO",
                                   side_effect=OSError("GCS 503")):
                with self.assertRaises(OSError):
                    ibtracs_utils.PlaceResolver(cache_file=cache_path)

            resolver = ibtracs_utils.PlaceResolver(cache_file=cache_path)
            with mock.patch.object(
                    ibtracs_utils.dc_api_wrapper,
                    "dc_api_resolve_latlng",
                    return_value={
                        "placeCoordinates": [{
                            "latitude":
                                15.5,
                            "longitude":
                                -85.0,
                            "places": [{
                                "dcid": "country/HND",
                                "dominantType": "Country",
                            }],
                        }]
                    },
            ):
                resolver.resolve(15.5, -85.0)

            real_file_io = ibtracs_utils.file_util.FileIO

            def fail_on_read(path, mode="r", **kwargs):
                if mode.startswith("r"):
                    raise OSError("transient read error")
                return real_file_io(path, mode, **kwargs)

            with mock.patch.object(ibtracs_utils.file_util,
                                   "FileIO",
                                   side_effect=fail_on_read):
                with self.assertRaises(OSError):
                    resolver.save_cache()

            with open(cache_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "9.14992,-82.5001,country/PAN\n")

    def test_place_resolver_write_error_propagates(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_path = os.path.join(tmp_dir, "cache.csv")
            resolver = ibtracs_utils.PlaceResolver(cache_file=cache_path)
            with mock.patch.object(
                    ibtracs_utils.dc_api_wrapper,
                    "dc_api_resolve_latlng",
                    return_value={
                        "placeCoordinates": [{
                            "latitude":
                                15.5,
                            "longitude":
                                -85.0,
                            "places": [{
                                "dcid": "country/HND",
                                "dominantType": "Country",
                            }],
                        }]
                    },
            ):
                resolver.resolve(15.5, -85.0)

            real_file_io = ibtracs_utils.file_util.FileIO

            def fail_on_write(path, mode="r", **kwargs):
                if mode.startswith("w"):
                    raise OSError("transient write error")
                return real_file_io(path, mode, **kwargs)

            with mock.patch.object(ibtracs_utils.file_util,
                                   "FileIO",
                                   side_effect=fail_on_write):
                with self.assertRaises(OSError):
                    resolver.save_cache()

    def test_place_resolver_api_error_and_empty_response_not_cached(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_path = os.path.join(tmp_dir, "cache.csv")
            resolver = ibtracs_utils.PlaceResolver(cache_file=cache_path)

            for bad_resp in ({}, None, {"error": "quota exceeded"}):
                with mock.patch.object(ibtracs_utils.dc_api_wrapper,
                                       "dc_api_resolve_latlng",
                                       return_value=bad_resp):
                    with self.assertRaises(RuntimeError):
                        resolver.prefetch([(15.5, -85.0)])
                self.assertNotIn("15.5,-85.0", resolver._latlng2place)
                self.assertNotIn("15.5,-85.0", resolver._dirty_entries)

            with mock.patch.object(ibtracs_utils.dc_api_wrapper,
                                   "dc_api_resolve_latlng",
                                   side_effect=ConnectionError("API down")):
                with self.assertRaises(ConnectionError):
                    resolver.prefetch([(15.5, -85.0)])
            self.assertNotIn("15.5,-85.0", resolver._latlng2place)
            resolver.save_cache()
            self.assertFalse(os.path.exists(cache_path))

    def test_resolve_csv_input_file_missing_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(FileNotFoundError):
                ibtracs_utils.resolve_csv_input_file("", tmp_dir)

    def test_parse_agency_int_skips_negative_sentinels(self):
        row = {"WMO_WIND": "-99", "USA_WIND": "", "TOKYO_WIND": "45"}
        self.assertEqual(ibtracs_utils.parse_agency_int(row, "WIND"), 45)
        self.assertIsNone(
            ibtracs_utils.parse_agency_int({"WMO_WIND": "-37"}, "WIND"))

    def test_track_type_measurement_method(self):
        self.assertEqual(
            ibtracs_utils.track_type_measurement_method("main"),
            "dcs:IBTrACS_MainCycloneTrack",
        )
        self.assertEqual(
            ibtracs_utils.track_type_measurement_method("US-PROVISIONAL"),
            "dcs:IBTrACS_ProvisionalCycloneTrack",
        )
        self.assertEqual(
            ibtracs_utils.track_type_measurement_method("PROVISIONAL_spur"),
            "dcs:IBTrACS_ProvisionalSpurCycloneTrack",
        )
        self.assertEqual(
            ibtracs_utils.track_type_measurement_method("spur-split"),
            "dcs:IBTrACS_SpurCycloneTrack",
        )


if __name__ == "__main__":
    unittest.main()
