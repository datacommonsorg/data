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
sys.path.append(_SCRIPT_DIR)

import download_util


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

    @mock.patch('download_util.requests.get')
    def test_download_file_forwards_headers(self, mock_get):
        mock_response = mock.MagicMock()
        mock_response.ok = True
        mock_response.content = b'hello'
        mock_get.return_value = mock_response
        headers = {'User-Agent': 'DataCommons-Import/1.0'}

        with tempfile.TemporaryDirectory() as tmp_dir:
            filename = os.path.join(tmp_dir, 'test.txt')
            result = download_util.download_file_from_url(
                url='https://example.com/test.txt',
                output_file=filename,
                headers=headers)
            self.assertEqual(result, filename)
            with open(filename, 'rb') as fp:
                self.assertEqual(fp.read(), b'hello')

        mock_get.assert_called_once_with('https://example.com/test.txt',
                                         headers=headers,
                                         params={},
                                         timeout=30)

    @mock.patch('download_util.requests.get')
    def test_download_file_default_headers(self, mock_get):
        mock_response = mock.MagicMock()
        mock_response.ok = True
        mock_response.content = b'hello'
        mock_get.return_value = mock_response

        with tempfile.TemporaryDirectory() as tmp_dir:
            filename = os.path.join(tmp_dir, 'test.txt')
            result = download_util.download_file_from_url(
                url='https://example.com/test.txt', output_file=filename)
            self.assertEqual(result, filename)

        mock_get.assert_called_once_with('https://example.com/test.txt',
                                         headers={},
                                         params={},
                                         timeout=30)

    @mock.patch('download_util.logging.debug')
    @mock.patch('download_util.requests.get')
    def test_download_file_omits_header_values_from_debug_logs(
            self, mock_get, mock_debug):
        mock_response = mock.MagicMock()
        mock_response.ok = True
        mock_response.content = b'hello'
        mock_get.return_value = mock_response
        secret = 'Bearer test-secret-token'

        with tempfile.TemporaryDirectory() as tmp_dir:
            filename = os.path.join(tmp_dir, 'test.txt')
            download_util.download_file_from_url(
                url='https://example.com/test.txt',
                output_file=filename,
                headers={
                    'Authorization': secret,
                    'X-API-Key': 'api-key-value',
                })

        logged = '\n'.join(
            call.args[0] for call in mock_debug.call_args_list if call.args)
        self.assertNotIn(secret, logged)
        self.assertNotIn('api-key-value', logged)
        self.assertIn("header_keys:['Authorization', 'X-API-Key']", logged)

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


if __name__ == '__main__':
    unittest.main()
