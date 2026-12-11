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
"""Downloads and preprocesses South Africa municipal budget CSVs.

Fetches the dsfsi/data-commons-data repository archive from GitHub in a single
HTTP GET request (avoiding unauthenticated GitHub REST API rate limits),
preserves verbatim source CSVs under --raw_dir, and writes preprocessed CSVs
ready for stat_var_processor.py under --output_dir.

Preprocessing rules (applied structurally, independent of calendar year):
  1. Skip non-CSV files (such as stray Excel workbooks like 2019.xlsx) and
     validate that each CSV filename stem is an ASCII 4-digit calendar year.
  2. Append (or normalize) a ``Year`` column populated from the CSV filename.
  3. Detect the mSCOA exchange/non-exchange revenue layout structurally (by
     section header or exchange/non-exchange row markers, never by year >= 2023)
     and prefix revenue row keys with ``exchangerevenue_`` before
     ``PropertyRates`` and ``nonexchangerevenue_`` from ``PropertyRates``
     onward.
  4. In classic-layout CSVs, disambiguate operating ``TransfersAndSubsidies``
     rows as ``revenuebysource_TransfersAndSubsidies`` vs.
     ``expenditurebytype_TransfersAndSubsidies``.
  5. Drop non-data section banners (verifying ``r'000`` scale markers on
     ``rthousand`` and rejecting non-zero values or non-empty column 2 on
     section banners), move misplaced column-0 ``totalexpenditure`` data rows
     into column 1 as ``totalexpenditure`` (preserving the 16 live production
     Tshwane 2023 ``Count_EconomicActivity*`` StatVars), and tag Buffalo City
     2018 ``LicencesAndPermits`` as ``legacy_buffalo2018_LicenceAndPermit``
     (preserving its 11 live production singular ``LicenceAndPermit`` StatVars).
"""

import csv
import hashlib
import io
import os
import posixpath
import re
import sys
import tempfile
from urllib import parse
import zipfile
import zlib

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_UTIL_DIR = os.path.abspath(os.path.join(_MODULE_DIR, '../../util'))
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

from absl import app
from absl import flags
from absl import logging
import download_util

_FLAGS = flags.FLAGS

DEFAULT_ARCHIVE_URL = (
    'https://github.com/dsfsi/data-commons-data/archive/refs/heads/master.zip')
DEFAULT_CSV_SUBPATH = 'data/budget data/csv'

# ASCII-only 4-digit year; \Z rejects trailing newlines unlike $.
_YEAR_PATTERN = re.compile(r'^[0-9]{4}\Z')
_EXPECTED_SCALE_MARKERS = frozenset({"r'000", 'r000'})

# Row keys under ``revenuebysource`` that uniquely identify the mSCOA
# exchange/non-exchange revenue layout (present in 5 metros in 2023 while
# Johannesburg 2023 retains the classic layout).
_EXCHANGE_LAYOUT_MARKERS = frozenset({
    'discontinuedoperations',
    'exchangeinterest',
    'exchangelicencesandpermits',
    'fuellevy',
    'interestearnedfromcurrentandnoncurrentassets',
    'nonexchangeinterest',
    'nonexchangelicencesorpermits',
    'operationalrevenue',
    'othergains',
    'rentalfromfixedassets',
    'rentonland',
    'saleofgoodsandrenderingofservices',
    'surchargesandtaxes',
})

# Row keys that only belong in the non-exchange revenue block (at or after
# ``PropertyRates``); encountering one before ``PropertyRates`` indicates a
# missing or renamed ``PropertyRates`` boundary.
_NON_EXCHANGE_ONLY_MARKERS = frozenset({
    'fuellevy',
    'nonexchangeinterest',
    'nonexchangelicencesorpermits',
    'surchargesandtaxes',
})


def _define_flags() -> None:
    """Defines command-line flags for the download script."""
    flags.DEFINE_string(
        'archive_url',
        DEFAULT_ARCHIVE_URL,
        'GitHub ZIP archive URL for dsfsi/data-commons-data.',
    )
    flags.DEFINE_string(
        'csv_subpath',
        DEFAULT_CSV_SUBPATH,
        'Repository-relative path containing <City>/<Year>.csv files.',
    )
    flags.DEFINE_string(
        'raw_dir',
        os.path.join(_MODULE_DIR, 'raw_files'),
        'Directory to store verbatim downloaded source CSVs.',
    )
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_MODULE_DIR, 'input_files'),
        'Directory to store preprocessed CSVs for stat_var_processor.',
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


def _redact_url_for_logging(url: str) -> tuple[str, dict[str, str]]:
    """Returns a URL stripped of userinfo/query/fragment plus redacted params."""
    parsed = parse.urlsplit(url)
    host = parsed.hostname or ''
    if ':' in host:
        host = f'[{host}]'
    netloc = f'{host}:{parsed.port}' if parsed.port else host
    base_url = parse.urlunsplit((parsed.scheme, netloc, parsed.path, '', ''))
    redacted_params = {
        key: '<redacted>'
        for key, _ in parse.parse_qsl(parsed.query, keep_blank_values=True)
    }
    return base_url, redacted_params


def _ensure_contained_path(base_dir: str, *parts: str) -> str:
    """Joins path parts under base_dir and verifies no path traversal escapes."""
    base_abs = os.path.abspath(base_dir)
    target_abs = os.path.abspath(os.path.join(base_abs, *parts))
    if os.path.commonpath([base_abs, target_abs]) != base_abs or (target_abs
                                                                  == base_abs):
        raise ValueError(
            f'Refusing path outside target directory {base_abs!r}: {parts!r}')
    return target_abs


def _atomic_write_bytes(file_path: str, content: bytes) -> None:
    """Writes raw bytes atomically via a temporary file in the target dir."""
    target_dir = os.path.dirname(os.path.abspath(file_path))
    os.makedirs(target_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix='.tmp_')
    try:
        with os.fdopen(fd, 'wb') as fp:
            fp.write(content)
        os.replace(tmp_path, file_path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _atomic_write_csv(file_path: str, rows: list[list[str]]) -> None:
    """Writes CSV rows atomically via a temporary file in the target dir."""
    target_dir = os.path.dirname(os.path.abspath(file_path))
    os.makedirs(target_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix='.tmp_')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as fp:
            writer = csv.writer(fp)
            writer.writerows(rows)
        os.replace(tmp_path, file_path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _prune_stale_csvs(root_dir: str, expected_paths: set[str]) -> int:
    """Removes stale CSV files under root_dir not in expected_paths."""
    if not os.path.isdir(root_dir):
        return 0
    root_abs = os.path.abspath(root_dir)
    expected_abs = {os.path.abspath(p) for p in expected_paths}
    removed = 0
    for dirpath, _, filenames in os.walk(root_abs, topdown=False):
        for name in filenames:
            if not name.lower().endswith('.csv'):
                continue
            full_path = os.path.abspath(os.path.join(dirpath, name))
            if full_path not in expected_abs:
                os.remove(full_path)
                removed += 1
        if os.path.abspath(dirpath) != root_abs and not os.listdir(dirpath):
            os.rmdir(dirpath)
    return removed


def download_archive_bytes(
    url: str,
    timeout: int = 60,
    retries: int = 3,
    retry_secs: int = 5,
) -> bytes:
    """Downloads a ZIP archive via util/download_util and verifies ZIP format.

    Note: ``util/download_util.request_url`` validates HTTP 2xx status
    internally (returning ``None`` on non-2xx failure) and logs the raw
    ``requests.Response`` object at DEBUG level rather than returning the
    numeric status code.

    Args:
      url: Archive URL to download via HTTP GET.
      timeout: Request timeout in seconds.
      retries: Maximum retry attempts.
      retry_secs: Delay in seconds between retries.

    Returns:
      Raw ZIP archive bytes.

    Raises:
      RuntimeError: If the download fails or returns non-ZIP content (e.g.
        an HTML error/soft-404 page).
    """
    safe_url, safe_params = _redact_url_for_logging(url)
    logging.info(
        'HTTP request: method=GET url=%s query_params=%s request_body=None '
        'timeout=%ds retries=%d',
        safe_url,
        safe_params,
        timeout,
        retries,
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
    if not isinstance(content, (bytes, bytearray)) or not content:
        raise RuntimeError(
            f'Failed to download ZIP archive: method=GET url={safe_url} '
            f'query_params={safe_params} status=non-2xx_or_empty')

    raw_bytes = bytes(content)
    if not zipfile.is_zipfile(io.BytesIO(raw_bytes)):
        snippet = raw_bytes[:200].decode('utf-8', errors='replace').strip()
        raise RuntimeError(
            f'Downloaded content from {safe_url} is not a valid ZIP archive '
            f'(bytes={len(raw_bytes)}, prefix={snippet!r})')

    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    logging.info(
        'HTTP response: method=GET url=%s query_params=%s status=2xx_OK '
        'bytes=%d sha256=%s',
        safe_url,
        safe_params,
        len(raw_bytes),
        sha256_hex,
    )
    return raw_bytes


def is_exchange_revenue_layout(rows: list[list[str]]) -> bool:
    """Detects structurally whether a CSV uses the exchange/non-exchange layout.

    The mSCOA exchange/non-exchange layout splits ``revenuebysource`` into
    exchange revenue rows (before ``PropertyRates``) followed by non-exchange
    revenue rows (from ``PropertyRates`` onward), and uses ``expenditure``
    rather than ``expenditurebytype``. Detection is strictly structural so
    mixed-layout years (e.g. Johannesburg 2023) and future years are handled
    accurately.
    """
    current_section = ''
    revenue_row_index = 0
    for row in rows[1:]:
        col0 = row[0].strip().lower() if len(row) > 0 else ''
        col1 = row[1].strip().lower() if len(row) > 1 else ''
        if col0:
            if col0 == 'expenditure':
                return True
            if col0 != 'rthousand':
                current_section = col0
                if col0 == 'revenuebysource':
                    revenue_row_index = 0
            continue
        if col1 and current_section == 'revenuebysource':
            if col1 in _EXCHANGE_LAYOUT_MARKERS:
                return True
            if col1 == 'propertyrates' and revenue_row_index > 0:
                return True
            revenue_row_index += 1
    return False


def _validate_rthousand_banner(
    data_cells: list[str],
    line_num: int,
    label: str,
) -> None:
    """Verifies non-empty scale markers on the rthousand banner match r'000."""
    unexpected = [
        cell for cell in data_cells
        if cell and cell.lower().replace(' ', '') not in _EXPECTED_SCALE_MARKERS
    ]
    if unexpected:
        raise ValueError(
            f'Unexpected scale marker(s) on rthousand row {line_num} in '
            f'{label}: {unexpected!r} (expected r\'000)')


def transform_csv_rows(
    rows: list[list[str]],
    year: str,
    source_label: str = '',
) -> list[list[str]]:
    """Transforms raw municipal budget CSV rows for stat_var_processor.

    Args:
      rows: Parsed rows from a single municipal budget CSV.
      year: ASCII 4-digit calendar year string derived from the filename.
      source_label: Context label (e.g. ``Cape Town/2023.csv``) for errors.

    Returns:
      Transformed rows with ``Year`` column appended/normalized and unambiguous
      row keys.

    Raises:
      ValueError: If the CSV is empty, missing expected columns, has an invalid
        year, contains unexpected section headers/scale markers, or is missing
        the ``PropertyRates`` boundary in an exchange-layout revenue section.
    """
    label = source_label or '<memory>'
    if not _YEAR_PATTERN.match(year):
        raise ValueError(f'Invalid 4-digit year {year!r} for {label}')
    if not rows:
        raise ValueError(f'Empty CSV file: {label}')

    header = [cell.strip() for cell in rows[0]]
    has_year_col = bool(header) and header[-1].lower() == 'year'
    min_cols = 4 if has_year_col else 3
    if len(header) < min_cols:
        raise ValueError(
            f'Expected at least {min_cols} columns in {label}, got '
            f'{len(header)}: {header!r}')
    if not header[1]:
        raise ValueError(f'Missing metro name in column 2 header of {label}')

    expected_width = len(header)
    data_end = expected_width - 1 if has_year_col else expected_width
    out_header = list(header) if has_year_col else header + ['Year']
    out_header[-1] = 'Year'
    exchange_layout = is_exchange_revenue_layout(rows)

    out_rows: list[list[str]] = [out_header]
    current_section = ''
    saw_revenue_rows = False
    seen_property_rates = False

    def _check_exchange_boundary_closed() -> None:
        if (exchange_layout and current_section == 'revenuebysource' and
                saw_revenue_rows and not seen_property_rates):
            raise ValueError(
                f'Exchange-layout revenue section in {label} ended without '
                f'finding PropertyRates boundary')

    for line_num, raw_row in enumerate(rows[1:], start=2):
        # Skip completely blank lines.
        if not any(cell.strip() for cell in raw_row):
            continue

        row = [cell.strip() for cell in raw_row]
        if len(row) < expected_width:
            row.extend([''] * (expected_width - len(row)))
        elif len(row) > expected_width:
            raise ValueError(
                f'Row {line_num} in {label} has {len(row)} columns, exceeding '
                f'header width {expected_width}')

        col0 = row[0]
        col1 = row[1]
        col0_lower = col0.lower()
        col1_lower = col1.lower()
        data_cells = row[2:data_end]

        if col0:
            if col0_lower == 'rthousand':
                _validate_rthousand_banner(data_cells, line_num, label)
                continue
            elif col0_lower == 'revenuebysource':
                if col1:
                    raise ValueError(
                        f'Unexpected row key {col1!r} on revenuebysource '
                        f'banner at line {line_num} in {label}')
                non_zero = [c for c in data_cells if c and c != '0']
                if non_zero:
                    raise ValueError(
                        f'Unexpected non-zero values on revenuebysource banner '
                        f'at line {line_num} in {label}: {non_zero!r}')
                current_section = 'revenuebysource'
                saw_revenue_rows = False
                seen_property_rates = False
                continue
            elif col0_lower in ('expenditurebytype', 'expenditure'):
                if col1:
                    raise ValueError(
                        f'Unexpected row key {col1!r} on {col0!r} banner at '
                        f'line {line_num} in {label}')
                # Four upstream CSVs fill stray '0' placeholders across the
                # expenditurebytype banner; reject any non-zero values so real
                # data is never dropped silently.
                non_zero = [c for c in data_cells if c and c != '0']
                if non_zero:
                    raise ValueError(
                        f'Unexpected non-zero values on {col0!r} banner at '
                        f'line {line_num} in {label}: {non_zero!r}')
                _check_exchange_boundary_closed()
                current_section = 'expenditurebytype'
                continue
            elif col0_lower == 'totalexpenditure':
                # Tshwane 2023 places Total Expenditure data in col0 with an
                # empty col1; move it into col1 as 'totalexpenditure' (matching
                # its PVMap entry with measuredProperty: count) to retain all 16
                # live production Count_EconomicActivity* StatVars for backward
                # compatibility, while staying in the expenditure section so
                # subsequent capital transfer rows retain their context.
                _check_exchange_boundary_closed()
                has_values = any(cell != '' for cell in data_cells)
                current_section = 'expenditurebytype'
                if has_values:
                    row[0] = ''
                    row[1] = col1 or 'totalexpenditure'
                else:
                    continue
            else:
                raise ValueError(
                    f'Unrecognized section/column-1 label {col0!r} at line '
                    f'{line_num} in {label}')
        elif col1:
            row_year = (row[-1] or year) if has_year_col else year
            if current_section == 'revenuebysource':
                saw_revenue_rows = True
                if exchange_layout:
                    if col1_lower == 'propertyrates':
                        seen_property_rates = True
                    elif (not seen_property_rates and
                          col1_lower in _NON_EXCHANGE_ONLY_MARKERS):
                        raise ValueError(
                            f'Non-exchange row {col1!r} appeared before '
                            f'PropertyRates at line {line_num} in {label}')
                    prefix = ('nonexchangerevenue_'
                              if seen_property_rates else 'exchangerevenue_')
                    row[1] = f'{prefix}{col1}'
                elif col1_lower == 'transfersandsubsidies':
                    row[1] = 'revenuebysource_TransfersAndSubsidies'
                elif (col1_lower == 'licencesandpermits' and
                      header[1].lower() == 'buffalo' and row_year == '2018'):
                    # Retain Buffalo City 2018's legacy singular
                    # LicenceAndPermit StatVars (11 live prod DCIDs) for
                    # backward compatibility; all other years/metros use plural
                    # LicencesAndPermit.
                    row[1] = 'legacy_buffalo2018_LicenceAndPermit'
            elif current_section == 'expenditurebytype':
                if col1_lower == 'transfersandsubsidies':
                    row[1] = 'expenditurebytype_TransfersAndSubsidies'

        if has_year_col:
            cell_year = row[-1] or year
            if not _YEAR_PATTERN.match(cell_year):
                raise ValueError(
                    f'Invalid year value {cell_year!r} at line {line_num} in '
                    f'{label}')
            row[-1] = cell_year
        else:
            row.append(year)
        out_rows.append(row)

    _check_exchange_boundary_closed()
    return out_rows


def _validate_city_name(city_name: str, rel_path: str) -> None:
    """Rejects unsafe or hidden directory names extracted from ZIP archives."""
    if (not city_name or city_name in ('.', '..') or
            city_name.startswith('.') or '\\' in city_name or
            any(ord(ch) < 32 for ch in city_name)):
        raise ValueError(
            f'Unsafe or hidden city directory name {city_name!r} in archive '
            f'member {rel_path!r}')


def extract_budget_csvs(
    archive_bytes: bytes,
    csv_subpath: str = DEFAULT_CSV_SUBPATH,
) -> list[tuple[str, str, bytes]]:
    """Extracts ``(city, year, raw_bytes)`` tuples for all CSVs in the archive.

    Anchors matching to ``<archive_root>/<csv_subpath>/<city>/<year>.csv``,
    skips directory entries and non-CSV files (such as stray ``.xlsx`` files)
    with explicit INFO logs, and rejects duplicate ``(city, year)`` entries.

    Raises:
      ValueError: If a path component is unsafe, a CSV filename stem is not an
        ASCII 4-digit year, duplicate ``(city, year)`` entries exist, a ZIP
        entry fails decompression, or no CSVs are found under ``csv_subpath``.
    """
    normalized_subpath = posixpath.normpath(csv_subpath.strip('/'))
    subpath_parts = normalized_subpath.split('/')
    expected_prefix_len = 1 + len(subpath_parts)
    results: list[tuple[str, str, bytes]] = []
    seen_keys: set[tuple[str, str]] = set()

    with zipfile.ZipFile(io.BytesIO(archive_bytes), 'r') as zf:
        for info in sorted(zf.infolist(), key=lambda item: item.filename):
            if info.is_dir():
                continue
            if '\\' in info.filename:
                raise ValueError(
                    f'Backslash path separator not allowed in archive member: '
                    f'{info.filename!r}')
            member_path = posixpath.normpath(info.filename).lstrip('/')
            all_parts = member_path.split('/')
            if (len(all_parts) <= expected_prefix_len or
                    all_parts[1:expected_prefix_len] != subpath_parts):
                continue
            rel_parts = all_parts[expected_prefix_len:]
            rel_path = '/'.join(rel_parts)
            if len(rel_parts) != 2:
                logging.info('Skipping unexpected nested path: %s', rel_path)
                continue

            city_name, filename = rel_parts
            if not filename.lower().endswith('.csv'):
                logging.info('Skipping non-CSV file in archive: %s', rel_path)
                continue

            _validate_city_name(city_name, rel_path)
            year = os.path.splitext(filename)[0]
            if not _YEAR_PATTERN.match(year):
                raise ValueError(
                    f'Unexpected non-year CSV filename in archive: {rel_path!r}'
                )

            key = (city_name, year)
            if key in seen_keys:
                raise ValueError(
                    f'Duplicate CSV entry for {city_name}/{year} in archive: '
                    f'{rel_path!r}')
            seen_keys.add(key)

            try:
                raw_bytes = zf.read(info)
            except (zipfile.BadZipFile, zlib.error, RuntimeError) as exc:
                raise ValueError(
                    f'Failed reading archive entry {rel_path!r}: {exc}'
                ) from exc
            results.append((city_name, year, raw_bytes))

    if not results:
        raise ValueError(
            f'No CSV files found under {normalized_subpath!r} in archive')

    return results


def download_and_process(
    archive_url: str,
    raw_dir: str,
    output_dir: str,
    csv_subpath: str = DEFAULT_CSV_SUBPATH,
    timeout: int = 60,
    retries: int = 3,
    retry_secs: int = 5,
) -> int:
    """Downloads the archive, writes verbatim raw CSVs, and transforms them.

    All CSVs are parsed and transformed in memory before writing to disk so
    that malformed inputs cannot leave partial outputs. Each individual output
    file is written atomically via a temporary file and ``os.replace``.

    Returns:
      Number of CSV files processed and written.
    """
    archive_bytes = download_archive_bytes(
        url=archive_url,
        timeout=timeout,
        retries=retries,
        retry_secs=retry_secs,
    )
    entries = extract_budget_csvs(archive_bytes, csv_subpath=csv_subpath)

    staged: list[tuple[str, str, bytes, list[list[str]]]] = []
    for city_name, year, raw_bytes in entries:
        source_label = f'{city_name}/{year}.csv'
        try:
            text = raw_bytes.decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            raise ValueError(
                f'Failed decoding {source_label} as UTF-8: {exc}') from exc
        rows = list(csv.reader(io.StringIO(text, newline='')))
        transformed_rows = transform_csv_rows(
            rows=rows,
            year=year,
            source_label=source_label,
        )
        staged.append((city_name, year, raw_bytes, transformed_rows))

    expected_raw: set[str] = set()
    expected_out: set[str] = set()
    for city_name, year, raw_bytes, transformed_rows in staged:
        filename = f'{year}.csv'
        raw_path = _ensure_contained_path(raw_dir, city_name, filename)
        out_path = _ensure_contained_path(output_dir, city_name, filename)
        _atomic_write_bytes(raw_path, raw_bytes)
        _atomic_write_csv(out_path, transformed_rows)
        expected_raw.add(raw_path)
        expected_out.add(out_path)
        logging.info('Processed %s/%s (%d output rows)', city_name, filename,
                     len(transformed_rows) - 1)

    removed_raw = _prune_stale_csvs(raw_dir, expected_raw)
    removed_out = _prune_stale_csvs(output_dir, expected_out)
    if removed_raw or removed_out:
        logging.info('Pruned stale CSVs: raw=%d, output=%d', removed_raw,
                     removed_out)

    logging.info(
        'Completed SouthAfrica_Budget download and preprocessing: %d CSV files',
        len(staged),
    )
    return len(staged)


def main(argv: list[str]) -> None:
    del argv  # Unused.
    download_and_process(
        archive_url=_FLAGS.archive_url,
        raw_dir=_FLAGS.raw_dir,
        output_dir=_FLAGS.output_dir,
        csv_subpath=_FLAGS.csv_subpath,
        timeout=_FLAGS.timeout,
        retries=_FLAGS.retries,
        retry_secs=_FLAGS.retry_secs,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
