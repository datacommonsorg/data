# Copyright 2026 Google LLC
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
"""Unit tests for import-automation/validator/main.py."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import main as validator_main
import staging


class ValidatorTest(unittest.TestCase):

    @mock.patch('main.ValidationRunner')
    @mock.patch('main.ImportDiffer')
    @mock.patch('main.bigquery_differ.run_bigquery_differ')
    @mock.patch('main.file_util.file_copy')
    @mock.patch('main.file_util.file_get_matching')
    @mock.patch('main.storage.Client')
    def test_run_validation_job_staging(self, mock_storage_cls, mock_matching,
                                        mock_copy, mock_bq_differ,
                                        mock_import_differ_cls,
                                        mock_runner_cls):
        mock_gcs = mock_storage_cls.return_value
        mock_bucket = mock.MagicMock()
        mock_gcs.bucket.return_value = mock_bucket

        blob_store = {
            'scripts/us_fed/treasury/staging_version.txt':
                '2026_09_17',
            'scripts/us_fed/treasury/latest_version.txt':
                '2026_09_10',
            'scripts/us_fed/treasury/2026_09_17/import_summary.json':
                json.dumps({
                    'import_name': 'treasury',
                    'status': 'PENDING'
                }),
        }
        uploaded_blobs = {}

        def _get_blob(path):
            b = mock.MagicMock()
            b.name = path
            b.exists.return_value = path in blob_store
            b.download_as_text.return_value = blob_store.get(path, '')

            def _upload_str(content):
                uploaded_blobs[path] = content

            b.upload_from_string.side_effect = _upload_str
            return b

        mock_bucket.blob.side_effect = _get_blob
        mock_iterator = mock.MagicMock()
        mock_iterator.prefixes = []
        mock_gcs.list_blobs.return_value = mock_iterator

        mock_matching.return_value = ['gs://bucket/file.mcf']
        mock_import_differ = mock_import_differ_cls.return_value
        mock_import_differ.run_differ.return_value = {
            'obs_diff_count': 10,
            'schema_diff_count': 0,
        }
        mock_bq_differ.return_value = {
            'obs_diff_count': 10,
            'schema_diff_count': 0,
        }

        mock_runner = mock_runner_cls.return_value
        mock_runner.run_validations.return_value = (True, [])

        # When run_bq_differ=False: uses native Python ImportDiffer
        exit_code = validator_main.run_validation_job(
            absolute_import_name='scripts/us_fed:treasury',
            import_config_str='{"gcp_project_id": "test-proj"}',
            version_override='',
            bucket_name='test-bucket',
            bq_dataset='test_dataset',
            run_bq_differ=False,
        )

        self.assertEqual(exit_code, 0)
        mock_import_differ.run_differ.assert_called_once()
        mock_bq_differ.assert_not_called()
        summary_blob_key = 'scripts/us_fed/treasury/2026_09_17/import_summary.json'
        self.assertIn(summary_blob_key, uploaded_blobs)
        updated_summary = json.loads(uploaded_blobs[summary_blob_key])
        self.assertEqual(updated_summary['status'], 'STAGING')

        # When run_bq_differ=True: uses BigQuery differ
        mock_import_differ.run_differ.reset_mock()
        exit_code_bq = validator_main.run_validation_job(
            absolute_import_name='scripts/us_fed:treasury',
            import_config_str='{"gcp_project_id": "test-proj"}',
            version_override='',
            bucket_name='test-bucket',
            bq_dataset='test_dataset',
            run_bq_differ=True,
        )
        self.assertEqual(exit_code_bq, 0)
        mock_bq_differ.assert_called_once()
        mock_import_differ.run_differ.assert_not_called()

        # When ValidationRunner reports a failure: returns exit_code=1 and records VALIDATION status
        mock_runner.run_validations.return_value = (False, [])
        exit_code_fail = validator_main.run_validation_job(
            absolute_import_name='scripts/us_fed:treasury',
            import_config_str='{"gcp_project_id": "test-proj"}',
            version_override='',
            bucket_name='test-bucket',
            bq_dataset='test_dataset',
            run_bq_differ=True,
        )
        self.assertEqual(exit_code_fail, 1)
        failed_summary = json.loads(uploaded_blobs[summary_blob_key])
        self.assertEqual(failed_summary['status'], 'VALIDATION')

    @mock.patch('main.merge_and_save_config')
    @mock.patch('main._read_gcs_text')
    @mock.patch('main.file_util.file_copy')
    @mock.patch('main.file_util.file_get_matching')
    def test_resolve_validation_config_from_gcs(self, mock_matching, mock_copy,
                                                mock_read_gcs, mock_merge):
        mock_client = mock.MagicMock()
        mock_read_gcs.return_value = json.dumps({
            'import_specifications': [{
                'import_name': 'treasury',
                'validation_config_file': 'custom_val.json',
            }]
        })
        mock_matching.return_value = [
            'gs://test-bucket/scripts/us_fed/treasury/2026_09_17/custom_val.json'
        ]
        mock_merge.return_value = '/tmp/test_val/merged_validation_config.json'
        resolved = validator_main._resolve_validation_config(
            client=mock_client,
            bucket_name='test-bucket',
            output_dir='scripts/us_fed/treasury',
            relative_import_dir='scripts/us_fed',
            import_name='treasury',
            version='2026_09_17',
            default_val_config='/default/validation_config.json',
            tmpdir='/tmp/test_val',
        )
        self.assertEqual(resolved,
                         '/tmp/test_val/merged_validation_config.json')
        mock_copy.assert_called_once_with(
            'gs://test-bucket/scripts/us_fed/treasury/2026_09_17/custom_val.json',
            '/tmp/test_val/custom_val.json',
        )
        mock_merge.assert_called_once_with(
            '/default/validation_config.json',
            '/tmp/test_val/custom_val.json',
            '/tmp/test_val',
        )

    @mock.patch('staging.file_util.file_copy')
    @mock.patch('staging.file_util.file_get_matching')
    def test_stage_goldens_files(self, mock_matching, mock_copy):
        with tempfile.TemporaryDirectory() as tmp:
            repo_import_dir = os.path.join(tmp, 'repo', 'scripts', 'demo')
            staged_import_dir = os.path.join(tmp, 'stage', 'scripts', 'demo')
            version_dir = os.path.join(staged_import_dir, 'DemoImport', 'v1')
            val_dir = os.path.join(version_dir, 'input0', 'validation')
            os.makedirs(os.path.join(repo_import_dir, 'golden_data'))
            os.makedirs(os.path.join(version_dir, 'input0', 'genmcf'))
            os.makedirs(val_dir)

            golden_src = os.path.join(repo_import_dir, 'golden_data',
                                      'golden.csv')
            with open(golden_src, 'w', encoding='utf-8') as f:
                f.write('a\n1\n')

            # Already-downloaded cross-input summary should not trigger GCS lookup.
            input1_summary = os.path.join(version_dir, 'input1', 'genmcf',
                                          'summary_report.csv')
            os.makedirs(os.path.dirname(input1_summary))
            with open(input1_summary, 'w', encoding='utf-8') as f:
                f.write('StatVar\n')

            val_cfg = os.path.join(val_dir, 'merged_validation_config.json')
            with open(val_cfg, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'rules': [
                            {
                                'rule_id': 'exact_and_golden',
                                'validator': 'GOLDENS_CHECK',
                                'params': {
                                    'golden_files':
                                        '../../../../golden_data/golden.csv',
                                    'input_files':
                                        '../../../../output/sub/obs.csv',
                                },
                            },
                            {
                                'rule_id': 'glob_input',
                                'validator': 'GOLDENS_CHECK',
                                'params': {
                                    'golden_files':
                                        '../../../../golden_data/golden.csv',
                                    'input_files':
                                        '../../../../output/*/*.csv',
                                },
                            },
                            {
                                'rule_id': 'genmcf_glob',
                                'validator': 'GOLDENS_CHECK',
                                'params': {
                                    'golden_files':
                                        '../../../../golden_data/golden.csv',
                                    'input_files':
                                        '../genmcf/*.mcf',
                                },
                            },
                            {
                                'rule_id': 'cross_input',
                                'validator': 'GOLDENS_CHECK',
                                'params': {
                                    'golden_files':
                                        '../../../../golden_data/golden.csv',
                                    'input_files':
                                        '../../input1/genmcf/summary_report.csv',
                                },
                            },
                            {
                                'rule_id': 'disabled_rule',
                                'enabled': False,
                                'validator': 'GOLDENS_CHECK',
                                'params': {
                                    'golden_files':
                                        '../../../../golden_data/ignored.csv',
                                    'input_files':
                                        '../../../../output/ignored.csv',
                                },
                            },
                        ]
                    }, f)

            gcs_prefix = 'gs://bucket/scripts/demo/DemoImport/v1/'

            def _fake_matching(pat):
                if pat == golden_src:
                    return [golden_src]
                if pat == f'{gcs_prefix}obs.csv':
                    return [f'{gcs_prefix}obs.csv']
                if pat == f'{gcs_prefix}input0/genmcf/*.mcf':
                    return [f'{gcs_prefix}input0/genmcf/part0.mcf']
                return []

            mock_matching.side_effect = _fake_matching
            mock_copy.side_effect = lambda src, dst: open(
                dst, 'w', encoding='utf-8').close()

            mock_client = mock.MagicMock()
            blob_csv = mock.MagicMock()
            blob_csv.name = 'scripts/demo/DemoImport/v1/cat.csv'
            blob_json = mock.MagicMock()
            blob_json.name = 'scripts/demo/DemoImport/v1/manifest.json'
            mock_client.list_blobs.return_value = [blob_csv, blob_json]

            staging.stage_goldens_files(
                val_config_path=val_cfg,
                val_local_dir=val_dir,
                staged_import_dir=staged_import_dir,
                version_local_dir=version_dir,
                repo_import_dir=repo_import_dir,
                client=mock_client,
                bucket_name='bucket',
                output_dir='scripts/demo/DemoImport',
                version='v1',
            )

            self.assertTrue(
                os.path.exists(
                    os.path.join(staged_import_dir, 'golden_data',
                                 'golden.csv')))
            self.assertTrue(
                os.path.exists(
                    os.path.join(staged_import_dir, 'output', 'sub',
                                 'obs.csv')))
            self.assertTrue(
                os.path.exists(
                    os.path.join(staged_import_dir, 'output', '_', 'cat.csv')))
            self.assertFalse(
                os.path.exists(
                    os.path.join(staged_import_dir, 'output', '_',
                                 'manifest.json')))
            self.assertTrue(
                os.path.exists(
                    os.path.join(version_dir, 'input0', 'genmcf', 'part0.mcf')))
            self.assertFalse(
                os.path.exists(
                    os.path.join(staged_import_dir, 'output', 'ignored.csv')))

    @mock.patch('main.storage.Client')
    def test_run_validation_job_skips_when_disabled(self, mock_storage_cls):
        code = validator_main.run_validation_job(
            absolute_import_name='scripts/noaa_gfs:NOAA_GlobalForecastSystem',
            import_config_str=json.dumps({'invoke_import_validation': False}),
            version_override='',
            bucket_name='test-bucket',
            bq_dataset='datcom_import_differ',
        )
        self.assertEqual(code, 0)
        mock_storage_cls.assert_not_called()


if __name__ == '__main__':
    unittest.main()
