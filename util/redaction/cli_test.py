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
"""Unit tests for util.redaction.cli."""

import os
import pathlib
import sys
import unittest

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util.redaction import cli
from util.redaction import registry
from util.redaction import text


class RedactCliArgsTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        registry.clear_registered_secrets()

    def tearDown(self):
        registry.clear_registered_secrets()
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

        redacted = cli.redact_cli_args(args)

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

        redacted = cli.redact_cli_args(args)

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
        registry.register_secrets('cli-registered-secret-42')
        args = (
            'curl',
            'https://user:pass@api.example.com/v1?key=fake-key&q=ok',
            'cli-registered-secret-42',
        )

        redacted = cli.redact_cli_args(args)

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

        redacted = cli.redact_cli_args(args)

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

        redacted = cli.redact_cli_args(args)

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

        redacted = cli.redact_cli_args(args)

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
            cli.redact_config_string(
                "{'dc_api_key': 'secret', 'mode': 'fast', broken()}"),
            "{'dc_api_key': '[REDACTED]', 'mode': 'fast', broken()}",
        )
        self.assertEqual(
            cli.redact_config_string('{"dc_api_key": "secret", broken}'),
            '{"dc_api_key": "[REDACTED]", broken}',
        )
        self.assertEqual(
            cli.redact_config_string('dc_api_key=secret,mode=fast'),
            'dc_api_key=[REDACTED],mode=fast',
        )
        self.assertEqual(
            cli.redact_config_string("dc_api_key='my secret',mode=fast"),
            "dc_api_key='[REDACTED]',mode=fast",
        )
        self.assertEqual(
            cli.redact_config_string('{"api_key": "json-secret", "count": 2}'),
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

        cli.register_secrets_from_cli_args(args)

        self.assertEqual(
            text.redact_text('1=cli-env-secret-111 2=cli-eq-secret-222 '
                             '3=-cli-dash-secret-333 4=cli-dict-secret-444 '
                             '5=cli-list-secret-555 6=cli-kv-secret-666 '
                             'ok=input.csv mode=fast'),
            '1=[REDACTED] 2=[REDACTED] 3=[REDACTED] 4=[REDACTED] '
            '5=[REDACTED] 6=[REDACTED] ok=input.csv mode=fast',
        )


if __name__ == '__main__':
    unittest.main()
