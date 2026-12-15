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
"""Downloader for USDOL ETA 539 Weekly Claims and Extended Benefits Trigger Data."""

import csv
import os
import tempfile

from absl import app
from absl import flags
from absl import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_DOWNLOAD_URL = 'https://oui.doleta.gov/unemploy/csv/ar539.csv'
DEFAULT_OUTPUT_DIR = 'input_files'
DEFAULT_FILENAME = 'ar539.csv'
EXPECTED_HEADER = (
    'st',
    'rptdate',
    'c1',
    'c2',
    'c3',
    'c4',
    'c5',
    'c6',
    'c7',
    'c8',
    'c9',
    'c10',
    'c11',
    'c12',
    'c13',
    'c14',
    'c15',
    'c16',
    'c17',
    'c18',
    'c19',
    'c20',
    'c21',
    'c22',
    'c23',
)
_USER_AGENT = 'DataCommons-Import/1.0 (+https://datacommons.org)'
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags when invoked as a script."""
    flags.DEFINE_string(
        'download_url',
        DEFAULT_DOWNLOAD_URL,
        'URL of the USDOL ETA 539 CSV file to download.',
    )
    flags.DEFINE_float(
        'timeout_seconds',
        60.0,
        'HTTP request timeout in seconds.',
    )
    flags.DEFINE_integer(
        'retry_tries',
        3,
        'Maximum number of HTTP retry attempts on transient failures.',
    )
    flags.DEFINE_float(
        'retry_backoff',
        2.0,
        'Exponential backoff factor for urllib3 Retry.',
    )


def resolve_output_dir(output_dir: str) -> str:
    """Resolves relative output directories relative to this script's folder."""
    if not output_dir or not output_dir.strip():
        raise ValueError('output_dir must be a non-empty path.')
    if os.path.isabs(output_dir):
        return output_dir
    return os.path.join(_SCRIPT_DIR, output_dir)


def create_retry_session(
    retry_tries: int = 3,
    retry_backoff: float = 2.0,
) -> requests.Session:
    """Builds a requests.Session configured with retry and backoff."""
    retry_strategy = Retry(
        total=retry_tries,
        connect=retry_tries,
        read=retry_tries,
        status=retry_tries,
        backoff_factor=retry_backoff,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({'GET', 'HEAD'}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)
    session = requests.Session()
    session.headers.update({'User-Agent': _USER_AGENT})
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    return session


def _looks_like_html(content_type: str, sample_bytes: bytes) -> bool:
    """Detects HTML responses (including soft-404 error landing pages)."""
    if 'text/html' in (content_type or '').lower():
        return True
    snippet = sample_bytes.lstrip().lower()
    return snippet.startswith((b'<!doctype html', b'<html', b'<head'))


def validate_csv_file(csv_path: str) -> int:
    """Validates CSV encoding, expected 25-column header, and >= 1 data row."""
    with open(csv_path, 'r', encoding='utf-8', newline='') as f_in:
        reader = csv.reader(f_in)
        try:
            header = next(reader)
        except StopIteration as err:
            raise ValueError(
                f'Downloaded CSV {csv_path} is empty (missing header).'
            ) from err

        if tuple(header) != EXPECTED_HEADER:
            raise ValueError(
                f'Unexpected CSV header in {csv_path}: expected {EXPECTED_HEADER}, '
                f'got {tuple(header)}.')

        data_rows = 0
        for row in reader:
            if row:
                data_rows += 1
        if data_rows == 0:
            raise ValueError(
                f'Downloaded CSV {csv_path} contains header only and 0 data rows.'
            )
    return data_rows


def download_eta539_csv(
    download_url: str = DEFAULT_DOWNLOAD_URL,
    output_dir: str = DEFAULT_OUTPUT_DIR,
    timeout_seconds: float = 60.0,
    retry_tries: int = 3,
    retry_backoff: float = 2.0,
    session: requests.Session | None = None,
) -> str:
    """Downloads ar539.csv atomically after verifying HTTP 200 and CSV structure."""
    if not download_url or not download_url.startswith(('http://', 'https://')):
        raise ValueError(f'Invalid download_url: {download_url!r}')

    resolved_dir = resolve_output_dir(output_dir)
    os.makedirs(resolved_dir, exist_ok=True)
    dest_path = os.path.join(resolved_dir, DEFAULT_FILENAME)

    owns_session = session is None
    active_session = (session if session is not None else create_retry_session(
        retry_tries=retry_tries,
        retry_backoff=retry_backoff,
    ))

    tmp_path = None
    try:
        logging.info('Downloading GET %s', download_url)
        with active_session.get(
                download_url,
                stream=True,
                timeout=timeout_seconds,
                verify=True,
        ) as response:
            status_code = getattr(response, 'status_code', None)
            logging.info(
                'HTTP response from %s: status=%s',
                download_url,
                status_code,
            )
            response.raise_for_status()
            if status_code != 200:
                raise RuntimeError(
                    f'Expected HTTP 200 from {download_url}, got {status_code}.'
                )

            content_type = response.headers.get('Content-Type', '')
            fd, tmp_path = tempfile.mkstemp(
                prefix='.ar539_',
                suffix='.csv.tmp',
                dir=resolved_dir,
            )
            total_bytes = 0
            first_chunk = b''
            with os.fdopen(fd, 'wb') as tmp_file:
                for chunk in response.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    if not first_chunk:
                        first_chunk = chunk[:512]
                        if _looks_like_html(content_type, first_chunk):
                            raise ValueError(
                                f'Soft-404 / HTML content received from {download_url} '
                                f'(Content-Type={content_type!r}).')
                    tmp_file.write(chunk)
                    total_bytes += len(chunk)

        if total_bytes == 0:
            raise ValueError(f'Downloaded 0 bytes from {download_url}.')

        row_count = validate_csv_file(tmp_path)
        os.replace(tmp_path, dest_path)
        tmp_path = None
        logging.info(
            'Saved %s (%d bytes, %d data rows) from %s (HTTP %s).',
            dest_path,
            total_bytes,
            row_count,
            download_url,
            status_code,
        )
        return dest_path
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)
        if owns_session:
            active_session.close()


def main(argv: list[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError('Unexpected positional arguments.')
    logging.set_verbosity(logging.INFO)
    download_eta539_csv(
        download_url=FLAGS.download_url,
        timeout_seconds=FLAGS.timeout_seconds,
        retry_tries=FLAGS.retry_tries,
        retry_backoff=FLAGS.retry_backoff,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
