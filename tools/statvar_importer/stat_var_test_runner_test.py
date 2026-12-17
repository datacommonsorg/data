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
"""Unit tests for stat_var_test_runner.py."""

import ast
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(
    os.path.join(os.path.dirname(os.path.dirname(_SCRIPT_DIR)), 'util'))

import stat_var_test_runner

from util import redaction_util


class StatVarTestRunnerTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self._temp_dir = tempfile.TemporaryDirectory()
        self._test_dir = self._temp_dir.name

    def tearDown(self):
        self._temp_dir.cleanup()
        super().tearDown()

    def _write_file(self, rel_path: str, content: str) -> str:
        full_path = os.path.join(self._test_dir, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, 'w') as f:
            f.write(content)
        return full_path

    def test_init_with_in_memory_dict_and_list(self):
        cfg = {'test_name': 'single_test'}
        runner_dict = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config=cfg)
        self.assertEqual(runner_dict.get_config(), [cfg])
        self.assertEqual(runner_dict.get_local_dir(), os.getcwd())

        runner_list = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config=[cfg])
        self.assertEqual(runner_list.get_config(), [cfg])

        runner_load = stat_var_test_runner.StatVarProcessorTestRunner()
        runner_load.load_config(cfg)
        self.assertEqual(runner_load.get_config(), [cfg])

    def test_keep_temp_dir_retains_directory(self):
        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            keep_temp_dir=True)
        temp_path = runner._temp_dir_name
        self.assertTrue(os.path.isdir(temp_path))
        del runner
        try:
            self.assertTrue(os.path.isdir(temp_path))
        finally:
            if os.path.isdir(temp_path):
                shutil.rmtree(temp_path)

    def test_diff_files_detects_added_deleted_modified_and_matched(self):
        expected = self._write_file(
            'expected.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2000,100\n',
        )
        actual_same = self._write_file(
            'actual_same.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2000,100\n',
        )
        actual_added = self._write_file(
            'actual_added.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2000,100\n'
            'country/ARE,Count_Person,2001,200\n',
        )
        actual_modified = self._write_file(
            'actual_modified.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2000,999\n',
        )
        actual_deleted = self._write_file(
            'actual_deleted.csv',
            'observationAbout,variableMeasured,observationDate,value\n',
        )

        diff_cfg = {'fingerprint_dcid': 1}
        res_same = stat_var_test_runner.diff_files([actual_same], [expected],
                                                   diff_cfg)
        self.assertEqual(res_same['diff_status'], 'MATCHED')
        self.assertEqual(res_same['added'], 0)
        self.assertEqual(res_same['missing'], 0)
        self.assertEqual(res_same['modified'], 0)

        res_added = stat_var_test_runner.diff_files([actual_added], [expected],
                                                    diff_cfg)
        self.assertEqual(res_added['diff_status'], 'ADDED')
        self.assertEqual(res_added['added'], 1)

        res_mod = stat_var_test_runner.diff_files([actual_modified], [expected],
                                                  diff_cfg)
        self.assertEqual(res_mod['diff_status'], 'MODIFIED')
        self.assertEqual(res_mod['modified'], 1)

        res_del = stat_var_test_runner.diff_files([actual_deleted], [expected],
                                                  diff_cfg)
        self.assertEqual(res_del['diff_status'], 'DELETED')
        self.assertEqual(res_del['missing'], 1)

        actual_added_and_deleted = self._write_file(
            'actual_added_and_deleted.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2005,500\n',
        )
        res_combo = stat_var_test_runner.diff_files([actual_added_and_deleted],
                                                    [expected], diff_cfg)
        self.assertEqual(res_combo['diff_status'], 'ADDED|DELETED')
        self.assertEqual(res_combo['added'], 1)
        self.assertEqual(res_combo['missing'], 1)

    def test_verify_outputs_missing_files_fail_and_use_output_name(self):
        expected = self._write_file(
            'expected.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2000,100\n',
        )
        runner = stat_var_test_runner.StatVarProcessorTestRunner()
        out_dir = os.path.join(self._test_dir, 'out')
        os.makedirs(out_dir, exist_ok=True)

        status_missing_expected = runner.verify_outputs(
            [{
                'output_name':
                    'missing_exp',
                'output_file':
                    'out.csv',
                'expected_output_file':
                    os.path.join(self._test_dir, 'does_not_exist.csv'),
            }],
            {},
            out_dir,
            self._test_dir,
        )
        self.assertEqual(status_missing_expected['status'], 'FAIL')
        self.assertIn('missing_exp', status_missing_expected)
        self.assertEqual(status_missing_expected['missing_exp']['diff_status'],
                         'MISSING_EXPECTED')

        status_missing_actual = runner.verify_outputs(
            [{
                'output_name': 'missing_act',
                'output_file': 'no_such_output.csv',
                'expected_output_file': expected,
            }],
            {},
            out_dir,
            self._test_dir,
        )
        self.assertEqual(status_missing_actual['status'], 'FAIL')
        self.assertIn('missing_act', status_missing_actual)
        self.assertEqual(status_missing_actual['missing_act']['diff_status'],
                         'MISSING_ACTUAL')

    def test_run_statvar_processor_uses_temp_dir_and_no_quotes(self):
        self._write_file('metadata.csv', 'parameter,value\nheader_rows,1\n')
        self._write_file('test_data/input.csv', 'col1,col2\na,1\n')
        self._write_file('places.csv', 'name,dcid\nUSA,country/USA\n')
        config_path = self._write_file(
            'test_config.json',
            json.dumps([{
                'test_name': 'sample import/v1.0',
                'statvar_processor_args': {
                    'config_file': 'metadata.csv',
                    'input_data': 'test_data/input.csv',
                    'places_resolved_csv': 'places.csv',
                    'output_path': 'output/sample_output',
                },
            }]),
        )
        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config_file=config_path)

        captured = {}

        def fake_run_script(**kwargs):
            captured.update(kwargs)
            return {'returncode': 0}

        with mock.patch.object(stat_var_test_runner,
                               'run_script',
                               side_effect=fake_run_script):
            status = runner.run_statvar_processor(runner.get_config()[0])

        args = captured['args']
        output_path_args = [a for a in args if a.startswith('--output_path=')]
        counters_args = [a for a in args if a.startswith('--output_counters=')]
        input_args = [a for a in args if a.startswith('--input_data=')]
        places_args = [
            a for a in args if a.startswith('--places_resolved_csv=')
        ]
        self.assertEqual(len(output_path_args), 1)
        self.assertEqual(len(counters_args), 1)
        self.assertNotIn('"', output_path_args[0])
        self.assertNotIn('"', counters_args[0])
        self.assertTrue(output_path_args[0].startswith(
            f'--output_path={runner._temp_dir_name}'))
        self.assertIn('0_sample_import_v1_0', status['test_dir'])
        self.assertTrue(counters_args[0].startswith(
            f'--output_counters={runner._temp_dir_name}'))
        self.assertTrue(
            input_args[0].startswith(f'--input_data={runner._temp_dir_name}'))
        self.assertTrue(places_args[0].startswith(
            f'--places_resolved_csv={runner._temp_dir_name}'))
        self.assertTrue(status['output_dir'].startswith(runner._temp_dir_name))
        self.assertEqual(captured['cwd'], os.path.realpath(self._test_dir))

        # Intermediate files are saved in the temp dir and tests run without
        # API keys by default.
        intermediate_args = [
            a for a in args if a.startswith('--intermediate_dir=')
        ]
        self.assertEqual(len(intermediate_args), 1)
        self.assertTrue(intermediate_args[0].startswith(
            f'--intermediate_dir={runner._temp_dir_name}'))
        self.assertEqual(
            captured['unset_env'],
            [
                'DC_API_KEY', 'MAPS_API_KEY', 'GOOGLE_GENAI_KEY',
                'SEARCH_API_KEY'
            ],
        )
        self.assertTrue(captured['env'].get('TMPDIR', '').startswith(
            runner._temp_dir_name))
        self.assertTrue(captured['env'].get('DC_HTTP_CACHE_DIR', '').startswith(
            runner._temp_dir_name))
        # Staged inputs preserve their exact basenames inside per-file subdirs.
        self.assertEqual(os.path.basename(input_args[0].split('=', 1)[1]),
                         'input.csv')
        self.assertEqual(os.path.basename(places_args[0].split('=', 1)[1]),
                         'places.csv')

    def test_run_statvar_processor_applies_default_test_configs(self):
        self._write_file(
            'metadata.csv',
            'parameter,value\n'
            'header_rows,1\n'
            'reconcile_nodes,1\n',
        )
        config_path = self._write_file(
            'test_config.json',
            json.dumps([{
                'test_name': 'config_test',
                'statvar_processor_args': {
                    'config_file': 'metadata.csv',
                },
                'statvar_processor_config': {
                    'recon_lookup_api': True,
                },
            }]),
        )
        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config_file=config_path)

        captured = {}

        def fake_run_script(**kwargs):
            captured.update(kwargs)
            return {'returncode': 0}

        with mock.patch.object(stat_var_test_runner,
                               'run_script',
                               side_effect=fake_run_script):
            runner.run_statvar_processor(runner.get_config()[0])

        config_args = [
            a for a in captured['args'] if a.startswith('--config_file=')
        ]
        self.assertEqual(len(config_args), 1)
        config_file = config_args[0].split('=', 1)[1]
        self.assertTrue(config_file.startswith(runner._temp_dir_name))
        with open(config_file) as f:
            processor_config = ast.literal_eval(f.read())
        # Configs from the import's config file are retained.
        self.assertEqual(processor_config['header_rows'], '1')
        # Default configs for tests override the import's config.
        self.assertIs(processor_config['reconcile_nodes'], False)
        self.assertIs(processor_config['resolve_places'], False)
        self.assertIs(processor_config['place_resolver_local_only'], True)
        self.assertIs(processor_config['output_only_new_statvars'], False)
        self.assertIs(processor_config['generate_schema_mcf'], False)
        self.assertIs(processor_config['check_url'], False)
        self.assertIs(
            processor_config['schemaless_statvar_comment_undefined_pvs'], False)
        self.assertIs(processor_config['pv_map_drop_undefined_nodes'], False)
        self.assertEqual(processor_config['data_url'], '')
        self.assertEqual(processor_config['parallelism'], 0)
        # Temp paths are enforced in the merged processor config too.
        self.assertTrue(processor_config['output_path'].startswith(
            runner._temp_dir_name))
        self.assertTrue(processor_config['output_counters'].startswith(
            runner._temp_dir_name))
        self.assertTrue(processor_config['intermediate_dir'].startswith(
            runner._temp_dir_name))
        # Configs in the test override the defaults.
        self.assertIs(processor_config['recon_lookup_api'], True)

    def test_config_override_keeps_cli_args_and_applies_override(self):
        self._write_file(
            'metadata.csv',
            'parameter,value\n'
            'header_rows,1\n'
            'log_every_n,10\n'
            'reconcile_nodes,1\n',
        )
        self._write_file('test_data/input.csv', 'col1,col2\na,1\n')
        config_path = self._write_file(
            'test_config.json',
            json.dumps([{
                'test_name': 'override_test',
                'statvar_processor_args': {
                    'config_file': 'metadata.csv',
                    'pv_map': 'pvmap.csv',
                    'input_data': 'test_data/input.csv',
                    'log_every_n': 50,
                },
                'statvar_processor_config_override': {
                    'header_rows': 3,
                    'reconcile_nodes': True,
                },
            }]),
        )
        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config_file=config_path)

        captured = {}

        def fake_run_script(**kwargs):
            captured.update(kwargs)
            return {'returncode': 0}

        with mock.patch.object(stat_var_test_runner,
                               'run_script',
                               side_effect=fake_run_script):
            runner.run_statvar_processor(runner.get_config()[0])

        args = captured['args']
        # CLI args remain on the CLI.
        self.assertIn('--log_every_n=50', args)
        self.assertTrue(any(a.startswith('--pv_map=') for a in args))
        self.assertTrue(any(a.startswith('--input_data=') for a in args))

        config_file = [a for a in args if a.startswith('--config_file=')
                      ][0].split('=', 1)[1]
        with open(config_file) as f:
            processor_config = ast.literal_eval(f.read())
        # statvar_processor_config_override overrides config_file and defaults.
        self.assertEqual(processor_config['header_rows'], 3)
        self.assertIs(processor_config['reconcile_nodes'], True)

    def test_diff_files_reports_conflict_on_mcf_merge_error(self):
        conflicting = self._write_file(
            'conflict.mcf',
            'Node: dcid:TestNode\n'
            'typeOf: dcs:StatisticalVariable\n'
            'measuredProperty: dcs:count\n\n'
            'Node: dcid:TestNode\n'
            'typeOf: dcs:StatisticalVariable\n'
            'measuredProperty: dcs:amount\n',
        )
        res = stat_var_test_runner.diff_files([conflicting], [conflicting])
        self.assertEqual(res['diff_status'], 'CONFLICT')
        self.assertGreater(res['conflicts'], 0)

    def test_write_processor_config_parses_dict_string(self):
        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config={'test_name': 'dict_config_test'})
        with mock.patch.object(stat_var_test_runner.file_util,
                               'file_get_matching') as mock_matching:
            out_file = runner._write_processor_config(
                " {'header_rows': 2, 'reconcile_nodes': True} ",
                {'reconcile_nodes': False},
                self._test_dir,
            )
            mock_matching.assert_not_called()
        with open(out_file) as f:
            processor_config = ast.literal_eval(f.read())
        self.assertEqual(processor_config['header_rows'], 2)
        self.assertIs(processor_config['reconcile_nodes'], False)

    def test_get_error_counters(self):
        counters_file = self._write_file(
            'counters.csv',
            '"key","value"\n'
            '"1:process_input_error-unresolved-place",3\n'
            '"1:process_input_input-rows-processed",141\n'
            '"2:prepare_output_error-duplicate-statvars",0\n'
            '"error-svobs-missing-property",2\n'
            '"error_generating_statvar_dcid_foo",1\n'
            '"num-rows-my_error-file.csv",10\n'
            '"warning-missing-property-key",48792\n'
            '"dropped-svobs-unresolved-place",5\n'
            '"1:process_input_dropped-svobs-unresolved-date",4\n'
            '"dropped-svobs-invalid",1\n'
            '"input-rows-ignored-too-few-columns",2\n'
            '"dc-api-unresolved-places",7\n',
        )
        self.assertEqual(
            stat_var_test_runner.get_error_counters(counters_file), {
                '1:process_input_error-unresolved-place': 3,
                'error-svobs-missing-property': 2,
                'error_generating_statvar_dcid_foo': 1,
                'dropped-svobs-unresolved-place': 5,
                '1:process_input_dropped-svobs-unresolved-date': 4,
                'dropped-svobs-invalid': 1,
                'input-rows-ignored-too-few-columns': 2,
            })
        # Expected error counters are ignored.
        self.assertEqual(
            stat_var_test_runner.get_error_counters(counters_file, [
                'error-unresolved-place',
                'dropped-svobs-unresolved-place',
                'dropped-svobs-unresolved-date',
                'dropped-svobs-invalid',
                'input-rows-ignored-too-few-columns',
                'error_generating_statvar_dcid_foo',
            ]), {'error-svobs-missing-property': 2})
        # A counters file that doesn't exist has no error counters.
        self.assertEqual(
            stat_var_test_runner.get_error_counters(
                os.path.join(self._test_dir, 'no_counters.csv')), {})
        # Counters are loaded as csv for other file extensions too.
        counters_txt = self._write_file(
            'counters.txt',
            '"key","value"\n'
            '"error-unresolved-place",1\n',
        )
        self.assertEqual(stat_var_test_runner.get_error_counters(counters_txt),
                         {'error-unresolved-place': 1})

    def test_run_tests_fails_on_error_counters(self):
        expected = self._write_file(
            'expected.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2000,100\n',
        )
        test_config = {
            'test_name':
                'error_test',
            'statvar_processor_args': {
                'output_path': 'output/res',
            },
            'statvar_processor_outputs': [{
                'output_name': 'csv_out',
                'output_file': 'output/res.csv',
                'expected_output_file': expected,
            }],
        }

        def fake_run_script(**kwargs):
            # Save counters with an error and matching output.
            counters_arg = [
                a for a in kwargs['args'] if a.startswith('--output_counters=')
            ][0]
            counters_file = counters_arg.split('=', 1)[1]
            os.makedirs(os.path.dirname(counters_file), exist_ok=True)
            with open(counters_file, 'w') as f:
                f.write('"key","value"\n'
                        '"1:process_input_error-unresolved-place",3\n')
            with open(expected) as src, open(
                    os.path.join(kwargs['output_dir'], 'res.csv'), 'w') as dst:
                dst.write(src.read())
            return {'returncode': 0}

        with mock.patch.object(stat_var_test_runner,
                               'run_script',
                               side_effect=fake_run_script):
            runner = stat_var_test_runner.StatVarProcessorTestRunner(
                test_config=dict(test_config))
            result = runner.run_tests()
            self.assertEqual(result['status'], 'FAIL')
            self.assertEqual(result['error_test']['error_counters'],
                             {'1:process_input_error-unresolved-place': 3})

            # The test passes if the error counter is expected.
            test_config['expected_error_counters'] = ['error-unresolved-place']
            runner = stat_var_test_runner.StatVarProcessorTestRunner(
                test_config=dict(test_config))
            result = runner.run_tests()
            self.assertEqual(result['status'], 'PASS')
            self.assertNotIn('error_counters', result['error_test'])

    def test_strip_api_keys_off_keeps_api_keys(self):
        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config={'test_name': 'keys_test'}, strip_api_keys=False)

        captured = {}

        def fake_run_script(**kwargs):
            captured.update(kwargs)
            return {'returncode': 0}

        with mock.patch.object(stat_var_test_runner,
                               'run_script',
                               side_effect=fake_run_script):
            runner.run_statvar_processor(runner.get_config()[0])
        self.assertIsNone(captured['unset_env'])

    def test_run_script_unset_env_removes_variables(self):
        script_path = self._write_file(
            'print_env.py',
            'import os\n'
            'print("DC=" + os.environ.get("DC_API_KEY", "unset"))\n'
            'print("OTHER=" + os.environ.get("OTHER_VAR", "unset"))\n',
        )
        with mock.patch.dict(os.environ, {'DC_API_KEY': 'from_parent'}):
            status = stat_var_test_runner.run_script(
                interpreter='',
                script=script_path,
                args=[],
                cwd=self._test_dir,
                env={
                    'DC_API_KEY': 'from_env_file',
                    'OTHER_VAR': 'kept'
                },
                output_dir=self._test_dir,
                log_dir=os.path.join(self._test_dir, 'env_logs'),
                quiet=True,
                unset_env=['DC_API_KEY'],
            )
        self.assertEqual(status['returncode'], 0)
        with open(status['stdout']) as f:
            output = f.read()
        self.assertIn('DC=unset', output)
        self.assertIn('OTHER=kept', output)

    def test_run_tests_restores_cwd_and_writes_relative_test_output(self):
        expected = self._write_file(
            'test_data/expected.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2000,100\n',
        )
        config_path = self._write_file(
            'test_config.json',
            json.dumps([{
                'test_name':
                    'cwd_test',
                'statvar_processor_args': {
                    'output_path': 'output/res',
                },
                'statvar_processor_outputs': [{
                    'output_name': 'csv_out',
                    'output_file': 'output/res.csv',
                    'expected_output_file': 'test_data/expected.csv',
                    'diff_config': {
                        'fingerprint_dcid': 1
                    },
                }],
            }]),
        )
        caller_dir = os.path.join(self._test_dir, 'caller')
        os.makedirs(caller_dir, exist_ok=True)
        orig_cwd = os.getcwd()
        os.chdir(caller_dir)
        try:
            runner = stat_var_test_runner.StatVarProcessorTestRunner(
                test_config_file=config_path)

            def fake_run_script(**kwargs):
                out_dir = kwargs['output_dir']
                os.makedirs(out_dir, exist_ok=True)
                with open(expected) as src, open(
                        os.path.join(out_dir, 'res.csv'), 'w') as dst:
                    dst.write(src.read())
                with open(os.path.join(out_dir, 'statvar_counters.csv'),
                          'w') as f:
                    f.write('"key","value"\n"output-svobs-csv-rows",1\n')
                return {'returncode': 0}

            with mock.patch.object(stat_var_test_runner,
                                   'run_script',
                                   side_effect=fake_run_script):
                result = runner.run_tests(test_output='summary.json')

            self.assertEqual(result['status'], 'PASS')
            self.assertEqual(os.getcwd(), os.path.realpath(caller_dir))
            # The test summary is saved as JSON relative to the caller's dir.
            with open(os.path.join(caller_dir, 'summary.json')) as f:
                summary = json.load(f)
            self.assertEqual(summary['status'], 'PASS')
            self.assertEqual(
                summary['cwd_test']['output_status']['csv_out']['diff_status'],
                'MATCHED')
        finally:
            os.chdir(orig_cwd)

    def test_run_script_parallel_stdout_stderr_and_interpreter_fallback(self):
        script_path = self._write_file(
            'emit_large.py',
            'import sys\n'
            'sys.stdout.write("O" * 100000 + "\\n")\n'
            'sys.stderr.write("E" * 100000 + "\\n")\n',
        )
        log_dir = os.path.join(self._test_dir, 'logs')
        status = stat_var_test_runner.run_script(
            interpreter='',
            script=script_path,
            args=[],
            cwd=self._test_dir,
            env={},
            output_dir=self._test_dir,
            log_dir=log_dir,
        )
        self.assertEqual(status['returncode'], 0)
        self.assertTrue(os.path.exists(status['stdout']))
        self.assertTrue(os.path.exists(status['stderr']))
        self.assertGreaterEqual(os.path.getsize(status['stdout']), 100000)
        self.assertGreaterEqual(os.path.getsize(status['stderr']), 100000)

    def test_run_script_quiet_mode_hides_script_logs(self):
        script_path = self._write_file(
            'emit_small.py',
            'import sys\nprint("hello_out")\nprint("hello_err", file=sys.stderr)\n',
        )
        log_dir = os.path.join(self._test_dir, 'quiet_logs')
        with mock.patch.object(stat_var_test_runner.logging,
                               'info') as mock_log:
            status = stat_var_test_runner.run_script(
                interpreter='',
                script=script_path,
                args=[],
                cwd=self._test_dir,
                env={},
                output_dir=self._test_dir,
                log_dir=log_dir,
                quiet=True,
            )
        self.assertEqual(status['returncode'], 0)
        logged_msgs = [str(call.args[0]) for call in mock_log.call_args_list]
        self.assertFalse(
            any('hello_out' in m or 'hello_err' in m for m in logged_msgs))
        with open(status['stdout']) as f:
            self.assertIn('hello_out', f.read())
        with open(status['stderr']) as f:
            self.assertIn('hello_err', f.read())

    def test_get_env_dict_supports_env_list_and_dict_files(self):
        env_list = self._write_file(
            'env.list',
            '# comment\n'
            'FOO=bar\n'
            'export BAZ="qux"\n',
        )
        env_json = self._write_file('env.json', '{"JSON_KEY": "json_val"}')
        env_csv = self._write_file('env.csv', 'key,value\nCSV_KEY,csv_val\n')

        self.assertEqual(stat_var_test_runner.get_env_dict(env_list), {
            'FOO': 'bar',
            'BAZ': 'qux'
        })
        self.assertEqual(stat_var_test_runner.get_env_dict(env_json),
                         {'JSON_KEY': 'json_val'})
        self.assertEqual(stat_var_test_runner.get_env_dict(env_csv),
                         {'CSV_KEY': 'csv_val'})

    def test_validation_and_edge_cases(self):
        # Missing test_config_file raises FileNotFoundError.
        with self.assertRaises(FileNotFoundError):
            stat_var_test_runner.StatVarProcessorTestRunner(
                test_config_file=os.path.join(self._test_dir, 'missing.json'))

        # Empty config fails instead of silently passing.
        empty_runner = stat_var_test_runner.StatVarProcessorTestRunner()
        self.assertEqual(empty_runner.run_tests()['status'], 'FAIL')

        # Missing config_file fails the test instead of warning.
        bad_cfg_runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config={
                'test_name':
                    'bad_cfg',
                'statvar_processor_args': {
                    'config_file': 'does_not_exist.csv',
                },
                'statvar_processor_outputs': [{
                    'output_file': 'a.csv',
                    'expected_output_file': 'b.csv',
                }],
            })
        res = bad_cfg_runner.run_tests()
        self.assertEqual(res['status'], 'FAIL')
        self.assertIn('does_not_exist.csv', res['bad_cfg']['error'])

        # Reserved test_name fails.
        dup_runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config=[{
                'test_name': 'status',
            }])
        self.assertEqual(dup_runner.run_tests()['status'], 'FAIL')

        # Missing outputs fails instead of silently passing.
        no_out_runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config={'test_name': 'no_outputs'})

        def fake_ok(**kwargs):
            counters_arg = [
                a for a in kwargs['args'] if a.startswith('--output_counters=')
            ][0]
            counters_file = counters_arg.split('=', 1)[1]
            os.makedirs(os.path.dirname(counters_file), exist_ok=True)
            with open(counters_file, 'w') as f:
                f.write('"key","value"\n')
            return {'returncode': 0}

        with mock.patch.object(stat_var_test_runner,
                               'run_script',
                               side_effect=fake_ok):
            res = no_out_runner.run_tests()
        self.assertEqual(res['status'], 'FAIL')
        self.assertIn('No statvar_processor_outputs',
                      res['no_outputs']['error'])

    def test_run_script_logs_env_keys_only_and_captures_stderr_tail_on_failure(
            self):
        script_path = self._write_file(
            'fail_script.py',
            'import sys\nprint("boom_trace", file=sys.stderr)\nsys.exit(2)\n',
        )
        log_dir = os.path.join(self._test_dir, 'fail_logs')
        with mock.patch.object(stat_var_test_runner.logging,
                               'info') as mock_info:
            status = stat_var_test_runner.run_script(
                interpreter='',
                script=script_path,
                args=[],
                cwd=self._test_dir,
                env={'DC_API_KEY': 'SUPER_SECRET_VALUE'},
                output_dir=self._test_dir,
                log_dir=log_dir,
                quiet=True,
            )
        self.assertEqual(status['returncode'], 2)
        self.assertIn('boom_trace', status.get('stderr_tail', ''))
        logged = ' '.join(str(c.args[0]) for c in mock_info.call_args_list)
        self.assertIn('DC_API_KEY', logged)
        self.assertNotIn('SUPER_SECRET_VALUE', logged)

    def test_staging_handles_spaces_preserves_basenames_and_overrides_config_file(
            self):
        self._write_file(
            'metadata.csv',
            'parameter,value\n'
            'existing_statvar_mcf,gs://bucket/should_be_overridden.mcf\n'
            'places_resolved_csv,places_from_cfg.csv\n'
            'output_path,output/from_metadata\n',
        )
        self._write_file('test_data/my sample input.csv', 'col1,col2\na,1\n')
        self._write_file('test_data/existing_sv.mcf', 'Node: dcid:SV1\n')
        self._write_file('places_from_cfg.csv', 'name,dcid\nUSA,country/USA\n')
        config_path = self._write_file(
            'test_config.json',
            json.dumps([{
                'test_name': 'spaces_and_precedence',
                'statvar_processor_args': {
                    'config_file': ['metadata.csv'],
                    'input_data': 'test_data/my sample input.csv',
                    'existing_statvar_mcf': 'test_data/existing_sv.mcf',
                    'output_columns': ['observationAbout', 'value'],
                    'output_path': 'output/res',
                },
            }]),
        )
        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config_file=config_path)

        captured = {}

        def fake_run_script(**kwargs):
            captured.update(kwargs)
            return {'returncode': 0}

        with mock.patch.object(stat_var_test_runner,
                               'run_script',
                               side_effect=fake_run_script):
            status = runner.run_statvar_processor(runner.get_config()[0])

        self.assertEqual(status['returncode'], 0)
        args = captured['args']
        self.assertIn('--output_columns=observationAbout,value', args)
        input_path = [a for a in args if a.startswith('--input_data=')
                     ][0].split('=', 1)[1]
        self.assertTrue(input_path.startswith(runner._temp_dir_name))
        self.assertEqual(os.path.basename(input_path), 'my sample input.csv')
        self.assertTrue(os.path.exists(input_path))

        cfg_file = [a for a in args if a.startswith('--config_file=')
                   ][0].split('=', 1)[1]
        with open(cfg_file) as f:
            merged = ast.literal_eval(f.read())
        # Staged CLI existing_statvar_mcf overrides gs:// in metadata.csv.
        self.assertTrue(merged['existing_statvar_mcf'].startswith(
            runner._temp_dir_name))
        self.assertEqual(os.path.basename(merged['existing_statvar_mcf']),
                         'existing_sv.mcf')
        # places_resolved_csv from metadata.csv is also staged into test_dir.
        self.assertTrue(merged['places_resolved_csv'].startswith(
            runner._temp_dir_name))
        self.assertEqual(os.path.basename(merged['places_resolved_csv']),
                         'places_from_cfg.csv')
        self.assertTrue(os.path.exists(merged['places_resolved_csv']))
        # output_path from metadata.csv cannot override temp output_path.
        self.assertTrue(merged['output_path'].startswith(runner._temp_dir_name))

    def test_hermetic_runner_rejects_remote_paths_and_temp_dir_escapes(self):
        self._write_file(
            'metadata_remote.csv',
            'parameter,value\n'
            'existing_statvar_mcf,gs://bucket/stat_vars.mcf\n',
        )
        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config={'test_name': 'remote_test'})
        # Remote input_data rejected.
        res = runner.run_statvar_processor({
            'test_name': 'remote_input',
            'statvar_processor_args': {
                'input_data': 'gs://bucket/input.csv',
            },
        })
        self.assertEqual(res['returncode'], 1)
        self.assertIn('Remote path not allowed', res['error'])

        # Remote pv_map with prefix rejected.
        res_pv = runner.run_statvar_processor({
            'test_name': 'remote_pv',
            'statvar_processor_args': {
                'pv_map': 'foo:https://example.com/pv.csv',
            },
        })
        self.assertEqual(res_pv['returncode'], 1)
        self.assertIn('Remote path not allowed', res_pv['error'])

        # Un-overridden remote path inside config_file rejected.
        res_cfg = runner.run_statvar_processor({
            'test_name': 'remote_cfg',
            'statvar_processor_args': {
                'config_file':
                    os.path.join(self._test_dir, 'metadata_remote.csv'),
            },
        })
        self.assertEqual(res_cfg['returncode'], 1)
        self.assertIn('Remote path not allowed', res_cfg['error'])

        # Path traversal in output_path rejected.
        res_escape = runner.run_statvar_processor({
            'test_name': 'escape_out',
            'statvar_processor_args': {
                'output_path': '../../outside/out',
            },
        })
        self.assertEqual(res_escape['returncode'], 1)
        self.assertIn('escapes test temp dir', res_escape['error'])

        # Remote expected_output_file rejected in verify_outputs.
        out_status = runner.verify_outputs(
            [{
                'output_name': 'remote_out',
                'output_file': 'output/res.csv',
                'expected_output_file': 'gs://bucket/expected.csv',
            }],
            {},
            self._test_dir,
            self._test_dir,
        )
        self.assertEqual(out_status['status'], 'FAIL')
        self.assertEqual(out_status['remote_out']['diff_status'],
                         'INVALID_OUTPUT')

    def test_diff_files_empty_output_and_hash_input_column(self):
        empty_a = self._write_file(
            'empty_a.csv',
            'observationAbout,variableMeasured,observationDate,value\n',
        )
        empty_b = self._write_file(
            'empty_b.csv',
            'observationAbout,variableMeasured,observationDate,value\n',
        )
        res_empty = stat_var_test_runner.diff_files([empty_a], [empty_b])
        self.assertEqual(res_empty['diff_status'], 'EMPTY_OUTPUT')

        res_allowed = stat_var_test_runner.diff_files(
            [empty_a], [empty_b], {'allow_empty_output': True})
        self.assertEqual(res_allowed['diff_status'], 'MATCHED')

        csv_actual = self._write_file(
            'actual_hash_input.csv',
            'observationAbout,variableMeasured,observationDate,value,#input\n'
            'country/ARE,Count_Person,2000,100,/tmp/statvar_test_1/in.csv:2\n',
        )
        csv_expected = self._write_file(
            'expected_hash_input.csv',
            'observationAbout,variableMeasured,observationDate,value,#input\n'
            'country/ARE,Count_Person,2000,100,test_data/in.csv:2\n',
        )
        res_ignored = stat_var_test_runner.diff_files([csv_actual],
                                                      [csv_expected])
        self.assertEqual(res_ignored['diff_status'], 'MATCHED')

    def test_verify_outputs_rejects_reserved_and_duplicate_names_and_handles_spaces(
            self):
        expected = self._write_file(
            'expected file.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2000,100\n',
        )
        actual = self._write_file(
            'out/actual file.csv',
            'observationAbout,variableMeasured,observationDate,value\n'
            'country/ARE,Count_Person,2000,100\n',
        )
        self.assertTrue(os.path.exists(actual))
        runner = stat_var_test_runner.StatVarProcessorTestRunner()
        out_dir = os.path.join(self._test_dir, 'out')

        # Filenames with spaces match cleanly.
        ok = runner.verify_outputs(
            [{
                'output_name': 'spaced',
                'output_file': 'out/actual file.csv',
                'expected_output_file': expected,
            }],
            {},
            out_dir,
            self._test_dir,
        )
        self.assertEqual(ok['status'], 'PASS')
        self.assertEqual(ok['spaced']['diff_status'], 'MATCHED')

        # Reserved name 'status' does not overwrite return_status['status'].
        bad_reserved = runner.verify_outputs(
            [{
                'output_name': 'status',
                'output_file': 'out/actual file.csv',
                'expected_output_file': expected,
            }],
            {},
            out_dir,
            self._test_dir,
        )
        self.assertEqual(bad_reserved['status'], 'FAIL')
        self.assertEqual(bad_reserved['invalid_output_0']['diff_status'],
                         'INVALID_OUTPUT')

        # Duplicate output_name fails explicitly.
        bad_dup = runner.verify_outputs(
            [
                {
                    'output_name': 'dup',
                    'output_file': 'out/actual file.csv',
                    'expected_output_file': expected,
                },
                {
                    'output_name': 'dup',
                    'output_file': 'out/actual file.csv',
                    'expected_output_file': expected,
                },
            ],
            {},
            out_dir,
            self._test_dir,
        )
        self.assertEqual(bad_dup['status'], 'FAIL')
        self.assertEqual(bad_dup['invalid_output_1']['diff_status'],
                         'INVALID_OUTPUT')

    def test_get_env_dict_copies_inline_dict_and_fails_on_missing_file(self):
        orig = {'NUM': 42, 'STR': 'ok'}
        copied = stat_var_test_runner.get_env_dict(orig)
        self.assertEqual(copied, {'NUM': '42', 'STR': 'ok'})
        copied['NEW'] = 'x'
        self.assertNotIn('NEW', orig)

        with self.assertRaises(FileNotFoundError):
            stat_var_test_runner.get_env_dict(
                os.path.join(self._test_dir, 'no_such_env.list'))

        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config={'test_name': 'missing_env'})
        res = runner.run_statvar_processor({
            'test_name': 'missing_env',
            'env_file': os.path.join(self._test_dir, 'no_such_env.list'),
        })
        self.assertEqual(res['returncode'], 1)
        self.assertIn('Env file not found', res['error'])

    def test_strip_api_keys_includes_search_api_key(self):
        script_path = self._write_file(
            'print_search_env.py',
            'import os\n'
            'print("SEARCH=" + os.environ.get("SEARCH_API_KEY", "unset"))\n',
        )
        with mock.patch.dict(os.environ, {'SEARCH_API_KEY': 'test-search-key'}):
            status = stat_var_test_runner.run_script(
                interpreter='',
                script=script_path,
                args=[],
                cwd=self._test_dir,
                env={'SEARCH_API_KEY': 'test-search-key'},
                output_dir=self._test_dir,
                log_dir=os.path.join(self._test_dir, 'search_env_logs'),
                quiet=True,
                unset_env=stat_var_test_runner._API_KEY_ENV_VARS,
            )

        self.assertEqual(status['returncode'], 0)
        with open(status['stdout']) as f:
            self.assertIn('SEARCH=unset', f.read())

    def test_run_script_redacts_secrets_in_logs_and_recorded_command(self):
        script_path = self._write_file(
            'echo_args.py',
            'import sys\n'
            'print(" ".join(sys.argv[1:]))\n',
        )

        with self.assertLogs('absl', level='INFO') as logs:
            status = stat_var_test_runner.run_script(
                interpreter='',
                script=script_path,
                args=['--dc_api_key=test-dc-key', '--input_data=data.csv'],
                cwd=self._test_dir,
                env={},
                output_dir=self._test_dir,
                log_dir=os.path.join(self._test_dir, 'cmd_logs'),
                quiet=True,
            )

        self.assertEqual(status['returncode'], 0)
        self.assertIn(f'--dc_api_key={redaction_util.REDACTED}',
                      status['command'])
        self.assertIn('--input_data=data.csv', status['command'])
        self.assertNotIn('test-dc-key', status['command'])

        all_logs = '\n'.join(logs.output)
        self.assertIn(f'--dc_api_key={redaction_util.REDACTED}', all_logs)
        self.assertNotIn('test-dc-key', all_logs)

        # Child process still receives the real unredacted CLI argument.
        with open(status['stdout']) as f:
            self.assertIn('--dc_api_key=test-dc-key', f.read())

    def test_load_and_save_config_logs_redact_secrets(self):
        cfg_path = self._write_file(
            'statvar_test_config.json',
            json.dumps([{
                'test_name': 'secret_cfg_test',
                'statvar_processor_config_override': {
                    'dc_api_key': 'test-dc-key',
                    'header_rows': 2,
                },
            }]),
        )

        with self.assertLogs('absl', level='INFO') as load_logs:
            runner = stat_var_test_runner.StatVarProcessorTestRunner(
                test_config_file=cfg_path)

        with mock.patch.object(stat_var_test_runner,
                               'run_script',
                               return_value={'returncode': 0}):
            with self.assertLogs('absl', level='INFO') as save_logs:
                runner.run_statvar_processor(runner.get_config()[0])

        load_output = '\n'.join(load_logs.output)
        self.assertIn(redaction_util.REDACTED, load_output)
        self.assertNotIn('test-dc-key', load_output)

        save_output = '\n'.join(save_logs.output)
        self.assertIn('Saved statvar processor configs', save_output)
        self.assertIn(redaction_util.REDACTED, save_output)
        self.assertNotIn('test-dc-key', save_output)


if __name__ == '__main__':
    unittest.main()
