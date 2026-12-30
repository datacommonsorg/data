# Copyright 2025 Google LLC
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

import os
import sys
import unittest
from unittest.mock import Mock
from unittest.mock import patch

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_PATH)
sys.modules.pop('download_script', None)

import download_script


class DownloadScriptTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.addCleanup(download_script.redaction.clear_registered_secrets)

    @patch('download_script.google.auth.default',
           return_value=(None, 'test-project'))
    @patch('download_script.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_from_secret_manager(self, mock_client_cls, _):
        access = mock_client_cls.return_value.access_secret_version
        access.return_value.payload.data = b'fake-ndap-key\n'
        with patch.dict(os.environ, clear=True):
            self.assertEqual(download_script._get_api_key('7300'),
                             'fake-ndap-key')
        access.assert_called_once_with(
            name=
            'projects/test-project/secrets/ndap-api-key-7300/versions/latest')
        self.assertEqual(
            download_script.redaction.redact_text('key is fake-ndap-key'),
            'key is [REDACTED]')

    @patch('download_script.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_from_env_for_local_runs(self, mock_client_cls):
        with patch.dict(os.environ, {'NDAP_API_KEY_7300': 'fake-local-key'}):
            self.assertEqual(download_script._get_api_key('7300'),
                             'fake-local-key')
        mock_client_cls.assert_not_called()

    @patch('download_script.google.auth.default',
           return_value=(None, 'test-project'))
    @patch('download_script.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_rejects_empty_secret(self, mock_client_cls, _):
        access = mock_client_cls.return_value.access_secret_version
        access.return_value.payload.data = b' \n'
        with patch.dict(os.environ, clear=True):
            with self.assertRaises(ValueError):
                download_script._get_api_key('7300')

    @patch('download_script.google.auth.default', return_value=(None, None))
    def test_get_api_key_needs_a_project(self, _):
        with patch.dict(os.environ, clear=True):
            with self.assertRaisesRegex(ValueError, 'GOOGLE_CLOUD_PROJECT'):
                download_script._get_api_key('7300')

    @patch('download_script.download_util.requests.get')
    def test_download_data(self, mock_get):
        page1 = {
            'Data': [{
                'StateName': 'State1',
                'TRU': 'Total',
                'D7300_3': 'Male',
                'D7300_4': 'Category1',
                'D7300_5': '15-29',
                'I7300_6': {
                    'TotalPopulationWeight': 100
                },
                'I7300_7': {
                    'avg': 50
                },
                'I7300_8': {
                    'avg': 25
                },
                'Year': '2017'
            }]
        }
        mock_get.side_effect = [
            Mock(ok=True, json=Mock(return_value=page1)),
            Mock(ok=True, json=Mock(return_value={'Data': []})),
        ]

        with self.assertLogs(level='DEBUG') as logs:
            data = download_script.download_data('fake-ndap-key')

        self.assertEqual(len(data), 1)
        self.assertEqual(data[0][0], 'State1')
        self.assertEqual(data[0][8], '2017')
        self.assertEqual(data[0][9], '2018')

        params = [call.kwargs['params'] for call in mock_get.call_args_list]
        self.assertEqual([p['pageno'] for p in params], [1, 2])
        self.assertEqual(params[0]['API_Key'], 'fake-ndap-key')
        self.assertEqual(params[0]['ind'], 'I7300_6,I7300_7,I7300_8')
        self.assertNotIn('fake-ndap-key', '\n'.join(logs.output))

    @patch('download_script.download_util.request_url')
    def test_download_data_fails_on_ndap_error(self, mock_request):
        # NDAP reports errors with HTTP 200. The first body is its real answer
        # to an invalid key.
        for response in (
            {
                'IsError': False,
                'Message': 'Invalid API Key'
            },
            {
                'IsError': True,
                'Message': 'Server error',
                'Data': []
            },
        ):
            with self.subTest(response=response):
                mock_request.return_value = response
                with self.assertRaisesRegex(RuntimeError, response['Message']):
                    download_script.download_data('fake-ndap-key')

    @patch('download_script.download_util.request_url', return_value=None)
    def test_download_data_fails_when_request_fails(self, _):
        with self.assertRaisesRegex(RuntimeError, 'page 1'):
            download_script.download_data('fake-ndap-key')

    @patch('pandas.DataFrame')
    def test_preprocess_and_save(self, mock_df_constructor):
        # Sample data
        data = [('State1', 'Total', 'Male', 'Category1', '15-29', 100, 50, 25,
                 '2017', '2018', '2017', '2017')]

        # Run the function
        download_script.preprocess_and_save(data)

        # Get the DataFrame instance
        self.assertEqual(mock_df_constructor.call_count, 1)
        df_instance = mock_df_constructor.return_value

        # Check that to_csv was called on the instance with expected path in script dir
        expected_output_path = os.path.join(download_script._SCRIPT_PATH,
                                            'india_nss_health_ailments.csv')
        df_instance.to_csv.assert_called_once_with(expected_output_path,
                                                   index=False)

        # Check the data that was passed to the constructor
        constructor_args = mock_df_constructor.call_args
        passed_data = constructor_args[0][0]
        self.assertEqual(len(passed_data), 1)
        self.assertEqual(passed_data[0][0], 'State1')

        # Check the columns
        passed_columns = constructor_args[1]['columns']
        self.assertEqual(passed_columns[9], 'futureYear')

    @patch('pandas.DataFrame')
    def test_preprocess_and_save_empty_data(self, mock_df_constructor):
        download_script.preprocess_and_save([])
        mock_df_constructor.assert_not_called()

    @patch('download_script._get_api_key', return_value='fake-ndap-key')
    @patch('download_script.download_data')
    @patch('download_script.preprocess_and_save')
    def test_run(self, mock_preprocess_and_save, mock_download_data,
                 mock_get_api_key):
        mock_download_data.return_value = [('data',)]
        download_script.run()
        mock_get_api_key.assert_called_once_with('7300')
        mock_download_data.assert_called_once_with('fake-ndap-key')
        mock_preprocess_and_save.assert_called_once_with([('data',)])

    @patch('download_script._get_api_key', return_value='fake-ndap-key')
    @patch('download_script.download_data', return_value=[])
    def test_run_fails_when_no_rows(self, *_):
        with self.assertRaises(RuntimeError):
            download_script.run()


if __name__ == '__main__':
    unittest.main()
