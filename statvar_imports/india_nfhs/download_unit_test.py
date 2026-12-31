import os
import sys
import unittest
from unittest.mock import patch

import pandas as pd

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_SCRIPT_DIR))
for _path in (_SCRIPT_DIR, _REPO_ROOT, os.path.join(_REPO_ROOT, 'util')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

try:
    from statvar_imports.india_nfhs import download as main_script
except ImportError:
    import download as main_script

sys.modules['main_script'] = main_script

_fetch_api_data = getattr(main_script, '__fetch_api_data')
_extract_metadata_mapping = getattr(main_script, '__extract_metadata_mapping')
_flatten_data_records = getattr(main_script, '__flatten_data_records')
_hash_page_records = getattr(main_script, '__hash_page_records')
_preprocess_dataframe = getattr(main_script, '__preprocess_dataframe')
_generate_filename = getattr(main_script, '__generate_filename')
_process_ndap_api = getattr(main_script, '__process_ndap_api')


class TestNDAPScript(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.addCleanup(main_script.redaction.clear_registered_secrets)

    @patch('main_script.google.auth.default',
           return_value=(None, 'test-project'))
    @patch('main_script.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_from_secret_manager(self, mock_client_cls, _):
        """
        Test that _get_api_key reads the key for its dataset and redacts it.
        """
        access = mock_client_cls.return_value.access_secret_version
        access.return_value.payload.data = b'fake-ndap-key\n'
        with patch.dict(os.environ, clear=True):
            self.assertEqual(main_script._get_api_key('7034'), 'fake-ndap-key')
        access.assert_called_once_with(
            name=
            'projects/test-project/secrets/ndap-api-key-7034/versions/latest')
        self.assertEqual(
            main_script.redaction.redact_text('key is fake-ndap-key'),
            'key is [REDACTED]')

    @patch('main_script.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_from_env_for_local_runs(self, mock_client_cls):
        """
        Test that a local environment variable is used instead of the secret.
        """
        with patch.dict(os.environ, {'NDAP_API_KEY_6821': 'fake-local-key'}):
            self.assertEqual(main_script._get_api_key('6821'), 'fake-local-key')
        mock_client_cls.assert_not_called()

    @patch('main_script.google.auth.default',
           return_value=(None, 'test-project'))
    @patch('main_script.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_rejects_empty_secret(self, mock_client_cls, _):
        """
        Test that an empty secret fails the job.
        """
        access = mock_client_cls.return_value.access_secret_version
        access.return_value.payload.data = b' \n'
        with patch.dict(os.environ, clear=True):
            with self.assertRaises(ValueError):
                main_script._get_api_key('6822')

    @patch('main_script.google.auth.default', return_value=(None, None))
    def test_get_api_key_needs_a_project(self, _):
        """
        Test that a missing GCP project gives a clear error.
        """
        with patch.dict(os.environ, clear=True):
            with self.assertRaisesRegex(ValueError, 'GOOGLE_CLOUD_PROJECT'):
                main_script._get_api_key('7034')

    @patch('main_script.log_util.install_redacting_filter')
    @patch('main_script.__process_ndap_api')
    @patch('main_script._get_api_key',
           side_effect=lambda dataset_id: f'fake-key-{dataset_id}')
    def test_main_uses_each_datasets_own_key(self, _, mock_process,
                                             mock_install_filter):
        """
        Test that each file is downloaded with the key of its own dataset.
        """
        main_script.main([])
        mock_install_filter.assert_called_once_with()
        urls = {
            call.kwargs['output_filename']: call.args[0]
            for call in mock_process.call_args_list
        }
        self.assertIn('API_Key=fake-key-7034&ind=I7034_6,',
                      urls['NFHS_Survey4.csv'])
        self.assertIn('API_Key=fake-key-6821&ind=I6821_6,',
                      urls['NFHS_state.csv'])
        self.assertIn('API_Key=fake-key-6822&ind=I6822_7,',
                      urls['NFHS_Survey5.csv'])

    @patch('main_script.download_util.requests.get')
    def test_fetch_api_data_success(self, mock_get):
        """
        Test that __fetch_api_data returns the JSON without logging the key.
        """
        mock_data = {"Data": [{"key": "value"}], "Headers": {}}
        mock_get.return_value.ok = True
        mock_get.return_value.json.return_value = mock_data

        with self.assertLogs(level='DEBUG') as logs:
            data = _fetch_api_data(
                "http://mock.api.com?API_Key=fake-ndap-key&ind=I1")

        self.assertEqual(data, mock_data)
        self.assertNotIn('fake-ndap-key', '\n'.join(logs.output))

    @patch('main_script.download_util.request_url')
    def test_fetch_api_data_failure(self, mock_request):
        """
        Test that failed requests and NDAP errors fail without showing the key.
        """
        # NDAP reports errors with HTTP 200. The second body is its real answer
        # to an invalid key.
        for response, message in (
            (None, 'request failed'),
            ({
                'IsError': False,
                'Message': 'Invalid API Key'
            }, 'Invalid API Key'),
            ({
                'IsError': True,
                'Message': 'Server error',
                'Data': []
            }, 'Server error'),
        ):
            with self.subTest(response=response):
                mock_request.return_value = response
                with self.assertRaisesRegex(RuntimeError, message) as ctx:
                    _fetch_api_data("http://mock.api.com?API_Key=fake-ndap-key")
                self.assertNotIn('fake-ndap-key', str(ctx.exception))

    def test_extract_metadata_mapping(self):
        """
        Test that __extract_metadata_mapping correctly creates a dictionary.
        """
        mock_headers = {
            "Items": [{
                "ID": "ID1",
                "DisplayName": "Display Name 1",
                "indicator_dimension": "Indicator"
            }, {
                "ID": "ID2",
                "DisplayName": "Display Name 2",
                "indicator_dimension": "Dimension"
            }, {
                "ID": "ID3",
                "DisplayName": "Excluded Field",
                "indicator_dimension": "Other"
            }]
        }

        mapping = _extract_metadata_mapping(mock_headers)

        self.assertEqual(mapping, {
            "ID1": "Display Name 1",
            "ID2": "Display Name 2"
        })
        self.assertNotIn("ID3", mapping)

    def test_flatten_data_records_disaggregated(self):
        """
        Test __flatten_data_records with disaggregated data.
        """
        raw_data = [{
            "State": "A",
            "Year": {
                "avg": 2020
            }
        }, {
            "State": "B",
            "Year": {
                "avg": 2021
            }
        }]

        flattened_data = _flatten_data_records(raw_data)

        self.assertEqual(flattened_data, [{
            "State": "A",
            "Year": 2020
        }, {
            "State": "B",
            "Year": 2021
        }])

    def test_preprocess_dataframe(self):
        """
        Test that __preprocess_dataframe adds 'YearCode' and 'DistrictName' correctly.
        """
        df_raw = pd.DataFrame({
            'Year': ['2019-2020', '2021', None],
            'District': ['DistrictA', 'DistrictB', 'DistrictC'],
            'State': ['StateA', 'StateB', 'StateC']
        })

        df_processed = _preprocess_dataframe(df_raw.copy())

        self.assertIn('YearCode', df_processed.columns)
        self.assertIn('DistrictName', df_processed.columns)

        self.assertEqual(df_processed.loc[0, 'YearCode'], '2019, 2020')
        self.assertEqual(df_processed.loc[1, 'YearCode'], '2021')
        self.assertEqual(df_processed.loc[2, 'YearCode'], '')

        self.assertEqual(df_processed.loc[0, 'DistrictName'],
                         'DistrictA_StateA')
        self.assertEqual(df_processed.loc[1, 'DistrictName'],
                         'DistrictB_StateB')
        self.assertEqual(df_processed.loc[2, 'DistrictName'],
                         'DistrictC_StateC')

    def test_generate_filename(self):
        """
        Test that __generate_filename generates correct filenames.
        """
        url_with_params = "http://example.com/api?ind=I123,I456&dim=D789,D101"
        filename = _generate_filename(url_with_params)
        self.assertEqual(filename, "I123_D789.csv")

        url_without_params = "http://example.com/api"
        filename_hashed = _generate_filename(url_without_params)
        self.assertTrue(filename_hashed.startswith("api_data_"))
        self.assertTrue(filename_hashed.endswith(".csv"))

    @patch('main_script.__hash_page_records', side_effect=['hash1', 'hash2'])
    @patch('main_script.__preprocess_dataframe', side_effect=lambda df: df)
    @patch('main_script.__flatten_data_records', side_effect=lambda data: data)
    @patch('main_script.__extract_metadata_mapping', return_value={})
    @patch('main_script.__fetch_api_data')
    @patch('main_script.pd.DataFrame.to_csv', autospec=True)
    @patch('main_script.os.makedirs')
    def test_process_ndap_api_pagination(self, mock_makedirs, mock_to_csv,
                                         mock_fetch, *args):
        """
        Test __process_ndap_api with mocked pagination logic.
        """
        mock_fetch.side_effect = [
            # Page 1 response
            {
                "Data": [{
                    "key1": "val1"
                }],
                "Headers": {}
            },
            # Page 2 response
            {
                "Data": [{
                    "key2": "val2"
                }],
                "Headers": {}
            },
            # Empty response to stop pagination
            {
                "Data": [],
                "Headers": {}
            }
        ]

        output_dir = "mock_output_dir"
        _process_ndap_api("http://mock.api.com?param=test", output_dir)

        # Verify fetch was called for each page
        self.assertEqual(mock_fetch.call_count, 3)
        mock_fetch.assert_any_call("http://mock.api.com?param=test&pageno=1")
        mock_fetch.assert_any_call("http://mock.api.com?param=test&pageno=2")

        # Verify to_csv was called once with the combined data
        mock_to_csv.assert_called_once()
        df_saved = mock_to_csv.call_args[0][0]
        self.assertEqual(len(df_saved), 2)
        self.assertEqual(df_saved.iloc[0]['key1'], 'val1')
        self.assertEqual(df_saved.iloc[1]['key2'], 'val2')


if __name__ == '__main__':
    unittest.main()
