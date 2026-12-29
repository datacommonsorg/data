# Copyright 2026 Google LLC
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
"""Tests for config_flags.py"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_SCRIPT_DIR))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(_REPO_ROOT)
sys.path.append(os.path.join(_REPO_ROOT, 'util'))

import config_flags
import redaction


class GetValueTypeTest(unittest.TestCase):
    """Tests for get_value_type with boolean defaults."""

    def test_bool_text(self):
        for value in ['True', 'true', ' TRUE ', 'yes', 'on', '1', 1, True]:
            self.assertIs(config_flags.get_value_type(value, False), True,
                          f'value: {value!r}')
        for value in [
                'False', 'false', ' False ', 'no', 'off', '0', '', 0, False
        ]:
            self.assertIs(config_flags.get_value_type(value, True), False,
                          f'value: {value!r}')

    def test_invalid_bool_uses_default(self):
        self.assertIs(config_flags.get_value_type('maybe', True), True)
        self.assertIs(config_flags.get_value_type('maybe', False), False)


class SetConfigValueTest(unittest.TestCase):
    """Tests for set_config_value with boolean settings."""

    def test_bool_flag_not_in_config(self):
        # 'resume' is also in get_default_config(), but an empty config tests
        # the fallback to the default of the flag with the same name.
        config = {}
        config_flags.set_config_value('resume', 'True', config)
        self.assertIs(config['resume'], True)
        config_flags.set_config_value('resume', '0', config)
        self.assertIs(config['resume'], False)

    def test_renamed_and_cli_only_flag_defaults(self):
        config = {}
        config_flags.set_config_value('spell_check_text', 'True', config)
        self.assertIs(config['spell_check_text'], True)
        config_flags.set_config_value('input_xls_sheets', 'Sheet1,Sheet2',
                                      config)
        self.assertEqual(config['input_xls_sheets'], ['Sheet1', 'Sheet2'])
        config_flags.set_config_value('enable_cloud_logging', '1', config)
        self.assertIs(config['enable_cloud_logging'], True)

    def test_unknown_param_keeps_value(self):
        config = {}
        config_flags.set_config_value('my_custom_setting', 'False', config)
        self.assertEqual(config['my_custom_setting'], 'False')


class InitConfigTest(unittest.TestCase):
    """Tests for loading boolean settings from a CSV config file."""

    def setUp(self):
        self._tmp_dir = tempfile.mkdtemp()
        self.addCleanup(redaction.clear_registered_secrets)

    def tearDown(self):
        shutil.rmtree(self._tmp_dir)

    def test_csv_config_bool_values(self):
        config_file = os.path.join(self._tmp_dir, 'config.csv')
        with open(config_file, 'w') as f:
            f.write('parameter,value\n'
                    'match_substring_word_boundary,False\n'
                    'reconcile_nodes,0\n'
                    'drop_statvars_with_dup_svobs,false\n'
                    'resume,1\n')
        config = config_flags.init_config(config_file)
        self.assertIs(config.get('match_substring_word_boundary'), False)
        self.assertIs(config.get('reconcile_nodes'), False)
        self.assertIs(config.get('drop_statvars_with_dup_svobs'), False)
        self.assertIs(config.get('resume'), True)

    def test_bool_defaults(self):
        config = config_flags.init_config({})
        for param in [
                'match_substring_word_boundary', 'reconcile_nodes',
                'drop_statvars_with_dup_svobs', 'check_url',
                'ignore_non_alphanum', 'maps_api_text_search',
                'resolver_normalize_key', 'use_place_names', 'recon_lookup_api',
                'llm_response_drop_extra_output'
        ]:
            self.assertIs(config.get(param), True, param)
        for param in ['resume', 'output_nodes_with_additions']:
            self.assertIs(config.get(param), False, param)

    def test_csv_config_turns_off_defaults(self):
        config_file = os.path.join(self._tmp_dir, 'config.csv')
        with open(config_file, 'w') as f:
            f.write('parameter,value\n'
                    'check_url,0\n'
                    'use_place_names,False\n'
                    'output_nodes_with_additions,yes\n')
        config = config_flags.init_config(config_file)
        self.assertIs(config.get('check_url'), False)
        self.assertIs(config.get('use_place_names'), False)
        self.assertIs(config.get('output_nodes_with_additions'), True)

    def test_csv_config_recon_property_list(self):
        config_file = os.path.join(self._tmp_dir, 'config.csv')
        with open(config_file, 'w') as f:
            f.write('parameter,value\n'
                    'recon_property,"variableMeasured,unit"\n'
                    'recon_keep_legacy_svobs,False\n')
        config = config_flags.init_config(config_file)
        self.assertEqual(config.get('recon_property'),
                         ['variableMeasured', 'unit'])
        self.assertIs(config.get('recon_keep_legacy_svobs'), False)


_SUBPROCESS_INIT_CONFIG = """
import json
import sys
from absl import flags
import config_flags

config_flags.define_config_flags()
flags.FLAGS(sys.argv)
config = config_flags.init_config_from_flags(flags.FLAGS.config_file)
print(json.dumps({
    'reconcile_nodes': config.get('reconcile_nodes'),
    'recon_lookup_api': config.get('recon_lookup_api'),
    'resolve_places': config.get('resolve_places'),
    'check_url': config.get('check_url'),
    'output_only_new_statvars': config.get('output_only_new_statvars'),
    'generate_schema_mcf': config.get('generate_schema_mcf'),
}))
"""


class LookupFlagsTest(unittest.TestCase):
    """Tests for settings for lookups that are also command line flags."""

    def setUp(self):
        self._tmp_dir = tempfile.mkdtemp()
        self.addCleanup(redaction.clear_registered_secrets)

    def tearDown(self):
        shutil.rmtree(self._tmp_dir)

    def _run_with_cli_flags(self, cli_args: list[str]) -> dict:
        env = os.environ.copy()
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        pythonpath = env.get('PYTHONPATH', '')
        env['PYTHONPATH'] = (f'{_SCRIPT_DIR}{os.pathsep}{pythonpath}'
                             if pythonpath else _SCRIPT_DIR)
        result = subprocess.run(
            [sys.executable, '-c', _SUBPROCESS_INIT_CONFIG, *cli_args],
            cwd=_SCRIPT_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            msg=f'stdout={result.stdout}\nstderr={result.stderr}',
        )
        return json.loads(result.stdout)

    def test_flag_defaults(self):
        config = config_flags.init_config({})
        self.assertIs(config.get('reconcile_nodes'), True)
        self.assertIs(config.get('recon_lookup_api'), True)
        self.assertIs(config.get('resolve_places'), False)
        self.assertIs(config.get('check_url'), True)
        self.assertIs(config.get('output_only_new_statvars'), True)
        self.assertIs(config.get('generate_schema_mcf'), True)

    def test_flags_set_config(self):
        config = self._run_with_cli_flags([
            '--noreconcile_nodes',
            '--norecon_lookup_api',
            '--resolve_places',
            '--nocheck_url',
            '--nooutput_only_new_statvars',
            '--nogenerate_schema_mcf',
        ])
        self.assertIs(config['reconcile_nodes'], False)
        self.assertIs(config['recon_lookup_api'], False)
        self.assertIs(config['resolve_places'], True)
        self.assertIs(config['check_url'], False)
        self.assertIs(config['output_only_new_statvars'], False)
        self.assertIs(config['generate_schema_mcf'], False)

    def test_config_file_overrides_flags(self):
        config_file = os.path.join(self._tmp_dir, 'config.csv')
        with open(config_file, 'w') as f:
            f.write('parameter,value\n'
                    'reconcile_nodes,1\n'
                    'resolve_places,False\n')
        config = self._run_with_cli_flags([
            '--noreconcile_nodes',
            '--resolve_places',
            f'--config_file={config_file}',
        ])
        self.assertIs(config['reconcile_nodes'], True)
        self.assertIs(config['resolve_places'], False)


class SecretRedactionTest(unittest.TestCase):
    """Tests for secret redaction and runtime registration in config_flags."""

    def setUp(self):
        super().setUp()
        redaction.clear_registered_secrets()
        self.addCleanup(redaction.clear_registered_secrets)

    def test_parse_dict_error_log_redacts_dict_and_url_secrets(self):
        bad_dict = (
            "{'dc_api_key': 'test-dc-secret', "
            "'url': fn('https://api.example.com/v1?key=test-url-secret')}")

        with self.assertLogs('absl', level='ERROR') as logs:
            parsed = config_flags._parse_dict(bad_dict)

        self.assertEqual(parsed, {})
        self.assertEqual(len(logs.output), 1)
        self.assertIn('Unable to parse dict', logs.output[0])
        self.assertIn(redaction.REDACTED, logs.output[0])
        self.assertNotIn('test-dc-secret', logs.output[0])
        self.assertNotIn('test-url-secret', logs.output[0])

    def test_get_value_type_dict_string_log_redacts_secrets(self):
        raw_value = "{'dc_api_key': 'test-dc-secret', 'output_dir': 'out'}"

        with self.assertLogs('absl', level='INFO') as logs:
            converted = config_flags.get_value_type(raw_value, {})

        self.assertEqual(
            converted,
            {
                'dc_api_key': 'test-dc-secret',
                'output_dir': 'out',
            },
        )
        self.assertEqual(len(logs.output), 1)
        self.assertIn(redaction.REDACTED, logs.output[0])
        self.assertIn('output_dir', logs.output[0])
        self.assertNotIn('test-dc-secret', logs.output[0])

    def test_get_value_type_kv_string_log_redacts_secrets(self):
        raw_value = ('dc_api_key=test-kv-secret,'
                     'endpoint=https://api.example.com/v1?key=test-url-secret')

        with self.assertLogs('absl', level='INFO') as logs:
            converted = config_flags.get_value_type(raw_value, {})

        self.assertEqual(
            converted,
            {
                'dc_api_key': 'test-kv-secret',
                'endpoint': 'https://api.example.com/v1?key=test-url-secret',
            },
        )
        self.assertEqual(len(logs.output), 1)
        self.assertIn(redaction.REDACTED, logs.output[0])
        self.assertNotIn('test-kv-secret', logs.output[0])
        self.assertNotIn('test-url-secret', logs.output[0])

    def test_init_config_registers_all_sensitive_keys(self):
        config = config_flags.init_config({
            'dc_api_key': 'test-dc-secret-1234',
            'maps_api_key': 'test-maps-secret-5678',
            'google_api_key': 'test-google-secret-9012',
            'custom_search_key': 'test-search-secret-3456',
            'output_dir': 'non-secret-output-dir',
        })

        self.assertEqual(config.get('dc_api_key'), 'test-dc-secret-1234')
        self.assertEqual(config.get('custom_search_key'),
                         'test-search-secret-3456')
        scrubbed = redaction.redact_text('dc=test-dc-secret-1234 '
                                         'maps=test-maps-secret-5678 '
                                         'google=test-google-secret-9012 '
                                         'search=test-search-secret-3456 '
                                         'dir=non-secret-output-dir')
        self.assertEqual(
            scrubbed,
            'dc=[REDACTED] maps=[REDACTED] google=[REDACTED] '
            'search=[REDACTED] dir=non-secret-output-dir',
        )


if __name__ == '__main__':
    unittest.main()
