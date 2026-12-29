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
"""Unit tests for SouthKorea_Education KOSIS download.py."""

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
from statvar_imports.southkorea_statistics.education import download


class EducationDownloadTest(unittest.TestCase):

    def test_table_specs_cover_all_five_kedi_levels(self) -> None:
        self.assertEqual(
            [(s.name, s.tbl_id, s.start_year, s.header_rows,
              s.min_cols_per_year, s.min_data_rows) for s in download.TABLES],
            [
                ('elementary_school', 'DT_1963003_002', 2011, 3, 15, 72),
                ('high_school', 'DT_1963003_004', 2013, 5, 56, 72),
                ('junior_college', 'DT_1963003_011', 2013, 4, 29, 72),
                ('kindergarten', 'DT_1963003_001', 2014, 3, 17, 72),
                ('middle_school', 'DT_1963003_003', 2013, 4, 27, 72),
            ],
        )
        for spec in download.TABLES:
            self.assertEqual(spec.org_id, '334')
            self.assertEqual(spec.view_code, 'MT_ETITLE')
            self.assertEqual(spec.list_id, 'H1_2')
            self.assertIsNone(spec.fixed_end_year)
            self.assertEqual(spec.expected_leading_headers,
                             ('By province(1)', 'Classification(1)'))

    def test_download_all_delegates_to_shared_helper(self) -> None:
        with mock.patch.object(kosis_download,
                               'download_all',
                               autospec=True,
                               return_value=['a.csv']) as mock_dl:
            result = download.download_all('/tmp/out',
                                           end_year=2026,
                                           chunk_size=4)
        self.assertEqual(result, ['a.csv'])
        mock_dl.assert_called_once_with(
            '/tmp/out',
            tables=download.TABLES,
            import_label='education',
            end_year=2026,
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
            'download.py', '--output_dir=out_rel', '--end_year=2026',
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
            end_year=2026,
            chunk_size=download.DEFAULT_CHUNK_YEARS,
            timeout=kosis_download.DEFAULT_TIMEOUT_SECS,
            max_retries=kosis_download.DEFAULT_MAX_RETRIES,
            retry_delay=kosis_download.DEFAULT_RETRY_DELAY_SECS,
            retry_backoff=kosis_download.DEFAULT_RETRY_BACKOFF,
        )


if __name__ == '__main__':
    unittest.main()
