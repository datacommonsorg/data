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
"""Hermetic unit tests for process.py merging and orchestration helpers.

Does not invoke stat_var_processor.py (per [rule-svp-unit-tests]); PV map and
processor config are tested via fixtures in test_data/.
"""

import csv
import os
import tempfile
import unittest

from statvar_imports.us_census.economic_census import process


class ProcessHelpersTest(unittest.TestCase):
    """Tests shard merging, TMCF rewriting, MCF filtering, and counter checks."""

    def test_merge_shard_csvs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            s1 = os.path.join(tmp_dir, '2022_06.csv')
            s2 = os.path.join(tmp_dir, '2022_36.csv')
            out = os.path.join(tmp_dir, 'merged', 'us_economic_census.csv')
            with open(s1, 'w', encoding='utf-8') as fp:
                fp.write('observationAbout,variableMeasured,observationDate,'
                         'value,unit\n'
                         'dcid:geoId/06,dcid:sv1,2022,10,\n')
            with open(s2, 'w', encoding='utf-8') as fp:
                fp.write('observationAbout,variableMeasured,observationDate,'
                         'value,unit\n'
                         'dcid:geoId/36,dcid:sv2,2022,20,dcs:USDollar\n')

            rows = process.merge_shard_csvs([s1, s2], out)
            self.assertEqual(rows, 2)
            with open(out, 'r', encoding='utf-8') as fp:
                lines = fp.read().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertIn('dcid:geoId/06', lines[1])
            self.assertIn('dcid:geoId/36', lines[2])

    def test_merge_shard_csvs_header_mismatch_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            s1 = os.path.join(tmp_dir, 'a.csv')
            s2 = os.path.join(tmp_dir, 'b.csv')
            out = os.path.join(tmp_dir, 'out.csv')
            with open(s1, 'w', encoding='utf-8') as fp:
                fp.write('a,b\n1,2\n')
            with open(s2, 'w', encoding='utf-8') as fp:
                fp.write('a,c\n3,4\n')
            with self.assertRaises(ValueError):
                process.merge_shard_csvs([s1, s2], out)
            self.assertFalse(os.path.exists(out))
            self.assertFalse(os.path.exists(out + '.tmp'))

    def test_merge_shard_tmcf_rewrites_table_stem(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            src = os.path.join(tmp_dir, '2022_06.tmcf')
            dst = os.path.join(tmp_dir, 'us_economic_census.tmcf')
            with open(src, 'w', encoding='utf-8') as fp:
                fp.write('Node: E:2022_06->E0\n'
                         'observationAbout: C:2022_06->observationAbout\n'
                         'variableMeasured: C:2022_06->variableMeasured\n'
                         'typeOf: dcs:StatVarObservation\n')
            process.merge_shard_tmcf(src, '2022_06', dst, 'us_economic_census')
            with open(dst, 'r', encoding='utf-8') as fp:
                content = fp.read()
            self.assertIn('Node: E:us_economic_census->E0', content)
            self.assertIn('C:us_economic_census->observationAbout', content)
            self.assertNotIn('2022_06', content)

    def test_merge_shard_mcfs_dedups_and_strips_comment_only_nodes(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            m1 = os.path.join(tmp_dir, 's1_stat_vars.mcf')
            m2 = os.path.join(tmp_dir, 's2_stat_vars.mcf')
            out = os.path.join(tmp_dir, 'us_economic_census_stat_vars.mcf')
            node_a = ('# Auto generated using command: "test"\n\n'
                      'Node: dcid:Count_Firm_NAICS21_WithPayroll\n'
                      'typeOf: dcid:StatisticalVariable\n'
                      'populationType: dcid:USCFirm\n'
                      'measuredProperty: dcid:count\n')
            node_b = ('# Auto generated using command: "test2"\n\n'
                      'Node: dcid:Count_Firm_NAICS21_WithPayroll\n'
                      'typeOf: dcid:StatisticalVariable\n'
                      'populationType: dcid:USCFirm\n'
                      'measuredProperty: dcid:count\n\n'
                      'Node: dcid:Count_Worker_NAICS21_WithPayroll\n'
                      'typeOf: dcid:StatisticalVariable\n'
                      'populationType: dcid:USCWorker\n'
                      'measuredProperty: dcid:count\n')
            with open(m1, 'w', encoding='utf-8') as fp:
                fp.write(node_a)
            with open(m2, 'w', encoding='utf-8') as fp:
                fp.write(node_b)

            count = process.merge_shard_mcfs([m1, m2], out)
            self.assertEqual(count, 2)
            with open(out, 'r', encoding='utf-8') as fp:
                merged = fp.read()
            self.assertNotIn('.tmp/', merged)
            self.assertIn('Count_Firm_NAICS21_WithPayroll', merged)
            self.assertIn('Count_Worker_NAICS21_WithPayroll', merged)

    def test_merge_and_validate_counters(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            c1 = os.path.join(tmp_dir, 'c1.csv')
            c2 = os.path.join(tmp_dir, 'c2.csv')
            out = os.path.join(tmp_dir, 'merged_counters.csv')
            with open(c1, 'w', encoding='utf-8') as fp:
                fp.write('counter,count\n'
                         'output-svobs-csv-rows,100\n'
                         'processing-input-rows-rate,250.5\n')
            with open(c2, 'w', encoding='utf-8') as fp:
                fp.write('counter,count\n'
                         'output-svobs-csv-rows,50\n'
                         '1:process_input_dropped-svobs-invalid,0\n')

            merged = process.merge_shard_counters([c1, c2], out)
            self.assertEqual(merged['output-svobs-csv-rows'], 150)
            self.assertNotIn('processing-input-rows-rate', merged)
            process._validate_merged_counters(merged)

            with open(out, 'r', encoding='utf-8') as fp:
                rows = dict(list(csv.reader(fp))[1:])
            self.assertEqual(rows['output-svobs-csv-rows'], '150')

            with self.assertRaises(RuntimeError):
                process._validate_merged_counters(
                    {'1:process_input_error-statvar-with-dup-svobs': 2})


if __name__ == '__main__':
    unittest.main()
