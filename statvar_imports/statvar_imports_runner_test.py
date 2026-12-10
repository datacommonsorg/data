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
"""Unit tests for statvar_imports_test.py."""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import statvar_imports_test


def _is_process_dead(pid: int) -> bool:
    """Returns True if pid no longer exists or is a terminated zombie."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    stat_path = f'/proc/{pid}/stat'
    if os.path.exists(stat_path):
        try:
            with open(stat_path, encoding='utf-8') as f:
                stat = f.read()
            # Process state follows the closing ')' of the comm field.
            rparen = stat.rfind(')')
            if rparen != -1:
                state = stat[rparen + 2:rparen + 3]
                if state in ('Z', 'X'):
                    return True
        except OSError:
            return True
    return False


class StatVarImportsHarnessTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self._temp_dir = tempfile.TemporaryDirectory()
        self._root = self._temp_dir.name

    def tearDown(self):
        self._temp_dir.cleanup()
        super().tearDown()

    def _write_file(self, rel_path: str, content: str) -> str:
        full_path = os.path.join(self._root, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, 'w', encoding='utf-8') as f:
            f.write(content)
        return full_path

    def test_find_test_configs_discovers_sorted_and_skips_hidden(self):
        c1 = self._write_file('imp_b/statvar_test_config.json', '[]')
        c2 = self._write_file('imp_a/statvar_test_config_2.json', '[]')
        c3 = self._write_file('imp_a/statvar_test_config.json', '[]')
        self._write_file('.hidden/statvar_test_config.json', '[]')
        self._write_file('__pycache__/statvar_test_config.json', '[]')
        self._write_file('imp_a/other.json', '[]')

        found = statvar_imports_test.find_test_configs(self._root)
        self.assertEqual(found, sorted([c1, c2, c3]))

    def test_group_configs_by_dir_serializes_same_and_nested_dirs(self):
        parent = self._write_file('parent/statvar_test_config.json', '[]')
        parent_2 = self._write_file('parent/statvar_test_config_alt.json', '[]')
        nested = self._write_file('parent/child/statvar_test_config.json', '[]')
        sibling = self._write_file('sibling/statvar_test_config.json', '[]')

        groups = statvar_imports_test._group_configs_by_dir(
            [nested, sibling, parent, parent_2])
        self.assertEqual(len(groups), 2)
        group_sets = [set(g) for g in groups]
        self.assertIn({parent, parent_2, nested}, group_sets)
        self.assertIn({sibling}, group_sets)

    def test_get_env_number_and_num_workers(self):
        with mock.patch.dict(os.environ, {'TEST_NUM': '4'}):
            self.assertEqual(
                statvar_imports_test._get_env_number('TEST_NUM', 1), 4)
        with mock.patch.dict(os.environ, {'TEST_NUM': '0'}):
            with self.assertRaises(ValueError):
                statvar_imports_test._get_env_number('TEST_NUM', 1)
        with mock.patch.dict(os.environ, {'TEST_NUM': 'abc'}):
            with self.assertRaises(ValueError):
                statvar_imports_test._get_env_number('TEST_NUM', 1)
        with mock.patch.dict(os.environ, {'STATVAR_IMPORTS_TEST_WORKERS': '8'}):
            self.assertEqual(statvar_imports_test.get_num_workers(3), 3)

    def test_run_test_config_detects_clean_pass_and_dir_mutations(self):
        cfg = self._write_file('imp/statvar_test_config.json', '[]')
        tracked = self._write_file('imp/existing.txt', 'original\n')
        fake_runner = self._write_file(
            'fake_runner.py',
            'import json, os, sys\n'
            'out = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--test_output=")][0]\n'
            'mode = os.environ.get("FAKE_MODE", "pass")\n'
            'imp_dir = os.path.dirname([a.split("=", 1)[1] for a in sys.argv if a.startswith("--test_config=")][0])\n'
            'if mode == "new_file":\n'
            '  open(os.path.join(imp_dir, "stray.txt"), "w").write("x")\n'
            'elif mode == "modify_file":\n'
            '  open(os.path.join(imp_dir, "existing.txt"), "w").write("changed content!\\n")\n'
            'elif mode == "delete_file":\n'
            '  os.remove(os.path.join(imp_dir, "existing.txt"))\n'
            'elif mode == "crash":\n'
            '  print("runner crashed", file=sys.stderr)\n'
            '  sys.exit(2)\n'
            'elif mode == "pass_nonzero":\n'
            '  json.dump({"status": "PASS"}, open(out, "w"))\n'
            '  sys.exit(1)\n'
            'json.dump({"status": "PASS"}, open(out, "w"))\n',
        )

        with mock.patch.object(statvar_imports_test, '_TEST_RUNNER',
                               fake_runner):
            with mock.patch.dict(os.environ, {'FAKE_MODE': 'pass'}):
                res = statvar_imports_test.run_test_config(cfg, timeout=10)
            self.assertEqual(res['status'], 'PASS')

            with mock.patch.dict(os.environ, {'FAKE_MODE': 'new_file'}):
                res_new = statvar_imports_test.run_test_config(cfg, timeout=10)
            self.assertEqual(res_new['status'], 'FAIL')
            self.assertEqual(res_new['new_files'], ['stray.txt'])
            os.remove(os.path.join(os.path.dirname(cfg), 'stray.txt'))

            with mock.patch.dict(os.environ, {'FAKE_MODE': 'modify_file'}):
                res_mod = statvar_imports_test.run_test_config(cfg, timeout=10)
            self.assertEqual(res_mod['status'], 'FAIL')
            self.assertEqual(res_mod['modified_files'], ['existing.txt'])

            with mock.patch.dict(os.environ, {'FAKE_MODE': 'delete_file'}):
                res_del = statvar_imports_test.run_test_config(cfg, timeout=10)
            self.assertEqual(res_del['status'], 'FAIL')
            self.assertEqual(res_del['deleted_files'], ['existing.txt'])
            self.assertFalse(os.path.exists(tracked))

            with mock.patch.dict(os.environ, {'FAKE_MODE': 'crash'}):
                res_err = statvar_imports_test.run_test_config(cfg, timeout=10)
            self.assertEqual(res_err['status'], 'ERROR')
            self.assertIn('runner crashed', res_err.get('log', ''))

            with mock.patch.dict(os.environ, {'FAKE_MODE': 'pass_nonzero'}):
                res_nz = statvar_imports_test.run_test_config(cfg, timeout=10)
            self.assertEqual(res_nz['status'], 'ERROR')

    def test_run_test_config_timeout_kills_process_group_and_cleans_tmpdir(
            self):
        cfg = self._write_file('slow/statvar_test_config.json', '[]')
        pid_file = os.path.join(self._root, 'grandchild.pid')
        tmpdir_record = os.path.join(self._root, 'child_tmpdir.txt')
        fake_runner = self._write_file(
            'slow_runner.py',
            'import os, subprocess, sys, tempfile, time\n'
            f'open({tmpdir_record!r}, "w").write(tempfile.mkdtemp(prefix="statvar_test_"))\n'
            'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
            f'open({pid_file!r}, "w").write(str(child.pid))\n'
            'time.sleep(60)\n',
        )

        with mock.patch.object(statvar_imports_test, '_TEST_RUNNER',
                               fake_runner):
            res = statvar_imports_test.run_test_config(cfg, timeout=1.0)

        self.assertEqual(res['status'], 'TIMEOUT')
        self.assertIn('1.0', res['error'])
        # Child's TMPDIR-created statvar_test_* dir was cleaned up automatically.
        with open(tmpdir_record, encoding='utf-8') as f:
            child_tmp = f.read().strip()
        self.assertFalse(os.path.exists(child_tmp))
        # Grandchild process in the same process group was also killed.
        with open(pid_file, encoding='utf-8') as f:
            grandchild_pid = int(f.read().strip())
        dead = False
        for _ in range(20):
            if _is_process_dead(grandchild_pid):
                dead = True
                break
            time.sleep(0.05)
        self.assertTrue(dead, f'Grandchild PID {grandchild_pid} survived kill')

    def test_run_test_configs_interrupt_kills_active_children_promptly(self):
        c1 = self._write_file('int_a/statvar_test_config.json', '[]')
        c2 = self._write_file('int_b/statvar_test_config.json', '[]')
        started_file = os.path.join(self._root, 'started.flag')
        fake_runner = self._write_file(
            'sleep_runner.py',
            'import time\n'
            f'open({started_file!r}, "a").write("1\\n")\n'
            'time.sleep(60)\n',
        )

        def interrupt_after_start(_futures):
            for _ in range(50):
                if os.path.exists(started_file):
                    break
                time.sleep(0.05)
            raise KeyboardInterrupt()

        start = time.perf_counter()
        with mock.patch.object(statvar_imports_test, '_TEST_RUNNER',
                               fake_runner):
            with mock.patch.object(statvar_imports_test.futures,
                                   'as_completed',
                                   side_effect=interrupt_after_start):
                with self.assertRaises(KeyboardInterrupt):
                    statvar_imports_test.run_test_configs([c1, c2],
                                                          num_workers=2,
                                                          timeout=60)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 5.0)

    def test_get_failure_message_includes_counts_samples_and_mutations(self):
        cfg = os.path.join(self._root, 'my_import', 'statvar_test_config.json')
        result = {
            'status': 'FAIL',
            'returncode': 1,
            'error': 'top error',
            'new_files': ['extra.csv'],
            'modified_files': ['places.csv'],
            'deleted_files': ['gone.csv'],
            'test_a': {
                'returncode': 1,
                'error': 'bad config',
                'error_counters': {
                    'error-unresolved-place': 2
                },
                'stderr_tail': 'Traceback line 1\nValueError: boom',
                'output_status': {
                    'csv_out': {
                        'diff_status': 'MODIFIED|CONFLICT',
                        'added': 1,
                        'missing': 2,
                        'modified': 3,
                        'conflicts': 1,
                        'diff_sample': '- old\n+ new',
                    },
                },
            },
            'log': 'runner log tail',
        }
        msg = statvar_imports_test.get_failure_message(cfg, result, self._root)
        self.assertIn('my_import: FAIL', msg)
        self.assertIn('extra.csv', msg)
        self.assertIn('places.csv', msg)
        self.assertIn('gone.csv', msg)
        self.assertIn('error-unresolved-place', msg)
        self.assertIn('ValueError: boom', msg)
        self.assertIn(
            'MODIFIED|CONFLICT (added=1, missing=2, modified=3, conflicts=1)',
            msg)
        self.assertIn('- old', msg)
        self.assertIn('runner log tail', msg)

    def test_statvar_imports_test_fails_on_missing_or_empty_root(self):
        case = statvar_imports_test.StatVarImportsTest('test_statvar_imports')
        missing_root = os.path.join(self._root, 'does_not_exist')
        with mock.patch.object(statvar_imports_test, '_test_root',
                               missing_root):
            with self.assertRaisesRegex(AssertionError,
                                        'Test root directory not found'):
                case.test_statvar_imports()

        empty_root = os.path.join(self._root, 'empty_dir')
        os.makedirs(empty_root)
        with mock.patch.object(statvar_imports_test, '_test_root', empty_root):
            with self.assertRaisesRegex(AssertionError, 'No .* found under'):
                case.test_statvar_imports()


if __name__ == '__main__':
    unittest.main()
