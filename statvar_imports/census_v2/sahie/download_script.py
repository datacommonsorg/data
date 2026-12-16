# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#             https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# How to run the script to download the files:
# python3 download_script.py

import datetime
import glob
import os
import re
import shutil
import sys
import time
from urllib.parse import parse_qsl
from urllib.parse import urlencode
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

from absl import app
from absl import logging
import requests
from retry import retry

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(_SCRIPT_PATH, '../../../util/'))
from download_util_script import download_file

_DEFAULT_HEADERS = {
    'User-Agent': 'DataCommons-Import-Automation/1.0 (support@datacommons.org)'
}

_DIRECTORY_INDEX_URL = (
    'https://www2.census.gov/programs-surveys/sahie/datasets/time-series/'
    'estimates-acs/')
_BASE_URL = _DIRECTORY_INDEX_URL + 'sahie-{year}-csv.zip'
# Match only standard annual CSV archives (e.g. sahie-2024-csv.zip) and
# exclude supplemental/comparison files (e.g. sahie-2023-sup-csv.zip).
_ARCHIVE_LINK_PATTERN = re.compile(
    r'href=["\'](?:[^"\']*/)?sahie-(\d{4})-csv\.zip["\']', re.IGNORECASE)
_ZIP_MAGIC_SIGNATURES = (b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08')
_ZIP_CONTENT_TYPES = (
    'application/zip',
    'application/x-zip-compressed',
    'application/octet-stream',
)
_WAF_BLOCK_MARKERS = ('request rejected', 'access denied')
_DIAGNOSTIC_HEADERS = (
    'Content-Type',
    'Content-Length',
    'Content-Range',
    'cf-cache-status',
    'age',
    'last-modified',
    'server',
)
_PREVIEW_HEAD_BYTES = 512
_PREVIEW_TAIL_BYTES = 256

_RAW_DIRECTORY = os.path.join(_SCRIPT_PATH, 'raw_files')
_OUTPUT_DIRECTORY = os.path.join(_SCRIPT_PATH, 'input_files')
_START_YEAR = 2018
# US Census SAHIE has a ~2-year publication lag (released late in the year, so
# up to 3 years lag in early calendar months). Historical years up to
# (current_year - _MAX_PUBLICATION_LAG_YEARS) must exist; newer candidate years
# are discovered from the Census directory index or probed before downloading.
_MAX_PUBLICATION_LAG_YEARS = 3


class _TransientHTTPError(requests.exceptions.HTTPError):
    """Exception raised for retryable HTTP status codes (429 and 5xx)."""


def _append_cache_buster(url: str, token: str = None) -> str:
    """Returns url with a cache-busting query parameter to bypass stale CDN entries."""
    parts = urlsplit(url)
    query_items = [(k, v) for k, v in parse_qsl(parts.query) if k != '_cb']
    query_items.append(
        ('_cb', token if token is not None else str(int(time.time()))))
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                       urlencode(query_items), parts.fragment))


def _format_body_preview(body: bytes) -> str:
    """Formats a bounded, single-line diagnostic preview of response bytes."""
    if not body:
        return '<empty>'
    if len(body) <= _PREVIEW_HEAD_BYTES:
        return repr(body.decode('utf-8', errors='replace'))
    head = body[:_PREVIEW_HEAD_BYTES].decode('utf-8', errors='replace')
    tail = body[-_PREVIEW_TAIL_BYTES:].decode('utf-8', errors='replace')
    return f'head={head!r} ... tail={tail!r}'


def _extract_diagnostic_headers(response: requests.Response) -> dict:
    """Extracts key HTTP/CDN headers from a response for structured logging."""
    raw_headers = getattr(response, 'headers', None) or {}
    # Support plain dicts in unit tests as well as CaseInsensitiveDict.
    lower_map = {k.lower(): v for k, v in raw_headers.items()}
    return {
        name: lower_map[name.lower()]
        for name in _DIAGNOSTIC_HEADERS
        if name.lower() in lower_map
    }


def _log_response_diagnostics(method: str,
                              url: str,
                              response: requests.Response,
                              reason: str,
                              body_sample: bytes = b'') -> None:
    """Logs HTTP status, headers, byte count, and sample bytes for debugging."""
    diag_headers = _extract_diagnostic_headers(response)
    final_url = getattr(response, 'url', url) or url
    logging.warning(
        f"Unexpected HTTP response ({reason}): method={method} url={url} "
        f"final_url={final_url} status={response.status_code} "
        f"headers={diag_headers} sample_bytes={len(body_sample)} "
        f"body_preview={_format_body_preview(body_sample)}")


def _read_bounded_bytes(response: requests.Response, max_bytes: int) -> bytes:
    """Reads up to max_bytes from a streaming or in-memory requests.Response."""
    chunks = []
    remaining = max_bytes
    for chunk in response.iter_content(chunk_size=min(1024, max_bytes)):
        if not chunk:
            continue
        chunks.append(chunk[:remaining])
        remaining -= len(chunk)
        if remaining <= 0:
            break
    if chunks:
        return b''.join(chunks)
    content = getattr(response, 'content', b'')
    if isinstance(content, bytes):
        return content[:max_bytes]
    return b''


def _has_zip_content_type(response: requests.Response) -> bool:
    """Returns True if Content-Type is compatible with a ZIP archive (or absent)."""
    raw_headers = getattr(response, 'headers', None) or {}
    lower_map = {k.lower(): v for k, v in raw_headers.items()}
    content_type = lower_map.get('content-type',
                                 '').split(';')[0].strip().lower()
    if not content_type:
        return True
    return content_type in _ZIP_CONTENT_TYPES


def _fetch_body_sample(url: str,
                       session: requests.Session,
                       headers: dict = None,
                       max_bytes: int = 1024) -> bytes:
    """Best-effort fetch of initial response bytes for diagnostic logging."""
    req_lib = session if session is not None else requests
    sample_headers = dict(headers or {})
    sample_headers['Range'] = f'bytes=0-{max_bytes - 1}'
    try:
        response = req_lib.get(url,
                               headers=sample_headers,
                               allow_redirects=True,
                               stream=True,
                               timeout=10)
        try:
            return _read_bounded_bytes(response, max_bytes)
        finally:
            response.close()
    except requests.exceptions.RequestException:
        return b''


def _probe_zip_url(url: str,
                   session: requests.Session,
                   headers: dict = None,
                   tries: int = 3,
                   delay: int = 5,
                   backoff: int = 2) -> str:
    """Probes a SAHIE archive URL and classifies it as 'valid_zip', 'not_found', or 'non_zip'.

    Returns 'not_found' immediately on HTTP 404 without retrying.
    Rejects HTTP 200 soft-block / WAF / HTML error pages by verifying both
    Content-Type and ZIP magic bytes (PK\\x03\\x04 / PK\\x05\\x06 / PK\\x07\\x08).
    Retries transient network errors (ConnectionError, Timeout) and retryable
    HTTP status codes (429, 5xx), raising RuntimeError if probing fails.
    """

    @retry(tries=tries,
           delay=delay,
           backoff=backoff,
           exceptions=(requests.exceptions.ConnectionError,
                       requests.exceptions.Timeout, _TransientHTTPError))
    def _probe() -> str:
        logging.info(f"Probing availability via HEAD request: {url}")
        req_lib = session if session is not None else requests
        head_response = req_lib.head(url,
                                     headers=headers,
                                     allow_redirects=True,
                                     timeout=10)
        if head_response.status_code == 404:
            logging.info(f"HEAD {url} -> HTTP 404 (not found).")
            return 'not_found'
        if head_response.status_code == 429 or head_response.status_code >= 500:
            raise _TransientHTTPError(
                f"Transient HTTP {head_response.status_code} for HEAD {url}",
                response=head_response)
        if head_response.status_code != 405:
            head_response.raise_for_status()
            if not _has_zip_content_type(head_response):
                sample = _fetch_body_sample(url, session, headers)
                _log_response_diagnostics('HEAD',
                                          url,
                                          head_response,
                                          reason='non-ZIP Content-Type',
                                          body_sample=sample)
                return 'non_zip'

        # Verify ZIP magic bytes via a lightweight 512-byte Range GET so an HTML
        # error or WAF page with a missing/spoofed Content-Type is caught and
        # logged with a full body preview in a single request.
        range_headers = dict(headers or {})
        range_headers['Range'] = f'bytes=0-{_PREVIEW_HEAD_BYTES - 1}'
        get_response = req_lib.get(url,
                                   headers=range_headers,
                                   allow_redirects=True,
                                   stream=True,
                                   timeout=10)
        try:
            if get_response.status_code == 404:
                logging.info(
                    f"GET (Range 0-{_PREVIEW_HEAD_BYTES - 1}) {url} -> "
                    "HTTP 404 (not found).")
                return 'not_found'
            if get_response.status_code == 429 or get_response.status_code >= 500:
                raise _TransientHTTPError(
                    f"Transient HTTP {get_response.status_code} for GET {url}",
                    response=get_response)
            if get_response.status_code == 416:
                _log_response_diagnostics(
                    'GET',
                    url,
                    get_response,
                    reason='HTTP 416 Range Not Satisfiable (empty body)')
                return 'non_zip'
            get_response.raise_for_status()

            sample = _read_bounded_bytes(get_response, _PREVIEW_HEAD_BYTES)
            if not _has_zip_content_type(get_response):
                _log_response_diagnostics('GET',
                                          url,
                                          get_response,
                                          reason='non-ZIP Content-Type on GET',
                                          body_sample=sample)
                return 'non_zip'

            if not any(sample.startswith(sig) for sig in _ZIP_MAGIC_SIGNATURES):
                _log_response_diagnostics('GET',
                                          url,
                                          get_response,
                                          reason='missing ZIP magic signature',
                                          body_sample=sample)
                return 'non_zip'

            logging.info(
                f"GET (Range 0-{_PREVIEW_HEAD_BYTES - 1}) {url} -> "
                f"HTTP {get_response.status_code} (verified ZIP signature).")
            return 'valid_zip'
        finally:
            get_response.close()

    try:
        return _probe()
    except requests.exceptions.RequestException as e:
        logging.error(f"Error checking availability for {url}: {e}")
        raise RuntimeError(f"Failed availability check for {url}") from e


def _is_year_url_available(url: str,
                           session: requests.Session,
                           headers: dict = None,
                           tries: int = 3,
                           delay: int = 5,
                           backoff: int = 2) -> bool:
    """Checks whether a SAHIE release archive URL serves a valid ZIP file.

    Returns False immediately on HTTP 404 (unpublished year). When the canonical
    URL returns a non-ZIP response (e.g. a Cloudflare-cached F5 WAF HTTP 200
    HTML 'Request Rejected' page), re-probes once with a cache-busting query
    parameter to distinguish CDN cache poisoning from an actual archive.
    Retries transient network errors and 429/5xx, raising RuntimeError if
    availability cannot be verified.
    """
    status = _probe_zip_url(url=url,
                            session=session,
                            headers=headers,
                            tries=tries,
                            delay=delay,
                            backoff=backoff)
    if status == 'valid_zip':
        return True
    if status == 'not_found':
        return False

    # Re-probe once with a cache-buster to bypass stale CDN-cached WAF pages.
    busted_url = _append_cache_buster(url)
    logging.warning(
        f"Canonical URL returned non-ZIP response for {url}; re-probing origin "
        f"with cache-buster: {busted_url}")
    busted_status = _probe_zip_url(url=busted_url,
                                   session=session,
                                   headers=headers,
                                   tries=tries,
                                   delay=delay,
                                   backoff=backoff)
    if busted_status == 'valid_zip':
        logging.info(
            f"Origin returned valid ZIP via cache-busted probe: {busted_url}")
        return True
    if busted_status == 'not_found':
        logging.warning(
            f"Confirmed HTTP 404 from origin on cache-busted probe for {url} "
            "(CDN served a cached non-ZIP response for an unpublished year).")
        return False

    logging.warning(
        f"Origin also returned non-ZIP response for optional recent year URL "
        f"{url}; treating as unavailable.")
    return False


def _discover_published_years(session: requests.Session,
                              headers: dict,
                              start_year: int,
                              current_year: int,
                              latest_required_year: int,
                              index_url: str = _DIRECTORY_INDEX_URL,
                              tries: int = 3,
                              delay: int = 5,
                              backoff: int = 2):
    """Discovers published SAHIE CSV archive years from the Census directory index.

    Returns a sorted list of published years in [start_year, current_year] if
    the index is valid and covers all required historical years
    [start_year, latest_required_year]. Returns None on error or incomplete
    index so the caller can fall back to per-year probing.
    """

    @retry(tries=tries,
           delay=delay,
           backoff=backoff,
           exceptions=(requests.exceptions.ConnectionError,
                       requests.exceptions.Timeout, _TransientHTTPError))
    def _fetch_index() -> requests.Response:
        logging.info(f"Fetching Census SAHIE directory index: GET {index_url}")
        req_lib = session if session is not None else requests
        response = req_lib.get(index_url,
                               headers=headers,
                               allow_redirects=True,
                               timeout=15)
        if response.status_code == 429 or response.status_code >= 500:
            raise _TransientHTTPError(
                f"Transient HTTP {response.status_code} for GET {index_url}",
                response=response)
        response.raise_for_status()
        return response

    try:
        response = _fetch_index()
    except requests.exceptions.RequestException as e:
        logging.warning(
            f"Could not fetch Census directory index {index_url}: {e}. "
            "Falling back to per-year probing.")
        return None

    body_text = response.text or ''
    body_lower = body_text.lower()
    if any(marker in body_lower for marker in _WAF_BLOCK_MARKERS):
        _log_response_diagnostics(
            'GET',
            index_url,
            response,
            reason='WAF/access-denied page on directory index',
            body_sample=body_text.encode('utf-8', errors='replace')[:1024])
        return None

    discovered_years = sorted({
        int(match)
        for match in _ARCHIVE_LINK_PATTERN.findall(body_text)
        if start_year <= int(match) <= current_year
    })
    required_years = set(range(start_year, latest_required_year + 1))
    missing_required = sorted(required_years - set(discovered_years))
    if not discovered_years or missing_required:
        logging.warning(
            f"Census directory index {index_url} yielded years "
            f"{discovered_years} (missing required years {missing_required}). "
            "Falling back to per-year probing.")
        return None

    logging.info(
        f"GET {index_url} -> HTTP {response.status_code}; discovered published "
        f"SAHIE years: {discovered_years}")
    return discovered_years


def _download_year_archive(year: int, year_url: str, session: requests.Session,
                           headers: dict) -> None:
    """Downloads and unzips a SAHIE year archive, with cache-busted CDN recovery."""
    logging.info(f"Downloading SAHIE year {year}: GET {year_url}")
    success = download_file(url=year_url,
                            output_folder=_RAW_DIRECTORY,
                            unzip=True,
                            headers=headers,
                            session=session,
                            tries=5,
                            delay=10)
    if success:
        logging.info(f"GET {year_url} -> success for year {year}.")
        return

    # Log response metadata/preview from canonical URL before retrying with a
    # cache-buster (handles stale Cloudflare-cached WAF soft-200 pages on
    # published years).
    try:
        _probe_zip_url(url=year_url,
                       session=session,
                       headers=headers,
                       tries=1,
                       delay=0)
    except RuntimeError as probe_err:
        logging.warning(
            f"Diagnostic probe after failed download for {year_url} failed: "
            f"{probe_err}")

    busted_url = _append_cache_buster(year_url)
    logging.warning(
        f"Retrying SAHIE year {year} download with cache-buster to bypass "
        f"potential stale CDN cache: GET {busted_url}")
    busted_success = download_file(url=busted_url,
                                   output_folder=_RAW_DIRECTORY,
                                   unzip=True,
                                   headers=headers,
                                   session=session,
                                   tries=3,
                                   delay=10)
    if busted_success:
        logging.info(
            f"GET {busted_url} -> success for year {year} via cache-busted "
            "retry.")
        return

    logging.error(
        f"Failed to download SAHIE data for year {year} from {year_url} "
        f"(and cache-busted retry {busted_url}).")
    raise RuntimeError(
        f"Failed to download SAHIE data for year {year} from {year_url}.")


def clean_csv_file(file_path: str, output_path: str = None) -> None:
    """
    Cleans a single CSV file by removing the header description.
    Reads from file_path with UTF-8 (with fallback to Latin-1 for accented
    county names or preamble characters) and writes the cleaned CSV to
    output_path (or in-place to file_path if output_path is None) using UTF-8.
    """
    # List of required header columns to identify the start of the CSV data.
    header_parts = ['year', 'version', 'statefips', 'countyfips', 'geocat']
    target_path = output_path if output_path is not None else file_path
    temp_file_path = target_path + '.tmp'
    try:
        content = None
        for encoding in ('utf-8-sig', 'latin-1'):
            try:
                logging.info(
                    f"Reading {os.path.basename(file_path)} with {encoding} encoding."
                )
                with open(file_path, 'r', encoding=encoding) as infile:
                    content = infile.readlines()
                break
            except UnicodeDecodeError:
                logging.warning(
                    f"Failed to decode {os.path.basename(file_path)} with {encoding}, trying fallback encoding."
                )

        if content is None:
            raise RuntimeError(
                f"Failed to decode file {file_path} with supported encodings.")

        found_header = False
        os.makedirs(os.path.dirname(os.path.abspath(target_path)),
                    exist_ok=True)
        with open(temp_file_path, 'w', encoding='utf-8') as outfile:
            for line in content:
                # The actual CSV data starts with the comma-separated header row.
                if not found_header:
                    columns = [col.strip().lower() for col in line.split(',')]
                    if columns[:len(header_parts)] == header_parts:
                        found_header = True

                if found_header:
                    outfile.write(line)

        if not found_header:
            if os.path.exists(temp_file_path):
                os.remove(temp_file_path)
            raise RuntimeError(
                f"CSV header {header_parts} not found in {file_path}.")

        shutil.move(temp_file_path, target_path)
        logging.info(
            f"Successfully cleaned file: {os.path.basename(target_path)}")

    except Exception as e:
        if os.path.exists(temp_file_path):
            os.remove(temp_file_path)
        logging.error(f"Error processing file {file_path}: {e}")
        raise RuntimeError(f"Failed to process file {file_path}") from e


def main(_):
    logging.set_verbosity(logging.INFO)
    os.makedirs(_RAW_DIRECTORY, exist_ok=True)
    os.makedirs(_OUTPUT_DIRECTORY, exist_ok=True)
    logging.info(
        f"Directories '{_RAW_DIRECTORY}' and '{_OUTPUT_DIRECTORY}' ensured to exist."
    )

    current_year = datetime.datetime.now().year
    latest_required_year = max(_START_YEAR,
                               current_year - _MAX_PUBLICATION_LAG_YEARS)
    processing_succeeded = False

    try:
        # Remove any stale cleaned CSVs from prior local runs before writing new outputs.
        for existing_csv in glob.glob(os.path.join(_OUTPUT_DIRECTORY, '*.csv')):
            os.remove(existing_csv)

        downloaded_years = []
        with requests.Session() as session:
            published_years = _discover_published_years(
                session=session,
                headers=_DEFAULT_HEADERS,
                start_year=_START_YEAR,
                current_year=current_year,
                latest_required_year=latest_required_year)

            if published_years is not None:
                for year in published_years:
                    year_url = _BASE_URL.format(year=year)
                    _download_year_archive(year=year,
                                           year_url=year_url,
                                           session=session,
                                           headers=_DEFAULT_HEADERS)
                    downloaded_years.append(year)
            else:
                for year in range(_START_YEAR, current_year + 1):
                    year_url = _BASE_URL.format(year=year)
                    if year > latest_required_year:
                        if not _is_year_url_available(url=year_url,
                                                      session=session,
                                                      headers=_DEFAULT_HEADERS):
                            logging.warning(
                                f"Data for recent year {year} is not yet "
                                f"available at {year_url}. Stopping further "
                                "downloads.")
                            break

                    _download_year_archive(year=year,
                                           year_url=year_url,
                                           session=session,
                                           headers=_DEFAULT_HEADERS)
                    downloaded_years.append(year)

        raw_csv_files = sorted(glob.glob(os.path.join(_RAW_DIRECTORY, '*.csv')))
        if not raw_csv_files:
            raise RuntimeError(
                f"No CSV files were downloaded into '{_RAW_DIRECTORY}'.")

        # Verify every downloaded year produced an extracted CSV so an upstream
        # archive layout change (e.g. nested subfolder or non-CSV) fails loudly.
        extracted_names = [os.path.basename(p) for p in raw_csv_files]
        missing_year_csvs = [
            year for year in downloaded_years
            if not any(str(year) in name for name in extracted_names)
        ]
        if missing_year_csvs:
            raise RuntimeError(
                f"Downloaded archive(s) did not produce expected CSV files in "
                f"'{_RAW_DIRECTORY}' for year(s): {missing_year_csvs} "
                f"(found: {extracted_names}).")

        # Write cleaned CSV files to _OUTPUT_DIRECTORY while preserving raw files.
        for raw_csv_file in raw_csv_files:
            cleaned_csv_path = os.path.join(_OUTPUT_DIRECTORY,
                                            os.path.basename(raw_csv_file))
            clean_csv_file(raw_csv_file, cleaned_csv_path)

        processing_succeeded = True

    finally:
        if os.path.exists(_OUTPUT_DIRECTORY):
            for item in os.listdir(_OUTPUT_DIRECTORY):
                item_path = os.path.join(_OUTPUT_DIRECTORY, item)
                if item.endswith('.tmp') or item.endswith('.zip'):
                    os.remove(item_path)
                    logging.info(f"Removed temporary/archive file: {item_path}")
                elif not processing_succeeded and item.endswith('.csv'):
                    os.remove(item_path)
                    logging.info(
                        f"Removed incomplete CSV file after failure: {item_path}"
                    )

        logging.info("Final cleanup complete")


if __name__ == '__main__':
    app.run(main)
