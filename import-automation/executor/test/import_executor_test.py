# Copyright 2020 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""
Tests for import_executor.py.
"""

import json
import os
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from app import configs
from app.executor import import_executor
from app.executor.import_executor import ImportStatus

from tools.import_validation.result import ValidationResult
from tools.import_validation.result import ValidationStatus
from tools.import_validation.runner import ValidationRunner


class ImportExecutorTest(unittest.TestCase):

    def test_clean_time(self):
        self.assertEqual(
            '2020_07_15T12_07_17_365264_00_00',
            import_executor._clean_time('2020-07-15T12:07:17.365264+00:00'))
        self.assertEqual(
            '2020_07_15T12_07_17_365264_07_00',
            import_executor._clean_time('2020-07-15T12:07:17.365264-07:00'))

    def test_clean_date(self):
        self.assertEqual(
            '2020-07-15',
            import_executor._clean_date('2020-07-15T12:07:17.365264+00:00'))

    @mock.patch.object(import_executor, '_get_cpu_count', return_value=8)
    def test_get_import_tool_args_with_num_threads(self, _):
        self.assertEqual(['-o=/out', '-n=4', 'genmcf', 'a.tmcf', 'a.csv'],
                         import_executor._get_import_tool_args(
                             '/out', ['a.tmcf', 'a.csv'], 4))

    @mock.patch.object(import_executor, '_get_cpu_count', return_value=2)
    def test_get_import_tool_args_num_threads_capped_at_cpu_count(self, _):
        self.assertEqual(['-o=/out', '-n=2', 'genmcf', 'a.tmcf', 'a.csv'],
                         import_executor._get_import_tool_args(
                             '/out', ['a.tmcf', 'a.csv'], 4))

    @mock.patch.object(import_executor, '_get_cpu_count', return_value=8)
    def test_get_import_tool_args_without_num_threads(self, _):
        self.assertEqual(['-o=/out', 'genmcf', 'a.tmcf', 'a.csv'],
                         import_executor._get_import_tool_args(
                             '/out', ['a.tmcf', 'a.csv'], 0))

    def test_get_cpu_count_is_positive(self):
        self.assertGreaterEqual(import_executor._get_cpu_count(), 1)

    def test_default_import_tool_num_threads(self):
        self.assertEqual(4, configs.ExecutorConfig().import_tool_num_threads)

    def test_default_import_tool_max_ram_percentage(self):
        self.assertEqual(
            75.0,
            configs.ExecutorConfig().import_tool_max_ram_percentage)

    def test_run_with_timeout(self):
        self.assertRaises(subprocess.TimeoutExpired,
                          import_executor._run_with_timeout, ['sleep', '5'],
                          0.1)

    def test_run_with_timeout_async_drains_streams_concurrently(self):
        barrier = threading.Barrier(2)

        def stream(line):
            barrier.wait(timeout=5)
            yield line

        process = mock.Mock(returncode=0)
        process.stdout = stream(b'stdout\n')
        process.stderr = stream(b'stderr\n')

        with mock.patch.object(import_executor.subprocess,
                               'Popen',
                               return_value=process):
            result = import_executor._run_with_timeout_async(['command'], 1)

        self.assertEqual(0, result.returncode)
        self.assertEqual(b'stdout\n', result.stdout)
        self.assertEqual(b'stderr\n', result.stderr)
        process.wait.assert_called_once_with()

    def test_create_venv(self):
        with tempfile.NamedTemporaryFile(mode='w+') as requirements:
            requirements.write('beautifulsoup4\nrequests\n')
            requirements.flush()
            with tempfile.TemporaryDirectory() as venv_dir:
                interpreter_path, proc = import_executor._create_venv(
                    (requirements.name,), venv_dir, 20)
                self.assertEqual(0, proc.returncode)
                with tempfile.NamedTemporaryFile(mode='w+') as script:
                    script.write('import bs4\nimport requests\nprint(123)\n')
                    script.flush()
                    proc = subprocess.run([interpreter_path, script.name],
                                          capture_output=True,
                                          text=True,
                                          timeout=2,
                                          check=False)
                    self.assertEqual(0, proc.returncode)
                    self.assertEqual('123\n', proc.stdout)

    @mock.patch('app.utils.utctime', lambda: '2020-07-28T20:22:18.311294+00:00')
    def test_run_and_handle_exception(self):

        def raise_exception():
            raise Exception

        result = import_executor.run_and_handle_exception(raise_exception)
        self.assertEqual(ImportStatus.FAILURE, result.status)
        self.assertEqual([], result.imports_executed)
        self.assertIn('Exception', result.message)
        self.assertIn('Traceback', result.message)

    def test_construct_process_message(self):
        process = subprocess.run('printf "out" & >&2 printf "err" & exit 1',
                                 shell=True,
                                 text=True,
                                 capture_output=True,
                                 check=False)
        message = import_executor._construct_process_message('message', process)
        expected = (
            'message\n'
            '[Subprocess command]: printf "out" & >&2 printf "err" & exit 1\n'
            '[Subprocess return code]: 1')
        self.assertEqual(expected, message)

    def test_construct_process_message_no_output(self):
        """Tests that _construct_process_message does not append
        empty stdout and stderr to the message."""
        process = subprocess.run('exit 0',
                                 shell=True,
                                 text=True,
                                 capture_output=True,
                                 check=False)
        message = import_executor._construct_process_message('message', process)
        expected = ('message\n'
                    '[Subprocess command]: exit 0\n'
                    '[Subprocess return code]: 0')
        self.assertEqual(expected, message)

    def test_get_validation_message(self):
        executor = import_executor.ImportExecutor(
            uploader=mock.MagicMock(),
            config=mock.MagicMock(),
        )
        results = [
            ValidationResult(ValidationStatus.PASSED, 'check_empty_import'),
            ValidationResult(ValidationStatus.FAILED, 'check_lint_error_count'),
            ValidationResult(ValidationStatus.DATA_ERROR,
                             'check_deleted_records_percent'),
            ValidationResult(ValidationStatus.CONFIG_ERROR, 'check_min_value'),
        ]
        self.assertEqual(
            'FAILED: check_lint_error_count, check_deleted_records_percent, check_min_value',
            executor._get_validation_message(results),
        )
        self.assertEqual(
            'FAILED: None',
            executor._get_validation_message([
                ValidationResult(ValidationStatus.PASSED, 'check_empty_import')
            ]),
        )

    def test_get_validation_message_from_runner(self):
        executor = import_executor.ImportExecutor(
            uploader=mock.MagicMock(),
            config=mock.MagicMock(),
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_path = os.path.join(tmp_dir, 'validation_config.json')
            output_path = os.path.join(tmp_dir, 'validation_output.csv')
            with open(config_path, 'w') as f:
                json.dump(
                    {
                        'rules': [{
                            'rule_id': 'check_deleted_records_percent',
                            'validator': 'DELETED_RECORDS_PERCENT',
                            'params': {
                                'threshold': 0
                            },
                        }]
                    }, f)
            runner = ValidationRunner(
                validation_config_path=config_path,
                differ_output='',
                stats_summary='',
                lint_report='',
                validation_output=output_path,
            )
            overall_status, results = runner.run_validations()
            self.assertTrue(overall_status)
            self.assertEqual(results[0].status.name, 'PASSED')
            self.assertEqual(
                executor._get_validation_message(results),
                'FAILED: None',
            )

    def test_execute_imports_on_update_uses_local_repo_dir(self):
        with tempfile.TemporaryDirectory() as repo_dir:
            import_dir = os.path.join(repo_dir, 'scripts', 'sample')
            os.makedirs(import_dir)
            spec = {
                'import_name': 'SampleImport',
                'scripts': ['run.py'],
            }
            with open(os.path.join(import_dir, 'manifest.json'), 'w') as f:
                json.dump({'import_specifications': [spec]}, f)

            config = configs.ExecutorConfig(local_repo_dir=repo_dir)
            executor = import_executor.ImportExecutor(
                uploader=mock.MagicMock(),
                config=config,
            )
            with mock.patch.object(executor, '_import_one_helper') as mock_run:
                result = executor.execute_imports_on_update(
                    'scripts/sample:SampleImport')

            self.assertEqual(ImportStatus.SUCCESS, result.status)
            self.assertEqual(['scripts/sample:SampleImport'],
                             result.imports_executed)
            mock_run.assert_called_once_with(
                repo_dir=repo_dir,
                relative_import_dir='scripts/sample',
                absolute_import_dir=import_dir,
                import_spec=spec,
            )

    def test_execute_imports_on_update_requires_local_repo_dir(self):
        config = configs.ExecutorConfig(local_repo_dir='')
        executor = import_executor.ImportExecutor(
            uploader=mock.MagicMock(),
            config=config,
            local_repo_dir='',
        )
        result = executor.execute_imports_on_update(
            'scripts/sample:SampleImport')
        self.assertEqual(ImportStatus.FAILURE, result.status)
        self.assertIn('local_repo_dir must be specified', result.message)

    def test_executor_config_repr_hides_api_keys(self):
        config = configs.ExecutorConfig(
            dc_api_key='super-secret-prod-key',
            autopush_dc_api_key='super-secret-autopush-key',
        )
        rendered = repr(config)
        self.assertNotIn('super-secret-prod-key', rendered)
        self.assertNotIn('super-secret-autopush-key', rendered)

    def test_subprocess_helpers_do_not_log_env_secrets(self):
        secret_env = {'DC_API_KEY': 'super-secret-env-key'}
        with self.assertLogs(level='INFO') as logs:
            import_executor._run_with_timeout(['true'], 5, env=secret_env)
            import_executor._run_with_timeout_async(['true'], 5, env=secret_env)
        combined = '\n'.join(logs.output)
        self.assertNotIn('super-secret-env-key', combined)

    def test_override_configs_rejects_unknown_secret_keys(self):
        import main as executor_main

        secret_payload = json.dumps({
            'configs': {
                'dc_api_key': 'secret-key',
                'github_auth_access_token': 'legacy-token',
            }
        }).encode('utf-8')
        mock_secret_response = mock.MagicMock()
        mock_secret_response.payload.data = secret_payload
        mock_sm_client = mock.MagicMock()
        mock_sm_client.access_secret_version.return_value = (
            mock_secret_response)

        base_config = configs.ExecutorConfig(
            import_config_secret='import-config',
            config_override_file='',
        )
        with mock.patch.object(
                executor_main.secretmanager,
                'SecretManagerServiceClient',
                return_value=mock_sm_client,
        ):
            with self.assertRaises(TypeError):
                executor_main._override_configs('SampleImport',
                                                'scripts/sample', base_config,
                                                '{}')

    def test_upload_import_inputs_source_files_parent_paths(self):
        with tempfile.TemporaryDirectory() as tmp_root:
            repo_dir = os.path.join(tmp_root, 'repo')
            parent_dir = os.path.join(repo_dir, 'statvar_imports', 'oecd',
                                      'regional_demography')
            import_dir = os.path.join(parent_dir, 'pop_density')
            external_dir = os.path.join(tmp_root, 'external')
            os.makedirs(import_dir)
            os.makedirs(external_dir)

            for path in (
                    os.path.join(import_dir, 'manifest.json'),
                    os.path.join(import_dir, 'pvmap.csv'),
                    os.path.join(parent_dir, 'oecd_places_pvmap.csv'),
                    os.path.join(external_dir, 'ext.csv'),
            ):
                with open(path, 'w', encoding='utf-8') as f:
                    f.write('data')

            mock_uploader = mock.MagicMock()
            config = configs.ExecutorConfig(
                local_repo_dir=repo_dir,
                skip_gcs_upload=False,
            )
            executor = import_executor.ImportExecutor(
                uploader=mock_uploader,
                config=config,
                local_repo_dir=repo_dir,
            )
            output_dir = ('statvar_imports/oecd/regional_demography/'
                          'pop_density/SampleImport')
            executor._upload_import_inputs(
                import_dir=import_dir,
                output_dir=output_dir,
                version='v1',
                import_spec={
                    'import_name':
                        'SampleImport',
                    'import_inputs': [],
                    'source_files': [
                        'pvmap.csv',
                        '../oecd_places_pvmap.csv',
                        os.path.join(external_dir, '*.csv'),
                    ],
                },
                import_summary=import_executor.ImportStatusSummary(
                    import_name='SampleImport'),
            )

            uploaded_dests = [
                call.args[1]
                for call in mock_uploader.upload_file.call_args_list
            ]
            for dest in uploaded_dests:
                self.assertNotIn('..', dest.split('/'))
            source_prefix = f'{output_dir}/v1/source_files'
            self.assertEqual(
                {
                    f'{output_dir}/v1/manifest.json',
                    f'{source_prefix}/pvmap.csv',
                    (f'{source_prefix}/statvar_imports/oecd/'
                     'regional_demography/oecd_places_pvmap.csv'),
                    f'{source_prefix}/ext.csv',
                },
                set(uploaded_dests),
            )
