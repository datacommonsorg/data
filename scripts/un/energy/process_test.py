# Copyright 2021 Google LLC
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
"""
Test UN energy data processing
"""

import csv
import filecmp
import os
import sys
import tempfile
import unittest

# Allows the following module imports to work when running as a script
# module_dir_ is the path to where this code is running from.
module_dir_ = os.path.dirname(__file__)
sys.path.append(os.path.join(module_dir_))

import process


class TestUNEnergyProcess(unittest.TestCase):

    def test_un_energy_process(self):
        """Test the process() function for UN energy data set.
        Generates output files for the test_data input and compares it to the
        expected output files.
        """
        data_input = os.path.join(module_dir_, 'test_data/un_energy_input.csv')
        # create a tmp output directory
        tmp_dir = os.path.join(module_dir_, 'tmp')
        if not os.path.exists(tmp_dir):
            os.mkdir(tmp_dir)
        test_output = os.path.join(tmp_dir, 'un_energy_test_output')
        expected_output = os.path.join(module_dir_,
                                       'test_data/un_energy_output')
        print(f'test file path: {data_input}, output: {test_output}')

        test_counters = process.process([data_input], test_output, 10000)
        self.assertTrue(test_counters['input_files'] > 0)
        self.assertTrue(test_counters['inputs_processed'] > 0)
        self.assertTrue(test_counters['output_csv_rows'] > 0)
        self.assertTrue(test_counters['output_stat_vars'] > 0)

        # Verify there are no error counters
        errors = 0
        for c in test_counters:
            if 'error' in c:
                errors += test_counters[c]
        self.assertEqual(errors, 0)

        # Compare file outputs
        for output in ['.csv', '.mcf', '.tmcf']:
            self.assertTrue(
                filecmp.cmp(test_output + output, expected_output + output))

    def test_same_quantity_across_different_years_not_dropped(self):
        """Rows with identical values in different years must not be dropped as duplicates."""
        csv_content = (
            '"Commodity Code","Country or Area Code","Country or Area",'
            '"Transaction Code","Commodity - Transaction Code",'
            '"Commodity - Transaction","Year","Unit","Quantity",'
            '"Quantity Footnotes"\n'
            '"AL","32","Argentina","01","AL01","Biogasoline - production",'
            '"2024","Metric tons,  thousand","724",""\n'
            '"AL","32","Argentina","01","AL01","Biogasoline - production",'
            '"2023","Metric tons,  thousand","724",""\n'
            '"AL","32","Argentina","01","AL01","Biogasoline - production",'
            '"2023","Metric tons,  thousand","724",""\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            data_input = os.path.join(tmp_dir, 'input.csv')
            with open(data_input, 'w', encoding='utf-8') as f:
                f.write(csv_content)
            test_output = os.path.join(tmp_dir, 'output')
            counters = process.process([data_input], test_output, 10000)

            self.assertEqual(counters['inputs_ignored_duplicate'], 1)
            self.assertEqual(counters['output_csv_rows'], 2)
            with open(test_output + '.csv', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r['Year'] for r in rows], ['2024', '2023'])


if __name__ == '__main__':
    unittest.main()
