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
"""Downloader for Randolph Glacier Inventory (RGI v6.0) attributes.

Downloads the unmodified RGI v6.0 attribute ZIP archive from the official OGGM
mirror (with an optional GCS fallback via util/file_util.py), validates archive
integrity and Zip-Slip safety, extracts all 19 unmodified regional CSV tables
into --output_dir, and writes NUL-sanitized copies into --cleaned_dir so
stat_var_processor.py can run directly.

Raw RGI v6.0 regional CSVs contain embedded NUL bytes (0x00) in selected fields,
which cause Python's csv.reader inside stat_var_processor.py to fail with
`_csv.Error: line contains NUL`. Preserving the unmodified ZIP and raw CSVs
under --output_dir while writing sanitized copies (b'\\x00' -> b'-9', matching
the legacy RGI convention) under --cleaned_dir keeps raw source artifacts
intact. All domain filtering (Area >= 50 sq km), date extraction, and StatVar
mapping remain in stat_var_processor.py.

Why custom requests.Session instead of util/download_util.py or
util/download_util_script.py:
  - util/download_util.py lacks streaming ZIP downloads, HTML soft-404
    rejection, Zip-Slip path validation, atomic file replacement, and HTTP
    status/byte logging, and installs a global requests_cache.
  - util/download_util_script.py calls absl.logging.fatal(), skips re-downloads
    when Last-Modified is missing, lacks Zip-Slip and HTML soft-404 checks, and
    mutates/extracts in-place without atomic replacement.
"""

import csv
import glob
import io
import os
import re
import shutil
import sys
import tempfile
from urllib import parse as urllib_parse
import zipfile

_CODEDIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(1, os.path.join(_CODEDIR, '../../../util/'))

from absl import app
from absl import flags
from absl import logging
import file_util
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_FLAGS = flags.FLAGS

DEFAULT_RGI_URL = (
    'https://cluster.klima.uni-bremen.de/~oggm/rgi/www.glims.org/RGI/'
    'rgi60_files/00_rgi60_attribs.zip')
ARCHIVE_FILENAME = '00_rgi60_attribs.zip'
EXPECTED_REGION_CSV_COUNT = 19
REGIONAL_CSV_RE = re.compile(r'^\d{2}_rgi60_.*\.csv$')
ZIP_MAGIC_BYTES = b'PK\x03\x04'
HTML_SOFT_404_PREFIXES = (b'<!doctype html', b'<html', b'<?xml')
REQUIRED_COLUMNS = frozenset({'rgiid', 'enddate', 'area'})
INPUT_ENCODING = 'ISO-8859-1'
NUL_REPLACEMENT = b'-9'


def _redact_url(url: str) -> str:
    """Strips userinfo, query parameters, and fragments from a URL for logging."""
    parts = urllib_parse.urlsplit(url)
    hostname = parts.hostname or ''
    if ':' in hostname and not hostname.startswith('['):
        hostname = f'[{hostname}]'
    netloc = f'{hostname}:{parts.port}' if parts.port is not None else hostname
    if not netloc:
        netloc = parts.netloc.rsplit('@', 1)[-1]
    query = 'REDACTED' if parts.query else ''
    return urllib_parse.urlunsplit(
        (parts.scheme, netloc, parts.path, query, ''))


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'url',
        DEFAULT_RGI_URL,
        'HTTPS URL for the RGI v6.0 attributes ZIP archive.',
        allow_override=True,
    )
    flags.DEFINE_string(
        'gcs_fallback_url',
        '',
        'Optional GCS URI (gs://...) fallback archive if HTTP download fails.',
        allow_override=True,
    )
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_CODEDIR, 'input_files', 'raw'),
        'Directory to store the unmodified ZIP archive and raw regional CSVs.',
        allow_override=True,
    )
    flags.DEFINE_string(
        'cleaned_dir',
        os.path.join(_CODEDIR, 'input_files', 'cleaned'),
        'Directory to write NUL-sanitized *_rgi60_*.csv files for SVP '
        '(empty to skip).',
        allow_override=True,
    )
    flags.DEFINE_integer(
        'timeout_secs',
        120,
        'HTTP request timeout in seconds.',
        allow_override=True,
    )
    flags.DEFINE_integer(
        'max_retries',
        4,
        'Maximum retries for transient HTTP errors (408, 429, 5xx).',
        allow_override=True,
    )


def create_http_session(max_retries: int = 4) -> requests.Session:
    """Creates an HTTP session with exponential backoff for transient errors."""
    session = requests.Session()
    retries = Retry(
        total=max_retries,
        connect=max_retries,
        read=max_retries,
        status=max_retries,
        backoff_factor=1.0,
        status_forcelist=[408, 429, 500, 502, 503, 504],
        allowed_methods=frozenset(['GET', 'HEAD']),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retries)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    session.headers.update({
        'User-Agent': 'DataCommons-Import/1.0 (RandolphGlacierInventory_Area)',
        'Accept': 'application/zip, application/octet-stream, */*',
    })
    return session


def _validate_zip_file(zip_path: str, source_label: str) -> None:
    """Validates that zip_path is a non-HTML, non-corrupt ZIP archive."""
    if not os.path.exists(zip_path) or os.path.getsize(zip_path) == 0:
        raise RuntimeError(
            f'Downloaded archive from {source_label} is empty: {zip_path}')

    with open(zip_path, 'rb') as fp:
        head = fp.read(256)
    head_stripped = head.lstrip().lower()
    if any(
            head_stripped.startswith(prefix)
            for prefix in HTML_SOFT_404_PREFIXES):
        raise RuntimeError(
            f'Soft-404 HTML/XML response received from {source_label} instead '
            f'of ZIP archive (first bytes: {head[:80]!r}).')
    if not head.startswith(ZIP_MAGIC_BYTES) or not zipfile.is_zipfile(zip_path):
        raise RuntimeError(
            f'File downloaded from {source_label} is not a valid ZIP archive: '
            f'{zip_path}')

    with zipfile.ZipFile(zip_path, 'r') as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise RuntimeError(
                f'Corrupt ZIP archive from {source_label}; bad CRC in member '
                f'{bad_member!r}.')


def download_zip_http(
    url: str,
    dest_path: str,
    timeout_secs: int = 120,
    max_retries: int = 4,
    session: requests.Session | None = None,
) -> int:
    """Downloads a ZIP archive over HTTP with validation and atomic write."""
    os.makedirs(os.path.dirname(dest_path) or '.', exist_ok=True)
    own_session = session is None
    if session is None:
        session = create_http_session(max_retries=max_retries)

    safe_url = _redact_url(url)
    tmp_path = f'{dest_path}.tmp'
    try:
        logging.info('GET %s (timeout=%ds, max_retries=%d)', safe_url,
                     timeout_secs, max_retries)
        with session.get(url, stream=True, timeout=timeout_secs) as resp:
            content_type = resp.headers.get('Content-Type', '')
            logging.info(
                'HTTP GET %s -> status=%d content_type=%r',
                safe_url,
                resp.status_code,
                content_type,
            )
            resp.raise_for_status()
            if 'text/html' in content_type.lower():
                raise RuntimeError(
                    f'Soft-404 text/html response from {safe_url} '
                    f'(status={resp.status_code}, '
                    f'content_type={content_type!r})')

            bytes_written = 0
            with open(tmp_path, 'wb') as out_f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        out_f.write(chunk)
                        bytes_written += len(chunk)

        _validate_zip_file(tmp_path, safe_url)
        os.replace(tmp_path, dest_path)
        logging.info(
            'Successfully downloaded %d bytes from %s to %s',
            bytes_written,
            safe_url,
            dest_path,
        )
        return bytes_written
    except BaseException as exc:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        if isinstance(exc, Exception):
            logging.error('HTTP GET %s failed: %s', safe_url, exc)
        raise
    finally:
        if own_session:
            session.close()


def download_zip_with_fallback(
    url: str,
    dest_path: str,
    gcs_fallback_url: str = '',
    timeout_secs: int = 120,
    max_retries: int = 4,
    session: requests.Session | None = None,
) -> int:
    """Downloads RGI ZIP from HTTP, falling back to GCS if configured."""
    safe_url = _redact_url(url)
    try:
        return download_zip_http(
            url=url,
            dest_path=dest_path,
            timeout_secs=timeout_secs,
            max_retries=max_retries,
            session=session,
        )
    except Exception as http_exc:
        if not gcs_fallback_url:
            raise
        logging.warning(
            'HTTP download from %s failed (%s); falling back to GCS %s',
            safe_url,
            http_exc,
            gcs_fallback_url,
        )
        os.makedirs(os.path.dirname(dest_path) or '.', exist_ok=True)
        tmp_path = f'{dest_path}.tmp'
        try:
            file_util.file_copy(gcs_fallback_url, tmp_path)
            _validate_zip_file(tmp_path, gcs_fallback_url)
            bytes_written = os.path.getsize(tmp_path)
            os.replace(tmp_path, dest_path)
            logging.info(
                'Successfully copied %d bytes from GCS fallback %s to %s',
                bytes_written,
                gcs_fallback_url,
                dest_path,
            )
            return bytes_written
        except BaseException as gcs_exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            if isinstance(gcs_exc, Exception):
                raise RuntimeError(
                    f'Both primary HTTP ({safe_url}) and GCS fallback '
                    f'({gcs_fallback_url}) downloads failed.') from gcs_exc
            raise


def _list_regional_csvs(directory: str) -> list[str]:
    """Returns sorted *_rgi60_*.csv paths inside directory (glob-safe)."""
    return sorted(
        glob.glob(os.path.join(glob.escape(directory), '*_rgi60_*.csv')))


def extract_raw_csvs(
    zip_path: str,
    output_dir: str,
    min_expected_csvs: int = EXPECTED_REGION_CSV_COUNT,
) -> list[str]:
    """Safely extracts unmodified regional *_rgi60_*.csv files from zip_path.

    Guards against Zip-Slip path traversal via os.path.realpath +
    os.path.commonpath, rejects duplicate CSV basenames, clears stale
    *_rgi60_*.csv files from output_dir, and atomically publishes extracted
    files.
    """
    os.makedirs(output_dir, exist_ok=True)
    real_output_dir = os.path.realpath(output_dir)

    with tempfile.TemporaryDirectory(dir=output_dir) as tmp_stage_dir:
        real_stage_dir = os.path.realpath(tmp_stage_dir)
        staged_files: list[tuple[str, str]] = []
        seen_basenames: set[str] = set()

        with zipfile.ZipFile(zip_path, 'r') as zf:
            for info in sorted(zf.infolist(), key=lambda m: m.filename):
                if info.is_dir():
                    continue
                member_name = info.filename
                normalized = member_name.replace('\\', '/')
                if (os.path.isabs(member_name) or normalized.startswith('/') or
                        '..' in normalized.split('/')):
                    raise ValueError(
                        'Unsafe ZIP member path detected (Zip-Slip): '
                        f'{member_name!r}')

                candidate_path = os.path.realpath(
                    os.path.join(real_stage_dir, normalized))
                if os.path.commonpath([real_stage_dir,
                                       candidate_path]) != real_stage_dir:
                    raise ValueError('ZIP member escapes extraction directory: '
                                     f'{member_name!r}')

                basename = normalized.rsplit('/', 1)[-1]
                if not REGIONAL_CSV_RE.match(basename):
                    continue
                if basename in seen_basenames:
                    raise RuntimeError(
                        f'Duplicate regional CSV basename in ZIP: {basename!r}')
                seen_basenames.add(basename)

                dest_stage = os.path.realpath(
                    os.path.join(real_stage_dir, basename))
                if os.path.commonpath([real_stage_dir,
                                       dest_stage]) != real_stage_dir:
                    raise ValueError(f'Unsafe extracted filename: {basename!r}')

                with zf.open(info, 'r') as src_f, open(dest_stage,
                                                       'wb') as dst_f:
                    shutil.copyfileobj(src_f, dst_f)

                if os.path.getsize(dest_stage) == 0:
                    raise RuntimeError(
                        f'Extracted regional CSV is empty: {basename}')

                final_dest = os.path.realpath(
                    os.path.join(real_output_dir, basename))
                if os.path.commonpath([real_output_dir,
                                       final_dest]) != real_output_dir:
                    raise ValueError(
                        f'Unsafe target path for {basename!r}: {final_dest!r}')
                staged_files.append((dest_stage, final_dest))

        if len(staged_files) < min_expected_csvs:
            raise RuntimeError(
                f'Expected at least {min_expected_csvs} regional RGI v6.0 CSV '
                f'files in {zip_path}, found {len(staged_files)}.')

        # Remove stale regional CSVs before atomically moving new ones in.
        for stale_csv in _list_regional_csvs(real_output_dir):
            os.remove(stale_csv)

        extracted_paths: list[str] = []
        for src_stage, final_dest in staged_files:
            os.replace(src_stage, final_dest)
            extracted_paths.append(final_dest)

    extracted_paths.sort()
    logging.info(
        'Extracted %d unmodified regional RGI v6.0 CSV files into %s',
        len(extracted_paths),
        output_dir,
    )
    return extracted_paths


def sanitize_csv_bytes(raw_bytes: bytes, filename: str) -> tuple[bytes, int]:
    """Replaces NUL bytes with b'-9' and validates required CSV headers.

    NUL-byte replacement runs strictly BEFORE csv.reader parsing so embedded
    NUL bytes on the header line cannot raise csv.Error.
    """
    nul_count = raw_bytes.count(b'\x00')
    cleaned_bytes = raw_bytes.replace(b'\x00', NUL_REPLACEMENT)

    decoded_text = cleaned_bytes.decode(INPUT_ENCODING)
    reader = csv.reader(io.StringIO(decoded_text, newline=''))
    header = next(reader, None)
    if not header:
        raise ValueError(f'Empty CSV file (missing header row): {filename}')

    normalized_headers = {col.strip().lower() for col in header}
    missing = sorted(REQUIRED_COLUMNS - normalized_headers)
    if missing:
        raise ValueError(
            f'CSV file {filename} is missing required columns {missing}; '
            f'found headers: {header}')

    return cleaned_bytes, nul_count


def sanitize_rgi_csvs(input_dir: str, output_dir: str) -> list[str]:
    """Sanitizes all *_rgi60_*.csv files from input_dir into output_dir."""
    resolved_input_dir = os.path.realpath(input_dir)
    resolved_output_dir = os.path.realpath(output_dir)

    if resolved_input_dir == resolved_output_dir:
        raise ValueError(
            'input_dir and output_dir must be distinct directories '
            f'(both resolved to {resolved_input_dir!r}).')

    input_files = _list_regional_csvs(resolved_input_dir)
    if not input_files:
        raise FileNotFoundError(
            f'No *_rgi60_*.csv files found in {resolved_input_dir}.')

    os.makedirs(resolved_output_dir, exist_ok=True)
    cleaned_paths: list[str] = []
    total_nul_replaced = 0

    # Stage all validated outputs before clearing stale files so partial
    # failures never leave output_dir half-populated.
    with tempfile.TemporaryDirectory(dir=resolved_output_dir) as tmp_stage_dir:
        staged_files: list[tuple[str, str]] = []
        for src_path in input_files:
            basename = os.path.basename(src_path)
            with open(src_path, 'rb') as fp:
                raw_bytes = fp.read()

            cleaned_bytes, nul_count = sanitize_csv_bytes(raw_bytes, basename)
            total_nul_replaced += nul_count

            stage_path = os.path.join(tmp_stage_dir, basename)
            with open(stage_path, 'wb') as out_f:
                out_f.write(cleaned_bytes)
            staged_files.append(
                (stage_path, os.path.join(resolved_output_dir, basename)))

            if nul_count:
                logging.info('Sanitized %s: replaced %d NUL bytes with -9',
                             basename, nul_count)

        for stale_csv in _list_regional_csvs(resolved_output_dir):
            os.remove(stale_csv)

        for stage_path, dst_path in staged_files:
            os.replace(stage_path, dst_path)
            cleaned_paths.append(dst_path)

    logging.info(
        'Sanitized %d RGI v6.0 CSV files into %s (%d total NUL bytes '
        'replaced).',
        len(cleaned_paths),
        resolved_output_dir,
        total_nul_replaced,
    )
    return cleaned_paths


def download_rgi_attributes(
    output_dir: str,
    cleaned_dir: str | None = None,
    url: str = DEFAULT_RGI_URL,
    gcs_fallback_url: str = '',
    timeout_secs: int = 120,
    max_retries: int = 4,
    min_expected_csvs: int = EXPECTED_REGION_CSV_COUNT,
    session: requests.Session | None = None,
) -> tuple[list[str], list[str]]:
    """Downloads RGI v6.0 ZIP, extracts raw CSVs, and optionally sanitizes them.

    Extracts into a staging directory and runs header validation / NUL-byte
    sanitization before publishing raw files and the archive into output_dir,
    so sanitization failures never overwrite previously valid raw outputs.

    Returns:
        Tuple of (raw_csv_paths, cleaned_csv_paths). When cleaned_dir is
        omitted/empty, cleaned_csv_paths is empty.
    """
    resolved_output_dir = os.path.realpath(output_dir)
    resolved_cleaned_dir = os.path.realpath(cleaned_dir) if cleaned_dir else ''
    if resolved_cleaned_dir and resolved_output_dir == resolved_cleaned_dir:
        raise ValueError(
            'output_dir and cleaned_dir must be distinct directories '
            f'(both resolved to {resolved_output_dir!r}).')

    os.makedirs(resolved_output_dir, exist_ok=True)
    zip_path = os.path.join(resolved_output_dir, ARCHIVE_FILENAME)
    staging_zip_path = f'{zip_path}.staging'
    cleaned: list[str] = []
    try:
        download_zip_with_fallback(
            url=url,
            dest_path=staging_zip_path,
            gcs_fallback_url=gcs_fallback_url,
            timeout_secs=timeout_secs,
            max_retries=max_retries,
            session=session,
        )
        with tempfile.TemporaryDirectory(dir=resolved_output_dir) as tmp_dir:
            staged_raw = extract_raw_csvs(
                zip_path=staging_zip_path,
                output_dir=tmp_dir,
                min_expected_csvs=min_expected_csvs,
            )
            if resolved_cleaned_dir:
                cleaned = sanitize_rgi_csvs(
                    input_dir=tmp_dir,
                    output_dir=resolved_cleaned_dir,
                )
                if len(cleaned) != len(staged_raw):
                    raise RuntimeError(
                        f'Sanitized CSV count ({len(cleaned)}) does not match '
                        f'extracted CSV count ({len(staged_raw)}).')

            for stale_csv in _list_regional_csvs(resolved_output_dir):
                os.remove(stale_csv)

            extracted: list[str] = []
            for src_path in staged_raw:
                basename = os.path.basename(src_path)
                dst_path = os.path.join(resolved_output_dir, basename)
                os.replace(src_path, dst_path)
                extracted.append(dst_path)

        os.replace(staging_zip_path, zip_path)
        return extracted, cleaned
    except BaseException:
        if os.path.exists(staging_zip_path):
            os.remove(staging_zip_path)
        raise


def main(_) -> None:
    logging.set_verbosity(logging.INFO)
    download_rgi_attributes(
        output_dir=_FLAGS.output_dir,
        cleaned_dir=_FLAGS.cleaned_dir,
        url=_FLAGS.url,
        gcs_fallback_url=_FLAGS.gcs_fallback_url,
        timeout_secs=_FLAGS.timeout_secs,
        max_retries=_FLAGS.max_retries,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
