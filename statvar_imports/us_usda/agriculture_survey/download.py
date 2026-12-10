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
"""Downloads USDA Agriculture Survey data and stages a CSV for StatVarProcessor.

To run this script, supply a USDA QuickStats API key via one of:
1. Environment variable `USDA_API_KEY`
2. `--api_key=/path/to/key.json` (containing `{"api_key": "..."}`)
3. Default GCS config `gs://unresolved_mcf/us_usda/ag_survey/api_key.json`
   (available to Data Commons automation/team members)

You can request a free API key at: https://quickstats.nass.usda.gov/api/
"""

from collections import deque
import csv
import datetime
from itertools import repeat
import json
import math
import multiprocessing
import os
import re
import sys
import time
from typing import Any

from absl import app
from absl import flags
from absl import logging
import requests
from retry import retry

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
_UTIL_DIR = os.path.abspath(os.path.join(_SCRIPT_PATH, '../../../util'))
if _UTIL_DIR not in sys.path:
    sys.path.append(_UTIL_DIR)
import file_util

API_BASE = 'https://quickstats.nass.usda.gov/api'
DEFAULT_API_KEY_PATH = 'gs://unresolved_mcf/us_usda/ag_survey/api_key.json'
STAGED_CSV_COLUMNS = [
    'observationAbout',
    'observationDate',
    'data_item',
    'obs_value',
]

SKIPPED_VALUES = {'(D)', '(Z)', '(NA)', '(S)', '(X)', '(L)', '(H)'}

SKIPPED_COUNTY_CODES = frozenset({
    '998',  # "OTHER" county code
})

QUICKSTATS_ROW_LIMIT = 50000
REQUEST_TIMEOUT = (15, 90)
RETRY_TRIES = 5
RETRY_DELAY = 10
RETRY_BACKOFF = 2
RETRY_MAX_DELAY = 120
RETRY_JITTER = (1, 5)
SECOND_PASS_COOLDOWN_SECONDS = 300
POOL_SIZE = 2

MAX_REQUESTS_PER_WINDOW = 2
RATE_LIMIT_WINDOW = 60
request_times = deque()

RETRYABLE_4XX_STATUS_CODES = frozenset({408, 429})

_CACHED_API_KEY = None
_HTTP_SESSION = None
_HTTP_SESSION_PID = None

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    if 'output_dir' not in _FLAGS:
        flags.DEFINE_string(
            'output_dir',
            os.path.join(_SCRIPT_PATH, 'input_files'),
            'Directory for raw JSON responses (raw/<year>/) and staged CSV.',
        )
    if 'input_filename' not in _FLAGS:
        flags.DEFINE_string(
            'input_filename',
            'usda_agriculture_survey.csv',
            'Filename for the staged CSV consumed by stat_var_processor.py.',
        )
    if 'mode' not in _FLAGS:
        flags.DEFINE_string(
            'mode',
            '',
            'Execution mode: "" (download + stage), "download", or "process".',
        )
    if 'start_year' not in _FLAGS:
        flags.DEFINE_integer(
            'start_year',
            2024,
            'First survey year to download and stage.',
        )
    if 'end_year' not in _FLAGS:
        flags.DEFINE_integer(
            'end_year',
            0,
            'Optional inclusive end year (<= 0 uses current year).',
        )
    if 'api_key' not in _FLAGS:
        flags.DEFINE_string(
            'api_key',
            DEFAULT_API_KEY_PATH,
            'Path (local or gs://) to JSON dict containing USDA API key.',
        )


class QueryLimitExceededError(Exception):
    """Raised when a QuickStats query exceeds the 50,000-row API limit."""


class QuickStatsClientError(RuntimeError):
    """Raised on non-retryable HTTP 4xx errors from the QuickStats API."""


def _get_mode() -> str:
    if _FLAGS.is_parsed() and 'mode' in _FLAGS:
        return _FLAGS.mode
    return ''


def _get_output_dir() -> str:
    if _FLAGS.is_parsed() and 'output_dir' in _FLAGS:
        return _FLAGS.output_dir
    return os.path.join(_SCRIPT_PATH, 'input_files')


def _get_input_filename() -> str:
    if _FLAGS.is_parsed() and 'input_filename' in _FLAGS:
        return _FLAGS.input_filename
    return 'usda_agriculture_survey.csv'


def _get_start_year() -> int:
    if _FLAGS.is_parsed() and 'start_year' in _FLAGS:
        return _FLAGS.start_year
    return 2024


def _get_end_year() -> int:
    if _FLAGS.is_parsed() and 'end_year' in _FLAGS and _FLAGS.end_year > 0:
        return _FLAGS.end_year
    return datetime.datetime.now().year


def _get_api_key_path() -> str:
    if _FLAGS.is_parsed() and 'api_key' in _FLAGS:
        return _FLAGS.api_key
    return DEFAULT_API_KEY_PATH


def _sanitize_filename(name: Any) -> str:
    return re.sub(r'[^a-zA-Z0-9_-]', '_', str(name)).strip('_') or 'part'


def _redact_params(params: Any) -> Any:
    if not isinstance(params, dict):
        return params
    return {
        k: ('[REDACTED]' if str(k).lower() in ('key', 'api_key') else v)
        for k, v in params.items()
    }


def _redact_secrets(text: Any) -> str:
    if text is None:
        return ''
    redacted = str(text)
    if _CACHED_API_KEY:
        redacted = redacted.replace(_CACHED_API_KEY, '[REDACTED]')
    redacted = re.sub(
        r'(?i)(\b(?:api_?key|key)[\'\"]?\s*[:=]\s*[\'\"]?)[A-Za-z0-9_%-]{4,}',
        r'\1[REDACTED]',
        redacted,
    )
    return redacted


def _get_http_session() -> requests.Session:
    """Returns a fork-safe, per-process requests.Session for connection reuse."""
    global _HTTP_SESSION, _HTTP_SESSION_PID
    pid = os.getpid()
    if _HTTP_SESSION is None or _HTTP_SESSION_PID != pid:
        _HTTP_SESSION = requests.Session()
        _HTTP_SESSION_PID = pid
    return _HTTP_SESSION


_ROW_LIMIT_PATTERNS = (
    re.compile(
        r'\bexceeds?\s+(?:the\s+)?limit\s*(?:[:=]|\bof\b|\s)\s*50,?000\b'),
    re.compile(r'\b(?:row|record)s?\s+limit\b'),
    re.compile(
        r'\bexceeds?\s+(?:the\s+)?(?:max(?:imum)?\s+)?(?:50,?000\s+)?(?:row|record)s?\b'
    ),
    re.compile(r'\btoo\s+many\s+(?:rows|records)\b'),
)

_RATE_LIMIT_TOKENS = (
    'rate limit',
    'rate-limit',
    'ratelimit',
    'too many requests',
    'throttl',
)


def _extract_error_text(response: Any) -> str:
    """Extracts lowercased error text from a QuickStats error response."""
    try:
        err_json = response.json()
        if isinstance(err_json, dict) and 'error' in err_json:
            return str(err_json['error']).lower()
        return str(err_json).lower()
    except Exception:
        return str(getattr(response, 'text', '') or '').lower()


def _is_row_limit_error(err_text: str) -> bool:
    """Returns True only for QuickStats 50,000-row result limit errors."""
    lowered = str(err_text or '').lower()
    if any(tok in lowered for tok in (
            'rate limit',
            'rate-limit',
            'ratelimit',
            'quota',
            'api key',
            'unauthorized',
            'token',
            'too many requests',
            'throttl',
    )):
        return False
    return any(pattern.search(lowered) for pattern in _ROW_LIMIT_PATTERNS)


def _is_rate_limit_error(err_text: str) -> bool:
    """Returns True for transient HTTP 400 rate-limiting/throttling errors."""
    lowered = str(err_text or '').lower()
    if any(tok in lowered for tok in ('quota', 'invalid', 'unauthorized')):
        return False
    return any(tok in lowered for tok in _RATE_LIMIT_TOKENS)


def _is_empty_query_400(err_text: str) -> bool:
    """Returns True only for benign QuickStats 400 empty-result responses."""
    lowered = str(err_text or '').lower()
    if any(tok in lowered for tok in (
            'key',
            'auth',
            'unauthorized',
            'exceed',
            'limit',
            'too many',
            'quota',
            'rate limit',
            'rate-limit',
            'ratelimit',
            'throttl',
            'missing',
            'token',
    )):
        return False
    return any(tok in lowered for tok in (
        'no data found',
        'invalid query',
        'unsupported query',
    ))


def _normalize_data_payload(payload: Any, context: str) -> dict[str, Any]:
    """Validates a QuickStats JSON payload and warns if 'data' is missing or invalid."""
    if not isinstance(payload, dict) or 'data' not in payload:
        payload_info = (f'keys={list(payload.keys())}' if isinstance(
            payload, dict) else f'type={type(payload).__name__}')
        logging.warning(
            f"JSON payload missing 'data' key for {context} "
            f'({_redact_secrets(payload_info)}); treating as empty.')
        return {'data': []}
    if not isinstance(payload['data'], list):
        logging.warning(
            f"JSON payload has non-list 'data' "
            f"(type={type(payload['data']).__name__}) for {context}; "
            'treating as empty.')
        return {'data': []}
    return payload


def _write_json_atomic(file_path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    tmp_path = f'{file_path}.{os.getpid()}.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp_path, file_path)


def get_raw_dir(output_dir: str, year: int) -> str:
    return os.path.join(output_dir, 'raw', str(year))


def get_response_file_path(output_dir: str, year: int, partition: str) -> str:
    return os.path.join(get_raw_dir(output_dir, year),
                        f'{_sanitize_filename(partition)}.json')


def _init_worker(cached_api_key: str | None) -> None:
    """Propagates parent's cached API key to spawned worker processes."""
    global _CACHED_API_KEY
    if cached_api_key and not _CACHED_API_KEY:
        _CACHED_API_KEY = cached_api_key


def _run_partition_task(
    partition_name: str,
    year: int,
    output_dir: str,
    reuse_existing: bool,
) -> tuple[str, bool, str, bool]:
    """Fault-isolated pool worker so one failure never aborts a starmap chunk."""
    try:
        fetch_state_responses(partition_name,
                              year,
                              output_dir,
                              reuse_existing=reuse_existing)
        return (partition_name, True, '', False)
    except (QuickStatsClientError, QueryLimitExceededError) as e:
        err_msg = _redact_secrets(e)
        logging.error(
            f'Partition {partition_name} failed with non-retryable error for '
            f'year {year}: {err_msg}')
        return (partition_name, False, err_msg, False)
    except Exception as e:
        err_msg = _redact_secrets(e)
        logging.error(
            f'Partition {partition_name} failed for year {year}: {err_msg}')
        return (partition_name, False, err_msg, True)


def _partition_failures(
    results: list[tuple[Any, ...]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Splits partition results into retryable and permanent failure lists."""
    retryable_failed = []
    permanent_failed = []
    for item in results:
        if len(item) == 4:
            name, ok, err, retryable = item
        else:
            name, ok, err = item
            retryable = True
        if not ok:
            if retryable:
                retryable_failed.append((name, err))
            else:
                permanent_failed.append((name, err))
    return retryable_failed, permanent_failed


def _execute_partition_batch(
    partitions: list[str],
    year: int,
    output_dir: str,
    reuse_existing: bool,
) -> list[tuple[str, bool, str, bool]]:
    if not partitions:
        return []
    worker_count = min(POOL_SIZE, len(partitions))
    if worker_count <= 1:
        return [
            _run_partition_task(p, year, output_dir, reuse_existing)
            for p in partitions
        ]
    with multiprocessing.Pool(worker_count,
                              initializer=_init_worker,
                              initargs=(_CACHED_API_KEY,)) as pool:
        return pool.starmap(
            _run_partition_task,
            zip(
                partitions,
                repeat(year),
                repeat(output_dir),
                repeat(reuse_existing),
            ),
            chunksize=1,
        )


def download_year_data(
    year: int,
    output_dir: str,
    states: list[str] | None = None,
    mode: str | None = None,
) -> None:
    """Downloads raw county-level QuickStats JSON responses for a single year."""
    start = datetime.datetime.now()
    logging.info(f'Start downloading year {year} at {start}')
    try:
        if mode is None:
            mode = _get_mode()
        if mode == 'process':
            logging.info(f'Skipping download for year {year} in process mode.')
            return

        raw_dir = get_raw_dir(output_dir, year)
        if os.path.exists(raw_dir):
            for fname in os.listdir(raw_dir):
                if fname.endswith('.json') or fname.endswith('.tmp'):
                    os.remove(os.path.join(raw_dir, fname))
        os.makedirs(raw_dir, exist_ok=True)

        if states is not None:
            partitions = list(states)
        else:
            logging.info('Getting state_alpha values')
            partitions = get_param_values('state_alpha')

        logging.info(f'# partitions = {len(partitions)} for year {year}')

        if partitions:
            results = _execute_partition_batch(partitions,
                                               year,
                                               output_dir,
                                               reuse_existing=False)
            retryable_failed, permanent_failed = _partition_failures(results)

            if retryable_failed and not permanent_failed:
                failed_names = [name for name, _ in retryable_failed]
                logging.warning(
                    f'{len(failed_names)} partitions failed in pass 1 for '
                    f'year {year} ({failed_names}); waiting '
                    f'{SECOND_PASS_COOLDOWN_SECONDS}s before retry pass.')
                time.sleep(SECOND_PASS_COOLDOWN_SECONDS)
                retry_results = _execute_partition_batch(failed_names,
                                                         year,
                                                         output_dir,
                                                         reuse_existing=True)
                retryable_failed, permanent_failed = _partition_failures(
                    retry_results)

            failed = permanent_failed + retryable_failed
            if failed:
                summary = '; '.join(
                    f'{name}: {err}' for name, err in failed[:5])
                raise RuntimeError(
                    f'{len(failed)} partition(s) failed for year {year}: '
                    f'{summary}')

        end = datetime.datetime.now()
        logging.info(f'Finished year {year} in {end - start}')
    except Exception as e:
        redacted_err = _redact_secrets(e)
        logging.error(f'Error downloading year {year}: {redacted_err}')
        raise RuntimeError(
            f'Failed to download data for year {year} due to: {redacted_err}'
        ) from e


def fetch_state_responses(
    state_alpha: str,
    year: int,
    output_dir: str,
    reuse_existing: bool = False,
) -> dict[str, Any]:
    """Fetches county-level survey responses for a state, splitting if >= 50k rows."""
    logging.info(f'Fetching data for state: {state_alpha} (year: {year})')
    response_file = get_response_file_path(output_dir, year, state_alpha)

    if reuse_existing and os.path.exists(response_file):
        try:
            with open(response_file, 'r', encoding='utf-8') as f:
                cached = json.load(f)
            if isinstance(cached, dict):
                return _normalize_data_payload(cached,
                                               f'cached file {response_file}')
        except Exception:
            pass

    params = {
        'key': get_usda_api_key(),
        'source_desc': 'SURVEY',
        'agg_level_desc': 'COUNTY',
        'year': year,
        'state_alpha': state_alpha,
    }
    try:
        response = get_data(params)
        if response is None:
            raise RuntimeError(
                f'get_data() returned None for state: {state_alpha}')
        if (isinstance(response, dict) and
                isinstance(response.get('data'), list) and
                len(response['data']) >= QUICKSTATS_ROW_LIMIT):
            raise QueryLimitExceededError(
                f"State {state_alpha} returned {len(response['data'])} rows "
                f'(>= {QUICKSTATS_ROW_LIMIT}).')

        logging.info(f'Writing response to file: {response_file}')
        _write_json_atomic(response_file, response)
        return _normalize_data_payload(response,
                                       f'state {state_alpha} (year {year})')

    except QueryLimitExceededError as limit_err:
        logging.warning(
            f'{limit_err} Falling back to county-level queries for state {state_alpha}.'
        )
        return _fetch_state_by_counties(year,
                                        state_alpha,
                                        output_dir,
                                        reuse_existing=reuse_existing)
    except QuickStatsClientError:
        raise
    except Exception as e:
        redacted = _redact_secrets(e)
        logging.error(
            f'Error while fetching data for state: {state_alpha} - {redacted}')
        raise RuntimeError(
            f'Error while fetching data for state {state_alpha}: {redacted}'
        ) from e


def _fetch_state_by_counties(
    year: int,
    state_alpha: str,
    output_dir: str,
    reuse_existing: bool = False,
) -> dict[str, Any]:
    """Fallback when a single state's COUNTY survey rows exceed QuickStats' 50,000-row cap."""
    counties = get_param_values(
        'county_name',
        source_desc='SURVEY',
        agg_level_desc='COUNTY',
        year=year,
        state_alpha=state_alpha,
    )
    if not counties:
        raise RuntimeError(
            f'County fallback returned no counties for state {state_alpha} (year {year}).'
        )

    combined_rows = []
    failed_counties = []
    for county in counties:
        partition_key = f'{state_alpha}_{_sanitize_filename(county)}'
        county_file = get_response_file_path(output_dir, year, partition_key)
        if reuse_existing and os.path.exists(county_file):
            try:
                with open(county_file, 'r', encoding='utf-8') as f:
                    cached = json.load(f)
                if isinstance(cached, dict):
                    combined_rows.extend(
                        _normalize_data_payload(
                            cached, f'cached file {county_file}')['data'])
                    continue
            except Exception:
                pass

        params = {
            'key': get_usda_api_key(),
            'source_desc': 'SURVEY',
            'agg_level_desc': 'COUNTY',
            'year': year,
            'state_alpha': state_alpha,
            'county_name': county,
        }
        try:
            resp = get_data(params)
            if resp is None:
                raise RuntimeError(
                    f'get_data() returned None for {state_alpha}/{county}')
            if (isinstance(resp, dict) and
                    isinstance(resp.get('data'), list) and
                    len(resp['data']) >= QUICKSTATS_ROW_LIMIT):
                raise QueryLimitExceededError(
                    f'County {state_alpha}/{county} returned '
                    f"{len(resp['data'])} rows (>= {QUICKSTATS_ROW_LIMIT}).")
            _write_json_atomic(county_file, resp)
            normalized = _normalize_data_payload(
                resp, f'county {state_alpha}/{county} (year {year})')
            combined_rows.extend(normalized['data'])
        except QueryLimitExceededError as limit_err:
            logging.warning(
                f'{limit_err} Falling back to commodity-level queries for '
                f'county {state_alpha}/{county}.')
            try:
                county_resp = _fetch_county_by_commodities(
                    year,
                    state_alpha,
                    county,
                    output_dir,
                    reuse_existing=reuse_existing)
                combined_rows.extend(county_resp.get('data', []))
            except (QuickStatsClientError, QueryLimitExceededError):
                raise
            except Exception as e:
                failed_counties.append((county, _redact_secrets(e)))
        except QuickStatsClientError:
            raise
        except Exception as e:
            failed_counties.append((county, _redact_secrets(e)))

    if failed_counties:
        sample = ', '.join(f'{c} ({err})' for c, err in failed_counties[:3])
        raise RuntimeError(
            f'Failed {len(failed_counties)}/{len(counties)} counties in state '
            f'{state_alpha}: {sample}')

    return {'data': combined_rows}


def _fetch_county_by_commodities(
    year: int,
    state_alpha: str,
    county: str,
    output_dir: str,
    reuse_existing: bool = False,
) -> dict[str, Any]:
    """Fallback when a single county's COUNTY survey rows exceed QuickStats' 50,000-row cap."""
    commodities = get_param_values(
        'commodity_desc',
        source_desc='SURVEY',
        agg_level_desc='COUNTY',
        year=year,
        state_alpha=state_alpha,
        county_name=county,
    )
    if not commodities:
        raise RuntimeError(
            f'Commodity fallback returned no commodities for county '
            f'{state_alpha}/{county} (year {year}).')

    combined_rows = []
    failed_commodities = []
    for commodity in commodities:
        partition_key = (f'{state_alpha}_{_sanitize_filename(county)}'
                         f'__commodity_{_sanitize_filename(commodity)}')
        commodity_file = get_response_file_path(output_dir, year, partition_key)
        if reuse_existing and os.path.exists(commodity_file):
            try:
                with open(commodity_file, 'r', encoding='utf-8') as f:
                    cached = json.load(f)
                if isinstance(cached, dict):
                    combined_rows.extend(
                        _normalize_data_payload(
                            cached, f'cached file {commodity_file}')['data'])
                    continue
            except Exception:
                pass

        params = {
            'key': get_usda_api_key(),
            'source_desc': 'SURVEY',
            'agg_level_desc': 'COUNTY',
            'year': year,
            'state_alpha': state_alpha,
            'county_name': county,
            'commodity_desc': commodity,
        }
        try:
            resp = get_data(params)
            if resp is None:
                raise RuntimeError(f'get_data() returned None for '
                                   f'{state_alpha}/{county}/{commodity}')
            if (isinstance(resp, dict) and
                    isinstance(resp.get('data'), list) and
                    len(resp['data']) >= QUICKSTATS_ROW_LIMIT):
                raise QueryLimitExceededError(
                    f'Commodity {state_alpha}/{county}/{commodity} returned '
                    f"{len(resp['data'])} rows (>= {QUICKSTATS_ROW_LIMIT}).")
            _write_json_atomic(commodity_file, resp)
            normalized = _normalize_data_payload(
                resp,
                f'commodity {state_alpha}/{county}/{commodity} (year {year})')
            combined_rows.extend(normalized['data'])
        except (QuickStatsClientError, QueryLimitExceededError):
            raise
        except Exception as e:
            failed_commodities.append((commodity, _redact_secrets(e)))

    if failed_commodities:
        sample = ', '.join(f'{c} ({err})' for c, err in failed_commodities[:3])
        raise RuntimeError(
            f'Failed {len(failed_commodities)}/{len(commodities)} commodities '
            f'in county {state_alpha}/{county}: {sample}')

    return {'data': combined_rows}


def is_rate_limited() -> bool:
    current_time = time.time()
    while request_times and request_times[0] <= current_time - RATE_LIMIT_WINDOW:
        request_times.popleft()
    return len(request_times) >= MAX_REQUESTS_PER_WINDOW


@retry(
    tries=RETRY_TRIES,
    delay=RETRY_DELAY,
    backoff=RETRY_BACKOFF,
    max_delay=RETRY_MAX_DELAY,
    jitter=RETRY_JITTER,
    exceptions=requests.exceptions.RequestException,
)
def get_data(params: dict[str, Any]) -> dict[str, Any]:
    """Downloads data from QuickStats /api_GET with rate limiting and retry handling."""
    while is_rate_limited():
        time_until_reset = max(
            0.0, RATE_LIMIT_WINDOW - (time.time() - request_times[0]))
        logging.info(f'Rate limit hit. Waiting {time_until_reset:.1f} seconds.')
        time.sleep(time_until_reset)

    safe_params = _redact_params(params)
    url = f'{API_BASE}/api_GET'
    logging.info(f'Outbound request: GET {url} params={safe_params}')

    try:
        response = _get_http_session().get(url,
                                           params=params,
                                           timeout=REQUEST_TIMEOUT)
        if response.status_code == 413:
            raise QueryLimitExceededError(
                f'API returned 413 Payload Too Large for query: {safe_params}')

        if response.status_code == 400:
            err_text = _extract_error_text(response)

            if _is_row_limit_error(err_text):
                raise QueryLimitExceededError(
                    f'Query exceeded QuickStats limit for {safe_params}: '
                    f"{_redact_secrets(getattr(response, 'text', ''))}")

            if _is_rate_limit_error(err_text):
                redacted_body = _redact_secrets(getattr(response, 'text', ''))
                logging.warning(
                    f'API returned 400 rate-limit error for {safe_params}: '
                    f'{redacted_body}. Retrying...')
                raise requests.exceptions.RequestException(
                    f'Status 400 rate limit error: {redacted_body}')

            if _is_empty_query_400(err_text):
                logging.info(
                    f'Response: GET {url} params={safe_params} '
                    f'status={response.status_code} rows=0 (empty query)')
                request_times.append(time.time())
                return {'data': []}

        if (400 <= response.status_code < 500 and
                response.status_code not in RETRYABLE_4XX_STATUS_CODES):
            redacted_body = _redact_secrets(getattr(response, 'text', ''))
            logging.error(
                f'API returned permanent {response.status_code} error for '
                f'{safe_params}: {redacted_body}')
            raise QuickStatsClientError(
                f'Status {response.status_code} error: {redacted_body}')

        response.raise_for_status()

        if response.status_code != 200:
            logging.warning(
                f'API returned non-200 status code: {response.status_code}. Retrying...'
            )
            raise requests.exceptions.RequestException(
                f'Non-200 status code: {response.status_code}')

        request_times.append(time.time())
        payload = response.json()
        data_rows = payload.get('data') if isinstance(payload, dict) else None
        rows = len(data_rows) if isinstance(data_rows, list) else 0
        logging.info(f'Response: GET {url} params={safe_params} '
                     f'status={response.status_code} rows={rows}')
        return payload

    except (QueryLimitExceededError, QuickStatsClientError):
        raise
    except requests.exceptions.RequestException as e:
        redacted_err = _redact_secrets(e)
        logging.error(f'Error fetching data for {safe_params}: {redacted_err}')
        raise requests.exceptions.RequestException(redacted_err) from None


@retry(
    tries=RETRY_TRIES,
    delay=RETRY_DELAY,
    backoff=RETRY_BACKOFF,
    max_delay=RETRY_MAX_DELAY,
    jitter=RETRY_JITTER,
    exceptions=requests.exceptions.RequestException,
)
def _fetch_param_values_json(params: dict[str, Any]) -> dict[str, Any]:
    while is_rate_limited():
        time_until_reset = max(
            0.0, RATE_LIMIT_WINDOW - (time.time() - request_times[0]))
        logging.info(f'Rate limit hit. Waiting {time_until_reset:.1f} seconds.')
        time.sleep(time_until_reset)

    safe_params = _redact_params(params)
    url = f'{API_BASE}/get_param_values'
    logging.info(f'Outbound request: GET {url} params={safe_params}')
    try:
        resp = _get_http_session().get(url,
                                       params=params,
                                       timeout=REQUEST_TIMEOUT)
        if resp.status_code == 400:
            err_text = _extract_error_text(resp)
            if _is_rate_limit_error(err_text):
                redacted_body = _redact_secrets(getattr(resp, 'text', ''))
                logging.warning(
                    f'API returned 400 rate-limit error fetching param values '
                    f'for {safe_params}: {redacted_body}. Retrying...')
                raise requests.exceptions.RequestException(
                    f'Status 400 rate limit error: {redacted_body}')
            if _is_empty_query_400(err_text):
                logging.info(
                    f'Response: GET {url} params={safe_params} '
                    f'status={resp.status_code} values=0 (empty query)')
                request_times.append(time.time())
                return {}

        if (400 <= resp.status_code < 500 and
                resp.status_code not in RETRYABLE_4XX_STATUS_CODES):
            redacted_body = _redact_secrets(getattr(resp, 'text', ''))
            logging.error(
                f'API returned permanent {resp.status_code} error fetching '
                f'param values for {safe_params}: {redacted_body}')
            raise QuickStatsClientError(
                f'Status {resp.status_code} error: {redacted_body}')

        resp.raise_for_status()

        if resp.status_code != 200:
            logging.warning(
                f'API returned non-200 status code for param values: '
                f'{resp.status_code}. Retrying...')
            raise requests.exceptions.RequestException(
                f'Non-200 status code: {resp.status_code}')

        request_times.append(time.time())
        payload = resp.json()
        logging.info(f'Response: GET {url} params={safe_params} '
                     f'status={resp.status_code}')
        return payload
    except QuickStatsClientError:
        raise
    except requests.exceptions.RequestException as e:
        redacted_err = _redact_secrets(e)
        logging.error(
            f'Error fetching param values for {safe_params}: {redacted_err}')
        raise requests.exceptions.RequestException(redacted_err) from None


def get_param_values(param: str, **extra_filters: Any) -> list[str]:
    """Retrieves possible values for a given parameter from QuickStats."""
    params = {'key': get_usda_api_key(), 'param': param}
    params.update(extra_filters)
    try:
        response = _fetch_param_values_json(params)
        if not response and extra_filters:
            return []
        if isinstance(response, dict) and param in response and response[param]:
            return response[param]
        if extra_filters and isinstance(response, dict) and param in response:
            return response[param]
        raise RuntimeError(
            f"Parameter '{param}' missing or empty in API response for "
            f'{_redact_params(params)}')
    except QuickStatsClientError as e:
        redacted_err = _redact_secrets(e)
        logging.error(f'Permanent client error retrieving parameter values for '
                      f"'{param}': {redacted_err}")
        raise QuickStatsClientError(
            f"Failed to retrieve parameter values for '{param}': {redacted_err}"
        ) from None
    except Exception as e:
        redacted_err = _redact_secrets(e)
        logging.error(
            f"Failed to retrieve parameter values for '{param}': {redacted_err}"
        )
        raise RuntimeError(
            f"Failed to retrieve parameter values for '{param}': {redacted_err}"
        ) from e


def normalize_data_item(raw_name: Any) -> str:
    """Normalizes QuickStats short_desc/domaincat_desc keys to lowercase tokens."""
    return re.sub(r'[^a-z0-9]+', ' ', str(raw_name or '').lower()).strip()


def _parse_numeric_value(raw_value: Any) -> str | None:
    """Normalizes numeric strings and filters out USDA suppression placeholders."""
    cleaned = str(raw_value or '').strip().replace(',', '')
    if not cleaned or cleaned in SKIPPED_VALUES or cleaned.startswith('('):
        return None
    try:
        parsed = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(parsed):
        return None
    if re.fullmatch(r'[+-]?\d+', cleaned):
        return str(int(cleaned))
    return cleaned


def extract_staged_rows(api_data: dict[str, Any]) -> list[dict[str, str]]:
    """Extracts flat long-format rows from a normalized QuickStats JSON payload."""
    staged_rows: list[dict[str, str]] = []
    for row in (api_data or {}).get('data', []):
        if not isinstance(row, dict):
            continue
        short_desc = str(row.get('short_desc') or '').strip()
        if not short_desc:
            continue

        domaincat_desc = str(row.get('domaincat_desc') or '').strip()
        if domaincat_desc and domaincat_desc != 'NOT SPECIFIED':
            raw_name = f'{short_desc}%%{domaincat_desc}'
        else:
            raw_name = short_desc
        data_item = normalize_data_item(raw_name)
        if not data_item:
            continue

        county_code = str(row.get('county_code') or '').strip()
        if not county_code or county_code in SKIPPED_COUNTY_CODES:
            continue

        raw_val = row['value'] if 'value' in row else row.get('Value', '')
        obs_value = _parse_numeric_value(raw_val)
        if obs_value is None:
            continue

        obs_date = str(row.get('year') or '').strip()
        if not obs_date:
            continue

        state_fips = str(row.get('state_fips_code') or '').strip()
        observation_about = (f'geoId/{state_fips}{county_code}'
                             if state_fips else 'country/USA')

        staged_rows.append({
            'observationAbout': observation_about,
            'observationDate': obs_date,
            'data_item': data_item,
            'obs_value': obs_value,
        })
    return staged_rows


def stage_csv_from_raw_responses(
    output_dir: str,
    years: list[int] | range,
    output_csv_path: str,
) -> int:
    """Flattens raw JSON files into one deduplicated, sorted CSV for StatVarProcessor."""
    seen: set[tuple[str, str, str, str]] = set()
    all_rows: list[dict[str, str]] = []

    for year in years:
        raw_dir = get_raw_dir(output_dir, int(year))
        if not os.path.exists(raw_dir):
            logging.warning(f'Raw response directory not found: {raw_dir}')
            continue
        json_files = sorted(
            f for f in os.listdir(raw_dir) if f.endswith('.json'))
        for fname in json_files:
            file_path = os.path.join(raw_dir, fname)
            with open(file_path, 'r', encoding='utf-8') as f:
                payload = json.load(f)
            normalized = _normalize_data_payload(payload, f'file {file_path}')
            for staged_row in extract_staged_rows(normalized):
                dedup_key = tuple(staged_row[col] for col in STAGED_CSV_COLUMNS)
                if dedup_key not in seen:
                    seen.add(dedup_key)
                    all_rows.append(staged_row)

    if not all_rows:
        raise RuntimeError(
            f'No staged observations extracted from {output_dir} for years '
            f'{list(years)}.')

    all_rows.sort(key=lambda r: (
        r['observationDate'],
        r['data_item'],
        r['observationAbout'],
        r['obs_value'],
    ))

    os.makedirs(os.path.dirname(os.path.abspath(output_csv_path)),
                exist_ok=True)
    tmp_path = f'{output_csv_path}.{os.getpid()}.tmp'
    with open(tmp_path, 'w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f,
                                fieldnames=STAGED_CSV_COLUMNS,
                                lineterminator='\n')
        writer.writeheader()
        writer.writerows(all_rows)
    os.replace(tmp_path, output_csv_path)
    logging.info(f'Wrote {len(all_rows)} staged rows to {output_csv_path}')
    return len(all_rows)


def download_multiple_years(
    start_year: int | None = None,
    end_year: int | None = None,
    output_dir: str | None = None,
    input_filename: str | None = None,
    mode: str | None = None,
) -> None:
    """Downloads raw JSON responses across years and stages the combined CSV."""
    start = datetime.datetime.now()
    logging.info(f'Start USDA Agriculture Survey pipeline: {start}')

    resolved_start = start_year if start_year is not None else _get_start_year()
    resolved_end = end_year if end_year is not None else _get_end_year()
    if resolved_end < resolved_start:
        raise ValueError(
            f'end_year ({resolved_end}) must be >= start_year ({resolved_start})'
        )
    resolved_output_dir = (output_dir
                           if output_dir is not None else _get_output_dir())
    resolved_filename = (input_filename if input_filename is not None else
                         _get_input_filename())
    resolved_mode = mode if mode is not None else _get_mode()
    years = list(range(resolved_start, resolved_end + 1))

    if resolved_mode != 'process':
        logging.info('Getting state_alpha values once for all years')
        states = get_param_values('state_alpha')
        for year in years:
            download_year_data(year,
                               resolved_output_dir,
                               states=states,
                               mode=resolved_mode)

    if resolved_mode in ('', 'process'):
        output_csv_path = os.path.join(resolved_output_dir, resolved_filename)
        stage_csv_from_raw_responses(resolved_output_dir, years,
                                     output_csv_path)

    end = datetime.datetime.now()
    logging.info(f'Completed USDA Agriculture Survey pipeline in {end - start}')


def load_usda_api_key() -> str:
    """Validates and caches the USDA API key."""
    global _CACHED_API_KEY
    if _get_mode() == 'process':
        _CACHED_API_KEY = 'mock-key-for-process-mode'
        return _CACHED_API_KEY
    api_key = get_usda_api_key()
    if not api_key:
        raise ValueError(
            'USDA API key not found. Set USDA_API_KEY or provide --api_key.')
    return api_key


def get_usda_api_key() -> str:
    """Reads the USDA API key from env/path and caches it in memory."""
    global _CACHED_API_KEY
    if _CACHED_API_KEY:
        return _CACHED_API_KEY

    api_key_path = _get_api_key_path()
    env_key = os.environ.get('USDA_API_KEY', '').strip()
    if api_key_path == DEFAULT_API_KEY_PATH and env_key:
        _CACHED_API_KEY = env_key
        return _CACHED_API_KEY

    file_config = file_util.file_load_py_dict(api_key_path)
    api_key = (file_config or {}).get('api_key')
    if api_key:
        _CACHED_API_KEY = api_key
    return api_key


def main(_) -> None:
    if _get_mode() != 'process':
        load_usda_api_key()
        logging.info('USDA API key successfully loaded.')
    download_multiple_years()


if __name__ == '__main__':
    _define_flags()
    app.run(main)
