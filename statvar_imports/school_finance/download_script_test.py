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
"""Unit tests for download_script.py."""

import io
import os
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.school_finance import download_script


def _build_zip_bytes(members: dict[str, bytes]) -> bytes:
    """Creates an in-memory ZIP archive from a mapping of member paths to bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _make_mock_session(status_code: int = 200,
                       content_type: str = 'application/x-zip-compressed'):
    """Builds a mock requests.Session with a configured HEAD response."""
    mock_response = mock.MagicMock()
    mock_response.status_code = status_code
    mock_response.headers = {'Content-Type': content_type}
    mock_session = mock.MagicMock()
    mock_session.head.return_value = mock_response
    return mock_session


class DownloadScriptTest(unittest.TestCase):
    """Tests archive member filtering and download workflow."""

    def test_is_target_finance_file_matches_all_five_cycles(self):
        self.assertTrue(
            download_script._is_target_finance_file(
                2009, '2009-10 CRDC/School/CRDC_2009_10_School_Finance_1.xlsx'))
        self.assertTrue(
            download_script._is_target_finance_file(
                2011, '2011-12/School Finance Part 2.xlsx'))
        self.assertTrue(
            download_script._is_target_finance_file(
                2013,
                '2013-14 CRDC/School/CRDC-collected data file for Schools/'
                '16 School Expenditures.xlsx'))
        # Parent directory contains "Layouts", which must NOT reject the CSV.
        self.assertTrue(
            download_script._is_target_finance_file(
                2015, 'Data Files and Layouts/CRDC 2015-16 School Data.csv'))
        self.assertTrue(
            download_script._is_target_finance_file(
                2017, '2017-18-crdc-data-corrected-publication 2/'
                '2017-18 Public-Use Files/Data/SCH/CRDC/CSV/'
                'School Expenditures.csv'))

    def test_is_target_finance_file_rejects_lea_layout_and_artifacts(self):
        # Lock files and macOS metadata
        self.assertFalse(
            download_script._is_target_finance_file(
                2013,
                '2013-14 CRDC/School/CRDC-collected data file for Schools/'
                '~$16 School Expenditures.xlsx'))
        self.assertFalse(
            download_script._is_target_finance_file(
                2017, '__MACOSX/Data/SCH/CRDC/CSV/School Expenditures.csv'))
        # LEA directory and LEA basename
        self.assertFalse(
            download_script._is_target_finance_file(
                2009, '2009-10/LEA/School Finance.xlsx'))
        self.assertFalse(
            download_script._is_target_finance_file(
                2011, '2011-12/LEA_School_Finance.xlsx'))
        self.assertFalse(
            download_script._is_target_finance_file(
                2013, '2013-14 CRDC/LEA/16 School Expenditures.xlsx'))
        self.assertFalse(
            download_script._is_target_finance_file(
                2017, 'Data/LEA/CRDC/CSV/School Expenditures.csv'))
        # Layout files in basename
        self.assertFalse(
            download_script._is_target_finance_file(
                2015,
                'Data Files and Layouts/CRDC 2015-16 School Data Layout.csv'))
        self.assertFalse(
            download_script._is_target_finance_file(
                2017, 'Data/SCH/CRDC/CSV/School Expenditures Layout.csv'))
        # Wrong extensions or non-matching years
        self.assertFalse(
            download_script._is_target_finance_file(
                2013, '2013-14/School/16 School Expenditures.csv'))
        self.assertFalse(
            download_script._is_target_finance_file(
                2017, '2017-18/School Expenditures.xlsx'))
        self.assertFalse(
            download_script._is_target_finance_file(
                2020, '2020-21/School Expenditures.csv'))

    def test_download_crdc_files_all_cycles_end_to_end(self):
        archives_by_url = {
            download_script._BASE_URL.format(year_range='2009-10'):
                _build_zip_bytes({
                    'School/School Finance 1.xlsx': b'2009-part1',
                    'School/School Finance 2.xlsx': b'2009-part2',
                    'LEA/LEA School Finance.xlsx': b'skip-lea',
                }),
            download_script._BASE_URL.format(year_range='2011-12'):
                _build_zip_bytes({
                    'School/School Finance Part 1.xlsx': b'2011-part1',
                    'School/School Finance Part 2.xlsx': b'2011-part2',
                    '__MACOSX/School Finance Part 1.xlsx': b'skip-mac',
                }),
            download_script._BASE_URL.format(year_range='2013-14'):
                _build_zip_bytes({
                    '2013-14 CRDC/School/CRDC-collected data file for Schools/'
                    '16 School Expenditures.xlsx':
                        b'2013-xlsx',
                    '2013-14 CRDC/School/CRDC-collected data file for Schools/'
                    '~$16 School Expenditures.xlsx':
                        b'skip-lock',
                }),
            download_script._BASE_URL.format(year_range='2015-16'):
                _build_zip_bytes({
                    'Data Files and Layouts/CRDC 2015-16 School Data.csv':
                        b'2015-csv',
                    'Data Files and Layouts/'
                    'CRDC 2015-16 School Data File Layout.csv':
                        b'skip-layout',
                }),
            download_script._BASE_URL.format(year_range='2017-18'):
                _build_zip_bytes({
                    '2017-18-crdc-data-corrected-publication 2/'
                    '2017-18 Public-Use Files/Data/SCH/CRDC/CSV/'
                    'School Expenditures.csv':
                        b'2017-csv',
                    '2017-18 Public-Use Files/Data/LEA/CRDC/CSV/'
                    'School Expenditures.csv':
                        b'skip-lea',
                }),
        }

        seen_sessions = []

        def fake_download_file(url, output_folder, unzip, session=None):
            self.assertTrue(unzip)
            self.assertIsNotNone(session)
            seen_sessions.append(session)
            zip_bytes = archives_by_url[url]
            with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
                zf.extractall(output_folder)
            return True

        mock_session = _make_mock_session()
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_script,
                                   'download_file',
                                   side_effect=fake_download_file):
                files = download_script.download_crdc_files(
                    output_dir=tmp_dir, session=mock_session)

            basenames = sorted(os.path.basename(f) for f in files)
            self.assertEqual(
                basenames,
                [
                    'crdc_2009-10_school_finance_1.xlsx',
                    'crdc_2009-10_school_finance_2.xlsx',
                    'crdc_2011-12_school_finance_part_1.xlsx',
                    'crdc_2011-12_school_finance_part_2.xlsx',
                    'crdc_2013-14_16_school_expenditures.xlsx',
                    'crdc_2015-16_crdc_2015_16_school_data.csv',
                    'crdc_2017-18_school_expenditures.csv',
                ],
            )
            # Same requests.Session reused across all 5 HEAD and GET calls.
            self.assertEqual(mock_session.head.call_count, 5)
            self.assertEqual(len(seen_sessions), 5)
            self.assertEqual(len({id(s) for s in seen_sessions}), 1)
            # All temporary extraction directories cleaned up.
            entries = os.listdir(tmp_dir)
            self.assertEqual(sorted(entries), basenames)

    def test_download_crdc_files_raises_on_failed_download(self):
        mock_session = _make_mock_session()
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_script,
                                   'download_file',
                                   return_value=False):
                with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                    download_script.download_crdc_files(output_dir=tmp_dir,
                                                        survey_years=(2013,),
                                                        session=mock_session)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_crdc_files_rejects_soft_404_html_response(self):
        mock_session = _make_mock_session(
            status_code=200, content_type='text/html; charset=utf-8')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_script, 'download_file') as mock_dl:
                with self.assertRaisesRegex(RuntimeError, 'Soft 404'):
                    download_script.download_crdc_files(output_dir=tmp_dir,
                                                        survey_years=(2017,),
                                                        session=mock_session)
            mock_dl.assert_not_called()

    def test_download_crdc_files_rejects_permanent_http_error(self):
        mock_session = _make_mock_session(status_code=404,
                                          content_type='text/plain')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_script, 'download_file') as mock_dl:
                with self.assertRaisesRegex(RuntimeError, 'HTTP 404'):
                    download_script.download_crdc_files(output_dir=tmp_dir,
                                                        survey_years=(2017,),
                                                        session=mock_session)
            mock_dl.assert_not_called()

    def test_download_crdc_files_raises_on_insufficient_file_count(self):
        # 2009 requires 2 files; archive only has 1 valid file.
        one_file_zip = _build_zip_bytes({
            'School/School Finance 1.xlsx': b'only-one',
            'LEA/School Finance 2.xlsx': b'excluded-lea',
        })

        def fake_download_file(url, output_folder, unzip, session=None):
            del url, unzip, session
            with zipfile.ZipFile(io.BytesIO(one_file_zip), 'r') as zf:
                zf.extractall(output_folder)
            return True

        mock_session = _make_mock_session()
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download_script,
                                   'download_file',
                                   side_effect=fake_download_file):
                with self.assertRaisesRegex(RuntimeError,
                                            'Expected at least 2'):
                    download_script.download_crdc_files(output_dir=tmp_dir,
                                                        survey_years=(2009,),
                                                        session=mock_session)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_crdc_files_refreshes_and_prunes_stale_files(self):
        fresh_zip = _build_zip_bytes({
            'Data/SCH/CRDC/CSV/School Expenditures.csv': b'fresh-2017-data',
        })

        def fake_download_file(url, output_folder, unzip, session=None):
            del url, unzip, session
            with zipfile.ZipFile(io.BytesIO(fresh_zip), 'r') as zf:
                zf.extractall(output_folder)
            return True

        mock_session = _make_mock_session()
        with tempfile.TemporaryDirectory() as tmp_dir:
            stale_same = os.path.join(tmp_dir,
                                      'crdc_2017-18_school_expenditures.csv')
            stale_old_name = os.path.join(tmp_dir,
                                          'crdc_2017-18_obsolete_file.csv')
            unrelated_csv = os.path.join(tmp_dir, 'notes.csv')
            with open(stale_same, 'wb') as f:
                f.write(b'stale-data')
            with open(stale_old_name, 'wb') as f:
                f.write(b'obsolete-data')
            with open(unrelated_csv, 'wb') as f:
                f.write(b'unrelated')

            with mock.patch.object(download_script,
                                   'download_file',
                                   side_effect=fake_download_file) as mock_dl:
                files = download_script.download_crdc_files(
                    output_dir=tmp_dir,
                    survey_years=(2017,),
                    session=mock_session)

            mock_dl.assert_called_once()
            self.assertEqual(files, [stale_same])
            self.assertFalse(os.path.exists(stale_old_name))
            self.assertTrue(os.path.exists(unrelated_csv))
            with open(stale_same, 'rb') as f:
                self.assertEqual(f.read(), b'fresh-2017-data')

    def test_download_crdc_files_logs_get_status_when_head_returns_405(self):
        archive_zip = _build_zip_bytes({
            'Data/SCH/CRDC/CSV/School Expenditures.csv': b'2017-data',
        })

        def fake_download_file(url, output_folder, unzip, session=None):
            del url, unzip, session
            with zipfile.ZipFile(io.BytesIO(archive_zip), 'r') as zf:
                zf.extractall(output_folder)
            return True

        mock_session = _make_mock_session(status_code=405,
                                          content_type='text/plain')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with (mock.patch.object(download_script,
                                    'download_file',
                                    side_effect=fake_download_file),
                  mock.patch.object(download_script.log_util, 'log_struct') as
                  mock_log):
                files = download_script.download_crdc_files(
                    output_dir=tmp_dir,
                    survey_years=(2017,),
                    session=mock_session)

            self.assertEqual(len(files), 1)
            success_calls = [
                call.args[2] for call in mock_log.call_args_list if call.args[1]
                == 'CRDC archive download and extraction succeeded.'
            ]
            self.assertEqual(len(success_calls), 1)
            self.assertEqual(success_calls[0]['method'], 'GET')
            self.assertEqual(success_calls[0]['head_status_code'], 405)
            self.assertEqual(success_calls[0]['status_code'], 200)


if __name__ == '__main__':
    unittest.main()
