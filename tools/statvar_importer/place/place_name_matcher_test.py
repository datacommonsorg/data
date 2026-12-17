# Copyright 2023 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#         https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for property_value_cache.py."""

import os
import sys
import unittest

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(_REPO_ROOT)
sys.path.append(os.path.join(_REPO_ROOT, 'util'))

from place_name_matcher import PlaceNameMatcher

from util import redaction_util

_TEST_DIR = os.path.join(_SCRIPT_DIR, "test_data")


class PlaceNameMatcherTest(unittest.TestCase):

    def test_place_name_lookup(self):
        # Load a place name matcher with sample names.
        p = PlaceNameMatcher(
            place_file=os.path.join(_TEST_DIR, 'sample-places.csv'))

        # Lookup name where all words match
        matches = p.lookup('Delhi')
        # Expect multiple matches for the name
        self.assertTrue(len(matches) > 1)
        for name, _dcid in matches:
            self.assertIn('Delhi', name)
        self.assertIn(('Delhi, Texas Texas', 'wikidataId/Q48851198'), matches)
        self.assertIn(('Delhi', 'wikidataId/Q1353'), matches)

        # Lookup names with different case and spaces
        matches = p.lookup('new delhi')
        self.assertTrue(len(matches) > 1)
        self.assertIn(
            ('New Delhi National Capital Region of Delhi', 'wikidataId/Q987'),
            matches)

        # Lookup with place type restrict
        matches = p.lookup(place_name='Delhi',
                           property_filters={'typeOf': ['State']})
        # Verify only one matching result for State
        self.assertEqual(matches, [('Delhi', 'wikidataId/Q1353')])

        # Lookup normalized place name for places with diacritics.
        matches = p.lookup('fleury en biare')
        self.assertEqual([('Fleury-en-BiÃ¨re', 'wikidataId/Q1460847')], matches)

        # Lookup unknown place
        self.assertFalse(p.lookup('Unknown Place'))

    def test_places_within(self):
        # Load a place name matcher for places in India
        p = PlaceNameMatcher(
            place_file=os.path.join(_TEST_DIR, 'sample-places.csv'),
            places_within=['country/IND'],
        )

        # Lookup name
        matches = p.lookup('Delhi')
        # Expect multiple matches for the name
        self.assertTrue(len(matches) > 1)
        for name, _dcid in matches:
            self.assertIn('Delhi', name)
        self.assertIn(('Delhi', 'wikidataId/Q1353'), matches)
        self.assertIn(
            ('New Delhi National Capital Region of Delhi', 'wikidataId/Q987'),
            matches)
        # Verify places outside India are not returned.
        self.assertNotIn(('Delhi, Texas TX', 'wikidataId/Q48851198'), matches)

    def test_init_info_log_redacts_api_keys(self):
        config = {
            'dc_api_key': 'test-dc-key',
            'maps_api_key': 'test-maps-key',
            'google_api_key': 'test-google-key',
            'custom_search_key': 'test-search-key',
            'ngram_size': 5,
        }

        with self.assertLogs('absl', level='INFO') as logs:
            PlaceNameMatcher(config=config)

        all_logs = '\n'.join(logs.output)
        self.assertIn('Setting up PlaceNameMatcher with config:', all_logs)
        self.assertIn(redaction_util.REDACTED, all_logs)
        self.assertIn("'ngram_size': 5", all_logs)
        self.assertNotIn('test-dc-key', all_logs)
        self.assertNotIn('test-maps-key', all_logs)
        self.assertNotIn('test-google-key', all_logs)
        self.assertNotIn('test-search-key', all_logs)
        self.assertEqual(config['dc_api_key'], 'test-dc-key')
