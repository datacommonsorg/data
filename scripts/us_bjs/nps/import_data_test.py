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

    def test_resolve_orders_revision_suffixes_after_unversioned_file(self):
        gs_path = 'gs://unresolved_mcf/us_bjs/nps/semiautomation_files/'
        base = f'{gs_path}39657-0001-Data.tsv'
        for revision in (
                f'{gs_path}39657-0001-Data-v2.tsv',
                f'{gs_path}39657-0001-Data2.tsv',
                f'{gs_path}39657-0001-Data (1).tsv',
        ):
            with self.subTest(revision=revision):
                with mock.patch.object(
                        import_data.file_util,
                        'file_get_matching',
                        return_value=[base, revision],
                ):
                    self.assertEqual(import_data.resolve_input_file(gs_path),
                                     revision)

        with mock.patch.object(
                import_data.file_util,
                'file_get_matching',
                return_value=[
                    f'{gs_path}39657-0001-Data-v2.tsv',
                    f'{gs_path}39657-0001-Data-v10.tsv',
                ],
        ):
            self.assertEqual(import_data.resolve_input_file(gs_path),
                             f'{gs_path}39657-0001-Data-v10.tsv')

    def test_resolve_handles_uppercase_tsv_and_ignores_local_tsv_dirs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            # Directory ending with .tsv must be ignored.
            os.makedirs(os.path.join(tmp_dir, '99999-0001-Data.tsv'))
            older = os.path.join(tmp_dir, '38871-0001-Data.tsv')
            newer_upper = os.path.join(tmp_dir, '39657-0001-Data.TSV')
            with open(older, 'w') as f:
                f.write('YEAR\n')
            with open(newer_upper, 'w') as f:
                f.write('YEAR\n')

            selected = import_data.resolve_input_file(tmp_dir)
            self.assertEqual(selected, newer_upper)

    def test_resolve_explicit_override_and_missing_file(self):
        gs_path = 'gs://unresolved_mcf/us_bjs/nps/semiautomation_files/'
        target = f'{gs_path}38871-0001-Data.tsv'
        with mock.patch.object(import_data.file_util,
                               'file_get_gcs_blob',
                               return_value=mock.MagicMock()) as mock_blob:
            selected = import_data.resolve_input_file(gs_path,
                                                      '38871-0001-Data.tsv')
        self.assertEqual(selected, target)
        mock_blob.assert_called_once_with(target, exists=True)

        with mock.patch.object(import_data.file_util,
                               'file_get_gcs_blob',
                               return_value=None):
            with self.assertRaisesRegex(FileNotFoundError,
                                        'missing-0001-Data.tsv'):
                import_data.resolve_input_file(gs_path, 'missing-0001-Data.tsv')

            # Wildcards and comma lists must fail exact blob lookup.
            for invalid in (
                    '*.tsv',
                    '38871-0001-Data.tsv,39657-0001-Data.tsv',
            ):
                with self.subTest(invalid=invalid):
                    with self.assertRaises(FileNotFoundError):
                        import_data.resolve_input_file(gs_path, invalid)

        # GCS directory placeholders and malformed URIs must be rejected before
        # calling file_get_gcs_blob (even if a 0-byte placeholder blob exists).
        for invalid in (gs_path, 'gs://unresolved_mcf', 'gs:///foo.tsv'):
            with self.subTest(pre_lookup_invalid=invalid):
                with mock.patch.object(
                        import_data.file_util,
                        'file_get_gcs_blob',
                        return_value=mock.MagicMock()) as mock_blob:
                    with self.assertRaises(FileNotFoundError):
                        import_data.resolve_input_file(gs_path, invalid)
                    mock_blob.assert_not_called()

    def test_resolve_explicit_local_brackets_and_rejects_globs_or_dirs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            bracket_file = os.path.join(tmp_dir, '39657-0001-Data[1].tsv')
            sub_dir = os.path.join(tmp_dir, 'dir.tsv')
            os.makedirs(sub_dir)
            with open(bracket_file, 'w') as f:
                f.write('YEAR\n')

            self.assertEqual(
                import_data.resolve_input_file(tmp_dir,
                                               '39657-0001-Data[1].tsv'),
                bracket_file)
            for invalid in ('*.tsv', f'{bracket_file},{bracket_file}',
                            'dir.tsv'):
                with self.subTest(invalid=invalid):
                    with self.assertRaises(FileNotFoundError):
                        import_data.resolve_input_file(tmp_dir, invalid)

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

    def test_get_input_file_cleans_stale_tsv_unless_same_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            src_dir = os.path.join(tmp_dir, 'source')
            out_dir = os.path.join(tmp_dir, 'input_files')
            os.makedirs(src_dir)
            os.makedirs(out_dir)

            stale_path = os.path.join(out_dir, '38871-0001-Data.tsv')
            with open(stale_path, 'w') as f:
                f.write('old\n')
            new_src = os.path.join(src_dir, '39657-0001-Data.tsv')
            with open(new_src, 'w') as f:
                f.write('new\n')

            copied = import_data.get_input_file(src_dir, output_dir=out_dir)
            self.assertEqual(copied, os.path.join(out_dir,
                                                  '39657-0001-Data.tsv'))
            self.assertTrue(os.path.isfile(copied))
            self.assertFalse(os.path.exists(stale_path))

            # When gs_path == output_dir, other TSVs must not be removed.
            sibling = os.path.join(out_dir, '38871-0001-Data.tsv')
            with open(sibling, 'w') as f:
                f.write('keep\n')
            in_place = import_data.get_input_file(out_dir, output_dir=out_dir)
            self.assertEqual(in_place, copied)
            self.assertTrue(os.path.isfile(sibling))

            # When gs_path symlinks to output_dir, preserve content and siblings.
            symlink_dir = os.path.join(tmp_dir, 'input_files_link')
            os.symlink(out_dir, symlink_dir)
            via_link = import_data.get_input_file(symlink_dir,
                                                  output_dir=out_dir)
            self.assertEqual(via_link, copied)
            with open(copied, 'r') as f:
                self.assertEqual(f.read(), 'new\n')
            self.assertTrue(os.path.isfile(sibling))

            # When a source file symlinks to output_dir/<basename>, do not
            # truncate it via self-copy.
            link_src_dir = os.path.join(tmp_dir, 'link_source')
            os.makedirs(link_src_dir)
            file_link = os.path.join(link_src_dir, '39657-0001-Data.tsv')
            os.symlink(copied, file_link)
            via_file_link = import_data.get_input_file(link_src_dir,
                                                       '39657-0001-Data.tsv',
                                                       output_dir=out_dir)
            self.assertEqual(via_file_link, copied)
            with open(copied, 'r') as f:
                self.assertEqual(f.read(), 'new\n')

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
