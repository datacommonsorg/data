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
"""Downloads raw USDA QuickStats Agriculture Survey CSV responses.

To run this script, supply a USDA QuickStats API key (resolved in order):
1. `--api_key=/path/to/key.json` (containing `{"api_key": "..."}`) when passed explicitly
2. Environment variable `USDA_API_KEY`
3. Default GCS config `gs://unresolved_mcf/us_usda/ag_survey/api_key.json`
   (available to Data Commons automation/team members)

You can request a free API key at: https://quickstats.nass.usda.gov/api/
"""

from collections import deque
import csv
import datetime
import io
from itertools import repeat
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
import log_util
import redaction

API_BASE = 'https://quickstats.nass.usda.gov/api'
DEFAULT_API_KEY_PATH = 'gs://unresolved_mcf/us_usda/ag_survey/api_key.json'

QUICKSTATS_ROW_LIMIT = 50000
CSV_ERROR_PREVIEW_CHARS = 500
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
    specs = (
        (
            flags.DEFINE_string,
            'output_dir',
            os.path.join(_SCRIPT_PATH, 'input_files'),
            'Directory for raw CSV responses (raw/<year>/).',
        ),
        (
            flags.DEFINE_integer,
            'start_year',
            2024,
            'First survey year to download.',
        ),
        (
            flags.DEFINE_integer,
            'end_year',
            0,
            'Optional inclusive end year (<= 0 uses current year).',
        ),
        (
            flags.DEFINE_string,
            'api_key',
            DEFAULT_API_KEY_PATH,
            'Path (local or gs://) to JSON dict containing USDA API key.',
        ),
    )
    for define_fn, name, default, help_text in specs:
        if name not in _FLAGS:
            define_fn(name, default, help_text)


class QueryLimitExceededError(Exception):
    """Raised when a QuickStats query exceeds the 50,000-row API limit."""


class QuickStatsClientError(RuntimeError):
    """Raised on non-retryable HTTP 4xx errors from the QuickStats API."""


def _get_flag_value(name: str, default: Any) -> Any:
    if _FLAGS.is_parsed() and name in _FLAGS:
        return getattr(_FLAGS, name)
    return default


def _get_output_dir() -> str:
    return _get_flag_value('output_dir',
                           os.path.join(_SCRIPT_PATH, 'input_files'))


def _get_start_year() -> int:
    return _get_flag_value('start_year', 2024)


def _get_end_year() -> int:
    end_year = _get_flag_value('end_year', 0)
    return end_year if end_year > 0 else datetime.datetime.now().year


def _get_api_key_path() -> str:
    return _get_flag_value('api_key', DEFAULT_API_KEY_PATH)


def _sanitize_filename(name: Any) -> str:
    return re.sub(r'[^a-zA-Z0-9_-]', '_', str(name)).strip('_') or 'part'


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

_ROW_LIMIT_EXCLUDE_TOKENS = (
    'rate limit',
    'rate-limit',
    'ratelimit',
    'quota',
    'api key',
    'unauthorized',
    'token',
    'too many requests',
    'throttl',
)

_RATE_LIMIT_TOKENS = (
    'rate limit',
    'rate-limit',
    'ratelimit',
    'too many requests',
    'throttl',
)

_RATE_LIMIT_EXCLUDE_TOKENS = ('quota', 'invalid', 'unauthorized')

_EMPTY_QUERY_EXCLUDE_TOKENS = (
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
)

_EMPTY_QUERY_TOKENS = (
    'no data found',
    'invalid query',
    'unsupported query',
)


def _contains_any(text: str, tokens: tuple[str, ...]) -> bool:
    return any(tok in text for tok in tokens)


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
    if _contains_any(lowered, _ROW_LIMIT_EXCLUDE_TOKENS):
        return False
    return any(pattern.search(lowered) for pattern in _ROW_LIMIT_PATTERNS)


def _is_rate_limit_error(err_text: str) -> bool:
    """Returns True for transient HTTP 400 rate-limiting/throttling errors."""
    lowered = str(err_text or '').lower()
    return (not _contains_any(lowered, _RATE_LIMIT_EXCLUDE_TOKENS) and
            _contains_any(lowered, _RATE_LIMIT_TOKENS))


def _is_empty_query_400(err_text: str) -> bool:
    """Returns True only for benign QuickStats 400 empty-result responses."""
    lowered = str(err_text or '').lower()
    return (not _contains_any(lowered, _EMPTY_QUERY_EXCLUDE_TOKENS) and
            _contains_any(lowered, _EMPTY_QUERY_TOKENS))


REQUIRED_CSV_COLUMNS = frozenset({
    'short_desc',
    'domaincat_desc',
    'state_fips_code',
    'county_code',
    'year',
})
REQUIRED_VALUE_COLUMNS = frozenset({'Value', 'value'})


def _format_payload_preview(text: str) -> str:
    snippet = text[:CSV_ERROR_PREVIEW_CHARS].replace('\r', '\\r').replace(
        '\n', '\\n')
    return redaction.redact_text(snippet)


def _validate_and_count_csv_rows(csv_text: str,
                                 context: str,
                                 allow_empty: bool = True) -> int:
    """Validates QuickStats CSV headers and returns non-empty data row count."""
    if not isinstance(csv_text, str) or not csv_text.lstrip('\ufeff').strip():
        if not allow_empty:
            logging.error(f'Empty CSV response for {context}')
            raise RuntimeError(f'Empty CSV response for {context}')
        return 0
    reader = csv.reader(io.StringIO(csv_text.lstrip('\ufeff')))
    header = next(reader, None)
    if not header:
        if not allow_empty:
            preview = _format_payload_preview(csv_text)
            logging.error(
                f'Missing CSV header for {context}; payload_preview={preview!r}'
            )
            raise RuntimeError(f'Missing CSV header for {context}')
        return 0
    cols = {col.strip() for col in header}
    missing = sorted(REQUIRED_CSV_COLUMNS - cols)
    if not (cols & REQUIRED_VALUE_COLUMNS):
        missing.append('Value/value')
    if missing:
        safe_header = [redaction.redact_text(str(col)) for col in header[:20]]
        preview = _format_payload_preview(csv_text)
        logging.error(
            f'Unexpected CSV header for {context}: missing {missing}; '
            f'header={safe_header!r}; payload_preview={preview!r}')
        raise RuntimeError(
            f'Unexpected CSV header for {context}: missing {missing}')
    return sum(1 for row in reader if any(cell.strip() for cell in row))


def _write_text_atomic(file_path: str, content: str) -> None:
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    tmp_path = f'{file_path}.{os.getpid()}.tmp'
    with open(tmp_path, 'w', encoding='utf-8', newline='') as f:
        f.write(content)
    os.replace(tmp_path, file_path)


def get_raw_dir(output_dir: str, year: int) -> str:
    return os.path.join(output_dir, 'raw', str(year))


def get_response_file_path(output_dir: str, year: int, partition: str) -> str:
    return os.path.join(get_raw_dir(output_dir, year),
                        f'{_sanitize_filename(partition)}.csv')


def _init_worker(cached_api_key: str | None) -> None:
    """Configures log redaction and propagates the API key to worker processes."""
    global _CACHED_API_KEY
    log_util.configure_logging(enable_cloud_logging=False)
    redaction.register_secrets_from_mapping(os.environ)
    if cached_api_key:
        if not _CACHED_API_KEY:
            _CACHED_API_KEY = cached_api_key
        redaction.register_secrets(cached_api_key)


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
        err_msg = redaction.redact_text(str(e))
        logging.error(
            f'Partition {partition_name} failed with non-retryable error for '
            f'year {year}: {err_msg}')
        return (partition_name, False, err_msg, False)
    except Exception as e:
        err_msg = redaction.redact_text(str(e))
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
) -> None:
    """Downloads raw county-level QuickStats CSV responses for a single year."""
    start = datetime.datetime.now()
    logging.info(f'Start downloading year {year} at {start}')
    try:
        raw_dir = get_raw_dir(output_dir, year)
        if os.path.exists(raw_dir):
            for fname in os.listdir(raw_dir):
                if fname.endswith(('.csv', '.json', '.tmp')):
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
        redacted_err = redaction.redact_text(str(e))
        logging.error(f'Error downloading year {year}: {redacted_err}')
        raise RuntimeError(
            f'Failed to download data for year {year} due to: {redacted_err}'
        ) from e


def _read_cached_row_count(file_path: str) -> int | None:
    """Returns validated row count from a cached CSV file, or None if unavailable."""
    if not os.path.exists(file_path):
        return None
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            cached = f.read()
        return _validate_and_count_csv_rows(cached, f'cached file {file_path}')
    except Exception:
        return None


def _fetch_partition_csv(
    params: dict[str, Any],
    response_file: str,
    context: str,
    limit_label: str,
    reuse_existing: bool = False,
    log_write: bool = False,
) -> int:
    """Fetches, validates, limit-checks, and atomically writes a single CSV partition."""
    if reuse_existing:
        cached_rows = _read_cached_row_count(response_file)
        if cached_rows is not None:
            return cached_rows

    csv_text = get_data(params)
    if csv_text is None:
        raise RuntimeError(f'get_data() returned None for {limit_label}')
    row_count = _validate_and_count_csv_rows(csv_text, context)
    if row_count >= QUICKSTATS_ROW_LIMIT:
        raise QueryLimitExceededError(
            f'{limit_label} returned {row_count} rows (>= {QUICKSTATS_ROW_LIMIT}).'
        )
    if csv_text.strip():
        if log_write:
            logging.info(f'Writing response to file: {response_file}')
        _write_text_atomic(response_file, csv_text)
    return row_count


def _fetch_county_with_fallback(
    year: int,
    state_alpha: str,
    county: str,
    output_dir: str,
    reuse_existing: bool = False,
) -> int:
    """Fetches one county partition, falling back to commodities on the 50k cap."""
    partition_key = f'{state_alpha}_{_sanitize_filename(county)}'
    county_file = get_response_file_path(output_dir, year, partition_key)
    params = {
        'key': get_usda_api_key(),
        'source_desc': 'SURVEY',
        'agg_level_desc': 'COUNTY',
        'year': year,
        'state_alpha': state_alpha,
        'county_name': county,
        'format': 'CSV',
    }
    try:
        return _fetch_partition_csv(
            params,
            county_file,
            f'county {state_alpha}/{county} (year {year})',
            f'{state_alpha}/{county}',
            reuse_existing=reuse_existing,
        )
    except QueryLimitExceededError as limit_err:
        logging.warning(
            f'{limit_err} Falling back to commodity-level queries for '
            f'county {state_alpha}/{county}.')
        return _fetch_county_by_commodities(
            year,
            state_alpha,
            county,
            output_dir,
            reuse_existing=reuse_existing,
        )


def fetch_state_responses(
    state_alpha: str,
    year: int,
    output_dir: str,
    reuse_existing: bool = False,
) -> int:
    """Fetches county-level survey CSV responses for a state, splitting if >= 50k rows."""
    logging.info(f'Fetching data for state: {state_alpha} (year: {year})')
    response_file = get_response_file_path(output_dir, year, state_alpha)
    params = {
        'key': get_usda_api_key(),
        'source_desc': 'SURVEY',
        'agg_level_desc': 'COUNTY',
        'year': year,
        'state_alpha': state_alpha,
        'format': 'CSV',
    }
    try:
        return _fetch_partition_csv(
            params,
            response_file,
            f'state {state_alpha} (year {year})',
            f'State {state_alpha}',
            reuse_existing=reuse_existing,
            log_write=True,
        )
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
        redacted = redaction.redact_text(str(e))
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
) -> int:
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

    total_rows = 0
    failed_counties = []
    for county in counties:
        try:
            total_rows += _fetch_county_with_fallback(
                year,
                state_alpha,
                county,
                output_dir,
                reuse_existing=reuse_existing,
            )
        except (QuickStatsClientError, QueryLimitExceededError):
            raise
        except Exception as e:
            failed_counties.append((county, redaction.redact_text(str(e))))

    if failed_counties:
        sample = ', '.join(f'{c} ({err})' for c, err in failed_counties[:3])
        raise RuntimeError(
            f'Failed {len(failed_counties)}/{len(counties)} counties in state '
            f'{state_alpha}: {sample}')

    return total_rows


def _fetch_county_by_commodities(
    year: int,
    state_alpha: str,
    county: str,
    output_dir: str,
    reuse_existing: bool = False,
) -> int:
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

    total_rows = 0
    failed_commodities = []
    for commodity in commodities:
        partition_key = (f'{state_alpha}_{_sanitize_filename(county)}'
                         f'__commodity_{_sanitize_filename(commodity)}')
        commodity_file = get_response_file_path(output_dir, year, partition_key)
        params = {
            'key': get_usda_api_key(),
            'source_desc': 'SURVEY',
            'agg_level_desc': 'COUNTY',
            'year': year,
            'state_alpha': state_alpha,
            'county_name': county,
            'commodity_desc': commodity,
            'format': 'CSV',
        }
        try:
            total_rows += _fetch_partition_csv(
                params,
                commodity_file,
                f'commodity {state_alpha}/{county}/{commodity} (year {year})',
                f'{state_alpha}/{county}/{commodity}',
                reuse_existing=reuse_existing,
            )
        except (QuickStatsClientError, QueryLimitExceededError):
            raise
        except Exception as e:
            failed_commodities.append(
                (commodity, redaction.redact_text(str(e))))

    if failed_commodities:
        sample = ', '.join(f'{c} ({err})' for c, err in failed_commodities[:3])
        raise RuntimeError(
            f'Failed {len(failed_commodities)}/{len(commodities)} commodities '
            f'in county {state_alpha}/{county}: {sample}')

    return total_rows


def is_rate_limited() -> bool:
    current_time = time.time()
    while request_times and request_times[0] <= current_time - RATE_LIMIT_WINDOW:
        request_times.popleft()
    return len(request_times) >= MAX_REQUESTS_PER_WINDOW


def _wait_for_rate_limit() -> None:
    while is_rate_limited():
        time_until_reset = max(
            0.0, RATE_LIMIT_WINDOW - (time.time() - request_times[0]))
        logging.info(f'Rate limit hit. Waiting {time_until_reset:.1f} seconds.')
        time.sleep(time_until_reset)


def _send_quickstats_get(
    endpoint: str,
    params: dict[str, Any],
    safe_params: Any,
    *,
    check_row_limit: bool,
    empty_label: str,
) -> tuple[Any | None, str]:
    """Performs a rate-limited QuickStats GET and handles shared HTTP status logic."""
    _wait_for_rate_limit()
    url = f'{API_BASE}/{endpoint}'
    logging.info(f'Outbound request: GET {url} params={safe_params}')

    response = _get_http_session().get(url,
                                       params=params,
                                       timeout=REQUEST_TIMEOUT)
    if check_row_limit and response.status_code == 413:
        raise QueryLimitExceededError(
            f'API returned 413 Payload Too Large for query: {safe_params}')

    if response.status_code == 400:
        err_text = _extract_error_text(response)
        redacted_body = redaction.redact_text(
            str(getattr(response, 'text', '') or ''))
        if check_row_limit and _is_row_limit_error(err_text):
            raise QueryLimitExceededError(
                f'Query exceeded QuickStats limit for {safe_params}: '
                f'{redacted_body}')
        if _is_rate_limit_error(err_text):
            logging.warning(
                f'API returned 400 rate-limit error for {safe_params}: '
                f'{redacted_body}. Retrying...')
            raise requests.exceptions.RequestException(
                f'Status 400 rate limit error: {redacted_body}')
        if _is_empty_query_400(err_text):
            logging.info(
                f'Response: GET {url} params={safe_params} '
                f'status={response.status_code} {empty_label}=0 (empty query)')
            request_times.append(time.time())
            return None, url

    if (400 <= response.status_code < 500 and
            response.status_code not in RETRYABLE_4XX_STATUS_CODES):
        redacted_body = redaction.redact_text(
            str(getattr(response, 'text', '') or ''))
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
    return response, url


@retry(
    tries=RETRY_TRIES,
    delay=RETRY_DELAY,
    backoff=RETRY_BACKOFF,
    max_delay=RETRY_MAX_DELAY,
    jitter=RETRY_JITTER,
    exceptions=requests.exceptions.RequestException,
)
def get_data(params: dict[str, Any]) -> str:
    """Downloads CSV data from QuickStats /api_GET with rate limiting and retry handling."""
    request_params = dict(params)
    request_params.setdefault('format', 'CSV')
    if request_params.get('key'):
        redaction.register_secrets(request_params['key'])
    safe_params = redaction.redact_http_params(request_params)

    try:
        response, url = _send_quickstats_get(
            'api_GET',
            request_params,
            safe_params,
            check_row_limit=True,
            empty_label='rows',
        )
        if response is None:
            return ''
        csv_text = getattr(response, 'text', '')
        try:
            rows = _validate_and_count_csv_rows(
                csv_text,
                f'GET {url} params={safe_params}',
                allow_empty=False,
            )
        except RuntimeError as e:
            raise requests.exceptions.RequestException(str(e)) from None
        logging.info(f'Response: GET {url} params={safe_params} '
                     f'status={response.status_code} rows={rows}')
        return csv_text
    except (QueryLimitExceededError, QuickStatsClientError):
        raise
    except requests.exceptions.RequestException as e:
        redacted_err = redaction.redact_text(str(e))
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
    if isinstance(params, dict) and params.get('key'):
        redaction.register_secrets(params['key'])
    safe_params = redaction.redact_http_params(params)

    try:
        response, url = _send_quickstats_get(
            'get_param_values',
            params,
            safe_params,
            check_row_limit=False,
            empty_label='values',
        )
        if response is None:
            return {}
        payload = response.json()
        logging.info(f'Response: GET {url} params={safe_params} '
                     f'status={response.status_code}')
        return payload
    except QuickStatsClientError:
        raise
    except requests.exceptions.RequestException as e:
        redacted_err = redaction.redact_text(str(e))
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
        if isinstance(response,
                      dict) and param in response and (response[param] or
                                                       extra_filters):
            return response[param]
        raise RuntimeError(
            f"Parameter '{param}' missing or empty in API response for "
            f'{redaction.redact_http_params(params)}')
    except QuickStatsClientError as e:
        redacted_err = redaction.redact_text(str(e))
        logging.error(f'Permanent client error retrieving parameter values for '
                      f"'{param}': {redacted_err}")
        raise QuickStatsClientError(
            f"Failed to retrieve parameter values for '{param}': {redacted_err}"
        ) from None
    except Exception as e:
        redacted_err = redaction.redact_text(str(e))
        logging.error(
            f"Failed to retrieve parameter values for '{param}': {redacted_err}"
        )
        raise RuntimeError(
            f"Failed to retrieve parameter values for '{param}': {redacted_err}"
        ) from e


def download_multiple_years(
    start_year: int | None = None,
    end_year: int | None = None,
    output_dir: str | None = None,
) -> None:
    """Downloads raw CSV responses across configured survey years."""
    start = datetime.datetime.now()
    logging.info(f'Start USDA Agriculture Survey download: {start}')

    resolved_start = start_year if start_year is not None else _get_start_year()
    resolved_end = end_year if end_year is not None else _get_end_year()
    if resolved_end < resolved_start:
        raise ValueError(
            f'end_year ({resolved_end}) must be >= start_year ({resolved_start})'
        )
    resolved_output_dir = (output_dir
                           if output_dir is not None else _get_output_dir())
    years = list(range(resolved_start, resolved_end + 1))

    logging.info('Getting state_alpha values once for all years')
    states = get_param_values('state_alpha')
    for year in years:
        download_year_data(year, resolved_output_dir, states=states)

    end = datetime.datetime.now()
    logging.info(f'Completed USDA Agriculture Survey download in {end - start}')


def load_usda_api_key() -> str:
    """Validates and caches the USDA API key."""
    api_key = get_usda_api_key()
    if not api_key:
        raise ValueError(
            'USDA API key not found. Set USDA_API_KEY or provide --api_key.')
    return api_key


def get_usda_api_key() -> str:
    """Reads the USDA API key from env/path and caches it in memory."""
    global _CACHED_API_KEY
    if _CACHED_API_KEY:
        redaction.register_secrets(_CACHED_API_KEY)
        return _CACHED_API_KEY

    api_key_path = _get_api_key_path()
    env_key = os.environ.get('USDA_API_KEY', '').strip()
    if api_key_path == DEFAULT_API_KEY_PATH and env_key:
        _CACHED_API_KEY = env_key
        redaction.register_secrets(_CACHED_API_KEY)
        return _CACHED_API_KEY

    file_config = file_util.file_load_py_dict(api_key_path)
    if file_config:
        redaction.register_secrets_from_mapping(file_config)
    api_key = (file_config or {}).get('api_key')
    if api_key:
        _CACHED_API_KEY = api_key
        redaction.register_secrets(api_key)
    return api_key


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=False)
    redaction.register_secrets_from_mapping(os.environ)
    redaction.register_secrets_from_cli_args(sys.argv)
    load_usda_api_key()
    logging.info('USDA API key successfully loaded.')
    download_multiple_years()


if __name__ == '__main__':
    _define_flags()
    app.run(main)
