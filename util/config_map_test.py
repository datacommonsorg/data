# Copyright 2022 Google LLC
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
'''Tests for config.py'''

import copy
import os
import sys
import tempfile
import unittest

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)

from config_map import ConfigMap
from config_map import get_config_map_from_file
from config_map import read_py_dict_from_file

from util import redaction_util


class TestConfigMap(unittest.TestCase):

    _sample_config_json = '''
# Sample ConfigMap with comments and trailing commas
{
    # Simple param
    'param1' : 'string-value',
    'float-param': 1.234,

    'list-param': ['list-element1', 2],

    # Nested dictionary parameter
    'dict-param': {
       'nested-dict': {
           'a': 1,
           'b': 2,
        },
        'nested-int': 0,
    },
}'''

    def test_load_config_file(self):
        '''Test loading of config dictionary from a file.'''
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_filename = os.path.join(tmp_dir, 'sample-config.json')
            with open(config_filename, 'w') as cfg_f:
                cfg_f.write(self._sample_config_json)

            # Load config.
            config = ConfigMap({'a': 1})
            config.load_config_file(config_filename)
            # Verify older params remain
            self.assertEqual(config.get('a'), 1)
            # Verify new params are added
            self.assertEqual(config.get('param1'), 'string-value')

            config.get_configs().pop('a')
            self.assertEqual(
                get_config_map_from_file(config_filename).get_configs(),
                config.get_configs())

    def test_config_map_with_override(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_filename = os.path.join(tmp_dir, 'sample-config.json')
            with open(config_filename, 'w') as cfg_f:
                cfg_f.write(self._sample_config_json)

            # Load config from file with a single param overridden in arg.
            config = ConfigMap({'a': 1},
                               filename=config_filename,
                               config_string='{ "param1": "new-value" }')
            self.assertEqual(config.get('param1'), 'new-value')

    def test_update_config(self):
        cfg = ConfigMap()
        cfg.add_configs({
            'a': 1,
            'a1': 123,
            'b': {
                'c': 2,
                'd': 3,
            },
            'e': [4, 5],
        })
        self.assertEqual(cfg.get('a'), 1)
        self.assertEqual(cfg.get('a1'), 123)

        # Update config with a dictionary
        cfg.update_config({
            'a': 2,
            'b': {
                'c': 'new-str',
                'c1': 'abc'
            },
            'e': [6],
        })
        self.assertEqual(cfg.get('a'), 2)  # updated
        self.assertEqual(cfg.get('a1'), 123)  # original
        self.assertEqual(
            cfg.get('b'),
            {
                'c': 'new-str',  # changed
                'c1': 'abc',  # added
                'd': 3  # original
            })
        self.assertEqual(cfg.get('e'), [4, 5, 6])  # extended

    def test_set_config(self):
        cfg = ConfigMap()
        self.assertEqual(cfg.get('param', 0), 0)
        cfg.set_config('param', 123)
        self.assertEqual(cfg.get('param', 0), 123)

    def test_redacts_secrets_in_representations_and_preserves_live_access(self):
        config_dict = {
            'dc_api_key': 'test-dc-key',
            'maps_api_key': 'test-maps-key',
            'google_api_key': 'test-google-key',
            'custom_search_key': 'test-search-key',
            'stages': [{
                'nasa_firms_api_key': 'test-nested-key'
            }],
            'aggregate_key': 'agg_col',
            'duplicate_svobs_key': 'svobs_col',
            'resolver_normalize_key': 'norm_col',
        }
        expected_redacted = {
            'dc_api_key': redaction_util.REDACTED,
            'maps_api_key': redaction_util.REDACTED,
            'google_api_key': redaction_util.REDACTED,
            'custom_search_key': redaction_util.REDACTED,
            'stages': [{
                'nasa_firms_api_key': redaction_util.REDACTED
            }],
            'aggregate_key': 'agg_col',
            'duplicate_svobs_key': 'svobs_col',
            'resolver_normalize_key': 'norm_col',
        }
        snapshot = copy.deepcopy(config_dict)
        cfg = ConfigMap(config_dict)

        pretty = cfg.get_config_str()

        self.assertEqual(cfg.get_redacted_configs(), expected_redacted)
        self.assertEqual(str(cfg), str(expected_redacted))
        self.assertEqual(repr(cfg), f'ConfigMap({expected_redacted!r})')
        self.assertIn(redaction_util.REDACTED, pretty)
        self.assertIn('agg_col', pretty)
        self.assertNotIn('test-dc-key', pretty)
        self.assertNotIn('test-maps-key', pretty)
        self.assertNotIn('test-google-key', pretty)
        self.assertNotIn('test-search-key', pretty)
        self.assertNotIn('test-nested-key', pretty)

        # Functional access remains unredacted and unmutated.
        self.assertEqual(cfg.get('dc_api_key'), 'test-dc-key')
        self.assertEqual(cfg.get_configs()['dc_api_key'], 'test-dc-key')
        self.assertEqual(cfg.get_configs(), snapshot)

    def test_get_config_str_and_write_config_respect_redact_secrets_flag(self):
        cfg = ConfigMap({
            'dc_api_key': 'test-dc-key',
            'aggregate_key': 'agg_col',
        })

        self.assertNotIn('test-dc-key', cfg.get_config_str())
        self.assertIn('test-dc-key', cfg.get_config_str(redact_secrets=False))

        with tempfile.TemporaryDirectory() as tmp_dir:
            redacted_path = os.path.join(tmp_dir, 'redacted.py')
            raw_path = os.path.join(tmp_dir, 'raw.py')

            cfg.write_config(redacted_path)
            cfg.write_config(raw_path, redact_secrets=False)

            with open(redacted_path) as f:
                redacted_content = f.read()
            with open(raw_path) as f:
                raw_content = f.read()

        self.assertIn(redaction_util.REDACTED, redacted_content)
        self.assertIn('agg_col', redacted_content)
        self.assertNotIn('test-dc-key', redacted_content)
        self.assertIn('test-dc-key', raw_content)

    def test_init_debug_log_redacts_secrets(self):
        config_dict = {
            'dc_api_key': 'test-dc-key',
            'stages': [{
                'nasa_firms_api_key': 'test-nested-key'
            }],
            'aggregate_key': 'agg_col',
        }

        with self.assertLogs('absl', level='DEBUG') as logs:
            cfg = ConfigMap(config_dict)

        self.assertEqual(cfg.get('dc_api_key'), 'test-dc-key')
        self.assertEqual(len(logs.output), 1)
        log_line = logs.output[0]
        self.assertIn('Loaded ConfigMap:', log_line)
        self.assertIn(redaction_util.REDACTED, log_line)
        self.assertIn('agg_col', log_line)
        self.assertNotIn('test-dc-key', log_line)
        self.assertNotIn('test-nested-key', log_line)

    def test_read_py_dict_from_file_debug_log_redacts_secrets(self):
        config_dict = {
            'dc_api_key': 'test-dc-key',
            'stages': [{
                'nasa_firms_api_key': 'test-nested-key'
            }],
            'aggregate_key': 'agg_col',
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = os.path.join(tmp_dir, 'secret_config.py')
            with open(config_path, 'w') as f:
                f.write(repr(config_dict))

            with self.assertLogs('absl', level='DEBUG') as logs:
                loaded = read_py_dict_from_file(config_path)

        self.assertEqual(loaded['dc_api_key'], 'test-dc-key')
        all_logs = '\n'.join(logs.output)
        self.assertNotIn('test-dc-key', all_logs)
        self.assertNotIn('test-nested-key', all_logs)
        self.assertIn(f'Loaded {config_path} into dict', logs.output[-1])
        self.assertIn(redaction_util.REDACTED, logs.output[-1])
        self.assertIn('agg_col', logs.output[-1])
