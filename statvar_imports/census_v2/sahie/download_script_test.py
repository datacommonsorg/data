# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#             https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os
import sys
import tempfile
import unittest
from unittest.mock import Mock
from unittest.mock import patch

import requests

# Adjust the path to import the script under test
_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_PATH)
sys.modules.pop('download_script', None)
import download_script


def _make_mock_response(status_code: int = 200,
                        headers: dict = None,
                        body: bytes = b'',
                        url: str = 'https://example.com/test.zip') -> Mock:
    """Builds a requests.Response-like Mock with streaming and text support."""
    resp = Mock()
    resp.status_code = status_code
    resp.headers = headers if headers is not None else {}
    resp.url = url
    resp.content = body
    resp.text = body.decode('utf-8', errors='replace')
    resp.iter_content.return_value = [body] if body else []
    resp.raise_for_status.return_value = None
    return resp


class DownloadScriptTest(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.raw_files_dir = os.path.join(self.test_dir.name, 'raw_files')
        self.input_files_dir = os.path.join(self.test_dir.name, 'input_files')
        os.makedirs(self.raw_files_dir, exist_ok=True)
        os.makedirs(self.input_files_dir, exist_ok=True)

    def tearDown(self):
        self.test_dir.cleanup()

    def test_clean_csv_file(self):
        dummy_content = (
            'This is a description line to be removed.\n'
            'Fields year, version, statefips, countyfips, geocat are documented below.\n'
            'Year,Version,Statefips,Countyfips,Geocat\n'
            '2022,1,01,001,County\n')
        dummy_content_encoded = dummy_content.encode('utf-8')

        raw_path = os.path.join(self.raw_files_dir, 'sahie-2022.csv')
        out_path = os.path.join(self.input_files_dir, 'sahie-2022.csv')
        with open(raw_path, 'wb') as f:
            f.write(dummy_content_encoded)

        download_script.clean_csv_file(raw_path, out_path)

        with open(out_path, 'r', encoding='utf-8') as f:
            cleaned_content = f.read()
        with open(raw_path, 'r', encoding='utf-8') as f:
            preserved_raw = f.read()

        expected_content = ('Year,Version,Statefips,Countyfips,Geocat\n'
                            '2022,1,01,001,County\n')
        self.assertEqual(cleaned_content, expected_content)
        self.assertEqual(preserved_raw, dummy_content)

    def test_clean_csv_file_latin1_encoding(self):
        dummy_content = (
            'SAHIE preamble note - Doña Ana County.\n'
            'year,version,statefips,countyfips,geocat,county_name\n'
            '2022,1,35,013,50,Doña Ana County\n')
        dummy_content_encoded = dummy_content.encode('latin-1')

        with tempfile.NamedTemporaryFile(mode='wb',
                                         delete=False,
                                         dir=self.test_dir.name) as tmp:
            tmp.write(dummy_content_encoded)
            tmp_path = tmp.name

        download_script.clean_csv_file(tmp_path)

        with open(tmp_path, 'r', encoding='utf-8') as f:
            cleaned_content = f.read()

        expected_content = (
            'year,version,statefips,countyfips,geocat,county_name\n'
            '2022,1,35,013,50,Doña Ana County\n')
        self.assertEqual(cleaned_content, expected_content)

    def test_clean_csv_file_missing_header_raises(self):
        dummy_content = 'Invalid file content without required header columns\n'
        with tempfile.NamedTemporaryFile(mode='w',
                                         encoding='utf-8',
                                         delete=False,
                                         dir=self.test_dir.name) as tmp:
            tmp.write(dummy_content)
            tmp_path = tmp.name

        with self.assertRaises(RuntimeError):
            download_script.clean_csv_file(tmp_path)

    def test_discover_published_years_parses_index_and_excludes_supplemental(
            self):
        index_html = (
            '<html><head><title>Index of estimates-acs</title></head><body>'
            '<a href="sahie-2017-csv.zip">sahie-2017-csv.zip</a>'
            '<a href="sahie-2018-csv.zip">sahie-2018-csv.zip</a>'
            '<a href="sahie-2019-csv.zip">sahie-2019-csv.zip</a>'
            '<a href="sahie-2020-csv.zip">sahie-2020-csv.zip</a>'
            '<a href="sahie-2021-csv.zip">sahie-2021-csv.zip</a>'
            '<a href="sahie-2022-csv.zip">sahie-2022-csv.zip</a>'
            '<a href="sahie-2023-csv.zip">sahie-2023-csv.zip</a>'
            '<a href="sahie-2023-sup-csv.zip">sahie-2023-sup-csv.zip</a>'
            '<a href="sahie-2024-csv.zip">sahie-2024-csv.zip</a>'
            '<a href="sahie-2024-txt.zip">sahie-2024-txt.zip</a>'
            '<a href="sahie-2027-csv.zip">sahie-2027-csv.zip</a>'
            '</body></html>')
        mock_session = Mock()
        mock_session.get.return_value = _make_mock_response(
            status_code=200,
            headers={'Content-Type': 'text/html; charset=ISO-8859-1'},
            body=index_html.encode('utf-8'))

        years = download_script._discover_published_years(
            session=mock_session,
            headers={},
            start_year=2018,
            current_year=2026,
            latest_required_year=2023,
            tries=1,
            delay=0)

        self.assertEqual(years, [2018, 2019, 2020, 2021, 2022, 2023, 2024])

    def test_discover_published_years_waf_block_returns_none(self):
        waf_html = (
            '<html><head><title>Request Rejected</title></head><body>'
            'The requested URL was rejected. Support ID: 12345</body></html>')
        mock_session = Mock()
        mock_session.get.return_value = _make_mock_response(
            status_code=200,
            headers={'Content-Type': 'text/html; charset=utf-8'},
            body=waf_html.encode('utf-8'))

        years = download_script._discover_published_years(
            session=mock_session,
            headers={},
            start_year=2018,
            current_year=2026,
            latest_required_year=2023,
            tries=1,
            delay=0)

        self.assertIsNone(years)

    def test_discover_published_years_missing_required_year_returns_none(self):
        index_html = ('<html><body>'
                      '<a href="sahie-2018-csv.zip">sahie-2018-csv.zip</a>'
                      '<a href="sahie-2019-csv.zip">sahie-2019-csv.zip</a>'
                      '</body></html>')
        mock_session = Mock()
        mock_session.get.return_value = _make_mock_response(
            status_code=200,
            headers={'Content-Type': 'text/html'},
            body=index_html.encode('utf-8'))

        years = download_script._discover_published_years(
            session=mock_session,
            headers={},
            start_year=2018,
            current_year=2026,
            latest_required_year=2023,
            tries=1,
            delay=0)

        self.assertIsNone(years)

    def test_discover_published_years_network_error_returns_none(self):
        mock_session = Mock()
        mock_session.get.side_effect = requests.exceptions.ConnectionError(
            'network down')

        years = download_script._discover_published_years(
            session=mock_session,
            headers={},
            start_year=2018,
            current_year=2026,
            latest_required_year=2023,
            tries=1,
            delay=0)

        self.assertIsNone(years)

    def test_is_year_url_available_valid_zip_returns_true(self):
        mock_session = Mock()
        mock_session.head.return_value = _make_mock_response(
            status_code=200, headers={'Content-Type': 'application/zip'})
        mock_session.get.return_value = _make_mock_response(
            status_code=206,
            headers={'Content-Type': 'application/zip'},
            body=b'PK\x03\x04dummyzip')

        available = download_script._is_year_url_available(
            'https://example.com/sahie-2024-csv.zip',
            session=mock_session,
            tries=3,
            delay=0)

        self.assertTrue(available)
        self.assertEqual(mock_session.head.call_count, 1)
        self.assertEqual(mock_session.get.call_count, 1)

    def test_is_year_url_available_404_returns_false_immediately(self):
        mock_session = Mock()
        mock_session.head.return_value = _make_mock_response(status_code=404)

        available = download_script._is_year_url_available(
            'https://example.com/sahie-2025-csv.zip',
            session=mock_session,
            tries=3,
            delay=0)

        self.assertFalse(available)
        self.assertEqual(mock_session.head.call_count, 1)
        self.assertEqual(mock_session.get.call_count, 0)

    def test_is_year_url_available_soft_200_waf_html_confirmed_404_returns_false(
            self):
        # Simulates the exact b/595556389 failure: Cloudflare serves a cached
        # HTTP 200 text/html F5 WAF 'Request Rejected' page for an unpublished
        # year, while a cache-busted origin probe returns HTTP 404.
        waf_body = (
            b'<html><head><title>Request Rejected</title></head><body>'
            b'The requested URL was rejected. Support ID: 9104687535154204252'
            b'</body></html>')
        mock_session = Mock()
        mock_session.head.side_effect = [
            _make_mock_response(status_code=200,
                                headers={
                                    'Content-Type': 'text/html; charset=utf-8',
                                    'cf-cache-status': 'HIT',
                                    'age': '433183',
                                }),
            _make_mock_response(status_code=404),
        ]
        mock_session.get.return_value = _make_mock_response(
            status_code=206,
            headers={'Content-Type': 'text/html; charset=utf-8'},
            body=waf_body)

        available = download_script._is_year_url_available(
            'https://example.com/sahie-2025-csv.zip',
            session=mock_session,
            tries=3,
            delay=0)

        self.assertFalse(available)
        self.assertEqual(mock_session.head.call_count, 2)
        self.assertIn('_cb=', mock_session.head.call_args_list[1].args[0])

    def test_is_year_url_available_soft_200_waf_html_persistent_returns_false(
            self):
        waf_headers = {'Content-Type': 'text/html; charset=utf-8'}
        waf_body = b'<html><head><title>Request Rejected</title></head></html>'
        mock_session = Mock()
        mock_session.head.return_value = _make_mock_response(
            status_code=200, headers=waf_headers)
        mock_session.get.return_value = _make_mock_response(status_code=206,
                                                            headers=waf_headers,
                                                            body=waf_body)

        available = download_script._is_year_url_available(
            'https://example.com/sahie-2025-csv.zip',
            session=mock_session,
            tries=3,
            delay=0)

        self.assertFalse(available)
        self.assertEqual(mock_session.head.call_count, 2)

    def test_is_year_url_available_cached_waf_recovers_via_cache_buster_zip(
            self):
        mock_session = Mock()
        mock_session.head.side_effect = [
            _make_mock_response(status_code=200,
                                headers={
                                    'Content-Type': 'text/html; charset=utf-8',
                                    'cf-cache-status': 'HIT',
                                }),
            _make_mock_response(status_code=200,
                                headers={'Content-Type': 'application/zip'}),
        ]
        mock_session.get.side_effect = [
            _make_mock_response(
                status_code=206,
                headers={'Content-Type': 'text/html; charset=utf-8'},
                body=b'<html>Request Rejected</html>'),
            _make_mock_response(status_code=206,
                                headers={'Content-Type': 'application/zip'},
                                body=b'PK\x03\x04validzip'),
        ]

        available = download_script._is_year_url_available(
            'https://example.com/sahie-2025-csv.zip',
            session=mock_session,
            tries=3,
            delay=0)

        self.assertTrue(available)
        self.assertEqual(mock_session.head.call_count, 2)

    def test_is_year_url_available_missing_zip_magic_bytes_returns_false(self):
        mock_session = Mock()
        mock_session.head.side_effect = [
            _make_mock_response(status_code=200,
                                headers={'Content-Type': 'application/zip'}),
            _make_mock_response(status_code=404),
        ]
        mock_session.get.return_value = _make_mock_response(
            status_code=206,
            headers={'Content-Type': 'application/zip'},
            body=b'<html>Not actually a zip</html>')

        available = download_script._is_year_url_available(
            'https://example.com/sahie-2025-csv.zip',
            session=mock_session,
            tries=3,
            delay=0)

        self.assertFalse(available)

    def test_is_year_url_available_head_405_falls_back_to_range_get(self):
        mock_session = Mock()
        mock_session.head.return_value = _make_mock_response(status_code=405)
        mock_session.get.return_value = _make_mock_response(
            status_code=206,
            headers={'Content-Type': 'application/zip'},
            body=b'PK\x03\x04validzip')

        available = download_script._is_year_url_available(
            'https://example.com/sahie-2024-csv.zip',
            session=mock_session,
            tries=3,
            delay=0)

        self.assertTrue(available)
        self.assertEqual(mock_session.get.call_count, 1)

    def test_is_year_url_available_retries_transient_503_then_succeeds(self):
        mock_session = Mock()
        resp_503 = _make_mock_response(status_code=503)
        resp_200 = _make_mock_response(
            status_code=200, headers={'Content-Type': 'application/zip'})
        mock_session.head.side_effect = [resp_503, resp_200]
        mock_session.get.return_value = _make_mock_response(
            status_code=206,
            headers={'Content-Type': 'application/zip'},
            body=b'PK\x03\x04validzip')

        available = download_script._is_year_url_available(
            'https://example.com/sahie-2023-csv.zip',
            session=mock_session,
            tries=3,
            delay=0,
            backoff=1)

        self.assertTrue(available)
        self.assertEqual(mock_session.head.call_count, 2)

    def test_is_year_url_available_raises_on_persistent_server_error(self):
        mock_session = Mock()
        resp_503 = _make_mock_response(status_code=503)
        mock_session.head.return_value = resp_503

        with self.assertRaises(RuntimeError):
            download_script._is_year_url_available(
                'https://example.com/sahie-2023-csv.zip',
                session=mock_session,
                tries=2,
                delay=0,
                backoff=1)

        self.assertEqual(mock_session.head.call_count, 2)

    @patch.object(download_script, '_probe_zip_url', return_value='non_zip')
    @patch.object(download_script, 'download_file', side_effect=[False, True])
    def test_download_year_archive_recovers_via_cache_buster(
            self, mock_download, mock_probe):
        mock_session = Mock()
        download_script._download_year_archive(
            year=2024,
            year_url='https://example.com/sahie-2024-csv.zip',
            session=mock_session,
            headers={})

        self.assertEqual(mock_download.call_count, 2)
        self.assertEqual(mock_download.call_args_list[0].kwargs['url'],
                         'https://example.com/sahie-2024-csv.zip')
        self.assertIn('_cb=', mock_download.call_args_list[1].kwargs['url'])
        mock_probe.assert_called_once()

    @patch.object(download_script, '_probe_zip_url', return_value='non_zip')
    @patch.object(download_script, 'download_file', return_value=False)
    def test_download_year_archive_raises_when_cache_buster_also_fails(
            self, mock_download, mock_probe):
        mock_session = Mock()
        with self.assertRaises(RuntimeError):
            download_script._download_year_archive(
                year=2024,
                year_url='https://example.com/sahie-2024-csv.zip',
                session=mock_session,
                headers={})

        self.assertEqual(mock_download.call_count, 2)
        mock_probe.assert_called_once()

    @patch.object(download_script,
                  '_discover_published_years',
                  return_value=[2018, 2019, 2020, 2021, 2022, 2023])
    @patch.object(download_script, '_is_year_url_available')
    @patch.object(download_script, 'download_file')
    @patch.object(download_script,
                  'clean_csv_file',
                  wraps=download_script.clean_csv_file)
    def test_main_success_with_directory_index(self, mock_clean, mock_download,
                                               mock_available, mock_discover):

        def side_effect_download(url, output_folder, **kwargs):
            year = url.split('/')[-1].split('?')[0].replace('.zip',
                                                            '').split('-')[1]
            dummy_csv_path = os.path.join(output_folder, f'sahie_{year}.csv')
            dummy_zip_path = os.path.join(output_folder,
                                          f'sahie-{year}-csv.zip')
            with open(dummy_csv_path, 'w') as f:
                f.write('Preamble\nyear,version,statefips,countyfips,geocat\n'
                        f'{year},1,01,000,40\n')
            with open(dummy_zip_path, 'w') as f:
                f.write('dummy_zip')
            return True

        mock_download.side_effect = side_effect_download

        # Seed a stale file in input_files to verify cleanup before writing.
        stale_path = os.path.join(self.input_files_dir, 'sahie_2017.csv')
        with open(stale_path, 'w') as f:
            f.write('stale\n')

        with patch.object(download_script, '_RAW_DIRECTORY',
                          self.raw_files_dir), patch.object(
                              download_script, '_OUTPUT_DIRECTORY',
                              self.input_files_dir), patch.object(
                                  download_script, 'datetime') as mock_datetime:
            mock_datetime.datetime.now.return_value.year = 2023
            download_script.main(None)

        mock_discover.assert_called_once()
        mock_available.assert_not_called()
        self.assertEqual(mock_download.call_count, 6)
        self.assertEqual(mock_clean.call_count, 6)
        remaining_files = sorted(os.listdir(self.input_files_dir))
        self.assertNotIn('sahie_2017.csv', remaining_files)
        self.assertEqual(len(remaining_files), 6)
        self.assertTrue(all(f.endswith('.csv') for f in remaining_files))

    @patch.object(download_script,
                  '_discover_published_years',
                  return_value=None)
    @patch.object(download_script, '_is_year_url_available')
    @patch.object(download_script, 'download_file')
    @patch.object(download_script, 'clean_csv_file')
    @patch('absl.logging.warning')
    def test_main_fallback_unpublished_recent_year_stops_gracefully(
            self, mock_logging_warning, mock_clean, mock_download,
            mock_available, mock_discover):

        def side_effect_available(url, **kwargs):
            year = int(url.split('/')[-1].replace('.zip', '').split('-')[1])
            return year <= 2021

        def side_effect_download(url, output_folder, **kwargs):
            year = int(url.split('/')[-1].replace('.zip', '').split('-')[1])
            dummy_csv_path = os.path.join(output_folder, f'sahie_{year}.csv')
            with open(dummy_csv_path, 'w') as f:
                f.write('dummy_data')
            return True

        mock_available.side_effect = side_effect_available
        mock_download.side_effect = side_effect_download

        with patch.object(download_script, '_RAW_DIRECTORY',
                          self.raw_files_dir), patch.object(
                              download_script, '_OUTPUT_DIRECTORY',
                              self.input_files_dir), patch.object(
                                  download_script, 'datetime') as mock_datetime:
            mock_datetime.datetime.now.return_value.year = 2023
            download_script.main(None)

        # 2018..2020 are required (<= 2023 - 3 = 2020), 2021 is available,
        # 2022 returns False from _is_year_url_available and stops before download_file.
        mock_discover.assert_called_once()
        self.assertEqual(mock_download.call_count, 4)
        self.assertEqual(mock_clean.call_count, 4)
        self.assertTrue(mock_logging_warning.called)

    @patch.object(download_script,
                  '_discover_published_years',
                  return_value=None)
    @patch.object(download_script, '_is_year_url_available', return_value=True)
    @patch.object(download_script, '_probe_zip_url', return_value='non_zip')
    @patch.object(download_script, 'download_file')
    def test_main_published_recent_year_download_failure_raises_and_cleans_up(
            self, mock_download, mock_probe, mock_available, mock_discover):

        def side_effect_download(url, output_folder, **kwargs):
            year = int(
                url.split('/')[-1].split('?')[0].replace('.zip',
                                                         '').split('-')[1])
            if year <= 2021:
                with open(os.path.join(output_folder, f'sahie_{year}.csv'),
                          'w') as f:
                    f.write('uncleaned_preamble_data')
                return True
            return False

        mock_download.side_effect = side_effect_download

        with patch.object(download_script, '_RAW_DIRECTORY',
                          self.raw_files_dir), patch.object(
                              download_script, '_OUTPUT_DIRECTORY',
                              self.input_files_dir), patch.object(
                                  download_script, 'datetime') as mock_datetime:
            mock_datetime.datetime.now.return_value.year = 2023
            with self.assertRaises(RuntimeError):
                download_script.main(None)

        # Verify no uncleaned .csv files are written to input_files on failed run.
        self.assertEqual(os.listdir(self.input_files_dir), [])

    @patch.object(download_script,
                  '_discover_published_years',
                  return_value=None)
    @patch.object(download_script, '_probe_zip_url', return_value='not_found')
    @patch.object(download_script, 'download_file', return_value=False)
    @patch('absl.logging.error')
    def test_main_download_failure_on_required_year_raises(
            self, mock_logging_error, mock_download, mock_probe, mock_discover):
        with patch.object(download_script, '_RAW_DIRECTORY',
                          self.raw_files_dir), patch.object(
                              download_script, '_OUTPUT_DIRECTORY',
                              self.input_files_dir), patch.object(
                                  download_script, 'datetime') as mock_datetime:
            mock_datetime.datetime.now.return_value.year = 2021
            with self.assertRaises(RuntimeError):
                download_script.main(None)

        # 1 canonical attempt + 1 cache-busted retry on required year 2018.
        self.assertEqual(mock_download.call_count, 2)
        self.assertTrue(mock_logging_error.called)

    @patch.object(download_script,
                  '_discover_published_years',
                  return_value=[2018])
    @patch.object(download_script, 'download_file', return_value=True)
    def test_main_no_csv_files_raises(self, mock_download, mock_discover):
        with patch.object(download_script, '_RAW_DIRECTORY',
                          self.raw_files_dir), patch.object(
                              download_script, '_OUTPUT_DIRECTORY',
                              self.input_files_dir), patch.object(
                                  download_script, 'datetime') as mock_datetime:
            mock_datetime.datetime.now.return_value.year = 2018
            with self.assertRaises(RuntimeError):
                download_script.main(None)

    @patch.object(download_script,
                  '_discover_published_years',
                  return_value=[2018, 2019])
    @patch.object(download_script, 'download_file')
    def test_main_missing_extracted_csv_for_downloaded_year_raises(
            self, mock_download, mock_discover):

        def side_effect_download(url, output_folder, **kwargs):
            # Only create CSV for 2018; simulate 2019 extracting to wrong layout.
            if '2018' in url:
                with open(os.path.join(output_folder, 'sahie_2018.csv'),
                          'w') as f:
                    f.write('year,version,statefips,countyfips,geocat\n'
                            '2018,1,01,000,40\n')
            return True

        mock_download.side_effect = side_effect_download

        with patch.object(download_script, '_RAW_DIRECTORY',
                          self.raw_files_dir), patch.object(
                              download_script, '_OUTPUT_DIRECTORY',
                              self.input_files_dir), patch.object(
                                  download_script, 'datetime') as mock_datetime:
            mock_datetime.datetime.now.return_value.year = 2019
            with self.assertRaisesRegex(RuntimeError, '2019'):
                download_script.main(None)

        self.assertEqual(os.listdir(self.input_files_dir), [])


if __name__ == '__main__':
    unittest.main()
