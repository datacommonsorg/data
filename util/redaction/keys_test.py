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
"""Unit tests for util.redaction.keys."""

import os
import sys
import time
import unittest

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util.redaction import keys


class IsSensitiveKeyTest(unittest.TestCase):

    def test_matches_api_and_service_keys(self):
        self.assertTrue(keys.is_sensitive_key('dc_api_key'))
        self.assertTrue(keys.is_sensitive_key('maps_api_key'))
        self.assertTrue(keys.is_sensitive_key('google_api_key'))
        self.assertTrue(keys.is_sensitive_key('google_genai_key'))
        self.assertTrue(keys.is_sensitive_key('custom_search_key'))
        self.assertTrue(keys.is_sensitive_key('maps_key'))
        self.assertTrue(keys.is_sensitive_key('resolve_api_key'))
        self.assertTrue(keys.is_sensitive_key('genai_api_key'))
        self.assertTrue(keys.is_sensitive_key('llm_api_key'))
        self.assertTrue(keys.is_sensitive_key('nasa_firms_api_key'))

    def test_normalizes_key_case_and_separators(self):
        self.assertTrue(keys.is_sensitive_key('API_KEY'))
        self.assertTrue(keys.is_sensitive_key('apiKey'))
        self.assertTrue(keys.is_sensitive_key('api-key'))

    def test_matches_credentials_tokens_and_passwords(self):
        self.assertTrue(keys.is_sensitive_key('credentials'))
        self.assertTrue(keys.is_sensitive_key('credential'))
        self.assertTrue(keys.is_sensitive_key('access_key'))
        self.assertTrue(keys.is_sensitive_key('private_key'))
        self.assertTrue(keys.is_sensitive_key('client_secret'))
        self.assertTrue(keys.is_sensitive_key('access_token'))
        self.assertTrue(keys.is_sensitive_key('auth_token'))
        self.assertTrue(keys.is_sensitive_key('password'))
        self.assertTrue(keys.is_sensitive_key('passwd'))
        self.assertTrue(keys.is_sensitive_key('db_pwd'))

    def test_matches_auth_headers_and_cookies(self):
        self.assertTrue(keys.is_sensitive_key('Authorization'))
        self.assertTrue(keys.is_sensitive_key('bearer'))
        self.assertTrue(keys.is_sensitive_key('cookie'))
        self.assertTrue(keys.is_sensitive_key('X-API-Key'))
        self.assertTrue(keys.is_sensitive_key('X-Goog-Api-Key'))
        self.assertTrue(keys.is_sensitive_key('X-App-Token'))
        self.assertTrue(keys.is_sensitive_key('X-ClientId'))

    def test_does_not_match_bare_or_empty_key(self):
        self.assertFalse(keys.is_sensitive_key('key'))
        self.assertFalse(keys.is_sensitive_key('KEY'))
        self.assertFalse(keys.is_sensitive_key(''))

    def test_does_not_match_operational_keys(self):
        self.assertFalse(keys.is_sensitive_key('resolver_normalize_key'))
        self.assertFalse(keys.is_sensitive_key('duplicate_svobs_key'))
        self.assertFalse(keys.is_sensitive_key('duplicate_statvars_key'))
        self.assertFalse(keys.is_sensitive_key('aggregate_key'))
        self.assertFalse(keys.is_sensitive_key('data_key'))
        self.assertFalse(keys.is_sensitive_key('numeric_data_key'))
        self.assertFalse(keys.is_sensitive_key('pv_lookup_key'))
        self.assertFalse(keys.is_sensitive_key('default_pvs_key'))
        self.assertFalse(keys.is_sensitive_key('filter_key'))
        self.assertFalse(keys.is_sensitive_key('date_format_key'))
        self.assertFalse(keys.is_sensitive_key('regex_key'))
        self.assertFalse(keys.is_sensitive_key('format_key'))
        self.assertFalse(keys.is_sensitive_key('eval_key'))
        self.assertFalse(keys.is_sensitive_key('sampler_rows_per_key'))
        self.assertFalse(keys.is_sensitive_key('sampler_row_keys'))
        self.assertFalse(keys.is_sensitive_key('sampler_column_keys'))
        self.assertFalse(keys.is_sensitive_key('keyString'))

    def test_non_string_key_returns_false(self):
        self.assertFalse(keys.is_sensitive_key(None))  # type: ignore[arg-type]
        self.assertFalse(keys.is_sensitive_key(123))  # type: ignore[arg-type]

    def test_matches_camel_case_dotted_and_repo_credential_names(self):
        self.assertTrue(keys.is_sensitive_key('mapsKey'))
        self.assertTrue(keys.is_sensitive_key('googleGenaiKey'))
        self.assertTrue(keys.is_sensitive_key('accessKey'))
        self.assertTrue(keys.is_sensitive_key('privateKey'))
        self.assertTrue(keys.is_sensitive_key('api.key'))
        self.assertTrue(keys.is_sensitive_key('X-Client-Id'))
        self.assertTrue(keys.is_sensitive_key('registrationkey'))
        self.assertTrue(keys.is_sensitive_key('registrationKey'))
        self.assertTrue(keys.is_sensitive_key('JSESSIONID'))
        self.assertTrue(keys.is_sensitive_key('session_id'))
        self.assertTrue(keys.is_sensitive_key('db_pwd'))
        self.assertTrue(keys.is_sensitive_key('passphrase'))
        self.assertTrue(keys.is_sensitive_key('auth_key'))
        self.assertTrue(keys.is_sensitive_key('subscription_key'))
        self.assertTrue(keys.is_sensitive_key('gh_pat'))

    def test_excludes_non_secret_env_vars_flags_pagination_and_pointers(self):
        self.assertFalse(keys.is_sensitive_key('PWD'))
        self.assertFalse(keys.is_sensitive_key('OLDPWD'))
        self.assertFalse(
            keys.is_sensitive_key('GOOGLE_APPLICATION_CREDENTIALS'))
        self.assertFalse(keys.is_sensitive_key('BDL_API_SECRET_RESOURCE'))
        self.assertFalse(keys.is_sensitive_key('api_key_gcs_path'))
        self.assertFalse(keys.is_sensitive_key('credentials_file'))
        self.assertFalse(keys.is_sensitive_key('secrets_dir'))
        self.assertFalse(keys.is_sensitive_key('token_directory'))
        self.assertFalse(keys.is_sensitive_key('api_secret_name'))
        self.assertFalse(keys.is_sensitive_key('pageToken'))
        self.assertFalse(keys.is_sensitive_key('nextPageToken'))
        self.assertFalse(keys.is_sensitive_key('nextToken'))
        self.assertFalse(keys.is_sensitive_key('next_token'))
        self.assertFalse(keys.is_sensitive_key('continuationToken'))
        self.assertFalse(keys.is_sensitive_key('ignoreTokens'))
        self.assertFalse(keys.is_sensitive_key('max_tokens'))
        self.assertFalse(keys.is_sensitive_key('max_output_tokens'))
        self.assertFalse(keys.is_sensitive_key('prompt_tokens'))
        self.assertFalse(keys.is_sensitive_key('completion_tokens'))
        self.assertFalse(keys.is_sensitive_key('total_tokens'))
        self.assertFalse(keys.is_sensitive_key('token_count'))
        self.assertFalse(keys.is_sensitive_key('tokenizer'))
        self.assertFalse(keys.is_sensitive_key('strip_api_keys'))
        self.assertFalse(keys.is_sensitive_key('nostrip_api_keys'))
        self.assertFalse(keys.is_sensitive_key('cookieWorked'))
        self.assertFalse(keys.is_sensitive_key('import_config_secret'))

    def test_http_param_signatures_and_next_token_exclusion(self):
        self.assertTrue(keys.is_sensitive_http_param('X-Goog-Signature'))
        self.assertTrue(keys.is_sensitive_http_param('X-Amz-Signature'))
        self.assertTrue(keys.is_sensitive_http_param('x_goog_signature'))
        self.assertTrue(keys.is_sensitive_http_param('x_amz_signature'))
        self.assertFalse(keys.is_sensitive_http_param('nextToken'))
        self.assertFalse(keys.is_sensitive_http_param('next_token'))

    def test_normalize_key_avoids_quadratic_backtracking_on_uppercase(self):
        long_upper = 'A' * 20_000
        start = time.perf_counter()
        normalized = keys.normalize_key(long_upper)
        elapsed = time.perf_counter() - start

        self.assertEqual(normalized, 'a' * 20_000)
        self.assertEqual(keys.normalize_key('XMLHTTPRequest'),
                         'xmlhttp_request')
        self.assertEqual(keys.normalize_key('APIKey'), 'api_key')
        self.assertLess(elapsed, 0.5)


if __name__ == '__main__':
    unittest.main()
