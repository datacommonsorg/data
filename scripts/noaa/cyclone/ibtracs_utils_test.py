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
                        "15.5-85.0": {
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
                        }
                    },
            ):
                resolved = resolver.resolve(15.5, -85.0)
                self.assertEqual(resolved, ["country/HND", "wikidataId/Q4043"])
                resolver.save_cache()

            resolver2 = ibtracs_utils.PlaceResolver(cache_file=cache_path,
                                                    cache_only=True)
            self.assertEqual(resolver2.resolve(15.5, -85.0),
                             ["country/HND", "wikidataId/Q4043"])


if __name__ == "__main__":
    unittest.main()
