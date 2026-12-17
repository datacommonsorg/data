# Copyright 2023 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#         https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
'''Tests for download_util.py'''

import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SCRIPT_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)
sys.path.append(_SCRIPT_DIR)

import download_util

from util import redaction


class DownloadUtilTest(unittest.TestCase):

    def setUp(self):
        # Setup a response for non-existant URL for latest tests
        download_util.set_test_url_download_response('http://test.case.com/',
                                                     {'id': 123},
                                                     {"name": "abc"})
        download_util.set_test_url_download_response(
            url='gs://myproject/mybucket/config.json',
            params={},
            response=b'{"param": "value"}')

    def tearDown(self):
        download_util._PREFILLED_RESPONSE.clear()

    @mock.patch('download_util.requests_cache.enabled')
    @mock.patch('download_util.requests.get')
    def test_request_url(self, mock_get, mock_cache_enabled):
        mock_response = mock.MagicMock()
        mock_response.ok = True
        mock_response.json.return_value = {
            'entities': [{
                'node': 'india',
                'candidates': [{
                    'dcid': 'country/IND'
                }]
            }]
        }
        mock_get.return_value = mock_response

        # Download URL with GET parameters
        url = 'https://api.datacommons.org/v2/resolve'
        params = {'nodes': ['india'], 'property': '<-description->dcid'}
        response = download_util.request_url(url=url,
                                             params=params,
                                             output='JSON')
        self.assertTrue(isinstance(response, dict))
        try:
            nodes = response['entities'][0]['candidates']
        except (KeyError, TypeError) as e:
            self.fail(
                f'Failed to parse nodes from API response. Check response structure. Error: {e}. Response: {response}'
            )
        country_dcids = [node.get('dcid', '') for node in nodes]
        self.assertIn('country/IND', country_dcids)
        mock_get.assert_called_once_with(url,
                                         headers={},
                                         params=params,
                                         timeout=30)

    def test_prefilled_url(self):
        test_response = download_util.request_url(url='http://test.case.com/',
                                                  params={'id': 123},
                                                  output='json')
        self.assertEqual({'name': 'abc'}, test_response)

    def test_download_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            filename = os.path.join(tmp_dir, 'test.json')
            download_util.download_file_from_url(
                url='gs://myproject/mybucket/config.json', output_file=filename)
            self.assertTrue(os.path.exists(filename))
            with open(filename) as fp:
                contents = fp.read()
                self.assertEqual('{"param": "value"}', contents)

    def test_request_url_scopes_http_cache_to_env_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            mock_response = mock.MagicMock()
            mock_response.ok = True
            mock_response.text = 'ok'
            seen_installed = []

            def fake_get(*args, **kwargs):
                seen_installed.append(
                    download_util.requests_cache.is_installed())
                return mock_response

            with mock.patch.dict(os.environ, {'DC_HTTP_CACHE_DIR': tmp_dir}):
                with mock.patch('download_util.requests.get',
                                side_effect=fake_get):
                    result = download_util.request_url(
                        url='https://example.com/data.txt',
                        use_cache=True,
                    )
            self.assertEqual(result, 'ok')
            self.assertEqual(seen_installed, [True])
            self.assertFalse(download_util.requests_cache.is_installed())
            self.assertTrue(
                os.path.exists(os.path.join(tmp_dir, 'http_cache.sqlite')))

    @mock.patch('download_util.time.sleep')
    @mock.patch('download_util.logging.warning')
    @mock.patch('download_util.requests_cache.enabled')
    @mock.patch('download_util.requests.post')
    def test_request_url_logs_warning_on_http_error(self, mock_post,
                                                    mock_cache_enabled,
                                                    mock_warning, mock_sleep):
        mock_response = mock.MagicMock()
        mock_response.ok = False
        mock_response.status_code = 503
        mock_response.reason = 'Service Unavailable'
        mock_post.return_value = mock_response

        url = 'https://example.com/api'
        result = download_util.request_url(url=url,
                                           params={'k': 'v'},
                                           method='POST',
                                           retries=2,
                                           retry_secs=1)

        self.assertIsNone(result)
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(mock_warning.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    @mock.patch('download_util.time.sleep')
    @mock.patch('download_util.logging.warning')
    @mock.patch('download_util.requests_cache.enabled')
    @mock.patch('download_util.requests.post')
    def test_request_url_does_not_retry_on_client_error(self, mock_post,
                                                        mock_cache_enabled,
                                                        mock_warning,
                                                        mock_sleep):
        mock_response = mock.MagicMock()
        mock_response.ok = False
        mock_response.status_code = 404
        mock_response.reason = 'Not Found'
        mock_post.return_value = mock_response

        url = 'https://example.com/api'
        result = download_util.request_url(url=url,
                                           params={'k': 'v'},
                                           method='POST',
                                           retries=3,
                                           retry_secs=1)

        self.assertIsNone(result)
        self.assertEqual(mock_post.call_count, 1)
        self.assertEqual(mock_warning.call_count, 1)
        self.assertEqual(mock_sleep.call_count, 0)

    @mock.patch('download_util.time.sleep')
    @mock.patch('download_util.logging.warning')
    @mock.patch('download_util.requests_cache.enabled')
    @mock.patch('download_util.requests.post')
    def test_request_url_retries_on_429(self, mock_post, mock_cache_enabled,
                                        mock_warning, mock_sleep):
        mock_response = mock.MagicMock()
        mock_response.ok = False
        mock_response.status_code = 429
        mock_response.reason = 'Too Many Requests'
        mock_post.return_value = mock_response

        url = 'https://example.com/api'
        result = download_util.request_url(url=url,
                                           params={'k': 'v'},
                                           method='POST',
                                           retries=2,
                                           retry_secs=1)

        self.assertIsNone(result)
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(mock_warning.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    @mock.patch('download_util.time.sleep')
    @mock.patch('download_util.logging.warning')
    @mock.patch('download_util.requests_cache.enabled')
    @mock.patch('download_util.requests.post')
    def test_request_url_logs_warning_on_connection_exception(
            self, mock_post, mock_cache_enabled, mock_warning, mock_sleep):
        mock_post.side_effect = download_util.requests.exceptions.SSLError(
            'certificate has expired')

        url = 'https://example.com/api'
        result = download_util.request_url(url=url,
                                           params={'k': 'v'},
                                           method='POST',
                                           retries=2,
                                           retry_secs=1)

        self.assertIsNone(result)
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(mock_warning.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    @mock.patch('download_util.time.sleep')
    @mock.patch('download_util.logging.warning')
    @mock.patch('download_util.requests_cache.enabled')
    @mock.patch('download_util.requests.post')
    def test_request_url_retries_on_read_timeout(self, mock_post,
                                                 mock_cache_enabled,
                                                 mock_warning, mock_sleep):
        mock_post.side_effect = download_util.requests.exceptions.ReadTimeout(
            'timed out reading response')

        url = 'https://example.com/api'
        result = download_util.request_url(url=url,
                                           params={'k': 'v'},
                                           method='POST',
                                           retries=2,
                                           retry_secs=1)

        self.assertIsNone(result)
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(mock_warning.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    def test_request_url_redacts_secrets_in_info_and_debug_logs(self):
        mock_response = mock.MagicMock()
        mock_response.ok = True
        mock_response.text = 'ok'
        url = 'https://api.example.com/v1/data?key=test-url-key&page=1'
        params = {'key': 'test-param-key', 'format': 'json'}
        headers = {'X-API-Key': 'test-header-key', 'Accept': 'application/json'}

        with mock.patch('download_util.requests.get',
                        return_value=mock_response) as mock_get:
            with self.assertLogs('absl', level='DEBUG') as logs:
                result = download_util.request_url(url=url,
                                                   params=params,
                                                   headers=headers,
                                                   output='text')

        self.assertEqual(result, 'ok')
        mock_get.assert_called_once_with(url,
                                         headers=headers,
                                         params=params,
                                         timeout=30)
        all_logs = '\n'.join(logs.output)
        self.assertIn(f'key={redaction.REDACTED}', all_logs)
        self.assertIn(f"'key': '{redaction.REDACTED}'", all_logs)
        self.assertIn(f"'X-API-Key': '{redaction.REDACTED}'", all_logs)
        self.assertIn('page=1', all_logs)
        self.assertIn("'Accept': 'application/json'", all_logs)
        self.assertNotIn('test-url-key', all_logs)
        self.assertNotIn('test-param-key', all_logs)
        self.assertNotIn('test-header-key', all_logs)

    def test_request_url_redacts_url_in_http_error_warning(self):
        mock_response = mock.MagicMock()
        mock_response.ok = False
        mock_response.status_code = 403
        mock_response.reason = 'Forbidden'

        with mock.patch('download_util.requests.get',
                        return_value=mock_response):
            with self.assertLogs('absl', level='WARNING') as logs:
                result = download_util.request_url(
                    url='https://api.example.com/v1?key=test-maps-key',
                    retries=1)

        self.assertIsNone(result)
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f'key={redaction.REDACTED}', logs.output[0])
        self.assertNotIn('test-maps-key', logs.output[0])

    def test_request_url_redacts_url_and_exception_in_warning(self):
        err = download_util.requests.exceptions.ConnectionError(
            'Failed connecting to https://api.example.com/v1?key=test-maps-key')

        with mock.patch('download_util.requests.get', side_effect=err):
            with self.assertLogs('absl', level='WARNING') as logs:
                result = download_util.request_url(
                    url='https://api.example.com/v1?key=test-maps-key',
                    retries=1)

        self.assertIsNone(result)
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f'key={redaction.REDACTED}', logs.output[0])
        self.assertNotIn('test-maps-key', logs.output[0])

    def test_download_file_from_url_redacts_url_in_info_log(self):
        mock_response = mock.MagicMock()
        mock_response.ok = True
        mock_response.content = b'hello'

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = os.path.join(tmp_dir, 'out.csv')
            with mock.patch('download_util.requests.get',
                            return_value=mock_response):
                with self.assertLogs('absl', level='INFO') as logs:
                    saved = download_util.download_file_from_url(
                        url='https://api.example.com/data.csv?key=test-dc-key',
                        output_file=out_path)

        self.assertEqual(saved, out_path)
        all_logs = '\n'.join(logs.output)
        self.assertIn(f'key={redaction.REDACTED}', all_logs)
        self.assertNotIn('test-dc-key', all_logs)

    def test_download_file_from_url_redacts_url_and_params_in_error_log(self):
        mock_response = mock.MagicMock()
        mock_response.ok = False
        mock_response.status_code = 404
        mock_response.reason = 'Not Found'

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = os.path.join(tmp_dir, 'out.csv')
            with mock.patch('download_util.requests.get',
                            return_value=mock_response):
                with self.assertLogs('absl', level='ERROR') as logs:
                    saved = download_util.download_file_from_url(
                        url='https://api.example.com/data.csv?key=test-dc-key',
                        params={'api_key': 'test-param-key'},
                        output_file=out_path,
                        retries=1)

        self.assertIsNone(saved)
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f'key={redaction.REDACTED}', logs.output[0])
        self.assertIn(f"'api_key': '{redaction.REDACTED}'", logs.output[0])
        self.assertNotIn('test-dc-key', logs.output[0])
        self.assertNotIn('test-param-key', logs.output[0])

    def test_request_url_skips_http_cache_for_query_secret(self):
        mock_response = mock.MagicMock()
        mock_response.ok = True
        mock_response.text = 'ok'
        seen_installed = []

        def fake_get(*args, **kwargs):
            seen_installed.append(download_util.requests_cache.is_installed())
            return mock_response

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.dict(os.environ, {'DC_HTTP_CACHE_DIR': tmp_dir}):
                with mock.patch('download_util.requests.get',
                                side_effect=fake_get):
                    result = download_util.request_url(
                        url='https://example.com/data?key=test-search-key',
                        use_cache=True)
            cache_exists = os.path.exists(
                os.path.join(tmp_dir, 'http_cache.sqlite'))

        self.assertEqual(result, 'ok')
        self.assertEqual(seen_installed, [False])
        self.assertFalse(cache_exists)

    def test_request_url_skips_http_cache_for_header_secret(self):
        mock_response = mock.MagicMock()
        mock_response.ok = True
        mock_response.text = 'ok'
        seen_installed = []

        def fake_get(*args, **kwargs):
            seen_installed.append(download_util.requests_cache.is_installed())
            return mock_response

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.dict(os.environ, {'DC_HTTP_CACHE_DIR': tmp_dir}):
                with mock.patch('download_util.requests.get',
                                side_effect=fake_get):
                    result = download_util.request_url(
                        url='https://example.com/data',
                        headers={'X-API-Key': 'test-dc-key'},
                        use_cache=True)
            cache_exists = os.path.exists(
                os.path.join(tmp_dir, 'http_cache.sqlite'))

        self.assertEqual(result, 'ok')
        self.assertEqual(seen_installed, [False])
        self.assertFalse(cache_exists)

    def test_request_url_skips_http_cache_for_path_secret(self):
        mock_response = mock.MagicMock()
        mock_response.ok = True
        mock_response.text = 'ok'
        seen_installed = []

        def fake_get(*args, **kwargs):
            seen_installed.append(download_util.requests_cache.is_installed())
            return mock_response

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.dict(os.environ, {'DC_HTTP_CACHE_DIR': tmp_dir}):
                with mock.patch('download_util.requests.get',
                                side_effect=fake_get):
                    result = download_util.request_url(
                        url='https://example.com/api/area/csv/'
                        'test-firms-key/VIIRS/world/1',
                        use_cache=True)
            cache_exists = os.path.exists(
                os.path.join(tmp_dir, 'http_cache.sqlite'))

        self.assertEqual(result, 'ok')
        self.assertEqual(seen_installed, [False])
        self.assertFalse(cache_exists)

    def test_request_url_omits_response_repr_and_redacts_reason(self):
        ok_resp = mock.MagicMock()
        ok_resp.ok = True
        ok_resp.status_code = 200
        ok_resp.text = 'ok'
        ok_resp.__str__.return_value = (
            '<CachedResponse [200] https://api.example.com?key=repr-secret>')

        with mock.patch('download_util.requests.get', return_value=ok_resp):
            with self.assertLogs('absl', level='DEBUG') as debug_logs:
                result = download_util.request_url(
                    url='https://example.com/public', output='text')

        self.assertEqual(result, 'ok')
        all_debug = '\n'.join(debug_logs.output)
        self.assertIn('status=200', all_debug)
        self.assertNotIn('repr-secret', all_debug)

        err_resp = mock.MagicMock()
        err_resp.ok = False
        err_resp.status_code = 403
        err_resp.reason = 'Denied https://api.example.com?key=reason-secret'

        with mock.patch('download_util.requests.get', return_value=err_resp):
            with self.assertLogs('absl', level='WARNING') as warn_logs:
                err_result = download_util.request_url(
                    url='https://example.com/public', retries=1)

        self.assertIsNone(err_result)
        self.assertIn(f'key={redaction.REDACTED}', warn_logs.output[0])
        self.assertNotIn('reason-secret', warn_logs.output[0])


if __name__ == '__main__':
    unittest.main()
