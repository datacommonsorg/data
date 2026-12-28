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
"""Downloads and extracts Eurostat regional education enrollment TSV data."""

import gzip
import os
import sys
import tempfile
import zlib

from absl import app
from absl import flags

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import download_util
from util import log_util
from util import redaction

# Guideline exception: keep the legacy Eurostat SDMX 2.1 TSV URL rather than
# switching to tools/sdmx_import/sdmx_cli.py so the extracted TSV layout and
# Eurostat value flags remain identical for StatVar Processor parity.
_DATA_URL = ('https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/'
             'trng_lfse_04/?format=TSV&compressed=true')
_GZ_FILENAME = 'trng_lfse_04.tsv.gz'
_TSV_FILENAME = 'trng_lfse_04.tsv'
_EXPECTED_HEADER_PREFIX = 'freq,unit,sex,age,geo\\time_period'
_GZIP_MAGIC = b'\x1f\x8b'

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for the Eurostat download script."""
    flags.DEFINE_string(
        'output_folder',
        'artifacts/EurostatData_Education_Enrollment/input_files',
        'Folder where raw trng_lfse_04.tsv.gz and trng_lfse_04.tsv are saved.',
    )
    flags.DEFINE_string('url', _DATA_URL, 'Eurostat download URL.')
    flags.DEFINE_integer('timeout', 60, 'HTTP request timeout in seconds.')
    flags.DEFINE_integer('retries', 3, 'Maximum download retry attempts.')
    flags.DEFINE_integer('retry_secs', 5, 'Delay in seconds between retries.')


def _resolve_output_dir(output_folder: str) -> str:
    """Resolves output_folder relative to this script directory."""
    if os.path.isabs(output_folder):
        return output_folder
    return os.path.abspath(os.path.join(_MODULE_DIR, output_folder))


def validate_and_extract_gzip_tsv(content: bytes,
                                  url: str) -> tuple[bytes, int]:
    """Validates a gzipped Eurostat TSV payload and returns (tsv_bytes, rows)."""
    safe_url = redaction.redact_url(url)
    if not isinstance(content, (bytes, bytearray)):
        raise RuntimeError(f'Expected bytes response from GET {safe_url}, '
                           f'got {type(content).__name__}.')
    raw_bytes = bytes(content)
    if not raw_bytes:
        raise RuntimeError(
            f'Empty response body downloaded from GET {safe_url}.')

    if not raw_bytes.startswith(_GZIP_MAGIC):
        preview = redaction.redact_text(raw_bytes[:200].decode(
            'utf-8', errors='replace'))
        raise RuntimeError(
            f'Expected gzip payload from GET {safe_url}, got non-gzip response '
            f'(possible HTTP 200 soft-404/error page): {preview!r}')

    try:
        decompressed = gzip.decompress(raw_bytes)
    except (OSError, EOFError, zlib.error) as exc:
        raise RuntimeError(
            f'Failed to decompress gzip payload from GET {safe_url}: {exc}'
        ) from exc

    if not decompressed:
        raise RuntimeError(
            f'Decompressed TSV payload from GET {safe_url} is empty.')

    try:
        text = decompressed.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise RuntimeError(
            f'Failed to decode decompressed TSV payload from GET {safe_url} '
            f'as UTF-8: {exc}') from exc

    raw_lines = text.splitlines()
    non_empty_lines = [line for line in raw_lines if line.strip()]
    if non_empty_lines:
        first_lower = non_empty_lines[0].lower()
        if '<html' in first_lower or '<!doctype' in first_lower:
            safe_preview = redaction.redact_text(non_empty_lines[0][:200])
            raise RuntimeError(
                f'Received HTML error page inside gzip response from GET '
                f'{safe_url}: {safe_preview!r}')

    if len(non_empty_lines) < 2:
        raise RuntimeError(
            f'Decompressed TSV from GET {safe_url} has fewer than 2 non-empty '
            f'lines (got {len(non_empty_lines)}).')

    header = raw_lines[0]
    columns = header.split('\t')
    if len(columns) < 2 or _EXPECTED_HEADER_PREFIX not in columns[0].lower():
        safe_header = redaction.redact_text(header[:200])
        raise RuntimeError(
            f'Unexpected TSV header from GET {safe_url}: {safe_header!r}')

    data_lines = [line for line in raw_lines[1:] if line.strip()]
    if not data_lines:
        raise RuntimeError(
            f'Decompressed TSV from GET {safe_url} has no data rows.')

    return decompressed, len(data_lines)


def _atomic_write_files(file_payloads: list[tuple[str, bytes]]) -> None:
    """Writes payloads atomically using temporary files in the target dir."""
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


def download_data(
    output_folder: str,
    url: str = _DATA_URL,
    timeout: int = 60,
    retries: int = 3,
    retry_secs: int = 5,
) -> tuple[str, str]:
    """Downloads the gzipped Eurostat TSV and extracts it atomically.

    Args:
        output_folder: Directory where the archive and TSV are written.
        url: Eurostat download URL.
        timeout: HTTP request timeout in seconds.
        retries: Maximum HTTP retry attempts.
        retry_secs: Delay in seconds between retries.

    Returns:
        Tuple of (gz_output_path, tsv_output_path).
    """
    resolved_dir = _resolve_output_dir(output_folder)
    safe_url = redaction.redact_url(url)
    log_util.log_struct(
        'INFO',
        'Starting Eurostat education enrollment download',
        {
            'url': safe_url,
            'method': 'GET',
            'output_folder': resolved_dir,
            'timeout': timeout,
            'retries': retries,
        },
    )

    try:
        content = download_util.request_url(
            url=url,
            method='GET',
            output='bytes',
            timeout=timeout,
            retries=retries,
            retry_secs=retry_secs,
        )
        if content is None:
            raise RuntimeError(
                f'Failed to download {_GZ_FILENAME} from GET {safe_url}: '
                'request returned None.')
        tsv_bytes, row_count = validate_and_extract_gzip_tsv(content, url)
    except Exception as exc:
        log_util.log_struct(
            'ERROR',
            'Eurostat education enrollment download failed',
            {
                'url': safe_url,
                'method': 'GET',
                'status': 'failed',
                'error': redaction.redact_text(str(exc)),
            },
        )
        raise

    gz_path = os.path.join(resolved_dir, _GZ_FILENAME)
    tsv_path = os.path.join(resolved_dir, _TSV_FILENAME)
    _atomic_write_files([(gz_path, bytes(content)), (tsv_path, tsv_bytes)])

    log_util.log_struct(
        'INFO',
        'Completed Eurostat education enrollment download',
        {
            'url': safe_url,
            'method': 'GET',
            'status': 'success',
            'gz_path': gz_path,
            'tsv_path': tsv_path,
            'gz_bytes': len(content),
            'tsv_bytes': len(tsv_bytes),
            'data_rows': row_count,
        },
    )
    return gz_path, tsv_path


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=False)
    download_data(
        output_folder=FLAGS.output_folder,
        url=FLAGS.url,
        timeout=FLAGS.timeout,
        retries=FLAGS.retries,
        retry_secs=FLAGS.retry_secs,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
