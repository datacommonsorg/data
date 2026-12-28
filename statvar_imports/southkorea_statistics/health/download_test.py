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
"""Unit tests for SouthKorea_Health KOSIS download.py."""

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
from statvar_imports.southkorea_statistics.health import download


class HealthDownloadTest(unittest.TestCase):

    def test_table_specs_cover_vital_stats_and_both_disease_tables(
            self) -> None:
        by_name = {spec.name: spec for spec in download.TABLES}
        self.assertEqual(
            set(by_name),
            {'health', 'diseasereport_legacy', 'diseasereport_kdca'},
        )

        vital = by_name['health']
        self.assertEqual(vital.tbl_id, 'DT_1B8000K')
        self.assertEqual(vital.org_id, '101')
        self.assertEqual(vital.start_year, 2004)
        self.assertIsNone(vital.fixed_end_year)
        self.assertEqual(vital.data_opt, 'cden')
        self.assertEqual(vital.row_axis, 'A,C,TIME')
        self.assertEqual(vital.col_axis, 'ITEM')
        self.assertEqual(vital.year_col_index, 2)
        self.assertEqual(vital.batch_class_id, 'A')
        self.assertEqual(vital.batch_size, 400)
        self.assertEqual(vital.min_data_cols, 5)
        self.assertEqual(vital.min_total_rows_per_year, 1200)
        selections = dict(vital.class_selections)
        self.assertEqual(
            kosis_download.apply_class_selection(
                [
                    (1, '00'),
                    (1, '31'),
                    (2, '31010'),
                    (3, '11010510'),
                    (3, '21010510'),
                    (3, '22010510'),
                    (3, '23010510'),
                    (3, '31010510'),
                ],
                selections['A'],
                'A',
                vital.tbl_id,
            ),
            [
                '00', '31', '31010', '11010510', '21010510', '22010510',
                '23010510'
            ],
        )
        self.assertEqual(selections['C'].codes, ('0',))

        legacy = by_name['diseasereport_legacy']
        self.assertEqual(legacy.tbl_id, 'DT_117N_A00406')
        self.assertEqual(legacy.org_id, '177')
        self.assertEqual(legacy.view_code, 'MT_ETITLE')
        self.assertEqual((legacy.start_year, legacy.fixed_end_year),
                         (2010, 2019))
        self.assertEqual(legacy.header_rows, 2)
        self.assertEqual(legacy.row_axis, '15117ac0006,TIME')
        self.assertEqual(legacy.col_axis, '1511713101268215C,A001')
        self.assertEqual(legacy.year_col_index, 2)
        self.assertEqual(legacy.min_rows_per_year, 71)
        self.assertEqual(legacy.min_data_cols, 27)

        kdca = by_name['diseasereport_kdca']
        self.assertEqual(kdca.tbl_id, 'DT_117052_A003')
        self.assertEqual(kdca.org_id, '177')
        self.assertEqual(kdca.view_code, 'MT_ZTITLE')
        self.assertEqual(kdca.language, 'ko')
        self.assertEqual(kdca.start_year, 2020)
        self.assertIsNone(kdca.fixed_end_year)
        self.assertEqual(kdca.header_rows, 2)
        self.assertEqual(kdca.row_axis, 'A,TIME')
        self.assertEqual(kdca.col_axis, 'B,C')
        self.assertEqual(kdca.year_col_index, 2)
        self.assertEqual(kdca.min_rows_per_year, 60)
        self.assertEqual(kdca.min_data_cols, 27)

    def test_download_all_delegates_to_shared_helper(self) -> None:
        with mock.patch.object(kosis_download,
                               'download_all',
                               autospec=True,
                               return_value=['h.csv']) as mock_dl:
            result = download.download_all('/tmp/out',
                                           end_year=2025,
                                           chunk_size=5)
        self.assertEqual(result, ['h.csv'])
        mock_dl.assert_called_once_with(
            '/tmp/out',
            tables=download.TABLES,
            import_label='health',
            end_year=2025,
            chunk_size=5,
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
