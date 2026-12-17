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
"""Unit tests for util.redaction.containers."""

import collections
from collections.abc import Mapping
import copy
import dataclasses
import json
import os
import sys
import unittest
import urllib.parse

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util.redaction import containers
from util.redaction import keys
from util.redaction import registry
from util.redaction import text


def _make_fake_google_key() -> str:
    # Assemble at runtime so static secret scanners do not flag test literals.
    return 'AIza' + 'SyFakeTestKey' + '0' * 22


class RedactDictTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        registry.clear_registered_secrets()

    def tearDown(self):
        registry.clear_registered_secrets()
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

        redacted = containers.redact_dict(config)

        self.assertEqual(
            redacted,
            {
                'dc_api_key': keys.REDACTED,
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

        redacted = containers.redact_dict(config)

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

        redacted = containers.redact_dict(config)

        self.assertEqual(
            redacted['stages'][0],
            {
                'name': 'download',
                'nasa_firms_api_key': keys.REDACTED,
                'url': ('https://firms.modaps.eosdis.nasa.gov/api/area/csv/'
                        '[REDACTED]/VIIRS_SNPP_NRT/world/10'),
                'batch_days': 10,
            },
        )
        self.assertEqual(
            redacted['api_keys'],
            [keys.REDACTED, '', None, keys.REDACTED],
        )
        self.assertEqual(
            redacted['tokens'],
            (keys.REDACTED, keys.REDACTED),
        )
        self.assertEqual(
            redacted['credentials'],
            {
                'private_key': keys.REDACTED,
                'client_email': keys.REDACTED,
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

        redacted = containers.redact_dict(cyclic)

        self.assertEqual(redacted['dc_api_key'], keys.REDACTED)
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

        redacted = containers.redact_dict(payload)

        self.assertEqual(
            redacted['https://api.example.com?key=[REDACTED]'],
            'val',
        )
        self.assertEqual(
            redacted[b'https://api.example.com?key=[REDACTED]'],
            'bval',
        )
        self.assertEqual(redacted[b'dc_api_key'], keys.REDACTED)
        self.assertEqual(redacted['secret_bytes'], keys.REDACTED)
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

        redacted_cfg = containers.redact_dict(cfg)
        redacted_creds = containers.redact_dict(creds)
        redacted_split = containers.redact_dict(split_url)
        redacted_parsed = containers.redact_dict(parsed_url)

        self.assertEqual(
            redacted_cfg,
            {
                'dc_api_key': keys.REDACTED,
                'host': 'example.com',
                'count': 3,
            },
        )
        self.assertEqual(cfg.dc_api_key, 'dc-secret-val')
        self.assertEqual(
            redacted_creds,
            creds_cls(
                maps_key=keys.REDACTED,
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

        redacted = containers.redact_dict(deep)

        rendered = repr(redacted)
        self.assertIn('<max depth exceeded>', rendered)
        self.assertNotIn('leaf', rendered)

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

        containers.register_secrets_from_mapping(None)
        containers.register_secrets_from_mapping(cyclic)

        self.assertEqual(
            text.redact_text(
                'a=mapping-dc-secret-123 b=mapping-firms-secret-456 '
                'c=mapping-list-secret-789 d=not-a-secret-value e=short'),
            'a=[REDACTED] b=[REDACTED] c=[REDACTED] '
            'd=not-a-secret-value e=short',
        )


class RedactHeadersTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        registry.clear_registered_secrets()

    def tearDown(self):
        registry.clear_registered_secrets()
        super().tearDown()

    def test_returns_none_for_none_input(self):
        self.assertIsNone(containers.redact_headers(None))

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

        redacted = containers.redact_headers(headers)

        self.assertEqual(
            redacted,
            {
                'Authorization': keys.REDACTED,
                'Proxy-Authorization': keys.REDACTED,
                'X-API-Key': keys.REDACTED,
                'X-Goog-Api-Key': keys.REDACTED,
                'X-App-Token': keys.REDACTED,
                'X-ClientId': keys.REDACTED,
                'Cookie': keys.REDACTED,
                'Set-Cookie': keys.REDACTED,
                'X-Custom-Secret': keys.REDACTED,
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

        redacted = containers.redact_headers(headers)

        self.assertEqual(
            redacted,
            {
                b'X-API-Key': keys.REDACTED,
                'X-API-Key': keys.REDACTED,
                'Content-Length': 42,
            },
        )


class RedactHttpParamsTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        registry.clear_registered_secrets()

    def tearDown(self):
        registry.clear_registered_secrets()
        super().tearDown()

    def test_returns_none_for_none_input(self):
        self.assertIsNone(containers.redact_http_params(None))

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

        redacted = containers.redact_http_params(params)

        self.assertEqual(
            redacted,
            {
                'key': keys.REDACTED,
                'KEY': keys.REDACTED,
                'api_key': keys.REDACTED,
                'auth': keys.REDACTED,
                'sig': keys.REDACTED,
                'signature': keys.REDACTED,
                'apitoken': keys.REDACTED,
                'access_token': keys.REDACTED,
                'multi_token': [
                    keys.REDACTED,
                    '',
                    None,
                    keys.REDACTED,
                ],
                'tuple_secret': (keys.REDACTED, ''),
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

        redacted = containers.redact_http_params(params)

        self.assertEqual(
            redacted,
            {
                'pageToken': 'abc123',
                'nextPageToken': 'def456',
                'continuationToken': 'ghi789',
                'ignoreTokens': 'foo',
                'key': keys.REDACTED,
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
            containers.redact_http_params(nested),
            {
                'nested': {
                    'key': keys.REDACTED,
                    'auth': keys.REDACTED,
                    'ok': 'keep-me',
                },
            },
        )
        self.assertEqual(
            containers.redact_http_params(cyclic),
            {
                'key': keys.REDACTED,
                'self': '<circular reference>',
            },
        )
        self.assertEqual(
            containers.redact_http_params(pairs),
            [
                ('key', keys.REDACTED),
                ('pageToken', 'abc123'),
                ('q', 'ok'),
            ],
        )
        self.assertEqual(
            containers.redact_http_params(typed),
            {
                b'key': keys.REDACTED,
                'key': keys.REDACTED,
                'limit': 100,
                'flag': True,
            },
        )


if __name__ == '__main__':
    unittest.main()
