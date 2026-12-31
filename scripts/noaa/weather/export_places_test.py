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
"""Unit tests for export_places.py."""

import os
import sys
import unittest

_REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather import export_places


class ExportPlacesTest(unittest.TestCase):

    def test_build_places_query_targets_spanner_prod_copy(self):
        sql = export_places.build_places_query(
            'datcom-store',
            'spanner_dc_graph_prod_DEFAULT',
        )
        self.assertIn('`datcom-store.spanner_dc_graph_prod_DEFAULT.Node`', sql)
        self.assertIn('`datcom-store.spanner_dc_graph_prod_DEFAULT.Edge`', sql)
        self.assertNotIn('dc_kg_latest', sql)
        self.assertIn("predicate IN ('latitude', 'longitude')", sql)
        for place_type in export_places.TARGET_PLACE_TYPES:
            self.assertIn(f"'{place_type}'", sql)


if __name__ == '__main__':
    unittest.main()
