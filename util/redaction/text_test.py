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
"""Unit tests for util.redaction.text."""

import os
import sys
import time
import unittest

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util.redaction import registry
from util.redaction import text


def _make_fake_google_key() -> str:
    # Assemble at runtime so static secret scanners do not flag test literals.
    return 'AIza' + 'SyFakeTestKey' + '0' * 22


def _make_fake_google_access() -> str:
    return 'ya29' + '.a0AfB_byC1234567890-'


def _make_fake_github_token(prefix: str = 'ghp') -> str:
    return prefix + '_' + 'a1b2c3d4e5' * 3


def _make_fake_github_pat() -> str:
    return 'github_pat' + '_' + 'test1234567890_abcdefghij'


def _make_fake_pem(label: str = '') -> str:
    prefix = f'{label} ' if label else ''
    hdr = '-----BEGIN ' + prefix + 'PRIVATE ' + 'KEY-----'
    ftr = '-----END ' + prefix + 'PRIVATE ' + 'KEY-----'
    return f'{hdr}\nMIIEfakeBody123456\n{ftr}'


class RedactUrlTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        registry.clear_registered_secrets()

    def tearDown(self):
        registry.clear_registered_secrets()
        super().tearDown()

    def test_redacts_userinfo_preserving_host_and_port(self):
        self.assertEqual(
            text.redact_url(
                'https://alice:supersecret@api.example.com:8443/v1/items'),
            'https://[REDACTED]@api.example.com:8443/v1/items',
        )
        self.assertEqual(
            text.redact_url('https://user:p@ssword@api.example.com/v1'),
            'https://[REDACTED]@api.example.com/v1',
        )
        self.assertEqual(
            text.redact_url('https://tokenonly@github.com/org/repo.git'),
            'https://[REDACTED]@github.com/org/repo.git',
        )
        self.assertEqual(
            text.redact_url('https://alice:secret@[::1]:8080/data'),
            'https://[REDACTED]@[::1]:8080/data',
        )

    def test_redacts_key_and_token_query_params(self):
        url = ('https://api.example.com/v1'
               '?key=fake-1&api_key=fake-2&apikey=fake-3&api-key=fake-4'
               '&apitoken=fake-5&token=fake-6&access_token=fake-7'
               '&auth=fake-8&auth_token=fake-9&format=json')

        self.assertEqual(
            text.redact_url(url),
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
            text.redact_url(url),
            'https://api.example.com/v1'
            '?secret=[REDACTED]&password=[REDACTED]&passwd=[REDACTED]'
            '&pwd=[REDACTED]&sig=[REDACTED]&signature=[REDACTED]'
            '&credential=[REDACTED]&client_secret=[REDACTED]&format=json',
        )

    def test_preserves_blank_query_values_and_clean_urls(self):
        self.assertEqual(
            text.redact_url('https://api.example.com/v1?key=&format=json'),
            'https://api.example.com/v1?key=&format=json',
        )
        clean = 'https://api.example.com/v1?q=hello%20world&page=2'
        self.assertEqual(text.redact_url(clean), clean)

    def test_redacts_path_embedded_key_segments(self):
        self.assertEqual(
            text.redact_url(
                'https://api.example.com/v1/key/fake-path-secret/items'),
            'https://api.example.com/v1/key/[REDACTED]/items',
        )
        self.assertEqual(
            text.redact_url('https://api.example.com/v1/key/fake-path-secret'),
            'https://api.example.com/v1/key/[REDACTED]',
        )
        self.assertEqual(
            text.redact_url(
                'https://api.example.com/v1/key/fake-path-secret?format=json'),
            'https://api.example.com/v1/key/[REDACTED]?format=json',
        )

    def test_redacts_nasa_firms_path_key(self):
        self.assertEqual(
            text.redact_url('https://firms.modaps.eosdis.nasa.gov/api/area/csv/'
                            'fake-firms-key/VIIRS_SNPP_NRT/world/10'),
            'https://firms.modaps.eosdis.nasa.gov/api/area/csv/'
            '[REDACTED]/VIIRS_SNPP_NRT/world/10',
        )

    def test_scrubs_registered_secrets_and_google_api_keys_in_urls(self):
        registry.register_secrets('runtime-url-secret-99')
        fake_google_key = _make_fake_google_key()
        url = (f'https://api.example.com/v1/runtime-url-secret-99/data'
               f'?custom={fake_google_key}&page=1')

        self.assertEqual(
            text.redact_url(url),
            'https://api.example.com/v1/[REDACTED]/data'
            '?custom=[REDACTED]&page=1',
        )

    def test_is_idempotent_and_handles_malformed_or_empty_inputs(self):
        url = 'https://user:pass@api.example.com:8080/v1/key/sec1?key=sec2&q=1'
        once = text.redact_url(url)
        twice = text.redact_url(once)

        self.assertEqual(
            once,
            'https://[REDACTED]@api.example.com:8080/v1/key/[REDACTED]'
            '?key=[REDACTED]&q=1',
        )
        self.assertEqual(twice, once)
        self.assertEqual(text.redact_url(''), '')
        self.assertIsNone(text.redact_url(None))  # type: ignore[arg-type]
        self.assertEqual(
            text.redact_url('http://[invalid/path?key=fake-secret'),
            'http://[invalid/path?key=[REDACTED]',
        )

    def test_redacts_fragments_encoded_names_commas_and_ipv6(self):
        self.assertEqual(
            text.redact_url(
                'https://app.example.com/cb#access_token=frag-secret&state=ok'),
            'https://app.example.com/cb#access_token=[REDACTED]&state=ok',
        )
        self.assertEqual(
            text.redact_url('https://app.example.com/doc#section-2'),
            'https://app.example.com/doc#section-2',
        )
        self.assertEqual(
            text.redact_url(
                'https://api.example.com/v1?%61pi_key=enc-sec&pageToken=abc123'
            ),
            'https://api.example.com/v1?%61pi_key=[REDACTED]&pageToken=abc123',
        )
        self.assertEqual(
            text.redact_url(
                'https://maps.googleapis.com/maps/api/geocode/json'
                '?latlng=40.7,-73.9&api_key_prod=maps-secret&maps-key=mkey'),
            'https://maps.googleapis.com/maps/api/geocode/json'
            '?latlng=40.7,-73.9&api_key_prod=[REDACTED]&maps-key=[REDACTED]',
        )
        self.assertEqual(
            text.redact_url(
                'https://alice:secret@[::ffff:192.0.2.1]:8080/v1?key=k1'),
            'https://[REDACTED]@[::ffff:192.0.2.1]:8080/v1?key=[REDACTED]',
        )

    def test_redacts_firms_without_slash_and_multi_key_paths(self):
        self.assertEqual(
            text.redact_url('https://firms.modaps.eosdis.nasa.gov/api/area/csv/'
                            'fake-firms-key'),
            'https://firms.modaps.eosdis.nasa.gov/api/area/csv/[REDACTED]',
        )
        self.assertEqual(
            text.redact_url('https://api.example.com/v1/key/SEC1/key/SEC2'),
            'https://api.example.com/v1/key/[REDACTED]/key/[REDACTED]',
        )
        self.assertEqual(
            text.redact_url('https://api.example.com/v1/key/sec,1;2)/items'),
            'https://api.example.com/v1/key/[REDACTED]/items',
        )

    def test_redacts_signed_params_fragment_with_question_mark_and_next_token(
            self):
        self.assertEqual(
            text.redact_url(
                'https://storage.googleapis.com/bucket/obj'
                '?X-Goog-Signature=sig-val-1&X-Amz-Signature=sig-val-2'
                '&nextToken=page-cursor-1'),
            'https://storage.googleapis.com/bucket/obj'
            '?X-Goog-Signature=[REDACTED]&X-Amz-Signature=[REDACTED]'
            '&nextToken=page-cursor-1',
        )
        self.assertEqual(
            text.redact_url('https://app.example.com/cb#token=abc?def'),
            'https://app.example.com/cb#token=[REDACTED]',
        )
        self.assertEqual(
            text.redact_url(
                'https://app.example.com/cb#/v1/key/sec1?access_token=tok2'),
            'https://app.example.com/cb#/v1/key/[REDACTED]'
            '?access_token=[REDACTED]',
        )


class RedactTextTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        registry.clear_registered_secrets()

    def tearDown(self):
        registry.clear_registered_secrets()
        super().tearDown()

    def test_handles_non_strings_and_empty_string(self):
        self.assertIsNone(text.redact_text(None))  # type: ignore[arg-type]
        self.assertEqual(text.redact_text(123), 123)  # type: ignore[arg-type]
        self.assertEqual(text.redact_text(''), '')

    def test_redact_text_avoids_quadratic_backtracking_on_large_inputs(self):
        prefix_payload = 'a' * 50_000 + ' https://x.com'
        query_payload = 'https://api.example.com/v1?' + 'A' * 20_000 + '=1'

        start_prefix = time.perf_counter()
        redacted_prefix = text.redact_text(prefix_payload)
        elapsed_prefix = time.perf_counter() - start_prefix

        start_query = time.perf_counter()
        redacted_query = text.redact_text(query_payload)
        elapsed_query = time.perf_counter() - start_query

        self.assertEqual(redacted_prefix, prefix_payload)
        self.assertEqual(redacted_query, query_payload)
        self.assertLess(elapsed_prefix, 1.5)
        self.assertLess(elapsed_query, 1.5)

    def test_scrubs_google_github_and_bearer_token_patterns(self):
        fake_google = _make_fake_google_key()
        fake_ghp = _make_fake_github_token('ghp')
        fake_ghs = _make_fake_github_token('ghs')
        fake_pat = _make_fake_github_pat()
        sample = (
            f'gkey={fake_google} ghp={fake_ghp} ghs={fake_ghs} pat={fake_pat} '
            'hdr="Bearer eyJhbGciOiJIUzI1NiJ9.payload1234567890==" '
            'lower="bearer abcdefghijklmnop" '
            'prose="Bearer of good news"')

        redacted = text.redact_text(sample)

        self.assertEqual(
            redacted,
            'gkey=[REDACTED] ghp=[REDACTED] ghs=[REDACTED] pat=[REDACTED] '
            'hdr="Bearer [REDACTED]" '
            'lower="bearer [REDACTED]" '
            'prose="Bearer of good news"',
        )

    def test_scrubs_google_access_and_pem_private_blocks(self):
        fake_access = _make_fake_google_access()
        short_access = 'ya29' + '.short'
        pkcs8_pem = _make_fake_pem()
        rsa_pem = _make_fake_pem('RSA')
        cert_pem = '-----BEGIN CERTIFICATE-----\nMIIEcert\n-----END CERTIFICATE-----'

        self.assertEqual(
            text.redact_text(
                f'Sent {fake_access}. Short {short_access} stays.'),
            f'Sent [REDACTED]. Short {short_access} stays.',
        )
        self.assertEqual(
            text.redact_text(f'pkcs8:\n{pkcs8_pem}\nrsa:\n{rsa_pem}'),
            'pkcs8:\n[REDACTED]\nrsa:\n[REDACTED]',
        )
        self.assertEqual(text.redact_text(cert_pem), cert_pem)

    def test_scrubs_pem_and_access_patterns_in_linear_time(self):
        pem_hdr = '-----BEGIN ' + 'PRIVATE ' + 'KEY-----'
        pem_ftr = '-----END ' + 'PRIVATE ' + 'KEY-----'
        many_begins = pem_hdr * 2000
        begins_plus_end = pem_hdr * 1000 + pem_ftr
        long_access = 'ya29' + '.' + 'a' * 50_000

        t0 = time.perf_counter()
        self.assertEqual(text.redact_text(many_begins), many_begins)
        elapsed_many = time.perf_counter() - t0

        t1 = time.perf_counter()
        self.assertTrue(
            text.redact_text(begins_plus_end).endswith('[REDACTED]'))
        elapsed_end = time.perf_counter() - t1

        t2 = time.perf_counter()
        self.assertEqual(text.redact_text(long_access), '[REDACTED]')
        elapsed_access = time.perf_counter() - t2

        self.assertLess(elapsed_many, 0.5)
        self.assertLess(elapsed_end, 0.5)
        self.assertLess(elapsed_access, 0.5)

    def test_scrubs_inline_urls_without_corrupting_normal_prose(self):
        sample = ('Failed fetching https://alice:secret@api.example.com:8080/v1'
                  '?apiToken=fake-tok&format=json. '
                  'Also GET /v1/key/fake-path-key/items and '
                  'GET /api/area/csv/fake-firms-key/VIIRS/world/1. '
                  'Prose: What is the key? Check key=value, path/key/value, '
                  'and email admin@example.com.')

        redacted = text.redact_text(sample)

        self.assertEqual(
            redacted,
            'Failed fetching https://[REDACTED]@api.example.com:8080/v1'
            '?apiToken=[REDACTED]&format=json. '
            'Also GET /v1/key/[REDACTED]/items and '
            'GET /api/area/csv/[REDACTED]/VIIRS/world/1. '
            'Prose: What is the key? Check key=value, path/key/value, '
            'and email admin@example.com.',
        )

    def test_scrubs_fragments_commas_and_ipv6_in_text(self):
        self.assertEqual(
            text.redact_text(
                'Redirect https://app.example.com/cb#access_token=frag-sec'
                '&state=ok'),
            'Redirect https://app.example.com/cb#access_token=[REDACTED]'
            '&state=ok',
        )
        self.assertEqual(
            text.redact_text(
                'Maps https://maps.googleapis.com/maps/api/geocode/json'
                '?latlng=40.7,-73.9&api_key_prod=maps-secret, done.'),
            'Maps https://maps.googleapis.com/maps/api/geocode/json'
            '?latlng=40.7,-73.9&api_key_prod=[REDACTED], done.',
        )
        self.assertEqual(
            text.redact_text(
                'IPv6 https://alice:secret@[::ffff:192.0.2.1]:8080/v1?key=k1'),
            'IPv6 https://[REDACTED]@[::ffff:192.0.2.1]:8080/v1?key=[REDACTED]',
        )

    def test_scrubs_firms_without_slash_and_multi_key_paths_in_text(self):
        self.assertEqual(
            text.redact_text('GET /api/area/csv/firms-secret'),
            'GET /api/area/csv/[REDACTED]',
        )
        self.assertEqual(
            text.redact_text(
                'GET /v1/key/SEC1/key/SEC2/ and /v1/key/SEC3?format=json'),
            'GET /v1/key/[REDACTED]/key/[REDACTED]/ and '
            '/v1/key/[REDACTED]?format=json',
        )
        self.assertEqual(
            text.redact_text(
                'Max retries exceeded with url: '
                '/v1/api/list/domain/0000/key/super_secret_123 (Caused by err)'
            ),
            'Max retries exceeded with url: '
            '/v1/api/list/domain/0000/key/[REDACTED] (Caused by err)',
        )
        self.assertEqual(
            text.redact_text('"/v1/key/s1" (/v1/key/s2) /v1/key/s3\nnext'),
            '"/v1/key/[REDACTED]" (/v1/key/[REDACTED]) '
            '/v1/key/[REDACTED]\nnext',
        )
        self.assertEqual(
            text.redact_text('Check path/key/value'),
            'Check path/key/value',
        )

    def test_preserves_csv_json_escapes_repr_and_question_delimited_params(
            self):
        self.assertEqual(
            text.redact_text('https://api.example.com/v1?key=s1,geoId/06,2025'),
            'https://api.example.com/v1?key=[REDACTED],geoId/06,2025',
        )
        self.assertEqual(
            text.redact_text(r'{"url": "https://api.example.com/v1?key=s1\"}"'),
            r'{"url": "https://api.example.com/v1?key=[REDACTED]\"}"',
        )
        self.assertEqual(
            text.redact_text(r"url='https://api.example.com/v1?key=s1\nnext'"),
            r"url='https://api.example.com/v1?key=[REDACTED]\nnext'",
        )
        self.assertEqual(
            text.redact_text('?a=1?key=s1;next=2'),
            '?a=1?key=[REDACTED];next=2',
        )

    def test_avoids_userinfo_and_bearer_false_positives(self):
        self.assertEqual(
            text.redact_text('https://api.example.com,admin@example.com'),
            'https://api.example.com,admin@example.com',
        )
        self.assertEqual(
            text.redact_text('Header: Bearer\n/tmp/output.csv'),
            'Header: Bearer\n/tmp/output.csv',
        )
        self.assertEqual(
            text.redact_text('use_bearer /tmp/very_long_path.csv'),
            'use_bearer /tmp/very_long_path.csv',
        )
        self.assertEqual(
            text.redact_text('cupbearer /tmp/very_long_path.csv'),
            'cupbearer /tmp/very_long_path.csv',
        )
        self.assertEqual(
            text.redact_text('Bearer abcdefgh=ijklmnop1234'),
            'Bearer [REDACTED]',
        )


if __name__ == '__main__':
    unittest.main()
