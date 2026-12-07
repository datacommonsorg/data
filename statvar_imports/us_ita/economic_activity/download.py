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
"""Downloads US ITA TradeStats Express merchandise trade tables via Tableau VizQL.

This script discovers the live Tableau Server workbook URLs embedded on the
International Trade Administration (ITA) TradeStats Express pages on trade.gov
and extracts multi-year annual trade tables (Exports, Imports, Trade Balance,
and Trade Balance / Two-Way Trade across partner countries and geographic
regions into long-format CSV files under --output_dir.

Why util/download_util.py and util/download_util_script.py cannot be used here:
1. util/download_util.py:request_url() uses stateless requests.get()/post()
   calls without a persistent requests.Session, dropping the sticky cookies
   required across Tableau VizQL's startSession -> bootstrapSession ->
   commands/tabdoc workflow.
2. util/download_util.py:request_url() sends POST payloads via json=params
   (application/json), whereas Tableau VizQL commands require
   application/x-www-form-urlencoded form bodies (data=...).
3. util/download_util_script.py only supports single-file HEAD/GET downloads
   and appends '.xlsx' when URLs lack a file extension.
4. util/download_util.py:request_url() calls requests_cache.install_cache(),
   globally monkey-patching requests.Session and writing an http_cache.sqlite
   file in the working directory, which interferes with stateful VizQL POSTs.

Usage:
  python3 download.py --output_dir=source_files
"""

import csv
import html
import json
import os
import re
import tempfile
import time
from typing import Any
import urllib.parse

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
FLAGS = flags.FLAGS

PARTNERS_LANDING_URL = ('https://www.trade.gov/data-visualization/'
                        'tradestats-express-us-trade-product')
PRODUCTS_LANDING_URL = ('https://www.trade.gov/data-visualization/'
                        'tradestats-express-us-trade-products')

FLOW_SLUGS = {
    'Exports': 'exports',
    'Imports': 'imports',
    'Trade Balance': 'trade_balance',
    'Two-Way Trade': 'two_way_trade',
}

PARTNER_TYPE_CONFIGS = {
    'country': {
        'landing_url': PARTNERS_LANDING_URL,
        'region_type': 'Country',
    },
    'geo_region': {
        'landing_url': PRODUCTS_LANDING_URL,
        'region_type': 'Geographic Region',
    },
}

COUNTRY_HEADER = ['Country', 'Flow', 'Unit', 'Product', 'Year', 'Value']
GEO_REGION_HEADER = [
    'Product',
    'Flow',
    'Country',
    'Product Classification',
    'Unit',
    'Year',
    'Value',
]

MAX_FILTER_SLICES = 500
_SOFT_404_MARKERS = ('page not found', '404 not found')
_IFRAME_SRC_RE = re.compile(
    r'<iframe\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_TITLE_RE = re.compile(r'<title\b[^>]*>(.*?)</title>',
                       re.IGNORECASE | re.DOTALL)


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_SCRIPT_DIR, 'source_files'),
        'Directory where downloaded long-format CSV files are written.',
    )
    flags.DEFINE_integer(
        'start_year',
        2009,
        'Start year parameter selected in the TradeStats Express dashboard.',
    )
    flags.DEFINE_string(
        'classification',
        'NAICS-3',
        'Product classification parameter (e.g., NAICS-3, NAICS-4, HS-2).',
    )
    flags.DEFINE_string(
        'flows',
        'Exports,Imports,Trade Balance,Two-Way Trade',
        'Comma-separated trade flows to download.',
    )
    flags.DEFINE_string(
        'partner_types',
        'country,geo_region',
        'Comma-separated partner types to download: country, geo_region.',
    )
    flags.DEFINE_integer(
        'max_slices',
        0,
        'Maximum filter slices per (partner_type, flow); 0 downloads all.',
    )
    flags.DEFINE_integer(
        'timeout',
        60,
        'HTTP request timeout in seconds.',
    )
    flags.DEFINE_integer(
        'retries',
        3,
        'Maximum number of HTTP attempts for transient errors.',
    )
    flags.DEFINE_float(
        'retry_delay',
        2.0,
        'Base delay in seconds for exponential backoff between retries.',
    )


def request_with_retry(
    session: requests.Session,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 60,
    retries: int = 3,
    retry_delay: float = 2.0,
) -> requests.Response:
    """Executes an HTTP request with retry/backoff and full request logging."""
    http_method = method.upper()
    max_attempts = max(1, retries)
    last_error: Exception | None = None

    for attempt in range(max_attempts):
        logging.info(
            'HTTP %s %s | params=%s | data=%s (attempt %d/%d)',
            http_method,
            url,
            params,
            data,
            attempt + 1,
            max_attempts,
        )
        try:
            response = session.request(
                method=http_method,
                url=url,
                params=params,
                data=data,
                headers=headers,
                timeout=timeout,
            )
            status_code = response.status_code
            if response.ok:
                logging.info(
                    'HTTP %s %s -> status=%d (success)',
                    http_method,
                    url,
                    status_code,
                )
                return response

            logging.info(
                'HTTP %s %s -> status=%d (failure)',
                http_method,
                url,
                status_code,
            )
            http_error = requests.HTTPError(
                f'HTTP {status_code} for {http_method} {url}',
                response=response,
            )
            if 400 <= status_code < 500 and status_code != 429:
                raise RuntimeError(
                    f'Permanent HTTP {status_code} from {http_method} {url} '
                    f'(params={params}, data={data})') from http_error
            last_error = http_error
        except requests.RequestException as exc:
            logging.info(
                'HTTP %s %s -> exception=%s (failure)',
                http_method,
                url,
                exc,
            )
            last_error = exc

        if attempt + 1 < max_attempts:
            time.sleep(retry_delay * (2**attempt))

    raise RuntimeError(
        f'Failed {http_method} {url} after {max_attempts} attempts '
        f'(params={params}, data={data}): {last_error}') from last_error


def _has_soft_404_title(body: str) -> str | None:
    """Returns the page title if it indicates a 404/error page, else None."""
    match = _TITLE_RE.search(body)
    if not match:
        return None
    title = html.unescape(match.group(1)).strip()
    title_lower = title.lower()
    if '404' in title_lower or 'page not found' in title_lower:
        return title
    return None


def discover_tableau_vizql_base(
    session: requests.Session,
    landing_url: str,
    *,
    timeout: int = 60,
    retries: int = 3,
    retry_delay: float = 2.0,
) -> str:
    """Fetches a trade.gov page and resolves the embedded Tableau VizQL URL."""
    response = request_with_retry(
        session,
        'GET',
        landing_url,
        timeout=timeout,
        retries=retries,
        retry_delay=retry_delay,
    )
    body = response.text

    soft_404_title = _has_soft_404_title(body)
    if soft_404_title is not None:
        raise RuntimeError(
            f'Soft 404 page returned by {landing_url} (title={soft_404_title!r}).'
        )

    for raw_src in _IFRAME_SRC_RE.findall(body):
        src = html.unescape(raw_src).strip()
        parsed = urllib.parse.urlparse(src)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            continue
        parts = [p for p in parsed.path.split('/') if p]
        if len(parts) >= 3 and parts[0] == 'views':
            workbook, view = parts[1], parts[2]
            return f'{parsed.scheme}://{parsed.netloc}/vizql/w/{workbook}/v/{view}'

    body_lower = body.lower()
    if any(marker in body_lower for marker in _SOFT_404_MARKERS):
        raise RuntimeError(
            f'Soft 404 detected (no Tableau iframe) on landing page: {landing_url}'
        )
    raise RuntimeError(
        f'No Tableau /views/ iframe found on landing page: {landing_url}')


def parse_bootstrap_chunks(raw_text: str) -> list[dict[str, Any]]:
    """Parses Tableau length-prefixed JSON chunks (`<len>;<json>...`)."""
    if not raw_text or not raw_text.strip():
        raise ValueError('Empty Tableau bootstrapSession response.')

    pos = 0
    total_len = len(raw_text)
    chunks: list[dict[str, Any]] = []

    while pos < total_len:
        semi_idx = raw_text.find(';', pos)
        if semi_idx == -1:
            raise ValueError(
                f'Malformed Tableau bootstrap chunk header at offset {pos}.')
        len_token = raw_text[pos:semi_idx]
        if not len_token.isdigit():
            raise ValueError(
                f'Invalid Tableau bootstrap chunk length {len_token!r} at {pos}.'
            )
        chunk_len = int(len_token)
        start = semi_idx + 1
        end = start + chunk_len
        if end > total_len:
            raise ValueError(
                f'Truncated Tableau bootstrap chunk: expected {chunk_len} bytes '
                f'from offset {start}, got {total_len - start}.')
        try:
            payload = json.loads(raw_text[start:end])
        except json.JSONDecodeError as exc:
            raise ValueError(
                f'Invalid JSON in Tableau bootstrap chunk at offset {start}: {exc}'
            ) from exc
        if not isinstance(payload, dict):
            raise ValueError(
                f'Expected dict in Tableau bootstrap chunk, got {type(payload)}.'
            )
        chunks.append(payload)
        pos = end

    if len(chunks) < 2:
        raise ValueError(
            f'Expected at least 2 Tableau bootstrap chunks, got {len(chunks)}.')
    return chunks


def update_data_segments(
    seg_store: dict[str, dict[str, list[Any]]],
    data_dict: dict[str, Any] | None,
) -> None:
    """Applies incremental Tableau dataDictionary updates to seg_store.

  Tableau encodes deleted segments as `null` (`None`), which must be removed
  rather than preserved, and replaces active segments by string ID.
  """
    if not data_dict:
        return
    segments = data_dict.get('dataSegments') or {}
    for seg_id, seg_val in segments.items():
        seg_key = str(seg_id)
        if seg_val is None:
            seg_store.pop(seg_key, None)
        else:
            seg_store[seg_key] = {
                col['dataType']: col['dataValues']
                for col in seg_val.get('dataColumns', [])
            }


def _build_flat_lookup(
        seg_store: dict[str, dict[str, list[Any]]]) -> dict[str, list[Any]]:
    """Concatenates dataDictionary segments ordered by numeric segment ID."""
    flat: dict[str, list[Any]] = {}
    for seg_key in sorted(seg_store.keys(), key=int):
        for data_type, values in seg_store[seg_key].items():
            flat.setdefault(data_type, []).extend(values)
    return flat


def _resolve_lookup_value(
    flat_lookup: dict[str, list[Any]],
    data_type: str,
    idx: int | None,
) -> Any:
    """Resolves a Tableau dataDictionary index (negative indices reference cstring)."""
    if idx is None:
        return None
    if idx < 0:
        cstrings = flat_lookup.get('cstring', [])
        pos = -idx - 1
        if not 0 <= pos < len(cstrings):
            raise ValueError(
                f'Out-of-range cstring index {idx} (pos={pos}, len={len(cstrings)}).'
            )
        return cstrings[pos]
    values = flat_lookup.get(data_type, [])
    if not 0 <= idx < len(values):
        raise ValueError(
            f'Out-of-range {data_type} index {idx} (len={len(values)}).')
    return values[idx]


def decode_viz_table(
    seg_store: dict[str, dict[str, list[Any]]],
    viz_data: dict[str, Any],
) -> list[dict[str, Any]]:
    """Decodes a Tableau genVizDataPresModel table into a list of row dicts."""
    flat_lookup = _build_flat_lookup(seg_store)
    pane_cols_data = viz_data.get('paneColumnsData') or {}
    viz_cols = pane_cols_data.get('vizDataColumns') or []
    pane_list = pane_cols_data.get('paneColumnsList') or []

    rows: list[dict[str, Any]] = []
    for pane_idx, pane_obj in enumerate(pane_list):
        viz_pane_cols = pane_obj.get('vizPaneColumns') or []
        mapped_cols: list[tuple[str, str, dict[str, Any]]] = []
        nrows = 0

        for col in viz_cols:
            caption = (col.get('fieldCaption') or '').strip()
            if not caption:
                continue
            data_type = col.get('dataType') or 'cstring'
            for p_idx, c_idx in zip(
                    col.get('paneIndices') or [],
                    col.get('columnIndices') or [],
            ):
                if p_idx == pane_idx and 0 <= c_idx < len(viz_pane_cols):
                    col_pane = viz_pane_cols[c_idx]
                    mapped_cols.append((caption, data_type, col_pane))
                    nrows = max(
                        nrows,
                        len(col_pane.get('aliasIndices') or []),
                        len(col_pane.get('valueIndices') or []),
                    )

        for row_idx in range(nrows):
            record: dict[str, Any] = {}
            for caption, data_type, col_pane in mapped_cols:
                val_indices = col_pane.get('valueIndices') or []
                alias_indices = col_pane.get('aliasIndices') or []
                if data_type in ('integer', 'real') and val_indices:
                    idx = val_indices[row_idx]
                elif alias_indices:
                    idx = alias_indices[row_idx]
                elif val_indices:
                    idx = val_indices[row_idx]
                else:
                    idx = None
                record[caption] = _resolve_lookup_value(flat_lookup, data_type,
                                                        idx)
            rows.append(record)

    return rows


class TableauVizQLClient:
    """Stateful client for Tableau Server's VizQL viewing/command endpoints."""

    def __init__(
        self,
        session: requests.Session,
        vizql_base: str,
        *,
        timeout: int = 60,
        retries: int = 3,
        retry_delay: float = 2.0,
    ) -> None:
        self.session = session
        self.vizql_base = vizql_base.rstrip('/')
        self.timeout = timeout
        self.retries = retries
        self.retry_delay = retry_delay

        self.session_id: str = ''
        self.sheet_id: str = ''
        self.params_by_caption: dict[str, str] = {}
        self.qf_zone_id: str = ''
        self.qf_worksheet: str = ''
        self.qf_fn: str = ''
        self.table_zone_id: str = ''
        self.table_worksheet: str = ''
        self.seg_store: dict[str, dict[str, list[Any]]] = {}
        self.latest_selection: str | None = None
        self.latest_table_viz_data: dict[str, Any] | None = None

    def _post_form(self, url: str, data: dict[str, Any]) -> requests.Response:
        """Issues a form-encoded POST request via request_with_retry."""
        return request_with_retry(
            self.session,
            'POST',
            url,
            data=data,
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
            timeout=self.timeout,
            retries=self.retries,
            retry_delay=self.retry_delay,
        )

    def start_session(self) -> None:
        """Starts and bootstraps a Tableau VizQL session, discovering controls."""
        start_url = (f'{self.vizql_base}/startSession/viewing'
                     '?:embed=y&:showVizHome=no')
        start_resp = self._post_form(start_url, data={})
        try:
            sess_info = start_resp.json()
        except ValueError as exc:
            raise RuntimeError(
                f'Non-JSON response from Tableau startSession: {start_url}'
            ) from exc

        self.session_id = str(sess_info.get('sessionid') or '')
        raw_sheet_id = str(sess_info.get('sheetId') or '')
        if not self.session_id or not raw_sheet_id:
            raise RuntimeError(
                f'Missing sessionid or sheetId in startSession response: {sess_info}'
            )
        self.sheet_id = urllib.parse.unquote(raw_sheet_id)

        bootstrap_url = (
            f'{self.vizql_base}/bootstrapSession/sessions/{self.session_id}')
        boot_resp = self._post_form(bootstrap_url,
                                    data={'sheet_id': self.sheet_id})
        chunks = parse_bootstrap_chunks(boot_resp.text)

        zones = (chunks[0].get('worldUpdate',
                               {}).get('applicationPresModel',
                                       {}).get('workbookPresModel',
                                               {}).get('dashboardPresModel',
                                                       {}).get('zones', {}))
        self._discover_controls(zones)

        sec_pres = chunks[1].get('secondaryInfo', {}).get('presModelMap', {})
        dd_holder = (sec_pres.get('dataDictionary',
                                  {}).get('presModelHolder',
                                          {}).get('genDataDictionaryPresModel'))
        self.seg_store = {}
        update_data_segments(self.seg_store, dd_holder)

        viz_map = (sec_pres.get('vizData',
                                {}).get('presModelHolder',
                                        {}).get('genPresModelMapPresModel',
                                                {}).get('presModelMap', {}))
        table_entry = viz_map.get(self.table_worksheet, {})
        self.latest_table_viz_data = (table_entry.get(
            'presModelHolder', {}).get('genVizDataPresModel'))

    def _discover_controls(self, zones: dict[str, Any]) -> None:
        """Discovers parameter names, quick-filter metadata, and table zone."""
        self.params_by_caption = {}
        self.qf_zone_id = ''
        self.qf_worksheet = ''
        self.qf_fn = ''
        self.table_zone_id = ''
        self.table_worksheet = ''

        for zid, zone in zones.items():
            pmh = zone.get('presModelHolder') or {}
            if 'parameterControl' in pmh:
                pc = pmh['parameterControl']
                caption = (pc.get('fieldCaption') or '').strip().lower()
                param_name = pc.get('parameterName') or ''
                if caption and param_name:
                    self.params_by_caption[caption] = param_name

            if 'quickFilterDisplay' in pmh and not self.qf_zone_id:
                qf = pmh['quickFilterDisplay'].get('quickFilter') or {}
                self.qf_zone_id = str(zid)
                self.qf_worksheet = zone.get('worksheet') or ''
                self.qf_fn = qf.get('fn') or ''
                self.latest_selection = qf.get('selectionSummary')

            worksheet = zone.get('worksheet') or ''
            if 'visual' in pmh and worksheet.startswith('Table-'):
                self.table_zone_id = str(zid)
                self.table_worksheet = worksheet

        if not self.params_by_caption:
            raise RuntimeError(
                f'No parameter controls discovered for sheet {self.sheet_id!r}.'
            )
        if not self.qf_zone_id or not self.qf_fn:
            raise RuntimeError(
                f'No quickFilter control discovered for sheet {self.sheet_id!r}.'
            )
        if not self.table_zone_id or not self.table_worksheet:
            raise RuntimeError(
                f'No Table-* visual zone discovered for sheet {self.sheet_id!r}.'
            )

    def _apply_command_response(
        self, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], str | None, dict[str, Any] | None]:
        """Updates seg_store, selection, and table vizData from a command delta."""
        apm = (payload.get('vqlCmdResponse', {}).get(
            'layoutStatus', {}).get('applicationPresModel') or {})
        update_data_segments(self.seg_store, apm.get('dataDictionary'))

        fresh_selection: str | None = None
        fresh_viz_data: dict[str, Any] | None = None
        zones = (apm.get('workbookPresModel', {}).get('dashboardPresModel',
                                                      {}).get('zones') or {})
        if self.qf_zone_id in zones:
            qf = (zones[self.qf_zone_id].get('presModelHolder',
                                             {}).get('quickFilterDisplay',
                                                     {}).get('quickFilter', {}))
            if 'selectionSummary' in qf:
                fresh_selection = qf['selectionSummary']
                self.latest_selection = fresh_selection

        if self.table_zone_id in zones:
            visual = zones[self.table_zone_id].get('presModelHolder',
                                                   {}).get('visual', {})
            if 'vizData' in visual:
                fresh_viz_data = visual['vizData']
                self.latest_table_viz_data = fresh_viz_data

        return apm, fresh_selection, fresh_viz_data

    def set_parameter(self, caption: str, value: str) -> None:
        """Sets a Tableau dashboard parameter by its human-readable caption."""
        key = caption.strip().lower()
        if key not in self.params_by_caption:
            raise KeyError(f'Parameter {caption!r} not found; available='
                           f'{sorted(self.params_by_caption.keys())}.')
        cmd_url = (f'{self.vizql_base}/sessions/{self.session_id}'
                   '/commands/tabdoc/set-parameter-value')
        resp = self._post_form(
            cmd_url,
            data={
                'globalFieldName': self.params_by_caption[key],
                'valueString': value,
                'useUsLocale': 'false',
            },
        )
        self._apply_command_response(resp.json())

    def select_filter_index(
        self,
        idx: int,
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Selects a single quick-filter item by 0-based index."""
        cmd_url = (f'{self.vizql_base}/sessions/{self.session_id}'
                   '/commands/tabdoc/categorical-filter-by-index')
        resp = self._post_form(
            cmd_url,
            data={
                'visualIdPresModel':
                    json.dumps({
                        'worksheet': self.qf_worksheet,
                        'dashboard': self.sheet_id,
                    }),
                'globalFieldName':
                    self.qf_fn,
                'membershipTarget':
                    'filter',
                'filterIndices':
                    json.dumps([idx]),
                'filterUpdateType':
                    'filter-replace',
            },
        )
        apm, fresh_selection, fresh_viz_data = self._apply_command_response(
            resp.json())
        if 'workbookPresModel' not in apm:
            # Tableau omits workbookPresModel when selecting idx=0 is a no-op
            # because index 0 was already active at bootstrap/parameter setup.
            if (idx == 0 and self.latest_selection not in (None, '(None)') and
                    self.latest_table_viz_data is not None):
                return self.latest_selection, self.latest_table_viz_data
            return None, None
        if self.latest_selection in (None, '(None)'):
            return self.latest_selection, None
        if idx == 0:
            viz_data = (fresh_viz_data if fresh_viz_data is not None else
                        self.latest_table_viz_data)
            return self.latest_selection, viz_data
        # For idx > 0, never fall back to self.latest_table_viz_data from an
        # earlier slice if Tableau omitted vizData for this filter selection.
        if fresh_viz_data is not None:
            return self.latest_selection, fresh_viz_data
        if fresh_selection is None:
            return None, None
        return fresh_selection, None


def format_trade_value(val: Any) -> str:
    """Formats a trade value to up to 6 decimals without trailing zeros."""
    if val is None or val == '':
        return ''
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        formatted = f'{val:.6f}'.rstrip('0').rstrip('.')
        return '0' if formatted == '-0' else formatted
    return str(val).strip()


def write_csv_atomic(
    output_path: str,
    header: list[str],
    rows: list[list[str]],
) -> None:
    """Writes rows to output_path atomically via a temporary sibling file."""
    output_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(output_dir, exist_ok=True)
    base_name = os.path.basename(output_path)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                newline='',
                dir=output_dir,
                prefix=f'.{base_name}.',
                suffix='.tmp',
                delete=False,
        ) as tmp_fp:
            tmp_path = tmp_fp.name
            writer = csv.writer(tmp_fp)
            writer.writerow(header)
            writer.writerows(rows)
        os.replace(tmp_path, output_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


def _accumulate_rows(
    partner_type: str,
    decoded_rows: list[dict[str, Any]],
    row_map: dict[tuple[str, ...], dict[int, Any]],
    years_seen: set[int],
) -> None:
    """Accumulates decoded Tableau rows by (row_key, year) for long-format output."""
    for rec in decoded_rows:
        year_raw = rec.get('YEAR(Year)')
        if year_raw is None:
            continue
        year = int(year_raw)
        years_seen.add(year)

        country = str(rec.get('Country') or '').strip()
        flow_val = str(rec.get('Flow') or '').strip()
        unit = str(rec.get('Unit') or '').strip()
        product = str(rec.get('Product') or '').strip()
        trade_val = rec.get('SUM(Trade Value )')

        if partner_type == 'country':
            key = (country, flow_val, unit, product)
        else:
            classification = str(rec.get('Product Classification') or
                                 '').strip()
            key = (product, flow_val, country, classification, unit)

        row_map.setdefault(key, {})[year] = trade_val


def _sort_key_for_row(partner_type: str,
                      row_key: tuple[str, ...]) -> tuple[str, ...]:
    """Orders rows deterministically by (Product, Country, ...)."""
    if partner_type == 'country':
        return (row_key[3], row_key[0], row_key[1], row_key[2])
    return (row_key[0], row_key[2], row_key[1], row_key[3], row_key[4])


def download_slice_table(
    *,
    partner_type: str,
    flow: str,
    output_dir: str,
    start_year: int = 2009,
    classification: str = 'NAICS-3',
    max_slices: int = 0,
    timeout: int = 60,
    retries: int = 3,
    retry_delay: float = 2.0,
    session_factory: Any = requests.Session,
) -> str:
    """Downloads one (partner_type, flow) table and writes its long-format CSV."""
    if partner_type not in PARTNER_TYPE_CONFIGS:
        raise ValueError(
            f'Unsupported partner_type {partner_type!r}; expected one of '
            f'{sorted(PARTNER_TYPE_CONFIGS.keys())}.')
    if flow not in FLOW_SLUGS:
        raise ValueError(f'Unsupported flow {flow!r}; expected one of '
                         f'{sorted(FLOW_SLUGS.keys())}.')
    if max_slices < 0:
        raise ValueError(f'max_slices must be >= 0, got {max_slices}.')

    config = PARTNER_TYPE_CONFIGS[partner_type]
    output_filename = f'us_ita_{partner_type}_{FLOW_SLUGS[flow]}.csv'
    output_path = os.path.join(output_dir, output_filename)

    row_map: dict[tuple[str, ...], dict[int, Any]] = {}
    years_seen: set[int] = set()
    slices_downloaded = 0
    probe_limit = max_slices if max_slices > 0 else MAX_FILTER_SLICES + 1

    with session_factory() as session:
        vizql_base = discover_tableau_vizql_base(
            session,
            config['landing_url'],
            timeout=timeout,
            retries=retries,
            retry_delay=retry_delay,
        )
        client = TableauVizQLClient(
            session,
            vizql_base,
            timeout=timeout,
            retries=retries,
            retry_delay=retry_delay,
        )
        client.start_session()

        # Start Year must be set first so historical products (e.g., 2009-2011)
        # are included in the quick-filter domain before iterating filter indices.
        client.set_parameter('Start Year Parameter', str(start_year))
        client.set_parameter('Classification', classification)
        client.set_parameter('Region Type', config['region_type'])
        client.set_parameter('Trade Flow Parameter', flow)

        for idx in range(probe_limit):
            selection, viz_data = client.select_filter_index(idx)
            if selection in (None, '(None)'):
                break
            if max_slices == 0 and idx >= MAX_FILTER_SLICES:
                raise RuntimeError(
                    f'Tableau quick-filter domain exceeded MAX_FILTER_SLICES '
                    f'({MAX_FILTER_SLICES}) for partner_type={partner_type!r}, '
                    f'flow={flow!r}; aborting to prevent silent data '
                    f'truncation.')
            if viz_data is None:
                logging.warning(
                    'No table vizData returned for %s/%s slice idx=%d (%s); '
                    'skipping slice.',
                    partner_type,
                    flow,
                    idx,
                    selection,
                )
                continue
            decoded = decode_viz_table(client.seg_store, viz_data)
            if not decoded:
                logging.warning(
                    'Empty decoded table for %s/%s slice idx=%d (%s).',
                    partner_type,
                    flow,
                    idx,
                    selection,
                )
                continue
            _accumulate_rows(partner_type, decoded, row_map, years_seen)
            slices_downloaded += 1
            logging.info(
                'Decoded %s/%s slice %d (%s): %d rows.',
                partner_type,
                flow,
                idx,
                selection,
                len(decoded),
            )

    header = COUNTRY_HEADER if partner_type == 'country' else GEO_REGION_HEADER

    csv_rows: list[list[str]] = []
    for row_key in sorted(
            row_map.keys(),
            key=lambda k: _sort_key_for_row(partner_type, k),
    ):
        year_values = row_map[row_key]
        for year in sorted(year_values.keys()):
            formatted_val = format_trade_value(year_values[year])
            if formatted_val == '':
                continue
            csv_rows.append([*row_key, str(year), formatted_val])

    if slices_downloaded == 0 or not row_map or not years_seen or not csv_rows:
        raise RuntimeError(
            f'No observations downloaded for partner_type={partner_type!r}, '
            f'flow={flow!r} (slices_downloaded={slices_downloaded}).')

    sorted_years = sorted(years_seen)
    write_csv_atomic(output_path, header, csv_rows)
    logging.info(
        'Wrote %d rows (%d years, %d slices) to %s.',
        len(csv_rows),
        len(sorted_years),
        slices_downloaded,
        output_path,
    )
    return output_path


def download_all(
    *,
    output_dir: str,
    start_year: int = 2009,
    classification: str = 'NAICS-3',
    flows: list[str] | None = None,
    partner_types: list[str] | None = None,
    max_slices: int = 0,
    timeout: int = 60,
    retries: int = 3,
    retry_delay: float = 2.0,
) -> list[str]:
    """Downloads all requested (partner_type, flow) long-format CSV files."""
    flow_list = flows if flows is not None else list(FLOW_SLUGS.keys())
    partner_list = (partner_types if partner_types is not None else
                    list(PARTNER_TYPE_CONFIGS))
    if not flow_list:
        raise ValueError('At least one trade flow must be specified.')
    if not partner_list:
        raise ValueError('At least one partner type must be specified.')

    written_paths: list[str] = []
    for partner_type in partner_list:
        for flow in flow_list:
            written_paths.append(
                download_slice_table(
                    partner_type=partner_type,
                    flow=flow,
                    output_dir=output_dir,
                    start_year=start_year,
                    classification=classification,
                    max_slices=max_slices,
                    timeout=timeout,
                    retries=retries,
                    retry_delay=retry_delay,
                ))
    return written_paths


def main(_) -> None:
    flows = [f.strip() for f in FLAGS.flows.split(',') if f.strip()]
    partner_types = [
        p.strip() for p in FLAGS.partner_types.split(',') if p.strip()
    ]
    download_all(
        output_dir=FLAGS.output_dir,
        start_year=FLAGS.start_year,
        classification=FLAGS.classification,
        flows=flows,
        partner_types=partner_types,
        max_slices=FLAGS.max_slices,
        timeout=FLAGS.timeout,
        retries=FLAGS.retries,
        retry_delay=FLAGS.retry_delay,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
