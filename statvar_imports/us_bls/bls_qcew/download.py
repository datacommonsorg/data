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
"""Downloads and extracts BLS QCEW NAICS-based CSV Single Files (2026+).

Discovers published quarterly and annual singlefile ZIP archives from the
"CSVs Single Files" columns of the NAICS table on
https://www.bls.gov/cew/downloadable-data-files.htm, downloads every archive
from ``--start_year`` onward (preserving the unmodified HTML and ZIP files in
``--raw_dir``), validates each archive, and extracts its CSV into
``--extract_dir/{quarter,annual}/{year}/``.

Historical data prior to 2026 (1990-2025) is preserved separately in storage
and is intentionally excluded by the default ``--start_year=2026``.
"""

import argparse
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from urllib.parse import urljoin
from urllib.parse import urlparse
import zipfile

from bs4 import BeautifulSoup
import requests

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
_UTIL_DIR = _REPO_ROOT / 'util'
for _path in (str(_REPO_ROOT), str(_UTIL_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from util import download_util
from util import download_util_script
from util import log_util
from util import redaction

DEFAULT_PAGE_URL = 'https://www.bls.gov/cew/downloadable-data-files.htm'
DEFAULT_START_YEAR = 2026
DEFAULT_USER_AGENT = 'support@datacommons.org'
DEFAULT_RAW_DIR = _SCRIPT_DIR / 'raw_files'
DEFAULT_EXTRACT_DIR = _SCRIPT_DIR / 'input_files' / 'extracted'
DEFAULT_RETRIES = 3
DEFAULT_RETRY_SECS = 5
DEFAULT_TIMEOUT_SECS = 60

_LANDING_PAGE_FILENAME = 'downloadable-data-files.htm'
_NAICS_TABLE_ID = 'cew_naics_data'
_SINGLEFILE_RE = re.compile(r'^(\d{4})_(qtrly|annual)_singlefile\.zip$',
                            re.IGNORECASE)
_ZIP_MAGIC_PREFIXES = (b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08')
_FREQ_BY_TOKEN = {
    'qtrly': 'quarter',
    'annual': 'annual',
}


@dataclass(frozen=True, order=True)
class ArchiveEntry:
    """A discovered BLS QCEW singlefile ZIP archive."""

    year: int
    frequency: str  # 'quarter' or 'annual'
    url: str
    filename: str


def _normalize_text(text: str) -> str:
    return ' '.join(text.split()).strip().lower()


def _find_naics_table(soup: BeautifulSoup):
    """Returns the QCEW NAICS-based data files table element, or None."""
    table = soup.find('table', id=_NAICS_TABLE_ID)
    if table is not None:
        return table
    for candidate in soup.find_all('table'):
        caption = candidate.find('caption')
        if caption and 'naics' in _normalize_text(caption.get_text(' ')):
            return candidate
    return None


def _find_singlefile_columns(table) -> dict[int, str]:
    """Maps 0-based column indices under 'CSVs Single Files' to frequency."""
    thead = table.find('thead')
    if thead is None:
        raise ValueError('NAICS data table is missing a <thead> section.')
    header_rows = thead.find_all('tr')
    if len(header_rows) < 2:
        raise ValueError(
            f'Expected at least 2 header rows in NAICS table, found '
            f'{len(header_rows)}.')

    # Expand the top header row using colspan to locate "CSVs Single Files".
    singlefile_indices: list[int] = []
    col_idx = 0
    for cell in header_rows[0].find_all(['th', 'td'], recursive=False):
        try:
            colspan = int(cell.get('colspan', 1))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f'Invalid colspan in NAICS table header: {cell}') from exc
        label = _normalize_text(cell.get_text(' '))
        if label == 'csvs single files':
            singlefile_indices.extend(range(col_idx, col_idx + colspan))
        col_idx += colspan

    if not singlefile_indices:
        raise ValueError(
            'Could not find "CSVs Single Files" header in NAICS data table.')

    # Expand the second header row to map each index to quarter/annual.
    subheaders: dict[int, str] = {}
    col_idx = 0
    for cell in header_rows[1].find_all(['th', 'td'], recursive=False):
        try:
            colspan = int(cell.get('colspan', 1))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f'Invalid colspan in NAICS table subheader: {cell}') from exc
        label = _normalize_text(cell.get_text(' '))
        for offset in range(colspan):
            subheaders[col_idx + offset] = label
        col_idx += colspan

    col_to_freq: dict[int, str] = {}
    for idx in singlefile_indices:
        sub = subheaders.get(idx, '')
        if 'quarterly' in sub:
            col_to_freq[idx] = 'quarter'
        elif 'annual' in sub:
            col_to_freq[idx] = 'annual'
        else:
            raise ValueError(
                f'Unexpected subheader {sub!r} at column {idx} under '
                '"CSVs Single Files".')

    if set(col_to_freq.values()) != {'quarter', 'annual'}:
        raise ValueError(
            'Expected both Quarterly and Annual columns under '
            f'"CSVs Single Files", found: {sorted(set(col_to_freq.values()))}.')
    return col_to_freq


def parse_singlefile_links(
    html: str,
    page_url: str = DEFAULT_PAGE_URL,
    start_year: int = DEFAULT_START_YEAR,
    end_year: int | None = None,
) -> list[ArchiveEntry]:
    """Parses published NAICS CSV Single File ZIP links from the BLS page.

    Args:
        html: Raw HTML of the BLS QCEW downloadable data files page.
        page_url: Base URL used to resolve relative links.
        start_year: Inclusive minimum year to include.
        end_year: Optional inclusive maximum year to include. When None, all
            published years >= start_year are returned.

    Returns:
        Sorted list of unique ArchiveEntry records.

    Raises:
        ValueError: If the year range is invalid, the page is an error/denied
            page or lacks the expected NAICS "CSVs Single Files" table, or no
            matching archives are found.
    """
    if end_year is not None and end_year < start_year:
        raise ValueError(
            f'end_year ({end_year}) must be >= start_year ({start_year}).')

    soup = BeautifulSoup(html, 'html.parser')
    table = _find_naics_table(soup)
    if table is None:
        title = _normalize_text(soup.title.get_text(' ')) if soup.title else ''
        preview = _normalize_text(soup.get_text(' '))[:300]
        raise ValueError(
            f'Could not find QCEW NAICS table ({_NAICS_TABLE_ID!r}) in '
            f'{redaction.redact_url(page_url)} (possible soft 404, Access '
            f'Denied, or layout change). title={title!r}, preview={preview!r}')

    col_to_freq = _find_singlefile_columns(table)
    tbody = table.find('tbody')
    rows = tbody.find_all('tr',
                          recursive=False) if tbody else table.find_all('tr')

    entries: dict[tuple[int, str], ArchiveEntry] = {}
    for row in rows:
        cells = row.find_all('td', recursive=False)
        if not cells:
            continue
        col_idx = 0
        for cell in cells:
            try:
                colspan = int(cell.get('colspan', 1))
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f'Invalid colspan in NAICS table body cell: {cell}'
                ) from exc
            freq = col_to_freq.get(col_idx)
            if freq is not None:
                link = cell.find('a', href=True)
                if link is not None:
                    href = link['href'].strip()
                    resolved = urljoin(page_url, href)
                    parsed = urlparse(resolved)
                    if parsed.scheme not in ('http', 'https'):
                        raise ValueError(
                            f'Unsupported URL scheme in link {href!r}.')
                    filename = os.path.basename(parsed.path)
                    match = _SINGLEFILE_RE.match(filename)
                    if not match:
                        raise ValueError(
                            f'Unexpected filename {filename!r} in '
                            f'"CSVs Single Files" ({freq}) column: {resolved}')
                    year = int(match.group(1))
                    file_freq = _FREQ_BY_TOKEN[match.group(2).lower()]
                    if file_freq != freq:
                        raise ValueError(
                            f'Filename {filename!r} ({file_freq}) does not '
                            f'match column frequency ({freq}).')
                    if year >= start_year and (end_year is None or
                                               year <= end_year):
                        key = (year, freq)
                        if key in entries and entries[key].url != resolved:
                            raise ValueError(
                                f'Conflicting URLs for {year} {freq}: '
                                f'{entries[key].url} vs {resolved}')
                        entries[key] = ArchiveEntry(
                            year=year,
                            frequency=freq,
                            url=resolved,
                            filename=filename,
                        )
            col_idx += colspan

    if not entries:
        range_desc = (f'{start_year}..{end_year}'
                      if end_year is not None else f'>= {start_year}')
        raise ValueError(
            f'No published QCEW CSV Single Files found for years {range_desc} '
            f'on {redaction.redact_url(page_url)}.')

    return sorted(entries.values())


def _validate_zip_file(zip_path: Path, source_url: str) -> None:
    """Verifies a downloaded file is a non-empty, valid ZIP archive."""
    safe_url = redaction.redact_url(source_url)
    if not zip_path.is_file() or zip_path.stat().st_size == 0:
        raise RuntimeError(
            f'Downloaded archive is missing or empty: {zip_path} '
            f'(url={safe_url}).')
    with zip_path.open('rb') as fh:
        magic = fh.read(4)
        if magic not in _ZIP_MAGIC_PREFIXES:
            preview = (magic + fh.read(252)).decode('utf-8', errors='replace')
            raise RuntimeError(
                f'Downloaded file from {safe_url} is not a ZIP archive '
                f'(magic={magic!r}, preview={preview[:200]!r}).')
    if not zipfile.is_zipfile(zip_path):
        raise RuntimeError(
            f'Downloaded file from {safe_url} failed ZIP structure check: '
            f'{zip_path}.')


def extract_singlefile_csv(zip_path: Path, dest_dir: Path) -> Path:
    """Safely extracts the singlefile CSV from a QCEW ZIP archive.

    Args:
        zip_path: Path to a validated ZIP archive.
        dest_dir: Directory where the CSV will be extracted.

    Returns:
        Path to the extracted CSV file.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_root = dest_dir.resolve()

    with zipfile.ZipFile(zip_path, 'r') as zf:
        csv_members = [
            info for info in zf.infolist()
            if not info.is_dir() and info.filename.lower().endswith('.csv')
        ]
        if not csv_members:
            raise ValueError(f'No CSV member found inside {zip_path}.')
        if len(csv_members) > 1:
            singlefile_members = [
                info for info in csv_members
                if 'singlefile' in os.path.basename(info.filename).lower()
            ]
            if len(singlefile_members) != 1:
                names = [info.filename for info in csv_members]
                raise ValueError(
                    f'Expected 1 singlefile CSV inside {zip_path}, '
                    f'found: {names}.')
            member = singlefile_members[0]
        else:
            member = csv_members[0]

        member_name = member.filename
        if os.path.isabs(member_name) or '..' in Path(member_name).parts:
            raise ValueError(
                f'Unsafe archive member path {member_name!r} in {zip_path}.')
        target_path = (dest_dir / os.path.basename(member_name)).resolve()
        if not target_path.is_relative_to(dest_root):
            raise ValueError(
                f'Archive member {member_name!r} escapes {dest_root}.')

        with zf.open(member, 'r') as src, target_path.open('wb') as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)

    if target_path.stat().st_size == 0:
        raise ValueError(
            f'Extracted CSV {target_path} from {zip_path} is empty.')
    return target_path


def _swap_directory(staged_dir: Path, target_dir: Path) -> None:
    """Replaces target_dir with staged_dir, restoring on rename failure."""
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    backup_dir: Path | None = None
    if target_dir.exists():
        backup_dir = Path(
            tempfile.mkdtemp(prefix=f'.{target_dir.name}_bak_',
                             dir=target_dir.parent))
        # mkdtemp creates an empty directory; remove it so rename moves cleanly.
        backup_dir.rmdir()
        os.replace(target_dir, backup_dir)
    try:
        os.replace(staged_dir, target_dir)
    except OSError:
        if backup_dir is not None and backup_dir.exists():
            os.replace(backup_dir, target_dir)
        raise
    if backup_dir is not None and backup_dir.exists():
        shutil.rmtree(backup_dir)


def _log_download_event(
    level: str,
    message: str,
    url: str,
    method: str,
    status: str,
    extra: dict | None = None,
) -> None:
    labels = {
        'url': redaction.redact_url(url),
        'http_method': method,
        'query_params': {},
        'request_body': None,
        'status': status,
    }
    if extra:
        labels.update(extra)
    log_util.log_struct(level, message, labels)


def download_qcew_files(
    page_url: str = DEFAULT_PAGE_URL,
    start_year: int = DEFAULT_START_YEAR,
    end_year: int | None = None,
    raw_dir: Path = DEFAULT_RAW_DIR,
    extract_dir: Path = DEFAULT_EXTRACT_DIR,
    user_agent: str = DEFAULT_USER_AGENT,
    retries: int = DEFAULT_RETRIES,
    retry_secs: int = DEFAULT_RETRY_SECS,
    timeout_secs: int = DEFAULT_TIMEOUT_SECS,
) -> list[Path]:
    """Downloads and extracts all published QCEW singlefile archives.

    All downloads and extractions occur in temporary staging directories and are
    swapped into ``raw_dir`` and ``extract_dir`` only after every archive
    succeeds, so partial runs never look complete.

    Returns:
        List of final extracted CSV paths.
    """
    if not user_agent or not user_agent.strip():
        raise ValueError('user_agent must be a non-empty string.')
    if retries < 1:
        raise ValueError(f'retries must be >= 1, got {retries}.')

    headers = {'User-Agent': user_agent.strip()}
    safe_page_url = redaction.redact_url(page_url)

    html = download_util.request_url(
        url=page_url,
        method='GET',
        headers=headers,
        output='text',
        timeout=timeout_secs,
        retries=retries,
        retry_secs=retry_secs,
        use_cache=False,
    )
    if not html:
        _log_download_event('ERROR', 'Failed to fetch BLS QCEW landing page',
                            page_url, 'GET', 'FAILED')
        raise RuntimeError(
            f'Failed to download BLS QCEW landing page from {safe_page_url}.')
    _log_download_event('INFO', 'Fetched BLS QCEW landing page', page_url,
                        'GET', 'SUCCESS', {'bytes': len(html.encode('utf-8'))})

    entries = parse_singlefile_links(
        html=html,
        page_url=page_url,
        start_year=start_year,
        end_year=end_year,
    )
    logging.info('Discovered %d QCEW singlefile archive(s): %s', len(entries),
                 [f'{e.year}:{e.frequency}:{e.filename}' for e in entries])

    raw_dir = Path(raw_dir)
    extract_dir = Path(extract_dir)
    raw_dir.parent.mkdir(parents=True, exist_ok=True)
    extract_dir.parent.mkdir(parents=True, exist_ok=True)

    staged_raw = Path(
        tempfile.mkdtemp(prefix=f'.{raw_dir.name}_tmp_', dir=raw_dir.parent))
    staged_extract = Path(
        tempfile.mkdtemp(prefix=f'.{extract_dir.name}_tmp_',
                         dir=extract_dir.parent))
    extracted_relpaths: list[Path] = []

    try:
        (staged_raw / _LANDING_PAGE_FILENAME).write_text(html, encoding='utf-8')

        with requests.Session() as session:
            for entry in entries:
                # Download into a fresh staging directory so every run fetches
                # fresh data from BLS and avoids reusing unverified local files.
                ok = download_util_script.download_file(
                    url=entry.url,
                    output_folder=str(staged_raw),
                    unzip=False,
                    headers=headers,
                    tries=retries,
                    delay=retry_secs,
                    backoff=2,
                    session=session,
                )
                zip_path = staged_raw / entry.filename
                if not ok:
                    _log_download_event(
                        'ERROR',
                        'Failed to download QCEW archive',
                        entry.url,
                        'GET',
                        'FAILED',
                        {
                            'year': entry.year,
                            'frequency': entry.frequency,
                            'filename': entry.filename,
                        },
                    )
                    raise RuntimeError(
                        f'Failed to download QCEW archive {entry.filename} '
                        f'from {redaction.redact_url(entry.url)}.')

                _validate_zip_file(zip_path, entry.url)
                zip_size = zip_path.stat().st_size
                _log_download_event(
                    'INFO',
                    'Downloaded QCEW archive',
                    entry.url,
                    'GET',
                    'SUCCESS',
                    {
                        'year': entry.year,
                        'frequency': entry.frequency,
                        'filename': entry.filename,
                        'bytes': zip_size,
                    },
                )

                dest_subdir = (staged_extract / entry.frequency /
                               str(entry.year))
                csv_path = extract_singlefile_csv(zip_path, dest_subdir)
                rel_path = csv_path.relative_to(staged_extract.resolve())
                extracted_relpaths.append(rel_path)
                logging.info('Extracted %s (%d bytes) -> %s', entry.filename,
                             csv_path.stat().st_size, rel_path)

        _swap_directory(staged_raw, raw_dir)
        _swap_directory(staged_extract, extract_dir)
    finally:
        if staged_raw.exists():
            shutil.rmtree(staged_raw, ignore_errors=True)
        if staged_extract.exists():
            shutil.rmtree(staged_extract, ignore_errors=True)

    return [extract_dir / rel for rel in extracted_relpaths]


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Download and extract BLS QCEW NAICS CSV Single Files.')
    parser.add_argument(
        '--page_url',
        default=DEFAULT_PAGE_URL,
        help='BLS QCEW downloadable data files landing page URL.',
    )
    parser.add_argument(
        '--start_year',
        type=int,
        default=DEFAULT_START_YEAR,
        help='Inclusive first year to download (default: 2026; earlier years '
        'are preserved in the historic/ folder).',
    )
    parser.add_argument(
        '--end_year',
        type=int,
        default=None,
        help='Optional inclusive last year to download (default: all published '
        'years >= start_year).',
    )
    parser.add_argument(
        '--raw_dir',
        type=Path,
        default=DEFAULT_RAW_DIR,
        help='Directory to store unmodified downloaded HTML and ZIP archives.',
    )
    parser.add_argument(
        '--extract_dir',
        type=Path,
        default=DEFAULT_EXTRACT_DIR,
        help='Directory to store extracted singlefile CSVs.',
    )
    parser.add_argument(
        '--user_agent',
        default=DEFAULT_USER_AGENT,
        help='Contact User-Agent header required by BLS automated retrieval '
        'policy.',
    )
    parser.add_argument(
        '--retries',
        type=int,
        default=DEFAULT_RETRIES,
        help='Maximum download attempts per URL.',
    )
    parser.add_argument(
        '--retry_secs',
        type=int,
        default=DEFAULT_RETRY_SECS,
        help='Initial delay in seconds between retry attempts.',
    )
    parser.add_argument(
        '--timeout_secs',
        type=int,
        default=DEFAULT_TIMEOUT_SECS,
        help='HTTP timeout in seconds when fetching the landing page.',
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    log_util.configure_logging(enable_cloud_logging=log_util.running_on_cloud())
    logging.getLogger().setLevel(logging.INFO)
    args = _parse_args(argv)
    extracted = download_qcew_files(
        page_url=args.page_url,
        start_year=args.start_year,
        end_year=args.end_year,
        raw_dir=args.raw_dir,
        extract_dir=args.extract_dir,
        user_agent=args.user_agent,
        retries=args.retries,
        retry_secs=args.retry_secs,
        timeout_secs=args.timeout_secs,
    )
    logging.info('Completed QCEW download and extraction: %d CSV file(s).',
                 len(extracted))


if __name__ == '__main__':
    main()
