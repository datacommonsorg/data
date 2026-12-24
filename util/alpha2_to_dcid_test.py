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
"""Tests for alpha2_to_dcid and the shared place PV maps it loads."""

import csv
import os
import sys
import unittest

_UTIL_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.dirname(_UTIL_DIR)
sys.path.append(_REPO_DIR)
sys.path.append(_UTIL_DIR)
sys.path.append(os.path.join(_REPO_DIR, 'tools', 'statvar_importer'))

import alpha2_to_dcid
from property_value_mapper import PropertyValueMapper

_COUNTRY_PVMAP = os.path.join(_UTIL_DIR, 'country_alpha2_pvmap.csv')
_US_STATE_PVMAP = os.path.join(_UTIL_DIR, 'us_state_alpha2_pvmap.csv')


def _lookup_place(mapper: PropertyValueMapper, value: str,
                  column: str) -> str | None:
    """Returns the place dcid the PV mapper finds for a cell in a column."""
    for pvs in mapper.get_all_pvs_for_value(value, column) or []:
        if 'observationAbout' in pvs:
            return pvs['observationAbout']
    return None


class Alpha2ToDcidTest(unittest.TestCase):

    def test_known_codes(self):
        countries = alpha2_to_dcid.COUNTRY_MAP
        self.assertEqual(countries['DE'], 'country/DEU')
        self.assertEqual(countries['NA'], 'country/NAM')
        self.assertEqual(countries['XK'], 'country/XKS')
        # Eurostat uses EL and UK for the ISO codes GR and GB.
        self.assertEqual(countries['EL'], countries['GR'])
        self.assertEqual(countries['UK'], countries['GB'])
        self.assertEqual(alpha2_to_dcid.USSTATE_MAP['DE'], 'geoId/10')
        self.assertEqual(alpha2_to_dcid.CAN_PROVINCE_MAP['ON'],
                         'wikidataId/Q1904')

    def test_pvmap_rows(self):
        for path in (_COUNTRY_PVMAP, _US_STATE_PVMAP):
            with self.subTest(path=os.path.basename(path)):
                with open(path, encoding='utf-8') as csv_file:
                    rows = [
                        row for row in csv.reader(csv_file)
                        if not row[0].startswith('#')
                    ]
                codes = [row[0] for row in rows]
                self.assertEqual(len(codes), len(set(codes)))
                for code, prop, dcid in rows:
                    self.assertRegex(code, r'^[A-Z]{2}$')
                    self.assertEqual(prop, 'observationAbout')
                    self.assertRegex(dcid, r'^(country/[A-Z]{3}|geoId/\d{2})$')

    def test_pv_mapper_finds_same_places(self):
        for path, places in ((_COUNTRY_PVMAP, alpha2_to_dcid.COUNTRY_MAP),
                             (_US_STATE_PVMAP, alpha2_to_dcid.USSTATE_MAP)):
            with self.subTest(path=os.path.basename(path)):
                mapper = PropertyValueMapper([f'geo:{path}'])
                for code, dcid in places.items():
                    self.assertEqual(_lookup_place(mapper, code, 'geo'), dcid)

    def test_pv_mapper_ignores_other_text(self):
        mapper = PropertyValueMapper([f'geo:{_COUNTRY_PVMAP}'])
        # NR is a unit in Eurostat data and the code for Nauru.
        self.assertIsNone(_lookup_place(mapper, 'NR', 'unit'))
        # Lowercase keys would read "at" as Austria.
        self.assertIsNone(
            _lookup_place(mapper, 'Data not available at source', 'geo'))


if __name__ == '__main__':
    unittest.main()
