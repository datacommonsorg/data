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

import csv
import fnmatch
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import main as validator_main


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

    @mock.patch('main.merge_and_save_config')
    @mock.patch('main._read_gcs_text')
    @mock.patch('main.file_util.file_copy')
    @mock.patch('main.file_util.file_get_matching')
    def test_resolve_validation_config_uses_output_config_dir(
            self, mock_matching, mock_copy, mock_read_gcs, mock_merge):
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
        out_dir = '/tmp/test_val/treasury/2026_09_17/input0/validation'
        mock_merge.return_value = os.path.join(out_dir,
                                               'merged_validation_config.json')
        resolved = validator_main._resolve_validation_config(
            client=mock_client,
            bucket_name='test-bucket',
            output_dir='scripts/us_fed/treasury',
            relative_import_dir='scripts/us_fed',
            import_name='treasury',
            version='2026_09_17',
            default_val_config='/default/validation_config.json',
            tmpdir='/tmp/test_val',
            output_config_dir=out_dir,
        )
        self.assertEqual(resolved,
                         os.path.join(out_dir, 'merged_validation_config.json'))
        mock_copy.assert_called_once_with(
            'gs://test-bucket/scripts/us_fed/treasury/2026_09_17/custom_val.json',
            '/tmp/test_val/custom_val.json',
        )
        mock_merge.assert_called_once_with(
            '/default/validation_config.json',
            '/tmp/test_val/custom_val.json',
            out_dir,
        )

    def _run_end_to_end_goldens_job(self,
                                    gcs_files: dict,
                                    input_prefixes: list[str] | None = None,
                                    repo_root: str | None = None):
        """Runs run_validation_job end-to-end with real ValidationRunner and fake GCS."""
        prefixes = input_prefixes or ['input0']
        uploaded_blobs = {}
        uploaded_files = {}

        with tempfile.TemporaryDirectory() as fake_gcs_dir:
            uri_to_local = {}
            for blob_path, content in gcs_files.items():
                local_path = os.path.join(fake_gcs_dir, blob_path)
                os.makedirs(os.path.dirname(local_path), exist_ok=True)
                with open(local_path, 'w', encoding='utf-8') as f:
                    f.write(content)
                uri_to_local[f'gs://test-bucket/{blob_path}'] = local_path

            def _fake_matching(pat):
                if not pat:
                    return []
                patterns = [pat] if isinstance(pat, str) else list(pat)
                matched = []
                for p in patterns:
                    if p.startswith('gs://'):
                        for uri in sorted(uri_to_local):
                            if fnmatch.fnmatchcase(uri, p):
                                matched.append(uri)
                    else:
                        matched.extend(
                            validator_main.glob.glob(p, recursive=True))
                return sorted(set(matched))

            def _fake_copy(src, dst):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                actual_src = uri_to_local[src] if src.startswith(
                    'gs://') else src
                shutil.copyfile(actual_src, dst)
                return dst

            mock_gcs = mock.MagicMock()
            mock_bucket = mock.MagicMock()
            mock_gcs.bucket.return_value = mock_bucket

            def _get_blob(path):
                b = mock.MagicMock()
                b.name = path
                b.exists.return_value = path in gcs_files
                b.download_as_text.return_value = gcs_files.get(path, '')

                def _upload_str(content):
                    uploaded_blobs[path] = content

                def _upload_file(local_fpath):
                    with open(local_fpath, encoding='utf-8') as f:
                        uploaded_files[path] = f.read()

                b.upload_from_string.side_effect = _upload_str
                b.upload_from_filename.side_effect = _upload_file
                return b

            mock_bucket.blob.side_effect = _get_blob

            mock_iterator = mock.MagicMock()
            mock_iterator.prefixes = [
                f'statvar_imports/test/TestImport/2026_12_16/{p}/'
                for p in prefixes
            ]
            mock_gcs.list_blobs.return_value = mock_iterator

            patches = [
                mock.patch('main.storage.Client', return_value=mock_gcs),
                mock.patch('main.file_util.file_get_matching',
                           side_effect=_fake_matching),
                mock.patch('main.file_util.file_copy', side_effect=_fake_copy),
            ]
            if repo_root is not None:
                patches.append(mock.patch('main._ROOT_DIR', repo_root))

            with patches[0], patches[1], patches[2]:
                if repo_root is not None:
                    with patches[3]:
                        code = validator_main.run_validation_job(
                            absolute_import_name=
                            'statvar_imports/test:TestImport',
                            import_config_str=json.dumps({
                                'gcp_project_id': 'test-proj',
                                'invoke_differ_tool': False,
                            }),
                            version_override='',
                            bucket_name='test-bucket',
                            bq_dataset='test_dataset',
                        )
                else:
                    code = validator_main.run_validation_job(
                        absolute_import_name='statvar_imports/test:TestImport',
                        import_config_str=json.dumps({
                            'gcp_project_id': 'test-proj',
                            'invoke_differ_tool': False,
                        }),
                        version_override='',
                        bucket_name='test-bucket',
                        bq_dataset='test_dataset',
                    )
        return code, uploaded_blobs, uploaded_files

    def test_goldens_check_stages_source_files_and_version_root_outputs(self):
        base = 'statvar_imports/test/TestImport'
        ver = f'{base}/2026_12_16'
        val_config = {
            'schema_version':
                '1.0',
            'rules': [
                {
                    'rule_id': 'check_goldens_summary_report',
                    'validator': 'GOLDENS_CHECK',
                    'params': {
                        'golden_files':
                            '../../../../golden_data/golden_summary_report.csv',
                    },
                },
                {
                    'rule_id': 'check_goldens_output_csv',
                    'validator': 'GOLDENS_CHECK',
                    'params': {
                        'golden_files':
                            '../../../../golden_data/golden_observations.csv',
                        'input_files':
                            '../../../../artifacts/TestImport/output/obs_*.csv',
                    },
                },
            ],
        }
        gcs_files = {
            f'{base}/staging_version.txt':
                '2026_12_16',
            f'{ver}/import_summary.json':
                json.dumps({'import_name': 'TestImport'}),
            f'{ver}/manifest.json':
                json.dumps({
                    'import_specifications': [{
                        'import_name': 'TestImport',
                        'validation_config_file': 'validation_config.json',
                    }]
                }),
            f'{ver}/validation_config.json':
                json.dumps(val_config),
            f'{ver}/input0/genmcf/summary_report.csv':
                'StatVar,NumPlaces,MinDate,MaxDate\nsv1,2,2014,2019\nsv2,1,2019,2019\n',
            f'{ver}/input0/genmcf/report.json':
                json.dumps({
                    'levelSummary': {
                        'LEVEL_INFO': {
                            'counters': {
                                'NumNodeSuccesses': 2,
                                'NumRowSuccesses': 3
                            }
                        }
                    }
                }),
            f'{ver}/source_files/golden_data/golden_summary_report.csv':
                'StatVar,NumPlaces,MinDate\nsv1,2,2014\nsv2,1,2019\n',
            f'{ver}/source_files/golden_data/golden_observations.csv':
                'observationAbout\ncountry/FRA\ncountry/DEU\n',
            f'{ver}/obs_part1.csv':
                'observationAbout,variableMeasured,value\ncountry/FRA,sv1,10\n',
            f'{ver}/obs_part2.csv':
                'observationAbout,variableMeasured,value\ncountry/DEU,sv2,20\n',
            # Nested file matching obs_*.csv under source_files/ must NOT be
            # pulled by version-root fallback.
            f'{ver}/source_files/nested/obs_unrelated.csv':
                'observationAbout,variableMeasured,value\ncountry/ESP,sv3,30\n',
        }

        code, uploaded_blobs, uploaded_files = self._run_end_to_end_goldens_job(
            gcs_files)
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(uploaded_blobs[f'{ver}/import_summary.json'])['status'],
            'STAGING')
        self.assertIn(f'{ver}/input0/validation/merged_validation_config.json',
                      uploaded_files)

        val_csv = uploaded_files[
            f'{ver}/input0/validation/validation_output.csv']
        rows = {
            r['ValidationName']: r for r in csv.DictReader(val_csv.splitlines())
        }
        self.assertEqual(rows['check_goldens_summary_report']['Status'],
                         'PASSED')
        summary_details = json.loads(
            rows['check_goldens_summary_report']['Details'])
        self.assertEqual(summary_details['validate-goldens-expected'], 2)
        self.assertEqual(summary_details['validate-goldens-matched'], 2)

        self.assertEqual(rows['check_goldens_output_csv']['Status'], 'PASSED')
        obs_details = json.loads(rows['check_goldens_output_csv']['Details'])
        self.assertEqual(obs_details['validate-goldens-expected'], 2)
        self.assertEqual(obs_details['validate-goldens-matched'], 2)

        # Missing golden record in output CSV must fail validation (not pass with 0 expected).
        gcs_files[f'{ver}/obs_part2.csv'] = (
            'observationAbout,variableMeasured,value\ncountry/ITA,sv2,20\n')
        fail_code, fail_blobs, fail_files = self._run_end_to_end_goldens_job(
            gcs_files)
        self.assertEqual(fail_code, 1)
        self.assertEqual(
            json.loads(fail_blobs[f'{ver}/import_summary.json'])['status'],
            'VALIDATION')
        fail_rows = {
            r['ValidationName']: r for r in csv.DictReader(
                fail_files[f'{ver}/input0/validation/validation_output.csv'].
                splitlines())
        }
        self.assertEqual(fail_rows['check_goldens_output_csv']['Status'],
                         'FAILED')
        self.assertIn(
            f'{ver}/input0/validation/goldens_missing_golden_observations.csv',
            fail_files)

    def test_goldens_check_cross_input_summary_reports(self):
        base = 'statvar_imports/test/TestImport'
        ver = f'{base}/2026_12_16'
        val_config = {
            'schema_version':
                '1.0',
            'rules': [{
                'rule_id': 'check_goldens_input1',
                'validator': 'GOLDENS_CHECK',
                'params': {
                    'golden_files': '../../../../golden_data/golden_input1.csv',
                    'input_files': '../../input1/genmcf/summary_report.csv',
                },
            }],
        }
        report_json = json.dumps({
            'levelSummary': {
                'LEVEL_INFO': {
                    'counters': {
                        'NumNodeSuccesses': 1,
                        'NumRowSuccesses': 1
                    }
                }
            }
        })
        gcs_files = {
            f'{base}/staging_version.txt':
                '2026_12_16',
            f'{ver}/import_summary.json':
                json.dumps({'import_name': 'TestImport'}),
            f'{ver}/manifest.json':
                json.dumps({
                    'import_specifications': [{
                        'import_name': 'TestImport',
                        'validation_config_file': 'validation_config.json',
                    }]
                }),
            f'{ver}/validation_config.json':
                json.dumps(val_config),
            f'{ver}/input0/genmcf/summary_report.csv':
                'StatVar,NumPlaces\nsv_in0,1\n',
            f'{ver}/input0/genmcf/report.json':
                report_json,
            f'{ver}/input1/genmcf/summary_report.csv':
                'StatVar,NumPlaces\nsv_in1,5\n',
            f'{ver}/input1/genmcf/report.json':
                report_json,
            f'{ver}/source_files/golden_data/golden_input1.csv':
                'StatVar,NumPlaces\nsv_in1,5\n',
        }

        code, _, uploaded_files = self._run_end_to_end_goldens_job(
            gcs_files, input_prefixes=['input0', 'input1'])
        self.assertEqual(code, 0)
        rows = {
            r['ValidationName']: r for r in csv.DictReader(
                uploaded_files[f'{ver}/input0/validation/validation_output.csv']
                .splitlines())
        }
        self.assertEqual(rows['check_goldens_input1']['Status'], 'PASSED')
        details = json.loads(rows['check_goldens_input1']['Details'])
        self.assertEqual(details['validate-goldens-expected'], 1)
        self.assertEqual(details['validate-goldens-matched'], 1)

    @mock.patch('main.file_util.file_copy')
    @mock.patch('main.file_util.file_get_matching', return_value=[])
    def test_stage_goldens_repo_fallback_and_safety_guards(
            self, mock_matching, mock_copy):
        with tempfile.TemporaryDirectory() as tmpdir, \
             tempfile.TemporaryDirectory() as fake_repo:
            repo_golden = os.path.join(fake_repo, 'statvar_imports', 'test',
                                       'golden_data', 'golden.csv')
            repo_input = os.path.join(fake_repo, 'statvar_imports', 'test',
                                      'output', 'data.csv')
            os.makedirs(os.path.dirname(repo_golden), exist_ok=True)
            os.makedirs(os.path.dirname(repo_input), exist_ok=True)
            with open(repo_golden, 'w', encoding='utf-8') as f:
                f.write('StatVar\nsv1\n')
            with open(repo_input, 'w', encoding='utf-8') as f:
                f.write('StatVar\nsv1\n')

            val_dir = os.path.join(tmpdir, 'TestImport', '2026_12_16', 'input0',
                                   'validation')
            os.makedirs(val_dir, exist_ok=True)
            cfg_path = os.path.join(val_dir, 'merged_validation_config.json')
            with open(cfg_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'rules': [
                            {
                                'rule_id': 'active_golden',
                                'validator': 'GOLDENS_CHECK',
                                'params': {
                                    'golden_files':
                                        '../../../../golden_data/golden.csv',
                                    'input_files':
                                        '../../../../output/data.csv',
                                },
                            },
                            {
                                'rule_id': 'escaping_and_gcs',
                                'validator': 'GOLDENS_CHECK',
                                'params': {
                                    'golden_files': [
                                        '../../../../../../etc/passwd',
                                        'gs://other-bucket/golden.csv',
                                    ],
                                },
                            },
                            {
                                'rule_id': 'disabled_golden',
                                'enabled': False,
                                'validator': 'GOLDENS_CHECK',
                                'params': {
                                    'golden_files':
                                        '../../../../golden_data/disabled.csv',
                                },
                            },
                        ]
                    }, f)

            with mock.patch('main._ROOT_DIR', fake_repo):
                validator_main._stage_goldens_files(
                    val_config_path=cfg_path,
                    import_root=tmpdir,
                    bucket_name='test-bucket',
                    output_dir='statvar_imports/test/TestImport',
                    version='2026_12_16',
                    relative_import_dir='statvar_imports/test',
                )

            # golden_files falls back to local repo; input_files does not;
            # escaping, gs://, and disabled rules are skipped.
            mock_copy.assert_called_once_with(
                repo_golden,
                os.path.join(tmpdir, 'golden_data', 'golden.csv'),
            )
            called_patterns = [c.args[0] for c in mock_matching.call_args_list]
            self.assertFalse(any('disabled.csv' in p for p in called_patterns))
            self.assertFalse(any('etc/passwd' in p for p in called_patterns))
            self.assertFalse(any('other-bucket' in p for p in called_patterns))


if __name__ == '__main__':
    unittest.main()
