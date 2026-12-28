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
"""Reports lexical code complexity across the repo using `scc`.

This check runs in Phase 1 informational mode (always exits 0 on success). It
invokes `scc` once in JSON mode and prints three Markdown-formatted tables:
  - Summary by language (Files, Code Lines, Total Complexity, Cognitive,
    Complexity / 100 Lines).
  - Python non-test complexity distribution across five non-overlapping severity
    bands (Critical > 300, Very High 201-300, High 151-200, Elevated 101-150,
    OK <= 100).
  - Top N most complex files (excluding test files by default) with severity
    levels and full untruncated paths.

Metrics are lexical, file-level estimates computed by `scc` (branching
complexity and indentation-weighted cognitive complexity), not AST-based
per-function McCabe cyclomatic complexity.

Usage (from the repo root):
  python3 tools/lint/complexity_lint.py
  python3 tools/lint/complexity_lint.py util/ tools/lint/
  python3 tools/lint/complexity_lint.py --top 25 --include-tests --color never
"""

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
import itertools
import json
import os
import re
import subprocess
import sys
import time
from typing import Literal, TextIO, assert_never

SCC_INSTALL_URL = 'https://github.com/boyter/scc#install'

INCLUDE_EXTENSIONS: tuple[str, ...] = ('py', 'go', 'sh', 'R', 'r', 'tf')
NOT_MATCH_PATTERN = r'_pb2\.py$'
EXCLUDED_DIRS: tuple[str, ...] = (
    '.git',
    '.env',
    '.venv',
    'venv',
    'node_modules',
    '__pycache__',
    '.ruff_cache',
    'scratch',
    'tmp',
    'lib',
    'bin',
    'dc_generated',
    'test_data',
    'testdata',
)

DEFAULT_TOP = 15
SCC_TIMEOUT_SECONDS = 120

EXIT_OK = 0
EXIT_SCC_ERROR = 2
EXIT_SCC_MISSING = 127

ColorMode = Literal['auto', 'always', 'never']
Align = Literal['left', 'right']

_ANSI_RESET = '\x1b[0m'
_STYLE_BOLD = '1'
_STYLE_DIM = '2'
_STYLE_RED_BOLD = '1;31'
_STYLE_RED = '31'
_STYLE_YELLOW = '33'
_STYLE_CYAN = '36'
_STYLE_GREEN = '32'

_METRIC_KEYS: tuple[str, ...] = ('Lines', 'Code', 'Complexity', 'Cognitive')

_LEADING_DOT_SLASH_RE = re.compile(r'^(?:\./)+')
_PYTHON_TEST_RE = re.compile(r'(?:^|/)(?:test_[^/]*\.py|[^/]*_test\.py)$')
_ANY_TEST_RE = re.compile(r'(?:^|/)(?:test_[^/]*\.py|[^/]*_test\.(?:py|go))$')

_TOP_SCOPE_LABELS: Mapping[bool, str] = {
    True: 'INCLUDING TEST FILES',
    False: 'EXCLUDING TEST FILES',
}

_FILE_NOUNS: Mapping[bool, str] = {
    True: 'FILE',
    False: 'FILES',
}

_ALIGN_CELL: Mapping[Align, Callable[[str, str], str]] = {
    'left': lambda styled, pad: styled + pad,
    'right': lambda styled, pad: pad + styled,
}


@dataclass(frozen=True, slots=True)
class ComplexityBand:
    """Definition of one non-overlapping complexity severity band."""

    label: str
    range_label: str
    min_exclusive: int | None
    style: str


COMPLEXITY_BANDS: tuple[ComplexityBand, ...] = (
    ComplexityBand('Critical', '> 300', 300, _STYLE_RED_BOLD),
    ComplexityBand('Very High', '201 - 300', 200, _STYLE_RED),
    ComplexityBand('High', '151 - 200', 150, _STYLE_YELLOW),
    ComplexityBand('Elevated', '101 - 150', 100, _STYLE_CYAN),
    ComplexityBand('OK', '<= 100', None, _STYLE_GREEN),
)


@dataclass(frozen=True, slots=True)
class FileMetrics:
    """Complexity metrics for a single source file."""

    language: str
    location: str
    lines: int
    code: int
    complexity: int
    cognitive: int


@dataclass(frozen=True, slots=True)
class LanguageSummary:
    """Aggregated complexity metrics for one language (or the grand total)."""

    language: str
    files: int
    lines: int
    code: int
    complexity: int
    cognitive: int


@dataclass(frozen=True, slots=True)
class BandCount:
    """Count of non-test Python files in one non-overlapping complexity band."""

    band: ComplexityBand
    count: int


@dataclass(frozen=True, slots=True)
class ComplexityReport:
    """Computed complexity report ready for rendering."""

    languages: tuple[LanguageSummary, ...]
    total: LanguageSummary
    python_distribution: tuple[BandCount, ...]
    python_non_test_files: int
    top_offenders: tuple[FileMetrics, ...]
    total_files: int
    include_tests: bool
    top_limit: int


@dataclass(frozen=True, slots=True)
class SccSuccess:
    """Successful `scc` execution returning raw JSON stdout."""

    raw_json: str


@dataclass(frozen=True, slots=True)
class SccMissing:
    """The configured `scc` binary could not be found."""

    scc_bin: str


@dataclass(frozen=True, slots=True)
class SccFailed:
    """The `scc` command exited with a non-zero status or OS error."""

    returncode: int
    stderr: str


SccResult = SccSuccess | SccMissing | SccFailed


@dataclass(frozen=True, slots=True)
class ParsedFiles:
    """Successfully parsed per-file metrics from `scc` JSON output."""

    files: tuple[FileMetrics, ...]


@dataclass(frozen=True, slots=True)
class ParseError:
    """Malformed or unexpected JSON payload from `scc`."""

    reason: str


ParseResult = ParsedFiles | ParseError


def build_scc_command(targets: Sequence[str],
                      scc_bin: str = 'scc') -> tuple[str, ...]:
    """Builds the `scc` CLI command tuple for the given target paths."""
    return (
        scc_bin,
        '--by-file',
        '--cognitive',
        '--format',
        'json',
        '--include-ext',
        ','.join(INCLUDE_EXTENSIONS),
        '--not-match',
        NOT_MATCH_PATTERN,
        '--exclude-dir',
        ','.join(EXCLUDED_DIRS),
        '--',
        *(targets or ('.',)),
    )


def normalize_location(location: str) -> str:
    """Normalizes path separators and strips leading `./` prefixes."""
    return _LEADING_DOT_SLASH_RE.sub('', location.replace('\\', '/'))


def is_python_test_file(location: str) -> bool:
    """Returns whether `location` matches Python test naming conventions."""
    return bool(_PYTHON_TEST_RE.search(location.replace('\\', '/')))


def is_test_file(location: str) -> bool:
    """Returns whether `location` is a Python or Go test file."""
    return bool(_ANY_TEST_RE.search(location.replace('\\', '/')))


def complexity_per_100_loc(complexity: int, code: int) -> float:
    """Returns complexity per 100 lines of code, or 0.0 when code is 0."""
    if code <= 0:
        return 0.0
    return (complexity * 100.0) / code


def _classify_band(complexity: int) -> ComplexityBand:
    for band in COMPLEXITY_BANDS:
        if band.min_exclusive is None or complexity > band.min_exclusive:
            return band
    return COMPLEXITY_BANDS[-1]


def complexity_level(complexity: int) -> str:
    """Returns the severity level label for a file's complexity score."""
    return _classify_band(complexity).label


def _require_int(value: object, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'missing or non-integer metrics for {location!r}')
    return value


def _parse_file_entry(entry: object, fallback_lang: str) -> FileMetrics:
    if not isinstance(entry, dict):
        raise ValueError('expected file object in scc JSON')
    language = entry.get('Language') or fallback_lang
    raw_location = entry.get('Location') or entry.get('Filename')
    if not isinstance(language, str) or not isinstance(raw_location, str):
        raise ValueError('missing Language or Location in scc file entry')
    if not language or not raw_location:
        raise ValueError('empty Language or Location in scc file entry')
    lines, code, complexity, cognitive = (
        _require_int(entry.get(key), raw_location) for key in _METRIC_KEYS)
    return FileMetrics(
        language=language,
        location=normalize_location(raw_location),
        lines=lines,
        code=code,
        complexity=complexity,
        cognitive=cognitive,
    )


def parse_scc_json(raw_json: str) -> ParseResult:
    """Parses `scc --by-file --cognitive --format json` output."""
    try:
        payload = json.loads(raw_json)
        if not isinstance(payload, list):
            raise ValueError(f'expected top-level JSON list from scc, '
                             f'got {type(payload).__name__}')
        files: list[FileMetrics] = []
        for lang_entry in payload:
            if not isinstance(lang_entry, dict):
                raise ValueError('expected language object in scc JSON')
            lang_name = lang_entry.get('Name') or ''
            raw_files = lang_entry.get('Files')
            if raw_files is None:
                continue
            if not isinstance(lang_name, str) or not isinstance(
                    raw_files, list):
                raise ValueError('invalid Name or Files field in scc JSON')
            files.extend(
                map(partial(_parse_file_entry, fallback_lang=lang_name),
                    raw_files))
        return ParsedFiles(files=tuple(files))
    except json.JSONDecodeError as exc:
        return ParseError(f'invalid JSON from scc: {exc}')
    except ValueError as exc:
        return ParseError(str(exc))


def summarize_languages(
    files: Sequence[FileMetrics],
) -> tuple[tuple[LanguageSummary, ...], LanguageSummary]:
    """Aggregates per-file metrics into sorted language rows and a Total row."""
    by_lang: dict[str, list[int]] = {}
    grand = [0, 0, 0, 0, 0]
    for item in files:
        acc = by_lang.setdefault(item.language, [0, 0, 0, 0, 0])
        for target in (acc, grand):
            target[0] += 1
            target[1] += item.lines
            target[2] += item.code
            target[3] += item.complexity
            target[4] += item.cognitive

    summaries = sorted(
        (LanguageSummary(lang, *vals) for lang, vals in by_lang.items()),
        key=lambda s: (-s.complexity, -s.code, s.language),
    )
    return tuple(summaries), LanguageSummary('Total', *grand)


def compute_python_distribution(
    files: Sequence[FileMetrics],) -> tuple[tuple[BandCount, ...], int]:
    """Counts non-test Python files across non-overlapping complexity bands."""
    counts = {band.label: 0 for band in COMPLEXITY_BANDS}
    total = 0
    for item in files:
        if item.language == 'Python' and not is_python_test_file(item.location):
            counts[_classify_band(item.complexity).label] += 1
            total += 1
    return tuple(
        BandCount(band, counts[band.label]) for band in COMPLEXITY_BANDS), total


def select_top_offenders(
    files: Sequence[FileMetrics],
    *,
    top: int = DEFAULT_TOP,
    include_tests: bool = False,
) -> tuple[FileMetrics, ...]:
    """Selects the top N files by complexity, cognitive, code, and location."""
    candidates: Sequence[FileMetrics] = files
    if not include_tests:
        candidates = [f for f in files if not is_test_file(f.location)]
    ranked = sorted(
        candidates,
        key=lambda f: (-f.complexity, -f.cognitive, -f.code, f.location),
    )
    return tuple(ranked[:max(0, top)])


def build_report(
    files: Sequence[FileMetrics],
    *,
    top: int = DEFAULT_TOP,
    include_tests: bool = False,
) -> ComplexityReport:
    """Builds the complete immutable ComplexityReport from parsed file metrics."""
    languages, total = summarize_languages(files)
    python_distribution, python_non_test_files = compute_python_distribution(
        files)
    top_offenders = select_top_offenders(files,
                                         top=top,
                                         include_tests=include_tests)
    return ComplexityReport(
        languages=languages,
        total=total,
        python_distribution=python_distribution,
        python_non_test_files=python_non_test_files,
        top_offenders=top_offenders,
        total_files=total.files,
        include_tests=include_tests,
        top_limit=top,
    )


def resolve_color_enabled(
    mode: ColorMode,
    *,
    is_tty: bool,
    env: Mapping[str, str],
) -> bool:
    """Determines whether ANSI color output should be enabled."""
    if mode != 'auto':
        return mode == 'always'
    if env.get('NO_COLOR'):
        return False
    if (env.get('FORCE_COLOR', '') not in ('', '0') or
            env.get('CLICOLOR_FORCE', '') not in ('', '0')):
        return True
    if env.get('TERM') == 'dumb':
        return False
    return is_tty


def _style(text: str, code: str, *, use_color: bool) -> str:
    if use_color and code:
        return f'\x1b[{code}m{text}{_ANSI_RESET}'
    return text


def _format_markdown_row(
    cells: Sequence[tuple[str, str]],
    widths: Sequence[int],
    alignments: Sequence[Align],
    *,
    use_color: bool,
) -> str:
    pipe = _style('|', _STYLE_DIM, use_color=use_color)
    parts = [
        _ALIGN_CELL[align](
            _style(text, code, use_color=use_color),
            ' ' * (width - len(text)),
        ) for (text, code), width, align in zip(cells, widths, alignments)
    ]
    return f'{pipe} ' + f' {pipe} '.join(parts) + f' {pipe}'


def _render_markdown_section(
        title: str,
        headers: Sequence[str],
        rows: Sequence[Sequence[tuple[str, str]]],
        alignments: Sequence[Align],
        *,
        use_color: bool,
        footer_rows: Sequence[Sequence[tuple[str, str]]] = (),
) -> list[str]:
    header_cells = tuple(zip(headers, itertools.repeat(_STYLE_BOLD)))
    widths = tuple(
        max(len(cell[0])
            for cell in col)
        for col in zip(header_cells, *rows, *footer_rows))
    table_width = sum(widths) + 3 * len(widths) + 1
    rule = _style('=' * max(len(title), table_width),
                  _STYLE_DIM,
                  use_color=use_color)
    sep_plain = '|' + '|'.join('-' * (w + 2) for w in widths) + '|'
    sep = _style(sep_plain, _STYLE_DIM, use_color=use_color)

    fmt = partial(_format_markdown_row,
                  widths=widths,
                  alignments=alignments,
                  use_color=use_color)
    lines = [
        _style(title, _STYLE_BOLD, use_color=use_color),
        rule,
        fmt(header_cells),
        sep,
        *map(fmt, rows),
    ]
    if footer_rows:
        lines.extend([sep, *map(fmt, footer_rows)])
    return lines


def _summary_cells(summary: LanguageSummary,
                   style: str) -> tuple[tuple[str, str], ...]:
    rate = complexity_per_100_loc(summary.complexity, summary.code)
    return (
        (summary.language, style),
        (f'{summary.files:,}', style),
        (f'{summary.code:,}', style),
        (f'{summary.complexity:,}', style),
        (f'{summary.cognitive:,}', style),
        (f'{rate:.1f}', style),
    )


def _format_language_table(
    report: ComplexityReport,
    *,
    use_color: bool,
) -> list[str]:
    return _render_markdown_section(
        'SUMMARY BY LANGUAGE (INCLUDING TEST FILES):',
        ('Language', 'Files', 'Code Lines', 'Total Complexity', 'Cognitive',
         'Complexity / 100 Lines'),
        list(map(partial(_summary_cells, style=''), report.languages)),
        ('left', 'right', 'right', 'right', 'right', 'right'),
        use_color=use_color,
        footer_rows=(_summary_cells(report.total, _STYLE_BOLD),),
    )


def _band_cells(item: BandCount) -> tuple[tuple[str, str], ...]:
    return (
        (item.band.range_label, item.band.style),
        (item.band.label, item.band.style),
        (f'{item.count:,}', ''),
    )


def _format_python_distribution(
    report: ComplexityReport,
    *,
    use_color: bool,
) -> list[str]:
    noun = _FILE_NOUNS[report.python_non_test_files == 1]
    title = (f'PYTHON COMPLEXITY DISTRIBUTION '
             f'({report.python_non_test_files:,} {noun}, '
             'EXCLUDING TEST FILES):')
    return _render_markdown_section(
        title,
        ('Complexity', 'Level', 'Files'),
        list(map(_band_cells, report.python_distribution)),
        ('left', 'left', 'right'),
        use_color=use_color,
    )


def _offender_cells(
        ranked_item: tuple[int, FileMetrics]) -> tuple[tuple[str, str], ...]:
    rank, item = ranked_item
    band = _classify_band(item.complexity)
    rate = complexity_per_100_loc(item.complexity, item.code)
    return (
        (str(rank), _STYLE_DIM),
        (band.label, band.style),
        (f'{item.complexity:,}', band.style),
        (f'{item.cognitive:,}', ''),
        (f'{item.code:,}', ''),
        (f'{rate:.1f}', ''),
        (item.location, ''),
    )


def _format_top_offenders(
    report: ComplexityReport,
    *,
    use_color: bool,
) -> list[str]:
    if report.top_limit <= 0:
        return []
    scope = _TOP_SCOPE_LABELS[report.include_tests]
    if not report.top_offenders:
        return [
            _style(
                f'No files matched for top offenders ({scope.lower()}; '
                'pass --include-tests to include test files).',
                _STYLE_DIM,
                use_color=use_color,
            )
        ]

    title = (f'TOP {len(report.top_offenders)} MOST COMPLEX FILES '
             f'({scope}):')
    return _render_markdown_section(
        title,
        ('#', 'Level', 'Complexity', 'Cognitive', 'Code Lines',
         'Complexity / 100 Lines', 'File'),
        list(map(_offender_cells, enumerate(report.top_offenders, start=1))),
        ('right', 'left', 'right', 'right', 'right', 'right', 'left'),
        use_color=use_color,
    )


def format_report(
    report: ComplexityReport,
    *,
    elapsed_s: float,
    use_color: bool = False,
) -> str:
    """Formats a ComplexityReport as plain text or ANSI-styled text."""
    lines: list[str] = [
        _style(
            'Informational only — file-level branch counts (Complexity) and '
            'nesting-weighted scores (Cognitive) via scc. '
            'See tools/lint/README.md.',
            _STYLE_DIM,
            use_color=use_color,
        )
    ]

    if report.total_files == 0:
        lines.extend([
            '',
            'No matching source files found.',
            '',
            f'Checked 0 files ({elapsed_s:.1f}s).',
        ])
        return '\n'.join(lines)

    lines.append('')
    lines.extend(_format_language_table(report, use_color=use_color))
    if any(lang.language == 'Python' for lang in report.languages):
        lines.append('')
        lines.extend(_format_python_distribution(report, use_color=use_color))

    top_lines = _format_top_offenders(report, use_color=use_color)
    if top_lines:
        lines.append('')
        lines.extend(top_lines)

    lines.append('')
    lines.append(f'Checked {report.total_files:,} files ({elapsed_s:.1f}s).')
    return '\n'.join(lines)


def run_scc(
    targets: Sequence[str],
    scc_bin: str = 'scc',
    *,
    timeout_s: float = SCC_TIMEOUT_SECONDS,
) -> SccResult:
    """Invokes the `scc` CLI binary and returns an explicit result union."""
    try:
        proc = subprocess.run(
            build_scc_command(targets, scc_bin=scc_bin),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_s,
        )
    except FileNotFoundError:
        return SccMissing(scc_bin=scc_bin)
    except subprocess.TimeoutExpired:
        return SccFailed(
            returncode=-1,
            stderr=f'scc timed out after {timeout_s:g}s',
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return SccFailed(returncode=-1, stderr=str(exc))

    if proc.returncode != 0:
        return SccFailed(
            returncode=proc.returncode,
            stderr=(proc.stderr or proc.stdout).strip(),
        )
    return SccSuccess(raw_json=proc.stdout)


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f'invalid integer value: {value!r}') from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError(f'--top must be >= 0, got {parsed}')
    return parsed


def build_arg_parser() -> argparse.ArgumentParser:
    """Builds the CLI argument parser."""
    parser = argparse.ArgumentParser(description=(
        'Informational lexical code complexity report powered by scc.'))
    parser.add_argument(
        'paths',
        nargs='*',
        default=['.'],
        help='Files or directories to analyze (default: current directory).',
    )
    parser.add_argument(
        '--top',
        type=_non_negative_int,
        default=DEFAULT_TOP,
        help=(f'Number of worst-offender files to display '
              f'(default: {DEFAULT_TOP}).'),
    )
    parser.add_argument(
        '--include-tests',
        action='store_true',
        help=('Include test files (*_test.py, test_*.py, *_test.go) in top '
              'offenders.'),
    )
    parser.add_argument(
        '--color',
        choices=('auto', 'always', 'never'),
        default='auto',
        help='Control ANSI color output (default: auto).',
    )
    parser.add_argument(
        '--scc-bin',
        default='scc',
        help='Path or executable name for scc (default: scc).',
    )
    return parser


def run(
    paths: Sequence[str],
    *,
    top: int = DEFAULT_TOP,
    include_tests: bool = False,
    color: ColorMode = 'auto',
    scc_bin: str = 'scc',
    scc_runner: Callable[[Sequence[str], str], SccResult] = run_scc,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Executes the complexity check and writes the report.

    Returns:
      0 on success (informational mode), 127 if `scc` is missing, or 2 if `scc`
      fails or emits invalid JSON.
    """
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    if env is None:
        env = os.environ

    start = clock()
    scc_result = scc_runner(tuple(paths or ('.',)), scc_bin)

    match scc_result:
        case SccMissing(missing_bin):
            print(
                f"ERROR: '{missing_bin}' binary not found on PATH. "
                f'Install scc: {SCC_INSTALL_URL}',
                file=err,
            )
            return EXIT_SCC_MISSING
        case SccFailed(returncode, detail):
            msg = ': '.join(
                filter(
                    None,
                    (f"ERROR: '{scc_bin}' failed with exit code {returncode}",
                     detail),
                ))
            print(msg, file=err)
            return EXIT_SCC_ERROR
        case SccSuccess(raw_json):
            parsed = parse_scc_json(raw_json)
        case unreachable:
            assert_never(unreachable)

    match parsed:
        case ParseError(reason):
            print(f'ERROR: Failed to parse scc output: {reason}', file=err)
            return EXIT_SCC_ERROR
        case ParsedFiles(files):
            report = build_report(files, top=top, include_tests=include_tests)
        case unreachable:
            assert_never(unreachable)

    elapsed_s = max(0.0, clock() - start)
    use_color = resolve_color_enabled(color, is_tty=bool(out.isatty()), env=env)
    print(
        format_report(report, elapsed_s=elapsed_s, use_color=use_color),
        file=out,
    )
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    return run(
        args.paths,
        top=args.top,
        include_tests=args.include_tests,
        color=args.color,
        scc_bin=args.scc_bin,
    )


if __name__ == '__main__':
    sys.exit(main())
