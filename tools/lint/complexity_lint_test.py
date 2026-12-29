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

import contextlib
import io
import json
import os
import re
import stat
import tempfile
import unittest

from tools.lint import complexity_lint

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


def _make_scc_json(files_by_lang):
    """Builds faithful `scc --by-file --cognitive --format json` payloads."""
    payload = []
    for language, entries in files_by_lang.items():
        file_objs = []
        for entry in entries:
            location = entry['location']
            file_objs.append({
                'Language': language,
                'Filename': location.rsplit('/', 1)[-1],
                'Location': location,
                'Lines': entry.get('lines', entry['code'] + 10),
                'Code': entry['code'],
                'Complexity': entry['complexity'],
                'Cognitive': entry['cognitive'],
            })
        payload.append({
            'Name': language,
            'Count': len(file_objs),
            'Lines': sum(f['Lines'] for f in file_objs),
            'Code': sum(f['Code'] for f in file_objs),
            'Complexity': sum(f['Complexity'] for f in file_objs),
            'Cognitive': sum(f['Cognitive'] for f in file_objs),
            'Files': file_objs,
        })
    return json.dumps(payload)


def _metric(
    location,
    *,
    language='Python',
    lines=100,
    code=80,
    complexity=10,
    cognitive=20,
):
    return complexity_lint.FileMetrics(
        language=language,
        location=location,
        lines=lines,
        code=code,
        complexity=complexity,
        cognitive=cognitive,
    )


class _FakeTtyStream(io.StringIO):
    """StringIO stream with configurable TTY reporting."""

    def __init__(self, *, is_tty):
        super().__init__()
        self._is_tty = is_tty

    def isatty(self):
        return self._is_tty


class BuildSccCommandTest(unittest.TestCase):

    def test_defaults_to_dot_target_and_uses_expected_filters(self):
        cmd = complexity_lint.build_scc_command([])

        self.assertEqual(cmd[0], 'scc')
        self.assertEqual(cmd[-2:], ('--', '.'))
        not_match = cmd[cmd.index('--not-match') + 1]
        self.assertEqual(not_match, r'_pb2\.py$')
        excluded = set(cmd[cmd.index('--exclude-dir') + 1].split(','))
        self.assertTrue({'test_data', 'testdata', 'lib', 'bin'} <= excluded)

    def test_passes_explicit_targets_after_double_dash(self):
        cmd = complexity_lint.build_scc_command(['util/', 'tools/lint/'],
                                                scc_bin='/usr/local/bin/scc')

        self.assertEqual(cmd[0], '/usr/local/bin/scc')
        self.assertEqual(cmd[-3:], ('--', 'util/', 'tools/lint/'))


class ParseSccJsonTest(unittest.TestCase):

    def test_parses_languages_and_normalizes_leading_dot_slash(self):
        raw = _make_scc_json({
            'Python': [{
                'location': './util/alpha.py',
                'lines': 120,
                'code': 100,
                'complexity': 25,
                'cognitive': 60,
            }],
            'Go': [{
                'location': '.\\util\\writer\\main.go',
                'lines': 80,
                'code': 60,
                'complexity': 12,
                'cognitive': 18,
            }],
        })

        result = complexity_lint.parse_scc_json(raw)

        self.assertEqual(
            result,
            complexity_lint.ParsedFiles(files=(
                _metric(
                    'util/alpha.py',
                    language='Python',
                    lines=120,
                    code=100,
                    complexity=25,
                    cognitive=60,
                ),
                _metric(
                    'util/writer/main.go',
                    language='Go',
                    lines=80,
                    code=60,
                    complexity=12,
                    cognitive=18,
                ),
            )),
        )

    def test_falls_back_to_parent_name_and_filename_when_fields_missing(self):
        raw = json.dumps([{
            'Name':
                'Shell',
            'Files': [{
                'Filename': './run.sh',
                'Lines': 20,
                'Code': 15,
                'Complexity': 3,
                'Cognitive': 4,
            }],
        }])

        result = complexity_lint.parse_scc_json(raw)

        self.assertEqual(
            result,
            complexity_lint.ParsedFiles(files=(_metric(
                'run.sh',
                language='Shell',
                lines=20,
                code=15,
                complexity=3,
                cognitive=4,
            ),)),
        )

    def test_parses_empty_json_array(self):
        result = complexity_lint.parse_scc_json('[]')

        self.assertEqual(result, complexity_lint.ParsedFiles(files=()))

    def test_rejects_invalid_json(self):
        result = complexity_lint.parse_scc_json('{not valid json')

        self.assertIsInstance(result, complexity_lint.ParseError)
        self.assertIn('invalid JSON', result.reason)

    def test_rejects_non_list_root(self):
        result = complexity_lint.parse_scc_json('{"Name": "Python"}')

        self.assertIsInstance(result, complexity_lint.ParseError)
        self.assertIn('top-level JSON list', result.reason)

    def test_rejects_boolean_or_missing_metric_fields(self):
        bad_payload = json.dumps([{
            'Name':
                'Python',
            'Files': [{
                'Language': 'Python',
                'Location': 'a.py',
                'Lines': 10,
                'Code': True,
                'Complexity': 1,
                'Cognitive': 1,
            }],
        }])

        result = complexity_lint.parse_scc_json(bad_payload)

        self.assertIsInstance(result, complexity_lint.ParseError)
        self.assertIn('non-integer metrics', result.reason)


class AggregationAndRankingTest(unittest.TestCase):

    def test_summarizes_languages_sorted_by_complexity_and_computes_total(self):
        files = (
            _metric('a.py',
                    language='Python',
                    lines=50,
                    code=40,
                    complexity=20,
                    cognitive=30),
            _metric('b.py',
                    language='Python',
                    lines=70,
                    code=60,
                    complexity=30,
                    cognitive=50),
            _metric('run.sh',
                    language='Shell',
                    lines=30,
                    code=20,
                    complexity=5,
                    cognitive=8),
            _metric('empty.go',
                    language='Go',
                    lines=5,
                    code=0,
                    complexity=0,
                    cognitive=0),
        )

        languages, total = complexity_lint.summarize_languages(files)

        self.assertEqual([s.language for s in languages],
                         ['Python', 'Shell', 'Go'])
        self.assertEqual(
            languages[0],
            complexity_lint.LanguageSummary(
                language='Python',
                files=2,
                lines=120,
                code=100,
                complexity=50,
                cognitive=80,
            ),
        )
        self.assertEqual(
            total,
            complexity_lint.LanguageSummary(
                language='Total',
                files=4,
                lines=155,
                code=120,
                complexity=55,
                cognitive=88,
            ),
        )

    def test_complexity_per_100_loc_handles_zero_code(self):
        self.assertEqual(complexity_lint.complexity_per_100_loc(10, 0), 0.0)
        self.assertEqual(complexity_lint.complexity_per_100_loc(0, 0), 0.0)
        self.assertAlmostEqual(complexity_lint.complexity_per_100_loc(25, 200),
                               12.5)

    def test_complexity_level_classifies_all_band_boundaries(self):
        cases = [
            (0, 'OK'),
            (100, 'OK'),
            (101, 'Elevated'),
            (150, 'Elevated'),
            (151, 'High'),
            (200, 'High'),
            (201, 'Very High'),
            (300, 'Very High'),
            (301, 'Critical'),
        ]
        for score, expected in cases:
            with self.subTest(score=score):
                self.assertEqual(complexity_lint.complexity_level(score),
                                 expected)

    def test_test_file_detection_matches_python_and_go_conventions(self):
        self.assertTrue(complexity_lint.is_test_file('tools/lint/foo_test.py'))
        self.assertTrue(complexity_lint.is_test_file('tools/lint/test_foo.py'))
        self.assertTrue(complexity_lint.is_test_file('util/writer/a_test.go'))
        self.assertFalse(complexity_lint.is_test_file('tools/lint/foo.py'))
        self.assertFalse(complexity_lint.is_test_file('tools/test_helper.sh'))
        self.assertFalse(complexity_lint.is_test_file('test_dir/runner.py'))

    def test_python_distribution_partitions_non_test_files_and_sums_to_total(
            self):
        files = (
            _metric('p0.py', complexity=0),
            _metric('p100.py', complexity=100),
            _metric('p101.py', complexity=101),
            _metric('p150.py', complexity=150),
            _metric('p151.py', complexity=151),
            _metric('p200.py', complexity=200),
            _metric('p201.py', complexity=201),
            _metric('p300.py', complexity=300),
            _metric('p301.py', complexity=301),
            # Excluded from Python non-test distribution: tests & other langs.
            _metric('huge_test.py', complexity=900),
            _metric('test_huge.py', complexity=800),
            _metric('huge.go', language='Go', complexity=700),
        )

        distribution, non_test_count = (
            complexity_lint.compute_python_distribution(files))

        self.assertEqual(non_test_count, 9)
        self.assertEqual(sum(bc.count for bc in distribution), non_test_count)
        self.assertEqual(
            [(bc.band.range_label, bc.band.label, bc.count)
             for bc in distribution],
            [
                ('> 300', 'Critical', 1),
                ('201 - 300', 'Very High', 2),
                ('151 - 200', 'High', 2),
                ('101 - 150', 'Elevated', 2),
                ('<= 100', 'OK', 2),
            ],
        )

    def test_top_offenders_tie_breaking_and_include_tests_toggle(self):
        files = (
            _metric('z_same.py', complexity=50, cognitive=80, code=200),
            _metric('a_same.py', complexity=50, cognitive=80, code=200),
            _metric('more_code.py', complexity=50, cognitive=80, code=250),
            _metric('more_cog.py', complexity=50, cognitive=95, code=100),
            _metric('highest.py', complexity=60, cognitive=10, code=50),
            _metric('huge_test.py', complexity=500, cognitive=900, code=1000),
            _metric('test_other.py', complexity=400, cognitive=700, code=800),
            _metric('huge_test.go',
                    language='Go',
                    complexity=300,
                    cognitive=500,
                    code=600),
        )

        without_tests = complexity_lint.select_top_offenders(
            files, top=4, include_tests=False)
        with_tests = complexity_lint.select_top_offenders(files,
                                                          top=3,
                                                          include_tests=True)

        self.assertEqual(
            [f.location for f in without_tests],
            ['highest.py', 'more_cog.py', 'more_code.py', 'a_same.py'],
        )
        self.assertEqual(
            [f.location for f in with_tests],
            ['huge_test.py', 'test_other.py', 'huge_test.go'],
        )
        self.assertEqual(complexity_lint.select_top_offenders(files, top=0), ())


class ColorModeTest(unittest.TestCase):

    def test_resolves_explicit_and_auto_modes(self):
        cases = [
            ('always', False, {
                'NO_COLOR': '1'
            }, True),
            ('never', True, {
                'FORCE_COLOR': '1'
            }, False),
            ('auto', True, {}, True),
            ('auto', False, {}, False),
            ('auto', True, {
                'NO_COLOR': '1'
            }, False),
            ('auto', True, {
                'NO_COLOR': '0'
            }, False),
            ('auto', True, {
                'NO_COLOR': ''
            }, True),
            ('auto', True, {
                'NO_COLOR': '1',
                'FORCE_COLOR': '1',
            }, False),
            ('auto', False, {
                'NO_COLOR': '1',
                'CLICOLOR_FORCE': '1',
            }, False),
            ('auto', False, {
                'FORCE_COLOR': '1'
            }, True),
            ('auto', False, {
                'FORCE_COLOR': '0'
            }, False),
            ('auto', True, {
                'FORCE_COLOR': '0'
            }, True),
            ('auto', False, {
                'CLICOLOR_FORCE': '1'
            }, True),
            ('auto', False, {
                'CLICOLOR_FORCE': '0'
            }, False),
            ('auto', True, {
                'TERM': 'dumb'
            }, False),
            ('auto', False, {
                'TERM': 'dumb',
                'FORCE_COLOR': '1',
            }, True),
        ]
        for mode, is_tty, env, expected in cases:
            with self.subTest(mode=mode, is_tty=is_tty, env=env):
                self.assertEqual(
                    complexity_lint.resolve_color_enabled(mode,
                                                          is_tty=is_tty,
                                                          env=env),
                    expected,
                )


class FormatReportTest(unittest.TestCase):

    def test_renders_markdown_tables_severity_colors_and_matches_plain(self):
        long_path = (
            'scripts/very_deep_nested_directory/sub_package/'
            'really_long_import_processor_module_name_that_must_not_truncate.py'
        )
        files = (
            _metric(long_path,
                    lines=900,
                    code=700,
                    complexity=350,
                    cognitive=1200),
            _metric('util/very_high.py',
                    lines=500,
                    code=400,
                    complexity=250,
                    cognitive=600),
            _metric('util/high.py',
                    lines=400,
                    code=300,
                    complexity=180,
                    cognitive=420),
            _metric('util/elevated.py',
                    lines=250,
                    code=200,
                    complexity=120,
                    cognitive=210),
            _metric('util/small.py',
                    lines=120,
                    code=100,
                    complexity=40,
                    cognitive=80),
            _metric('util/empty.go',
                    language='Go',
                    lines=10,
                    code=0,
                    complexity=0,
                    cognitive=0),
        )
        report = complexity_lint.build_report(files, top=15)

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.4,
                                              use_color=False)
        colored = complexity_lint.format_report(report,
                                                elapsed_s=0.4,
                                                use_color=True)

        self.assertNotIn('\x1b', plain)
        self.assertNotIn('\t', plain)
        self.assertNotIn('%', plain)
        self.assertEqual(_ANSI_RE.sub('', colored), plain)

        # Header note and all three section titles with colons.
        self.assertIn(
            'Informational only — file-level branch counts (Complexity) and '
            'nesting-weighted scores (Cognitive) via scc. '
            'See tools/lint/README.md.',
            plain,
        )
        self.assertIn('SUMMARY BY LANGUAGE (INCLUDING TEST FILES):', plain)
        self.assertIn(
            'PYTHON COMPLEXITY DISTRIBUTION (5 FILES, EXCLUDING TEST FILES):',
            plain,
        )
        self.assertIn('TOP 6 MOST COMPLEX FILES (EXCLUDING TEST FILES):', plain)

        # Verify aligned Markdown rows in Table 1, Table 2, and Table 3.
        self.assertRegex(
            plain,
            r'\| Python\s+\|\s+5 \|\s+1,700 \|\s+940 \|\s+2,510 \|\s+55\.3 \|',
        )
        self.assertRegex(
            plain,
            r'\| Go\s+\|\s+1 \|\s+0 \|\s+0 \|\s+0 \|\s+0\.0 \|',
        )
        self.assertRegex(
            plain,
            r'\| Total\s+\|\s+6 \|\s+1,700 \|\s+940 \|\s+2,510 \|\s+55\.3 \|',
        )
        self.assertIn('| > 300      | Critical  |     1 |', plain)
        self.assertIn('| 201 - 300  | Very High |     1 |', plain)
        self.assertIn('| 151 - 200  | High      |     1 |', plain)
        self.assertIn('| 101 - 150  | Elevated  |     1 |', plain)
        self.assertIn('| <= 100     | OK        |     1 |', plain)
        self.assertIn(long_path, plain)
        self.assertIn('Checked 6 files (0.4s).', plain)

        # Verify every Markdown table block has equal line lengths across rows.
        table_blocks = []
        current = []
        for line in plain.splitlines():
            if line.startswith('|'):
                current.append(line)
            elif current:
                table_blocks.append(current)
                current = []
        if current:
            table_blocks.append(current)
        self.assertEqual(len(table_blocks), 3)
        for block in table_blocks:
            self.assertEqual(len({len(row) for row in block}), 1)

        # Verify ANSI severity colors across all five levels.
        self.assertIn('\x1b[1;31mCritical\x1b[0m', colored)
        self.assertIn('\x1b[1;31m350\x1b[0m', colored)
        self.assertIn('\x1b[31mVery High\x1b[0m', colored)
        self.assertIn('\x1b[31m250\x1b[0m', colored)
        self.assertIn('\x1b[33mHigh\x1b[0m', colored)
        self.assertIn('\x1b[33m180\x1b[0m', colored)
        self.assertIn('\x1b[36mElevated\x1b[0m', colored)
        self.assertIn('\x1b[36m120\x1b[0m', colored)
        self.assertIn('\x1b[32mOK\x1b[0m', colored)
        self.assertIn('\x1b[32m40\x1b[0m', colored)

    def test_uses_singular_file_noun_in_distribution_title_for_one_file(self):
        report = complexity_lint.build_report(
            (_metric('pkg/only.py', complexity=20),), top=5)

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.1,
                                              use_color=False)

        self.assertIn(
            'PYTHON COMPLEXITY DISTRIBUTION (1 FILE, EXCLUDING TEST FILES):',
            plain,
        )

    def test_include_tests_updates_top_offenders_heading(self):
        report = complexity_lint.build_report(
            (_metric('pkg/a_test.py', complexity=80),),
            top=5,
            include_tests=True,
        )

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.1,
                                              use_color=False)

        self.assertIn('TOP 1 MOST COMPLEX FILES (INCLUDING TEST FILES):', plain)

    def test_formats_empty_report_cleanly(self):
        report = complexity_lint.build_report((), top=15)

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.0,
                                              use_color=False)
        colored = complexity_lint.format_report(report,
                                                elapsed_s=0.0,
                                                use_color=True)

        self.assertIn('No matching source files found.', plain)
        self.assertIn('Checked 0 files (0.0s).', plain)
        self.assertEqual(_ANSI_RE.sub('', colored), plain)

    def test_all_test_files_shows_empty_top_offenders_message(self):
        files = (_metric('pkg/a_test.py',
                         complexity=80), _metric('pkg/test_b.py',
                                                 complexity=60))
        report = complexity_lint.build_report(files,
                                              top=15,
                                              include_tests=False)

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.1,
                                              use_color=False)

        self.assertIn(
            'No files matched for top offenders '
            '(excluding test files; pass --include-tests to include test '
            'files).',
            plain,
        )

    def test_top_zero_omits_top_offenders_section(self):
        report = complexity_lint.build_report(
            (_metric('pkg/a.py', complexity=50),), top=0)

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.1,
                                              use_color=False)

        self.assertNotIn('MOST COMPLEX FILES', plain)
        self.assertNotIn('No files matched for top offenders', plain)

    def test_non_python_only_report_omits_python_distribution_table(self):
        report = complexity_lint.build_report(
            (_metric('util/main.go', language='Go', complexity=40),), top=5)

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.1,
                                              use_color=False)

        self.assertNotIn('PYTHON COMPLEXITY DISTRIBUTION', plain)
        self.assertIn('util/main.go', plain)

    def test_footer_formats_large_file_count_with_commas(self):
        files = tuple(
            _metric(f'pkg/f{i}.py', complexity=1) for i in range(1005))
        report = complexity_lint.build_report(files, top=0)

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.2,
                                              use_color=False)

        self.assertIn('Checked 1,005 files (0.2s).', plain)


class RunShellTest(unittest.TestCase):

    def test_returns_0_and_renders_report_on_success(self):
        raw = _make_scc_json({
            'Python': [{
                'location': 'tools/lint/sample.py',
                'lines': 50,
                'code': 40,
                'complexity': 12,
                'cognitive': 18,
            }],
        })
        seen_calls = []

        def fake_runner(targets, scc_bin):
            seen_calls.append((tuple(targets), scc_bin))
            return complexity_lint.SccSuccess(raw_json=raw)

        ticks = iter([10.0, 10.3])
        stdout = _FakeTtyStream(is_tty=False)
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['tools/lint/'],
            scc_runner=fake_runner,
            stdout=stdout,
            stderr=stderr,
            env={},
            clock=lambda: next(ticks),
        )

        self.assertEqual(exit_code, 0)
        self.assertEqual(seen_calls, [(('tools/lint/',), 'scc')])
        self.assertEqual(stderr.getvalue(), '')
        self.assertNotIn('\x1b', stdout.getvalue())
        self.assertIn('tools/lint/sample.py', stdout.getvalue())
        self.assertIn('Checked 1 files (0.3s).', stdout.getvalue())

    def test_returns_127_when_scc_is_missing(self):
        stdout = io.StringIO()
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            scc_bin='nonexistent-scc-binary-for-unit-test',
            stdout=stdout,
            stderr=stderr,
        )

        self.assertEqual(exit_code, 127)
        self.assertEqual(stdout.getvalue(), '')
        self.assertIn(complexity_lint.SCC_INSTALL_URL, stderr.getvalue())

    def test_returns_2_when_scc_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            fake_scc = os.path.join(tmp_dir, 'fake_scc')
            with open(fake_scc, 'w', encoding='utf-8') as f:
                f.write('#!/bin/sh\necho "boom from scc" >&2\nexit 3\n')
            os.chmod(fake_scc, os.stat(fake_scc).st_mode | stat.S_IEXEC)

            stdout = io.StringIO()
            stderr = io.StringIO()
            exit_code = complexity_lint.run(
                ['.'],
                scc_bin=fake_scc,
                stdout=stdout,
                stderr=stderr,
            )

        self.assertEqual(exit_code, 2)
        self.assertEqual(stdout.getvalue(), '')
        self.assertIn('exit code 3', stderr.getvalue())
        self.assertIn('boom from scc', stderr.getvalue())

    def test_run_scc_returns_failed_on_timeout(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            slow_scc = os.path.join(tmp_dir, 'slow_scc')
            with open(slow_scc, 'w', encoding='utf-8') as f:
                f.write('#!/bin/sh\nexec sleep 5\n')
            os.chmod(slow_scc, os.stat(slow_scc).st_mode | stat.S_IEXEC)

            result = complexity_lint.run_scc(['.'],
                                             scc_bin=slow_scc,
                                             timeout_s=0.05)

        self.assertEqual(
            result,
            complexity_lint.SccFailed(
                returncode=-1,
                stderr='scc timed out after 0.05s',
            ),
        )

    def test_returns_2_when_scc_emits_invalid_json(self):
        stdout = io.StringIO()
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            scc_runner=lambda _t, _b: complexity_lint.SccSuccess('not-json'),
            stdout=stdout,
            stderr=stderr,
        )

        self.assertEqual(exit_code, 2)
        self.assertEqual(stdout.getvalue(), '')
        self.assertIn('Failed to parse scc output', stderr.getvalue())

    def test_arg_parser_rejects_negative_top(self):
        parser = complexity_lint.build_arg_parser()
        stderr = io.StringIO()
        with self.assertRaises(SystemExit) as ctx, \
                contextlib.redirect_stderr(stderr):
            parser.parse_args(['--top', '-1'])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn('--top must be >= 0', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
