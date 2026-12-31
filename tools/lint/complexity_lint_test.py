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
import posixpath
import re
import stat
import tempfile
import unittest

from tools.lint import complexity_lint

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')
_FAKE_REPO_ROOT = '/fake_repo'


def _write_executable(path, content):
    """Writes a small executable script (e.g. a fake `scc` stub)."""
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)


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
            'Max complexity 150 per file (exempted files capped by 25-point '
            'bucket) — file-level branch counts (Complexity) and '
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

    def test_formats_enforcement_after_tables_and_before_footer_with_ansi(self):
        files = (
            _metric('scripts/new.py', complexity=168),
            _metric('util/file_util.py', complexity=281),
            _metric('util/improved.py', complexity=240),
            _metric('util/clean.py', complexity=142),
            _metric('util/exempted.py', complexity=190),
        )
        report = complexity_lint.build_report(files, top=5)
        enforcement = complexity_lint.EnforcementResult(
            max_complexity=150,
            threshold_violations=(complexity_lint.ThresholdViolation(
                location='scripts/new.py',
                complexity=168,
                limit=150,
            ),),
            cap_violations=(complexity_lint.CapViolation(
                location='util/file_util.py',
                complexity=281,
                cap=275,
            ),),
            ratchet_updates=(complexity_lint.RatchetUpdate(
                location='util/improved.py',
                complexity=240,
                current_cap=275,
                new_cap=250,
            ),),
            removable_exemptions=(complexity_lint.RemovableExemption(
                location='util/clean.py',
                complexity=142,
                current_cap=175,
            ),),
            missing_exemptions=(complexity_lint.MissingExemption(
                location='scripts/deleted.py',
                current_cap=200,
            ),),
            exempted_count=1,
        )

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.1,
                                              use_color=False,
                                              enforcement=enforcement)
        colored = complexity_lint.format_report(report,
                                                elapsed_s=0.1,
                                                use_color=True,
                                                enforcement=enforcement)

        self.assertEqual(_ANSI_RE.sub('', colored), plain)
        self.assertIn(
            'COMPLEXITY VIOLATIONS (max 150 per file; exempted files capped '
            'by 25-point bucket):',
            plain,
        )
        self.assertIn(
            '  scripts/new.py: complexity 168 exceeds limit 150 (+18) — '
            'refactor to <= 150.',
            plain,
        )
        self.assertIn(
            '  util/file_util.py: complexity 281 exceeds cap 275 '
            '(+6) — reduce to <= 275 (do not raise EXEMPTED_FILES_BY_CAP).',
            plain,
        )
        self.assertIn(
            '  util/improved.py: complexity 240 improved below cap 275 — '
            'move from bucket 275 to bucket 250.',
            plain,
        )
        self.assertIn(
            '  util/clean.py: complexity 142 improved to <= 150 — '
            'remove from bucket 175.',
            plain,
        )
        self.assertIn(
            '  scripts/deleted.py: listed in bucket 200, but file was not '
            'found — remove from bucket 200.',
            plain,
        )

        top_idx = plain.index('TOP 5 MOST COMPLEX FILES')
        violations_idx = plain.index('COMPLEXITY VIOLATIONS')
        ratchet_idx = plain.index('EXEMPTION RATCHET UPDATES REQUIRED')
        footer = ('Checked 5 files, 2 failed, 3 ratchet updates required, '
                  '1 exempted (0.1s).')
        footer_idx = plain.index(footer)
        self.assertLess(top_idx, violations_idx)
        self.assertLess(violations_idx, ratchet_idx)
        self.assertLess(ratchet_idx, footer_idx)

        self.assertIn('\x1b[1;31mCOMPLEXITY VIOLATIONS', colored)
        self.assertIn('\x1b[31m168\x1b[0m', colored)
        self.assertIn('\x1b[31m281\x1b[0m', colored)
        self.assertIn('\x1b[1;33mEXEMPTION RATCHET UPDATES REQUIRED', colored)

    def test_formats_enforcement_footer_without_and_with_singular_ratchet(self):
        report = complexity_lint.build_report(
            (_metric('util/a.py', complexity=50),
             _metric('util/exempted.py', complexity=190)),
            top=5,
        )
        passing = complexity_lint.EnforcementResult(
            max_complexity=120,
            exempted_count=1,
        )
        single_ratchet = complexity_lint.EnforcementResult(
            max_complexity=150,
            removable_exemptions=(complexity_lint.RemovableExemption(
                location='util/a.py',
                complexity=50,
                current_cap=175,
            ),),
            exempted_count=1,
        )

        passing_plain = complexity_lint.format_report(report,
                                                      elapsed_s=0.1,
                                                      use_color=False,
                                                      enforcement=passing)
        ratchet_plain = complexity_lint.format_report(
            report,
            elapsed_s=0.2,
            use_color=False,
            enforcement=single_ratchet,
        )

        self.assertIn(
            'Max complexity 120 per file (exempted files capped by 25-point',
            passing_plain)
        self.assertNotIn('COMPLEXITY VIOLATIONS', passing_plain)
        self.assertNotIn('EXEMPTION RATCHET UPDATES REQUIRED', passing_plain)
        self.assertIn('Checked 2 files, 0 failed, 1 exempted (0.1s).',
                      passing_plain)
        self.assertNotIn('ratchet', passing_plain)

        self.assertNotIn('COMPLEXITY VIOLATIONS', ratchet_plain)
        self.assertIn('EXEMPTION RATCHET UPDATES REQUIRED', ratchet_plain)
        self.assertIn(
            'Checked 2 files, 0 failed, 1 ratchet update required, '
            '1 exempted (0.2s).',
            ratchet_plain,
        )

    def test_formats_empty_report_with_missing_exemption_and_ansi_parity(self):
        report = complexity_lint.build_report((), top=15)
        enforcement = complexity_lint.EnforcementResult(
            max_complexity=150,
            missing_exemptions=(complexity_lint.MissingExemption(
                location='util/gone.py',
                current_cap=200,
            ),),
        )

        plain = complexity_lint.format_report(report,
                                              elapsed_s=0.0,
                                              use_color=False,
                                              enforcement=enforcement)
        colored = complexity_lint.format_report(report,
                                                elapsed_s=0.0,
                                                use_color=True,
                                                enforcement=enforcement)

        self.assertEqual(_ANSI_RE.sub('', colored), plain)
        empty_idx = plain.index('No matching source files found.')
        ratchet_idx = plain.index('EXEMPTION RATCHET UPDATES REQUIRED')
        footer = ('Checked 0 files, 0 failed, 1 ratchet update required, '
                  '0 exempted (0.0s).')
        footer_idx = plain.index(footer)
        self.assertLess(empty_idx, ratchet_idx)
        self.assertLess(ratchet_idx, footer_idx)
        self.assertIn(
            '  util/gone.py: listed in bucket 200, but file was not found — '
            'remove from bucket 200.',
            plain,
        )


class ComplexityBucketAndExemptionsTest(unittest.TestCase):

    def test_complexity_bucket_exact_boundaries(self):
        cases = [
            (-5, 0),
            (0, 0),
            (1, 25),
            (25, 25),
            (26, 50),
            (150, 150),
            (151, 175),
            (174, 175),
            (175, 175),
            (176, 200),
            (200, 200),
            (201, 225),
            (581, 600),
        ]
        for score, expected in cases:
            with self.subTest(score=score):
                self.assertEqual(complexity_lint.complexity_bucket(score),
                                 expected)

    def test_complexity_bucket_supports_custom_bucket_size(self):
        self.assertEqual(complexity_lint.complexity_bucket(50, bucket_size=10),
                         50)
        self.assertEqual(complexity_lint.complexity_bucket(51, bucket_size=10),
                         60)

    def test_complexity_bucket_rejects_non_positive_bucket_size(self):
        for bad_size in (0, -25):
            with self.subTest(bucket_size=bad_size):
                with self.assertRaisesRegex(ValueError, 'positive'):
                    complexity_lint.complexity_bucket(160, bucket_size=bad_size)

    def test_build_exempted_files_flattens_valid_buckets_into_readonly_map(
            self):
        exemptions = complexity_lint._build_exempted_files({
            225: ('util/a.py',),
            175: ('scripts/b.py', 'util/c.py'),
        })

        self.assertEqual(
            dict(exemptions),
            {
                'util/a.py': 225,
                'scripts/b.py': 175,
                'util/c.py': 175,
            },
        )
        with self.assertRaises(TypeError):
            exemptions['util/d.py'] = 175  # type: ignore[index]

    def test_build_exempted_files_rejects_duplicate_paths(self):
        with self.assertRaisesRegex(ValueError, 'Duplicate exemption'):
            complexity_lint._build_exempted_files({
                200: ('util/dup.py',),
                175: ('util/dup.py',),
            })
        with self.assertRaisesRegex(ValueError, 'Duplicate exemption'):
            complexity_lint._build_exempted_files({
                175: ('util/dup.py', 'util/dup.py'),
            })

    def test_build_exempted_files_rejects_cap_at_or_below_max_complexity(self):
        for bad_cap in (150, 125):
            with self.subTest(cap=bad_cap):
                with self.assertRaisesRegex(ValueError, 'must exceed'):
                    complexity_lint._build_exempted_files(
                        {bad_cap: ('util/a.py',)})

    def test_build_exempted_files_rejects_cap_not_multiple_of_bucket_size(self):
        for bad_cap in (160, 176):
            with self.subTest(cap=bad_cap):
                with self.assertRaisesRegex(ValueError, 'multiple of'):
                    complexity_lint._build_exempted_files(
                        {bad_cap: ('util/a.py',)})

    def test_build_exempted_files_rejects_non_positive_bucket_size(self):
        for bad_size in (0, -25):
            with self.subTest(bucket_size=bad_size):
                with self.assertRaisesRegex(ValueError, 'positive'):
                    complexity_lint._build_exempted_files({175: ('util/a.py',)},
                                                          bucket_size=bad_size)

    def test_build_exempted_files_rejects_bare_string_bucket(self):
        with self.assertRaisesRegex(ValueError, 'missing trailing comma'):
            complexity_lint._build_exempted_files({175: 'util/a.py'})

    def test_build_exempted_files_rejects_non_normalized_paths(self):
        bad_paths = (
            './foo.py',
            r'a\b.py',
            '/abs.py',
            '../x.py',
            'a//b.py',
            'a/b/../c.py',
            'a/b/',
            '',
            '.',
        )
        for bad_path in bad_paths:
            with self.subTest(path=bad_path):
                with self.assertRaisesRegex(ValueError, 'normalized'):
                    complexity_lint._build_exempted_files({175: (bad_path,)})

    def test_live_exempted_files_invariants(self):
        by_cap = complexity_lint.EXEMPTED_FILES_BY_CAP
        caps = list(by_cap.keys())

        self.assertTrue(caps)
        self.assertEqual(caps, sorted(caps, reverse=True))

        seen_paths = set()
        total_entries = 0
        for cap, paths in by_cap.items():
            with self.subTest(cap=cap):
                self.assertTrue(paths)
                self.assertGreater(cap, complexity_lint.MAX_COMPLEXITY)
                self.assertEqual(cap % complexity_lint.BUCKET_SIZE, 0)
                self.assertEqual(list(paths), sorted(paths))
                for path in paths:
                    self.assertNotIn('\\', path)
                    self.assertFalse(path.startswith('/'))
                    self.assertNotIn(path.split('/', 1)[0], ('.', '..'))
                    self.assertEqual(posixpath.normpath(path), path)
                    self.assertNotIn(path, seen_paths)
                    self.assertEqual(complexity_lint.EXEMPTED_FILES[path], cap)
                    seen_paths.add(path)
                total_entries += len(paths)

        self.assertEqual(total_entries, len(complexity_lint.EXEMPTED_FILES))

    def test_expected_scc_version_matches_ci_install_script(self):
        install_script = os.path.join(
            os.path.dirname(os.path.realpath(complexity_lint.__file__)),
            'install_scc_ci.sh',
        )
        with open(install_script, encoding='utf-8') as f:
            content = f.read()

        expected_line = (
            f'SCC_VERSION="v{complexity_lint.EXPECTED_SCC_VERSION}"')
        self.assertIn(expected_line, content)
        match = re.search(r'^SCC_VERSION="v([^"]+)"$', content, re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), complexity_lint.EXPECTED_SCC_VERSION)


class EvaluateComplexityTest(unittest.TestCase):

    def test_default_limit_boundary_150_passes_and_151_fails(self):
        files = (
            _metric('util/at_limit.py', complexity=150),
            _metric('util/over_limit.py', complexity=151),
        )

        result = complexity_lint.evaluate_complexity(
            files,
            exemptions={},
            repo_root=_FAKE_REPO_ROOT,
        )

        self.assertEqual(
            result,
            complexity_lint.EnforcementResult(
                max_complexity=150,
                threshold_violations=(complexity_lint.ThresholdViolation(
                    location='util/over_limit.py',
                    complexity=151,
                    limit=150,
                ),),
                exempted_count=0,
            ),
        )
        self.assertTrue(result.has_violations)
        self.assertFalse(result.has_ratchet_issues)
        self.assertTrue(result.has_failures)
        self.assertEqual(result.failed_count, 1)
        self.assertEqual(result.ratchet_count, 0)

    def test_exempted_cap_boundaries_pass_cap_violation_ratchet_and_removable(
            self):
        exemptions = {
            'util/at_floor.py': 200,
            'util/at_cap.py': 200,
            'util/over_cap.py': 200,
            'util/one_bucket_down.py': 200,
            'util/lowest_ratchet.py': 200,
            'util/at_default_limit.py': 200,
            'util/zero_complexity.py': 200,
        }
        files = (
            _metric('util/at_floor.py', complexity=176),
            _metric('util/at_cap.py', complexity=200),
            _metric('util/over_cap.py', complexity=201),
            _metric('util/one_bucket_down.py', complexity=175),
            _metric('util/lowest_ratchet.py', complexity=151),
            _metric('util/at_default_limit.py', complexity=150),
            _metric('util/zero_complexity.py', complexity=0),
        )

        result = complexity_lint.evaluate_complexity(
            files,
            exemptions=exemptions,
            repo_root=_FAKE_REPO_ROOT,
        )

        self.assertEqual(
            result,
            complexity_lint.EnforcementResult(
                max_complexity=150,
                cap_violations=(complexity_lint.CapViolation(
                    location='util/over_cap.py',
                    complexity=201,
                    cap=200,
                ),),
                ratchet_updates=(
                    complexity_lint.RatchetUpdate(
                        location='util/lowest_ratchet.py',
                        complexity=151,
                        current_cap=200,
                        new_cap=175,
                    ),
                    complexity_lint.RatchetUpdate(
                        location='util/one_bucket_down.py',
                        complexity=175,
                        current_cap=200,
                        new_cap=175,
                    ),
                ),
                removable_exemptions=(
                    complexity_lint.RemovableExemption(
                        location='util/at_default_limit.py',
                        complexity=150,
                        current_cap=200,
                    ),
                    complexity_lint.RemovableExemption(
                        location='util/zero_complexity.py',
                        complexity=0,
                        current_cap=200,
                    ),
                ),
                exempted_count=2,
            ),
        )
        self.assertEqual(result.failed_count, 1)
        self.assertEqual(result.ratchet_count, 4)

    def test_enforces_limit_on_test_files_and_non_python_languages(self):
        files = (
            _metric('tools/lint/big_test.py', language='Python',
                    complexity=151),
            _metric('tools/lint/test_big.py', language='Python',
                    complexity=160),
            _metric('util/writer/big_test.go', language='Go', complexity=170),
            _metric('util/writer/main.go', language='Go', complexity=155),
            _metric('scripts/run.sh', language='Shell', complexity=152),
            _metric('scripts/model.R', language='R', complexity=153),
            _metric('infra/main.tf', language='Terraform', complexity=154),
        )

        result = complexity_lint.evaluate_complexity(
            files,
            exemptions={},
            repo_root=_FAKE_REPO_ROOT,
        )

        self.assertEqual(
            [v.location for v in result.threshold_violations],
            [
                'infra/main.tf',
                'scripts/model.R',
                'scripts/run.sh',
                'tools/lint/big_test.py',
                'tools/lint/test_big.py',
                'util/writer/big_test.go',
                'util/writer/main.go',
            ],
        )

    def test_missing_exemptions_scoped_by_target_roots_not_string_prefix(self):
        exemptions = {
            'util/present.py': 200,
            'util/deleted.py': 175,
            'util_extra/sibling.py': 200,
            'scripts/other.py': 225,
        }
        files = (_metric('util/present.py', complexity=180),)

        result = complexity_lint.evaluate_complexity(
            files,
            exemptions=exemptions,
            repo_root=_FAKE_REPO_ROOT,
            target_roots=(os.path.join(_FAKE_REPO_ROOT, 'util'),),
        )

        self.assertEqual(
            result.missing_exemptions,
            (complexity_lint.MissingExemption(
                location='util/deleted.py',
                current_cap=175,
            ),),
        )
        self.assertEqual(result.exempted_count, 1)
        self.assertFalse(result.has_violations)
        self.assertTrue(result.has_ratchet_issues)

    def test_missing_exemptions_for_exact_file_target_ignores_siblings(self):
        exemptions = {
            'util/target.py': 175,
            'util/target.py.bak': 175,
            'util/sibling.py': 200,
        }

        result = complexity_lint.evaluate_complexity(
            (),
            exemptions=exemptions,
            repo_root=_FAKE_REPO_ROOT,
            target_roots=(os.path.join(_FAKE_REPO_ROOT, 'util', 'target.py'),),
        )

        self.assertEqual(
            result.missing_exemptions,
            (complexity_lint.MissingExemption(
                location='util/target.py',
                current_cap=175,
            ),),
        )

    def test_empty_files_still_catches_all_missing_exemptions_in_scope(self):
        exemptions = {
            'scripts/z.py': 250,
            'util/a.py': 175,
        }

        result = complexity_lint.evaluate_complexity(
            (),
            exemptions=exemptions,
            repo_root=_FAKE_REPO_ROOT,
        )

        self.assertEqual(
            result.missing_exemptions,
            (
                complexity_lint.MissingExemption(location='scripts/z.py',
                                                 current_cap=250),
                complexity_lint.MissingExemption(location='util/a.py',
                                                 current_cap=175),
            ),
        )
        self.assertTrue(result.has_failures)


class NormalizeRepoLocationTest(unittest.TestCase):

    def test_resolves_subdirectory_parent_traversal_and_absolute_paths(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = os.path.join(tmp_dir, 'repo')
            sub_dir = os.path.join(repo_root, 'tools', 'lint')
            os.makedirs(sub_dir)

            self.assertEqual(
                complexity_lint.normalize_repo_location(
                    './provenance_mcf_lint.py',
                    repo_root=repo_root,
                    cwd=sub_dir,
                ),
                'tools/lint/provenance_mcf_lint.py',
            )
            self.assertEqual(
                complexity_lint.normalize_repo_location(
                    '../../util/file_util.py',
                    repo_root=repo_root,
                    cwd=sub_dir,
                ),
                'util/file_util.py',
            )
            self.assertEqual(
                complexity_lint.normalize_repo_location(
                    os.path.join(repo_root, 'util', 'file_util.py'),
                    repo_root=repo_root,
                    cwd=tmp_dir,
                ),
                'util/file_util.py',
            )

    def test_leaves_paths_outside_repo_and_sibling_prefix_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = os.path.join(tmp_dir, 'repo')
            sibling_root = os.path.join(tmp_dir, 'repo_other')
            os.makedirs(repo_root)
            os.makedirs(sibling_root)
            sibling_file = os.path.join(sibling_root, 'script.py')

            self.assertEqual(
                complexity_lint.normalize_repo_location(
                    sibling_file,
                    repo_root=repo_root,
                    cwd=repo_root,
                ),
                sibling_file,
            )
            self.assertEqual(
                complexity_lint.normalize_repo_location(
                    '../repo_other/script.py',
                    repo_root=repo_root,
                    cwd=repo_root,
                ),
                '../repo_other/script.py',
            )


class SccVersionTest(unittest.TestCase):

    def test_parse_scc_version_extracts_semver_and_rejects_unparseable(self):
        cases = [
            ('scc version 4.1.0\n', '4.1.0'),
            ('v3.5.0', '3.5.0'),
            ('scc version 4.2.0-rc.1\n', '4.2.0-rc.1'),
            ('4.2.0+build.7', '4.2.0+build.7'),
            ('4.1.0-rc.1+build.7', '4.1.0-rc.1+build.7'),
            ('4.1.0.1', None),
            ('4.1.0_dev', None),
            ('', None),
            ('scc version unknown', None),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(complexity_lint.parse_scc_version(raw),
                                 expected)

    def test_format_version_warning_returns_none_when_none_or_matching(self):
        self.assertIsNone(complexity_lint.format_version_warning(None))
        self.assertIsNone(
            complexity_lint.format_version_warning(
                complexity_lint.EXPECTED_SCC_VERSION))
        self.assertIsNone(
            complexity_lint.format_version_warning('4.2.0',
                                                   expected_version='4.2.0'))

    def test_format_version_warning_formats_mismatch_with_release_url(self):
        warning = complexity_lint.format_version_warning(
            '3.5.0', expected_version='4.1.0')

        self.assertEqual(
            warning,
            'WARNING: Installed scc version is 3.5.0, but CI pins 4.1.0; '
            'complexity scores may differ slightly. Install v4.1.0: '
            'https://github.com/boyter/scc/releases/tag/v4.1.0',
        )

    def test_get_scc_version_parses_stdout_and_stderr_fallback(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            stdout_stub = os.path.join(tmp_dir, 'scc_stdout')
            _write_executable(stdout_stub,
                              '#!/bin/sh\necho "scc version 4.1.0"\n')
            stderr_stub = os.path.join(tmp_dir, 'scc_stderr')
            _write_executable(stderr_stub,
                              '#!/bin/sh\necho "scc version 3.5.0" >&2\n')

            self.assertEqual(complexity_lint.get_scc_version(stdout_stub),
                             '4.1.0')
            self.assertEqual(complexity_lint.get_scc_version(stderr_stub),
                             '3.5.0')

    def test_get_scc_version_falls_back_to_stderr_when_stdout_is_whitespace(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            stub = os.path.join(tmp_dir, 'scc_whitespace_stdout')
            _write_executable(
                stub,
                '#!/bin/sh\necho ""\necho "scc version 3.5.0" >&2\n',
            )

            self.assertEqual(complexity_lint.get_scc_version(stub), '3.5.0')

    def test_get_scc_version_returns_none_on_error_missing_or_timeout(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            failing_stub = os.path.join(tmp_dir, 'scc_fail')
            _write_executable(failing_stub, '#!/bin/sh\nexit 1\n')
            slow_stub = os.path.join(tmp_dir, 'scc_slow')
            _write_executable(slow_stub, '#!/bin/sh\nexec sleep 5\n')

            self.assertIsNone(complexity_lint.get_scc_version(failing_stub))
            self.assertIsNone(
                complexity_lint.get_scc_version(slow_stub, timeout_s=0.05))
        self.assertIsNone(
            complexity_lint.get_scc_version(
                'nonexistent-scc-binary-for-unit-test'))

    def test_run_scc_populates_scc_version_on_success(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            stub = os.path.join(tmp_dir, 'scc_stub')
            _write_executable(
                stub,
                '#!/bin/sh\n'
                'if [ "$1" = "--version" ]; then\n'
                '  echo "scc version 4.1.0"\n'
                'else\n'
                '  echo "[]"\n'
                'fi\n',
            )

            result = complexity_lint.run_scc(['.'], scc_bin=stub)

        self.assertEqual(
            result,
            complexity_lint.SccSuccess(raw_json='[]\n', scc_version='4.1.0'),
        )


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
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={},
        )

        self.assertEqual(exit_code, 0)
        self.assertEqual(seen_calls, [(('tools/lint/',), 'scc')])
        self.assertEqual(stderr.getvalue(), '')
        self.assertNotIn('\x1b', stdout.getvalue())
        self.assertIn('tools/lint/sample.py', stdout.getvalue())
        self.assertIn('Checked 1 files, 0 failed, 0 exempted (0.3s).',
                      stdout.getvalue())

    def test_returns_1_with_error_guidance_on_complexity_violations(self):
        raw = _make_scc_json({
            'Python': [
                {
                    'location': 'scripts/new.py',
                    'code': 200,
                    'complexity': 168,
                    'cognitive': 250,
                },
                {
                    'location': 'util/exempted.py',
                    'code': 300,
                    'complexity': 205,
                    'cognitive': 400,
                },
            ],
        })
        stdout = _FakeTtyStream(is_tty=False)
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            scc_runner=lambda _t, _b: complexity_lint.SccSuccess(
                raw_json=raw,
                scc_version=complexity_lint.EXPECTED_SCC_VERSION,
            ),
            stdout=stdout,
            stderr=stderr,
            env={},
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={'util/exempted.py': 200},
        )

        self.assertEqual(exit_code, 1)
        self.assertIn('COMPLEXITY VIOLATIONS', stdout.getvalue())
        self.assertNotIn('EXEMPTION RATCHET UPDATES REQUIRED',
                         stdout.getvalue())
        self.assertIn('scripts/new.py: complexity 168 exceeds limit 150',
                      stdout.getvalue())
        self.assertIn(
            'util/exempted.py: complexity 205 exceeds cap 200',
            stdout.getvalue(),
        )
        self.assertIn(
            'ERROR: Code complexity exceeded the limit (max 150 per file, or '
            'the 25-point bucket cap in EXEMPTED_FILES_BY_CAP).',
            stderr.getvalue(),
        )
        self.assertIn('tools/lint/README.md', stderr.getvalue())
        self.assertNotIn('ERROR: Update EXEMPTED_FILES_BY_CAP',
                         stderr.getvalue())

    def test_returns_1_with_ratchet_guidance_on_ratchet_only_issues(self):
        raw = _make_scc_json({
            'Python': [{
                'location': 'util/improved.py',
                'code': 200,
                'complexity': 170,
                'cognitive': 210,
            }],
        })
        stdout = _FakeTtyStream(is_tty=False)
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            scc_runner=lambda _t, _b: complexity_lint.SccSuccess(
                raw_json=raw,
                scc_version=complexity_lint.EXPECTED_SCC_VERSION,
            ),
            stdout=stdout,
            stderr=stderr,
            env={},
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={
                'util/improved.py': 200,
                'util/deleted.py': 175,
            },
        )

        self.assertEqual(exit_code, 1)
        self.assertNotIn('COMPLEXITY VIOLATIONS', stdout.getvalue())
        self.assertIn('EXEMPTION RATCHET UPDATES REQUIRED', stdout.getvalue())
        self.assertIn('move from bucket 200 to bucket 175', stdout.getvalue())
        self.assertIn('util/deleted.py: listed in bucket 175',
                      stdout.getvalue())
        self.assertIn('ERROR: Update EXEMPTED_FILES_BY_CAP', stderr.getvalue())
        self.assertIn('tools/lint/README.md', stderr.getvalue())
        self.assertNotIn('ERROR: Code complexity exceeded the limit',
                         stderr.getvalue())

    def test_returns_1_with_both_errors_when_violations_and_ratchets_occur(
            self):
        raw = _make_scc_json({
            'Python': [
                {
                    'location': 'scripts/new.py',
                    'code': 200,
                    'complexity': 155,
                    'cognitive': 210,
                },
                {
                    'location': 'util/fixed.py',
                    'code': 100,
                    'complexity': 90,
                    'cognitive': 110,
                },
            ],
        })
        stdout = _FakeTtyStream(is_tty=False)
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            scc_runner=lambda _t, _b: complexity_lint.SccSuccess(
                raw_json=raw,
                scc_version=complexity_lint.EXPECTED_SCC_VERSION,
            ),
            stdout=stdout,
            stderr=stderr,
            env={},
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={'util/fixed.py': 175},
        )

        self.assertEqual(exit_code, 1)
        self.assertIn('ERROR: Code complexity exceeded the limit',
                      stderr.getvalue())
        self.assertIn('ERROR: Update EXEMPTED_FILES_BY_CAP', stderr.getvalue())

    def test_enforces_test_file_violation_when_top_zero_and_tests_excluded(
            self):
        raw = _make_scc_json({
            'Python': [{
                'location': 'tools/lint/over_limit_test.py',
                'code': 300,
                'complexity': 165,
                'cognitive': 240,
            }],
        })
        stdout = _FakeTtyStream(is_tty=False)
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            top=0,
            include_tests=False,
            scc_runner=lambda _t, _b: complexity_lint.SccSuccess(
                raw_json=raw,
                scc_version=complexity_lint.EXPECTED_SCC_VERSION,
            ),
            stdout=stdout,
            stderr=stderr,
            env={},
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={},
        )

        self.assertEqual(exit_code, 1)
        self.assertNotIn('MOST COMPLEX FILES', stdout.getvalue())
        self.assertIn('COMPLEXITY VIOLATIONS', stdout.getvalue())
        self.assertIn(
            'tools/lint/over_limit_test.py: complexity 165 exceeds limit 150',
            stdout.getvalue(),
        )
        self.assertIn('ERROR: Code complexity exceeded the limit',
                      stderr.getvalue())

    def test_run_normalizes_subdirectory_cwd_and_scopes_exemptions(self):
        raw = _make_scc_json({
            'Python': [{
                'location': './provenance_mcf_lint.py',
                'code': 400,
                'complexity': 190,
                'cognitive': 300,
            }],
        })
        with tempfile.TemporaryDirectory() as tmp_dir:
            sub_dir = os.path.join(tmp_dir, 'tools', 'lint')
            os.makedirs(sub_dir)
            stdout = _FakeTtyStream(is_tty=False)
            stderr = io.StringIO()

            exit_code = complexity_lint.run(
                ['.'],
                scc_runner=lambda _t, _b: complexity_lint.SccSuccess(
                    raw_json=raw,
                    scc_version=complexity_lint.EXPECTED_SCC_VERSION,
                ),
                stdout=stdout,
                stderr=stderr,
                env={},
                repo_root=tmp_dir,
                cwd=sub_dir,
                exemptions={
                    'tools/lint/provenance_mcf_lint.py': 200,
                    'util/file_util.py': 275,
                },
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(stderr.getvalue(), '')
        self.assertIn('tools/lint/provenance_mcf_lint.py', stdout.getvalue())
        self.assertIn('Checked 1 files, 0 failed, 1 exempted',
                      stdout.getvalue())

    def test_version_mismatch_warns_without_blocking_passing_run(self):
        raw = _make_scc_json({
            'Python': [{
                'location': 'util/ok.py',
                'code': 50,
                'complexity': 20,
                'cognitive': 30,
            }],
        })
        stdout = _FakeTtyStream(is_tty=False)
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            scc_runner=lambda _t, _b: complexity_lint.SccSuccess(
                raw_json=raw, scc_version='3.5.0'),
            stdout=stdout,
            stderr=stderr,
            env={},
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={},
        )

        self.assertEqual(exit_code, 0)
        self.assertIn('WARNING: Installed scc version is 3.5.0',
                      stderr.getvalue())
        self.assertIn(complexity_lint.EXPECTED_SCC_VERSION, stderr.getvalue())
        self.assertNotIn('ERROR:', stderr.getvalue())

    def test_version_mismatch_warns_alongside_error_on_failing_run(self):
        raw = _make_scc_json({
            'Python': [{
                'location': 'util/too_complex.py',
                'code': 300,
                'complexity': 170,
                'cognitive': 250,
            }],
        })
        stdout = _FakeTtyStream(is_tty=False)
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            scc_runner=lambda _t, _b: complexity_lint.SccSuccess(
                raw_json=raw, scc_version='3.5.0'),
            stdout=stdout,
            stderr=stderr,
            env={},
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={},
        )

        self.assertEqual(exit_code, 1)
        self.assertIn('WARNING: Installed scc version is 3.5.0',
                      stderr.getvalue())
        self.assertIn('ERROR: Code complexity exceeded the limit',
                      stderr.getvalue())

    def test_matching_scc_version_emits_no_warning(self):
        raw = _make_scc_json({
            'Python': [{
                'location': 'util/ok.py',
                'code': 50,
                'complexity': 20,
                'cognitive': 30,
            }],
        })
        stdout = _FakeTtyStream(is_tty=False)
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            scc_runner=lambda _t, _b: complexity_lint.SccSuccess(
                raw_json=raw,
                scc_version=complexity_lint.EXPECTED_SCC_VERSION,
            ),
            stdout=stdout,
            stderr=stderr,
            env={},
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={},
        )

        self.assertEqual(exit_code, 0)
        self.assertEqual(stderr.getvalue(), '')

    def test_returns_127_when_scc_is_missing(self):
        stdout = io.StringIO()
        stderr = io.StringIO()

        exit_code = complexity_lint.run(
            ['.'],
            scc_bin='nonexistent-scc-binary-for-unit-test',
            stdout=stdout,
            stderr=stderr,
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={},
        )

        self.assertEqual(exit_code, 127)
        self.assertEqual(stdout.getvalue(), '')
        self.assertIn(complexity_lint.SCC_INSTALL_URL, stderr.getvalue())

    def test_returns_2_when_scc_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            fake_scc = os.path.join(tmp_dir, 'fake_scc')
            _write_executable(
                fake_scc,
                '#!/bin/sh\necho "boom from scc" >&2\nexit 3\n',
            )

            stdout = io.StringIO()
            stderr = io.StringIO()
            exit_code = complexity_lint.run(
                ['.'],
                scc_bin=fake_scc,
                stdout=stdout,
                stderr=stderr,
                repo_root=_FAKE_REPO_ROOT,
                cwd=_FAKE_REPO_ROOT,
                exemptions={},
            )

        self.assertEqual(exit_code, 2)
        self.assertEqual(stdout.getvalue(), '')
        self.assertIn('exit code 3', stderr.getvalue())
        self.assertIn('boom from scc', stderr.getvalue())

    def test_run_scc_returns_failed_on_timeout(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            slow_scc = os.path.join(tmp_dir, 'slow_scc')
            _write_executable(slow_scc, '#!/bin/sh\nexec sleep 5\n')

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
            repo_root=_FAKE_REPO_ROOT,
            cwd=_FAKE_REPO_ROOT,
            exemptions={},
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
