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

import copy
import json
import os
import sys
import unittest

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

    def test_redacts_url_dict_keys_and_sensitive_bytes(self):
        payload = {
            'https://api.example.com?key=key-secret': 'val',
            'secret_bytes': b'raw-secret-bytes',
            'empty_secret': b'',
            'raw_bin': b'\xff\xfe',
        }

        redacted = containers.redact_dict(payload)

        self.assertEqual(
            redacted,
            {
                'https://api.example.com?key=[REDACTED]': 'val',
                'secret_bytes': keys.REDACTED,
                'empty_secret': b'',
                'raw_bin': b'\xff\xfe',
            },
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

    def test_register_secrets_from_mapping_stops_at_max_depth(self):
        deep = json.loads('{"a":' * 100 +
                          '{"dc_api_key": "deep-leaf-val-9999"}' + '}' * 100)
        deep['top_api_key'] = 'top-level-val-8888'

        containers.register_secrets_from_mapping(deep)

        self.assertEqual(
            text.redact_text('top=top-level-val-8888 leaf=deep-leaf-val-9999'),
            'top=[REDACTED] leaf=deep-leaf-val-9999',
        )

    def test_masks_custom_objects_and_exceptions_under_sensitive_keys(self):

        class _CustomValue:

            def __init__(self, raw: str):
                self.raw = raw

            def __str__(self) -> str:
                return self.raw

        public_obj = _CustomValue('public-custom-val')
        public_exc = ValueError('public-err')
        payload = {
            'api_key': _CustomValue('sensitive-custom-val'),
            'client_secret': ValueError('sensitive-err-val'),
            'public_obj': public_obj,
            'public_exc': public_exc,
        }

        redacted = containers.redact_dict(payload)

        self.assertEqual(redacted['api_key'], keys.REDACTED)
        self.assertEqual(redacted['client_secret'], keys.REDACTED)
        self.assertIs(redacted['public_obj'], public_obj)
        self.assertIs(redacted['public_exc'], public_exc)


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

    def test_redacts_nested_and_cyclic_http_params(self):
        nested = {
            'nested': {
                'key': 'nested-key-secret',
                'auth': 'nested-auth-secret',
                'ok': 'keep-me',
            },
        }
        cyclic: dict[str, object] = {'key': 'cyclic-secret'}
        cyclic['self'] = cyclic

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


if __name__ == '__main__':
    unittest.main()
