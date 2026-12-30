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
"""Unit tests for stat_var_processor.py."""

import itertools
import logging as std_logging
import os
import sys
import tempfile
import unittest
from unittest import mock

from absl import app
from absl import logging
import pandas as pd

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(
    os.path.join(os.path.dirname(os.path.dirname(_SCRIPT_DIR)), 'util'))

from counters import Counters
from mcf_diff import diff_mcf_files
import redaction
import stat_var_processor
from stat_var_processor import StatVarDataProcessor
from stat_var_processor import StatVarsMap
from stat_var_processor import process


def _collect_logger_handlers(obj):
    return list(obj.handlers) if isinstance(obj, std_logging.Logger) else []


def _snapshot_handler_filters(handler: std_logging.Handler):
    return (handler, list(handler.filters))


def _restore_handler_filters(entry):
    handler, saved_filters = entry
    handler.filters[:] = saved_filters


class TestStatVarProcessor(unittest.TestCase):

    def setUp(self):
        self.maxDiff = None
        self.data_processor_class = StatVarDataProcessor
        self.test_files = [
            os.path.join(_SCRIPT_DIR, 'test_data', 'sample'),
            os.path.join(_SCRIPT_DIR, 'test_data', 'sample_schemaless'),
            os.path.join(_SCRIPT_DIR, 'test_data', 'india_census_sample'),
            os.path.join(_SCRIPT_DIR, 'test_data',
                         'us_census_EC1200A1-2022-09-15'),
            os.path.join(_SCRIPT_DIR, 'test_data', 'us_census_B01001'),
        ]
        self.pv_maps = []
        logging.info(
            f'Setting test files: {self.test_files}, pv_maps: {self.pv_maps}')

    def compare_mcf_files(self, file_pairs: dict):
        """Compare files with MCF nodes allowing reordering of nodes and properties."""
        for actual_file, expected_file in file_pairs.items():
            counters = Counters()
            diff = diff_mcf_files(actual_file, expected_file,
                                  {'show_diff_nodes_only': True}, counters)
            self.assertEqual(
                diff,
                '',
                'Found diffs in MCF nodes:' +
                f'"{actual_file}" vs "{expected_file}":' +
                f'{diff}\nCounters: {counters.get_counters_string()}',
            )

    def compare_csv_files(self, file_pairs: dict):
        """Compare CSV files with statvar obsevration data."""
        for actual_file, expected_file in file_pairs.items():
            # Sort files by columns.
            df_expected = pd.read_csv(expected_file)
            df_actual = pd.read_csv(actual_file)
            self.assertEqual(
                df_expected.columns.to_list(),
                df_actual.columns.to_list(),
                'Found different columns in CSV files:' +
                f'expected:{expected_file}:{df_expected.columns.to_list()}, ' +
                f'actual:{actual_file}:{df_actual.columns.to_list()}, ',
            )
            df_expected = df_expected.sort_values(
                by=df_expected.columns.to_list(), ignore_index=True)
            df_actual = df_actual.sort_values(by=df_expected.columns.to_list(),
                                              ignore_index=True)
            self.assertTrue(
                df_expected.equals(df_actual),
                'Found diffs in CSV rows:' +
                f'"{actual_file}" vs "{expected_file}":',
            )

    def compare_files(self, file_pairs: dict):
        """Raise a test failure if actual and expected files differ."""
        for actual_file, expected_file in file_pairs.items():
            logging.debug(f'Comparing files: {actual_file}, {expected_file}...')
            if actual_file.endswith('mcf'):
                self.compare_mcf_files({actual_file: expected_file})
            elif actual_file.endswith('csv'):
                self.compare_csv_files({actual_file: expected_file})
            else:
                with open(actual_file, 'r') as actual_f:
                    actual_str = actual_f.read()
                with open(expected_file, 'r') as expected_f:
                    expected_str = expected_f.read()
                self.assertEqual(
                    actual_str,
                    expected_str,
                    f'Mismatched actual:{actual_file} expected:{expected_file}',
                )

    def process_file(self, file_prefix: str):
        test_name = os.path.basename(file_prefix)
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_dir = '/tmp/unittest'
            test_output = os.path.join(tmp_dir, f'{test_name}_output')
            test_config = os.path.join(_SCRIPT_DIR, f'{file_prefix}_config.py')
            test_pv_maps = [
                os.path.join(_SCRIPT_DIR, f'{file_prefix}_pv_map.py')
            ]
            test_pv_maps.extend(self.pv_maps)
            test_input = os.path.join(_SCRIPT_DIR, f'{file_prefix}_input.csv')

            self.assertTrue(
                process(
                    data_processor_class=self.data_processor_class,
                    input_data=[test_input],
                    output_path=test_output,
                    config=test_config,
                    pv_map_files=test_pv_maps,
                ),
                f'Errors in processing {test_input}',
            )
            expected_test_output = os.path.join(_SCRIPT_DIR,
                                                f'{file_prefix}_output')
            output_files = {}
            for output_file in ['.csv', '.tmcf', '_stat_vars.mcf']:
                output_files[test_output +
                             output_file] = (expected_test_output + output_file)
            self.compare_files(output_files)
            # for file in output_files.keys():
            #    os.remove(file)

    # Test processing of sample files.
    def test_process(self):
        logging.info(f'Testing inputs: {self.test_files}')
        for test_file in self.test_files:
            logging.info(f'Testing file {test_file}...')
            self.process_file(test_file)

    def test_input_delimiter_tab(self):
        """Tests tab-separated input with 'tab', '\\t', and literal tab."""
        for delimiter in ['tab', '\\t', '\t']:
            with self.subTest(delimiter=delimiter):
                with tempfile.TemporaryDirectory() as tmp_dir:
                    input_file = os.path.join(tmp_dir, 'input.tsv')
                    with open(input_file, 'w') as f:
                        f.write('Place\tYear\tPopulation\n'
                                'country/USA\t2020\t100\n'
                                'country/CAN\t2021\t200\n')
                    pvmap_file = os.path.join(tmp_dir, 'pvmap.csv')
                    with open(pvmap_file, 'w') as f:
                        f.write(
                            'key,property,value,property2,value2,property3,value3\n'
                            'Place,observationAbout,{Data},,,,\n'
                            'Year,observationDate,{Number},,,,\n'
                            'Population,populationType,Person,'
                            'measuredProperty,count,value,{Number}\n')
                    config_file = os.path.join(tmp_dir, 'config.csv')
                    with open(config_file, 'w') as f:
                        f.write('parameter,value\n'
                                'header_rows,1\n'
                                'reconcile_nodes,0\n'
                                'output_only_new_statvars,0\n'
                                f'input_delimiter,{delimiter}\n')
                    output_prefix = os.path.join(tmp_dir, 'output')
                    self.assertTrue(
                        process(
                            data_processor_class=self.data_processor_class,
                            input_data=[input_file],
                            output_path=output_prefix,
                            config=config_file,
                            pv_map_files=[pvmap_file],
                        ))
                    df = pd.read_csv(f'{output_prefix}.csv')
                    df = df.sort_values(by='observationDate', ignore_index=True)
                    self.assertEqual(df['observationAbout'].tolist(),
                                     ['country/USA', 'country/CAN'])
                    self.assertEqual(df['observationDate'].tolist(),
                                     [2020, 2021])
                    self.assertEqual(df['value'].tolist(), [100, 200])

    def test_write_statvars_mcf_redacts_cli_secrets_in_header(self):
        sv_map = StatVarsMap(
            config_dict={
                'output_only_new_statvars': False,
                'schemaless': False,
                'generate_statvar_name': False,
                'check_url': False,
                'spell_check': False,
            })
        sample_nodes = {
            'dcid:Count_Person': {
                'Node': 'dcid:Count_Person',
                'typeOf': 'dcs:StatisticalVariable',
                'populationType': 'dcs:Person',
                'measuredProperty': 'dcs:count',
            }
        }
        fake_argv = [
            'stat_var_processor.py',
            '--dc_api_key=test-dc-key',
            '--google_genai_key',
            'test-genai-key',
            '--input_data=input.csv',
        ]

        with tempfile.TemporaryDirectory() as tmp_dir:
            mcf_path = os.path.join(tmp_dir, 'out.mcf')
            with mock.patch.object(sys, 'argv', fake_argv):
                sv_map.write_statvars_mcf(mcf_path, stat_var_nodes=sample_nodes)
            with open(mcf_path) as f:
                content = f.read()

        self.assertIn('# Auto generated using command:', content)
        self.assertIn(f'--dc_api_key={redaction.REDACTED}', content)
        self.assertIn(f'--google_genai_key {redaction.REDACTED}', content)
        self.assertIn('--input_data=input.csv', content)
        self.assertNotIn('test-dc-key', content)
        self.assertNotIn('test-genai-key', content)

    def test_processor_debug_config_logs_redact_secrets(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            pvmap_path = os.path.join(tmp_dir, 'pvmap.csv')
            with open(pvmap_path, 'w') as f:
                f.write('key,property,value\n'
                        'Place,observationAbout,{Data}\n')
            config_dict = {
                'dc_api_key': 'test-dc-key',
                'maps_api_key': 'test-maps-key',
                'google_api_key': 'test-google-key',
                'custom_search_key': 'test-search-key',
                'pv_map': [pvmap_path],
                'reconcile_nodes': False,
                'log_every_n': 1,
            }
            prev_verbosity = logging.get_verbosity()
            self.addCleanup(logging.set_verbosity, prev_verbosity)
            logging.set_verbosity(logging.DEBUG)
            with self.assertLogs('absl', level='DEBUG') as logs:
                StatVarDataProcessor(config_dict=config_dict)

        all_logs = '\n'.join(logs.output)
        self.assertIn('Updated configs:', all_logs)
        self.assertIn('Creating PropertyValueMapper with', all_logs)
        self.assertIn(redaction.REDACTED, all_logs)
        self.assertNotIn('test-dc-key', all_logs)
        self.assertNotIn('test-maps-key', all_logs)
        self.assertNotIn('test-google-key', all_logs)
        self.assertNotIn('test-search-key', all_logs)

    def test_process_info_config_log_redacts_all_sensitive_keys(self):
        self._reset_and_restore_logging_filters()
        with tempfile.TemporaryDirectory() as tmp_dir:
            input_file = os.path.join(tmp_dir, 'input.csv')
            with open(input_file, 'w') as f:
                f.write('Place,Year,Population\n'
                        'country/USA,2020,100\n')
            pvmap_file = os.path.join(tmp_dir, 'pvmap.csv')
            with open(pvmap_file, 'w') as f:
                f.write('key,property,value,property2,value2,property3,value3\n'
                        'Place,observationAbout,{Data},,,,\n'
                        'Year,observationDate,{Number},,,,\n'
                        'Population,populationType,Person,'
                        'measuredProperty,count,value,{Number}\n')
            output_prefix = os.path.join(tmp_dir, 'output')
            config_dict = {
                'dc_api_key': 'test-dc-key-1234',
                'maps_api_key': 'test-maps-key-5678',
                'google_api_key': 'test-google-key-9012',
                'google_genai_key': 'dc-k1',
                'custom_search_key': 'test-search-key-3456',
                'header_rows': 1,
                'reconcile_nodes': False,
                'output_only_new_statvars': False,
                'generate_schema_mcf': False,
                'check_url': False,
                'spell_check': False,
            }
            with self.assertLogs('absl', level='INFO') as logs:
                process(
                    data_processor_class=self.data_processor_class,
                    input_data=[input_file],
                    output_path=output_prefix,
                    config=config_dict,
                    pv_map_files=[pvmap_file],
                )

        all_logs = '\n'.join(logs.output)
        self.assertIn('using config:', all_logs)
        self.assertIn(redaction.REDACTED, all_logs)
        self.assertNotIn('test-dc-key-1234', all_logs)
        self.assertNotIn('test-maps-key-5678', all_logs)
        self.assertNotIn('test-google-key-9012', all_logs)
        self.assertNotIn('dc-k1', all_logs)
        self.assertNotIn('test-search-key-3456', all_logs)

    def _reset_and_restore_logging_filters(self):
        root_logger = std_logging.getLogger()
        absl_logger = std_logging.getLogger('absl')
        absl_handler = logging.get_absl_handler()
        last_resort = std_logging.lastResort

        orig_root_filters = list(root_logger.filters)
        orig_absl_filters = list(absl_logger.filters)
        all_handlers = (list(root_logger.handlers) + list(
            itertools.chain.from_iterable(
                map(_collect_logger_handlers,
                    std_logging.Logger.manager.loggerDict.values()))))
        orig_handler_filters = list(map(_snapshot_handler_filters,
                                        all_handlers))
        orig_absl_handler_filters = (list(absl_handler.filters)
                                     if absl_handler is not None else None)
        orig_last_resort_filters = (list(last_resort.filters)
                                    if last_resort is not None else None)

        def _restore():
            root_logger.filters[:] = orig_root_filters
            absl_logger.filters[:] = orig_absl_filters
            list(map(_restore_handler_filters, orig_handler_filters))
            if absl_handler is not None and orig_absl_handler_filters is not None:
                absl_handler.filters[:] = orig_absl_handler_filters
            if last_resort is not None and orig_last_resort_filters is not None:
                last_resort.filters[:] = orig_last_resort_filters

        self.addCleanup(_restore)
        self.addCleanup(redaction.clear_registered_secrets)
        redaction.clear_registered_secrets()
        root_logger.filters.clear()
        absl_logger.filters.clear()
        return root_logger

    def test_main_installs_redacting_filter_without_cloud_logging(self):
        root_logger = self._reset_and_restore_logging_filters()
        orig_root_handlers = list(root_logger.handlers)
        fake_flags = mock.MagicMock(
            enable_cloud_logging=False,
            http_port=0,
            http_server_threads=10,
            http_config='',
            http_server_timeout=86400 * 365,
            input_data=[],
            output_path='',
            config_file='',
            pv_map=[],
            parallelism=0,
        )
        fake_flags.get_flags_for_module.return_value = []

        with mock.patch.object(
                stat_var_processor,
                '_FLAGS',
                fake_flags,
        ), mock.patch.object(
                stat_var_processor.log_util,
                'running_on_cloud',
                return_value=False,
        ), mock.patch.object(
                stat_var_processor.process_http_server,
                'run_http_server',
        ), mock.patch.object(
                stat_var_processor.config_flags,
                'init_config_from_flags',
        ), mock.patch.object(stat_var_processor, 'process'):
            stat_var_processor.main(['stat_var_processor.py'])

        self.assertEqual(list(root_logger.handlers), orig_root_handlers)
        with self.assertLogs('absl', level='INFO') as logs:
            logging.info(
                'Fetching https://api.example.com/v1?key=test-main-key')

        self.assertEqual(len(logs.output), 1)
        self.assertIn(redaction.REDACTED, logs.output[0])
        self.assertNotIn('test-main-key', logs.output[0])

    def test_process_installs_redacting_filter_for_programmatic_calls(self):
        self._reset_and_restore_logging_filters()

        with mock.patch.object(
                stat_var_processor,
                'prepare_input_data',
                return_value=[],
        ), mock.patch.object(
                stat_var_processor.file_util,
                'file_get_matching',
                return_value=[],
        ), mock.patch.object(stat_var_processor, 'StatVarDataProcessor'):
            process(
                data_processor_class=None,
                input_data=[],
                output_path='',
                config={'dc_api_key': 'test-proc-secret-1234'},
                pv_map_files=[],
            )

        with self.assertLogs('absl', level='INFO') as logs:
            logging.info('Leaked value: test-proc-secret-1234')

        self.assertEqual(len(logs.output), 1)
        self.assertIn(redaction.REDACTED, logs.output[0])
        self.assertNotIn('test-proc-secret-1234', logs.output[0])

    def test_resolved_template_replaces_unresolved_row_pv(self):
        # Use a >50-char resolved name so a duplicated value exceeds the
        # 100-char deduplication cutoff in normalize_value().
        long_suffix = (
            'Population Count Across Regional Administrative Subdivisions')
        cases = [
            ('template_before_var', 'Metric,Label,Place,Year,Value\n',
             'POP,Total,country/USA,2022,100\n'),
            ('var_before_template', 'Label,Metric,Place,Year,Value\n',
             'Total,POP,country/USA,2022,100\n'),
        ]
        for case_name, header, data_row in cases:
            with self.subTest(
                    case=case_name), tempfile.TemporaryDirectory() as tmpdir:
                input_csv = os.path.join(tmpdir, 'input.csv')
                pvmap_csv = os.path.join(tmpdir, 'pvmap.csv')
                output_prefix = os.path.join(tmpdir, 'output')

                with open(input_csv, 'w', encoding='utf-8') as f:
                    f.write(header)
                    f.write(data_row)

                with open(pvmap_csv, 'w', encoding='utf-8') as f:
                    f.write('key,property,value,p2,v2,p3,v3\n')
                    f.write(f'POP,populationType,Person,measuredProperty,count,'
                            f'name,"{{Label}} {long_suffix}"\n')
                    f.write('Label,Label,{Data}\n')
                    f.write('Place,observationAbout,{Data}\n')
                    f.write('Year,observationDate,{Data}\n')
                    f.write('Value,value,{Number}\n')

                process(
                    data_processor_class=None,
                    input_data=[input_csv],
                    output_path=output_prefix,
                    config={
                        'header_rows': 1,
                        'multi_value_properties': ['name'],
                        'reconcile_nodes': False,
                        'recon_lookup_api': False,
                        'resolve_places': False,
                        'place_resolver_local_only': True,
                        'schemaless_statvar_comment_undefined_pvs': False,
                        'pv_map_drop_undefined_nodes': False,
                        'output_only_new_statvars': False,
                        'generate_schema_mcf': False,
                        'check_url': False,
                        'parallelism': 0,
                    },
                    pv_map_files=[pvmap_csv],
                )

                statvars = {
                    k: v for k, v in stat_var_processor.load_mcf_nodes(
                        f'{output_prefix}_stat_vars.mcf',
                        normalize=False).items() if k
                }
                self.assertEqual(len(statvars), 1)
                sv = next(iter(statvars.values()))
                self.assertEqual(sv.get('name'), f'"Total {long_suffix}"')


if __name__ == '__main__':
    app.run()
    unittest.main()
