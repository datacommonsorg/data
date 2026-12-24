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
"""Tests for check_output_rows.py."""

import os
import tempfile
import unittest

from .check_output_rows import check_output_rows
from .check_output_rows import count_data_rows

_INPUT_HEADER = 'dcid,date,population\n'
_OUTPUT_HEADER = 'observationAbout,observationDate,value\n'


class CheckOutputRowsTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.tmp_dir = tmp_dir.name

    def _write(self, name, text):
        path = os.path.join(self.tmp_dir, name)
        with open(path, 'w') as f:
            f.write(text)
        return path

    def test_count_data_rows_skips_header(self):
        self.assertEqual(count_data_rows(self._write('a.csv', 'h\n1\n2\n')), 2)
        self.assertEqual(count_data_rows(self._write('b.csv', 'h\n')), 0)
        self.assertEqual(count_data_rows(self._write('c.csv', '')), 0)

    def test_same_number_of_rows_passes(self):
        input_csv = self._write(
            'in.csv', _INPUT_HEADER + 'geoId/06,2020,1\ngeoId/06,2021,2\n')
        output_csv = self._write(
            'out.csv',
            _OUTPUT_HEADER + 'dcid:geoId/06,2020,1\ndcid:geoId/06,2021,2\n')
        self.assertEqual(check_output_rows(input_csv, output_csv), 2)

    def test_dropped_rows_fail(self):
        input_csv = self._write(
            'in.csv', _INPUT_HEADER + 'geoId/06,2020,1\ngeoId/06,2021,2\n')
        output_csv = self._write('out.csv',
                                 _OUTPUT_HEADER + 'dcid:geoId/06,2020,1\n')
        with self.assertRaises(ValueError):
            check_output_rows(input_csv, output_csv)

    def test_empty_output_fails(self):
        input_csv = self._write('in.csv', _INPUT_HEADER)
        output_csv = self._write('out.csv', _OUTPUT_HEADER)
        with self.assertRaises(ValueError):
            check_output_rows(input_csv, output_csv)


if __name__ == '__main__':
    unittest.main()
