# Copyright 2026 Google LLC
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
"""Unit tests for download_fbi_publication_data.py."""

import os
import tempfile
import unittest
from unittest import mock
import zipfile

import requests

if __package__:
    from . import download_fbi_publication_data as dl
else:
    import download_fbi_publication_data as dl


class DownloadFbiPublicationDataTest(unittest.TestCase):

    def test_is_target_table_member_accepts_legacy_and_hate_crime_prefix(self):
        self.assertTrue(
            dl._is_target_table_member(
                'Table_1_Incidents_Offenses_Victims_and_Known_Offenders_by_Bias_Motivation_2023.xlsx',
                '2023'))
        self.assertTrue(
            dl._is_target_table_member(
                'Table_11_Offenses_Offense_Type_by_Participating_State_and Federal_2021.xls',
                '2021'))
        self.assertTrue(
            dl._is_target_table_member(
                'Hate_Crime_Table_14_Zero_Data_Submitted_per_Quarter_by_State_Federal_and_Agency_2025.xlsx',
                '2025'))
        # Skip nested State Cuts, docs, non-table files, and macOS metadata.
        self.assertFalse(
            dl._is_target_table_member(
                'Table 13 State Cuts/Table_13_Alabama_Hate_Crime_2023.xlsx',
                '2023'))
        self.assertFalse(
            dl._is_target_table_member(
                'Table 14 State Cuts/Table_14_Wyoming_2022.xlsx', '2022'))
        self.assertFalse(
            dl._is_target_table_member(
                '2025 HATE CRIME DOCUMENTS/Hate Crime Methodology.pdf', '2025'))
        self.assertFalse(
            dl._is_target_table_member(
                'Hate_Crime_Number_of_Participating_Agencies_2025.xlsx',
                '2025'))
        self.assertFalse(
            dl._is_target_table_member(
                '__MACOSX/._Hate_Crime_Table_1_2025.xlsx', '2025'))
        self.assertFalse(
            dl._is_target_table_member('Hate_Crime_Table_15_Extra_2025.xlsx',
                                       '2025'))

    def test_process_zip_file_extracts_matching_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'hate_crime_2025.zip')
            expected_files = [
                f'Hate_Crime_Table_{i}_Data_2025.xlsx' for i in range(1, 15)
            ]
            with zipfile.ZipFile(zip_path, 'w') as zf:
                for fname in expected_files:
                    zf.writestr(fname, f'table-{fname}'.encode('utf-8'))
                zf.writestr('Table 13 State Cuts/Table_13_Alabama_2025.xlsx',
                            b'statecut')
                zf.writestr('2025 HATE CRIME DOCUMENTS/methodology.pdf', b'pdf')

            count = dl.process_zip_file(zip_path, tmp_dir, '2025')
            self.assertEqual(count, 14)
            self.assertFalse(os.path.exists(zip_path))
            self.assertEqual(sorted(os.listdir(tmp_dir)),
                             sorted(expected_files))

    def test_process_zip_file_raises_when_any_table_missing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'partial_2025.zip')
            with zipfile.ZipFile(zip_path, 'w') as zf:
                for i in range(1, 15):
                    if i == 13:
                        continue
                    zf.writestr(f'Hate_Crime_Table_{i}_Data_2025.xlsx', b'data')

            with self.assertRaisesRegex(ValueError, r'\[13\]'):
                dl.process_zip_file(zip_path, tmp_dir, '2025')
            self.assertFalse(os.path.exists(zip_path))

    def test_process_zip_file_raises_when_no_tables_match(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'empty_2025.zip')
            with zipfile.ZipFile(zip_path, 'w') as zf:
                zf.writestr('readme.txt', b'no tables')

            with self.assertRaises(ValueError):
                dl.process_zip_file(zip_path, tmp_dir, '2025')
            self.assertFalse(os.path.exists(zip_path))

    def test_redact_url_strips_aws_signed_query(self):
        signed = ('https://bucket.s3.amazonaws.com/hate_crime_2025.zip'
                  '?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=secret123')
        self.assertEqual(
            dl._redact_url(signed),
            'https://bucket.s3.amazonaws.com/hate_crime_2025.zip?<redacted>')
        plain = 'https://cde.ucr.cjis.gov/LATEST/s3/signedurl?key=hate_crime_2025.zip'
        self.assertEqual(dl._redact_url(plain), plain)

    def test_request_with_retry_recovers_from_503(self):
        fail_resp = mock.MagicMock()
        fail_resp.status_code = 503
        fail_resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            '503 Server Error')
        ok_resp = mock.MagicMock()
        ok_resp.status_code = 200
        ok_resp.raise_for_status.return_value = None

        session = mock.MagicMock()
        session.get.side_effect = [fail_resp, ok_resp]

        with mock.patch.object(dl.time, 'sleep'):
            resp = dl._request_with_retry(session,
                                          'https://example.com/file',
                                          timeout=10,
                                          stream=True)
        self.assertIs(resp, ok_resp)
        self.assertEqual(session.get.call_count, 2)
        fail_resp.close.assert_called_once()

    def test_request_with_retry_fails_fast_on_4xx_and_closes_response(self):
        not_found_resp = mock.MagicMock()
        not_found_resp.status_code = 404
        not_found_resp.raise_for_status.side_effect = (
            requests.exceptions.HTTPError('404 Not Found'))

        session = mock.MagicMock()
        session.get.return_value = not_found_resp

        with mock.patch.object(dl.time, 'sleep') as mock_sleep:
            with self.assertRaises(requests.exceptions.HTTPError):
                dl._request_with_retry(session,
                                       'https://example.com/missing',
                                       timeout=10,
                                       stream=True)
        self.assertEqual(session.get.call_count, 1)
        mock_sleep.assert_not_called()
        not_found_resp.close.assert_called_once()

    def test_request_with_retry_exhausts_5xx_and_closes_all_responses(self):
        fail_resps = []
        for _ in range(dl._MAX_RETRIES):
            r = mock.MagicMock()
            r.status_code = 502
            r.raise_for_status.side_effect = requests.exceptions.HTTPError(
                '502 Bad Gateway')
            fail_resps.append(r)

        session = mock.MagicMock()
        session.get.side_effect = fail_resps

        with mock.patch.object(dl.time, 'sleep') as mock_sleep:
            with self.assertRaises(RuntimeError):
                dl._request_with_retry(session,
                                       'https://example.com/flaky',
                                       timeout=10,
                                       stream=True)
        self.assertEqual(session.get.call_count, dl._MAX_RETRIES)
        self.assertEqual(mock_sleep.call_count, dl._MAX_RETRIES - 1)
        for r in fail_resps:
            r.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
