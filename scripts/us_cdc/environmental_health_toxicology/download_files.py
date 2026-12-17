# Copyright 2024 Google LLC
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

import json
import os
from pathlib import Path
import re
import shutil
import urllib.parse

from absl import app
from absl import flags
from absl import logging
import requests
from retry import retry

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string('input_file_path', 'input_files', 'Input files path')
    flags.DEFINE_string(
        'config_file',
        'gs://unresolved_mcf/cdc/environmental/import_configs.json',
        'Config file path')


_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_INPUT_FILE_PATH = None

try:
    from . import config_util
except ImportError:
    import config_util

record_count_query = '?$query=select%20count(*)%20as%20COLUMN_ALIAS_GUARD__count'

_CENSUS_TRACT_PAGE_SIZE = 4_000_000
_SOCRATA_CATALOG_API_URL = 'https://api.us.socrata.com/api/catalog/v1'
_SOCRATA_RESOURCE_BASE_URL = 'https://data.cdc.gov/resource'
_REQUIRED_COUNTY_PM25_COLS = frozenset({
    'year',
    'date',
    'statefips',
    'countyfips',
    'pm25_mean_pred',
})


class TransientDownloadError(IOError):
    """Raised on transient HTTP status codes (429 or 5xx) for bounded retry."""


def _is_html_payload(raw_bytes_or_text: bytes | str) -> bool:
    """Returns True when an HTTP response body looks like an HTML error page."""
    if isinstance(raw_bytes_or_text, bytes):
        prefix = raw_bytes_or_text[:256].lstrip().lower()
        return prefix.startswith(b'<!doctype') or prefix.startswith(b'<html')
    prefix_str = raw_bytes_or_text[:256].lstrip().lower()
    return prefix_str.startswith('<!doctype') or prefix_str.startswith('<html')


def _save_raw_bytes(output_path: str, data: bytes) -> None:
    """Atomically writes raw HTTP response bytes to output_path."""
    parent_dir = os.path.dirname(output_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    tmp_path = f'{output_path}.tmp'
    try:
        with open(tmp_path, 'wb') as f:
            f.write(data)
        os.replace(tmp_path, output_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def _save_raw_response(output_path: str | None, resp: requests.Response,
                       url: str) -> None:
    """Best-effort atomic save of raw HTTP response bytes for GCS archiving."""
    if not output_path:
        return
    try:
        raw_content = getattr(resp, 'content', None)
        if isinstance(raw_content, (bytes, bytearray)):
            data = bytes(raw_content)
        else:
            raw_text = getattr(resp, 'text', None)
            data = (raw_text.encode('utf-8')
                    if isinstance(raw_text, str) else b'')
        _save_raw_bytes(output_path, data)
        logging.info('Saved raw response (%d bytes) from %s to %s', len(data),
                     url, output_path)
    except (OSError, requests.exceptions.RequestException) as exc:
        logging.warning('Failed to save raw response from %s to %s: %s', url,
                        output_path, exc)


def _preserve_error_file(src_path: str, error_path: str, url: str) -> None:
    """Moves a non-empty failed download file to error_path for GCS archiving."""
    if not os.path.exists(src_path):
        return
    try:
        size = os.path.getsize(src_path)
        if size > 0:
            parent_dir = os.path.dirname(error_path)
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            os.replace(src_path, error_path)
            logging.info(
                'Saved failed download content (%d bytes) from %s to %s', size,
                url, error_path)
        else:
            os.remove(src_path)
    except OSError as exc:
        logging.warning('Failed to preserve failed download %s as %s: %s',
                        src_path, error_path, exc)
        if os.path.exists(src_path):
            try:
                os.remove(src_path)
            except OSError:
                pass


def discover_latest_county_pm25_url(
    discovery_query: str,
    fallback_url: str,
    raw_catalog_output_path: str | None = None,
) -> str:
    """Discovers the newest CDC County-Level PM2.5 Socrata CSV URL via Catalog API.

    CDC periodically publishes multi-year County PM2.5 updates under a new 4x4
    Socrata dataset identifier (e.g. `7vdq-ztk9` -> `dqwm-pbi7` -> `53mz-4zqd`).
    This helper queries the Socrata Discovery API on `data.cdc.gov`, archives
    the unmodified response (including error responses as
    `<raw_catalog_output_path>.attempt_<n>.error`) for provenance/debugging when
    `raw_catalog_output_path` is provided, and selects the latest non-archived
    county-level PM2.5 dataset matching the required column schema. If the
    Catalog API is unreachable or returns no matching dataset, it logs a warning
    and falls back to `fallback_url`.
    """
    params = {
        'domains': 'data.cdc.gov',
        'only': 'datasets',
        'q': discovery_query,
        'limit': '25',
    }
    catalog_url = f'{_SOCRATA_CATALOG_API_URL}?{urllib.parse.urlencode(params)}'
    attempt = 0

    @retry(
        exceptions=(
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
            requests.exceptions.ChunkedEncodingError,
            TransientDownloadError,
        ),
        tries=3,
        delay=2,
        backoff=2,
    )
    def _fetch_catalog() -> dict:
        nonlocal attempt
        attempt += 1
        logging.info('Querying Socrata Catalog API: method=GET url=%s',
                     catalog_url)
        resp = requests.get(catalog_url, timeout=60)
        status_code = getattr(resp, 'status_code', None)
        if isinstance(status_code, int):
            logging.info('Socrata Catalog API status=%d for GET %s',
                         status_code, catalog_url)
        try:
            if isinstance(status_code, int) and (status_code == 429 or
                                                 status_code >= 500):
                raise TransientDownloadError(
                    f'Transient HTTP {status_code} from {catalog_url}')
            resp.raise_for_status()
            raw_text = resp.text or ''
            if not raw_text.strip() or _is_html_payload(raw_text):
                raise ValueError(
                    f'Empty or soft-404 HTML response from {catalog_url}')
            payload = json.loads(raw_text)
            if not isinstance(payload, dict):
                raise ValueError(
                    f'Unexpected Socrata Catalog JSON root from {catalog_url}')
        except Exception:
            if raw_catalog_output_path:
                _save_raw_response(
                    f'{raw_catalog_output_path}.attempt_{attempt}.error', resp,
                    catalog_url)
            raise
        _save_raw_response(raw_catalog_output_path, resp, catalog_url)
        return payload

    try:
        payload = _fetch_catalog()

        candidates = []
        for entry in (payload.get('results') or []):
            resource = entry.get('resource') or {}
            dataset_id = str(resource.get('id') or '').strip()
            name = str(resource.get('name') or '').strip()
            name_lower = name.lower()
            updated_at = str(resource.get('updatedAt') or '').strip()
            cols = {
                str(c).strip().lower()
                for c in (resource.get('columns_field_name') or [])
            }
            if not dataset_id or 'archived' in name_lower:
                continue
            if 'county' not in name_lower:
                continue
            if not any(
                    tok in name_lower for tok in ('pm2.5', 'pm 2.5', 'pm25')):
                continue
            if not _REQUIRED_COUNTY_PM25_COLS.issubset(
                    cols) or 'ctfips' in cols:
                continue
            years = [int(y) for y in re.findall(r'\b(20\d{2})\b', name)]
            max_year = max(years, default=0)
            candidates.append(
                ((max_year, updated_at, dataset_id), dataset_id, name))

        if not candidates:
            logging.warning(
                'No matching CDC County PM2.5 dataset found via Socrata '
                'Catalog query %r; falling back to configured URL %s',
                discovery_query, fallback_url)
            return fallback_url

        _, best_id, best_name = max(candidates, key=lambda item: item[0])
        discovered_url = f'{_SOCRATA_RESOURCE_BASE_URL}/{best_id}.csv'
        logging.info(
            'Discovered CDC County PM2.5 dataset id=%s name=%r url=%s '
            '(configured fallback=%s)', best_id, best_name, discovered_url,
            fallback_url)
        return discovered_url
    except Exception as exc:
        logging.warning(
            'Socrata Catalog discovery failed for query %r (%s); '
            'falling back to configured URL %s', discovery_query, exc,
            fallback_url)
        return fallback_url


def _stream_url_to_file(url: str, dest_path: str) -> None:
    """Streams an HTTP GET response to dest_path in 16MB binary chunks.

    Writes the response body even when the server returns an HTTP error status
    so callers can retain it for troubleshooting before propagating the error.
    """
    logging.info('Downloading URL: method=GET url=%s', url)
    status_code = None
    try:
        with requests.get(url, stream=True, timeout=(30, 300)) as response:
            raw_status = getattr(response, 'status_code', None)
            if isinstance(raw_status, int):
                status_code = raw_status
                logging.info(
                    'Download HTTP response: method=GET url=%s status_code=%d',
                    url, status_code)
            http_error = None
            try:
                response.raise_for_status()
            except requests.exceptions.HTTPError as exc:
                http_error = exc
            bytes_written = 0
            try:
                parent_dir = os.path.dirname(dest_path)
                if parent_dir:
                    os.makedirs(parent_dir, exist_ok=True)
                with open(dest_path, 'wb') as f:
                    for chunk in response.iter_content(chunk_size=16 * 1024 *
                                                       1024):
                        if chunk:
                            f.write(chunk)
                            bytes_written += len(chunk)
            except Exception as read_exc:
                if http_error is None:
                    raise
                logging.warning(
                    'Failed to read full error response body from %s '
                    '(status_code=%s): %s', url, status_code, read_exc)
            if http_error is not None:
                raise http_error
            logging.info(
                'Download succeeded: method=GET url=%s status_code=%s bytes=%d',
                url, status_code, bytes_written)
    except Exception as exc:
        logging.error(
            'Download failed: method=GET url=%s status_code=%s error=%s', url,
            status_code, exc)
        raise


def download_files(importname, configs):

    def download_with_retry(url, input_file_name):
        filename = os.path.join(_INPUT_FILE_PATH, input_file_name)
        tmp_filename = f"{filename}.tmp"
        attempt = 0

        @retry(tries=3, delay=2, backoff=2)
        def _download_once():
            nonlocal attempt
            attempt += 1
            logging.info(f"Downloading file from URL: {url}")
            try:
                _stream_url_to_file(url, tmp_filename)
                if not os.path.exists(tmp_filename) or os.path.getsize(
                        tmp_filename) <= 0:
                    raise IOError(
                        f"Downloaded file {tmp_filename} is empty or missing.")
                shutil.move(tmp_filename, filename)
                logging.info(f"Successfully saved {filename} from URL {url} "
                             f"({os.path.getsize(filename)} bytes)")
            except Exception as e:
                logging.error(
                    f"Failed to download {input_file_name} from URL {url}: {e}")
                _preserve_error_file(tmp_filename,
                                     f"{filename}.attempt_{attempt}.error", url)
                raise e

        _download_once()

    def download_paginated(base_url: str, input_file_name: str,
                           record_count: int) -> None:
        """Downloads large Socrata datasets in deterministic pages."""
        filename = os.path.join(_INPUT_FILE_PATH, input_file_name)
        tmp_filename = f"{filename}.tmp"
        page_tmp = f"{tmp_filename}.page"

        expected_header = None

        def fetch_page(page_url: str, expected_rows: int,
                       page_offset: int) -> None:
            attempt = 0

            @retry(exceptions=(requests.exceptions.RequestException, IOError),
                   tries=5,
                   delay=2,
                   backoff=2)
            def _fetch_once() -> None:
                nonlocal attempt
                attempt += 1
                try:
                    _stream_url_to_file(page_url, page_tmp)
                    if not os.path.exists(page_tmp) or os.path.getsize(
                            page_tmp) <= 0:
                        raise IOError(
                            f"Downloaded page {page_tmp} is empty or missing.")
                    with open(page_tmp, 'rb') as pf:
                        header = pf.readline()
                        if not header:
                            raise IOError(f"Missing CSV header from {page_url}")
                        normalized_header = header.rstrip(b'\r\n')
                        if _is_html_payload(normalized_header):
                            raise ValueError(
                                f"Soft-404 HTML response received from "
                                f"{page_url}")
                        if (expected_header is not None and
                                normalized_header != expected_header):
                            raise IOError(
                                f"CSV header mismatch on {page_url}: expected "
                                f"{expected_header!r}, got "
                                f"{normalized_header!r}")
                        row_count = sum(1 for line in pf if line.strip())
                    if row_count != expected_rows:
                        raise IOError(
                            f"Incomplete page from {page_url}: expected "
                            f"{expected_rows} rows, got {row_count}")
                except Exception as e:
                    logging.error(f"Failed page download for {input_file_name} "
                                  f"from {page_url}: {e}")
                    _preserve_error_file(
                        page_tmp,
                        f"{filename}.offset_{page_offset}.attempt_{attempt}.error",
                        page_url)
                    raise

            _fetch_once()

        offset = 0
        try:
            with open(tmp_filename, 'wb') as out_f:
                last_byte = b''
                while offset < record_count:
                    page_limit = min(_CENSUS_TRACT_PAGE_SIZE,
                                     record_count - offset)
                    page_url = (f"{base_url}?$limit={page_limit}"
                                f"&$offset={offset}&$order=:id")
                    logging.info(
                        f"Downloading {input_file_name} rows {offset}.."
                        f"{offset + page_limit} of {record_count} from "
                        f"{page_url}")
                    fetch_page(page_url, page_limit, offset)
                    with open(page_tmp, 'rb') as pf:
                        header = pf.readline()
                        if offset == 0:
                            expected_header = header.rstrip(b'\r\n')
                            out_f.write(header)
                            last_byte = header[-1:]
                        elif last_byte and last_byte != b'\n':
                            out_f.write(b'\n')
                            last_byte = b'\n'
                        while True:
                            chunk = pf.read(16 * 1024 * 1024)
                            if not chunk:
                                break
                            out_f.write(chunk)
                            last_byte = chunk[-1:]
                    os.remove(page_tmp)
                    offset += page_limit
            if not os.path.exists(tmp_filename) or os.path.getsize(
                    tmp_filename) <= 0:
                raise IOError(
                    f"Downloaded file {tmp_filename} is empty or missing.")
            shutil.move(tmp_filename, filename)
            logging.info(
                f"Successfully saved paginated {filename} from {base_url} "
                f"({os.path.getsize(filename)} bytes)")
        except Exception:
            _preserve_error_file(page_tmp, f"{filename}.offset_{offset}.error",
                                 base_url)
            _preserve_error_file(tmp_filename, f"{filename}.partial", base_url)
            raise

    def get_record_count_with_retry(count_url, raw_output_path=None):
        attempt = 0

        @retry(tries=3, delay=2, backoff=2)
        def _fetch_count():
            nonlocal attempt
            attempt += 1
            logging.info('Querying record count: method=GET url=%s', count_url)
            status_code = None
            try:
                resp = requests.get(count_url, timeout=60)
                raw_status = getattr(resp, 'status_code', None)
                if isinstance(raw_status, int):
                    status_code = raw_status
                    logging.info(
                        'Record count HTTP response: method=GET url=%s '
                        'status_code=%d', count_url, status_code)
                try:
                    resp.raise_for_status()
                    count = json.loads(
                        resp.text)[0]['COLUMN_ALIAS_GUARD__count']
                except Exception:
                    if raw_output_path:
                        _save_raw_response(
                            f'{raw_output_path}.attempt_{attempt}.error', resp,
                            count_url)
                    raise
                _save_raw_response(raw_output_path, resp, count_url)
                logging.info(
                    'Record count query succeeded: method=GET url=%s '
                    'status_code=%s count=%s', count_url, status_code, count)
                return count
            except Exception as exc:
                logging.error(
                    'Record count query failed: method=GET url=%s '
                    'status_code=%s error=%s', count_url, status_code, exc)
                raise

        return _fetch_count()

    url_new = None
    import_found = False
    try:
        for config in configs:
            if config["import_name"] == importname:
                import_found = True
                discovery_query = config.get("socrata_discovery_query")
                files = config["files"]
                for file_info in files:
                    url_new = file_info["url"]
                    logging.info(f"URL from config file {url_new}")
                    if discovery_query:
                        catalog_out = (os.path.join(
                            _INPUT_FILE_PATH,
                            "socrata_catalog_pm25_county.json")
                                       if _INPUT_FILE_PATH else None)
                        url_new = discover_latest_county_pm25_url(
                            discovery_query, url_new, catalog_out)
                    input_file_name = file_info["input_file_name"]
                    logging.info(f"Input File Name {input_file_name}")

                    count_url = url_new.replace('.csv', record_count_query)
                    input_stem = os.path.splitext(input_file_name)[0]
                    count_out = (os.path.join(
                        _INPUT_FILE_PATH, f"{input_stem}_record_count.json")
                                 if _INPUT_FILE_PATH else None)
                    record_count = int(
                        get_record_count_with_retry(count_url, count_out))
                    if record_count <= 0:
                        raise ValueError(
                            f"Invalid record count ({record_count}) returned "
                            f"for URL: {url_new}")
                    logging.info(
                        f"Numbers of records found for the URL {url_new} is "
                        f"{record_count}")
                    # Socrata API endpoints apply a default row limit (1,000)
                    # when $limit is omitted. Passing explicit $limit ensures
                    # the full dataset is downloaded.
                    if ("CensusTract" in importname or
                            importname == "CDCPM25" or
                            config.get("paginated", False)):
                        download_paginated(url_new, input_file_name,
                                           record_count)
                    else:
                        url_new = f"{url_new}?$limit={record_count}&$offset=0"
                        download_with_retry(url_new, input_file_name)
                    logging.info(
                        f"Successfully downloaded the source data from URL: "
                        f"{url_new}")
        if not import_found:
            raise ValueError(
                f"Import name '{importname}' not found in configuration")

    except Exception as e:
        logging.fatal(f"Error downloading URL {url_new or 'unknown'} - {e}")


def main(argv):
    """Main function to download the csv files."""
    if len(argv) < 2:
        logging.fatal(
            "Missing import name argument. Usage: download_files.py <import_name>"
        )
        return
    global _INPUT_FILE_PATH
    _INPUT_FILE_PATH = os.path.join(_MODULE_DIR, _FLAGS.input_file_path)
    Path(_INPUT_FILE_PATH).mkdir(parents=True, exist_ok=True)
    importname = argv[1]
    config = config_util.load_configs(_FLAGS.config_file,
                                      importname,
                                      module_dir=_MODULE_DIR)
    download_files(importname, config)


if __name__ == "__main__":
    _define_flags()
    app.run(main)
