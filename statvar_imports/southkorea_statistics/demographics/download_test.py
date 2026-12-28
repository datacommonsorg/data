#!/usr/bin/env python3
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
"""Unit tests for SouthKorea_Demographics KOSIS download.py."""

import os
import sys
import unittest
from unittest import mock

from absl import flags

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_SCRIPT_DIR, '../../..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from statvar_imports.southkorea_statistics import kosis_download
from statvar_imports.southkorea_statistics.demographics import download


class DemographicsDownloadTest(unittest.TestCase):

    def test_table_specs_filter_census_to_levels_1_and_2_with_cden(
            self) -> None:
        by_name = {spec.name: spec for spec in download.TABLES}
        self.assertEqual(set(by_name),
                         {'population_census', 'population_density'})

        census = by_name['population_census']
        self.assertEqual(census.tbl_id, 'DT_1IN1502')
        self.assertEqual(census.org_id, '101')
        self.assertEqual(census.start_year, 2015)
        self.assertIsNone(census.fixed_end_year)
        self.assertEqual(census.data_opt, 'cden')
        self.assertEqual(census.row_axis, 'A,TIME')
        self.assertEqual(census.col_axis, 'ITEM')
        self.assertEqual(census.year_col_index, 1)
        self.assertEqual(census.min_rows_per_year, 300)
        self.assertEqual(census.min_data_cols, 20)
        selection = dict(census.class_selections)['A']
        self.assertEqual(
            kosis_download.apply_class_selection(
                [(1, '00'), (2, '11020'), (3, '11020520')],
                selection,
                'A',
                census.tbl_id,
            ),
            ['00', '11020'],
        )

        density = by_name['population_density']
        self.assertEqual(density.tbl_id, 'DT_1B08024')
        self.assertEqual(density.org_id, '101')
        self.assertEqual(density.start_year, 2015)
        self.assertIsNone(density.fixed_end_year)
        self.assertIsNone(density.data_opt)
        self.assertEqual(density.min_cols_per_year, 1)
        self.assertEqual(density.min_data_rows, 18)

    def test_download_all_delegates_to_shared_helper(self) -> None:
        with mock.patch.object(kosis_download,
                               'download_all',
                               autospec=True,
                               return_value=['pop.csv']) as mock_dl:
            result = download.download_all('/tmp/out',
                                           end_year=2025,
                                           chunk_size=4)
        self.assertEqual(result, ['pop.csv'])
        mock_dl.assert_called_once_with(
            '/tmp/out',
            tables=download.TABLES,
            import_label='demographics',
            end_year=2025,
            chunk_size=4,
            timeout=kosis_download.DEFAULT_TIMEOUT_SECS,
            max_retries=kosis_download.DEFAULT_MAX_RETRIES,
            retry_delay=kosis_download.DEFAULT_RETRY_DELAY_SECS,
            retry_backoff=kosis_download.DEFAULT_RETRY_BACKOFF,
        )

    def test_main_rejects_positional_args(self) -> None:
        with self.assertRaises(download.app.UsageError):
            download.main(['download.py', 'extra'])

    def test_main_configures_logging_and_runs_download_all(self) -> None:
        fv = flags.FlagValues()
        kosis_download.define_common_flags(
            default_chunk_years=download.DEFAULT_CHUNK_YEARS, flag_values=fv)
        fv([
            'download.py', '--output_dir=out_rel', '--end_year=2025',
            '--noenable_cloud_logging'
        ])
        with (
                mock.patch.object(download, 'FLAGS', fv),
                mock.patch.object(download.log_util,
                                  'configure_logging',
                                  autospec=True) as mock_cfg,
                mock.patch.object(download, 'download_all', autospec=True) as
                mock_dl,
        ):
            download.main(['download.py'])
        mock_cfg.assert_called_once_with(False)
        expected_dir = os.path.join(os.path.dirname(download.__file__),
                                    'out_rel')
        mock_dl.assert_called_once_with(
            output_dir=os.path.abspath(expected_dir),
            end_year=2025,
            chunk_size=download.DEFAULT_CHUNK_YEARS,
            timeout=kosis_download.DEFAULT_TIMEOUT_SECS,
            max_retries=kosis_download.DEFAULT_MAX_RETRIES,
            retry_delay=kosis_download.DEFAULT_RETRY_DELAY_SECS,
            retry_backoff=kosis_download.DEFAULT_RETRY_BACKOFF,
        )


if __name__ == '__main__':
    unittest.main()
