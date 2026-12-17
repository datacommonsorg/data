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
"""Unit tests for util.redaction_util."""

import collections
from collections.abc import Mapping
import concurrent.futures
import copy
import dataclasses
import importlib
import io
import json
import logging
import os
import pathlib
import sys
import threading
import time
import unittest
from unittest import mock
import urllib.parse

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import redaction_util


def _make_fake_google_key() -> str:
    # Assemble at runtime so static secret scanners do not flag test literals.
    return 'AIza' + 'SyFakeTestKey' + '0' * 22


def _make_fake_github_token(prefix: str = 'ghp') -> str:
    return prefix + '_' + 'a1b2c3d4e5' * 3


def _make_fake_github_pat() -> str:
    return 'github_pat' + '_' + 'test1234567890_abcdefghij'


class IsSensitiveKeyTest(unittest.TestCase):

    def test_matches_api_and_service_keys(self):
        self.assertTrue(redaction_util.is_sensitive_key('dc_api_key'))
        self.assertTrue(redaction_util.is_sensitive_key('maps_api_key'))
        self.assertTrue(redaction_util.is_sensitive_key('google_api_key'))
        self.assertTrue(redaction_util.is_sensitive_key('google_genai_key'))
        self.assertTrue(redaction_util.is_sensitive_key('custom_search_key'))
        self.assertTrue(redaction_util.is_sensitive_key('maps_key'))
        self.assertTrue(redaction_util.is_sensitive_key('resolve_api_key'))
        self.assertTrue(redaction_util.is_sensitive_key('genai_api_key'))
        self.assertTrue(redaction_util.is_sensitive_key('llm_api_key'))
        self.assertTrue(redaction_util.is_sensitive_key('nasa_firms_api_key'))

    def test_normalizes_key_case_and_separators(self):
        self.assertTrue(redaction_util.is_sensitive_key('API_KEY'))
        self.assertTrue(redaction_util.is_sensitive_key('apiKey'))
        self.assertTrue(redaction_util.is_sensitive_key('api-key'))

    def test_matches_credentials_tokens_and_passwords(self):
        self.assertTrue(redaction_util.is_sensitive_key('credentials'))
        self.assertTrue(redaction_util.is_sensitive_key('credential'))
        self.assertTrue(redaction_util.is_sensitive_key('access_key'))
        self.assertTrue(redaction_util.is_sensitive_key('private_key'))
        self.assertTrue(redaction_util.is_sensitive_key('client_secret'))
        self.assertTrue(redaction_util.is_sensitive_key('access_token'))
        self.assertTrue(redaction_util.is_sensitive_key('auth_token'))
        self.assertTrue(redaction_util.is_sensitive_key('password'))
        self.assertTrue(redaction_util.is_sensitive_key('passwd'))
        self.assertTrue(redaction_util.is_sensitive_key('db_pwd'))

    def test_matches_auth_headers_and_cookies(self):
        self.assertTrue(redaction_util.is_sensitive_key('Authorization'))
        self.assertTrue(redaction_util.is_sensitive_key('bearer'))
        self.assertTrue(redaction_util.is_sensitive_key('cookie'))
        self.assertTrue(redaction_util.is_sensitive_key('X-API-Key'))
        self.assertTrue(redaction_util.is_sensitive_key('X-Goog-Api-Key'))
        self.assertTrue(redaction_util.is_sensitive_key('X-App-Token'))
        self.assertTrue(redaction_util.is_sensitive_key('X-ClientId'))

    def test_does_not_match_bare_or_empty_key(self):
        self.assertFalse(redaction_util.is_sensitive_key('key'))
        self.assertFalse(redaction_util.is_sensitive_key('KEY'))
        self.assertFalse(redaction_util.is_sensitive_key(''))

    def test_does_not_match_operational_keys(self):
        self.assertFalse(
            redaction_util.is_sensitive_key('resolver_normalize_key'))
        self.assertFalse(redaction_util.is_sensitive_key('duplicate_svobs_key'))
        self.assertFalse(
            redaction_util.is_sensitive_key('duplicate_statvars_key'))
        self.assertFalse(redaction_util.is_sensitive_key('aggregate_key'))
        self.assertFalse(redaction_util.is_sensitive_key('data_key'))
        self.assertFalse(redaction_util.is_sensitive_key('numeric_data_key'))
        self.assertFalse(redaction_util.is_sensitive_key('pv_lookup_key'))
        self.assertFalse(redaction_util.is_sensitive_key('default_pvs_key'))
        self.assertFalse(redaction_util.is_sensitive_key('filter_key'))
        self.assertFalse(redaction_util.is_sensitive_key('date_format_key'))
        self.assertFalse(redaction_util.is_sensitive_key('regex_key'))
        self.assertFalse(redaction_util.is_sensitive_key('format_key'))
        self.assertFalse(redaction_util.is_sensitive_key('eval_key'))
        self.assertFalse(
            redaction_util.is_sensitive_key('sampler_rows_per_key'))
        self.assertFalse(redaction_util.is_sensitive_key('sampler_row_keys'))
        self.assertFalse(redaction_util.is_sensitive_key('sampler_column_keys'))
        self.assertFalse(redaction_util.is_sensitive_key('keyString'))

    def test_non_string_key_returns_false(self):
        self.assertFalse(
            redaction_util.is_sensitive_key(None))  # type: ignore[arg-type]
        self.assertFalse(
            redaction_util.is_sensitive_key(123))  # type: ignore[arg-type]

    def test_matches_camel_case_dotted_and_repo_credential_names(self):
        self.assertTrue(redaction_util.is_sensitive_key('mapsKey'))
        self.assertTrue(redaction_util.is_sensitive_key('googleGenaiKey'))
        self.assertTrue(redaction_util.is_sensitive_key('accessKey'))
        self.assertTrue(redaction_util.is_sensitive_key('privateKey'))
        self.assertTrue(redaction_util.is_sensitive_key('api.key'))
        self.assertTrue(redaction_util.is_sensitive_key('X-Client-Id'))
        self.assertTrue(redaction_util.is_sensitive_key('registrationkey'))
        self.assertTrue(redaction_util.is_sensitive_key('registrationKey'))
        self.assertTrue(redaction_util.is_sensitive_key('JSESSIONID'))
        self.assertTrue(redaction_util.is_sensitive_key('session_id'))
        self.assertTrue(redaction_util.is_sensitive_key('db_pwd'))
        self.assertTrue(redaction_util.is_sensitive_key('passphrase'))
        self.assertTrue(redaction_util.is_sensitive_key('auth_key'))
        self.assertTrue(redaction_util.is_sensitive_key('subscription_key'))
        self.assertTrue(redaction_util.is_sensitive_key('gh_pat'))

    def test_excludes_non_secret_env_vars_flags_pagination_and_pointers(self):
        self.assertFalse(redaction_util.is_sensitive_key('PWD'))
        self.assertFalse(redaction_util.is_sensitive_key('OLDPWD'))
        self.assertFalse(
            redaction_util.is_sensitive_key('GOOGLE_APPLICATION_CREDENTIALS'))
        self.assertFalse(
            redaction_util.is_sensitive_key('BDL_API_SECRET_RESOURCE'))
        self.assertFalse(redaction_util.is_sensitive_key('api_key_gcs_path'))
        self.assertFalse(redaction_util.is_sensitive_key('credentials_file'))
        self.assertFalse(redaction_util.is_sensitive_key('secrets_dir'))
        self.assertFalse(redaction_util.is_sensitive_key('token_directory'))
        self.assertFalse(redaction_util.is_sensitive_key('api_secret_name'))
        self.assertFalse(redaction_util.is_sensitive_key('pageToken'))
        self.assertFalse(redaction_util.is_sensitive_key('nextPageToken'))
        self.assertFalse(redaction_util.is_sensitive_key('continuationToken'))
        self.assertFalse(redaction_util.is_sensitive_key('ignoreTokens'))
        self.assertFalse(redaction_util.is_sensitive_key('max_tokens'))
        self.assertFalse(redaction_util.is_sensitive_key('strip_api_keys'))
        self.assertFalse(redaction_util.is_sensitive_key('nostrip_api_keys'))
        self.assertFalse(redaction_util.is_sensitive_key('cookieWorked'))
        self.assertFalse(
            redaction_util.is_sensitive_key('import_config_secret'))


class RedactDictTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction_util.clear_registered_secrets()

    def tearDown(self):
        redaction_util.clear_registered_secrets()
        super().tearDown()

    def test_masks_sensitive_strings_and_preserves_scalars_and_empty_values(
            self):
        config = {
            'dc_api_key': 'fake-dc-key-123456',
            'maps_api_key': '',
            'google_api_key': None,
            'strip_api_keys': True,
            'max_tokens': 4096,
            'token_timeout': 2.5,
            'output_dir': '/tmp/out',
        }
        snapshot = copy.deepcopy(config)

        redacted = redaction_util.redact_dict(config)

        self.assertEqual(
            redacted,
            {
                'dc_api_key': redaction_util.REDACTED,
                'maps_api_key': '',
                'google_api_key': None,
                'strip_api_keys': True,
                'max_tokens': 4096,
                'token_timeout': 2.5,
                'output_dir': '/tmp/out',
            },
        )
        self.assertEqual(config, snapshot)

    def test_preserves_all_eighteen_non_secret_operational_keys(self):
        config = {
            'resolver_normalize_key': 'normalize_val',
            'duplicate_svobs_key': 'svobs_col',
            'duplicate_statvars_key': 'statvar_col',
            'aggregate_key': 'agg_col',
            'data_key': 'value_col',
            'numeric_data_key': 'num_col',
            'pv_lookup_key': 'lookup_col',
            'default_pvs_key': 'default_col',
            'filter_key': 'filter_expr',
            'date_format_key': '%Y-%m-%d',
            'regex_key': r'^\d+$',
            'format_key': 'csv',
            'eval_key': 'expr',
            'sampler_rows_per_key': '10',
            'sampler_row_keys': 'row_id',
            'sampler_column_keys': 'col_id',
            'strip_api_keys': True,
            'keyString': '"k1=v1k2=v2"',
        }

        redacted = redaction_util.redact_dict(config)

        self.assertEqual(redacted, config)

    def test_recurses_into_nested_firms_style_containers_without_mutation(self):
        config = {
            'pipeline': 'fires',
            'stages': [{
                'name': 'download',
                'nasa_firms_api_key': 'fake-firms-secret-key',
                'url': ('https://firms.modaps.eosdis.nasa.gov/api/area/csv/'
                        'fake-firms-secret-key/VIIRS_SNPP_NRT/world/10'),
                'batch_days': 10,
            }],
            'api_keys': ['secret-key-one', '', None, 'secret-key-two'],
            'tokens': ('tok-alpha', 'tok-beta'),
            'credentials': {
                'private_key': 'fake-private-key-pem',
                'client_email': 'sa@example.invalid',
                'enabled': False,
            },
            'tags': {'public', 'https://api.example.com/v1?key=secret-in-set'},
        }
        snapshot = copy.deepcopy(config)

        redacted = redaction_util.redact_dict(config)

        self.assertEqual(
            redacted['stages'][0],
            {
                'name': 'download',
                'nasa_firms_api_key': redaction_util.REDACTED,
                'url': ('https://firms.modaps.eosdis.nasa.gov/api/area/csv/'
                        '[REDACTED]/VIIRS_SNPP_NRT/world/10'),
                'batch_days': 10,
            },
        )
        self.assertEqual(
            redacted['api_keys'],
            [redaction_util.REDACTED, '', None, redaction_util.REDACTED],
        )
        self.assertEqual(
            redacted['tokens'],
            (redaction_util.REDACTED, redaction_util.REDACTED),
        )
        self.assertEqual(
            redacted['credentials'],
            {
                'private_key': redaction_util.REDACTED,
                'client_email': redaction_util.REDACTED,
                'enabled': False,
            },
        )
        self.assertEqual(
            redacted['tags'],
            {'public', 'https://api.example.com/v1?key=[REDACTED]'},
        )
        self.assertEqual(config, snapshot)

    def test_handles_circular_references_safely(self):
        cyclic: dict[str, object] = {'dc_api_key': 'fake-secret-value'}
        cyclic['self'] = cyclic

        redacted = redaction_util.redact_dict(cyclic)

        self.assertEqual(redacted['dc_api_key'], redaction_util.REDACTED)
        self.assertEqual(redacted['self'], '<circular reference>')

    def test_redacts_dict_keys_bytes_bytearray_and_hashable_mappings_in_sets(
            self):

        class _FrozenMap(Mapping):

            def __init__(self, data: dict[str, str]):
                self._data = data

            def __getitem__(self, key: str) -> str:
                return self._data[key]

            def __iter__(self):
                return iter(self._data)

            def __len__(self) -> int:
                return len(self._data)

            def __hash__(self) -> int:
                return hash(tuple(sorted(self._data.items())))

        buf = bytearray(b'https://api.example.com?key=buf-secret')
        frozen_set = {_FrozenMap({'dc_api_key': 'frozen-secret'})}
        frozen_frozenset = frozenset(
            {_FrozenMap({'dc_api_key': 'frozen-secret-2'})})
        payload = {
            'https://api.example.com?key=key-secret': 'val',
            b'https://api.example.com?key=bkey-secret': 'bval',
            b'dc_api_key': 'byte-key-secret',
            'secret_bytes': b'raw-secret-bytes',
            'empty_secret': b'',
            'body': b'https://api.example.com?key=body-secret',
            'buf': buf,
            'raw_bin': b'\xff\xfe',
            'frozen_set': frozen_set,
            'frozen_frozenset': frozen_frozenset,
        }

        redacted = redaction_util.redact_dict(payload)

        self.assertEqual(
            redacted['https://api.example.com?key=[REDACTED]'],
            'val',
        )
        self.assertEqual(
            redacted[b'https://api.example.com?key=[REDACTED]'],
            'bval',
        )
        self.assertEqual(redacted[b'dc_api_key'], redaction_util.REDACTED)
        self.assertEqual(redacted['secret_bytes'], redaction_util.REDACTED)
        self.assertEqual(redacted['empty_secret'], b'')
        self.assertEqual(
            redacted['body'],
            b'https://api.example.com?key=[REDACTED]',
        )
        self.assertEqual(
            redacted['buf'],
            bytearray(b'https://api.example.com?key=[REDACTED]'),
        )
        self.assertIsInstance(redacted['buf'], bytearray)
        self.assertEqual(buf,
                         bytearray(b'https://api.example.com?key=buf-secret'))
        self.assertEqual(redacted['raw_bin'], b'\xff\xfe')
        self.assertEqual(
            redacted['frozen_set'],
            {"{'dc_api_key': '[REDACTED]'}"},
        )
        self.assertEqual(
            redacted['frozen_frozenset'],
            frozenset({"{'dc_api_key': '[REDACTED]'}"}),
        )

    def test_redacts_dataclass_namedtuple_and_parsed_url_tuples(self):

        @dataclasses.dataclass
        class _Config:
            dc_api_key: str
            host: str
            count: int

        creds_cls = collections.namedtuple('_Creds', ['maps_key', 'endpoint'])
        cfg = _Config(dc_api_key='dc-secret-val', host='example.com', count=3)
        creds = creds_cls(
            maps_key='maps-secret-val',
            endpoint='https://api.example.com/v1?key=ep-secret',
        )
        split_url = urllib.parse.urlsplit(
            'https://alice:secret@api.example.com/v1/key/k1'
            '?key=s1#access_token=t1')
        parsed_url = urllib.parse.urlparse(
            'https://alice:secret@api.example.com/v1;key=s0'
            '?key=s1#access_token=t1')

        redacted_cfg = redaction_util.redact_dict(cfg)
        redacted_creds = redaction_util.redact_dict(creds)
        redacted_split = redaction_util.redact_dict(split_url)
        redacted_parsed = redaction_util.redact_dict(parsed_url)

        self.assertEqual(
            redacted_cfg,
            {
                'dc_api_key': redaction_util.REDACTED,
                'host': 'example.com',
                'count': 3,
            },
        )
        self.assertEqual(cfg.dc_api_key, 'dc-secret-val')
        self.assertEqual(
            redacted_creds,
            creds_cls(
                maps_key=redaction_util.REDACTED,
                endpoint='https://api.example.com/v1?key=[REDACTED]',
            ),
        )
        self.assertEqual(
            redacted_split,
            urllib.parse.SplitResult(
                scheme='https',
                netloc='[REDACTED]@api.example.com',
                path='/v1/key/[REDACTED]',
                query='key=[REDACTED]',
                fragment='access_token=[REDACTED]',
            ),
        )
        self.assertEqual(
            redacted_parsed,
            urllib.parse.ParseResult(
                scheme='https',
                netloc='[REDACTED]@api.example.com',
                path='/v1',
                params='key=[REDACTED]',
                query='key=[REDACTED]',
                fragment='access_token=[REDACTED]',
            ),
        )

    def test_stops_at_max_recursion_depth_without_error(self):
        deep = json.loads('{"a":' * 100 + '"leaf"' + '}' * 100)

        redacted = redaction_util.redact_dict(deep)

        rendered = repr(redacted)
        self.assertIn('<max depth exceeded>', rendered)
        self.assertNotIn('leaf', rendered)


class RedactHeadersTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction_util.clear_registered_secrets()

    def tearDown(self):
        redaction_util.clear_registered_secrets()
        super().tearDown()

    def test_returns_none_for_none_input(self):
        self.assertIsNone(redaction_util.redact_headers(None))

    def test_masks_sensitive_headers_and_scrubs_non_sensitive_values(self):
        headers = {
            'Authorization': 'Bearer fake-jwt-token-value-123456',
            'Proxy-Authorization': 'Basic ZmFrZTpwYXNz',
            'X-API-Key': 'fake-api-key',
            'X-Goog-Api-Key': _make_fake_google_key(),
            'X-App-Token': 'fake-app-token',
            'X-ClientId': 'fake-client-id',
            'Cookie': 'session=fake-session-id',
            'Set-Cookie': 'session=fake-session-id; HttpOnly',
            'X-Custom-Secret': 'fake-custom-secret',
            'X-Empty-Token': '',
            'Accept': 'application/json',
            'Referer': 'https://api.example.com/v1?key=fake-ref-key&page=1',
        }
        snapshot = copy.deepcopy(headers)

        redacted = redaction_util.redact_headers(headers)

        self.assertEqual(
            redacted,
            {
                'Authorization': redaction_util.REDACTED,
                'Proxy-Authorization': redaction_util.REDACTED,
                'X-API-Key': redaction_util.REDACTED,
                'X-Goog-Api-Key': redaction_util.REDACTED,
                'X-App-Token': redaction_util.REDACTED,
                'X-ClientId': redaction_util.REDACTED,
                'Cookie': redaction_util.REDACTED,
                'Set-Cookie': redaction_util.REDACTED,
                'X-Custom-Secret': redaction_util.REDACTED,
                'X-Empty-Token': '',
                'Accept': 'application/json',
                'Referer': 'https://api.example.com/v1?key=[REDACTED]&page=1',
            },
        )
        self.assertEqual(headers, snapshot)

    def test_redacts_byte_key_and_numeric_sensitive_headers(self):
        headers = {
            b'X-API-Key': 'byte-header-secret',
            'X-API-Key': 987654321,
            'Content-Length': 42,
        }

        redacted = redaction_util.redact_headers(headers)

        self.assertEqual(
            redacted,
            {
                b'X-API-Key': redaction_util.REDACTED,
                'X-API-Key': redaction_util.REDACTED,
                'Content-Length': 42,
            },
        )


class RedactHttpParamsTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction_util.clear_registered_secrets()

    def tearDown(self):
        redaction_util.clear_registered_secrets()
        super().tearDown()

    def test_returns_none_for_none_input(self):
        self.assertIsNone(redaction_util.redact_http_params(None))

    def test_masks_sensitive_params_including_bare_key_and_sequence_values(
            self):
        params = {
            'key': 'fake-bare-key',
            'KEY': 'fake-upper-key',
            'api_key': 'fake-api-key',
            'auth': 'fake-auth',
            'sig': 'fake-sig',
            'signature': 'fake-signature',
            'apitoken': 'fake-api-token',
            'access_token': 'fake-access-token',
            'multi_token': ['tok-1', '', None, 'tok-2'],
            'tuple_secret': ('sec-1', ''),
            'empty_key': '',
            'none_key': None,
            'format': 'json',
            'limit': 100,
            'callback': 'https://example.com/hook?token=fake-nested-token',
        }
        snapshot = copy.deepcopy(params)

        redacted = redaction_util.redact_http_params(params)

        self.assertEqual(
            redacted,
            {
                'key': redaction_util.REDACTED,
                'KEY': redaction_util.REDACTED,
                'api_key': redaction_util.REDACTED,
                'auth': redaction_util.REDACTED,
                'sig': redaction_util.REDACTED,
                'signature': redaction_util.REDACTED,
                'apitoken': redaction_util.REDACTED,
                'access_token': redaction_util.REDACTED,
                'multi_token': [
                    redaction_util.REDACTED,
                    '',
                    None,
                    redaction_util.REDACTED,
                ],
                'tuple_secret': (redaction_util.REDACTED, ''),
                'empty_key': '',
                'none_key': None,
                'format': 'json',
                'limit': 100,
                'callback': 'https://example.com/hook?token=[REDACTED]',
            },
        )
        self.assertEqual(params, snapshot)

    def test_preserves_pagination_token_params_while_redacting_key(self):
        params = {
            'pageToken': 'abc123',
            'nextPageToken': 'def456',
            'continuationToken': 'ghi789',
            'ignoreTokens': 'foo',
            'key': 'secret',
        }

        redacted = redaction_util.redact_http_params(params)

        self.assertEqual(
            redacted,
            {
                'pageToken': 'abc123',
                'nextPageToken': 'def456',
                'continuationToken': 'ghi789',
                'ignoreTokens': 'foo',
                'key': redaction_util.REDACTED,
            },
        )

    def test_redacts_nested_cycles_tuple_lists_byte_keys_and_numeric_secrets(
            self):
        nested = {
            'nested': {
                'key': 'nested-key-secret',
                'auth': 'nested-auth-secret',
                'ok': 'keep-me',
            },
        }
        cyclic: dict[str, object] = {'key': 'cyclic-secret'}
        cyclic['self'] = cyclic
        pairs = [
            ('key', 'list-secret'),
            ('pageToken', 'abc123'),
            ('q', 'ok'),
        ]
        typed = {
            b'key': 'byte-key-secret',
            'key': 123456789,
            'limit': 100,
            'flag': True,
        }

        self.assertEqual(
            redaction_util.redact_http_params(nested),
            {
                'nested': {
                    'key': redaction_util.REDACTED,
                    'auth': redaction_util.REDACTED,
                    'ok': 'keep-me',
                },
            },
        )
        self.assertEqual(
            redaction_util.redact_http_params(cyclic),
            {
                'key': redaction_util.REDACTED,
                'self': '<circular reference>',
            },
        )
        self.assertEqual(
            redaction_util.redact_http_params(pairs),
            [
                ('key', redaction_util.REDACTED),
                ('pageToken', 'abc123'),
                ('q', 'ok'),
            ],
        )
        self.assertEqual(
            redaction_util.redact_http_params(typed),
            {
                b'key': redaction_util.REDACTED,
                'key': redaction_util.REDACTED,
                'limit': 100,
                'flag': True,
            },
        )


class RedactUrlTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction_util.clear_registered_secrets()

    def tearDown(self):
        redaction_util.clear_registered_secrets()
        super().tearDown()

    def test_redacts_userinfo_preserving_host_and_port(self):
        self.assertEqual(
            redaction_util.redact_url(
                'https://alice:supersecret@api.example.com:8443/v1/items'),
            'https://[REDACTED]@api.example.com:8443/v1/items',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://user:p@ssword@api.example.com/v1'),
            'https://[REDACTED]@api.example.com/v1',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://tokenonly@github.com/org/repo.git'),
            'https://[REDACTED]@github.com/org/repo.git',
        )
        self.assertEqual(
            redaction_util.redact_url('https://alice:secret@[::1]:8080/data'),
            'https://[REDACTED]@[::1]:8080/data',
        )

    def test_redacts_key_and_token_query_params(self):
        url = ('https://api.example.com/v1'
               '?key=fake-1&api_key=fake-2&apikey=fake-3&api-key=fake-4'
               '&apitoken=fake-5&token=fake-6&access_token=fake-7'
               '&auth=fake-8&auth_token=fake-9&format=json')

        self.assertEqual(
            redaction_util.redact_url(url),
            'https://api.example.com/v1'
            '?key=[REDACTED]&api_key=[REDACTED]&apikey=[REDACTED]'
            '&api-key=[REDACTED]&apitoken=[REDACTED]&token=[REDACTED]'
            '&access_token=[REDACTED]&auth=[REDACTED]&auth_token=[REDACTED]'
            '&format=json',
        )

    def test_redacts_credential_password_and_sig_query_params(self):
        url = ('https://api.example.com/v1'
               '?secret=fake-1&password=fake-2&passwd=fake-3&pwd=fake-4'
               '&sig=fake-5&signature=fake-6&credential=fake-7'
               '&client_secret=fake-8&format=json')

        self.assertEqual(
            redaction_util.redact_url(url),
            'https://api.example.com/v1'
            '?secret=[REDACTED]&password=[REDACTED]&passwd=[REDACTED]'
            '&pwd=[REDACTED]&sig=[REDACTED]&signature=[REDACTED]'
            '&credential=[REDACTED]&client_secret=[REDACTED]&format=json',
        )

    def test_preserves_blank_query_values_and_clean_urls(self):
        self.assertEqual(
            redaction_util.redact_url(
                'https://api.example.com/v1?key=&format=json'),
            'https://api.example.com/v1?key=&format=json',
        )
        clean = 'https://api.example.com/v1?q=hello%20world&page=2'
        self.assertEqual(redaction_util.redact_url(clean), clean)

    def test_redacts_path_embedded_key_segments(self):
        self.assertEqual(
            redaction_util.redact_url(
                'https://api.example.com/v1/key/fake-path-secret/items'),
            'https://api.example.com/v1/key/[REDACTED]/items',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://api.example.com/v1/key/fake-path-secret'),
            'https://api.example.com/v1/key/[REDACTED]',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://api.example.com/v1/key/fake-path-secret?format=json'),
            'https://api.example.com/v1/key/[REDACTED]?format=json',
        )

    def test_redacts_nasa_firms_path_key(self):
        self.assertEqual(
            redaction_util.redact_url(
                'https://firms.modaps.eosdis.nasa.gov/api/area/csv/'
                'fake-firms-key/VIIRS_SNPP_NRT/world/10'),
            'https://firms.modaps.eosdis.nasa.gov/api/area/csv/'
            '[REDACTED]/VIIRS_SNPP_NRT/world/10',
        )

    def test_scrubs_registered_secrets_and_google_api_keys_in_urls(self):
        redaction_util.register_secrets('runtime-url-secret-99')
        fake_google_key = _make_fake_google_key()
        url = (f'https://api.example.com/v1/runtime-url-secret-99/data'
               f'?custom={fake_google_key}&page=1')

        self.assertEqual(
            redaction_util.redact_url(url),
            'https://api.example.com/v1/[REDACTED]/data'
            '?custom=[REDACTED]&page=1',
        )

    def test_is_idempotent_and_handles_malformed_or_empty_inputs(self):
        url = 'https://user:pass@api.example.com:8080/v1/key/sec1?key=sec2&q=1'
        once = redaction_util.redact_url(url)
        twice = redaction_util.redact_url(once)

        self.assertEqual(
            once,
            'https://[REDACTED]@api.example.com:8080/v1/key/[REDACTED]'
            '?key=[REDACTED]&q=1',
        )
        self.assertEqual(twice, once)
        self.assertEqual(redaction_util.redact_url(''), '')
        self.assertIsNone(
            redaction_util.redact_url(None))  # type: ignore[arg-type]
        self.assertEqual(
            redaction_util.redact_url('http://[invalid/path?key=fake-secret'),
            'http://[invalid/path?key=[REDACTED]',
        )

    def test_redacts_fragments_semicolons_encoded_names_commas_and_signed_urls(
            self):
        self.assertEqual(
            redaction_util.redact_url(
                'https://app.example.com/cb#access_token=frag-secret&state=ok'),
            'https://app.example.com/cb#access_token=[REDACTED]&state=ok',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://app.example.com/cb#key=frag-key;state=ok'),
            'https://app.example.com/cb#key=[REDACTED];state=ok',
        )
        self.assertEqual(
            redaction_util.redact_url('https://app.example.com/doc#section-2'),
            'https://app.example.com/doc#section-2',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://api.example.com/v1?a=1;key=semi-secret;b=2'),
            'https://api.example.com/v1?a=1;key=[REDACTED];b=2',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://api.example.com/v1?%61pi_key=enc-sec&pageToken=abc123'
            ),
            'https://api.example.com/v1?%61pi_key=[REDACTED]&pageToken=abc123',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://storage.example.com/obj'
                '?X-Goog-Signature=gsig123&X-Amz-Signature=asig456'
                '&url_signature=usig789&expires=999'),
            'https://storage.example.com/obj'
            '?X-Goog-Signature=[REDACTED]&X-Amz-Signature=[REDACTED]'
            '&url_signature=[REDACTED]&expires=999',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://maps.googleapis.com/maps/api/geocode/json'
                '?latlng=40.7,-73.9&api_key_prod=maps-secret&maps-key=mkey'),
            'https://maps.googleapis.com/maps/api/geocode/json'
            '?latlng=40.7,-73.9&api_key_prod=[REDACTED]&maps-key=[REDACTED]',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://alice:secret@[::ffff:192.0.2.1]:8080/v1?key=k1'),
            'https://[REDACTED]@[::ffff:192.0.2.1]:8080/v1?key=[REDACTED]',
        )

    def test_redacts_firms_without_slash_and_special_chars_in_parsed_path(self):
        self.assertEqual(
            redaction_util.redact_url(
                'https://firms.modaps.eosdis.nasa.gov/api/area/csv/'
                'fake-firms-key'),
            'https://firms.modaps.eosdis.nasa.gov/api/area/csv/[REDACTED]',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://api.example.com/v1/key/sec,1;2)/items'),
            'https://api.example.com/v1/key/[REDACTED]/items',
        )
        self.assertEqual(
            redaction_util.redact_url(
                'https://api.example.com/v1/key/SEC1/key/SEC2'),
            'https://api.example.com/v1/key/[REDACTED]/key/[REDACTED]',
        )


class RedactCliArgsTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction_util.clear_registered_secrets()

    def tearDown(self):
        redaction_util.clear_registered_secrets()
        super().tearDown()

    def test_redacts_flag_equals_and_space_separated_sensitive_flags(self):
        args = [
            'python3',
            'script.py',
            '--dc_api_key=fake-dc-secret',
            '-key=fake-short-key',
            '--maps_api_key=',
            '--google_genai_key',
            'fake-genai-secret',
            '-token',
            'fake-token-val',
            '--strip_api_keys',
            '--filter_key=col_name',
            '--data_key',
            'value_col',
        ]
        snapshot = list(args)

        redacted = redaction_util.redact_cli_args(args)

        self.assertEqual(
            redacted,
            [
                'python3',
                'script.py',
                '--dc_api_key=[REDACTED]',
                '-key=[REDACTED]',
                '--maps_api_key=',
                '--google_genai_key',
                '[REDACTED]',
                '-token',
                '[REDACTED]',
                '--strip_api_keys',
                '--filter_key=col_name',
                '--data_key',
                'value_col',
            ],
        )
        self.assertEqual(args, snapshot)

    def test_redacts_inline_dict_flags_and_falls_back_for_malformed_dicts(self):
        args = [
            '--config_file="{\'dc_api_key\': \'fake-secret\', \'mode\': \'fast\'}"',
            "--config_params={'maps_key': 'fake-maps', 'limit': 5}",
            '--json_cfg',
            '{"api_key": "fake-json-secret", "enabled": true}',
            '--bad_dict={invalid https://api.example.com/v1?key=fake-url-secret}',
        ]

        redacted = redaction_util.redact_cli_args(args)

        self.assertEqual(
            redacted,
            [
                '--config_file="{\'dc_api_key\': \'[REDACTED]\', \'mode\': \'fast\'}"',
                "--config_params={'maps_key': '[REDACTED]', 'limit': 5}",
                '--json_cfg',
                '{"api_key": "[REDACTED]", "enabled": true}',
                '--bad_dict={invalid https://api.example.com/v1?key=[REDACTED]}',
            ],
        )

    def test_redacts_positional_urls_and_registered_secrets(self):
        redaction_util.register_secrets('cli-registered-secret-42')
        args = (
            'curl',
            'https://user:pass@api.example.com/v1?key=fake-key&q=ok',
            'cli-registered-secret-42',
        )

        redacted = redaction_util.redact_cli_args(args)

        self.assertEqual(
            redacted,
            [
                'curl',
                'https://[REDACTED]@api.example.com/v1?key=[REDACTED]&q=ok',
                '[REDACTED]',
            ],
        )

    def test_preserves_non_secret_boolean_flags_and_positional_args(self):
        args = [
            'python',
            'run.py',
            '--strip_api_keys',
            'input.csv',
            '--strip_api_keys=True',
            '--pageToken=abc123',
            '--mapsKey=fake-maps-secret',
        ]

        redacted = redaction_util.redact_cli_args(args)

        self.assertEqual(
            redacted,
            [
                'python',
                'run.py',
                '--strip_api_keys',
                'input.csv',
                '--strip_api_keys=True',
                '--pageToken=abc123',
                '--mapsKey=[REDACTED]',
            ],
        )

    def test_redacts_comma_separated_urls_in_cli_flag(self):
        args = ['--data_url=https://a.com?key=s1,https://b.com?key=s2']

        redacted = redaction_util.redact_cli_args(args)

        self.assertEqual(
            redacted,
            [
                '--data_url=https://a.com?key=[REDACTED],'
                'https://b.com?key=[REDACTED]'
            ],
        )

    def test_redacts_path_env_assignment_dash_secret_and_json_list_flags(self):
        args = [
            'env',
            'DC_API_KEY=env-secret-123',
            'PWD=/work',
            pathlib.Path('/tmp/run.py'),
            '--dc_api_key',
            '-secret-123',
            '--dc_api_key',
            '-v',
            '--configs=[{"api_key": "list-secret", "name": "a"}]',
        ]

        redacted = redaction_util.redact_cli_args(args)

        self.assertEqual(
            redacted,
            [
                'env',
                'DC_API_KEY=[REDACTED]',
                'PWD=/work',
                '/tmp/run.py',
                '--dc_api_key',
                '[REDACTED]',
                '--dc_api_key',
                '-v',
                '--configs=[{"api_key": "[REDACTED]", "name": "a"}]',
            ],
        )
        self.assertIn('/tmp/run.py', ' '.join(redacted))

    def test_redact_config_string_handles_json_malformed_dicts_and_kv_pairs(
            self):
        self.assertEqual(
            redaction_util.redact_config_string(
                "{'dc_api_key': 'secret', 'mode': 'fast', broken()}"),
            "{'dc_api_key': '[REDACTED]', 'mode': 'fast', broken()}",
        )
        self.assertEqual(
            redaction_util.redact_config_string(
                '{"dc_api_key": "secret", broken}'),
            '{"dc_api_key": "[REDACTED]", broken}',
        )
        self.assertEqual(
            redaction_util.redact_config_string('dc_api_key=secret,mode=fast'),
            'dc_api_key=[REDACTED],mode=fast',
        )
        self.assertEqual(
            redaction_util.redact_config_string(
                "dc_api_key='my secret',mode=fast"),
            "dc_api_key='[REDACTED]',mode=fast",
        )
        self.assertEqual(
            redaction_util.redact_config_string(
                '{"api_key": "json-secret", "count": 2}'),
            '{"api_key": "[REDACTED]", "count": 2}',
        )

    def test_register_secrets_from_cli_args_extracts_all_secret_shapes(self):
        args = [
            'env',
            'GOOGLE_API_KEY=cli-env-secret-111',
            'python',
            pathlib.Path('/tmp/run.py'),
            '--dc_api_key=cli-eq-secret-222',
            '--maps_api_key',
            '-cli-dash-secret-333',
            '--config_file="{\'genai_api_key\': \'cli-dict-secret-444\'}"',
            '--configs=[{"api_key": "cli-list-secret-555"}]',
            '--kv=search_key=cli-kv-secret-666,mode=fast',
            '--strip_api_keys',
            'input.csv',
        ]

        redaction_util.register_secrets_from_cli_args(args)

        self.assertEqual(
            redaction_util.redact_text(
                '1=cli-env-secret-111 2=cli-eq-secret-222 '
                '3=-cli-dash-secret-333 4=cli-dict-secret-444 '
                '5=cli-list-secret-555 6=cli-kv-secret-666 '
                'ok=input.csv mode=fast'),
            '1=[REDACTED] 2=[REDACTED] 3=[REDACTED] 4=[REDACTED] '
            '5=[REDACTED] 6=[REDACTED] ok=input.csv mode=fast',
        )


class RedactTextAndRegistryTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction_util.clear_registered_secrets()

    def tearDown(self):
        redaction_util.clear_registered_secrets()
        super().tearDown()

    def test_handles_non_strings_and_empty_string(self):
        self.assertIsNone(
            redaction_util.redact_text(None))  # type: ignore[arg-type]
        self.assertEqual(redaction_util.redact_text(123),
                         123)  # type: ignore[arg-type]
        self.assertEqual(redaction_util.redact_text(''), '')

    def test_registered_secrets_respect_min_length_and_longest_first(self):
        redaction_util.register_secrets(
            None,  # type: ignore[arg-type]
            12345678,  # type: ignore[arg-type]
            '        ',
            '1234567',
            '   abc   ',
            '12345678',
            'shared_secret',
            'shared_secret_extended',
            'sec+ret.key$123[0]',
        )
        text = ('short=1234567 exact8=12345678 '
                'long=shared_secret_extended base=shared_secret '
                'regex=sec+ret.key$123[0]')

        redacted = redaction_util.redact_text(text)

        self.assertEqual(
            redacted,
            'short=1234567 exact8=[REDACTED] '
            'long=[REDACTED] base=[REDACTED] '
            'regex=[REDACTED]',
        )

        redaction_util.clear_registered_secrets()
        self.assertEqual(redaction_util.redact_text('exact8=12345678'),
                         'exact8=12345678')

    def test_ignores_redacted_marker_substrings_for_idempotency(self):
        redaction_util.register_secrets('REDACTED', '[REDACTED]')
        sample = 'key=[REDACTED] status=REDACTED'

        once = redaction_util.redact_text(sample)
        twice = redaction_util.redact_text(
            once,
            extra_secrets=('REDACTED', '[REDACTED]'),
        )

        self.assertEqual(once, sample)
        self.assertEqual(twice, sample)

    def test_registers_url_encoded_form_of_registered_secret(self):
        redaction_util.register_secrets('sec+ret/123')

        redacted = redaction_util.redact_text(
            'raw=sec+ret/123 encoded=sec%2Bret%2F123')

        self.assertEqual(redacted, 'raw=[REDACTED] encoded=[REDACTED]')

    def test_bare_string_and_bytes_extra_secrets_treated_as_single_values(self):
        self.assertEqual(
            redaction_util.redact_text(
                'hello my-secret-value world',
                extra_secrets='my-secret-value',
            ),
            'hello [REDACTED] world',
        )
        self.assertEqual(
            redaction_util.redact_text(
                'hello my-bytes-secret world',
                extra_secrets=b'my-bytes-secret',  # type: ignore[arg-type]
            ),
            'hello [REDACTED] world',
        )

    def test_register_secrets_from_mapping_recurses_and_handles_cycles(self):
        cyclic: dict[str, object] = {
            'dc_api_key': 'mapping-dc-secret-123',
            'output_dir': 'not-a-secret-value',
            'strip_api_keys': True,
            'empty_api_key': '',
            'short_api_key': 'short',
            'stages': [{
                'name': 'download',
                'nasa_firms_api_key': 'mapping-firms-secret-456',
            }],
            'api_keys': ['mapping-list-secret-789'],
        }
        cyclic['self'] = cyclic

        redaction_util.register_secrets_from_mapping(None)
        redaction_util.register_secrets_from_mapping(cyclic)

        self.assertEqual(
            redaction_util.redact_text(
                'a=mapping-dc-secret-123 b=mapping-firms-secret-456 '
                'c=mapping-list-secret-789 d=not-a-secret-value e=short'),
            'a=[REDACTED] b=[REDACTED] c=[REDACTED] '
            'd=not-a-secret-value e=short',
        )

    def test_dual_import_shares_canonical_module_and_registry(self):
        bare_module = importlib.import_module('redaction_util')

        self.assertIs(bare_module, redaction_util)
        self.assertIs(sys.modules['redaction_util'],
                      sys.modules['util.redaction_util'])

    def test_redact_text_avoids_quadratic_backtracking_on_large_inputs(self):
        plain_payload = 'a' * 50_000
        url_payload = 'https://' + 'a' * 50_000

        start_plain = time.perf_counter()
        redacted_plain = redaction_util.redact_text(plain_payload)
        elapsed_plain = time.perf_counter() - start_plain

        start_url = time.perf_counter()
        redacted_url = redaction_util.redact_text(url_payload)
        elapsed_url = time.perf_counter() - start_url

        self.assertEqual(redacted_plain, plain_payload)
        self.assertEqual(redacted_url, url_payload)
        self.assertLess(elapsed_plain, 0.2)
        self.assertLess(elapsed_url, 0.2)

    def test_extra_secrets_scrubbed_longest_first_without_persisting(self):
        text = 'a=tok_abc_full b=tok_abc'

        redacted = redaction_util.redact_text(
            text,
            extra_secrets=('tok_abc', 'tok_abc_full', '', '   '),
        )

        self.assertEqual(redacted, 'a=[REDACTED] b=[REDACTED]')
        self.assertEqual(redaction_util.redact_text(text), text)

    def test_scrubs_google_github_and_bearer_token_patterns(self):
        fake_google = _make_fake_google_key()
        fake_ghp = _make_fake_github_token('ghp')
        fake_ghs = _make_fake_github_token('ghs')
        fake_pat = _make_fake_github_pat()
        text = (
            f'gkey={fake_google} ghp={fake_ghp} ghs={fake_ghs} pat={fake_pat} '
            'hdr="Bearer eyJhbGciOiJIUzI1NiJ9.payload1234567890==" '
            'lower="bearer abcdefghijklmnop" '
            'prose="Bearer of good news"')

        redacted = redaction_util.redact_text(text)

        self.assertEqual(
            redacted,
            'gkey=[REDACTED] ghp=[REDACTED] ghs=[REDACTED] pat=[REDACTED] '
            'hdr="Bearer [REDACTED]" '
            'lower="bearer [REDACTED]" '
            'prose="Bearer of good news"',
        )

    def test_scrubs_inline_urls_without_corrupting_normal_prose(self):
        text = ('Failed fetching https://alice:secret@api.example.com:8080/v1'
                '?apiToken=fake-tok&format=json. '
                'Also GET /v1/key/fake-path-key/items and '
                'GET /api/area/csv/fake-firms-key/VIIRS/world/1. '
                'Prose: What is the key? Check key=value, path/key/value, '
                'and email admin@example.com.')

        redacted = redaction_util.redact_text(text)

        self.assertEqual(
            redacted,
            'Failed fetching https://[REDACTED]@api.example.com:8080/v1'
            '?apiToken=[REDACTED]&format=json. '
            'Also GET /v1/key/[REDACTED]/items and '
            'GET /api/area/csv/[REDACTED]/VIIRS/world/1. '
            'Prose: What is the key? Check key=value, path/key/value, '
            'and email admin@example.com.',
        )

    def test_scrubs_fragments_commas_signed_urls_and_basic_auth_in_text(self):
        self.assertEqual(
            redaction_util.redact_text(
                'Redirect https://app.example.com/cb#access_token=frag-sec'
                '&state=ok'),
            'Redirect https://app.example.com/cb#access_token=[REDACTED]'
            '&state=ok',
        )
        self.assertEqual(
            redaction_util.redact_text(
                'Maps https://maps.googleapis.com/maps/api/geocode/json'
                '?latlng=40.7,-73.9&api_key_prod=maps-secret, done.'),
            'Maps https://maps.googleapis.com/maps/api/geocode/json'
            '?latlng=40.7,-73.9&api_key_prod=[REDACTED], done.',
        )
        self.assertEqual(
            redaction_util.redact_text(
                'Signed https://storage.example.com/obj'
                '?X-Goog-Signature=gsig123&X-Amz-Signature=asig456'),
            'Signed https://storage.example.com/obj'
            '?X-Goog-Signature=[REDACTED]&X-Amz-Signature=[REDACTED]',
        )
        self.assertEqual(
            redaction_util.redact_text(
                'Authorization: Basic ZmFrZTpwYXNz and '
                'Proxy-Authorization: Basic dXNlcjpwYXNz. '
                'Prose: Basic authentication_handler.'),
            'Authorization: Basic [REDACTED] and '
            'Proxy-Authorization: Basic [REDACTED]. '
            'Prose: Basic authentication_handler.',
        )
        self.assertEqual(
            redaction_util.redact_text(
                'IPv6 https://alice:secret@[::ffff:192.0.2.1]:8080/v1?key=k1'),
            'IPv6 https://[REDACTED]@[::ffff:192.0.2.1]:8080/v1?key=[REDACTED]',
        )

    def test_scrubs_firms_without_slash_multi_key_and_urllib3_paths(self):
        self.assertEqual(
            redaction_util.redact_text('GET /api/area/csv/firms-secret'),
            'GET /api/area/csv/[REDACTED]',
        )
        self.assertEqual(
            redaction_util.redact_text(
                'GET /v1/key/SEC1/key/SEC2/ and /v1/key/SEC3?format=json'),
            'GET /v1/key/[REDACTED]/key/[REDACTED]/ and '
            '/v1/key/[REDACTED]?format=json',
        )
        self.assertEqual(
            redaction_util.redact_text(
                'Max retries exceeded with url: /v1/api/key/secret123 '
                '(Caused by NewConnectionError)'),
            'Max retries exceeded with url: /v1/api/key/[REDACTED] '
            '(Caused by NewConnectionError)',
        )
        self.assertEqual(
            redaction_util.redact_text(
                'Max retries exceeded with url: /v1/api/key/secret123'),
            'Max retries exceeded with url: /v1/api/key/[REDACTED]',
        )

    def test_avoids_userinfo_and_bearer_false_positives(self):
        self.assertEqual(
            redaction_util.redact_text(
                'https://api.example.com,admin@example.com'),
            'https://api.example.com,admin@example.com',
        )
        self.assertEqual(
            redaction_util.redact_text('Header: Bearer\n/tmp/output.csv'),
            'Header: Bearer\n/tmp/output.csv',
        )
        self.assertEqual(
            redaction_util.redact_text('use_bearer /tmp/very_long_path.csv'),
            'use_bearer /tmp/very_long_path.csv',
        )
        self.assertEqual(
            redaction_util.redact_text('cupbearer /tmp/very_long_path.csv'),
            'cupbearer /tmp/very_long_path.csv',
        )
        self.assertEqual(
            redaction_util.redact_text('Bearer abcdefgh=ijklmnop1234'),
            'Bearer [REDACTED]',
        )

    def test_register_secrets_is_thread_safe(self):
        worker_count = 16
        barrier = threading.Barrier(worker_count)

        def worker(idx: int) -> str:
            secret = f'thread-secret-value-{idx:04d}'
            barrier.wait(timeout=5)
            redaction_util.register_secrets(secret)
            return redaction_util.redact_text(f'leak={secret}')

        with concurrent.futures.ThreadPoolExecutor(
                max_workers=worker_count) as executor:
            outputs = list(executor.map(worker, range(worker_count)))

        self.assertEqual(outputs, ['leak=[REDACTED]'] * worker_count)


class SecretRedactingFilterTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction_util.clear_registered_secrets()
        self.stream = io.StringIO()
        self.handler = logging.StreamHandler(self.stream)
        self.handler.setFormatter(
            logging.Formatter('%(levelname)s:%(message)s'))
        self.filter = redaction_util.SecretRedactingFilter()
        self.handler.addFilter(self.filter)
        self.logger = logging.getLogger(f'{__name__}.{self.id()}')
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False
        self.logger.handlers = [self.handler]

    def tearDown(self):
        self.logger.handlers.clear()
        redaction_util.clear_registered_secrets()
        super().tearDown()

    def test_redacts_string_msg_and_preserves_numeric_and_bool_tuple_args(self):
        fake_google = _make_fake_google_key()
        self.logger.info(
            'Fetched %d rows in %.2fs ok=%s extra=%s from %s (key=%s)',
            42,
            1.25,
            True,
            None,
            'https://api.example.com/v1?key=fake-url-secret&page=2',
            fake_google,
        )

        self.assertEqual(
            self.stream.getvalue(),
            'INFO:Fetched 42 rows in 1.25s ok=True extra=None from '
            'https://api.example.com/v1?key=[REDACTED]&page=2 '
            '(key=[REDACTED])\n',
        )

    def test_redacts_dict_args_for_named_formatting_without_mutating_input(
            self):
        payload = {
            'dc_api_key': 'fake-dc-secret',
            'count': 7,
            'ratio': 0.75,
            'url': 'https://user:pass@example.com/v1',
        }
        snapshot = copy.deepcopy(payload)

        self.logger.info(
            'key=%(dc_api_key)s count=%(count)d ratio=%(ratio).2f url=%(url)s',
            payload,
        )

        self.assertEqual(
            self.stream.getvalue(),
            'INFO:key=[REDACTED] count=7 ratio=0.75 '
            'url=https://[REDACTED]@example.com/v1\n',
        )
        self.assertEqual(payload, snapshot)

    def test_redacts_exception_argument(self):
        err = RuntimeError('Request failed for https://api.example.com?key=sec')

        self.logger.error('Download error: %s', err)

        self.assertEqual(
            self.stream.getvalue(),
            'ERROR:Download error: Request failed for '
            'https://api.example.com?key=[REDACTED]\n',
        )

    def test_redacts_exc_info_traceback_and_clears_raw_exc_info(self):
        redaction_util.register_secrets('traceback-secret-9876')
        captured_records: list[logging.LogRecord] = []

        class _CaptureHandler(logging.Handler):

            def emit(self, record: logging.LogRecord) -> None:
                captured_records.append(record)

        capture = _CaptureHandler()
        capture.addFilter(self.filter)
        self.logger.addHandler(capture)

        try:
            raise ValueError(
                'Failed https://user:pass@api.example.com?token=tok123 '
                'with traceback-secret-9876')
        except ValueError:
            self.logger.exception('Operation failed')

        output = self.stream.getvalue()
        self.assertIn('ERROR:Operation failed', output)
        self.assertIn(
            'ValueError: Failed https://[REDACTED]@api.example.com'
            '?token=[REDACTED] with [REDACTED]',
            output,
        )
        self.assertNotIn('pass', output)
        self.assertNotIn('tok123', output)
        self.assertNotIn('traceback-secret-9876', output)
        self.assertEqual(len(captured_records), 1)
        self.assertIsNone(captured_records[0].exc_info)

    def test_redacts_preformatted_exc_text_and_stack_info(self):
        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg='Failure with https://api.example.com?key=msg-secret',
            args=(),
            exc_info=None,
            sinfo='Stack frame: https://api.example.com?token=stack-secret',
        )
        record.exc_text = 'Traceback: Bearer supersecretbearertoken123456'

        allowed = self.filter.filter(record)

        self.assertTrue(allowed)
        self.assertEqual(
            record.msg,
            'Failure with https://api.example.com?key=[REDACTED]',
        )
        self.assertEqual(record.exc_text, 'Traceback: Bearer [REDACTED]')
        self.assertEqual(
            record.stack_info,
            'Stack frame: https://api.example.com?token=[REDACTED]',
        )

    def test_redacts_non_string_dict_msg_without_mutating_original(self):
        msg_dict = {
            'dc_api_key': 'fake-dict-msg-secret',
            'count': 3,
            'strip_api_keys': True,
        }
        snapshot = copy.deepcopy(msg_dict)

        self.logger.info(msg_dict)

        self.assertEqual(
            self.stream.getvalue(),
            "INFO:{'dc_api_key': '[REDACTED]', 'count': 3, "
            "'strip_api_keys': True}\n",
        )
        self.assertEqual(msg_dict, snapshot)

    def test_fails_closed_without_crashing_when_redaction_raises(self):

        class _BrokenException(Exception):

            def __str__(self) -> str:
                raise RuntimeError('secret-from-exc-9999')

        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg='Raw secret-msg-1111: %s %s',
            args=(_BrokenException(), 'secret-arg-2222'),
            exc_info=(ValueError, ValueError('secret-exc-3333'), None),
            sinfo='Stack secret-stack-5555',
        )
        record.exc_text = 'Traceback secret-trace-4444'

        self.logger.handle(record)

        output = self.stream.getvalue()
        self.assertEqual(
            output,
            'ERROR:[REDACTED: log redaction failed (RuntimeError)]\n',
        )
        self.assertEqual(record.args, ())
        self.assertIsNone(record.exc_info)
        self.assertIsNone(record.exc_text)
        self.assertIsNone(record.stack_info)
        self.assertNotIn('secret-from-exc-9999', output)
        self.assertNotIn('secret-msg-1111', output)
        self.assertNotIn('secret-arg-2222', output)
        self.assertNotIn('secret-exc-3333', output)
        self.assertNotIn('secret-trace-4444', output)
        self.assertNotIn('secret-stack-5555', output)

    def test_formats_percent_urls_before_redacting_without_type_or_padding_errors(
            self):
        self.logger.info('GET https://api.example.com/v1?key=%s',
                         'my-query-secret')
        self.logger.info('GET https://%s:%s@api.example.com/v1', 'alice',
                         'superpass')
        self.logger.info('GET https://api.example.com/v1/key/%s/items',
                         'my-path-secret')
        self.logger.info(
            'GET https://api.example.com/v1?api_key=real-key&page=%d&rate=%.2f '
            '(100%%)',
            3,
            1.25,
        )

        self.assertEqual(
            self.stream.getvalue(),
            'INFO:GET https://api.example.com/v1?key=[REDACTED]\n'
            'INFO:GET https://[REDACTED]@api.example.com/v1\n'
            'INFO:GET https://api.example.com/v1/key/[REDACTED]/items\n'
            'INFO:GET https://api.example.com/v1?api_key=[REDACTED]'
            '&page=3&rate=1.25 (100%)\n',
        )

    def test_redacts_split_bearer_custom_objects_bytes_and_dict_percent_s_arg(
            self):

        class _SecretHolder:

            def __str__(self) -> str:
                return 'https://api.example.com/v1?key=custom-obj-secret'

        cfg = {'dc_api_key': 'dict-arg-secret', 'count': 5}
        snapshot = copy.deepcopy(cfg)

        self.logger.info('Authorization: Bearer %s',
                         'eyJhbGciOiJIUzI1NiJ9.payload1234')
        self.logger.info(_SecretHolder())
        self.logger.info('got %s', _SecretHolder())
        self.logger.info('bytes %s',
                         b'https://api.example.com/v1?key=bytes-secret')
        self.logger.info('cfg=%s', cfg)

        self.assertEqual(
            self.stream.getvalue(),
            'INFO:Authorization: Bearer [REDACTED]\n'
            'INFO:https://api.example.com/v1?key=[REDACTED]\n'
            'INFO:got https://api.example.com/v1?key=[REDACTED]\n'
            "INFO:bytes b'https://api.example.com/v1?key=[REDACTED]'\n"
            "INFO:cfg={'dc_api_key': '[REDACTED]', 'count': 5}\n",
        )
        self.assertEqual(cfg, snapshot)

    def test_broken_custom_object_str_fails_closed(self):

        class _BrokenObject:

            def __str__(self) -> str:
                raise RuntimeError('secret-from-custom-str-8888')

        self.logger.info(_BrokenObject())
        self.logger.info('got %s', _BrokenObject())

        output = self.stream.getvalue()
        self.assertEqual(
            output,
            'INFO:[REDACTED: log redaction failed (RuntimeError)]\n'
            'INFO:[REDACTED: log redaction failed (RuntimeError)]\n',
        )
        self.assertNotIn('secret-from-custom-str-8888', output)

    def test_redacts_extra_and_cloud_logging_record_attributes(self):
        captured_records: list[logging.LogRecord] = []

        class _CaptureHandler(logging.Handler):

            def emit(self, record: logging.LogRecord) -> None:
                captured_records.append(record)

        capture = _CaptureHandler()
        capture.addFilter(self.filter)
        self.logger.handlers = [capture]

        json_fields = {
            'dc_api_key': 'extra-json-secret',
            'url': 'https://api.example.com/v1?key=extra-url-secret',
            'count': 2,
        }
        labels = {'api_key': 'extra-label-secret', 'env': 'test'}
        http_request = {
            'requestUrl': 'https://api.example.com/v1?token=extra-http-secret',
        }
        http_request_str = (
            '{"requestUrl": "https://api.example.com?key=str-secret"}')
        json_snapshot = copy.deepcopy(json_fields)
        labels_snapshot = copy.deepcopy(labels)
        http_snapshot = copy.deepcopy(http_request)

        self.logger.info(
            'Structured event',
            extra={
                'json_fields': json_fields,
                'labels': labels,
                'http_request': http_request,
                'dc_api_key': 'top-level-extra-secret',
                '_http_request_str': http_request_str,
            },
        )

        self.assertEqual(len(captured_records), 1)
        rec = captured_records[0]
        self.assertEqual(
            rec.json_fields,
            {
                'dc_api_key': redaction_util.REDACTED,
                'url': 'https://api.example.com/v1?key=[REDACTED]',
                'count': 2,
            },
        )
        self.assertEqual(
            rec.labels,
            {
                'api_key': redaction_util.REDACTED,
                'env': 'test',
            },
        )
        self.assertEqual(
            rec.http_request,
            {
                'requestUrl': 'https://api.example.com/v1?token=[REDACTED]',
            },
        )
        self.assertEqual(rec.dc_api_key, redaction_util.REDACTED)
        self.assertEqual(
            rec._http_request_str,
            '{"requestUrl": "https://api.example.com?key=[REDACTED]"}',
        )
        self.assertEqual(json_fields, json_snapshot)
        self.assertEqual(labels, labels_snapshot)
        self.assertEqual(http_request, http_snapshot)

    def test_fail_closed_removes_extra_record_attributes(self):

        class _BrokenObject:

            def __str__(self) -> str:
                raise RuntimeError('secret-in-broken-str')

        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg=_BrokenObject(),
            args=(),
            exc_info=None,
        )
        record.json_fields = {'dc_api_key': 'secret-in-json-fields'}
        record.labels = {'token': 'secret-in-labels'}
        record.http_request = {
            'requestUrl': 'https://api.example.com?key=secret-in-http',
        }

        self.logger.handle(record)

        self.assertEqual(
            self.stream.getvalue(),
            'ERROR:[REDACTED: log redaction failed (RuntimeError)]\n',
        )
        self.assertFalse(hasattr(record, 'json_fields'))
        self.assertFalse(hasattr(record, 'labels'))
        self.assertFalse(hasattr(record, 'http_request'))
        self.assertTrue(getattr(record, '_dc_redacted', False))

    def test_redacts_exc_info_tuple_with_none_type_and_exception_instance(self):
        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg='Failed',
            args=(),
            exc_info=(
                None,
                ValueError('https://api.example.com/v1?key=tuple-secret'),
                None,
            ),
        )

        self.filter.filter(record)

        self.assertIsNone(record.exc_info)
        self.assertIn(
            'ValueError: https://api.example.com/v1?key=[REDACTED]',
            record.exc_text or '',
        )
        self.assertNotIn('tuple-secret', record.exc_text or '')

    def test_filter_is_idempotent_across_logger_and_handler(self):
        self.logger.addFilter(redaction_util.SecretRedactingFilter())
        self.addCleanup(self.logger.filters.clear)

        with mock.patch.object(
                redaction_util,
                'redact_text',
                wraps=redaction_util.redact_text,
        ) as mock_redact:
            self.logger.info('GET https://api.example.com/v1?key=idem-secret')

        self.assertEqual(mock_redact.call_count, 1)
        self.assertEqual(
            self.stream.getvalue(),
            'INFO:GET https://api.example.com/v1?key=[REDACTED]\n',
        )


if __name__ == '__main__':
    unittest.main()
