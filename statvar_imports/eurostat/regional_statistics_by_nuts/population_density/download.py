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
"""Downloads Eurostat regional population density (demo_r_d3dens) bulk TSV.

Fetches the compressed Eurostat SDMX 2.1 bulk TSV archive via
util/download_util.py, validates gzip and TSV structure in memory to reject
HTTP 200 soft-404 error pages, and atomically writes both the unchanged
.tsv.gz archive and extracted .tsv file into --output_dir.
"""

import gzip
import os
import sys
import tempfile
import zlib

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from absl import app
from absl import flags
from absl import logging

from util import download_util
from util import redaction

_FLAGS = flags.FLAGS

# Keep the Eurostat SDMX 2.1 bulk TSV endpoint instead of sdmx_cli.py/sdmx1:
# Eurostat serves demo_r_d3dens directly as a compressed tab-separated table
# that stat_var_processor.py reads natively, preserving exact parity with the
# existing production baseline.
DEFAULT_DATA_URL = (
    'https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/'
    'demo_r_d3dens/?format=TSV&compressed=true')
DEFAULT_OUTPUT_DIR = 'artifacts/EurostatData_PopulationDensity/input_files'
RAW_ARCHIVE_FILENAME = 'demo_r_d3dens.tsv.gz'
EXTRACTED_TSV_FILENAME = 'demo_r_d3dens.tsv'
_GZIP_MAGIC = b'\x1f\x8b'
_EXPECTED_HEADER_PREFIX = 'freq,unit,geo'


def _define_flags() -> None:
    """Defines command-line flags for the download script."""
    flags.DEFINE_string(
        'output_dir',
        DEFAULT_OUTPUT_DIR,
        'Directory where demo_r_d3dens.tsv.gz and demo_r_d3dens.tsv are saved '
        '(relative paths resolve against this script directory).',
    )
    flags.DEFINE_string(
        'url',
        DEFAULT_DATA_URL,
        'Eurostat bulk TSV download URL.',
    )
    flags.DEFINE_integer(
        'timeout',
        60,
        'HTTP request timeout in seconds.',
    )
    flags.DEFINE_integer(
        'retries',
        3,
        'Number of HTTP retry attempts.',
    )
    flags.DEFINE_integer(
        'retry_secs',
        5,
        'Delay in seconds between HTTP retries.',
    )


def resolve_output_dir(output_dir: str) -> str:
    """Resolves output_dir relative to this script directory when not absolute."""
    if os.path.isabs(output_dir):
        return output_dir
    return os.path.abspath(os.path.join(_MODULE_DIR, output_dir))


def validate_and_extract_gzip_tsv(content: bytes,
                                  url: str) -> tuple[bytes, int]:
    """Validates a gzipped Eurostat TSV payload and returns (tsv_bytes, rows)."""
    safe_url = redaction.redact_url(url)
    if not isinstance(content, (bytes, bytearray)):
        raise RuntimeError(f'Expected bytes response from {safe_url}, '
                           f'got {type(content).__name__}.')
    if not content:
        raise RuntimeError(f'Empty response body downloaded from {safe_url}.')

    raw_bytes = bytes(content)
    if not raw_bytes.startswith(_GZIP_MAGIC):
        preview = redaction.redact_text(raw_bytes[:200].decode(
            'utf-8', errors='replace'))
        raise RuntimeError(
            f'Expected gzip payload from {safe_url}, got non-gzip response '
            f'(possible HTTP 200 soft-404/error page): {preview!r}')

    try:
        decompressed = gzip.decompress(raw_bytes)
    except (OSError, EOFError, zlib.error) as exc:
        raise RuntimeError(
            f'Failed to decompress gzip payload from {safe_url}: {exc}'
        ) from exc

    if not decompressed:
        raise RuntimeError(
            f'Decompressed TSV payload from {safe_url} is empty.')

    try:
        text = decompressed.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise RuntimeError(
            f'Failed to decode decompressed TSV payload from {safe_url} as '
            f'UTF-8: {exc}') from exc

    raw_lines = text.splitlines()
    non_empty_lines = [line for line in raw_lines if line.strip()]
    if non_empty_lines:
        first_non_empty = non_empty_lines[0]
        first_non_empty_lower = first_non_empty.lower()
        if ('<html' in first_non_empty_lower or
                '<!doctype' in first_non_empty_lower):
            safe_preview = redaction.redact_text(first_non_empty[:200])
            raise RuntimeError(
                f'Received HTML error page inside gzip response from '
                f'{safe_url}: {safe_preview!r}')

    if len(non_empty_lines) < 2:
        raise RuntimeError(
            f'Decompressed TSV from {safe_url} has fewer than 2 non-empty '
            f'lines (got {len(non_empty_lines)}).')

    header = raw_lines[0]
    columns = header.split('\t')
    if len(columns) < 2 or _EXPECTED_HEADER_PREFIX not in columns[0].lower():
        safe_header = redaction.redact_text(header[:200])
        raise RuntimeError(
            f'Unexpected TSV header from {safe_url}: {safe_header!r}')

    data_lines = [line for line in raw_lines[1:] if line.strip()]
    if not data_lines:
        raise RuntimeError(
            f'Decompressed TSV from {safe_url} has fewer than 2 non-empty '
            f'lines (got 1).')

    return decompressed, len(data_lines)


def _atomic_write_files(file_payloads: list[tuple[str, bytes]]) -> None:
    """Writes payloads atomically using temp files in the target directory."""
    staged: list[tuple[str, str]] = []
    try:
        for target_path, payload in file_payloads:
            target_dir = os.path.dirname(os.path.abspath(target_path))
            os.makedirs(target_dir, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix='.tmp_')
            staged.append((tmp_path, target_path))
            with os.fdopen(fd, 'wb') as fp:
                fp.write(payload)
            os.chmod(tmp_path, 0o644)
        for tmp_path, target_path in staged:
            os.replace(tmp_path, target_path)
    finally:
        for tmp_path, _ in staged:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)


def download_population_density(
    output_dir: str,
    url: str = DEFAULT_DATA_URL,
    timeout: int = 60,
    retries: int = 3,
    retry_secs: int = 5,
) -> tuple[str, str]:
    """Downloads, validates, and atomically writes raw .tsv.gz and .tsv files."""
    resolved_dir = resolve_output_dir(output_dir)
    safe_url = redaction.redact_url(url)
    logging.info(
        'HTTP GET %s (output=bytes, timeout=%ds, retries=%d, retry_secs=%ds, '
        'use_cache=False)',
        safe_url,
        timeout,
        retries,
        retry_secs,
    )

    content = download_util.request_url(
        url=url,
        method='GET',
        output='bytes',
        timeout=timeout,
        retries=retries,
        retry_secs=retry_secs,
        use_cache=False,
    )
    if content is None:
        raise RuntimeError(
            f'HTTP GET request failed (non-2xx or network error) for '
            f'{safe_url}.')

    decompressed, data_rows = validate_and_extract_gzip_tsv(content, url)
    logging.info(
        'HTTP GET %s -> 2xx OK (%d bytes compressed, %d bytes decompressed, '
        '%d data rows)',
        safe_url,
        len(content),
        len(decompressed),
        data_rows,
    )

    gz_path = os.path.join(resolved_dir, RAW_ARCHIVE_FILENAME)
    tsv_path = os.path.join(resolved_dir, EXTRACTED_TSV_FILENAME)
    _atomic_write_files([
        (gz_path, bytes(content)),
        (tsv_path, decompressed),
    ])
    logging.info('Saved raw archive to %s and extracted TSV to %s', gz_path,
                 tsv_path)
    return gz_path, tsv_path


def main(argv: list[str]) -> None:
    del argv
    # Lazy import avoids registering util/log_util.py's module-level absl flag
    # during multi-import test discovery.
    from util import log_util
    log_util.configure_logging(enable_cloud_logging=True)
    logging.set_verbosity(logging.INFO)
    download_population_density(
        output_dir=_FLAGS.output_dir,
        url=_FLAGS.url,
        timeout=_FLAGS.timeout,
        retries=_FLAGS.retries,
        retry_secs=_FLAGS.retry_secs,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
