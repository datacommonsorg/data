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
"""Tests for helper functions in run_import.sh."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

_RUN_IMPORT_SH = Path(__file__).resolve().parents[1] / 'run_import.sh'


def _write_manifest(repo_dir: Path,
                    rel_dir: str,
                    import_name: str = 'SampleImport') -> Path:
    manifest_dir = repo_dir / rel_dir if rel_dir else repo_dir
    manifest_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = manifest_dir / 'manifest.json'
    manifest_path.write_text(
        json.dumps({'import_specifications': [{
            'import_name': import_name
        }]}),
        encoding='utf-8',
    )
    return manifest_path


class RunImportTest(unittest.TestCase):

    def _run_load_manifest(
        self,
        data_repo: str,
        manifest_arg: str,
        cwd: Path,
        log_file: Path,
    ) -> subprocess.CompletedProcess[str]:
        script = ('source "$1"\n'
                  'LOG="$2"\n'
                  'DATA_REPO="$3"\n'
                  'IMPORT_NAME=""\n'
                  'load_manifest "$4"\n'
                  'printf "%s:%s\\n" "$IMPORT_DIR" "$IMPORT_NAME"\n')
        return subprocess.run(
            [
                'bash',
                '-c',
                script,
                '_',
                str(_RUN_IMPORT_SH),
                str(log_file),
                data_repo,
                manifest_arg,
            ],
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_load_manifest_worktree_paths(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir).resolve()
            repo = tmp / 'data-worktrees' / 'my-branch'
            executor_dir = repo / 'import-automation' / 'executor'
            executor_dir.mkdir(parents=True)
            manifest = _write_manifest(repo, 'statvar_imports/us_bls/jolts',
                                       'BLS_JOLTS')
            log_file = tmp / 'test.log'

            cases = [
                ('repo_root_relative', 'statvar_imports/us_bls/jolts/'
                 'manifest.json', repo),
                ('executor_relative', '../../statvar_imports/us_bls/jolts/'
                 'manifest.json', executor_dir),
                ('absolute', str(manifest), tmp),
            ]
            for name, manifest_arg, cwd in cases:
                with self.subTest(name=name):
                    res = self._run_load_manifest(str(repo), manifest_arg, cwd,
                                                  log_file)
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertEqual(
                        res.stdout.strip(),
                        'statvar_imports/us_bls/jolts:BLS_JOLTS',
                    )

    def test_load_manifest_standard_data_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir).resolve()
            repo = tmp / 'data'
            _write_manifest(repo, 'scripts/us_fed/treasury', 'USTreasury')
            log_file = tmp / 'test.log'

            res = self._run_load_manifest(
                str(repo),
                'scripts/us_fed/treasury/manifest.json',
                repo,
                log_file,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(),
                             'scripts/us_fed/treasury:USTreasury')

    def test_load_manifest_rejects_outside_and_root_manifest(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir).resolve()
            main_repo = tmp / 'data'
            main_repo.mkdir()
            sibling_repo = tmp / 'data-worktrees' / 'my-branch'
            sibling_manifest = _write_manifest(sibling_repo,
                                               'statvar_imports/us_bls/jolts')
            root_manifest = _write_manifest(main_repo, '')

            cases = [
                ('sibling_prefix', str(main_repo), str(sibling_manifest)),
                ('repo_root_manifest', str(main_repo), str(root_manifest)),
                ('empty_data_repo', '', str(sibling_manifest)),
            ]
            for name, data_repo, manifest_arg in cases:
                with self.subTest(name=name):
                    log_file = tmp / f'{name}.log'
                    res = self._run_load_manifest(data_repo, manifest_arg, tmp,
                                                  log_file)
                    self.assertNotEqual(res.returncode, 0)

    def test_parse_options_repo_flag_resolves_trailing_slash(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir).resolve()
            repo = tmp / 'custom-clone'
            manifest = _write_manifest(repo, 'scripts/example', 'Example')
            log_file = tmp / 'test.log'
            script = ('source "$1"\n'
                      'tail() { :; }\n'
                      'LOG="$2"\n'
                      'parse_options -repo "$3" "$4"\n'
                      'load_manifest "$MANIFEST"\n'
                      'printf "%s|%s:%s\\n" "$DATA_REPO" "$IMPORT_DIR" '
                      '"$IMPORT_NAME"\n')
            res = subprocess.run(
                [
                    'bash',
                    '-c',
                    script,
                    '_',
                    str(_RUN_IMPORT_SH),
                    str(log_file),
                    f'{repo}{os.sep}',
                    str(manifest),
                ],
                cwd=tmp,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(
                res.stdout.strip(),
                f'{repo.resolve()}|scripts/example:Example',
            )

    def test_parse_options_repo_flag_rejects_missing_or_invalid_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir).resolve()
            missing_dir = tmp / 'does-not-exist'
            manifest = _write_manifest(tmp / 'repo', 'scripts/example')
            cases = [
                ('missing_arg', ['-repo']),
                ('missing_dir', ['-repo',
                                 str(missing_dir),
                                 str(manifest)]),
            ]
            for name, args in cases:
                with self.subTest(name=name):
                    script = ('source "$1"\n'
                              'shift\n'
                              'tail() { :; }\n'
                              'parse_options "$@"\n')
                    res = subprocess.run(
                        ['bash', '-c', script, '_',
                         str(_RUN_IMPORT_SH), *args],
                        cwd=tmp,
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(res.returncode, 1)
                    self.assertIn('-repo requires a valid directory',
                                  res.stderr)

    def _run_batch_job_name(
        self,
        import_name: str,
        user: str,
        timestamp: str = '20261217-115228',
    ) -> str:
        script = ('source "$1"\n'
                  'IMPORT_NAME="$2"\n'
                  'USER="$3"\n'
                  'FIXED_TS="$4"\n'
                  'GCP_PROJECT="test-project"\n'
                  'REGION="us-central1"\n'
                  'echo_log() { :; }\n'
                  'date() { [[ "$1" == "+%Y%m%d-%H%M%S" ]] || return 1; '
                  'echo "$FIXED_TS"; }\n'
                  'get_cloud_batch_config() { echo "/dev/null"; }\n'
                  'run_cmd() {\n'
                  '  if [[ "$1" == "gcloud" && "$2" == "batch" && '
                  '"$3" == "jobs" && "$4" == "submit" ]]; then\n'
                  '    echo "$5"\n'
                  '  fi\n'
                  '}\n'
                  'run_import_batch\n')
        res = subprocess.run(
            [
                'bash',
                '-c',
                script,
                '_',
                str(_RUN_IMPORT_SH),
                import_name,
                user,
                timestamp,
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout.strip()

    def test_run_import_batch_job_name_truncation(self):
        cases = [
            (
                'short_name_unchanged',
                'BLS_JOLTS',
                'rohitrkumar',
                'bls-jolts-rohitrkumar-20261217-115228',
            ),
            (
                'exact_60_unchanged',
                'A' * 32,
                'rohitrkumar',
                'a' * 32 + '-rohitrkumar-20261217-115228',
            ),
            (
                'long_name_preserves_user_and_timestamp',
                'OECDRegionalDemography_PopulationDensity',
                'rohitrkumar',
                'oecdregionaldemography-populatio-rohitrkumar-20261217-115228',
            ),
            (
                'trailing_hyphen_on_cut_stripped',
                'A' * 31 + '_Suffix',
                'rohitrkumar',
                'a' * 31 + '-rohitrkumar-20261217-115228',
            ),
        ]
        for name, import_name, user, expected in cases:
            with self.subTest(name=name):
                job_name = self._run_batch_job_name(import_name, user)
                self.assertEqual(job_name, expected)
                self.assertLessEqual(len(job_name), 60)
                self.assertRegex(job_name, r'^[a-z][a-z0-9-]*[a-z0-9]$')


if __name__ == '__main__':
    unittest.main()
