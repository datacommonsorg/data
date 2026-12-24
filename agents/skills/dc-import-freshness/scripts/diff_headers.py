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
"""Compare column headers between a prior GCS/local file and a new upstream file.

Supports local paths, `gs://` URIs (via `gcloud storage cp`), and public
`http(s)://` URLs (credential-free, reusing `probe_source_url` host checks).
Reads CSV, TSV, `.gz`-compressed CSV/TSV, `.zip` (first CSV/TSV/XLSX member or
`--member`), and `.xlsx` (stdlib `zipfile` + `xml.etree.ElementTree`, zero
third-party Python dependencies).

For remote/GCS CSV/TSV files, stops reading after the requested header row so
large tabular files do not need to be downloaded in full.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

_DEFAULT_MAX_BYTES = 64 * 1024  # 64 KB is enough for CSV/TSV header rows.
_DEFAULT_MAX_ARCHIVE_BYTES = 50 * 1024 * 1024  # 50 MB cap for ZIP/XLSX fetches.
_TABULAR_EXTS = ('.csv', '.tsv', '.txt')
_ARCHIVE_EXTS = ('.zip', '.xlsx')
_XLSX_NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


def _load_probe_module():
    path = Path(__file__).with_name('probe_source_url.py')
    spec = importlib.util.spec_from_file_location('probe_source_url', path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'Unable to load {path}')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _norm_col(name: str) -> str:
    return re.sub(r'[^a-z0-9]+', '', name.strip().lower())


def _is_url(target: str) -> bool:
    return target.startswith(('http://', 'https://'))


def _is_gcs(target: str) -> bool:
    return target.startswith('gs://')


def _guess_name(target: str) -> str:
    if _is_url(target):
        return urllib.parse.urlparse(target).path.lower()
    return target.lower()


def _detect_delimiter(sample: str, hint_name: str, explicit: str | None) -> str:
    if explicit:
        return '\t' if explicit == '\\t' else explicit
    if hint_name.endswith('.tsv') or hint_name.endswith('.tsv.gz'):
        return '\t'
    first_line = sample.splitlines()[0] if sample.splitlines() else sample
    if first_line.count('\t') > first_line.count(','):
        return '\t'
    return ','


def _headers_from_text(text: str, hint_name: str, header_row: int,
                       delimiter: str | None) -> list[str]:
    delim = _detect_delimiter(text, hint_name, delimiter)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    for idx, row in enumerate(reader, start=1):
        if idx == header_row:
            return [c.lstrip('\ufeff').strip() for c in row]
    return []


def _col_letters_to_index(cell_ref: str) -> int:
    letters = ''.join(ch for ch in cell_ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord('A') + 1)
    return max(idx - 1, 0)


def _headers_from_xlsx_bytes(data: bytes, header_row: int,
                             sheet_index: int = 1) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        shared_strings: list[str] = []
        if 'xl/sharedStrings.xml' in zf.namelist():
            root = ET.fromstring(zf.read('xl/sharedStrings.xml'))
            for si in root.findall('m:si', _XLSX_NS):
                parts = [t.text or '' for t in si.findall('.//m:t', _XLSX_NS)]
                shared_strings.append(''.join(parts))

        sheet_path = f'xl/worksheets/sheet{sheet_index}.xml'
        if sheet_path not in zf.namelist():
            sheets = sorted(
                n for n in zf.namelist()
                if n.startswith('xl/worksheets/sheet') and n.endswith('.xml'))
            if not sheets:
                raise ValueError('No worksheet XML found inside XLSX archive.')
            sheet_path = sheets[0]

        with zf.open(sheet_path) as sheet_file:
            current_row = 0
            for _, elem in ET.iterparse(sheet_file, events=('end',)):
                if elem.tag != f"{{{_XLSX_NS['m']}}}row":
                    continue
                r_attr = elem.attrib.get('r')
                current_row = int(r_attr) if r_attr else current_row + 1
                if current_row != header_row:
                    elem.clear()
                    continue
                cells: dict[int, str] = {}
                next_col_idx = 0
                for c in elem.findall('m:c', _XLSX_NS):
                    c_ref = c.attrib.get('r')
                    col_idx = (_col_letters_to_index(c_ref)
                               if c_ref else next_col_idx)
                    c_type = c.attrib.get('t', '')
                    val = ''
                    if c_type == 's':
                        v = c.find('m:v', _XLSX_NS)
                        if v is not None and v.text is not None:
                            s_idx = int(v.text)
                            if 0 <= s_idx < len(shared_strings):
                                val = shared_strings[s_idx]
                    elif c_type == 'inlineStr':
                        parts = [
                            t.text or '' for t in c.findall('.//m:t', _XLSX_NS)
                        ]
                        val = ''.join(parts)
                    else:
                        v = c.find('m:v', _XLSX_NS)
                        if v is not None and v.text is not None:
                            val = v.text
                    cells[col_idx] = val.strip()
                    next_col_idx = col_idx + 1
                if not cells:
                    return []
                max_col = max(cells)
                return [cells.get(i, '') for i in range(max_col + 1)]
    return []


def _headers_from_zip_bytes(data: bytes, member: str | None, header_row: int,
                            delimiter: str | None,
                            sheet_index: int) -> tuple[str, list[str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = [n for n in zf.namelist() if not n.endswith('/')]
        chosen = None
        if member:
            if member in names:
                chosen = member
            else:
                matches = [n for n in names if n.endswith(member)]
                if matches:
                    chosen = matches[0]
            if not chosen:
                raise ValueError(
                    f'Member {member!r} not found in ZIP. Available: {names[:15]}'
                )
        else:
            for ext in ('.csv', '.tsv', '.xlsx', '.txt'):
                matches = [n for n in names if n.lower().endswith(ext)]
                if matches:
                    chosen = sorted(matches)[0]
                    break
        if not chosen:
            raise ValueError(
                f'No CSV/TSV/XLSX/TXT member found in ZIP. Available: {names[:15]}'
            )
        lower = chosen.lower()
        if lower.endswith('.xlsx'):
            return chosen, _headers_from_xlsx_bytes(zf.read(chosen), header_row,
                                                    sheet_index)
        with zf.open(chosen) as mf:
            chunk = mf.read(_DEFAULT_MAX_BYTES)
        return chosen, _headers_from_text(chunk.decode('utf-8-sig',
                                                       errors='replace'),
                                          lower, header_row, delimiter)


def _fetch_bytes(target: str, need_full: bool, timeout: float,
                 max_archive_bytes: int) -> bytes:
    limit = max_archive_bytes if need_full else _DEFAULT_MAX_BYTES
    if _is_gcs(target):
        if not need_full:
            proc = subprocess.run(
                ['gcloud', 'storage', 'cat', f'--range=0-{limit - 1}', target],
                capture_output=True,
                check=False,
                timeout=timeout,
            )
            if proc.returncode == 0 and proc.stdout:
                return proc.stdout
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            proc = subprocess.run(
                ['gcloud', 'storage', 'cp', target, str(tmp_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.strip() or
                                   f'gcloud storage cp failed ({proc.returncode})')
            return tmp_path.read_bytes()[:limit]
        finally:
            tmp_path.unlink(missing_ok=True)

    if _is_url(target):
        probe_mod = _load_probe_module()
        probe_mod._check_public_host(target)  # pylint: disable=protected-access
        opener = urllib.request.build_opener(
            probe_mod._SafeRedirectHandler())  # pylint: disable=protected-access
        headers = {
            'User-Agent': 'DataCommonsFreshnessCheck/1.0',
            'Accept': '*/*',
        }
        if not need_full:
            headers['Range'] = f'bytes=0-{limit - 1}'
        req = urllib.request.Request(target, method='GET', headers=headers)
        with opener.open(req, timeout=timeout) as resp:
            data = resp.read(limit + 1)
        if need_full and len(data) > max_archive_bytes:
            raise ValueError(
                f'Archive exceeds max_archive_bytes ({max_archive_bytes} bytes).'
            )
        return data

    path = Path(target)
    if need_full:
        size = path.stat().st_size
        if size > max_archive_bytes:
            raise ValueError(
                f'File exceeds max_archive_bytes ({max_archive_bytes} bytes).')
        return path.read_bytes()
    with path.open('rb') as fh:
        return fh.read(limit)


def read_headers(target: str,
                 header_row: int = 1,
                 member: str | None = None,
                 delimiter: str | None = None,
                 sheet_index: int = 1,
                 timeout: float = 30.0,
                 max_archive_bytes: int = _DEFAULT_MAX_ARCHIVE_BYTES
                ) -> tuple[list[str], str | None]:
    """Reads header column names and optional ZIP member name from target."""
    name = _guess_name(target)
    if name.endswith('.xls'):
        raise ValueError(
            'Legacy .xls Excel files are not supported. Please use .xlsx.')
    is_zip = name.endswith('.zip')
    is_xlsx = name.endswith('.xlsx')
    is_gz = name.endswith('.gz') and not is_zip and not is_xlsx
    need_full = is_zip or is_xlsx or is_gz
    raw = _fetch_bytes(target, need_full, timeout, max_archive_bytes)

    if is_xlsx:
        return _headers_from_xlsx_bytes(raw, header_row, sheet_index), None
    if is_zip or (not is_gz and raw.startswith(b'PK\x03\x04')):
        chosen, cols = _headers_from_zip_bytes(raw, member, header_row,
                                               delimiter, sheet_index)
        return cols, chosen
    if is_gz or raw.startswith(b'\x1f\x8b'):
        raw = gzip.decompress(raw)[:_DEFAULT_MAX_BYTES]
    text = raw.decode('utf-8-sig', errors='replace')
    return _headers_from_text(text, name, header_row, delimiter), None


def diff_header_lists(old_headers: list[str],
                      new_headers: list[str]) -> dict[str, object]:
    """Computes added, removed, unchanged, and likely renamed header columns."""
    old_set = set(old_headers)
    new_set = set(new_headers)
    unchanged = [c for c in old_headers if c in new_set]
    removed = [c for c in old_headers if c not in new_set]
    added = [c for c in new_headers if c not in old_set]

    norm_added: dict[str, list[str]] = {}
    for col in added:
        key = _norm_col(col)
        if key:
            norm_added.setdefault(key, []).append(col)
    renamed_candidates = []
    for col in removed:
        key = _norm_col(col)
        if key and key in norm_added:
            renamed_candidates.append({
                'old': col,
                'new': norm_added[key][0],
            })

    return {
        'header_match': old_headers == new_headers,
        'same_column_set': old_set == new_set,
        'old_count': len(old_headers),
        'new_count': len(new_headers),
        'added': added,
        'removed': removed,
        'unchanged_count': len(unchanged),
        'renamed_candidates': renamed_candidates,
        'old_headers': old_headers,
        'new_headers': new_headers,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--old',
                        required=True,
                        help='Old file path, gs:// URI, or http(s):// URL.')
    parser.add_argument('--new',
                        required=True,
                        help='New file path, gs:// URI, or http(s):// URL.')
    parser.add_argument('--header_row',
                        type=int,
                        default=1,
                        help='1-based header row index for both files (default: 1).')
    parser.add_argument('--old_header_row',
                        type=int,
                        default=None,
                        help='Optional 1-based header row override for --old.')
    parser.add_argument('--new_header_row',
                        type=int,
                        default=None,
                        help='Optional 1-based header row override for --new.')
    parser.add_argument('--old_member',
                        default=None,
                        help='Optional ZIP member name/suffix inside --old.')
    parser.add_argument('--new_member',
                        default=None,
                        help='Optional ZIP member name/suffix inside --new.')
    parser.add_argument('--sheet',
                        type=int,
                        default=1,
                        help='1-based XLSX worksheet index (default: 1).')
    parser.add_argument('--delimiter',
                        default=None,
                        help='Optional explicit delimiter (e.g. "," or "\\t").')
    parser.add_argument('--timeout',
                        type=float,
                        default=30.0,
                        help='Fetch timeout in seconds (default: 30).')
    parser.add_argument(
        '--max_archive_bytes',
        type=int,
        default=_DEFAULT_MAX_ARCHIVE_BYTES,
        help='Max bytes for ZIP/XLSX/GZ downloads (default: 52428800).',
    )
    args = parser.parse_args()

    result: dict[str, object] = {
        'old': args.old,
        'new': args.new,
        'error': None,
    }
    try:
        old_cols, old_member = read_headers(
            args.old,
            header_row=args.old_header_row or args.header_row,
            member=args.old_member,
            delimiter=args.delimiter,
            sheet_index=args.sheet,
            timeout=args.timeout,
            max_archive_bytes=args.max_archive_bytes,
        )
        new_cols, new_member = read_headers(
            args.new,
            header_row=args.new_header_row or args.header_row,
            member=args.new_member,
            delimiter=args.delimiter,
            sheet_index=args.sheet,
            timeout=args.timeout,
            max_archive_bytes=args.max_archive_bytes,
        )
        result['old_member'] = old_member
        result['new_member'] = new_member
        result.update(diff_header_lists(old_cols, new_cols))
    except Exception as exc:  # pylint: disable=broad-except
        result['error'] = f'{type(exc).__name__}: {exc}'
        print(json.dumps(result, indent=2))
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
