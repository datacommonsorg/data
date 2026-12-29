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
"""Unit tests for statvar_imports/us_census/pep/download_util.py."""

import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

_PEP_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_PEP_DIR, '../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_census.pep import download_util


def _make_mock_response(
    status_code: int = 200,
    headers: dict = None,
    chunks: list = None,
):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.iter_content.return_value = chunks if chunks is not None else []
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            f'HTTP {status_code}', response=resp)
    else:
        resp.raise_for_status.return_value = None
    return resp


class TestDownloadUtil(unittest.TestCase):
    """Tests for shared PEP download politeness, WAF bypass, and historic-URL filtering."""

    def test_create_retry_session_is_polite_and_single_layer(self):
        session = download_util.create_retry_session()
        try:
            ua = session.headers.get('User-Agent', '')
            self.assertEqual(ua, download_util.DEFAULT_USER_AGENT)
            self.assertIn('DataCommonsImport/1.0', ua)
            self.assertNotIn('Mozilla', ua)

            adapter = session.get_adapter('https://www2.census.gov')
            self.assertEqual(adapter.max_retries.total, 0)
            self.assertEqual(adapter._pool_maxsize, 1)
            self.assertEqual(adapter._pool_connections, 1)
            self.assertEqual(session._pep_max_attempts,
                             download_util.DEFAULT_MAX_ATTEMPTS)
        finally:
            session.close()

    def test_is_historic_census_url(self):
        pre_2010_urls = [
            'https://www2.census.gov/programs-surveys/popest/tables/1900-1980/national/asrh/pe-11-1962.csv',
            'https://www2.census.gov/programs-surveys/popest/datasets/1980-1990/counties/asrh/pe-02.csv',
            'https://www2.census.gov/programs-surveys/popest/datasets/1990-2000/intercensal/national/us-est90int-07.csv',
            'https://www2.census.gov/programs-surveys/popest/datasets/2000-2010/intercensal/county/co-est00int-alldata-10.csv',
            'https://www2.census.gov/programs-surveys/popest/tables/2000-2009/state/totals/na-est2009-01.csv',
        ]
        for url in pre_2010_urls:
            self.assertTrue(
                download_util.is_historic_census_url(url, historic_before=2010),
                url)
            self.assertFalse(
                download_util.is_historic_census_url(url, historic_before=0),
                url)

        live_urls = [
            'https://www2.census.gov/programs-surveys/popest/tables/2010-2019/national/totals/na-est2019-01.xlsx',
            'https://www2.census.gov/programs-surveys/popest/datasets/2010-2020/counties/asrh/CC-EST2020-ALLDATA.csv',
            'https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/counties/asrh/cc-est2025-alldata.csv',
            'https://www2.census.gov/programs-surveys/popest/tables/2020-2026/national/totals/NA-EST2026-POP.xlsx',
            'https://example.com/other.csv',
        ]
        for url in live_urls:
            self.assertFalse(
                download_util.is_historic_census_url(url, historic_before=2010),
                url)

    def test_is_html_response_supports_strings_responses_and_waf_body(self):
        self.assertTrue(download_util.is_html_response('text/html'))
        resp = mock.MagicMock()
        resp.headers = {'Content-Type': 'text/html; charset=utf-8'}
        self.assertTrue(download_util.is_html_response(resp))
        self.assertTrue(
            download_util.is_html_response(
                'text/csv',
                b'<html><head><title>Request Rejected</title></head><body>The requested URL was rejected.</body></html>',
            ))
        self.assertFalse(
            download_util.is_html_response('text/csv',
                                           b'SUMLEV,STATE,COUNTY\n'))

    def test_append_cache_buster_preserves_query_and_replaces_cb(self):
        url = 'https://www2.census.gov/test.csv?foo=bar&_cb=old'
        busted = download_util.append_cache_buster(url, token='12345')
        self.assertIn('foo=bar', busted)
        self.assertIn('_cb=12345', busted)
        self.assertNotIn('_cb=old', busted)

    def test_parse_retry_after_seconds_and_cap(self):
        self.assertEqual(download_util.parse_retry_after('42'), 42.0)
        self.assertEqual(
            download_util.parse_retry_after('99999', max_seconds=900.0), 900.0)
        self.assertIsNone(download_util.parse_retry_after('not-a-date'))

    @mock.patch('statvar_imports.us_census.pep.download_util.time.sleep')
    def test_head_cache_busts_only_after_waf_html_and_resets_breaker(
            self, mock_sleep):
        session = download_util.create_retry_session(min_request_interval=0)
        seen_urls = []
        responses = [
            _make_mock_response(200,
                                {'Content-Type': 'text/html; charset=utf-8'}),
            _make_mock_response(200, {'Content-Type': 'text/csv'}),
        ]

        def fake_head(url, **kwargs):
            seen_urls.append(url)
            return responses.pop(0)

        session.head = fake_head
        resp = download_util.head_with_html_retry(
            session, 'https://www2.census.gov/test.csv')

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(seen_urls), 2)
        self.assertNotIn('_cb=', seen_urls[0])
        self.assertIn('_cb=', seen_urls[1])
        self.assertEqual(session._pep_circuit_breaker.consecutive_blocks, 0)
        self.assertFalse(session._pep_circuit_breaker.tripped)
        mock_sleep.assert_called_once()
        session.close()

    @mock.patch('statvar_imports.us_census.pep.download_util.time.sleep')
    def test_head_does_not_retry_404(self, mock_sleep):
        session = download_util.create_retry_session(min_request_interval=0)
        session.head = mock.MagicMock(return_value=_make_mock_response(
            404, {'Content-Type': 'text/html'}))
        resp = download_util.head_with_html_retry(
            session, 'https://www2.census.gov/missing.csv')
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(session.head.call_count, 1)
        mock_sleep.assert_not_called()
        session.close()

    @mock.patch('statvar_imports.us_census.pep.download_util.time.sleep')
    def test_download_cache_busts_only_on_waf_body_and_writes_atomically(
            self, mock_sleep):
        session = download_util.create_retry_session(min_request_interval=0)
        seen_urls = []
        waf_resp = _make_mock_response(
            200,
            {'Content-Type': 'application/octet-stream'},
            [b'<html><head><title>Request Rejected</title></head></html>'],
        )
        ok_resp = _make_mock_response(
            200,
            {'Content-Type': 'text/csv'},
            [b'COL1,COL2\n', b'1,2\n'],
        )

        def fake_get(url, **kwargs):
            seen_urls.append(url)
            return waf_resp if len(seen_urls) == 1 else ok_resp

        session.get = fake_get
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'out.csv')
            download_util.download_with_retry(
                session, 'https://www2.census.gov/co-est00int-alldata-10.csv',
                dest)
            with open(dest, 'rb') as f:
                self.assertEqual(f.read(), b'COL1,COL2\n1,2\n')

        self.assertEqual(len(seen_urls), 2)
        self.assertNotIn('_cb=', seen_urls[0])
        self.assertIn('_cb=', seen_urls[1])
        self.assertFalse(session._pep_circuit_breaker.tripped)
        mock_sleep.assert_called_once()
        session.close()

    @mock.patch('statvar_imports.us_census.pep.download_util.time.sleep')
    def test_download_honours_retry_after_on_429(self, mock_sleep):
        session = download_util.create_retry_session(min_request_interval=0)
        seen_urls = []
        r429 = _make_mock_response(429, {'Retry-After': '17'})
        ok_resp = _make_mock_response(200, {'Content-Type': 'text/csv'},
                                      [b'a,b\n1,2\n'])

        def fake_get(url, **kwargs):
            seen_urls.append(url)
            return r429 if len(seen_urls) == 1 else ok_resp

        session.get = fake_get
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'out.csv')
            download_util.download_with_retry(
                session, 'https://www2.census.gov/data.csv', dest)
        # 429 should not append _cb and should sleep exact Retry-After.
        self.assertNotIn('_cb=', seen_urls[0])
        self.assertNotIn('_cb=', seen_urls[1])
        mock_sleep.assert_called_once_with(17.0)
        session.close()

    @mock.patch('statvar_imports.us_census.pep.download_util.time.sleep')
    def test_circuit_breaker_trips_after_3_consecutive_403_blocks(
            self, mock_sleep):
        session = download_util.create_retry_session(
            min_request_interval=0, circuit_breaker_threshold=3)
        session.get = mock.MagicMock(return_value=_make_mock_response(403))

        with tempfile.TemporaryDirectory() as tmp_dir:
            for idx in range(3):
                with self.assertRaises(download_util.TransientDownloadError):
                    download_util.download_with_retry(
                        session,
                        f'https://www2.census.gov/file_{idx}.csv',
                        os.path.join(tmp_dir, f'f_{idx}.csv'),
                    )
            self.assertTrue(session._pep_circuit_breaker.tripped)
            self.assertEqual(session.get.call_count, 3)

            # 4th call must raise CircuitBreakerOpenError without sending HTTP request.
            with self.assertRaises(download_util.CircuitBreakerOpenError):
                download_util.download_with_retry(
                    session,
                    'https://www2.census.gov/file_3.csv',
                    os.path.join(tmp_dir, 'f_3.csv'),
                )
            self.assertEqual(session.get.call_count, 3)
        mock_sleep.assert_not_called()
        session.close()

    @mock.patch('statvar_imports.us_census.pep.download_util.time.sleep')
    def test_single_waf_url_does_not_trip_default_circuit_breaker(
            self, mock_sleep):
        """A single WAF-blocked URL under default retries (4) must increment breaker once, not trip threshold (3)."""
        session = download_util.create_retry_session(min_request_interval=0)
        session.head = mock.MagicMock(return_value=_make_mock_response(
            200, {'Content-Type': 'text/html'}))

        with self.assertRaises(download_util.TransientDownloadError):
            download_util.head_with_html_retry(
                session,
                'https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/test.csv',
            )

        self.assertEqual(session.head.call_count,
                         download_util.DEFAULT_MAX_ATTEMPTS)
        breaker = download_util._get_session_circuit_breaker(session)
        self.assertEqual(breaker.consecutive_blocks, 1)
        self.assertFalse(breaker.tripped)
        session.close()

    @mock.patch('statvar_imports.us_census.pep.download_util.time.sleep')
    def test_single_429_url_does_not_trip_default_circuit_breaker(
            self, mock_sleep):
        """A single HTTP 429 URL under default retries (4) must exhaust all 4 attempts and increment breaker once."""
        session = download_util.create_retry_session(min_request_interval=0)
        session.get = mock.MagicMock(
            return_value=_make_mock_response(429, {'Retry-After': '1'}))

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'out.csv')
            with self.assertRaises(download_util.TransientDownloadError):
                download_util.download_with_retry(
                    session,
                    'https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/test.csv',
                    dest,
                )

        self.assertEqual(session.get.call_count,
                         download_util.DEFAULT_MAX_ATTEMPTS)
        breaker = download_util._get_session_circuit_breaker(session)
        self.assertEqual(breaker.consecutive_blocks, 1)
        self.assertFalse(breaker.tripped)
        session.close()

    @mock.patch('statvar_imports.us_census.pep.download_util.time.sleep')
    def test_download_retries_on_content_length_mismatch_and_skips_for_gzip(
            self, mock_sleep):
        """Truncated bodies with Content-Length (and no/identity Content-Encoding) must retry; gzip skips check."""
        session = download_util.create_retry_session(min_request_interval=0)
        truncated_resp = _make_mock_response(
            200,
            {
                'Content-Type': 'text/csv',
                'Content-Length': '100',
            },
            [b'partial'],
        )
        full_body = b'a,b\n1,2\n'
        full_resp = _make_mock_response(
            200,
            {
                'Content-Type': 'text/csv',
                'Content-Length': str(len(full_body)),
            },
            [full_body],
        )
        session.get = mock.MagicMock(side_effect=[truncated_resp, full_resp])

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'out.csv')
            download_util.download_with_retry(
                session, 'https://www2.census.gov/data.csv', dest)
            with open(dest, 'rb') as f:
                self.assertEqual(f.read(), full_body)
        self.assertEqual(session.get.call_count, 2)
        mock_sleep.assert_called_once()

        # Compressed response: decoded body length differs from wire Content-Length and must succeed.
        gzip_resp = _make_mock_response(
            200,
            {
                'Content-Type': 'text/csv',
                'Content-Encoding': 'gzip',
                'Content-Length': '5',
            },
            [b'decompressed,body,longer,than,5\n'],
        )
        session.get = mock.MagicMock(return_value=gzip_resp)
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'gzip.csv')
            download_util.download_with_retry(
                session, 'https://www2.census.gov/gzip.csv', dest)
            with open(dest, 'rb') as f:
                self.assertEqual(f.read(), b'decompressed,body,longer,than,5\n')
        self.assertEqual(session.get.call_count, 1)
        session.close()

    @mock.patch('statvar_imports.us_census.pep.download_util.time.sleep')
    def test_download_retries_on_chunked_encoding_error(self, mock_sleep):
        """Mid-stream ChunkedEncodingError must retry and succeed on subsequent attempt."""
        import requests as req_lib

        session = download_util.create_retry_session(min_request_interval=0)

        def broken_chunks(chunk_size=65536):
            yield b'col1,col2\n'
            raise req_lib.exceptions.ChunkedEncodingError('premature EOF')

        broken_resp = _make_mock_response(200, {'Content-Type': 'text/csv'})
        broken_resp.iter_content.side_effect = broken_chunks
        ok_resp = _make_mock_response(200, {'Content-Type': 'text/csv'},
                                      [b'col1,col2\n1,2\n'])
        session.get = mock.MagicMock(side_effect=[broken_resp, ok_resp])

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'out.csv')
            download_util.download_with_retry(
                session, 'https://www2.census.gov/chunked.csv', dest)
            with open(dest, 'rb') as f:
                self.assertEqual(f.read(), b'col1,col2\n1,2\n')
        self.assertEqual(session.get.call_count, 2)
        mock_sleep.assert_called_once()
        session.close()

    def test_validate_historic_before_accepts_supported_and_rejects_intermediate(
            self):
        self.assertEqual(download_util.validate_historic_before(0), 0)
        self.assertEqual(download_util.validate_historic_before(2010), 2010)
        for bad in (-1, 1990, 2000, 2009, 2020):
            with self.assertRaises(ValueError):
                download_util.validate_historic_before(bad)

    def test_save_raw_download_bytes_preserves_unmodified_content(self):
        payload = b'SUMLEV,STATE,COUNTY,POPESTIMATE2025\n040,01,000,5100000\n'
        url = ('https://www2.census.gov/programs-surveys/popest/datasets/'
               '2020-2025/counties/asrh/cc-est2025-alldata.csv')
        with tempfile.TemporaryDirectory() as tmp_dir:
            saved = download_util.save_raw_download_bytes(tmp_dir, url, payload)
            self.assertEqual(os.path.basename(saved),
                             '2020-2025_cc-est2025-alldata.csv')
            with open(saved, 'rb') as f:
                self.assertEqual(f.read(), payload)


if __name__ == '__main__':
    unittest.main()
