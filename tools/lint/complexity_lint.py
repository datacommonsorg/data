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
"""Checks and reports lexical code complexity across the repo using `scc`.

Enforces a per-file complexity ceiling (`MAX_COMPLEXITY = 150`) across all
scanned files (`.py`, `.go`, `.sh`, `.R`, `.r`, `.tf`, including test files).
Existing files over 150 when blocking enforcement began are listed in
`EXEMPTED_FILES_BY_CAP`, grouped by 25-point caps with a one-way ratchet:
  - Files exceeding the default limit of 150 fail (unless exempted).
  - Exempted files exceeding their cap fail.
  - Exempted files that improve into a lower 25-point bucket, drop to <= 150,
    or are deleted/renamed fail until `EXEMPTED_FILES_BY_CAP` is updated.

In addition to enforcement, prints three Markdown-formatted summary tables:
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

Exit codes:
  0   All checked files satisfy complexity limits and exemptions are up to date.
  1   Complexity violations or required exemption ratchet updates found.
  2   `scc` failed or emitted invalid JSON.
  127 `scc` binary not found on PATH.

Usage (from the repo root):
  python3 tools/lint/complexity_lint.py
  python3 tools/lint/complexity_lint.py util/ tools/lint/
  python3 tools/lint/complexity_lint.py --top 25 --include-tests --color never
"""

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import replace
from functools import partial
import itertools
import json
import os
import posixpath
import re
import subprocess
import sys
import time
from types import MappingProxyType
from typing import Literal, TextIO, assert_never

MAX_COMPLEXITY = 150
BUCKET_SIZE = 25
EXPECTED_SCC_VERSION = '4.1.0'
_SCC_RELEASE_URL_TEMPLATE = 'https://github.com/boyter/scc/releases/tag/v{}'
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
SCC_VERSION_TIMEOUT_SECONDS = 5

EXIT_OK = 0
EXIT_VIOLATIONS = 1
EXIT_SCC_ERROR = 2
EXIT_SCC_MISSING = 127

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

ColorMode = Literal['auto', 'always', 'never']
Align = Literal['left', 'right']

_ANSI_RESET = '\x1b[0m'
_STYLE_BOLD = '1'
_STYLE_DIM = '2'
_STYLE_RED_BOLD = '1;31'
_STYLE_RED = '31'
_STYLE_YELLOW_BOLD = '1;33'
_STYLE_YELLOW = '33'
_STYLE_CYAN = '36'
_STYLE_GREEN = '32'

_METRIC_KEYS: tuple[str, ...] = ('Lines', 'Code', 'Complexity', 'Cognitive')

_LEADING_DOT_SLASH_RE = re.compile(r'^(?:\./)+')
_PYTHON_TEST_RE = re.compile(r'(?:^|/)(?:test_[^/]*\.py|[^/]*_test\.py)$')
_ANY_TEST_RE = re.compile(r'(?:^|/)(?:test_[^/]*\.py|[^/]*_test\.(?:py|go))$')
_SCC_VERSION_RE = re.compile(r'(?<![0-9A-Za-z_.+-])v?'
                             r'(\d+\.\d+\.\d+'
                             r'(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?'
                             r'(?:\+[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?)'
                             r'(?![0-9A-Za-z_+-]|\.\d)')

# Existing files over MAX_COMPLEXITY when blocking enforcement was enabled,
# grouped descending by 25-point cap (alphabetically sorted within each bucket).
#
# Do not add new files or raise caps; move entries to lower buckets or remove
# once fixed. The check enforces a one-way ratchet and fails if a listed file
# drops into a lower bucket, reaches <= MAX_COMPLEXITY, or no longer exists.
EXEMPTED_FILES_BY_CAP: Mapping[int, tuple[str, ...]] = MappingProxyType({
    600: ('tools/statvar_importer/stat_var_processor.py',),
    450: ('util/file_sharder.py',),
    400: ('statvar_imports/indonesia_census/education/download.py',),
    375: (
        'statvar_imports/india_rbistatedomesticproduct/rbi_sdp_preprocess.py',
        'statvar_imports/us_cdc/cdc_mortality/download.py',
    ),
    350: (
        'scripts/earthengine/process_events.py',
        'statvar_imports/israel_census/download_script.py',
        'statvar_imports/us_cdc/mortality_underlying_cause/download.py',
    ),
    300: (
        'statvar_imports/israel_census/preprocess.py',
        'statvar_imports/southkorea_statistics/kosis_download.py',
        'tools/statvar_importer/mcf_file_util.py',
    ),
    275: (
        'util/file_dict_io/sharded_io.py',
        'util/file_util.py',
    ),
    250: (
        'import-automation/workflow/import_automation_workflow.py',
        'scripts/floods/dynamicworld_floods/download_script.py',
        'scripts/us_census/api_utils/census_api_config_fetcher.py',
        'statvar_imports/india_nhm/preprocess.py',
        'statvar_imports/indonesia_census/health/download.py',
        'tools/statvar_importer/place/place_resolver.py',
    ),
    225: (
        'scripts/us_census/pep/pep_by_srh/process.py',
        'statvar_imports/israel_census/download_script_test.py',
        'statvar_imports/us_census/economic_census/process.py',
        'tools/statvar_importer/stat_var_test_runner.py',
    ),
    200: (
        'scripts/us_census/pep/population_estimate_by_race/preprocess.py',
        'scripts/us_education/california_school_performance/download.py',
        'scripts/us_nces/common/us_education.py',
        'statvar_imports/dartmouth_atlas_medicare/consolidate_historical.py',
        'statvar_imports/india_mospi/india_national_accounts_statistics/download.py',
        'statvar_imports/opendataforafrica/egypt_census/convert_sdmx_xml_to_csv_test.py',
        'statvar_imports/sweden_census/demographic/download_demographic.py',
        'tools/lint/provenance_mcf_lint.py',
    ),
    175: (
        'scripts/earthengine/raster_to_csv.py',
        'scripts/opportunity_insights_outcomes/preprocess.py',
        'scripts/us_census/acs5yr/subject_tables/common/helper_functions.py',
        'scripts/us_census/pep/annual_population/preprocess.py',
        'statvar_imports/australia_statistics/process.py',
        'statvar_imports/india_rbistatedomesticproduct/rbi_sdp_download.py',
        'statvar_imports/statistics_poland/download_input_data.py',
        'statvar_imports/us_cdc/county_mortality_underlyingCause/download.py',
        'statvar_imports/us_cdc/single_race/download.py',
        'statvar_imports/us_ita/economic_activity/preprocess.py',
        'util/bq_loader.py',
    ),
})


def _is_normalized_repo_path(path: str) -> bool:
    return ('\\' not in path and not path.startswith('/') and
            path.split('/', 1)[0] not in ('.', '..') and
            posixpath.normpath(path) == path)


def _build_exempted_files(
    by_cap: Mapping[int, Sequence[str]],
    *,
    max_complexity: int = MAX_COMPLEXITY,
    bucket_size: int = BUCKET_SIZE,
) -> Mapping[str, int]:
    """Flattens and validates `EXEMPTED_FILES_BY_CAP` into `{path: cap}`."""
    if bucket_size <= 0:
        raise ValueError(f'bucket_size must be positive, got {bucket_size}')
    exemptions: dict[str, int] = {}
    for cap, paths in by_cap.items():
        if cap <= max_complexity:
            raise ValueError(f'Exemption cap {cap} must exceed '
                             f'max_complexity ({max_complexity})')
        if cap % bucket_size != 0:
            raise ValueError(
                f'Exemption cap {cap} must be a multiple of {bucket_size}')
        if isinstance(paths, str):
            raise ValueError(
                f'Exemption bucket {cap} must be a sequence of paths, '
                f'not a string (missing trailing comma?): {paths!r}')
        for path in paths:
            if not _is_normalized_repo_path(path):
                raise ValueError(
                    'Exemption path must be a normalized repo-relative POSIX '
                    f'path: {path!r}')
            if path in exemptions:
                raise ValueError(f'Duplicate exemption for {path!r} '
                                 f'(buckets {exemptions[path]} and {cap})')
            exemptions[path] = cap
    return MappingProxyType(exemptions)


EXEMPTED_FILES: Mapping[str, int] = _build_exempted_files(EXEMPTED_FILES_BY_CAP)

_TOP_SCOPE_LABELS: Mapping[bool, str] = {
    True: 'INCLUDING TEST FILES',
    False: 'EXCLUDING TEST FILES',
}

_FILE_NOUNS: Mapping[bool, str] = {
    True: 'FILE',
    False: 'FILES',
}

_RATCHET_NOUNS: Mapping[bool, str] = {
    True: 'ratchet update',
    False: 'ratchet updates',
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
class ThresholdViolation:
    """File whose complexity exceeds the default limit."""

    location: str
    complexity: int
    limit: int


@dataclass(frozen=True, slots=True)
class CapViolation:
    """Exempted file whose complexity exceeds its 25-point bucket cap."""

    location: str
    complexity: int
    cap: int


@dataclass(frozen=True, slots=True)
class RatchetUpdate:
    """Exempted file whose complexity improved into a lower 25-point bucket."""

    location: str
    complexity: int
    current_cap: int
    new_cap: int


@dataclass(frozen=True, slots=True)
class RemovableExemption:
    """Exempted file whose complexity is now at or below the default limit."""

    location: str
    complexity: int
    current_cap: int


@dataclass(frozen=True, slots=True)
class MissingExemption:
    """Exempted file under checked targets that was not found by `scc`."""

    location: str
    current_cap: int


@dataclass(frozen=True, slots=True)
class EnforcementResult:
    """Outcome of evaluating file complexity against limits and exemptions."""

    max_complexity: int
    threshold_violations: tuple[ThresholdViolation, ...] = ()
    cap_violations: tuple[CapViolation, ...] = ()
    ratchet_updates: tuple[RatchetUpdate, ...] = ()
    removable_exemptions: tuple[RemovableExemption, ...] = ()
    missing_exemptions: tuple[MissingExemption, ...] = ()
    exempted_count: int = 0

    @property
    def failed_count(self) -> int:
        return len(self.threshold_violations) + len(self.cap_violations)

    @property
    def ratchet_count(self) -> int:
        return (len(self.ratchet_updates) + len(self.removable_exemptions) +
                len(self.missing_exemptions))

    @property
    def has_violations(self) -> bool:
        return self.failed_count > 0

    @property
    def has_ratchet_issues(self) -> bool:
        return self.ratchet_count > 0

    @property
    def has_failures(self) -> bool:
        return self.has_violations or self.has_ratchet_issues


@dataclass(frozen=True, slots=True)
class SccSuccess:
    """Successful `scc` execution returning raw JSON stdout."""

    raw_json: str
    scc_version: str | None = None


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


def complexity_bucket(complexity: int, bucket_size: int = BUCKET_SIZE) -> int:
    """Rounds `complexity` up to the next multiple of `bucket_size`."""
    if bucket_size <= 0:
        raise ValueError(f'bucket_size must be positive, got {bucket_size}')
    if complexity <= 0:
        return 0
    return ((complexity + bucket_size - 1) // bucket_size) * bucket_size


def _is_under(path: str, roots: Sequence[str]) -> bool:
    """Returns whether `path` equals or is inside any path in `roots`."""
    resolved_path = os.path.realpath(path)
    for root in roots:
        resolved_root = os.path.realpath(root)
        if (resolved_path == resolved_root or
                resolved_path.startswith(resolved_root.rstrip(os.sep) +
                                         os.sep)):
            return True
    return False


def normalize_repo_location(
    location: str,
    repo_root: str = _REPO_ROOT,
    cwd: str | None = None,
) -> str:
    """Resolves `location` to a repo-relative POSIX path if under `repo_root`."""
    cleaned = normalize_location(location)
    resolved_repo = os.path.realpath(repo_root)
    resolved_cwd = os.path.realpath(cwd or os.getcwd())
    resolved_path = os.path.realpath(os.path.join(resolved_cwd, cleaned))
    prefix = resolved_repo.rstrip(os.sep) + os.sep
    if resolved_path.startswith(prefix):
        return os.path.relpath(resolved_path,
                               resolved_repo).replace(os.sep, '/')
    return cleaned


def evaluate_complexity(
    files: Sequence[FileMetrics],
    *,
    exemptions: Mapping[str, int] = EXEMPTED_FILES,
    max_complexity: int = MAX_COMPLEXITY,
    bucket_size: int = BUCKET_SIZE,
    repo_root: str = _REPO_ROOT,
    target_roots: Sequence[str] | None = None,
) -> EnforcementResult:
    """Evaluates all scanned files against the default limit and exempted caps."""
    threshold_violations: list[ThresholdViolation] = []
    cap_violations: list[CapViolation] = []
    ratchet_updates: list[RatchetUpdate] = []
    removable_exemptions: list[RemovableExemption] = []
    exempted_count = 0
    seen_locations: set[str] = set()

    for item in sorted(files, key=lambda f: f.location):
        seen_locations.add(item.location)
        cap = exemptions.get(item.location)
        if cap is None:
            if item.complexity > max_complexity:
                threshold_violations.append(
                    ThresholdViolation(
                        location=item.location,
                        complexity=item.complexity,
                        limit=max_complexity,
                    ))
            continue

        if item.complexity > cap:
            cap_violations.append(
                CapViolation(
                    location=item.location,
                    complexity=item.complexity,
                    cap=cap,
                ))
            continue

        if item.complexity <= max_complexity:
            removable_exemptions.append(
                RemovableExemption(
                    location=item.location,
                    complexity=item.complexity,
                    current_cap=cap,
                ))
            continue

        new_cap = complexity_bucket(item.complexity, bucket_size=bucket_size)
        if new_cap < cap:
            ratchet_updates.append(
                RatchetUpdate(
                    location=item.location,
                    complexity=item.complexity,
                    current_cap=cap,
                    new_cap=new_cap,
                ))
            continue

        exempted_count += 1

    resolved_repo = os.path.realpath(repo_root)
    resolved_targets = ((resolved_repo,) if target_roots is None else tuple(
        map(os.path.realpath, target_roots)))
    missing_exemptions = tuple(
        MissingExemption(location=rel_path, current_cap=exemptions[rel_path])
        for rel_path in sorted(exemptions)
        if rel_path not in seen_locations and
        _is_under(os.path.join(resolved_repo, rel_path), resolved_targets))

    return EnforcementResult(
        max_complexity=max_complexity,
        threshold_violations=tuple(threshold_violations),
        cap_violations=tuple(cap_violations),
        ratchet_updates=tuple(ratchet_updates),
        removable_exemptions=tuple(removable_exemptions),
        missing_exemptions=missing_exemptions,
        exempted_count=exempted_count,
    )


def parse_scc_version(raw_output: str) -> str | None:
    """Extracts the semantic version string from `scc --version` output."""
    found = _SCC_VERSION_RE.search(raw_output)
    return found.group(1) if found else None


def format_version_warning(
    installed_version: str | None,
    expected_version: str = EXPECTED_SCC_VERSION,
) -> str | None:
    """Returns a non-blocking warning when installed `scc` differs from CI."""
    if installed_version is None or installed_version == expected_version:
        return None
    release_url = _SCC_RELEASE_URL_TEMPLATE.format(expected_version)
    return (f'WARNING: Installed scc version is {installed_version}, '
            f'but CI pins {expected_version}; complexity scores may differ '
            f'slightly. Install v{expected_version}: {release_url}')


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


def _format_threshold_violation(item: ThresholdViolation, *,
                                use_color: bool) -> str:
    excess = item.complexity - item.limit
    score = _style(str(item.complexity), _STYLE_RED, use_color=use_color)
    return (f'  {item.location}: complexity {score} exceeds limit '
            f'{item.limit} (+{excess}) — refactor to <= {item.limit}.')


def _format_cap_violation(item: CapViolation, *, use_color: bool) -> str:
    excess = item.complexity - item.cap
    score = _style(str(item.complexity), _STYLE_RED, use_color=use_color)
    return (f'  {item.location}: complexity {score} exceeds cap '
            f'{item.cap} (+{excess}) — reduce to <= {item.cap} '
            '(do not raise EXEMPTED_FILES_BY_CAP).')


def _format_ratchet_update(item: RatchetUpdate) -> str:
    return (f'  {item.location}: complexity {item.complexity} improved '
            f'below cap {item.current_cap} — move from bucket '
            f'{item.current_cap} to bucket {item.new_cap}.')


def _format_removable_exemption(item: RemovableExemption, *,
                                max_complexity: int) -> str:
    return (f'  {item.location}: complexity {item.complexity} improved '
            f'to <= {max_complexity} — remove from bucket {item.current_cap}.')


def _format_missing_exemption(item: MissingExemption) -> str:
    return (f'  {item.location}: listed in bucket {item.current_cap}, '
            f'but file was not found — remove from bucket {item.current_cap}.')


def _format_enforcement(
    enforcement: EnforcementResult | None,
    *,
    use_color: bool,
) -> list[str]:
    if enforcement is None:
        return []
    lines: list[str] = []
    if enforcement.has_violations:
        lines.extend([
            _style(
                f'COMPLEXITY VIOLATIONS (max {enforcement.max_complexity} per '
                f'file; exempted files capped by '
                f'{BUCKET_SIZE}-point bucket):',
                _STYLE_RED_BOLD,
                use_color=use_color,
            ),
            *map(
                partial(_format_threshold_violation, use_color=use_color),
                enforcement.threshold_violations,
            ),
            *map(
                partial(_format_cap_violation, use_color=use_color),
                enforcement.cap_violations,
            ),
        ])

    if enforcement.has_ratchet_issues:
        if lines:
            lines.append('')
        lines.extend([
            _style(
                'EXEMPTION RATCHET UPDATES REQUIRED '
                '(tools/lint/complexity_lint.py -> EXEMPTED_FILES_BY_CAP):',
                _STYLE_YELLOW_BOLD,
                use_color=use_color,
            ),
            *map(_format_ratchet_update, enforcement.ratchet_updates),
            *map(
                partial(
                    _format_removable_exemption,
                    max_complexity=enforcement.max_complexity,
                ),
                enforcement.removable_exemptions,
            ),
            *map(_format_missing_exemption, enforcement.missing_exemptions),
        ])
    return lines


def _format_footer(
    report: ComplexityReport,
    enforcement: EnforcementResult | None,
    *,
    elapsed_s: float,
) -> str:
    if enforcement is None:
        return f'Checked {report.total_files:,} files ({elapsed_s:.1f}s).'
    parts = [
        f'Checked {report.total_files:,} files',
        f'{enforcement.failed_count:,} failed',
    ]
    if enforcement.ratchet_count > 0:
        noun = _RATCHET_NOUNS[enforcement.ratchet_count == 1]
        parts.append(f'{enforcement.ratchet_count:,} {noun} required')
    parts.append(f'{enforcement.exempted_count:,} exempted')
    return f"{', '.join(parts)} ({elapsed_s:.1f}s)."


def format_report(
    report: ComplexityReport,
    *,
    elapsed_s: float,
    use_color: bool = False,
    enforcement: EnforcementResult | None = None,
) -> str:
    """Formats a ComplexityReport as plain text or ANSI-styled text."""
    limit = (enforcement.max_complexity
             if enforcement is not None else MAX_COMPLEXITY)
    lines: list[str] = [
        _style(
            f'Max complexity {limit} per file (exempted files capped by '
            f'{BUCKET_SIZE}-point bucket) — file-level branch counts '
            '(Complexity) and nesting-weighted scores (Cognitive) via scc. '
            'See tools/lint/README.md.',
            _STYLE_DIM,
            use_color=use_color,
        )
    ]

    if report.total_files == 0:
        lines.extend(['', 'No matching source files found.'])
    else:
        lines.append('')
        lines.extend(_format_language_table(report, use_color=use_color))
        if any(lang.language == 'Python' for lang in report.languages):
            lines.append('')
            lines.extend(
                _format_python_distribution(report, use_color=use_color))

        top_lines = _format_top_offenders(report, use_color=use_color)
        if top_lines:
            lines.append('')
            lines.extend(top_lines)

    enforcement_lines = _format_enforcement(enforcement, use_color=use_color)
    if enforcement_lines:
        lines.append('')
        lines.extend(enforcement_lines)

    lines.append('')
    lines.append(_format_footer(report, enforcement, elapsed_s=elapsed_s))
    return '\n'.join(lines)


def get_scc_version(
    scc_bin: str = 'scc',
    *,
    timeout_s: float = SCC_VERSION_TIMEOUT_SECONDS,
) -> str | None:
    """Queries `scc --version` and returns the parsed version, or None."""
    try:
        proc = subprocess.run(
            (scc_bin, '--version'),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_s,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_scc_version(proc.stdout) or parse_scc_version(proc.stderr)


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
    return SccSuccess(
        raw_json=proc.stdout,
        scc_version=get_scc_version(scc_bin,
                                    timeout_s=min(timeout_s,
                                                  SCC_VERSION_TIMEOUT_SECONDS)),
    )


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
        f'Lexical code complexity check (max {MAX_COMPLEXITY} per file, '
        f'{BUCKET_SIZE}-point ratchet for exempted files) and report powered '
        'by scc.'))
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
    repo_root: str = _REPO_ROOT,
    cwd: str | None = None,
    exemptions: Mapping[str, int] = EXEMPTED_FILES,
    max_complexity: int = MAX_COMPLEXITY,
    expected_scc_version: str = EXPECTED_SCC_VERSION,
) -> int:
    """Executes the complexity check and writes the report.

    Returns:
      0 if all files pass and exemptions are current, 1 on complexity
      violations or required ratchet updates, 127 if `scc` is missing, or 2 if
      `scc` fails or emits invalid JSON.
    """
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    if env is None:
        env = os.environ

    resolved_repo_root = os.path.realpath(repo_root)
    resolved_cwd = os.path.realpath(cwd or os.getcwd())
    targets = tuple(paths or ('.',))
    target_roots = tuple(
        map(os.path.realpath, map(partial(os.path.join, resolved_cwd),
                                  targets)))

    start = clock()
    scc_result = scc_runner(targets, scc_bin)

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
        case SccSuccess(raw_json, scc_version):
            parsed = parse_scc_json(raw_json)
        case unreachable:
            assert_never(unreachable)

    match parsed:
        case ParseError(reason):
            print(f'ERROR: Failed to parse scc output: {reason}', file=err)
            return EXIT_SCC_ERROR
        case ParsedFiles(raw_files):
            files = tuple(
                replace(
                    item,
                    location=normalize_repo_location(
                        item.location,
                        repo_root=resolved_repo_root,
                        cwd=resolved_cwd,
                    ),
                ) for item in raw_files)
            report = build_report(files, top=top, include_tests=include_tests)
            enforcement = evaluate_complexity(
                files,
                exemptions=exemptions,
                max_complexity=max_complexity,
                repo_root=resolved_repo_root,
                target_roots=target_roots,
            )
        case unreachable:
            assert_never(unreachable)

    elapsed_s = max(0.0, clock() - start)
    use_color = resolve_color_enabled(color, is_tty=bool(out.isatty()), env=env)
    print(
        format_report(
            report,
            elapsed_s=elapsed_s,
            use_color=use_color,
            enforcement=enforcement,
        ),
        file=out,
    )
    out.flush()

    version_warning = format_version_warning(
        scc_version,
        expected_version=expected_scc_version,
    )
    if version_warning:
        print(version_warning, file=err)

    if enforcement.has_violations:
        print(
            f'ERROR: Code complexity exceeded the limit (max {max_complexity} '
            f'per file, or the {BUCKET_SIZE}-point bucket cap in '
            'EXEMPTED_FILES_BY_CAP). Refactor the files listed above (do not '
            'add files to or raise caps in EXEMPTED_FILES_BY_CAP). '
            'See tools/lint/README.md.',
            file=err,
        )
    if enforcement.has_ratchet_issues:
        print(
            'ERROR: Update EXEMPTED_FILES_BY_CAP in '
            'tools/lint/complexity_lint.py for the improved or missing files '
            'listed above (move to a lower bucket or remove). '
            'See tools/lint/README.md.',
            file=err,
        )

    return EXIT_VIOLATIONS if enforcement.has_failures else EXIT_OK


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
