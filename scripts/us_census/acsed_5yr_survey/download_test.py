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
"""Unit tests for the ACSED5YrSurvey raw downloader."""

import io
import json
import os
import tempfile
import unittest
from unittest import mock
import zipfile

import requests

from scripts.us_census.acsed_5yr_survey import download


def _make_mock_response(
    status_code: int = 200,
    content: bytes = b'',
    json_data: object = None,
) -> mock.MagicMock:
    """Creates a mock requests.Response object."""
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    if json_data is not None:
        raw = json.dumps(json_data).encode('utf-8')
        resp.content = raw
        resp.text = raw.decode('utf-8')
        resp.json.return_value = json_data
    else:
        resp.content = content
        resp.text = content.decode('utf-8', errors='replace')
        resp.json.side_effect = ValueError('Not JSON')
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(
            f'HTTP {status_code}', response=resp)
    else:
        resp.raise_for_status.return_value = None
    return resp


class YearDiscoveryTest(unittest.TestCase):
    """Tests NCES DatasetDropdown HTML parsing and year range discovery."""

    def test_parse_available_years_html_sorted_and_future_years(self):
        html = ('<select>'
                '<option value="acsProfile/2027">2023-2027</option>'
                '<option value="acsProfile/2012">2008-2012</option>'
                '<option value="acsProfile/2024">2020-2024</option>'
                '<option value="acsProfile/2024">2020-2024 duplicate</option>'
                "<option value='acsProfile/2009'>2005-2009</option>"
                '</select>')
        self.assertEqual(
            download.parse_available_years_html(html),
            [2009, 2012, 2024, 2027],
        )

    def test_parse_available_years_html_empty_raises(self):
        with self.assertRaises(ValueError):
            download.parse_available_years_html('<select></select>')

    def test_discover_available_years_filters_range(self):
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(
            200,
            json_data={
                'dropdownHtml': ('<option value="acsProfile/2009"></option>'
                                 '<option value="acsProfile/2011"></option>'
                                 '<option value="acsProfile/2012"></option>'
                                 '<option value="acsProfile/2017"></option>'
                                 '<option value="acsProfile/2024"></option>'
                                 '<option value="acsProfile/2027"></option>')
            },
        )
        self.assertEqual(
            download.discover_available_years(session,
                                              start_year=2012,
                                              end_year=0),
            [2012, 2017, 2024, 2027],
        )
        self.assertEqual(
            download.discover_available_years(session,
                                              start_year=2012,
                                              end_year=2024),
            [2012, 2017, 2024],
        )

    def test_discover_available_years_missing_dropdown_raises(self):
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(200, json_data={})
        with tempfile.TemporaryDirectory() as tmp:
            meta_dir = os.path.join(tmp, 'metadata')
            err_dir = os.path.join(tmp, 'errors')
            with self.assertRaises(ValueError):
                download.discover_available_years(session,
                                                  metadata_dir=meta_dir,
                                                  error_dir=err_dir)
            with open(os.path.join(meta_dir, 'dataset_dropdown.json'),
                      'rb') as f:
                self.assertEqual(f.read(), b'{}')

    def test_discover_available_years_saves_metadata_and_errors(self):
        payload = {
            'dropdownHtml': '<option value="acsProfile/2024"></option>',
        }
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(200, json_data=payload)
        with tempfile.TemporaryDirectory() as tmp:
            meta_dir = os.path.join(tmp, 'metadata')
            err_dir = os.path.join(tmp, 'errors')
            years = download.discover_available_years(session,
                                                      metadata_dir=meta_dir,
                                                      error_dir=err_dir)
            self.assertEqual(years, [2024])
            with open(os.path.join(meta_dir, 'dataset_dropdown.json'),
                      'rb') as f:
                self.assertEqual(json.loads(f.read()), payload)
            self.assertFalse(os.path.exists(err_dir))

        html_err = b'<html><body>Page Not Found</body></html>'
        session.post.return_value = _make_mock_response(200, content=html_err)
        with tempfile.TemporaryDirectory() as tmp:
            meta_dir = os.path.join(tmp, 'metadata')
            err_dir = os.path.join(tmp, 'errors')
            with self.assertRaisesRegex(ValueError, 'Soft-404'):
                download.discover_available_years(session,
                                                  metadata_dir=meta_dir,
                                                  error_dir=err_dir)
            self.assertFalse(
                os.path.exists(os.path.join(meta_dir, 'dataset_dropdown.json')))
            err_file = os.path.join(err_dir,
                                    'dataset_dropdown.json.attempt_1.error')
            with open(err_file, 'rb') as f:
                self.assertEqual(f.read(), html_err)


class HttpRetryAndValidationTest(unittest.TestCase):
    """Tests HTTP retry backoff, permanent errors, and soft-404 checks."""

    @mock.patch.object(download.time, 'sleep')
    def test_post_json_retries_transient_503_and_succeeds(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.post.side_effect = [
            _make_mock_response(503, content=b'Service Unavailable'),
            _make_mock_response(429, content=b'Too Many Requests'),
            _make_mock_response(200, json_data={'filename': 'ok.zip'}),
        ]
        result = download.post_json_with_retry(
            session,
            'https://example.test/api',
            {'iYear': 2024},
            max_retries=4,
            backoff_secs=1.0,
        )
        self.assertEqual(result, {'filename': 'ok.zip'})
        self.assertEqual(session.post.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    @mock.patch.object(download.time, 'sleep')
    def test_post_json_permanent_404_fails_without_retry(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(404,
                                                        content=b'Not Found')
        with self.assertRaisesRegex(RuntimeError, 'Permanent HTTP 404'):
            download.post_json_with_retry(
                session,
                'https://example.test/api',
                {'iYear': 2024},
                max_retries=4,
            )
        self.assertEqual(session.post.call_count, 1)
        mock_sleep.assert_not_called()

    @mock.patch.object(download.time, 'sleep')
    def test_download_bytes_rejects_soft_404_html(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_mock_response(
            200,
            content=(
                b'<!DOCTYPE html><html><head><title>404 - File or directory '
                b'not found</title></head><body>Page Not Found</body></html>'),
        )
        with self.assertRaisesRegex(ValueError, 'Soft-404'):
            download.download_bytes_with_retry(session,
                                               'https://example.test/file.zip')
        mock_sleep.assert_not_called()

    @mock.patch.object(download.time, 'sleep')
    def test_download_bytes_timeout_exhausts_retries(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = requests.exceptions.ReadTimeout('timed out')
        with self.assertRaisesRegex(RuntimeError, 'failed after 3 attempts'):
            download.download_bytes_with_retry(
                session,
                'https://example.test/file.zip',
                max_retries=3,
                backoff_secs=0.5,
            )
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    def test_request_and_download_table_zip_validates_payload_and_zip(self):
        session = mock.MagicMock(spec=requests.Session)
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr('CDP02_105_USSchoolDistrictAll_1.txt', 'GeoId\n')
        session.post.return_value = _make_mock_response(
            200,
            json_data={
                'filename': 'export.zip',
                'path': r'\programs\edge\tmp',
            },
        )
        session.get.return_value = _make_mock_response(
            200, content=zip_buf.getvalue())

        result = download.request_and_download_table_zip(
            session, 2024, '105', 'CDP02')
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(result)))
        session.post.assert_called_once()
        posted_json = session.post.call_args.kwargs['json']
        self.assertEqual(posted_json['iYear'], 2024)
        self.assertEqual(posted_json['sDataset'], 'acsprofile')
        self.assertEqual(
            posted_json['sTableAttrSets'],
            'CDP02---105-USSchoolDistrictAll-USSchoolDistrictAll',
        )
        session.get.assert_called_once()
        self.assertEqual(
            session.get.call_args.args[0],
            'https://nces.ed.gov/programs/edge/tmp/export.zip',
        )

    @mock.patch.object(download.time, 'sleep')
    def test_post_json_saves_transient_errors_and_final_response(
            self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.post.side_effect = [
            _make_mock_response(503, content=b'Service Unavailable'),
            _make_mock_response(429, content=b'Too Many Requests'),
            _make_mock_response(200, json_data={'filename': 'ok.zip'}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            resp_path = os.path.join(tmp, 'metadata', 'export.json')
            err_prefix = os.path.join(tmp, 'errors', 'export.json')
            result = download.post_json_with_retry(
                session,
                'https://example.test/api',
                {'iYear': 2024},
                max_retries=4,
                backoff_secs=1.0,
                response_path=resp_path,
                error_path_prefix=err_prefix,
            )
            self.assertEqual(result, {'filename': 'ok.zip'})
            self.assertEqual(mock_sleep.call_count, 2)
            with open(f'{err_prefix}.attempt_1.error', 'rb') as f:
                self.assertEqual(f.read(), b'Service Unavailable')
            with open(f'{err_prefix}.attempt_2.error', 'rb') as f:
                self.assertEqual(f.read(), b'Too Many Requests')
            with open(resp_path, 'rb') as f:
                self.assertEqual(f.read(), b'{"filename": "ok.zip"}')

    def test_post_json_saves_error_body_for_permanent_and_invalid_payloads(
            self):
        cases = [
            ('http_404', _make_mock_response(404, content=b'Not Found'),
             RuntimeError, b'Not Found'),
            ('soft_404',
             _make_mock_response(
                 200, content=b'<!DOCTYPE html><html>Page not found</html>'),
             ValueError, b'<!DOCTYPE html><html>Page not found</html>'),
            ('bad_json', _make_mock_response(200, content=b'{truncated'),
             ValueError, b'{truncated'),
            ('non_dict', _make_mock_response(200, json_data=[1, 2]), ValueError,
             b'[1, 2]'),
        ]
        for label, resp, exc_type, expected_bytes in cases:
            with self.subTest(
                    label=label), tempfile.TemporaryDirectory() as tmp:
                session = mock.MagicMock(spec=requests.Session)
                session.post.return_value = resp
                resp_path = os.path.join(tmp, f'{label}.json')
                with self.assertRaises(exc_type):
                    download.post_json_with_retry(
                        session,
                        'https://example.test/api',
                        {'iYear': 2024},
                        response_path=resp_path,
                    )
                self.assertFalse(os.path.exists(resp_path))
                with open(f'{resp_path}.attempt_1.error', 'rb') as f:
                    self.assertEqual(f.read(), expected_bytes)

    def test_post_json_error_save_oserror_does_not_mask_original_error(self):
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(404,
                                                        content=b'Not Found')
        with (
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(download,
                                  'atomic_write_bytes',
                                  side_effect=OSError('disk full')),
        ):
            with self.assertRaisesRegex(RuntimeError, 'Permanent HTTP 404'):
                download.post_json_with_retry(
                    session,
                    'https://example.test/api',
                    {'iYear': 2024},
                    error_path_prefix=os.path.join(tmp, 'export.json'),
                )

    @mock.patch.object(download.time, 'sleep')
    def test_download_bytes_saves_failed_and_successful_responses(
            self, mock_sleep):
        soft_404 = b'<html><body>404 - file or directory not found</body></html>'
        with tempfile.TemporaryDirectory() as tmp:
            session = mock.MagicMock(spec=requests.Session)
            session.get.return_value = _make_mock_response(200,
                                                           content=soft_404)
            err_prefix = os.path.join(tmp, 'errors', 'soft.zip')
            with self.assertRaisesRegex(ValueError, 'Soft-404'):
                download.download_bytes_with_retry(
                    session,
                    'https://example.test/soft.zip',
                    error_path_prefix=err_prefix,
                )
            with open(f'{err_prefix}.attempt_1.error', 'rb') as f:
                self.assertEqual(f.read(), soft_404)

            session.get.return_value = _make_mock_response(200, content=b'')
            empty_prefix = os.path.join(tmp, 'errors', 'empty.zip')
            with self.assertRaisesRegex(ValueError, 'Empty response body'):
                download.download_bytes_with_retry(
                    session,
                    'https://example.test/empty.zip',
                    error_path_prefix=empty_prefix,
                )
            with open(f'{empty_prefix}.attempt_1.error', 'rb') as f:
                self.assertEqual(f.read(), b'')

            session.get.side_effect = [
                _make_mock_response(502, content=b'Bad Gateway'),
                _make_mock_response(200, content=b'zip-payload'),
            ]
            ok_path = os.path.join(tmp, 'out', 'ok.zip')
            ok_err = os.path.join(tmp, 'errors', 'ok.zip')
            data = download.download_bytes_with_retry(
                session,
                'https://example.test/ok.zip',
                response_path=ok_path,
                error_path_prefix=ok_err,
            )
            self.assertEqual(data, b'zip-payload')
            self.assertEqual(mock_sleep.call_count, 1)
            with open(f'{ok_err}.attempt_1.error', 'rb') as f:
                self.assertEqual(f.read(), b'Bad Gateway')
            with open(ok_path, 'rb') as f:
                self.assertEqual(f.read(), b'zip-payload')

    def test_request_and_download_table_zip_rejects_corrupt_zip(self):
        session = mock.MagicMock(spec=requests.Session)
        export_meta = {
            'filename': 'bad.zip',
            'path': '/programs/edge/tmp',
        }
        session.post.return_value = _make_mock_response(200,
                                                        json_data=export_meta)
        session.get.return_value = _make_mock_response(200,
                                                       content=b'not a zip')
        with tempfile.TemporaryDirectory() as tmp:
            meta_dir = os.path.join(tmp, 'metadata')
            err_dir = os.path.join(tmp, 'errors')
            with self.assertRaisesRegex(ValueError, 'not a valid ZIP archive'):
                download.request_and_download_table_zip(
                    session,
                    2024,
                    '105',
                    'CDP02',
                    metadata_dir=meta_dir,
                    error_dir=err_dir,
                )
            with open(os.path.join(meta_dir, '2024_CDP02_105_export.json'),
                      'rb') as f:
                self.assertEqual(json.loads(f.read()), export_meta)
            with open(os.path.join(err_dir, '2024_CDP02_105.zip.error'),
                      'rb') as f:
                self.assertEqual(f.read(), b'not a zip')

    def test_request_and_download_table_zip_saves_empty_export_metadata(self):
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(200,
                                                        json_data={
                                                            'filename': '',
                                                            'path': ''
                                                        })
        with tempfile.TemporaryDirectory() as tmp:
            meta_dir = os.path.join(tmp, 'metadata')
            with self.assertRaisesRegex(ValueError, 'empty path/filename'):
                download.request_and_download_table_zip(session,
                                                        2024,
                                                        '105',
                                                        'CDP02',
                                                        metadata_dir=meta_dir)
            with open(os.path.join(meta_dir, '2024_CDP02_105_export.json'),
                      'rb') as f:
                self.assertEqual(json.loads(f.read()), {
                    'filename': '',
                    'path': '',
                })

    def test_invalid_max_retries_raises(self):
        session = mock.MagicMock(spec=requests.Session)
        with self.assertRaisesRegex(ValueError, 'max_retries must be >= 1'):
            download.post_json_with_retry(
                session,
                'https://example.test/api',
                {'iYear': 2024},
                max_retries=0,
            )
        with self.assertRaisesRegex(ValueError, 'max_retries must be >= 1'):
            download.download_bytes_with_retry(
                session,
                'https://example.test/file.zip',
                max_retries=0,
            )


class ZipExtractionAndDownloadTest(unittest.TestCase):
    """Tests ZIP extraction and atomic per-year raw downloads."""

    def test_extract_zip_to_year_dir_preserves_all_raw_and_metadata_files(self):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr('sub/', b'')
            zf.writestr('sub/CDP02_105_USSchoolDistrictAll_1.txt', 'a|b\n1|2\n')
            zf.writestr('sub/00_Codebook.xlsx', b'codebook-bytes')
            zf.writestr('sub/ACS-ED_RecordLayouts.xlsx', b'xlsx-bytes')
            zf.writestr('sub/ReadMe_2024.pdf', b'%PDF-1.4')
            zf.writestr('sub/ReadMe_Extra.pdf', b'%PDF-extra')
            zf.writestr('sub/notes.html', b'<p>notes</p>')
            zf.writestr(r'sub\README', b'plain-readme')

        with tempfile.TemporaryDirectory() as tmp:
            extracted = download.extract_zip_to_year_dir(
                zip_buf.getvalue(), tmp, 'CDP02')
            self.assertEqual(set(extracted.keys()), {'txt', 'xlsx', 'pdf'})
            self.assertEqual(os.path.basename(extracted['xlsx']),
                             'ACS-ED_RecordLayouts.xlsx')
            self.assertEqual(
                sorted(os.listdir(tmp)),
                [
                    '00_Codebook.xlsx',
                    'ACS-ED_RecordLayouts.xlsx',
                    'CDP02_105_USSchoolDistrictAll_1.txt',
                    'README',
                    'ReadMe_2024.pdf',
                    'ReadMe_Extra.pdf',
                    'notes.html',
                ],
            )
            for name in os.listdir(tmp):
                self.assertTrue(os.path.isfile(os.path.join(tmp, name)))
            with open(extracted['txt'], 'rb') as f:
                self.assertEqual(f.read(), b'a|b\n1|2\n')
            with open(extracted['pdf'], 'rb') as f:
                self.assertEqual(f.read(), b'%PDF-1.4')
            with open(os.path.join(tmp, 'notes.html'), 'rb') as f:
                self.assertEqual(f.read(), b'<p>notes</p>')
            with open(os.path.join(tmp, 'README'), 'rb') as f:
                self.assertEqual(f.read(), b'plain-readme')

    def test_extract_zip_missing_xlsx_raises(self):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr('CDP02_105.txt', 'a|b\n')
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, 'Missing RecordLayouts'):
                download.extract_zip_to_year_dir(zip_buf.getvalue(), tmp,
                                                 'CDP02')

    def test_download_year_raw_files_closes_sessions(self):
        created_sessions: list[mock.MagicMock] = []
        seen_dirs: list[tuple[str | None, str | None]] = []

        def _fake_build_session() -> mock.MagicMock:
            session = mock.MagicMock(spec=requests.Session)
            created_sessions.append(session)
            return session

        def _fake_request_zip(_session,
                              _year,
                              pop_code,
                              table_code,
                              metadata_dir=None,
                              error_dir=None):
            seen_dirs.append((metadata_dir, error_dir))
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as zf:
                zf.writestr(f'{table_code}_{pop_code}_test.txt', 'GeoId\n')
                zf.writestr('ACS-ED_2024_RecordLayouts.xlsx', b'xlsx-bytes')
            return buf.getvalue()

        with (
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(download,
                                  'build_session',
                                  side_effect=_fake_build_session),
                mock.patch.object(download,
                                  'request_and_download_table_zip',
                                  side_effect=_fake_request_zip),
        ):
            xlsx_path, table_paths = download.download_year_raw_files(
                2024, tmp, max_workers=2)
            self.assertTrue(os.path.exists(xlsx_path))
            self.assertEqual(len(table_paths), len(download.TABLE_SPECS))
            expected_pair = (os.path.join(tmp, 'metadata'),
                             os.path.join(tmp, 'errors'))
            self.assertEqual(seen_dirs,
                             [expected_pair] * len(download.TABLE_SPECS))

        self.assertGreaterEqual(len(created_sessions), 1)
        for session in created_sessions:
            session.close.assert_called_once()

    def test_download_year_raw_files_saves_bad_zip_and_cleans_staging(self):
        bad_buf = io.BytesIO()
        with zipfile.ZipFile(bad_buf, 'w') as zf:
            zf.writestr('CDP03_105_test.txt', 'GeoId\n')
        bad_bytes = bad_buf.getvalue()

        def _fake_request_zip(_session,
                              _year,
                              pop_code,
                              table_code,
                              metadata_dir=None,
                              error_dir=None):
            del metadata_dir, error_dir
            if table_code == 'CDP03':
                return bad_bytes
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as zf:
                zf.writestr(f'{table_code}_{pop_code}_test.txt', 'GeoId\n')
                zf.writestr('ACS-ED_2024_RecordLayouts.xlsx', b'xlsx-bytes')
            return buf.getvalue()

        with (
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(
                    download,
                    'build_session',
                    return_value=mock.MagicMock(spec=requests.Session)),
                mock.patch.object(download,
                                  'request_and_download_table_zip',
                                  side_effect=_fake_request_zip),
        ):
            with self.assertRaisesRegex(ValueError, 'Missing RecordLayouts'):
                download.download_year_raw_files(2024, tmp, max_workers=1)
            self.assertFalse(os.path.exists(os.path.join(tmp, '2024')))
            self.assertEqual(
                [d for d in os.listdir(tmp) if d.startswith('.tmp_')], [])
            err_zip = os.path.join(tmp, 'errors', '2024_CDP03_105.zip.error')
            with open(err_zip, 'rb') as f:
                self.assertEqual(f.read(), bad_bytes)

    def test_run_download_discovers_years_and_saves_dropdown_metadata(self):
        session = mock.MagicMock(spec=requests.Session)
        session.__enter__.return_value = session
        session.post.return_value = _make_mock_response(
            200,
            json_data={
                'dropdownHtml': '<option value="acsProfile/2024"></option>',
            },
        )
        with (
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(download,
                                  'build_session',
                                  return_value=session),
                mock.patch.object(download, 'download_year_raw_files') as
                mock_dl,
        ):
            years = download.run_download(tmp, max_workers=1)
            self.assertEqual(years, [2024])
            mock_dl.assert_called_once_with(2024, tmp, max_workers=1)
            self.assertTrue(
                os.path.isfile(
                    os.path.join(tmp, 'metadata', 'dataset_dropdown.json')))

    def test_run_download_uses_explicit_years_sorted(self):
        with (
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(download, 'download_year_raw_files') as
                mock_dl,
        ):
            years = download.run_download(tmp,
                                          explicit_years=[2024, 2017, 2024],
                                          max_workers=1)
        self.assertEqual(years, [2017, 2024])
        self.assertEqual(
            mock_dl.call_args_list,
            [
                mock.call(2017, tmp, max_workers=1),
                mock.call(2024, tmp, max_workers=1),
            ],
        )


if __name__ == '__main__':
    unittest.main()
