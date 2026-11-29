# Copyright 2020 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_PATH not in sys.path:
    sys.path.append(_SCRIPT_PATH)

if __package__:
    from . import import_data
    from . import preprocess_data
else:
    import import_data
    import preprocess_data


class TestPreprocess(unittest.TestCase):

    def test_preprocess(self):
        module_dir = os.path.dirname(os.path.realpath(__file__))
        input_path = os.path.join(module_dir, "test/test_data.tsv")
        expected_path = os.path.join(module_dir, "test/expected_data.csv")

        input_df = pd.read_csv(input_path, delimiter='\t')
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_prefix = os.path.join(tmp_dir, "test_data_processed")
            import_data.save_csv(preprocess_data.preprocess_df(input_df),
                                 output_prefix)

            with open(output_prefix + ".csv", 'r') as actual_f:
                actual: str = actual_f.read()

        with open(expected_path, 'r') as expected_f:
            expected: str = expected_f.read()

        self.assertEqual(actual, expected)


class TestInputFileResolution(unittest.TestCase):

    def test_resolve_selects_latest_icpsr_study_and_ignores_subdirs(self):
        gs_path = 'gs://unresolved_mcf/us_bjs/nps/semiautomation_files/'
        with mock.patch.object(
                import_data.file_util,
                'file_get_matching',
                return_value=[
                    f'{gs_path}38871-0001-Data.tsv',
                    f'{gs_path}39657-0001-Data.tsv',
                    f'{gs_path}archive/99999-0001-Data.tsv',
                ],
        ):
            selected = import_data.resolve_input_file(gs_path)

        self.assertEqual(selected, f'{gs_path}39657-0001-Data.tsv')

    def test_resolve_handles_natural_sort_across_digit_lengths(self):
        gs_path = 'gs://unresolved_mcf/us_bjs/nps/semiautomation_files/'
        with mock.patch.object(
                import_data.file_util,
                'file_get_matching',
                return_value=[
                    f'{gs_path}39657-0001-Data.tsv',
                    f'{gs_path}100001-0001-Data.tsv',
                    f'{gs_path}NPS_1978-2025_Data.tsv',
                ],
        ):
            selected = import_data.resolve_input_file(gs_path)

        self.assertEqual(selected, f'{gs_path}100001-0001-Data.tsv')

    def test_resolve_handles_legacy_year_range_filenames(self):
        gs_path = 'gs://unresolved_mcf/us_bjs/nps/semiautomation_files/'
        with mock.patch.object(
                import_data.file_util,
                'file_get_matching',
                return_value=[
                    f'{gs_path}NPS_1978-2021_Data.tsv',
                    f'{gs_path}NPS_1978-2023_Data.tsv',
                    f'{gs_path}NPS_1978-2022_Data.tsv',
                ],
        ):
            selected = import_data.resolve_input_file(gs_path)

        self.assertEqual(selected, f'{gs_path}NPS_1978-2023_Data.tsv')

    def test_resolve_explicit_override_and_missing_file(self):
        gs_path = 'gs://unresolved_mcf/us_bjs/nps/semiautomation_files/'
        target = f'{gs_path}38871-0001-Data.tsv'
        with mock.patch.object(import_data.file_util,
                               'file_get_matching',
                               return_value=[target]):
            selected = import_data.resolve_input_file(gs_path,
                                                      '38871-0001-Data.tsv')
        self.assertEqual(selected, target)

        with mock.patch.object(import_data.file_util,
                               'file_get_matching',
                               return_value=[]):
            with self.assertRaisesRegex(FileNotFoundError,
                                        'missing-0001-Data.tsv'):
                import_data.resolve_input_file(gs_path, 'missing-0001-Data.tsv')

    def test_resolve_raises_when_no_tsv_found(self):
        gs_path = 'gs://unresolved_mcf/us_bjs/nps/semiautomation_files/'
        with mock.patch.object(import_data.file_util,
                               'file_get_matching',
                               return_value=[]):
            with self.assertRaisesRegex(FileNotFoundError,
                                        'No .tsv input files found'):
                import_data.resolve_input_file(gs_path)


class TestRunEndToEnd(unittest.TestCase):

    def test_run_auto_discovers_latest_tsv_and_writes_outputs(self):
        module_dir = os.path.dirname(os.path.realpath(__file__))
        sample_tsv = os.path.join(module_dir, 'test/test_data.tsv')
        expected_csv = os.path.join(module_dir, 'test/expected_data.csv')

        with tempfile.TemporaryDirectory() as tmp_dir:
            src_dir = os.path.join(tmp_dir, 'source')
            out_dir = os.path.join(tmp_dir, 'output')
            os.makedirs(src_dir)
            # Older file is intentionally empty to confirm the newer one runs.
            with open(os.path.join(src_dir, '38871-0001-Data.tsv'), 'w') as f:
                f.write('')
            shutil.copy(sample_tsv, os.path.join(src_dir,
                                                 '39657-0001-Data.tsv'))

            import_data.run(input_file='', gs_path=src_dir, output_dir=out_dir)

            self.assertTrue(
                os.path.isfile(
                    os.path.join(out_dir, 'input_files',
                                 '39657-0001-Data.tsv')))
            self.assertFalse(
                os.path.exists(
                    os.path.join(out_dir, 'input_files',
                                 '38871-0001-Data.tsv')))
            with open(os.path.join(out_dir, 'national_prison_stats.csv'),
                      'r') as actual_f, open(expected_csv, 'r') as expected_f:
                self.assertEqual(actual_f.read(), expected_f.read())
            self.assertGreater(
                os.path.getsize(
                    os.path.join(out_dir, 'national_prison_stats.tmcf')), 0)
            self.assertGreater(
                os.path.getsize(os.path.join(out_dir, 'nps_statvars.mcf')), 0)

    def test_run_raises_on_missing_or_empty_input(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            src_dir = os.path.join(tmp_dir, 'source')
            out_dir = os.path.join(tmp_dir, 'output')
            os.makedirs(src_dir)

            with self.assertRaises(FileNotFoundError):
                import_data.run(input_file='',
                                gs_path=src_dir,
                                output_dir=out_dir)

            with open(os.path.join(src_dir, '39657-0001-Data.tsv'), 'w') as f:
                f.write('')
            with self.assertRaises(ValueError):
                import_data.run(input_file='',
                                gs_path=src_dir,
                                output_dir=out_dir)


if __name__ == "__main__":
    unittest.main()
