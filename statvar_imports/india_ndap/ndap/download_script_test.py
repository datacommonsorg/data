# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for statvar_imports/india_ndap/ndap/download_script.py."""

import builtins
import os
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

from absl import flags
from google.auth import exceptions as auth_exceptions
import pandas as pd
import requests

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_PATH, '../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.india_ndap.ndap import download_script
from util.redaction import keys as redaction_keys


def _make_sample_record(period: str = '1993-97',
                        gender: str = 'Female',
                        value=65.4) -> dict:
    return {
        'Country': 'India',
        'StateName': 'Kerala',
        'Year': 'Calendar Year (Jan - Dec), 2024',
        'D7375_3': period,
        'D7375_4': gender,
        'I7375_5': {
            'TotalPopulationWeight': value,
        },
    }


class DownloadScriptTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.addCleanup(download_script.redaction.clear_registered_secrets)

    def _parse_flags(self, argv: list[str]) -> flags.FlagValues:
        local_flags = flags.FlagValues()
        flag_proxy = types.SimpleNamespace(
            DEFINE_string=lambda *a, **kw: flags.DEFINE_string(
                *a, flag_values=local_flags, **kw),
        )
        with mock.patch.object(download_script, 'flags', flag_proxy):
            download_script._define_flags()
        local_flags(['download_script.py', *argv])
        return local_flags

    def test_define_flags_defaults(self):
        parsed = self._parse_flags([])
        self.assertEqual(parsed.ndap_base_url,
                         'https://loadqa.ndapapi.com/v1/openapi')
        self.assertEqual(parsed.ndap_ind, 'I7375_5')
        self.assertEqual(parsed.ndap_dim,
                         'Country,StateName,StateCode,Year,D7375_3,D7375_4')
        self.assertEqual(parsed.output_dir, 'input_files')
        self.assertEqual(parsed.gcp_project_id, '')
        self.assertEqual(parsed.ndap_api_key_secret_name, 'ndap-api-key-7375')
        self.assertEqual(parsed.ndap_api_key_secret_resource, '')

    def test_no_cli_flag_classified_as_sensitive(self):
        parsed = self._parse_flags([])
        for name in (
                'ndap_base_url',
                'ndap_ind',
                'ndap_dim',
                'output_dir',
                'gcp_project_id',
                'ndap_api_key_secret_name',
                'ndap_api_key_secret_resource',
        ):
            self.assertIn(name, parsed)
            self.assertFalse(
                redaction_keys.is_sensitive_cli_flag(f'--{name}'),
                f'Flag --{name} must not be classified as sensitive',
            )
        download_script.redaction.register_secrets_from_cli_args(
            ['--gcp_project_id=datcom-import-automation-prod'])
        self.assertEqual(
            download_script.redaction.redact_text(
                'projects/datcom-import-automation-prod/secrets/ndap-api-key-7375/versions/latest'
            ),
            'projects/datcom-import-automation-prod/secrets/ndap-api-key-7375/versions/latest',
        )

    def test_get_api_key_from_env_and_registers_secret(self):
        token = 'fake-' + 'env-ndap-' + 'token-12345678'
        with mock.patch.dict(os.environ, {'NDAP_API_KEY': f'  {token}\n'},
                             clear=True):
            result = download_script._get_ndap_api_key()
        self.assertEqual(result, token)
        self.assertEqual(
            download_script.redaction.redact_text(f'leak {token} here'),
            'leak [REDACTED] here')

    @mock.patch('google.cloud.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_from_explicit_resource_env(self, mock_client_cls):
        token = 'fake-' + 'sm-ndap-' + 'token-12345678'
        resource = 'projects/my-proj/secrets/my-secret/versions/3'
        mock_resp = mock.MagicMock()
        mock_resp.payload.data = f'{token}\n'.encode('utf-8')
        mock_client_cls.return_value.access_secret_version.return_value = (
            mock_resp)

        with mock.patch.dict(os.environ,
                             {'NDAP_API_KEY_SECRET_RESOURCE': resource},
                             clear=True):
            result = download_script._get_ndap_api_key()

        self.assertEqual(result, token)
        mock_client_cls.return_value.access_secret_version.assert_called_once_with(
            request={'name': resource}, timeout=10.0)
        self.assertEqual(download_script.redaction.redact_text(token),
                         '[REDACTED]')

    @mock.patch('google.cloud.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_rejects_invalid_resource_without_echoing(
            self, mock_client_cls):
        for bad_resource in (
                'accidental-' + 'raw-key-' + '99999999',
                'projects/p/secrets/s/versions/1\n2',
                'projects/p/secrets/s/versions/1?foo=bar',
                'projects/p/secrets/s/versions/..',
                'projects/p with space/secrets/s/versions/latest',
        ):
            with self.subTest(bad_resource=bad_resource):
                with mock.patch.dict(
                        os.environ,
                    {'NDAP_API_KEY_SECRET_RESOURCE': bad_resource},
                        clear=True):
                    with self.assertRaises(ValueError) as ctx:
                        download_script._get_ndap_api_key()
                self.assertNotIn(bad_resource, str(ctx.exception))
        mock_client_cls.assert_not_called()

    @mock.patch('google.cloud.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_whitespace_resource_falls_back_to_env(
            self, mock_client_cls):
        token = 'fake-' + 'env-fallback-' + '12345678'
        env_resource = 'projects/p1/secrets/s1/versions/2'
        mock_resp = mock.MagicMock()
        mock_resp.payload.data = token.encode('utf-8')
        mock_client_cls.return_value.access_secret_version.return_value = (
            mock_resp)

        with mock.patch.dict(os.environ,
                             {'NDAP_API_KEY_SECRET_RESOURCE': env_resource},
                             clear=True):
            result = download_script._get_ndap_api_key(
                gcp_project_id='fallback-proj',
                secret_resource='   ',
            )

        self.assertEqual(result, token)
        mock_client_cls.return_value.access_secret_version.assert_called_once_with(
            request={'name': env_resource}, timeout=10.0)

    @mock.patch('google.cloud.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_rejects_invalid_project_and_secret_name(
            self, mock_client_cls):
        for kwargs in (
            {
                'gcp_project_id': 'my-proj?x=1'
            },
            {
                'gcp_project_id': 'my proj'
            },
            {
                'gcp_project_id': '..'
            },
            {
                'gcp_project_id': 'ok-proj',
                'secret_name': 'my-secret?x=1'
            },
            {
                'gcp_project_id': 'ok-proj',
                'secret_name': 'my secret'
            },
            {
                'gcp_project_id': 'ok-proj',
                'secret_name': '..'
            },
        ):
            with self.subTest(kwargs=kwargs):
                with mock.patch.dict(os.environ, {}, clear=True):
                    with self.assertRaises(ValueError):
                        download_script._get_ndap_api_key(**kwargs)
        mock_client_cls.assert_not_called()

    @mock.patch('google.cloud.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_from_project_and_secret_name(self, mock_client_cls):
        token = 'fake-' + 'proj-ndap-' + 'token-87654321'
        mock_resp = mock.MagicMock()
        mock_resp.payload.data = token.encode('utf-8')
        mock_client_cls.return_value.access_secret_version.return_value = (
            mock_resp)

        with mock.patch.dict(os.environ, {'GCP_PROJECT_ID': 'env-proj'},
                             clear=True):
            result = download_script._get_ndap_api_key(
                gcp_project_id='flag-proj',
                secret_name='ndap-api-key-7375',
            )

        self.assertEqual(result, token)
        mock_client_cls.return_value.access_secret_version.assert_called_once_with(
            request={
                'name':
                    'projects/flag-proj/secrets/ndap-api-key-7375/versions/latest'
            },
            timeout=10.0,
        )

    @mock.patch('google.cloud.secretmanager.SecretManagerServiceClient')
    def test_get_api_key_raises_on_empty_secret(self, mock_client_cls):
        mock_resp = mock.MagicMock()
        mock_resp.payload.data = b'   '
        mock_client_cls.return_value.access_secret_version.return_value = (
            mock_resp)

        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                download_script._get_ndap_api_key(gcp_project_id='test-proj')

    @mock.patch('google.auth.default', return_value=(mock.Mock(), 'adc-proj'))
    def test_resolve_gcp_project_id_precedence(self, mock_auth_default):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(download_script._resolve_gcp_project_id(),
                             'adc-proj')
        with mock.patch.dict(os.environ, {'PROJECT_ID': 'p-id'}, clear=True):
            self.assertEqual(download_script._resolve_gcp_project_id(), 'p-id')
        with mock.patch.dict(os.environ, {
                'PROJECT_ID': 'p-id',
                'GOOGLE_CLOUD_PROJECT': 'gcp-proj',
        },
                             clear=True):
            self.assertEqual(download_script._resolve_gcp_project_id(),
                             'gcp-proj')
        with mock.patch.dict(os.environ, {
                'GOOGLE_CLOUD_PROJECT': 'gcp-proj',
                'GCP_PROJECT_ID': 'gcp-id',
        },
                             clear=True):
            self.assertEqual(download_script._resolve_gcp_project_id(),
                             'gcp-id')
        mock_auth_default.assert_called_once()

    @mock.patch('google.auth.default',
                side_effect=auth_exceptions.DefaultCredentialsError('no adc'))
    def test_resolve_gcp_project_id_falls_back_to_prod_default(
            self, unused_mock_auth):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(download_script._resolve_gcp_project_id(),
                             'datcom-import-automation-prod')

    def test_resolve_gcp_project_id_falls_back_on_google_auth_import_error(
            self):
        real_import = builtins.__import__
        for blocked_prefix, module_overrides in (
            ('google.auth', {
                'google.auth': None,
                'google.auth.exceptions': None
            }),
            ('google.auth.exceptions', {
                'google.auth.exceptions': None
            }),
        ):

            def _blocked_import(name, *args, prefix=blocked_prefix, **kwargs):
                fromlist = (args[2]
                            if len(args) > 2 else kwargs.get('fromlist')) or ()
                if (name == prefix or name.startswith(f'{prefix}.') or
                    (prefix == 'google.auth.exceptions' and
                     name == 'google.auth' and 'exceptions' in fromlist)):
                    raise ImportError(f'missing {prefix}')
                return real_import(name, *args, **kwargs)

            with self.subTest(blocked_prefix=blocked_prefix):
                with mock.patch.dict(os.environ, {}, clear=True):
                    with mock.patch.dict(sys.modules, module_overrides):
                        with mock.patch('builtins.__import__',
                                        side_effect=_blocked_import):
                            self.assertEqual(
                                download_script._resolve_gcp_project_id(),
                                'datcom-import-automation-prod',
                            )

    def test_download_data_paginates_preserves_commas_and_redacts_logs(self):
        token = 'fake-' + 'live-ndap-' + 'token-abcdefgh'
        session = mock.MagicMock(spec=requests.Session)
        page1 = mock.MagicMock(status_code=200)
        page1.json.return_value = {
            'IsError': False,
            'Data': [_make_sample_record('1993-97', 'Female', None)],
        }
        page2 = mock.MagicMock(status_code=200)
        page2.json.return_value = {
            'IsError': False,
            'Data': [_make_sample_record('2016-20', 'Male', 72.1)],
        }
        page3 = mock.MagicMock(status_code=200)
        page3.json.return_value = {'IsError': False, 'Data': []}
        session.get.side_effect = [page1, page2, page3]

        with self.assertLogs('absl', level='INFO') as logs:
            rows = download_script.download_data(api_key=token, session=session)

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][3:], ('1993-97', 'Female', None))
        self.assertEqual(rows[1][3:], ('2016-20', 'Male', 72.1))
        called_url = session.get.call_args_list[0].args[0]
        self.assertIn('dim=Country,StateName,StateCode,Year,D7375_3,D7375_4',
                      called_url)
        self.assertIn('ind=I7375_5', called_url)
        self.assertIn('pageno=1', called_url)
        joined_logs = '\n'.join(logs.output)
        self.assertNotIn(token, joined_logs)
        self.assertIn('[REDACTED]', joined_logs)
        self.assertIn('method=GET', joined_logs)
        self.assertIn('status=200', joined_logs)

    def test_download_data_honors_ind_parameter(self):
        session = mock.MagicMock(spec=requests.Session)
        page1 = mock.MagicMock(status_code=200)
        page1.json.return_value = {
            'IsError':
                False,
            'Data': [{
                'Country': 'India',
                'StateName': 'Kerala',
                'Year': 'Calendar Year (Jan - Dec), 2024',
                'D7375_3': '1993-97',
                'D7375_4': 'Female',
                'I7375_4': {
                    'TotalPopulationWeight': 70.0,
                },
            }],
        }
        page2 = mock.MagicMock(status_code=200)
        page2.json.return_value = {'IsError': False, 'Data': []}
        session.get.side_effect = [page1, page2]

        rows = download_script.download_data(api_key='fake-key-12345678',
                                             ind='I7375_4',
                                             session=session)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][5], 70.0)
        self.assertIn('ind=I7375_4', session.get.call_args_list[0].args[0])

    def test_download_data_rejects_malformed_page2_without_partial_data(self):
        for payload in (
            {
                'IsError': False,
                'Data': {}
            },
            {
                'IsError': False,
                'Data': ''
            },
            {
                'IsError': False,
                'Data': 0
            },
            {
                'IsError': False,
                'Data': False
            },
            {
                'IsError': False,
                'Data': None
            },
            {
                'IsError': False,
                'Data': None,
                'Message': 'Rate limit exceeded'
            },
            {
                'IsError': False,
                'Data': [],
                'Message': 'Invalid API Key'
            },
            {},
            {
                'IsError': False
            },
            {
                'IsError': 'true',
                'Data': []
            },
        ):
            session = mock.MagicMock(spec=requests.Session)
            r1 = mock.MagicMock(status_code=200)
            r1.json.return_value = {
                'IsError': False,
                'Data': [_make_sample_record()]
            }
            r2 = mock.MagicMock(status_code=200)
            r2.json.return_value = payload
            session.get.side_effect = [r1, r2]
            with self.subTest(payload=payload):
                with self.assertRaises(RuntimeError):
                    download_script.download_data(api_key='fake-key-12345678',
                                                  session=session)

    def test_build_request_url_rejects_non_http_schemes(self):
        for bad_url in (
                'ftp://example.com/a',
                'file:///etc/passwd',
                'javascript:alert(1)',
                'not-a-url',
        ):
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    download_script._build_request_url(bad_url, {'ind': 'I1'})

    def test_download_data_stops_on_duplicate_page(self):
        session = mock.MagicMock(spec=requests.Session)
        payload = {'IsError': False, 'Data': [_make_sample_record()]}
        resp1 = mock.MagicMock()
        resp1.json.return_value = payload
        resp2 = mock.MagicMock()
        resp2.json.return_value = payload
        session.get.side_effect = [resp1, resp2]

        rows = download_script.download_data(api_key='fake-key-12345678',
                                             session=session)
        self.assertEqual(len(rows), 1)
        self.assertEqual(session.get.call_count, 2)

    def test_download_data_raises_on_ndap_http_200_error(self):
        # Intentionally do not pre-register token; download_data() must register
        # api_key itself so direct callers cannot leak echoed keys in errors.
        token = 'fake-' + 'err-ndap-' + 'token-12345678'
        session = mock.MagicMock(spec=requests.Session)

        for payload in (
            {
                'IsError': True,
                'error': f'Something went wrong for {token}'
            },
            {
                'IsError': False,
                'Message': 'Invalid API Key'
            },
        ):
            resp = mock.MagicMock()
            resp.json.return_value = payload
            session.get.return_value = resp
            with self.subTest(payload=payload):
                with self.assertRaises(RuntimeError) as ctx:
                    download_script.download_data(api_key=token,
                                                  session=session)
                self.assertNotIn(token, str(ctx.exception))

    @mock.patch('time.sleep')
    def test_download_data_retries_500_then_succeeds(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        err_resp = mock.MagicMock()
        err_resp.status_code = 500
        http_err = requests.exceptions.HTTPError('500 Server Error',
                                                 response=err_resp)
        fail = mock.MagicMock()
        fail.raise_for_status.side_effect = http_err
        ok = mock.MagicMock()
        ok.json.return_value = {'Data': [_make_sample_record()]}
        empty = mock.MagicMock()
        empty.json.return_value = {'Data': []}
        session.get.side_effect = [fail, ok, empty]

        rows = download_script.download_data(api_key='fake-key-12345678',
                                             session=session)
        self.assertEqual(len(rows), 1)
        mock_sleep.assert_called_once()

    @mock.patch('time.sleep')
    def test_download_data_does_not_retry_403_or_leak_key(self, mock_sleep):
        token = 'fake-' + '403-ndap-' + 'token-12345678'
        session = mock.MagicMock(spec=requests.Session)
        err_resp = mock.MagicMock()
        err_resp.status_code = 403
        http_err = requests.exceptions.HTTPError(
            f'403 Forbidden for url: https://loadqa.ndapapi.com/v1/openapi?API_Key={token}',
            response=err_resp,
        )
        fail = mock.MagicMock()
        fail.raise_for_status.side_effect = http_err
        session.get.return_value = fail

        with self.assertRaises(RuntimeError) as ctx:
            download_script.download_data(api_key=token, session=session)

        self.assertEqual(session.get.call_count, 1)
        mock_sleep.assert_not_called()
        self.assertNotIn(token, str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_download_data_raises_when_empty(self):
        session = mock.MagicMock(spec=requests.Session)
        empty = mock.MagicMock()
        empty.json.return_value = {'Data': []}
        session.get.return_value = empty

        with self.assertRaises(RuntimeError):
            download_script.download_data(api_key='fake-key-12345678',
                                          session=session)

    @mock.patch('time.sleep')
    def test_download_data_raises_on_page_2_failure_no_partial_data(
            self, unused_mock_sleep):
        token = 'fake-' + 'p2-ndap-' + 'token-12345678'
        session = mock.MagicMock(spec=requests.Session)
        ok = mock.MagicMock()
        ok.json.return_value = {'Data': [_make_sample_record()]}
        err_resp = mock.MagicMock()
        err_resp.status_code = 502
        fail = mock.MagicMock()
        fail.raise_for_status.side_effect = requests.exceptions.HTTPError(
            f'502 Bad Gateway for url: https://loadqa.ndapapi.com/v1/openapi?API_Key={token}',
            response=err_resp,
        )
        session.get.side_effect = [ok, fail, fail, fail]

        with self.assertRaises(RuntimeError) as ctx:
            download_script.download_data(api_key=token, session=session)

        self.assertNotIn(token, str(ctx.exception))

    def test_save_csv_writes_expected_columns_and_obs_year(self):
        rows = [
            ('India', 'Kerala', 'Calendar Year (Jan - Dec), 2024', '1993-97',
             'Female', None),
            ('India', 'Kerala', 'Calendar Year (Jan - Dec), 2024', '2016-20',
             'Male', 72.1),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = download_script.save_csv(rows, output_dir=tmp_dir)
            self.assertEqual(
                output_path,
                os.path.join(tmp_dir, 'India_LifeExpectancy_input.csv'))
            self.assertEqual(stat.S_IMODE(os.stat(output_path).st_mode), 0o644)
            df = pd.read_csv(output_path)
            self.assertEqual(
                list(df.columns),
                [
                    'Country',
                    'State/UT',
                    'Year',
                    'Time period',
                    'OBS_Year',
                    'Gender',
                    'Life expectancy in years',
                ],
            )
            self.assertEqual(list(df['OBS_Year']), [1997, 2020])
            self.assertTrue(pd.isna(df.loc[0, 'Life expectancy in years']))
            self.assertAlmostEqual(df.loc[1, 'Life expectancy in years'], 72.1)

    def test_save_csv_resolves_relative_dir_from_script_path(self):
        rows = [
            ('India', 'Kerala', 'Calendar Year (Jan - Dec), 2024', '2016-20',
             'Male', 72.1),
        ]
        with tempfile.TemporaryDirectory() as tmp_root:
            with mock.patch.object(download_script, '_SCRIPT_PATH', tmp_root):
                output_path = download_script.save_csv(rows,
                                                       output_dir='input_files')
            self.assertEqual(
                output_path,
                os.path.join(tmp_root, 'input_files',
                             'India_LifeExpectancy_input.csv'))
            self.assertTrue(os.path.isfile(output_path))


if __name__ == '__main__':
    unittest.main()
