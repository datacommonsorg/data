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
"""Fetches population values from Wikidata for Data Commons places.

Reads a CSV of Data Commons places that have a Wikidata ID (columns `dcid` and
`qid`), asks the Wikidata Query Service for every population (P1082)
statement with a point-in-time (P585) qualifier, and writes the raw answers to
a CSV. Preprocessing happens separately in `preprocess_population.py`.

If Wikidata merged an item into another one, its QID is a redirect. Such a QID
gets the statements of the item it was merged into, but keeps its own QID in
the output, so the values still go to the same Data Commons places.

The script uses the new Wikidata Query Service (WDQS v2, QLever) by default.
`--endpoint` can point it back to the old service, but only while that still
answers POST requests directly instead of redirecting them.

Requests are sent one at a time in batches of QIDs over a single HTTP session.
Failures are retried at two levels that don't overlap, both with exponential
backoff and jitter:
- The session retries throttling (HTTP 429) and server errors (HTTP 500, 502,
  503 or 504), honoring the `Retry-After` header, up to
  `--max_status_retries` times per request.
- A request that breaks, because the connection fails or times out or the
  response is cut short or isn't valid JSON, is sent again as a whole, up to
  `--max_attempts` attempts per batch.

So one batch can send up to max_attempts * (max_status_retries + 1) requests,
30 with the defaults. Every retry is logged. If a batch still fails, the script
exits with an error and does not leave a partial output.

Usage:
  python3 fetch_population.py \
      --places_csv=input_files/places.csv \
      --output_csv=input_files/wikidata_population_raw.csv
"""

import csv
import os
import re
import time
from typing import Callable, Dict, Iterable, List, Sequence, Set

from absl import app
from absl import flags
from absl import logging
import requests
from requests.adapters import HTTPAdapter
import tenacity
from urllib3.util.retry import Retry

_FLAGS = flags.FLAGS
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# The new Wikidata Query Service (WDQS v2).
DEFAULT_ENDPOINT = 'https://query-next.wikidata.org/sparql'
USER_AGENT = ('DataCommonsWikidataPopulationImport/1.0 '
              '(https://datacommons.org; support@datacommons.org)')

# `merged_into` is the item that Wikidata merged the QID into, if any. The
# values then come from that item.
RAW_COLUMNS = [
    'dcid', 'qid', 'statement_id', 'rank', 'value', 'date', 'precision',
    'merged_into'
]

# Wikidata item IDs, for example "Q486860". Anything else is rejected so that
# input values can never change the meaning of the SPARQL query.
_QID_PATTERN = re.compile(r'^Q[1-9][0-9]*$')

# A population statement with a point-in-time qualifier whose date uses the
# proleptic Gregorian calendar (Q1985727). Rank is fetched so the preprocessing
# step can apply its rules. A QID that Wikidata merged into another item is a
# redirect (`owl:sameAs`) without statements of its own, so the statements are
# read from that item, which is returned as ?mergedInto. The prefixes are
# declared because the new query service adds the standard ones only during the
# migration.
_QUERY_TEMPLATE = """
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX p: <http://www.wikidata.org/prop/>
PREFIX ps: <http://www.wikidata.org/prop/statement/>
PREFIX pqv: <http://www.wikidata.org/prop/qualifier/value/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
SELECT ?place ?statement ?rank ?population ?date ?precision ?mergedInto
WHERE {{
  VALUES ?place {{ {values} }}
  {{ ?place p:P1082 ?statement . }}
  UNION
  {{ ?place owl:sameAs ?mergedInto .
    ?mergedInto p:P1082 ?statement . }}
  ?statement ps:P1082 ?population ;
             wikibase:rank ?rank ;
             pqv:P585 ?dateNode .
  ?dateNode wikibase:timeValue ?date ;
            wikibase:timePrecision ?precision ;
            wikibase:timeCalendarModel wd:Q1985727 .
}}
"""


class InvalidResponseError(Exception):
    """The response body isn't JSON with SPARQL results (`results.bindings`)."""


# Errors after which the whole request is sent again: the connection failed or
# timed out, or the response was cut short or isn't valid JSON. The session
# doesn't retry these itself. HTTP errors aren't in the list: the session
# retries throttling and server errors, and raises `RetryError` once it gives
# up.
_RETRYABLE_ERRORS = (
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    InvalidResponseError,
)

# Wait before sending a broken request again: 2, 4, 8, ... seconds, capped at
# 2 minutes, plus up to 1 second of random jitter.
_RETRY_WAIT = (tenacity.wait_exponential(multiplier=2, max=120) +
               tenacity.wait_random(0, 1))


def _define_flags():
    flags.DEFINE_string(
        'places_csv', os.path.join(_SCRIPT_DIR, 'input_files', 'places.csv'),
        'CSV with columns "dcid" and "qid" listing the places to fetch.')
    flags.DEFINE_string(
        'output_csv',
        os.path.join(_SCRIPT_DIR, 'input_files', 'wikidata_population_raw.csv'),
        'Where to write the raw population values.')
    flags.DEFINE_string(
        'endpoint', DEFAULT_ENDPOINT,
        'SPARQL endpoint of the Wikidata Query Service. The old service, '
        'https://query.wikidata.org/sparql, can be used until it shuts down on '
        '30 June 2027, but only while it still answers POST requests directly '
        'instead of redirecting them.')
    flags.DEFINE_integer('batch_size', 1000,
                         'Number of places to ask about per request.')
    flags.DEFINE_float('pause_sec', 1.0,
                       'Pause between requests, to stay polite.')
    flags.DEFINE_integer(
        'max_status_retries',
        5,
        'Retries of a request, after the first request, when it gets HTTP 429, '
        '500, 502, 503 or 504. Honors the Retry-After header.',
        lower_bound=0)
    flags.DEFINE_integer(
        'max_attempts',
        5,
        'Attempts per batch, including the first request, when the connection '
        'fails or times out, or the response is cut short or not valid JSON.',
        lower_bound=1)
    flags.DEFINE_float('timeout_sec', 120.0, 'Timeout for one request.')


def _preferred_qid(dcid: str, qids: Iterable[str]) -> str:
    """Returns the QID to keep for a DCID that has several.

    The QID in the DCID itself (`wikidataId/<QID>`) wins. Otherwise the lowest
    QID by number wins, so that the choice is the same on every run.
    """
    return min(qids,
               key=lambda qid: (dcid != f'wikidataId/{qid}', int(qid[1:])))


def read_places(path: str) -> Dict[str, List[str]]:
    """Reads the places CSV and returns a map from QID to DCIDs.

    Rows with a missing DCID or an invalid QID are skipped and logged. A QID
    can map to several DCIDs, and its values are written for each of them. A
    DCID with several QIDs keeps only one (see `_preferred_qid`), so that values
    of different Wikidata items never end up in the same series.
    """
    dcid_to_qid: Dict[str, str] = {}
    # All the QIDs of each DCID that has more than one.
    multi_qids: Dict[str, Set[str]] = {}
    skipped = 0
    with open(path, newline='') as f:
        reader = csv.DictReader(f)
        missing = {'dcid', 'qid'} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f'{path} is missing columns: {sorted(missing)}')
        for row in reader:
            dcid = (row.get('dcid') or '').strip()
            qid = (row.get('qid') or '').strip()
            if not dcid or not _QID_PATTERN.match(qid):
                skipped += 1
                continue
            first_qid = dcid_to_qid.setdefault(dcid, qid)
            if qid != first_qid:
                multi_qids.setdefault(dcid, {first_qid}).add(qid)
    if skipped:
        logging.warning('Skipped %d rows with a missing DCID or invalid QID.',
                        skipped)
    if multi_qids:
        examples = []
        for dcid, qids in multi_qids.items():
            kept = _preferred_qid(dcid, qids)
            dcid_to_qid[dcid] = kept
            if len(examples) < 10:
                ignored = ', '.join(sorted(qids - {kept}))
                examples.append(f'{dcid} keeps {kept}, ignores {ignored}')
        logging.warning(
            'Kept one QID for each of %d DCIDs with several QIDs and ignored '
            '%d other QIDs of those DCIDs. Examples: %s', len(multi_qids),
            sum(len(qids) - 1 for qids in multi_qids.values()),
            '; '.join(examples))
    qid_to_dcids: Dict[str, List[str]] = {}
    for dcid, qid in dcid_to_qid.items():
        qid_to_dcids.setdefault(qid, []).append(dcid)
    logging.info('Read %d distinct QIDs from %s.', len(qid_to_dcids), path)
    return qid_to_dcids


def build_query(qids: Sequence[str]) -> str:
    """Builds the SPARQL query for a batch of QIDs."""
    for qid in qids:
        if not _QID_PATTERN.match(qid):
            raise ValueError(f'Invalid Wikidata QID: {qid!r}')
    values = ' '.join(f'wd:{qid}' for qid in qids)
    return _QUERY_TEMPLATE.format(values=values)


def _last_part(uri: str, separator: str = '/') -> str:
    return uri.rsplit(separator, 1)[-1]


def parse_bindings(bindings: Iterable[dict]) -> List[Dict[str, str]]:
    """Converts SPARQL JSON result bindings into raw rows (without dcid)."""
    rows = []
    for b in bindings:
        # Only set for a QID that Wikidata merged into another item.
        merged_into = b.get('mergedInto', {}).get('value', '')
        rows.append({
            'qid': _last_part(b['place']['value']),
            'statement_id': _last_part(b['statement']['value']),
            'rank': _last_part(b['rank']['value'], '#'),
            'value': b['population']['value'],
            'date': b['date']['value'],
            'precision': b['precision']['value'],
            'merged_into': _last_part(merged_into),
        })
    return rows


class _LoggingRetry(Retry):
    """A urllib3 `Retry` that logs status retries at WARNING level.

    urllib3 logs retries after an HTTP status, such as 429 or 503, only at DEBUG
    level, so they would be missing from the job logs.
    """

    def increment(self, *args, **kwargs):
        # Log after super(), which raises instead of returning when no retries
        # are left, so that only retries that really happen are logged.
        retry = super().increment(*args, **kwargs)
        response = kwargs.get('response')
        if response is not None:
            method = args[0] if args else kwargs.get('method')
            host = response.connection.host if response.connection else None
            # The wait that urllib3's sleep() is about to use. Its random
            # backoff jitter is drawn again there, so it can differ by a second.
            wait = retry.get_retry_after(response) or retry.get_backoff_time()
            done = len(retry.history)
            logging.warning(
                'Retrying %s after HTTP %d from %s in %.1fs (retry %d of %d).',
                method, response.status, host, wait, done, done + retry.total)
        return retry


def make_session(max_status_retries: int = 5) -> requests.Session:
    """Returns an HTTP session for the Wikidata Query Service.

    The session sends the headers Wikidata asks clients to send, keeps the
    connection open between requests, and retries throttling and server errors
    with exponential backoff and jitter, logging each retry. POST is retried
    too: the query only reads data, so repeating it is safe.

    The session doesn't retry failed connections, timeouts or other errors:
    they raise right away, and `fetch_batch` sends the whole request again.
    """
    retry = _LoggingRetry(
        total=max_status_retries,
        # 0 rather than False: urllib3 then still wraps the error, so requests
        # raises its own exceptions, such as ConnectionError.
        connect=0,
        read=0,
        other=0,
        backoff_factor=2,
        backoff_jitter=1,
        backoff_max=120,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=['POST'],
        respect_retry_after_header=True,
    )
    session = requests.Session()
    session.mount('https://', HTTPAdapter(max_retries=retry))
    session.headers.update({
        'User-Agent': USER_AGENT,
        'Accept': 'application/sparql-results+json',
    })
    return session


def _post_query(qids: Sequence[str], session: requests.Session, endpoint: str,
                timeout_sec: float) -> List[dict]:
    """Sends one request for a batch of QIDs and returns the result bindings.

    Logs the request with its status. Raises `InvalidResponseError` if the
    response body isn't JSON with SPARQL results.
    """
    start = time.monotonic()
    response = session.post(endpoint,
                            data={'query': build_query(qids)},
                            timeout=timeout_sec)
    logging.info(
        'POST %s returned HTTP %d for %d QIDs (%s to %s): '
        '%d bytes in %.1fs.', endpoint, response.status_code, len(qids),
        qids[0], qids[-1], len(response.content),
        time.monotonic() - start)
    response.raise_for_status()
    try:
        return response.json()['results']['bindings']
    except (requests.exceptions.JSONDecodeError, KeyError, TypeError) as e:
        body = response.content.decode('utf-8', errors='replace')
        raise InvalidResponseError(
            f'Response has no SPARQL results ({e!r}). Content type '
            f'{response.headers.get("Content-Type")!r}, body starts with '
            f'{body[:200]!r}') from e


def fetch_batch(qids: Sequence[str],
                session: requests.Session,
                endpoint: str = DEFAULT_ENDPOINT,
                timeout_sec: float = 120.0,
                max_attempts: int = 5) -> List[dict]:
    """Returns the SPARQL result bindings for one batch of QIDs.

    The session retries throttling and server errors. A request that breaks
    instead (see `_RETRYABLE_ERRORS`) is sent again as a whole, up to
    `max_attempts` times in total. Each request and retry is logged so
    downloads can be traced from the job logs. Raises the last error if the
    batch still fails.
    """

    def log_retry(retry_state: tenacity.RetryCallState) -> None:
        error = retry_state.outcome.exception()
        logging.warning(
            'POST %s failed for %d QIDs (%s to %s) on attempt %d of %d, '
            'retrying in %.1fs: %s: %s', endpoint, len(qids), qids[0], qids[-1],
            retry_state.attempt_number, max_attempts,
            retry_state.next_action.sleep,
            type(error).__name__, error)

    retrying = tenacity.Retrying(
        retry=tenacity.retry_if_exception_type(_RETRYABLE_ERRORS),
        stop=tenacity.stop_after_attempt(max_attempts),
        wait=_RETRY_WAIT,
        before_sleep=log_retry,
        reraise=True)
    try:
        return retrying(_post_query, qids, session, endpoint, timeout_sec)
    except (requests.RequestException, InvalidResponseError) as e:
        logging.error('POST %s failed for %d QIDs (%s to %s): %s: %s', endpoint,
                      len(qids), qids[0], qids[-1],
                      type(e).__name__, e)
        raise


def fetch_all(qid_to_dcids: Dict[str, List[str]],
              output_csv: str,
              fetch: Callable[[Sequence[str]], List[dict]],
              batch_size: int = 1000,
              pause_sec: float = 1.0,
              sleep: Callable[[float], None] = time.sleep) -> int:
    """Fetches all places in batches and writes the raw CSV.

    Output is written to a temporary file and renamed at the end, so a failed
    run never leaves a partial output behind.

    Args:
      qid_to_dcids: Map from QID to the Data Commons places that use it.
      output_csv: Where to write the raw CSV.
      fetch: Function that returns SPARQL bindings for a batch of QIDs.
      batch_size: Number of QIDs per call to fetch.
      pause_sec: Pause between batches.
      sleep: Injected for tests.

    Returns:
      The number of rows written.
    """
    qids = sorted(qid_to_dcids)
    os.makedirs(os.path.dirname(os.path.abspath(output_csv)), exist_ok=True)
    tmp_path = output_csv + '.tmp'
    rows_written = 0
    # QIDs that got their values from the item they were merged into.
    merged_into: Dict[str, str] = {}
    num_batches = (len(qids) + batch_size - 1) // batch_size
    try:
        with open(tmp_path, 'w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=RAW_COLUMNS)
            writer.writeheader()
            for i in range(0, len(qids), batch_size):
                batch = qids[i:i + batch_size]
                start = time.monotonic()
                rows = parse_bindings(fetch(batch))
                for row in rows:
                    if row['merged_into']:
                        merged_into[row['qid']] = row['merged_into']
                    for dcid in qid_to_dcids.get(row['qid'], []):
                        writer.writerow({'dcid': dcid, **row})
                        rows_written += 1
                logging.info('Batch %d/%d: %d values in %.1fs.',
                             i // batch_size + 1, num_batches, len(rows),
                             time.monotonic() - start)
                if i + batch_size < len(qids):
                    sleep(pause_sec)
        os.replace(tmp_path, output_csv)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    examples = ', '.join(f'{qid} -> {target}'
                         for qid, target in sorted(merged_into.items())[:10])
    # Such an item that is in the place list too is a second Data Commons place
    # for the same Wikidata item.
    duplicates = sum(
        1 for target in merged_into.values() if target in qid_to_dcids)
    logging.info(
        '%d QIDs got values from the item they were merged into. For %d of '
        'them, that item is in the place list too (duplicate places).%s',
        len(merged_into), duplicates,
        f' Examples: {examples}' if examples else '')
    logging.info('Wrote %d rows to %s.', rows_written, output_csv)
    return rows_written


def main(_):
    qid_to_dcids = read_places(_FLAGS.places_csv)
    logging.info('Query template for each batch of QIDs:%s', _QUERY_TEMPLATE)
    with make_session(max_status_retries=_FLAGS.max_status_retries) as session:
        fetch_all(qid_to_dcids,
                  _FLAGS.output_csv,
                  lambda qids: fetch_batch(qids,
                                           session,
                                           endpoint=_FLAGS.endpoint,
                                           timeout_sec=_FLAGS.timeout_sec,
                                           max_attempts=_FLAGS.max_attempts),
                  batch_size=_FLAGS.batch_size,
                  pause_sec=_FLAGS.pause_sec)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
