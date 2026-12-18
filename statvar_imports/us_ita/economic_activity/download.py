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
"""Downloads raw US ITA TradeStats Express sources (HTML + Tableau VizQL).

This script discovers the live Tableau Server workbook URLs embedded on the
International Trade Administration (ITA) TradeStats Express pages on trade.gov
using util/download_util.py:download_file_from_url() (saving the raw HTML landing
pages to --raw_dir) and captures all raw multi-year Tableau VizQL session
responses (startSession, bootstrapSession, parameter updates, and quick-filter
slices across Flows x {country, geo_region}) into gzipped JSONL files under
--raw_dir for offline decoding by preprocess.py.

Why Tableau VizQL POSTs cannot use direct .csv GET or download_util.request_url():
1. Direct Tableau .csv GET endpoints for the unpublished dashboard tables
   (Table-Trade by Product and Table-Trade by Country) return HTTP 404/400, and
   dashboard-level .csv URLs (U_S_TradebyPartners.csv / U_S_TradebyProducts.csv)
   only export the first alphabetical sheet (single-year summary / top-5 bar
   chart), not the multi-year NAICS-3 data tables.
2. util/download_util.py:request_url() is stateless (dropping sticky cookies
   across Tableau VizQL's startSession -> bootstrapSession -> commands/tabdoc
   workflow) and sends POST payloads via json=params (application/json) rather
   than application/x-www-form-urlencoded form bodies (data=...).

Usage:
  python3 download.py --raw_dir=raw_source_files
  python3 preprocess.py --raw_dir=raw_source_files --output_dir=source_files
"""

from collections.abc import Callable
import gzip
import html
import json
import os
import re
import sys
import tempfile
import time
from typing import Any
import urllib.parse

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPODIR = os.path.abspath(os.path.join(_SCRIPT_DIR, '../../..'))
if _REPODIR not in sys.path:
    sys.path.insert(0, _REPODIR)

from statvar_imports.us_ita.economic_activity import preprocess
from util import download_util

FLAGS = flags.FLAGS

PARTNERS_LANDING_URL = preprocess.PARTNERS_LANDING_URL
PRODUCTS_LANDING_URL = preprocess.PRODUCTS_LANDING_URL
FLOW_SLUGS = preprocess.FLOW_SLUGS
PARTNER_TYPE_CONFIGS = preprocess.PARTNER_TYPE_CONFIGS
MAX_FILTER_SLICES = preprocess.MAX_FILTER_SLICES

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
        'raw_dir',
        os.path.join(_SCRIPT_DIR, 'raw_source_files'),
        'Directory where raw HTML and Tableau VizQL captures are written.',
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


def _save_error_response(
    error_save_path: str,
    *,
    method: str,
    url: str,
    status_code: int,
    body: str,
) -> None:
    """Persists a failing HTTP response body for post-mortem inspection."""
    parent_dir = os.path.dirname(os.path.abspath(error_save_path))
    os.makedirs(parent_dir, exist_ok=True)
    with open(error_save_path, 'w', encoding='utf-8') as fp:
        fp.write(f'{method} {url}\nstatus_code={status_code}\n\n{body}')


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
    error_save_path: str | None = None,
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
            if error_save_path:
                _save_error_response(
                    error_save_path,
                    method=http_method,
                    url=url,
                    status_code=status_code,
                    body=response.text,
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
    landing_url: str,
    landing_output_path: str,
    *,
    timeout: int = 60,
    retries: int = 3,
    retry_delay: float = 2.0,
) -> str:
    """Downloads a trade.gov page via download_util and resolves its VizQL URL."""
    abs_output_path = os.path.abspath(landing_output_path)
    saved_path = download_util.download_file_from_url(
        url=landing_url,
        method='GET',
        timeout=timeout,
        retries=retries,
        retry_secs=max(1, int(round(retry_delay))),
        output_file=abs_output_path,
        overwrite=True,
    )
    if not saved_path or not os.path.exists(saved_path):
        raise RuntimeError(
            f'Failed to download landing page {landing_url} via download_util.')

    with open(saved_path, 'r', encoding='utf-8', errors='replace') as fp:
        body = fp.read()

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


class TableauVizQLClient:
    """Stateful client that drives Tableau VizQL and records raw responses."""

    def __init__(
        self,
        session: requests.Session,
        vizql_base: str,
        *,
        timeout: int = 60,
        retries: int = 3,
        retry_delay: float = 2.0,
        error_save_path: str | None = None,
        event_writer: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.session = session
        self.vizql_base = vizql_base.rstrip('/')
        self.timeout = timeout
        self.retries = retries
        self.retry_delay = retry_delay
        self.error_save_path = error_save_path
        self._event_writer = event_writer

        self.session_id: str = ''
        self.sheet_id: str = ''
        self.params_by_caption: dict[str, str] = {}
        self.qf_zone_id: str = ''
        self.qf_worksheet: str = ''
        self.qf_fn: str = ''
        self.table_zone_id: str = ''
        self.table_worksheet: str = ''
        self.latest_selection: str | None = None
        self.has_bootstrap_viz_data: bool = False
        self.raw_events: list[dict[str, Any]] = []

    def _record_event(self, event: dict[str, Any]) -> None:
        """Streams an event to event_writer when set, else buffers it."""
        if self._event_writer is not None:
            self._event_writer(event)
        else:
            self.raw_events.append(event)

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
            error_save_path=self.error_save_path,
        )

    def start_session(self) -> None:
        """Starts and bootstraps a Tableau VizQL session, recording raw replies."""
        start_url = (f'{self.vizql_base}/startSession/viewing'
                     '?:embed=y&:showVizHome=no')
        start_resp = self._post_form(start_url, data={})
        self._record_event({
            'event': 'start_session',
            'url': start_url,
            'status_code': start_resp.status_code,
            'body': start_resp.text,
        })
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
        self._record_event({
            'event': 'bootstrap_session',
            'url': bootstrap_url,
            'status_code': boot_resp.status_code,
            'body': boot_resp.text,
        })
        chunks = preprocess.parse_bootstrap_chunks(boot_resp.text)

        zones = (chunks[0].get('worldUpdate',
                               {}).get('applicationPresModel',
                                       {}).get('workbookPresModel',
                                               {}).get('dashboardPresModel',
                                                       {}).get('zones', {}))
        controls = preprocess.discover_controls(zones, self.sheet_id)
        self.params_by_caption = controls['params_by_caption']
        self.qf_zone_id = controls['qf_zone_id']
        self.qf_worksheet = controls['qf_worksheet']
        self.qf_fn = controls['qf_fn']
        self.latest_selection = controls['latest_selection']
        self.table_zone_id = controls['table_zone_id']
        self.table_worksheet = controls['table_worksheet']

        sec_pres = chunks[1].get('secondaryInfo', {}).get('presModelMap', {})
        viz_map = (sec_pres.get('vizData',
                                {}).get('presModelHolder',
                                        {}).get('genPresModelMapPresModel',
                                                {}).get('presModelMap', {}))
        table_entry = viz_map.get(self.table_worksheet, {})
        boot_viz = table_entry.get('presModelHolder',
                                   {}).get('genVizDataPresModel')
        self.has_bootstrap_viz_data = boot_viz is not None

    def _inspect_command_response(
        self,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any], str | None, bool]:
        """Tracks selection and vizData presence from a command delta."""
        apm = (payload.get('vqlCmdResponse', {}).get(
            'layoutStatus', {}).get('applicationPresModel') or {})
        fresh_selection: str | None = None
        has_fresh_viz_data = False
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
            if 'vizData' in visual and visual['vizData'] is not None:
                has_fresh_viz_data = True

        return apm, fresh_selection, has_fresh_viz_data

    def set_parameter(self, caption: str, value: str) -> None:
        """Sets a Tableau dashboard parameter and records its raw response."""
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
        self._record_event({
            'event': 'set_parameter',
            'caption': caption,
            'value': value,
            'url': cmd_url,
            'status_code': resp.status_code,
            'body': resp.text,
        })
        self._inspect_command_response(resp.json())

    def select_filter_index(self, idx: int) -> tuple[str | None, bool]:
        """Selects a quick-filter item by 0-based index and saves raw reply."""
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
        self._record_event({
            'event': 'select_filter_index',
            'idx': idx,
            'url': cmd_url,
            'status_code': resp.status_code,
            'body': resp.text,
        })
        apm, fresh_selection, has_fresh_viz_data = self._inspect_command_response(
            resp.json())
        if 'workbookPresModel' not in apm:
            if (idx == 0 and self.latest_selection not in (None, '(None)') and
                    self.has_bootstrap_viz_data):
                return self.latest_selection, True
            return None, False
        if self.latest_selection in (None, '(None)'):
            return self.latest_selection, False
        if idx == 0:
            return self.latest_selection, (has_fresh_viz_data or
                                           self.has_bootstrap_viz_data)
        if has_fresh_viz_data:
            return self.latest_selection, True
        if fresh_selection is None:
            return None, False
        return fresh_selection, False


def download_slice_raw(
    *,
    partner_type: str,
    flow: str,
    raw_dir: str,
    start_year: int = 2009,
    classification: str = 'NAICS-3',
    max_slices: int = 0,
    timeout: int = 60,
    retries: int = 3,
    retry_delay: float = 2.0,
    compress: bool = True,
    vizql_base: str | None = None,
    landing_file: str | None = None,
    session_factory: Any = requests.Session,
) -> str:
    """Downloads raw Tableau VizQL responses for one (partner_type, flow)."""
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
    landing_filename = landing_file or f'landing_{partner_type}.html'
    landing_output_path = os.path.join(raw_dir, landing_filename)
    if vizql_base is None:
        vizql_base = discover_tableau_vizql_base(
            config['landing_url'],
            landing_output_path,
            timeout=timeout,
            retries=retries,
            retry_delay=retry_delay,
        )

    output_filename = preprocess.raw_capture_filename(partner_type,
                                                      flow,
                                                      compressed=compress)
    abs_raw_dir = os.path.abspath(raw_dir)
    os.makedirs(abs_raw_dir, exist_ok=True)
    output_path = os.path.join(abs_raw_dir, output_filename)
    error_save_path = os.path.join(
        abs_raw_dir, f'error_{partner_type}_{FLOW_SLUGS[flow]}.txt')

    metadata_record = {
        'event': 'metadata',
        'partner_type': partner_type,
        'flow': flow,
        'landing_url': config['landing_url'],
        'landing_file': os.path.basename(landing_output_path),
        'vizql_base': vizql_base,
        'start_year': start_year,
        'classification': classification,
        'region_type': config['region_type'],
    }

    slices_downloaded = 0
    event_count = 0
    probe_limit = max_slices if max_slices > 0 else MAX_FILTER_SLICES + 1
    tmp_path: str | None = None

    try:
        with tempfile.NamedTemporaryFile(
                mode='wb',
                dir=abs_raw_dir,
                prefix=f'.{output_filename}.',
                suffix='.tmp',
                delete=False,
        ) as tmp_fp:
            tmp_path = tmp_fp.name

        out_fp = (gzip.open(tmp_path, 'wt', encoding='utf-8', compresslevel=3)
                  if compress else open(tmp_path, 'w', encoding='utf-8'))
        with out_fp:

            def write_event(record: dict[str, Any]) -> None:
                nonlocal event_count
                out_fp.write(json.dumps(record, ensure_ascii=False))
                out_fp.write('\n')
                event_count += 1

            write_event(metadata_record)

            with session_factory() as session:
                client = TableauVizQLClient(
                    session,
                    vizql_base,
                    timeout=timeout,
                    retries=retries,
                    retry_delay=retry_delay,
                    error_save_path=error_save_path,
                    event_writer=write_event,
                )
                client.start_session()

                # Start Year must be set first so historical products
                # (e.g., 2009-2011) are included in the quick-filter domain
                # before iterating filter indices.
                client.set_parameter('Start Year Parameter', str(start_year))
                client.set_parameter('Classification', classification)
                client.set_parameter('Region Type', config['region_type'])
                client.set_parameter('Trade Flow Parameter', flow)

                for idx in range(probe_limit):
                    selection, has_viz_data = client.select_filter_index(idx)
                    if selection in (None, '(None)'):
                        break
                    if max_slices == 0 and idx >= MAX_FILTER_SLICES:
                        raise RuntimeError(
                            f'Tableau quick-filter domain exceeded '
                            f'MAX_FILTER_SLICES ({MAX_FILTER_SLICES}) for '
                            f'partner_type={partner_type!r}, flow={flow!r}; '
                            f'aborting to prevent silent data truncation.')
                    if not has_viz_data:
                        logging.warning(
                            'No table vizData returned for %s/%s slice '
                            'idx=%d (%s); skipping slice.',
                            partner_type,
                            flow,
                            idx,
                            selection,
                        )
                        continue
                    slices_downloaded += 1
                    logging.info(
                        'Captured raw %s/%s slice %d (%s).',
                        partner_type,
                        flow,
                        idx,
                        selection,
                    )

        if slices_downloaded == 0:
            raise RuntimeError(
                f'No slices downloaded for partner_type={partner_type!r}, '
                f'flow={flow!r} (slices_downloaded={slices_downloaded}).')

        os.replace(tmp_path, output_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

    logging.info(
        'Saved %d raw events (%d slices) to %s.',
        event_count,
        slices_downloaded,
        output_path,
    )
    return output_path


def download_all(
    *,
    raw_dir: str,
    start_year: int = 2009,
    classification: str = 'NAICS-3',
    flows: list[str] | None = None,
    partner_types: list[str] | None = None,
    max_slices: int = 0,
    timeout: int = 60,
    retries: int = 3,
    retry_delay: float = 2.0,
    compress: bool = True,
    session_factory: Any = requests.Session,
) -> list[str]:
    """Downloads raw landing HTML and VizQL captures for all slices."""
    flow_list = flows if flows is not None else list(FLOW_SLUGS.keys())
    partner_list = (partner_types if partner_types is not None else
                    list(PARTNER_TYPE_CONFIGS))
    if not flow_list:
        raise ValueError('At least one trade flow must be specified.')
    if not partner_list:
        raise ValueError('At least one partner type must be specified.')

    written_paths: list[str] = []
    for partner_type in partner_list:
        if partner_type not in PARTNER_TYPE_CONFIGS:
            raise ValueError(
                f'Unsupported partner_type {partner_type!r}; expected one of '
                f'{sorted(PARTNER_TYPE_CONFIGS.keys())}.')
        landing_file = f'landing_{partner_type}.html'
        vizql_base = discover_tableau_vizql_base(
            PARTNER_TYPE_CONFIGS[partner_type]['landing_url'],
            os.path.join(raw_dir, landing_file),
            timeout=timeout,
            retries=retries,
            retry_delay=retry_delay,
        )
        for flow in flow_list:
            written_paths.append(
                download_slice_raw(
                    partner_type=partner_type,
                    flow=flow,
                    raw_dir=raw_dir,
                    start_year=start_year,
                    classification=classification,
                    max_slices=max_slices,
                    timeout=timeout,
                    retries=retries,
                    retry_delay=retry_delay,
                    compress=compress,
                    vizql_base=vizql_base,
                    landing_file=landing_file,
                    session_factory=session_factory,
                ))
    return written_paths


def main(_) -> None:
    flows = [f.strip() for f in FLAGS.flows.split(',') if f.strip()]
    partner_types = [
        p.strip() for p in FLAGS.partner_types.split(',') if p.strip()
    ]
    download_all(
        raw_dir=FLAGS.raw_dir,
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
