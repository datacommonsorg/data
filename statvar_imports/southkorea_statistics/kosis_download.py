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
"""Shared credential-free KOSIS CSV export helper for South Korea imports.

Downloads raw, unmodified UTF-8 CSV exports from the Korean Statistical
Information Service (KOSIS) web table viewer without an API key, dynamically
discovering published annual years from ``statHtmlContent.do``.

Why ``requests.Session`` is used instead of ``util/download_util.py`` or
``util/download_util_script.py``:
  1. KOSIS's CSV export workflow (``statHtml.do`` -> ``statHtmlContent.do`` ->
     ``treeInfo.do`` -> ``downGrid.do`` -> ``downNormal.do``) requires a
     persistent session cookie jar across sequential requests.
  2. Its POST endpoints require ``application/x-www-form-urlencoded`` form
     bodies (``data=...``), whereas ``util/download_util.py:request_url()`` is
     stateless and sends POST payloads as JSON (``json=params``), and
     ``util/download_util_script.py`` only supports GET and HEAD requests.
"""

import collections
from collections.abc import Mapping, Sequence
import csv
import dataclasses
import datetime
from email import utils as email_utils
from html.parser import HTMLParser
import io
import json
import math
import os
import re
import sys
import tempfile
import time
from typing import Any

from absl import flags
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_SCRIPT_DIR, '../..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from util import log_util
from util import redaction

KOSIS_BASE_URL = 'https://kosis.kr/statHtml'
STAT_HTML_URL = f'{KOSIS_BASE_URL}/statHtml.do'
STAT_HTML_CONTENT_URL = f'{KOSIS_BASE_URL}/statHtmlContent.do'
TREE_INFO_URL = f'{KOSIS_BASE_URL}/treeInfo.do'
DOWN_GRID_URL = f'{KOSIS_BASE_URL}/downGrid.do'
DOWN_NORMAL_URL = f'{KOSIS_BASE_URL}/downNormal.do'

MAX_CHUNK_YEARS = 5
DEFAULT_CHUNK_YEARS = 4
DEFAULT_TIMEOUT_SECS = 60
DEFAULT_MAX_RETRIES = 4
DEFAULT_RETRY_DELAY_SECS = 2.0
DEFAULT_RETRY_BACKOFF = 2.0
MAX_RETRY_AFTER_SECS = 120.0
_MAX_ERROR_PAYLOAD_CHARS = 500

_TRANSIENT_STATUS_CODES = frozenset({408, 429})
_RETRY_AFTER_STATUS_CODES = frozenset({429, 503})
_YEAR_RE = re.compile(r'^\d{4}$')
_CDEN_YEAR_RE = re.compile(r'^Y(\d{4})\s+(\d{4})$')
_DEFAULT_CLASS_ID_RE = re.compile(r'var\s+defaultClassId\s*=\s*"([^"]+)"')
_DEFAULT_TEMP_CLASS_RE = re.compile(r'defaultTempClass\.push\("([^"]+)"\)')
_CLASS_LVL_RE = re.compile(r'classLvlObj\.objVarId\s*=\s*"([^"]+)";\s*'
                           r'classLvlObj\.lvl\s*=\s*"([^"]+)";\s*'
                           r'classLvlObj\.lvlCnt\s*=\s*"(\d+)"')
_DEFAULT_TEMP_ITEM_RE = re.compile(r'defaultTempItem\.push\("([^"]+)"\)')
_ITEM_ID_RE = re.compile(
    r'targetId\s*=\s*"ITM_ID";\s*obj\.targetValue\s*=\s*"([^"]+)"')
_DEFAULT_ROW_RE = re.compile(r'defaultRowList\.push\("([^"]+)"\)')
_DEFAULT_COL_RE = re.compile(r'defaultColList\.push\("([^"]+)"\)')
_DEFAULT_PERIOD_Y_RE = re.compile(r'defaultPeriodArr\.Y\s*=\s*\[([^\]]+)\]')
_TREE_BLOCK_SPLIT_RE = re.compile(
    r'var\s+tempClassArr\s*=\s*new\s+Array(?:\(\))?\s*;')
_TREE_ENTRY_RE = re.compile(r'obj\.lvlInfo\s*=\s*"(\d+)";\s*'
                            r'obj\.value\s*=\s*"([^"]+)"\s*\+\s*"@"')
_TREE_CODE_RE = re.compile(r'obj\.value\s*=\s*"([^"]+)"\s*\+\s*"@"')
_HTML_PREFIX_RE = re.compile(r'^\s*<(?:!doctype|html|head|body|script)\b',
                             re.IGNORECASE)

_DEFAULT_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36',
    'Referer': STAT_HTML_CONTENT_URL,
    'X-Requested-With': 'XMLHttpRequest',
}


@dataclasses.dataclass(frozen=True)
class ClassSelection:
    """Selection filter for one KOSIS classification dimension.

    Attributes:
      levels: Hierarchy levels to include in full (for example ``(1, 2)``).
      extra_level_prefixes: Additional ``(level, code_prefixes)`` pairs to
        include alongside ``levels`` (for example keeping level-3 subdivisions
        only under selected 2-digit metropolitan prefixes).
      codes: Explicit allowlist of classification codes. Mutually exclusive with
        ``levels`` and ``extra_level_prefixes``.
    """

    levels: tuple[int, ...] = ()
    extra_level_prefixes: tuple[tuple[int, tuple[str, ...]], ...] = ()
    codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.codes and (self.levels or self.extra_level_prefixes):
            raise ValueError(
                'ClassSelection.codes cannot be combined with levels or '
                'extra_level_prefixes.')
        prefix_levels = [lvl for lvl, _ in self.extra_level_prefixes]
        if len(prefix_levels) != len(set(prefix_levels)):
            raise ValueError(
                'ClassSelection.extra_level_prefixes contains duplicate level '
                f'keys: {prefix_levels}.')

    def required_levels(self) -> set[int]:
        levels = set(self.levels)
        for lvl, _ in self.extra_level_prefixes:
            levels.add(lvl)
        return levels


@dataclasses.dataclass(frozen=True)
class TableSpec:
    """Configuration for one KOSIS annual table CSV export."""

    name: str
    tbl_id: str
    org_id: str
    view_code: str
    list_id: str
    start_year: int
    header_rows: int
    expected_leading_headers: tuple[str, ...]
    language: str = 'en'
    data_opt: str | None = None
    fixed_end_year: int | None = None
    row_axis: str | None = None
    col_axis: str | None = None
    year_col_index: int | None = None
    class_selections: tuple[tuple[str, ClassSelection], ...] = ()
    batch_class_id: str | None = None
    batch_size: int | None = None
    min_cols_per_year: int = 1
    min_rows_per_year: int = 1
    min_total_rows_per_year: int | None = None
    min_data_cols: int = 1
    min_data_rows: int = 1

    def __post_init__(self) -> None:
        if not self.expected_leading_headers:
            raise ValueError(
                f'Table {self.tbl_id}: expected_leading_headers must be '
                'non-empty.')
        if self.header_rows < 1:
            raise ValueError(
                f'Table {self.tbl_id}: header_rows must be >= 1, got '
                f'{self.header_rows}.')
        if self.language not in ('en', 'ko'):
            raise ValueError(
                f'Table {self.tbl_id}: unsupported language {self.language!r}.')
        if (self.fixed_end_year is not None and
                self.fixed_end_year < self.start_year):
            raise ValueError(
                f'Table {self.tbl_id}: fixed_end_year ({self.fixed_end_year}) '
                f'must be >= start_year ({self.start_year}).')
        if (self.year_col_index is not None and not 0 <= self.year_col_index <
                len(self.expected_leading_headers)):
            raise ValueError(
                f'Table {self.tbl_id}: year_col_index ({self.year_col_index}) '
                'must reference one of expected_leading_headers.')
        if (self.batch_class_id is None) != (self.batch_size is None):
            raise ValueError(
                f'Table {self.tbl_id}: batch_class_id and batch_size must be '
                'specified together.')
        if self.batch_size is not None and self.batch_size < 1:
            raise ValueError(
                f'Table {self.tbl_id}: batch_size must be >= 1, got '
                f'{self.batch_size}.')
        selection_cids = [cid for cid, _ in self.class_selections]
        if len(selection_cids) != len(set(selection_cids)):
            raise ValueError(
                f'Table {self.tbl_id}: class_selections contains duplicate '
                f'class_id keys: {selection_cids}.')
        for field_name, value in (
            ('min_cols_per_year', self.min_cols_per_year),
            ('min_rows_per_year', self.min_rows_per_year),
            ('min_data_cols', self.min_data_cols),
            ('min_data_rows', self.min_data_rows),
        ):
            if value < 1:
                raise ValueError(
                    f'Table {self.tbl_id}: {field_name} must be >= 1, got '
                    f'{value}.')
        if self.year_col_index is not None and self.min_cols_per_year > 1:
            raise ValueError(
                f'Table {self.tbl_id}: min_cols_per_year applies only when '
                'year_col_index is None.')
        if self.year_col_index is None and self.min_rows_per_year > 1:
            raise ValueError(f'Table {self.tbl_id}: min_rows_per_year requires '
                             'year_col_index to be set.')
        if self.min_total_rows_per_year is not None:
            if self.year_col_index is None:
                raise ValueError(
                    f'Table {self.tbl_id}: min_total_rows_per_year requires '
                    'year_col_index to be set.')
            if self.min_total_rows_per_year < 1:
                raise ValueError(
                    f'Table {self.tbl_id}: min_total_rows_per_year must be '
                    f'>= 1, got {self.min_total_rows_per_year}.')


@dataclasses.dataclass(frozen=True)
class TableMetadata:
    """Parsed form parameters and dimension metadata from statHtmlContent.do."""

    form_data: dict[str, str]
    class_ids: list[str]
    default_class_codes: dict[str, list[str]]
    default_class_entries: dict[str, list[tuple[int, str]]]
    default_class_by_level: dict[tuple[str, int], list[str]]
    class_level_counts: dict[tuple[str, int], int]
    class_level_totals: dict[str, int]
    default_item_ids: list[str]
    item_ids: list[str]
    row_axis: str
    col_axis: str
    available_years: list[int]
    default_period_years: list[int]


class KosisDownloadError(RuntimeError):
    """Raised when a KOSIS response is malformed, truncated, or rejected."""


class _TransientKosisError(KosisDownloadError):
    """Raised for transient HTTP or transport errors eligible for retry."""


_RETRYABLE_EXCEPTIONS = (
    requests.exceptions.Timeout,
    requests.exceptions.ConnectionError,
    requests.exceptions.ChunkedEncodingError,
    _TransientKosisError,
)


class _KosisContentParser(HTMLParser):
    """Extracts ParamInfo form inputs and annual year <select> options."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found_param_form = False
        self._in_param_form = False
        self._in_year_select = False
        self.form_data: dict[str, str] = {}
        self.years: set[int] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str,
                                                          str | None]]) -> None:
        attr_map = dict(attrs)
        tag_lower = tag.lower()
        if tag_lower == 'form' and attr_map.get('id') == 'ParamInfo':
            self.found_param_form = True
            self._in_param_form = True
        elif tag_lower == 'input' and self._in_param_form:
            input_type = (attr_map.get('type') or '').lower()
            if input_type in ('radio',
                              'checkbox') and 'checked' not in attr_map:
                return
            name = attr_map.get('name')
            if name:
                self.form_data[name] = attr_map.get('value') or ''
        elif tag_lower == 'select' and attr_map.get('id') in ('selectStrtTimeY',
                                                              'selectEndTimeY'):
            self._in_year_select = True
        elif tag_lower == 'option' and self._in_year_select:
            value = (attr_map.get('value') or '').strip()
            if _YEAR_RE.match(value):
                self.years.add(int(value))

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower == 'form' and self._in_param_form:
            self._in_param_form = False
        elif tag_lower == 'select' and self._in_year_select:
            self._in_year_select = False


def _is_transient_status(status_code: int) -> bool:
    return status_code in _TRANSIENT_STATUS_CODES or 500 <= status_code < 600


def _redact_mapping(values: Mapping[str, Any] | None) -> dict[str, Any]:
    if not values:
        return {}
    redacted = redaction.redact_http_params(dict(values))
    return dict(redacted) if isinstance(redacted, Mapping) else {}


def _response_url_fields(response: requests.Response | None) -> dict[str, Any]:
    """Returns redacted final URL and redirect chain URLs for ``response``."""
    if response is None:
        return {'final_url': None, 'redirect_urls': []}
    raw_url = getattr(response, 'url', None)
    final_url = (redaction.redact_url(raw_url)
                 if isinstance(raw_url, str) and raw_url else None)
    raw_history = getattr(response, 'history', None)
    redirect_urls: list[str] = []
    if isinstance(raw_history,
                  Sequence) and not isinstance(raw_history, (str, bytes)):
        for hop in raw_history:
            hop_url = getattr(hop, 'url', None)
            if isinstance(hop_url, str) and hop_url:
                redirect_urls.append(redaction.redact_url(hop_url))
    return {'final_url': final_url, 'redirect_urls': redirect_urls}


def _format_redirect_note(safe_url: str, url_fields: Mapping[str, Any]) -> str:
    final_url = url_fields.get('final_url')
    redirect_urls = url_fields.get('redirect_urls') or []
    if redirect_urls or (final_url and final_url != safe_url):
        return f' (final_url={final_url}, redirects={redirect_urls})'
    return ''


def _parse_retry_after(response: requests.Response | None) -> float | None:
    """Parses a bounded ``Retry-After`` delay (seconds) on HTTP 429 or 503."""
    if response is None or response.status_code not in _RETRY_AFTER_STATUS_CODES:
        return None
    headers = getattr(response, 'headers', None)
    if not isinstance(headers, Mapping):
        return None
    raw = headers.get('Retry-After')
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value:
        return None
    try:
        delay = float(value)
    except ValueError:
        try:
            retry_dt = email_utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if retry_dt.tzinfo is None:
            retry_dt = retry_dt.replace(tzinfo=datetime.timezone.utc)
        delay = (retry_dt -
                 datetime.datetime.now(datetime.timezone.utc)).total_seconds()
    if not math.isfinite(delay):
        return None
    return min(max(delay, 0.0), MAX_RETRY_AFTER_SECS)


def _extract_year_token(cell: str) -> str | None:
    """Returns a 4-digit year from ``'2025'`` or ``dataOpt=cden`` ``'Y2025 2025'``."""
    stripped = cell.strip()
    if _YEAR_RE.match(stripped):
        return stripped
    match = _CDEN_YEAR_RE.match(stripped)
    if match and match.group(1) == match.group(2):
        return match.group(1)
    return None


def create_session() -> requests.Session:
    """Creates a ``requests.Session`` with KOSIS viewer headers."""
    session = requests.Session()
    session.headers.update(_DEFAULT_HEADERS)
    return session


def request_with_retry(
    session: requests.Session,
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    data: Mapping[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_delay: float = DEFAULT_RETRY_DELAY_SECS,
    retry_backoff: float = DEFAULT_RETRY_BACKOFF,
) -> requests.Response:
    """Executes an HTTP request with structured logging and bounded retries."""
    if max_retries < 1:
        raise ValueError(f'max_retries must be >= 1, got {max_retries}')
    method_upper = method.upper()
    safe_url = redaction.redact_url(url)
    safe_params = _redact_mapping(params)
    safe_body = _redact_mapping(data)

    last_error: Exception | None = None
    last_url_fields: dict[str, Any] = {'final_url': None, 'redirect_urls': []}
    for attempt in range(1, max_retries + 1):
        status_code: int | None = None
        response: requests.Response | None = None
        try:
            response = session.request(
                method_upper,
                url,
                params=params,
                data=data,
                timeout=timeout,
            )
            status_code = response.status_code
            url_fields = _response_url_fields(response)
            last_url_fields = url_fields
            body_bytes = len(response.content)
            if _is_transient_status(status_code):
                redirect_note = _format_redirect_note(safe_url, url_fields)
                raise _TransientKosisError(
                    f'Transient HTTP {status_code} for {method_upper} '
                    f'{safe_url}{redirect_note}')
            if not response.ok:
                log_util.log_struct(
                    'ERROR',
                    'KOSIS HTTP request failed with non-retryable status',
                    {
                        'url': safe_url,
                        **url_fields,
                        'method': method_upper,
                        'query_params': safe_params,
                        'request_body': safe_body,
                        'status_code': status_code,
                        'status': 'failure',
                        'attempt': attempt,
                        'max_retries': max_retries,
                        'response_bytes': body_bytes,
                    },
                )
                response.raise_for_status()
            log_util.log_struct(
                'INFO',
                'KOSIS HTTP request succeeded',
                {
                    'url': safe_url,
                    **url_fields,
                    'method': method_upper,
                    'query_params': safe_params,
                    'request_body': safe_body,
                    'status_code': status_code,
                    'status': 'success',
                    'attempt': attempt,
                    'max_retries': max_retries,
                    'response_bytes': body_bytes,
                },
            )
            return response
        except _RETRYABLE_EXCEPTIONS as exc:
            last_error = exc
            err_resp = (response if response is not None else getattr(
                exc, 'response', None))
            err_status = (status_code if status_code is not None else getattr(
                err_resp, 'status_code', None))
            err_url_fields = _response_url_fields(err_resp)
            last_url_fields = err_url_fields
            will_retry = attempt < max_retries
            retry_after = _parse_retry_after(err_resp) if will_retry else None
            backoff_delay = (retry_delay * (retry_backoff**(attempt - 1)) if
                             (will_retry and retry_delay > 0) else 0.0)
            sleep_secs = (max(backoff_delay, retry_after)
                          if retry_after is not None else backoff_delay)
            log_labels: dict[str, Any] = {
                'url': safe_url,
                **err_url_fields,
                'method': method_upper,
                'query_params': safe_params,
                'request_body': safe_body,
                'status_code': err_status,
                'status': 'retry' if will_retry else 'failure',
                'attempt': attempt,
                'max_retries': max_retries,
                'error_type': type(exc).__name__,
                'error': redaction.redact_text(str(exc)),
            }
            if retry_after is not None:
                log_labels['retry_after_secs'] = retry_after
            log_util.log_struct(
                'WARNING' if will_retry else 'ERROR',
                'KOSIS HTTP request encountered transient error',
                log_labels,
            )
            if will_retry and sleep_secs > 0:
                time.sleep(sleep_secs)
        except requests.exceptions.RequestException as exc:
            if not isinstance(exc, requests.exceptions.HTTPError):
                err_resp = response if response is not None else exc.response
                err_status = (status_code if status_code is not None else
                              getattr(err_resp, 'status_code', None))
                err_url_fields = _response_url_fields(err_resp)
                log_util.log_struct(
                    'ERROR',
                    'KOSIS HTTP request failed with non-retryable error',
                    {
                        'url': safe_url,
                        **err_url_fields,
                        'method': method_upper,
                        'query_params': safe_params,
                        'request_body': safe_body,
                        'status_code': err_status,
                        'status': 'failure',
                        'attempt': attempt,
                        'max_retries': max_retries,
                        'error_type': type(exc).__name__,
                        'error': redaction.redact_text(str(exc)),
                    },
                )
            raise

    redirect_note = ('' if isinstance(last_error, _TransientKosisError) else
                     _format_redirect_note(safe_url, last_url_fields))
    safe_error = redaction.redact_text(str(last_error))
    raise KosisDownloadError(
        f'Exhausted {max_retries} attempts for {method_upper} '
        f'{safe_url}{redirect_note}: {safe_error}') from last_error


def parse_table_metadata(html_text: str, tbl_id: str) -> TableMetadata:
    """Parses ParamInfo, dimensions, and published annual years from HTML."""
    parser = _KosisContentParser()
    parser.feed(html_text)
    parser.close()

    if not parser.found_param_form or not parser.form_data:
        raise KosisDownloadError(
            f'Table {tbl_id}: ParamInfo form missing from '
            f'{STAT_HTML_CONTENT_URL} response (possible soft error page, '
            f'bytes={len(html_text)}).')

    class_ids = list(dict.fromkeys(_DEFAULT_CLASS_ID_RE.findall(html_text)))
    default_class_codes: dict[str, list[str]] = {}
    default_class_entries: dict[str, list[tuple[int, str]]] = {}
    default_class_by_level: dict[tuple[str, int], list[str]] = {}
    seen_codes: dict[str, set[str]] = {}
    for entry in _DEFAULT_TEMP_CLASS_RE.findall(html_text):
        try:
            cid, rest = entry.split('^', 1)
            lvl_str, code = rest.split('#', 1)
            lvl = int(lvl_str)
        except ValueError as exc:
            raise KosisDownloadError(
                f'Table {tbl_id}: malformed defaultTempClass entry '
                f'{entry!r}.') from exc
        cid_seen = seen_codes.setdefault(cid, set())
        if code not in cid_seen:
            cid_seen.add(code)
            default_class_codes.setdefault(cid, []).append(code)
            default_class_entries.setdefault(cid, []).append((lvl, code))
        lvl_codes = default_class_by_level.setdefault((cid, lvl), [])
        if code not in lvl_codes:
            lvl_codes.append(code)

    class_level_counts: dict[tuple[str, int], int] = {}
    class_level_totals: dict[str, int] = {}
    for cid, lvl_str, cnt_str in _CLASS_LVL_RE.findall(html_text):
        try:
            lvl = int(lvl_str)
        except ValueError as exc:
            raise KosisDownloadError(
                f'Table {tbl_id}: malformed classLvlObj level {lvl_str!r} '
                f'for {cid!r}.') from exc
        if (cid, lvl) in class_level_counts:
            raise KosisDownloadError(
                f'Table {tbl_id}: duplicate classLvlObj entry for '
                f'({cid!r}, level {lvl}).')
        cnt = int(cnt_str)
        class_level_counts[(cid, lvl)] = cnt
        class_level_totals[cid] = class_level_totals.get(cid, 0) + cnt

    default_item_ids = list(
        dict.fromkeys(_DEFAULT_TEMP_ITEM_RE.findall(html_text)))
    item_ids = list(dict.fromkeys(_ITEM_ID_RE.findall(html_text)))
    if not item_ids:
        item_ids = list(default_item_ids)

    row_axis = ','.join(dict.fromkeys(_DEFAULT_ROW_RE.findall(html_text)))
    col_axis = ','.join(dict.fromkeys(_DEFAULT_COL_RE.findall(html_text)))

    available_years = sorted(parser.years)
    default_period_years: list[int] = []
    period_match = _DEFAULT_PERIOD_Y_RE.search(html_text)
    if period_match:
        for token in period_match.group(1).split(','):
            cleaned = token.strip().strip('"\'')
            if _YEAR_RE.match(cleaned):
                default_period_years.append(int(cleaned))

    missing = [
        label for label, present in (
            ('class_ids', bool(class_ids)),
            ('item_ids', bool(item_ids)),
            ('row_axis', bool(row_axis)),
            ('col_axis', bool(col_axis)),
            ('available_years', bool(available_years)),
        ) if not present
    ]
    if missing:
        raise KosisDownloadError(
            f'Table {tbl_id}: missing required metadata fields {missing} '
            f'in {STAT_HTML_CONTENT_URL} response.')

    missing_class_levels = [
        cid for cid in class_ids if cid not in class_level_totals
    ]
    if missing_class_levels:
        raise KosisDownloadError(
            f'Table {tbl_id}: missing classLvlObj counts for class_ids '
            f'{missing_class_levels} in {STAT_HTML_CONTENT_URL} response.')

    if not default_period_years:
        default_period_years = [available_years[-1]]

    return TableMetadata(
        form_data=parser.form_data,
        class_ids=class_ids,
        default_class_codes=default_class_codes,
        default_class_entries=default_class_entries,
        default_class_by_level=default_class_by_level,
        class_level_counts=class_level_counts,
        class_level_totals=class_level_totals,
        default_item_ids=default_item_ids or list(item_ids),
        item_ids=item_ids,
        row_axis=row_axis,
        col_axis=col_axis,
        available_years=available_years,
        default_period_years=default_period_years,
    )


def parse_tree_info_entries(
    tree_html: str,
    class_ids: Sequence[str],
    fallback_entries: Mapping[str, Sequence[tuple[int | None, str]]],
    class_level_totals: Mapping[str, int],
    tbl_id: str,
) -> dict[str, list[tuple[int | None, str]]]:
    """Parses full ``(level, code)`` lists from a KOSIS ``treeInfo.do`` body."""
    blocks = _TREE_BLOCK_SPLIT_RE.split(tree_html)
    if len(blocks) - 1 < len(class_ids):
        raise KosisDownloadError(
            f'Table {tbl_id}: expected {len(class_ids)} tempClassArr blocks '
            f'from {TREE_INFO_URL}, found {len(blocks) - 1}.')

    resolved: dict[str, list[tuple[int | None, str]]] = {
        cid: list(fallback_entries.get(cid, ())) for cid in class_ids
    }
    for idx, cid in enumerate(class_ids):
        block = blocks[idx + 1]
        raw_codes = list(dict.fromkeys(_TREE_CODE_RE.findall(block)))
        if raw_codes:
            lvl_by_code: dict[str, int] = {}
            for lvl_str, code in _TREE_ENTRY_RE.findall(block):
                lvl_by_code.setdefault(code, int(lvl_str))
            resolved[cid] = [(lvl_by_code.get(code), code) for code in raw_codes
                            ]
        if cid not in class_level_totals:
            raise KosisDownloadError(
                f'Table {tbl_id}: missing classLvlObj total for classification '
                f'{cid!r}.')
        expected = class_level_totals[cid]
        if not resolved[cid] or len(resolved[cid]) < expected:
            raise KosisDownloadError(
                f'Table {tbl_id}: classification {cid} returned '
                f'{len(resolved[cid])} codes from {TREE_INFO_URL}, '
                f'expected at least {expected}.')
    return resolved


def apply_class_selection(
    entries: Sequence[tuple[int | None, str]],
    selection: ClassSelection | None,
    cid: str,
    tbl_id: str,
) -> list[str]:
    """Filters ``(level, code)`` entries according to ``selection``."""
    if not entries:
        raise ValueError(
            f'Table {tbl_id}: classification {cid} entries must be non-empty.')
    if selection is None:
        return [code for _, code in entries]

    if selection.codes:
        available = {code for _, code in entries}
        missing = [code for code in selection.codes if code not in available]
        if missing:
            raise KosisDownloadError(
                f'Table {tbl_id}: classification {cid} missing requested codes '
                f'{missing}.')
        return list(selection.codes)

    if not selection.levels and not selection.extra_level_prefixes:
        return [code for _, code in entries]

    if any(lvl is None for lvl, _ in entries):
        raise KosisDownloadError(
            f'Table {tbl_id}: classification {cid} is missing lvlInfo values '
            'required for level filtering.')

    level_set = set(selection.levels)
    prefix_map = dict(selection.extra_level_prefixes)
    selected: list[str] = []
    for lvl, code in entries:
        if lvl in level_set:
            selected.append(code)
            continue
        prefixes = prefix_map.get(lvl) if lvl is not None else None
        if prefixes and code.startswith(prefixes):
            selected.append(code)
    if not selected:
        raise KosisDownloadError(
            f'Table {tbl_id}: classification {cid} selection matched 0 codes.')
    return selected


def select_and_chunk_years(
    available_years: Sequence[int],
    start_year: int,
    end_year: int | None = None,
    chunk_size: int = DEFAULT_CHUNK_YEARS,
) -> list[list[int]]:
    """Filters published years to [start_year, end_year] and splits in chunks."""
    if not 1 <= chunk_size <= MAX_CHUNK_YEARS:
        raise ValueError(f'chunk_size must be between 1 and {MAX_CHUNK_YEARS}, '
                         f'got {chunk_size}.')
    if end_year is not None and end_year < start_year:
        raise ValueError(
            f'end_year ({end_year}) must be >= start_year ({start_year}).')

    selected = sorted({
        year for year in available_years
        if year >= start_year and (end_year is None or year <= end_year)
    })
    if not selected:
        raise KosisDownloadError(f'No published years found in range '
                                 f'[{start_year}, {end_year or "latest"}]; '
                                 f'available={sorted(set(available_years))}.')

    return [
        selected[i:i + chunk_size] for i in range(0, len(selected), chunk_size)
    ]


def validate_csv_bytes(
    content: bytes,
    spec: TableSpec,
    expected_years: Sequence[int],
    content_type: str = '',
) -> tuple[int, int]:
    """Validates a raw KOSIS CSV export and returns ``(row_count, col_count)``.

    Rejects empty payloads, HTML soft-error pages, invalid UTF-8, malformed CSV
    quoting (``strict=True``), unexpected header depth/labels, ragged rows,
    missing requested years, and column/row counts below the configured floors
    (which catch silent mid-year or trailing-row truncation by KOSIS's export
    cell/column limit).
    """
    if not content:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): empty CSV response '
            f'from {DOWN_NORMAL_URL}.')
    if 'text/html' in content_type.lower():
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): unexpected HTML '
            f'Content-Type {content_type!r} from {DOWN_NORMAL_URL}.')
    try:
        text = content.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): CSV response is not '
            f'valid UTF-8.') from exc

    if _HTML_PREFIX_RE.match(text):
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): received HTML error '
            f'body instead of CSV from {DOWN_NORMAL_URL}.')

    try:
        rows = [
            row for row in csv.reader(io.StringIO(text), strict=True) if row
        ]
    except csv.Error as exc:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): malformed CSV response: '
            f'{redaction.redact_text(str(exc))}.') from exc
    if len(rows) <= spec.header_rows:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): expected more than '
            f'{spec.header_rows} header rows, got {len(rows)}.')

    lead_count = len(spec.expected_leading_headers)
    min_cols = lead_count + spec.min_data_cols
    col_count = len(rows[0])
    if col_count < min_cols:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): expected >= {min_cols} '
            f'columns, got {col_count}.')

    for row_idx in range(spec.header_rows):
        row = rows[row_idx]
        actual_lead = tuple(cell.strip() for cell in row[:lead_count])
        if len(row
              ) != col_count or actual_lead != spec.expected_leading_headers:
            raise KosisDownloadError(
                f'Table {spec.tbl_id} ({expected_years}): unexpected header '
                f'row {row_idx}: {row[:lead_count + 2]!r} (expected '
                f'{spec.expected_leading_headers!r}, width={col_count}).')

    if rows[spec.header_rows][0].strip() == spec.expected_leading_headers[0]:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): header depth exceeds '
            f'expected {spec.header_rows} rows.')

    for row_idx, row in enumerate(rows[spec.header_rows:],
                                  start=spec.header_rows):
        if len(row) != col_count:
            raise KosisDownloadError(
                f'Table {spec.tbl_id} ({expected_years}): ragged CSV row '
                f'{row_idx} has {len(row)} columns, expected {col_count}.')

    data_row_count = len(rows) - spec.header_rows
    if data_row_count < spec.min_data_rows:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): expected >= '
            f'{spec.min_data_rows} data rows, got {data_row_count}.')

    if spec.year_col_index is None:
        year_cells = rows[0][lead_count:]
    else:
        year_cells = [
            row[spec.year_col_index] for row in rows[spec.header_rows:]
        ]
    year_counts = collections.Counter(
        token for cell in year_cells
        if (token := _extract_year_token(cell)) is not None)
    missing_years = [
        str(year) for year in expected_years if str(year) not in year_counts
    ]
    if missing_years:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): CSV export missing '
            f'requested years {missing_years}; present={sorted(year_counts)}.')

    if spec.year_col_index is None:
        short_years = {
            str(year): year_counts[str(year)]
            for year in expected_years
            if year_counts[str(year)] < spec.min_cols_per_year
        }
        if short_years:
            raise KosisDownloadError(
                f'Table {spec.tbl_id} ({expected_years}): CSV export has fewer '
                f'than {spec.min_cols_per_year} columns for years '
                f'{short_years} (possible mid-year truncation).')
    else:
        short_years = {
            str(year): year_counts[str(year)]
            for year in expected_years
            if year_counts[str(year)] < spec.min_rows_per_year
        }
        if short_years:
            raise KosisDownloadError(
                f'Table {spec.tbl_id} ({expected_years}): CSV export has fewer '
                f'than {spec.min_rows_per_year} rows for years '
                f'{short_years} (possible trailing-row truncation).')

    return len(rows), col_count


def _count_rows_by_year(content: bytes,
                        spec: TableSpec) -> collections.Counter[str]:
    """Counts data rows per year for an already-validated row-axis CSV."""
    if spec.year_col_index is None:
        raise ValueError(f'Table {spec.tbl_id}: _count_rows_by_year requires '
                         'year_col_index to be set.')
    text = content.decode('utf-8-sig')
    rows = [row for row in csv.reader(io.StringIO(text), strict=True) if row]
    return collections.Counter(
        token for row in rows[spec.header_rows:]
        if (token := _extract_year_token(row[spec.year_col_index])) is not None)


def _build_export_form_data(
    spec: TableSpec,
    metadata: TableMetadata,
    class_codes: Mapping[str, Sequence[str]],
    years: Sequence[int],
) -> dict[str, str]:
    prd_value = 'Y,' + ','.join(str(year) for year in years) + ',@'
    field_list: list[dict[str, str]] = [{
        'targetId': 'PRD',
        'targetValue': '',
        'prdValue': prd_value,
    }]
    for item_id in metadata.item_ids:
        field_list.append({
            'targetId': 'ITM_ID',
            'targetValue': item_id,
            'prdValue': '',
        })

    class_all_arr: list[dict[str, str]] = []
    for idx, cid in enumerate(metadata.class_ids, start=1):
        class_all_arr.append({'objVarId': cid, 'ovlSn': str(idx)})
        for code in class_codes[cid]:
            field_list.append({
                'targetId': f'OV_L{idx}_ID',
                'targetValue': code,
                'prdValue': '',
            })

    form_data = dict(metadata.form_data)
    form_data.update({
        'rowAxis': spec.row_axis or metadata.row_axis,
        'colAxis': spec.col_axis or metadata.col_axis,
        'dataOpt': spec.data_opt or spec.language,
        'fieldList': json.dumps(field_list),
        'classAllArr': json.dumps(class_all_arr),
        'tableType': 'standard',
        'reqCellCnt': '50000',
        'periodCo': '99',
        'downGridFileType': 'csv',
        'downGridCsvType': 'UTF-8',
        'downGridCsv': 'Y',
        'downSort': 'asc',
        'pointType': 'original',
        'smblYn': 'N',
        'expDash': 'Y',
        'view': 'csv',
        'viewKind': '2',
        'viewSubKind': '2_3',
    })
    return form_data


def _needs_tree_info(
    metadata: TableMetadata,
    selections: Mapping[str, ClassSelection],
    tbl_id: str,
) -> bool:
    needs_tree = False
    for cid in metadata.class_ids:
        selection = selections.get(cid)
        default_codes = metadata.default_class_codes.get(cid, ())
        if selection is not None and selection.codes:
            if any(code not in default_codes for code in selection.codes):
                needs_tree = True
        elif selection is not None and selection.required_levels():
            for lvl in sorted(selection.required_levels()):
                if (cid, lvl) not in metadata.class_level_counts:
                    raise KosisDownloadError(
                        f'Table {tbl_id}: missing classLvlObj count for '
                        f'({cid!r}, level {lvl}).')
                expected = metadata.class_level_counts[(cid, lvl)]
                present = len(
                    metadata.default_class_by_level.get((cid, lvl), ()))
                if present < expected or (expected == 0 and present == 0):
                    needs_tree = True
        else:
            if cid not in metadata.class_level_totals:
                raise KosisDownloadError(
                    f'Table {tbl_id}: missing classLvlObj total for '
                    f'classification {cid!r}.')
            if len(default_codes) < metadata.class_level_totals[cid]:
                needs_tree = True
    return needs_tree


def _resolve_class_codes(
    session: requests.Session,
    spec: TableSpec,
    metadata: TableMetadata,
    request_kwargs: Mapping[str, Any],
) -> dict[str, list[str]]:
    selections = dict(spec.class_selections)
    unknown = sorted(set(selections) - set(metadata.class_ids))
    if unknown:
        raise KosisDownloadError(
            f'Table {spec.tbl_id}: class_selections references unknown '
            f'class_ids {unknown}; available={metadata.class_ids}.')
    if (spec.batch_class_id is not None and
            spec.batch_class_id not in metadata.class_ids):
        raise KosisDownloadError(
            f'Table {spec.tbl_id}: batch_class_id {spec.batch_class_id!r} '
            f'not in available class_ids {metadata.class_ids}.')

    entries: dict[str, list[tuple[int | None, str]]] = {
        cid: list(metadata.default_class_entries.get(cid, ()))
        for cid in metadata.class_ids
    }
    if _needs_tree_info(metadata, selections, spec.tbl_id):
        default_cls_arr = [{
            'objVarId': cid,
            'data': lvl_codes,
            'classType': lvl,
            'classLvlCnt': len(lvl_codes),
        } for (cid, lvl), lvl_codes in metadata.default_class_by_level.items()]
        class_all_arr = [{
            'objVarId': cid,
            'ovlSn': str(idx),
        } for idx, cid in enumerate(metadata.class_ids, start=1)]
        class_set = [{
            'objVarId': cid,
            'ovlSn': str(idx),
            'visible': 'true',
        } for idx, cid in enumerate(metadata.class_ids, start=1)]

        tree_form = dict(metadata.form_data)
        tree_form.update({
            'defaultItmArr': json.dumps([{
                'data': metadata.default_item_ids
            }]),
            'defaultClassArr': json.dumps(default_cls_arr),
            # KOSIS expects the parameter spelled "defaulPeriodArr" (no "t").
            'defaulPeriodArr': json.dumps({'Y': metadata.default_period_years}),
            'classAllArr': json.dumps(class_all_arr),
            'classSet': json.dumps(class_set),
            'rowAxis': metadata.row_axis,
            'colAxis': metadata.col_axis,
        })
        response = request_with_retry(session,
                                      'POST',
                                      TREE_INFO_URL,
                                      data=tree_form,
                                      **request_kwargs)
        entries = parse_tree_info_entries(
            response.content.decode('utf-8', errors='replace'),
            metadata.class_ids,
            entries,
            metadata.class_level_totals,
            spec.tbl_id,
        )

    return {
        cid:
            apply_class_selection(entries[cid], selections.get(cid), cid,
                                  spec.tbl_id) for cid in metadata.class_ids
    }


def _iter_class_batches(
    spec: TableSpec,
    class_codes: Mapping[str, Sequence[str]],
) -> list[tuple[str, dict[str, list[str]]]]:
    """Splits ``spec.batch_class_id`` into bounded batches with file suffixes."""
    base = {cid: list(codes) for cid, codes in class_codes.items()}
    if spec.batch_class_id is None or spec.batch_size is None:
        return [('', base)]
    target_codes = base[spec.batch_class_id]
    batches: list[tuple[str, dict[str, list[str]]]] = []
    for part_idx, start in enumerate(range(0, len(target_codes),
                                           spec.batch_size),
                                     start=1):
        batch_map = dict(base)
        batch_map[spec.batch_class_id] = target_codes[start:start +
                                                      spec.batch_size]
        batches.append((f'_p{part_idx:02d}', batch_map))
    return batches


def _download_chunk_bytes(
    session: requests.Session,
    spec: TableSpec,
    metadata: TableMetadata,
    class_codes: Mapping[str, Sequence[str]],
    years: Sequence[int],
    request_kwargs: Mapping[str, Any],
) -> tuple[bytes, int, int]:
    export_form = _build_export_form_data(spec, metadata, class_codes, years)
    grid_resp = request_with_retry(session,
                                   'POST',
                                   DOWN_GRID_URL,
                                   data=export_form,
                                   **request_kwargs)
    try:
        grid_payload = json.loads(grid_resp.content.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({list(years)}): {DOWN_GRID_URL} returned '
            f'non-JSON response (bytes={len(grid_resp.content)}).') from exc

    file_token = (grid_payload.get('file')
                  if isinstance(grid_payload, Mapping) else None)
    if not isinstance(file_token, str) or not file_token.strip():
        payload_for_log = redaction.redact_dict(grid_payload)
        safe_payload = redaction.redact_text(repr(payload_for_log))
        if len(safe_payload) > _MAX_ERROR_PAYLOAD_CHARS:
            safe_payload = (
                f'{safe_payload[:_MAX_ERROR_PAYLOAD_CHARS]}...(truncated)')
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({list(years)}): {DOWN_GRID_URL} response '
            f'missing "file" token: {safe_payload}.')

    download_form = dict(export_form)
    download_form['file'] = file_token
    csv_resp = request_with_retry(session,
                                  'POST',
                                  DOWN_NORMAL_URL,
                                  data=download_form,
                                  **request_kwargs)
    content_type = str(csv_resp.headers.get('Content-Type', '') or '')
    row_count, col_count = validate_csv_bytes(csv_resp.content, spec, years,
                                              content_type)
    return csv_resp.content, row_count, col_count


def _publish_table_chunks(
    output_dir: str,
    table_name: str,
    staged_chunks: Sequence[tuple[str, bytes]],
) -> list[str]:
    """Atomically writes all chunks for one table and removes stale chunks."""
    if not staged_chunks:
        raise ValueError(
            f'Table {table_name}: staged_chunks must be non-empty.')
    os.makedirs(output_dir, exist_ok=True)
    temp_paths: list[tuple[str, str]] = []
    try:
        for filename, content in staged_chunks:
            with tempfile.NamedTemporaryFile(
                    dir=output_dir,
                    prefix=f'.tmp_{table_name}_',
                    suffix='.csv',
                    delete=False,
            ) as tmp_file:
                temp_paths.append(
                    (tmp_file.name, os.path.join(output_dir, filename)))
                tmp_file.write(content)

        published: list[str] = []
        while temp_paths:
            tmp_path, final_path = temp_paths[0]
            os.replace(tmp_path, final_path)
            temp_paths.pop(0)
            published.append(final_path)
    finally:
        for tmp_path, _ in temp_paths:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    # Remove superseded chunks from prior runs (for example when a new year
    # turns *_2025_2026.csv into *_2025_2027.csv, or batch counts change) so
    # globbing never reads overlapping years or rows twice.
    keep_names = {filename for filename, _ in staged_chunks}
    chunk_re = re.compile(
        rf'^{re.escape(table_name)}_\d{{4}}_\d{{4}}(?:_p\d+)?\.csv$')
    for existing in sorted(os.listdir(output_dir)):
        if chunk_re.match(existing) and existing not in keep_names:
            stale_path = os.path.join(output_dir, existing)
            os.unlink(stale_path)
            log_util.log_struct(
                'INFO',
                'Removed superseded KOSIS chunk CSV',
                {
                    'table': table_name,
                    'path': stale_path
                },
            )
    return published


def _validate_year_options(
    spec: TableSpec,
    *,
    end_year: int | None,
    chunk_size: int,
) -> int | None:
    """Validates ``chunk_size`` and ``end_year`` and returns effective end year."""
    if not 1 <= chunk_size <= MAX_CHUNK_YEARS:
        raise ValueError(f'chunk_size must be between 1 and {MAX_CHUNK_YEARS}, '
                         f'got {chunk_size}.')
    effective_end_year = spec.fixed_end_year
    if end_year is not None:
        effective_end_year = (end_year if effective_end_year is None else min(
            effective_end_year, end_year))
    if (effective_end_year is not None and
            effective_end_year < spec.start_year):
        raise ValueError(
            f'Table {spec.tbl_id}: end_year ({effective_end_year}) must be '
            f'>= start_year ({spec.start_year}).')
    return effective_end_year


def download_table(
    spec: TableSpec,
    output_dir: str,
    *,
    session: requests.Session | None = None,
    end_year: int | None = None,
    chunk_size: int = DEFAULT_CHUNK_YEARS,
    timeout: int = DEFAULT_TIMEOUT_SECS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_delay: float = DEFAULT_RETRY_DELAY_SECS,
    retry_backoff: float = DEFAULT_RETRY_BACKOFF,
) -> list[str]:
    """Downloads all year/class chunks for one KOSIS table as raw CSV files."""
    effective_end_year = _validate_year_options(spec,
                                                end_year=end_year,
                                                chunk_size=chunk_size)
    request_kwargs = {
        'timeout': timeout,
        'max_retries': max_retries,
        'retry_delay': retry_delay,
        'retry_backoff': retry_backoff,
    }

    server_type = 'service_en' if spec.language == 'en' else 'service'
    owns_session = session is None
    active_session = create_session() if owns_session else session
    try:
        request_with_retry(
            active_session,
            'GET',
            STAT_HTML_URL,
            params={
                'orgId': spec.org_id,
                'tblId': spec.tbl_id,
                'vw_cd': spec.view_code,
                'list_id': spec.list_id,
                'language': spec.language,
                'conn_path': spec.view_code,
            },
            **request_kwargs,
        )
        content_resp = request_with_retry(
            active_session,
            'POST',
            STAT_HTML_CONTENT_URL,
            data={
                'orgId': spec.org_id,
                'tblId': spec.tbl_id,
                'vwCd': spec.view_code,
                'dbUser': 'NSI.',
                'language': spec.language,
                'conn_path': spec.view_code,
                'list_id': spec.list_id,
                'serverType': server_type,
                'dataOpt': spec.language,
            },
            **request_kwargs,
        )
        metadata = parse_table_metadata(
            content_resp.content.decode('utf-8', errors='replace'),
            spec.tbl_id,
        )
        chunks = select_and_chunk_years(
            metadata.available_years,
            start_year=spec.start_year,
            end_year=effective_end_year,
            chunk_size=chunk_size,
        )
        class_codes = _resolve_class_codes(active_session, spec, metadata,
                                           request_kwargs)
        batches = _iter_class_batches(spec, class_codes)

        log_util.log_struct(
            'INFO',
            'Resolved KOSIS table metadata',
            {
                'table': spec.name,
                'tbl_id': spec.tbl_id,
                'available_min_year': metadata.available_years[0],
                'available_max_year': metadata.available_years[-1],
                'selected_min_year': chunks[0][0],
                'selected_max_year': chunks[-1][-1],
                'chunk_count': len(chunks),
                'batch_count': len(batches),
                'class_counts': {
                    cid: len(vals) for cid, vals in class_codes.items()
                },
            },
        )

        staged_chunks: list[tuple[str, bytes]] = []
        for years in chunks:
            chunk_year_totals: collections.Counter[str] = collections.Counter()
            for suffix, batch_codes in batches:
                content, row_count, col_count = _download_chunk_bytes(
                    active_session, spec, metadata, batch_codes, years,
                    request_kwargs)
                if spec.min_total_rows_per_year is not None:
                    chunk_year_totals.update(_count_rows_by_year(content, spec))
                filename = f'{spec.name}_{years[0]}_{years[-1]}{suffix}.csv'
                staged_chunks.append((filename, content))
                log_util.log_struct(
                    'INFO',
                    'Downloaded and validated KOSIS CSV chunk',
                    {
                        'table': spec.name,
                        'tbl_id': spec.tbl_id,
                        'filename': filename,
                        'years': years,
                        'rows': row_count,
                        'cols': col_count,
                        'bytes': len(content),
                    },
                )
            if spec.min_total_rows_per_year is not None:
                short_totals = {
                    str(year): chunk_year_totals[str(year)] for year in years if
                    chunk_year_totals[str(year)] < spec.min_total_rows_per_year
                }
                if short_totals:
                    raise KosisDownloadError(
                        f'Table {spec.tbl_id} ({years}): combined CSV batches '
                        f'have fewer than {spec.min_total_rows_per_year} rows '
                        f'for years {short_totals} (possible truncation).')
    finally:
        if owns_session:
            active_session.close()

    return _publish_table_chunks(output_dir, spec.name, staged_chunks)


def download_all(
    output_dir: str,
    *,
    tables: Sequence[TableSpec],
    import_label: str,
    end_year: int | None = None,
    chunk_size: int = DEFAULT_CHUNK_YEARS,
    timeout: int = DEFAULT_TIMEOUT_SECS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_delay: float = DEFAULT_RETRY_DELAY_SECS,
    retry_backoff: float = DEFAULT_RETRY_BACKOFF,
) -> list[str]:
    """Downloads all configured KOSIS tables for one import."""
    if not 1 <= chunk_size <= MAX_CHUNK_YEARS:
        raise ValueError(f'chunk_size must be between 1 and {MAX_CHUNK_YEARS}, '
                         f'got {chunk_size}.')
    for spec in tables:
        _validate_year_options(spec, end_year=end_year, chunk_size=chunk_size)
    written: list[str] = []
    for spec in tables:
        written.extend(
            download_table(
                spec,
                output_dir,
                end_year=end_year,
                chunk_size=chunk_size,
                timeout=timeout,
                max_retries=max_retries,
                retry_delay=retry_delay,
                retry_backoff=retry_backoff,
            ))
    log_util.log_struct(
        'INFO',
        f'Completed all KOSIS {import_label} downloads',
        {
            'output_dir': output_dir,
            'table_count': len(tables),
            'file_count': len(written),
        },
    )
    return written


def resolve_output_dir(script_dir: str, raw_output_dir: str) -> str:
    """Resolves ``raw_output_dir`` relative to ``script_dir`` if not absolute."""
    if os.path.isabs(raw_output_dir):
        return raw_output_dir
    return os.path.abspath(os.path.join(script_dir, raw_output_dir))


def define_common_flags(
    default_chunk_years: int = DEFAULT_CHUNK_YEARS,
    flag_values: flags.FlagValues | None = None,
) -> None:
    """Registers shared CLI flags; call only under ``if __name__ == '__main__'``."""
    fv = flags.FLAGS if flag_values is None else flag_values
    flags.DEFINE_string(
        'output_dir',
        'source_files',
        'Directory for raw downloaded KOSIS CSV files (relative to the '
        'download script directory if not absolute).',
        flag_values=fv,
    )
    flags.DEFINE_integer(
        'end_year',
        None,
        'Optional inclusive maximum year to download. Defaults to the latest '
        'year published on KOSIS for each table (capped by fixed_end_year for '
        'archived tables).',
        lower_bound=1900,
        flag_values=fv,
    )
    flags.DEFINE_integer(
        'chunk_years',
        default_chunk_years,
        f'Number of years per KOSIS CSV export request (1..{MAX_CHUNK_YEARS}).',
        lower_bound=1,
        upper_bound=MAX_CHUNK_YEARS,
        flag_values=fv,
    )
    flags.DEFINE_integer(
        'timeout_secs',
        DEFAULT_TIMEOUT_SECS,
        'Per-request HTTP timeout in seconds.',
        lower_bound=1,
        flag_values=fv,
    )
    flags.DEFINE_integer(
        'max_retries',
        DEFAULT_MAX_RETRIES,
        'Maximum attempts per HTTP request for transient failures.',
        lower_bound=1,
        flag_values=fv,
    )
    flags.DEFINE_float(
        'retry_delay_secs',
        DEFAULT_RETRY_DELAY_SECS,
        'Initial backoff delay in seconds between retries.',
        lower_bound=0.0,
        flag_values=fv,
    )
    flags.DEFINE_float(
        'retry_backoff',
        DEFAULT_RETRY_BACKOFF,
        'Exponential backoff multiplier between retries.',
        lower_bound=1.0,
        flag_values=fv,
    )
    flags.DEFINE_bool(
        'enable_cloud_logging',
        True,
        'Enable structured Google Cloud logging when running on GCP.',
        flag_values=fv,
    )
