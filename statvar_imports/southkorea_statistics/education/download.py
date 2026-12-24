#!/usr/bin/env python3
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
"""Downloads raw KEDI education summary CSVs from KOSIS (orgId=334).

Fetches all five annual SouthKorea_Education tables published by the Korean
Educational Development Institute (KEDI) on the Korean Statistical Information
Service (KOSIS) without credentials:
  - DT_1963003_001: Summary of Kindergarten (from 2014)
  - DT_1963003_002: Summary of Elementary School (from 2011)
  - DT_1963003_003: Summary of Middle School (from 2013)
  - DT_1963003_004: Summary of High School (from 2013)
  - DT_1963003_011: Summary of Junior College (from 2013)

Available annual years are discovered dynamically from KOSIS's
statHtmlContent.do page so newly published years are picked up automatically.
Each table is exported in <=5-year chunks (default 4 years to stay below
KOSIS's per-export column/cell limit on High School) and written unchanged as
raw UTF-8 CSV bytes to deterministic filenames:
  <output_dir>/<table_name>_<start_year>_<end_year>.csv

Why requests.Session is used instead of util/download_util.py or
util/download_util_script.py:
  1. KOSIS's CSV export workflow (statHtml.do -> statHtmlContent.do ->
     treeInfo.do -> downGrid.do -> downNormal.do) requires a persistent
     session cookie jar across sequential requests.
  2. Its POST endpoints require application/x-www-form-urlencoded form bodies
     (data=...), whereas util/download_util.py:request_url() is stateless and
     sends POST payloads as JSON (json=params), and
     util/download_util_script.py only supports GET and HEAD requests.

Usage:
  python3 download.py --output_dir=source_files
"""

from collections.abc import Mapping, Sequence
import csv
import dataclasses
from html.parser import HTMLParser
import io
import json
import os
import re
import sys
import tempfile
import time
from typing import Any

from absl import app
from absl import flags
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_SCRIPT_DIR, '../../..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from util import log_util
from util import redaction

FLAGS = flags.FLAGS

KOSIS_BASE_URL = 'https://kosis.kr/statHtml'
STAT_HTML_URL = f'{KOSIS_BASE_URL}/statHtml.do'
STAT_HTML_CONTENT_URL = f'{KOSIS_BASE_URL}/statHtmlContent.do'
TREE_INFO_URL = f'{KOSIS_BASE_URL}/treeInfo.do'
DOWN_GRID_URL = f'{KOSIS_BASE_URL}/downGrid.do'
DOWN_NORMAL_URL = f'{KOSIS_BASE_URL}/downNormal.do'

ORG_ID = '334'
VIEW_CODE = 'MT_ETITLE'
LIST_ID = 'H1_2'
MAX_CHUNK_YEARS = 5
DEFAULT_CHUNK_YEARS = 4
DEFAULT_TIMEOUT_SECS = 60
DEFAULT_MAX_RETRIES = 4
DEFAULT_RETRY_DELAY_SECS = 2.0
DEFAULT_RETRY_BACKOFF = 2.0

_EXPECTED_COL0 = 'By province(1)'
_EXPECTED_COL1 = 'Classification(1)'
_TRANSIENT_STATUS_CODES = frozenset({408, 429})
_YEAR_RE = re.compile(r'^\d{4}$')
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
_TREE_CODE_RE = re.compile(r'obj\.value\s*=\s*"([^"]+)"\s*\+\s*"@"')
_HTML_PREFIX_RE = re.compile(r'^\s*<(?:!doctype|html|head|body|script)\b',
                             re.IGNORECASE)

_DEFAULT_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36',
    'Referer': STAT_HTML_CONTENT_URL,
    'X-Requested-With': 'XMLHttpRequest',
}


@dataclasses.dataclass(frozen=True)
class TableSpec:
    """Configuration for one KOSIS KEDI annual education summary table."""

    name: str
    tbl_id: str
    start_year: int
    header_rows: int


# start_year values preserve existing SouthKorea_Education KG coverage and
# match each table's *_metadata.csv.
TABLES: tuple[TableSpec, ...] = (
    TableSpec('elementary_school', 'DT_1963003_002', 2011, 3),
    TableSpec('high_school', 'DT_1963003_004', 2013, 5),
    TableSpec('junior_college', 'DT_1963003_011', 2013, 4),
    TableSpec('kindergarten', 'DT_1963003_001', 2014, 3),
    TableSpec('middle_school', 'DT_1963003_003', 2013, 4),
)


@dataclasses.dataclass(frozen=True)
class TableMetadata:
    """Parsed form parameters and dimension metadata from statHtmlContent.do."""

    form_data: dict[str, str]
    class_ids: list[str]
    default_class_codes: dict[str, list[str]]
    default_class_by_level: dict[tuple[str, int], list[str]]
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


def _create_session() -> requests.Session:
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
    for attempt in range(1, max_retries + 1):
        status_code: int | None = None
        try:
            response = session.request(
                method_upper,
                url,
                params=params,
                data=data,
                timeout=timeout,
            )
            status_code = response.status_code
            body_bytes = len(response.content)
            if _is_transient_status(status_code):
                raise _TransientKosisError(
                    f'Transient HTTP {status_code} for {method_upper} '
                    f'{safe_url}')
            if not response.ok:
                log_util.log_struct(
                    'ERROR',
                    'KOSIS HTTP request failed with non-retryable status',
                    {
                        'url': safe_url,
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
            will_retry = attempt < max_retries
            log_util.log_struct(
                'WARNING' if will_retry else 'ERROR',
                'KOSIS HTTP request encountered transient error',
                {
                    'url': safe_url,
                    'method': method_upper,
                    'query_params': safe_params,
                    'request_body': safe_body,
                    'status_code': status_code,
                    'status': 'retry' if will_retry else 'failure',
                    'attempt': attempt,
                    'max_retries': max_retries,
                    'error_type': type(exc).__name__,
                    'error': redaction.redact_text(str(exc)),
                },
            )
            if will_retry and retry_delay > 0:
                time.sleep(retry_delay * (retry_backoff**(attempt - 1)))
        except requests.exceptions.RequestException as exc:
            if not isinstance(exc, requests.exceptions.HTTPError):
                log_util.log_struct(
                    'ERROR',
                    'KOSIS HTTP request failed with non-retryable error',
                    {
                        'url': safe_url,
                        'method': method_upper,
                        'query_params': safe_params,
                        'request_body': safe_body,
                        'status': 'failure',
                        'attempt': attempt,
                        'max_retries': max_retries,
                        'error_type': type(exc).__name__,
                        'error': redaction.redact_text(str(exc)),
                    },
                )
            raise

    raise KosisDownloadError(
        f'Exhausted {max_retries} attempts for {method_upper} {safe_url}: '
        f'{last_error}') from last_error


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
    default_class_by_level: dict[tuple[str, int], list[str]] = {}
    for entry in _DEFAULT_TEMP_CLASS_RE.findall(html_text):
        try:
            cid, rest = entry.split('^', 1)
            lvl_str, code = rest.split('#', 1)
            lvl = int(lvl_str)
        except ValueError as exc:
            raise KosisDownloadError(
                f'Table {tbl_id}: malformed defaultTempClass entry '
                f'{entry!r}.') from exc
        codes = default_class_codes.setdefault(cid, [])
        if code not in codes:
            codes.append(code)
        lvl_codes = default_class_by_level.setdefault((cid, lvl), [])
        if code not in lvl_codes:
            lvl_codes.append(code)

    class_level_totals: dict[str, int] = {}
    for cid, _, cnt_str in _CLASS_LVL_RE.findall(html_text):
        class_level_totals[cid] = class_level_totals.get(cid, 0) + int(cnt_str)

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

    if not default_period_years:
        default_period_years = [available_years[-1]]

    return TableMetadata(
        form_data=parser.form_data,
        class_ids=class_ids,
        default_class_codes=default_class_codes,
        default_class_by_level=default_class_by_level,
        class_level_totals=class_level_totals,
        default_item_ids=default_item_ids or list(item_ids),
        item_ids=item_ids,
        row_axis=row_axis,
        col_axis=col_axis,
        available_years=available_years,
        default_period_years=default_period_years,
    )


def parse_tree_info_codes(
    tree_html: str,
    class_ids: Sequence[str],
    fallback_codes: Mapping[str, Sequence[str]],
    class_level_totals: Mapping[str, int],
    tbl_id: str,
) -> dict[str, list[str]]:
    """Parses full classification code lists from a KOSIS treeInfo.do body."""
    blocks = _TREE_BLOCK_SPLIT_RE.split(tree_html)
    if len(blocks) - 1 < len(class_ids):
        raise KosisDownloadError(
            f'Table {tbl_id}: expected {len(class_ids)} tempClassArr blocks '
            f'from {TREE_INFO_URL}, found {len(blocks) - 1}.')

    resolved = {cid: list(fallback_codes.get(cid, ())) for cid in class_ids}
    for idx, cid in enumerate(class_ids):
        codes = list(dict.fromkeys(_TREE_CODE_RE.findall(blocks[idx + 1])))
        if codes:
            resolved[cid] = codes
        expected = class_level_totals.get(cid, 0)
        if not resolved[cid] or len(resolved[cid]) < expected:
            raise KosisDownloadError(
                f'Table {tbl_id}: classification {cid} returned '
                f'{len(resolved[cid])} codes from {TREE_INFO_URL}, '
                f'expected at least {expected}.')
    return resolved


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
    """Validates a raw KOSIS CSV export and returns (row_count, col_count).

    Rejects empty payloads, HTML soft-error pages, invalid UTF-8, unexpected
    header depth/labels, ragged rows, and missing requested years (which would
    indicate silent truncation by KOSIS's export cell/column limit).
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

    rows = [row for row in csv.reader(io.StringIO(text)) if row]
    if len(rows) <= spec.header_rows:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): expected more than '
            f'{spec.header_rows} header rows, got {len(rows)}.')

    col_count = len(rows[0])
    if col_count < 3:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): expected >= 3 columns, '
            f'got {col_count}.')

    for row_idx in range(spec.header_rows):
        row = rows[row_idx]
        if (len(row) != col_count or row[0].strip() != _EXPECTED_COL0 or
                row[1].strip() != _EXPECTED_COL1):
            raise KosisDownloadError(
                f'Table {spec.tbl_id} ({expected_years}): unexpected header '
                f'row {row_idx}: {row[:4]!r} (expected {_EXPECTED_COL0!r}, '
                f'{_EXPECTED_COL1!r}, width={col_count}).')

    if rows[spec.header_rows][0].strip() == _EXPECTED_COL0:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): header depth exceeds '
            f'expected {spec.header_rows} rows.')

    for row_idx, row in enumerate(rows[spec.header_rows:],
                                  start=spec.header_rows):
        if len(row) != col_count:
            raise KosisDownloadError(
                f'Table {spec.tbl_id} ({expected_years}): ragged CSV row '
                f'{row_idx} has {len(row)} columns, expected {col_count}.')

    present_years = {cell.strip() for cell in rows[0][2:] if cell.strip()}
    missing_years = [
        str(year) for year in expected_years if str(year) not in present_years
    ]
    if missing_years:
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({expected_years}): CSV export missing '
            f'requested years {missing_years}; present={sorted(present_years)}.'
        )

    return len(rows), col_count


def _build_export_form_data(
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
        'rowAxis': metadata.row_axis,
        'colAxis': metadata.col_axis,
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


def _resolve_class_codes(
    session: requests.Session,
    metadata: TableMetadata,
    tbl_id: str,
    request_kwargs: Mapping[str, Any],
) -> dict[str, list[str]]:
    codes = {
        cid: list(metadata.default_class_codes.get(cid, ()))
        for cid in metadata.class_ids
    }
    needs_tree = any(
        len(codes[cid]) < metadata.class_level_totals.get(cid, 0)
        for cid in metadata.class_ids)
    if not needs_tree:
        return codes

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
        # KOSIS expects the parameter spelled "defaulPeriodArr" (without "t").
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
    return parse_tree_info_codes(
        response.content.decode('utf-8', errors='replace'),
        metadata.class_ids,
        codes,
        metadata.class_level_totals,
        tbl_id,
    )


def _download_chunk_bytes(
    session: requests.Session,
    spec: TableSpec,
    metadata: TableMetadata,
    class_codes: Mapping[str, Sequence[str]],
    years: Sequence[int],
    request_kwargs: Mapping[str, Any],
) -> tuple[bytes, int, int]:
    export_form = _build_export_form_data(metadata, class_codes, years)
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
        raise KosisDownloadError(
            f'Table {spec.tbl_id} ({list(years)}): {DOWN_GRID_URL} response '
            f'missing "file" token: {grid_payload!r}.')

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
    # turns *_2025_2026.csv into *_2025_2027.csv) so globbing never reads
    # overlapping years twice.
    keep_names = {filename for filename, _ in staged_chunks}
    chunk_re = re.compile(rf'^{re.escape(table_name)}_\d{{4}}_\d{{4}}\.csv$')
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
    """Downloads all year chunks for one KOSIS KEDI table as raw CSV files."""
    request_kwargs = {
        'timeout': timeout,
        'max_retries': max_retries,
        'retry_delay': retry_delay,
        'retry_backoff': retry_backoff,
    }
    owns_session = session is None
    active_session = _create_session() if owns_session else session
    try:
        request_with_retry(
            active_session,
            'GET',
            STAT_HTML_URL,
            params={
                'orgId': ORG_ID,
                'tblId': spec.tbl_id,
                'vw_cd': VIEW_CODE,
                'list_id': LIST_ID,
                'language': 'en',
                'conn_path': VIEW_CODE,
            },
            **request_kwargs,
        )
        content_resp = request_with_retry(
            active_session,
            'POST',
            STAT_HTML_CONTENT_URL,
            data={
                'orgId': ORG_ID,
                'tblId': spec.tbl_id,
                'vwCd': VIEW_CODE,
                'dbUser': 'NSI.',
                'language': 'en',
                'conn_path': VIEW_CODE,
                'list_id': LIST_ID,
                'serverType': 'service_en',
                'dataOpt': 'en',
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
            end_year=end_year,
            chunk_size=chunk_size,
        )
        class_codes = _resolve_class_codes(active_session, metadata,
                                           spec.tbl_id, request_kwargs)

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
                'class_counts': {
                    cid: len(vals) for cid, vals in class_codes.items()
                },
            },
        )

        staged_chunks: list[tuple[str, bytes]] = []
        for years in chunks:
            content, row_count, col_count = _download_chunk_bytes(
                active_session, spec, metadata, class_codes, years,
                request_kwargs)
            filename = f'{spec.name}_{years[0]}_{years[-1]}.csv'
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
    finally:
        if owns_session:
            active_session.close()

    return _publish_table_chunks(output_dir, spec.name, staged_chunks)


def download_all(
    output_dir: str,
    *,
    tables: Sequence[TableSpec] = TABLES,
    end_year: int | None = None,
    chunk_size: int = DEFAULT_CHUNK_YEARS,
    timeout: int = DEFAULT_TIMEOUT_SECS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_delay: float = DEFAULT_RETRY_DELAY_SECS,
    retry_backoff: float = DEFAULT_RETRY_BACKOFF,
) -> list[str]:
    """Downloads all configured KOSIS KEDI education tables."""
    if not 1 <= chunk_size <= MAX_CHUNK_YEARS:
        raise ValueError(f'chunk_size must be between 1 and {MAX_CHUNK_YEARS}, '
                         f'got {chunk_size}.')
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
        'Completed all KOSIS education downloads',
        {
            'output_dir': output_dir,
            'table_count': len(tables),
            'file_count': len(written),
        },
    )
    return written


def _resolve_output_dir(raw_output_dir: str) -> str:
    if os.path.isabs(raw_output_dir):
        return raw_output_dir
    return os.path.abspath(os.path.join(_SCRIPT_DIR, raw_output_dir))


def _define_flags() -> None:
    """Defines command-line flags for download.py."""
    flags.DEFINE_string(
        'output_dir',
        'source_files',
        'Directory for raw downloaded KOSIS CSV files (relative to this '
        'script directory if not absolute).',
    )
    flags.DEFINE_integer(
        'end_year',
        None,
        'Optional inclusive maximum year to download. Defaults to the latest '
        'year published on KOSIS for each table.',
    )
    flags.DEFINE_integer(
        'chunk_years',
        DEFAULT_CHUNK_YEARS,
        f'Number of years per KOSIS CSV export request (1..{MAX_CHUNK_YEARS}).',
    )
    flags.DEFINE_integer(
        'timeout_secs',
        DEFAULT_TIMEOUT_SECS,
        'Per-request HTTP timeout in seconds.',
    )
    flags.DEFINE_integer(
        'max_retries',
        DEFAULT_MAX_RETRIES,
        'Maximum attempts per HTTP request for transient failures.',
    )
    flags.DEFINE_float(
        'retry_delay_secs',
        DEFAULT_RETRY_DELAY_SECS,
        'Initial backoff delay in seconds between retries.',
    )
    flags.DEFINE_float(
        'retry_backoff',
        DEFAULT_RETRY_BACKOFF,
        'Exponential backoff multiplier between retries.',
    )
    flags.DEFINE_bool(
        'enable_cloud_logging',
        True,
        'Enable structured Google Cloud logging when running on GCP.',
    )


def main(argv: Sequence[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError(f'Unexpected positional arguments: {argv[1:]}')
    log_util.configure_logging(FLAGS.enable_cloud_logging)
    output_dir = _resolve_output_dir(FLAGS.output_dir)
    download_all(
        output_dir=output_dir,
        end_year=FLAGS.end_year,
        chunk_size=FLAGS.chunk_years,
        timeout=FLAGS.timeout_secs,
        max_retries=FLAGS.max_retries,
        retry_delay=FLAGS.retry_delay_secs,
        retry_backoff=FLAGS.retry_backoff,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
