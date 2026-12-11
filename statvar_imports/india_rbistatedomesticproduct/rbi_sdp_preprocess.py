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
"""Preprocesses downloaded RBI Handbook of Statistics on Indian States PDF.

When RBI publishes direct individual .xlsx tables (primary download path),
rbi_sdp_download.py saves them directly in source_files/ and this script
verifies they are present without modifying them.

When RBI publishes only a combined Handbook PDF (fallback download path, as
introduced with the 2025-26 edition), this script reads the saved PDF from
source_files/ and extracts all STATE DOMESTIC PRODUCT tables into multi-sheet
.xlsx workbooks matching RBI's native layout for stat_var_processor.py.

How to run:
    python3 rbi_sdp_preprocess.py
"""

from collections.abc import Sequence
import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
from typing import Any

from absl import app
from absl import flags
from absl import logging
import openpyxl

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, 'config.json')

SDP_SECTION_KEYWORD = 'STATE DOMESTIC PRODUCT'

YEAR_RE = re.compile(r'^\d{4}-\d{2}$')
VAL_RE = re.compile(r'^(?:-|-?\d[\d,]*(?:\.\d+)?)$')
TABLE_HEADER_RE = re.compile(r'^TABLE\s+(\d+)\s*:\s*(.+)$', re.IGNORECASE)
TOC_ENTRY_RE = re.compile(r'^(\d+)\s+.+?\s+(\d{1,4})$')
TOC_START_ONLY_RE = re.compile(r'^(\d+)\s+\S')
TOC_END_PAGE_RE = re.compile(r'(?:^|\s)(\d{1,4})$')
CONTINUATION_SUFFIX_RE = re.compile(r'\s*\((?:Contd\.|Concld\.|Continued)\)',
                                    re.IGNORECASE)
SECTION_HEADING_RE = re.compile(r'^[A-Z][A-Z\s&/-]{4,}$')
TRAILING_CONJUNCTION_RE = re.compile(r'(?:[&,-]|\band)\s*$', re.IGNORECASE)

FOOTER_PREFIXES = (
    'Note',
    'Source',
    '(Continued)',
    '(Concld.)',
    '-:',
    '- :',
    '*:',
    '#:',
    '@:',
)
TOC_NON_SECTION_WORDS = (
    'TABLE',
    'CONTENTS',
    'TIME PERIOD',
    'FROM',
    'PAGE',
    'TITLE',
)
ROMAN_NUMERALS = ('i', 'ii', 'iii', 'iv', 'v', 'vi', 'vii', 'viii', 'ix', 'x')
SPLIT_X_RATIOS = (0.35, 0.25, 0.45)


def _define_flags() -> None:
    """Defines command-line flags for the preprocessing script."""
    flags.DEFINE_string(
        'config_file',
        DEFAULT_CONFIG_PATH,
        'Path to JSON config file containing download_dir.',
    )
    flags.DEFINE_string(
        'input_dir',
        '',
        'Optional override for input directory containing downloaded source '
        'files (defaults to download_dir from config_file).',
    )
    flags.DEFINE_string(
        'output_dir',
        '',
        'Optional override for output directory for extracted .xlsx files '
        '(defaults to input_dir).',
    )
    flags.DEFINE_string(
        'pdf_path',
        '',
        'Optional explicit path to a Handbook PDF to extract (overrides '
        'automatic discovery in input_dir).',
    )


def sanitize_filename(name: str) -> str:
    """Normalizes dashes/whitespace and strips filesystem-unsafe characters."""
    normalized = name.replace('\u2013', '-').replace('\u2014', '-')
    cleaned = re.sub(r'[\\/*?:"<>|]', '', normalized)
    return re.sub(r'\s+', ' ', cleaned).strip()


def _publish_xlsx_directory(staged_dir: str, target_dir: str) -> list[str]:
    """Atomically replaces .xlsx files in target_dir with files from staged_dir."""
    staged_files = sorted(
        f for f in os.listdir(staged_dir) if f.lower().endswith('.xlsx'))
    if not staged_files:
        raise RuntimeError(
            f'Refusing to publish empty .xlsx staging directory: {staged_dir}')

    os.makedirs(target_dir, exist_ok=True)
    staged_set = set(staged_files)
    for existing in os.listdir(target_dir):
        if existing.lower().endswith('.xlsx') and existing not in staged_set:
            os.remove(os.path.join(target_dir, existing))

    published = []
    for filename in staged_files:
        src = os.path.join(staged_dir, filename)
        dst = os.path.join(target_dir, filename)
        os.replace(src, dst)
        published.append(dst)
    return published


def _flatten_page_rows(page_data: list[list[dict[str, Any]]]) -> list[str]:
    """Joins non-empty cell texts on each row of a tabula JSON page."""
    lines = []
    for row in page_data:
        line = ' '.join(
            cell.get('text', '').strip()
            for cell in row
            if cell.get('text', '').strip())
        if line:
            lines.append(line)
    return lines


def _is_valid_toc_table_num(table_num: int, prev_table_num: int | None) -> bool:
    """Validates a TOC table number against year bounds and monotonic order."""
    if not 1 <= table_num < 1900:
        return False
    if prev_table_num is not None:
        return prev_table_num < table_num <= prev_table_num + 5
    return True


def _extract_toc_page_number(line: str, min_page: int = 1) -> int | None:
    """Extracts a trailing TOC printed page number, rejecting 4-digit years."""
    end_match = TOC_END_PAGE_RE.search(line)
    if not end_match:
        return None
    page_num = int(end_match.group(1))
    if page_num < min_page or page_num >= 1900:
        return None
    return page_num


def parse_toc_sdp_tables(
    toc_pages: Sequence[dict[str, Any]],
) -> tuple[list[tuple[int, int]], int | None]:
    """Parses TOC pages to discover SDP (table_number, printed_page) pairs.

    Args:
        toc_pages: List of tabula JSON page dicts covering the PDF front matter.

    Returns:
        Tuple of:
          - List of (table_number, printed_start_page) under STATE DOMESTIC
            PRODUCT.
          - Starting printed page of the first table in the following section,
            or None if SDP is the last section.
    """
    in_contents = False
    state = 'BEFORE'
    sdp_tables: list[tuple[int, int]] = []
    pending_table_num: int | None = None
    next_section_page: int | None = None

    for page in toc_pages:
        for line in _flatten_page_rows(page.get('data', [])):
            upper = line.upper()
            if re.search(r'\bCONTENTS\b', upper):
                in_contents = True
                continue
            if not in_contents:
                continue

            if state == 'BEFORE':
                if upper.strip() == SDP_SECTION_KEYWORD:
                    state = 'IN_SDP'
                continue

            if state == 'IN_SDP':
                if (SECTION_HEADING_RE.fullmatch(line.strip()) and
                        not any(w in upper for w in TOC_NON_SECTION_WORDS)):
                    if SDP_SECTION_KEYWORD in upper:
                        continue
                    if pending_table_num is not None:
                        raise RuntimeError(
                            f'Unresolved TOC entry for SDP Table '
                            f'{pending_table_num} before section heading '
                            f'{line!r}.')
                    state = 'AFTER'
                    continue
                prev_tnum = sdp_tables[-1][0] if sdp_tables else None
                min_page = (sdp_tables[-1][1] + 1) if sdp_tables else 1
                if pending_table_num is not None:
                    start_match = TOC_START_ONLY_RE.match(line)
                    if (start_match and _is_valid_toc_table_num(
                            int(start_match.group(1)), pending_table_num)):
                        raise RuntimeError(
                            f'Unresolved TOC entry for SDP Table '
                            f'{pending_table_num} before Table '
                            f'{start_match.group(1)} ({line!r}).')
                    page_num = _extract_toc_page_number(line, min_page=min_page)
                    if page_num is not None:
                        sdp_tables.append((pending_table_num, page_num))
                        pending_table_num = None
                        continue
                    continue
                match = TOC_ENTRY_RE.match(line)
                if (match and _is_valid_toc_table_num(int(match.group(1)),
                                                      prev_tnum) and
                        min_page <= int(match.group(2)) < 1900):
                    sdp_tables.append(
                        (int(match.group(1)), int(match.group(2))))
                    pending_table_num = None
                    continue
                start_match = TOC_START_ONLY_RE.match(line)
                if start_match and _is_valid_toc_table_num(
                        int(start_match.group(1)), prev_tnum):
                    pending_table_num = int(start_match.group(1))
            elif state == 'AFTER':
                if (SECTION_HEADING_RE.fullmatch(line.strip()) and
                        not any(w in upper for w in TOC_NON_SECTION_WORDS)):
                    if pending_table_num is not None:
                        return sdp_tables, None
                    continue
                prev_tnum = sdp_tables[-1][0] if sdp_tables else None
                min_after_page = (sdp_tables[-1][1] + 1) if sdp_tables else 1
                if pending_table_num is not None:
                    start_match = TOC_START_ONLY_RE.match(line)
                    if (start_match and _is_valid_toc_table_num(
                            int(start_match.group(1)), pending_table_num)):
                        return sdp_tables, None
                    page_num = _extract_toc_page_number(line,
                                                        min_page=min_after_page)
                    if page_num is not None:
                        next_section_page = page_num
                        return sdp_tables, next_section_page
                    continue
                match = TOC_ENTRY_RE.match(line)
                if (match and _is_valid_toc_table_num(int(match.group(1)),
                                                      prev_tnum) and
                        min_after_page <= int(match.group(2)) < 1900):
                    next_section_page = int(match.group(2))
                    return sdp_tables, next_section_page
                start_match = TOC_START_ONLY_RE.match(line)
                if start_match and _is_valid_toc_table_num(
                        int(start_match.group(1)), prev_tnum):
                    pending_table_num = int(start_match.group(1))

    if state == 'IN_SDP' and pending_table_num is not None:
        raise RuntimeError(
            f'Unresolved TOC entry for SDP Table {pending_table_num}: '
            f'missing printed start page before end of TOC.')

    return sdp_tables, next_section_page


def _is_trailing_page_number_line(lines: Sequence[str], idx: int) -> bool:
    """Returns True if lines[idx] is a pure-digit footer with no data after."""
    if not re.fullmatch(r'\d+', lines[idx]):
        return False
    return all(
        later.startswith(FOOTER_PREFIXES) or bool(re.fullmatch(r'\d+', later))
        for later in lines[idx + 1:])


def parse_pdf_table_page(
    page_data: list[list[dict[str, Any]]],) -> dict[str, Any] | None:
    """Parses one PDF table page's headers and data rows (un-split pass)."""
    non_empty = _flatten_page_rows(page_data)
    if not non_empty:
        return None

    header_match = TABLE_HEADER_RE.match(non_empty[0])
    if not header_match:
        return None

    table_num = int(header_match.group(1))
    title_parts = [non_empty[0]]
    subtitle = ''
    unit = ''
    base = ''
    year_idx: int | None = None
    years: list[str] = []

    for idx, line in enumerate(non_empty[:12]):
        if idx > 0 and not subtitle:
            if '(' in line and ('PRICES' in line.upper() or 'CONCLD'
                                in line.upper() or 'CONTD' in line.upper()):
                subtitle = line
            elif not line.startswith('(') and 'Base' not in line and not all(
                    YEAR_RE.match(t) for t in line.split()):
                # Handle wrapped multi-line table titles.
                if 'State/Union' not in line:
                    title_parts.append(line)
        if 'Base:' in line or 'Base :' in line:
            base = line.strip()
        if line.startswith('(') and any(
                k in line for k in ('₹', 'Lakh', 'Crore', 'Rupee')):
            unit = line.strip()
        tokens = line.split()
        if tokens and all(YEAR_RE.match(t) for t in tokens):
            year_idx = idx
            years = tokens
            break

    if year_idx is None:
        return None

    title = ' '.join(title_parts).replace('\u2013', '-').replace('\u2014', '-')
    rows: list[tuple[str, list[str]]] = []
    unparsed: list[str] = []

    body_lines = non_empty[year_idx + 1:]
    for idx, line in enumerate(body_lines):
        if line.startswith(FOOTER_PREFIXES):
            break
        if re.fullmatch(r'\d+', line):
            if len(years) > 1 or _is_trailing_page_number_line(body_lines, idx):
                break
            unparsed.append(line)
            continue
        tokens = line.split()
        val_tokens = tokens[-len(years):]
        state_tokens = tokens[:-len(years)]
        if len(tokens) > len(years) and all(
                VAL_RE.match(v) for v in val_tokens):
            rows.append((' '.join(state_tokens), val_tokens))
        else:
            unparsed.append(line)

    return {
        'table_num': table_num,
        'title': title,
        'subtitle': subtitle,
        'unit': unit,
        'base': base,
        'years': years,
        'rows': rows,
        'unparsed': unparsed,
    }


def compute_split_x(
    raw_page_data: list[list[dict[str, Any]]],
    ratio: float = 0.35,
) -> float:
    """Computes an X boundary separating the state column from numeric values."""
    state_right: float | None = None
    year_left: float | None = None
    for row in raw_page_data[:12]:
        for cell in row:
            text = cell.get('text', '').strip()
            if not text:
                continue
            if 'State/Union' in text:
                state_right = float(cell['left']) + float(cell['width'])
            first_tok = text.split()[0]
            if YEAR_RE.match(first_tok):
                cand_left = float(cell['left'])
                if year_left is None or cand_left < year_left:
                    year_left = cand_left
    if state_right is not None and year_left is not None and year_left > state_right:
        return round(state_right + (year_left - state_right) * ratio, 1)
    return 160.0


def _is_data_values_str(text: str, expected_count: int) -> bool:
    """Returns True if text contains exactly expected_count valid data values."""
    tokens = text.split()
    return len(tokens) == expected_count and all(
        VAL_RE.match(v) for v in tokens)


def _is_continuation_text(prev_text: str, next_text: str) -> bool:
    """Returns True if next_text clearly continues prev_text."""
    return (next_text[0].islower() or next_text.startswith(('&', '(', '-')) or
            bool(TRAILING_CONJUNCTION_RE.search(prev_text)))


def _next_row_starts_wrapped_state(
    body: Sequence[tuple[str, str, str]],
    body_fulls: Sequence[str],
    cand_idx: int,
    expected_count: int,
) -> bool:
    """Returns True if body[cand_idx] begins the next wrapped state row."""
    # Advance past any left-only lines that clearly continue body[cand_idx]
    # (e.g. a 2-above wrapped state like 'Dadra &' / 'Nagar Haveli' / values).
    last_name_idx = cand_idx
    while last_name_idx + 1 < len(body):
        nxt_left, nxt_right, nxt_full = body[last_name_idx + 1]
        if (nxt_left and not nxt_right and
                not nxt_full.startswith(FOOTER_PREFIXES) and
                not re.fullmatch(r'\d+', nxt_full) and
                _is_continuation_text(body[last_name_idx][0], nxt_left)):
            last_name_idx += 1
        else:
            break
    val_idx = last_name_idx + 1
    if val_idx >= len(body):
        return False
    after_left, after_right, after_full = body[val_idx]
    if (after_full.startswith(FOOTER_PREFIXES) or
            _is_trailing_page_number_line(body_fulls, val_idx)):
        return False
    if not _is_data_values_str(after_right, expected_count):
        return False
    if not after_left:
        if expected_count > 1:
            return True
        if TRAILING_CONJUNCTION_RE.search(body[last_name_idx][0]):
            return True
        if val_idx + 1 < len(body):
            third_left, third_right, third_full = body[val_idx + 1]
            if (third_left and not third_right and
                    not third_full.startswith(FOOTER_PREFIXES) and
                    not re.fullmatch(r'\d+', third_full) and
                (third_left[0].islower() or third_left.startswith(
                    ('&', '(', '-')))):
                return True
        return False
    return _is_continuation_text(body[last_name_idx][0], after_left)


def _extract_row_vertical_metrics(
    row: Sequence[dict[str, Any]],) -> tuple[float, float]:
    """Returns (center_y, height) across non-empty cells in a tabula row."""
    tops: list[float] = []
    bottoms: list[float] = []
    heights: list[float] = []
    for cell in row:
        if not cell.get('text', '').strip():
            continue
        top = float(cell.get('top', 0.0))
        height = float(cell.get('height', 0.0))
        tops.append(top)
        bottoms.append(top + height)
        if height > 0:
            heights.append(height)
    if not tops:
        return 0.0, 0.0
    center_y = (min(tops) + max(bottoms)) / 2.0
    height = statistics.median(heights) if heights else 0.0
    return center_y, height


def _parse_split_body_rows_by_coords(
    body_entries: Sequence[tuple[str, str, str, float, float]],
    expected_count: int,
) -> tuple[list[tuple[str, list[str]]], list[tuple[str, str]]]:
    """Groups wrapped state lines around value rows using vertical cell gaps."""
    body_fulls = [entry[2] for entry in body_entries]
    truncated: list[tuple[str, str, str, float, float]] = []
    for idx, entry in enumerate(body_entries):
        full = entry[2]
        if full.startswith(FOOTER_PREFIXES):
            break
        if re.fullmatch(r'\d+', full):
            if (expected_count > 1 or
                    _is_trailing_page_number_line(body_fulls, idx)):
                break
        truncated.append(entry)

    value_indices: list[int] = []
    unparsed: list[tuple[str, str]] = []
    left_only_indices: set[int] = set()
    for idx, (left, right, full, _, _) in enumerate(truncated):
        if right and _is_data_values_str(right, expected_count):
            value_indices.append(idx)
        elif right or re.fullmatch(r'\d+', full):
            unparsed.append((left, right))
        elif left:
            left_only_indices.add(idx)

    if not value_indices:
        for idx in sorted(left_only_indices):
            unparsed.append((truncated[idx][0], truncated[idx][1]))
        return [], unparsed

    heights = [entry[4] for entry in truncated if entry[4] > 0]
    median_height = statistics.median(heights) if heights else 10.0
    orphan_gap_threshold = 1.5 * median_height

    prefix_parts: list[list[str]] = [[] for _ in value_indices]
    suffix_parts: list[list[str]] = [[] for _ in value_indices]

    # Leading left-only lines before the first value row.
    first_val_idx = value_indices[0]
    leading_frags = [
        idx for idx in range(0, first_val_idx) if idx in left_only_indices
    ]
    if leading_frags:
        next_y = truncated[first_val_idx][3]
        attached_leading: list[str] = []
        orphan_leading: list[tuple[str, str]] = []
        attached = True
        for idx in reversed(leading_frags):
            cur_y = truncated[idx][3]
            if attached and (next_y - cur_y) <= orphan_gap_threshold:
                attached_leading.append(truncated[idx][0])
                next_y = cur_y
            else:
                attached = False
                orphan_leading.append((truncated[idx][0], truncated[idx][1]))
        prefix_parts[0].extend(reversed(attached_leading))
        unparsed.extend(reversed(orphan_leading))

    # Split left-only lines between consecutive value rows at the largest
    # vertical gap so wrapped lines attach to their nearest value row.
    for v_pos in range(len(value_indices) - 1):
        prev_idx = value_indices[v_pos]
        next_idx = value_indices[v_pos + 1]
        frags = [
            idx for idx in range(prev_idx + 1, next_idx)
            if idx in left_only_indices
        ]
        if not frags:
            continue

        ys = ([truncated[prev_idx][3]] + [truncated[i][3] for i in frags] +
              [truncated[next_idx][3]])
        gaps = [ys[j + 1] - ys[j] for j in range(len(ys) - 1)]

        prev_has_left = bool(truncated[prev_idx][0])
        next_has_left = bool(truncated[next_idx][0])
        max_gap = max(gaps)
        best_splits = [
            j for j, gap in enumerate(gaps) if abs(gap - max_gap) < 1e-6
        ]
        if len(best_splits) > 1:
            if prev_has_left and not next_has_left:
                split_idx = best_splits[0]
            elif next_has_left and not prev_has_left:
                split_idx = best_splits[-1]
            else:
                split_idx = best_splits[0]
        else:
            split_idx = best_splits[0]

        orphan_left: list[tuple[str, str]] = []
        prev_y = truncated[prev_idx][3]
        attached = True
        for idx in frags[:split_idx]:
            cur_y = truncated[idx][3]
            if attached and (cur_y - prev_y) <= orphan_gap_threshold:
                suffix_parts[v_pos].append(truncated[idx][0])
                prev_y = cur_y
            else:
                attached = False
                orphan_left.append((truncated[idx][0], truncated[idx][1]))

        attached_prefix: list[str] = []
        orphan_right: list[tuple[str, str]] = []
        next_y = truncated[next_idx][3]
        attached = True
        for idx in reversed(frags[split_idx:]):
            cur_y = truncated[idx][3]
            if attached and (next_y - cur_y) <= orphan_gap_threshold:
                attached_prefix.append(truncated[idx][0])
                next_y = cur_y
            else:
                attached = False
                orphan_right.append((truncated[idx][0], truncated[idx][1]))

        prefix_parts[v_pos + 1].extend(reversed(attached_prefix))
        unparsed.extend(orphan_left)
        unparsed.extend(reversed(orphan_right))

    # Trailing left-only lines after the last value row.
    last_v_pos = len(value_indices) - 1
    last_val_idx = value_indices[last_v_pos]
    trailing_frags = [
        idx for idx in range(last_val_idx + 1, len(truncated))
        if idx in left_only_indices
    ]
    if trailing_frags:
        prev_y = truncated[last_val_idx][3]
        attached = True
        for idx in trailing_frags:
            cur_y = truncated[idx][3]
            if attached and (cur_y - prev_y) <= orphan_gap_threshold:
                suffix_parts[last_v_pos].append(truncated[idx][0])
                prev_y = cur_y
            else:
                attached = False
                unparsed.append((truncated[idx][0], truncated[idx][1]))

    rows: list[tuple[str, list[str]]] = []
    for v_pos, val_idx in enumerate(value_indices):
        left, right, _, _, _ = truncated[val_idx]
        name_parts = list(prefix_parts[v_pos])
        if left:
            name_parts.append(left)
        name_parts.extend(suffix_parts[v_pos])
        state = ' '.join(name_parts)
        if state:
            rows.append((state, right.split()))
        else:
            unparsed.append((left, right))

    return rows, unparsed


def parse_split_body_rows(
    split_page_data: list[list[dict[str, Any]]],
    expected_years: Sequence[str],
) -> tuple[list[tuple[str, list[str]]], list[tuple[str, str]]]:
    """Parses body rows from a 2-column split tabula pass (state | values)."""
    lines: list[tuple[str, str, str, float, float]] = []
    for row in split_page_data:
        left = row[0].get('text', '').strip() if row else ''
        right = ' '.join(
            cell.get('text', '').strip()
            for cell in row[1:]
            if cell.get('text', '').strip())
        full = ' '.join(part for part in (left, right) if part)
        if full:
            center_y, height = _extract_row_vertical_metrics(row)
            lines.append((left, right, full, center_y, height))

    year_idx: int | None = None
    expected_list = list(expected_years)
    for idx, (_, right, full, _, _) in enumerate(lines[:12]):
        if right.split() == expected_list or full.split() == expected_list:
            year_idx = idx
            break
    if year_idx is None:
        raise RuntimeError(
            f'Could not locate year header {expected_list} in split page.')

    body_entries = lines[year_idx + 1:]
    # Prefer vertical cell-coordinate row-gap grouping whenever tabula JSON
    # carries distinct vertical coordinates (all real PDF extractions).
    if len({round(entry[3], 2) for entry in body_entries}) > 1:
        return _parse_split_body_rows_by_coords(body_entries,
                                                len(expected_list))

    # Fallback sequential parser for synthetic fixtures without vertical coords.
    body = [(left, right, full) for left, right, full, _, _ in body_entries]
    rows: list[tuple[str, list[str]]] = []
    unparsed: list[tuple[str, str]] = []
    body_fulls = [entry[2] for entry in body]
    idx = 0
    while idx < len(body):
        left, right, full = body[idx]
        if full.startswith(FOOTER_PREFIXES):
            break
        if re.fullmatch(r'\d+', full):
            if (len(expected_list) > 1 or
                    _is_trailing_page_number_line(body_fulls, idx)):
                break
            if left or not right:
                unparsed.append((left, right))
                idx += 1
                continue
        if (len(expected_list) == 1 and not left and right and
                _is_data_values_str(right, 1)):
            if (idx + 1 < len(body) and body[idx + 1][0] and
                    not body[idx + 1][1] and
                    not body[idx + 1][2].startswith(FOOTER_PREFIXES) and
                    not re.fullmatch(r'\d+', body[idx + 1][2])):
                vals_str = right
                name_parts: list[str] = []
                idx += 1
                while idx < len(body):
                    cand_left, cand_right, cand_full = body[idx]
                    if (cand_full.startswith(FOOTER_PREFIXES) or
                            re.fullmatch(r'\d+', cand_full)):
                        break
                    if cand_left and not cand_right:
                        if (name_parts and _next_row_starts_wrapped_state(
                                body, body_fulls, idx, len(expected_list))):
                            break
                        name_parts.append(cand_left)
                        idx += 1
                    else:
                        break
                state = ' '.join(name_parts)
                val_tokens = vals_str.split()
                if state and _is_data_values_str(vals_str, len(expected_list)):
                    rows.append((state, val_tokens))
                else:
                    unparsed.append((state, vals_str))
                continue
            unparsed.append((left, right))
            idx += 1
            continue
        if left and not right:
            # Wrapped state name spanning 2+ lines around its numeric row.
            name_parts = [left]
            vals_str = ''
            idx += 1
            while idx < len(body):
                next_left, next_right, next_full = body[idx]
                if (next_full.startswith(FOOTER_PREFIXES) or
                    (re.fullmatch(r'\d+', next_full) and
                     (len(expected_list) > 1 or bool(vals_str) or
                      _is_trailing_page_number_line(body_fulls, idx)))):
                    break
                if next_right and not vals_str:
                    vals_str = next_right
                    if next_left:
                        name_parts.append(next_left)
                    idx += 1
                    # Attach trailing state-name continuation lines when values
                    # appeared on a middle line (empty left), stopping before
                    # any line that begins the next wrapped state. After the
                    # first trailing line, only attach further lines that
                    # clearly continue the current state name.
                    if not next_left:
                        attached_trailing = False
                        while (idx < len(body) and body[idx][0] and
                               not body[idx][1] and
                               not body[idx][2].startswith(FOOTER_PREFIXES) and
                               not re.fullmatch(r'\d+', body[idx][2])):
                            if (attached_trailing and not _is_continuation_text(
                                    name_parts[-1], body[idx][0])):
                                break
                            if _next_row_starts_wrapped_state(
                                    body, body_fulls, idx, len(expected_list)):
                                break
                            name_parts.append(body[idx][0])
                            attached_trailing = True
                            idx += 1
                    break
                if next_left and not next_right:
                    name_parts.append(next_left)
                    idx += 1
                else:
                    break
            state = ' '.join(name_parts)
            val_tokens = vals_str.split()
            if _is_data_values_str(vals_str, len(expected_list)):
                rows.append((state, val_tokens))
            else:
                unparsed.append((state, vals_str))
        else:
            val_tokens = right.split()
            if left and _is_data_values_str(right, len(expected_list)):
                rows.append((left, val_tokens))
            else:
                unparsed.append((left, right))
            idx += 1

    return rows, unparsed


def _parse_numeric_cell(value_str: str) -> str | int | float:
    """Converts Indian comma-formatted numbers while keeping '-' placeholders."""
    if value_str == '-':
        return '-'
    cleaned = value_str.replace(',', '')
    number = float(cleaned)
    if abs(number - round(number)) < 1e-6:
        return int(round(number))
    return number


def write_table_xlsx(
    table_num: int,
    page_entries: Sequence[tuple[int, dict[str, Any]]],
    out_dir: str,
) -> str:
    """Writes one multi-page SDP table to an .xlsx file matching RBI layout."""
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)

    first_parsed = page_entries[0][1]
    clean_subtitle = CONTINUATION_SUFFIX_RE.sub(
        '', first_parsed['subtitle']).strip()
    raw_name = f"{first_parsed['title']} {clean_subtitle}".replace(':', '')
    filename = f'{sanitize_filename(raw_name)}.xlsx'

    for idx, (_, parsed) in enumerate(page_entries):
        sheet_suffix = (ROMAN_NUMERALS[idx]
                        if idx < len(ROMAN_NUMERALS) else str(idx + 1))
        sheet = workbook.create_sheet(title=f'T_{table_num}({sheet_suffix})')
        sheet.append([])
        sheet.append([None, parsed['title']])
        sheet.append([None, parsed['subtitle']])
        sheet.append([None, parsed['unit']])
        sheet.append([None, 'State/Union Territory', parsed['base']])
        sheet.append([None, None] + list(parsed['years']))
        for state, val_tokens in parsed['rows']:
            converted = [_parse_numeric_cell(v) for v in val_tokens]
            sheet.append([None, state] + converted)

    out_path = os.path.join(out_dir, filename)
    fd, tmp_path = tempfile.mkstemp(dir=out_dir, suffix='.xlsx.tmp')
    os.close(fd)
    try:
        workbook.save(tmp_path)
        os.replace(tmp_path, out_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    return out_path


def _get_pdf_page_count(pdf_path: str) -> int | None:
    """Returns total page count of pdf_path via pypdf or pdfinfo, or None."""
    if not os.path.isfile(pdf_path):
        return None
    try:
        import pypdf

        reader = pypdf.PdfReader(pdf_path)
        return len(reader.pages)
    except ImportError:
        pass
    except Exception as exc:  # pylint: disable=broad-except
        logging.warning('pypdf failed to read page count for %s: %s', pdf_path,
                        exc)
    pdfinfo_bin = shutil.which('pdfinfo')
    if pdfinfo_bin:
        try:
            proc = subprocess.run(
                [pdfinfo_bin, pdf_path],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
            match = re.search(r'^Pages:\s+(\d+)\s*$', proc.stdout, re.MULTILINE)
            if match:
                return int(match.group(1))
        except (OSError, subprocess.SubprocessError) as exc:
            logging.warning('pdfinfo failed for %s: %s', pdf_path, exc)
    return None


def _find_pdf_page_offset(
    tabula_module: Any,
    pdf_path: str,
    first_table_num: int,
    first_printed_page: int,
    total_pdf_pages: int | None = None,
) -> int:
    """Finds (pdf_page - printed_page) by locating the first SDP table header."""
    start_probe = max(1, first_printed_page)
    end_probe = first_printed_page + 40
    if total_pdf_pages is not None:
        end_probe = min(end_probe, total_pdf_pages)
    if end_probe < start_probe:
        raise RuntimeError(
            f'PDF {pdf_path} has only {total_pdf_pages} pages; cannot probe '
            f'from page {start_probe} for TABLE {first_table_num}')
    probe_pages = tabula_module.read_pdf(
        pdf_path,
        pages=f'{start_probe}-{end_probe}',
        stream=True,
        guess=False,
        output_format='json',
    )
    pattern = re.compile(rf'^TABLE\s+{first_table_num}\s*:', re.IGNORECASE)
    for pdf_page, page in enumerate(probe_pages, start=start_probe):
        for line in _flatten_page_rows(page.get('data', []))[:4]:
            if pattern.match(line):
                return pdf_page - first_printed_page
    raise RuntimeError(f'Could not locate TABLE {first_table_num} in PDF pages '
                       f'{start_probe}-{end_probe} of {pdf_path}')


def _is_trailing_section_divider_or_blank(
    page_data: list[list[dict[str, Any]]],) -> bool:
    """Returns True if a page is blank or a standalone section title divider."""
    lines = _flatten_page_rows(page_data)
    if not lines:
        return True
    if len(lines) == 1:
        heading = lines[0].strip()
        upper = heading.upper()
        if (SECTION_HEADING_RE.fullmatch(heading) and
                not any(w in upper for w in TOC_NON_SECTION_WORDS)):
            return True
    return False


def _build_expected_table_page_map(
    toc_tables: Sequence[tuple[int, int]],
    next_section_printed: int | None,
    offset: int,
    end_pdf: int,
) -> tuple[dict[int, int], dict[int, int]]:
    """Maps each PDF page in the SDP span to its expected table number."""
    expected_table_by_pdf_page: dict[int, int] = {}
    expected_pages_per_table: dict[int, int] = {}
    for idx, (tnum, printed_start) in enumerate(toc_tables):
        table_start_pdf = printed_start + offset
        if idx + 1 < len(toc_tables):
            next_printed = toc_tables[idx + 1][1]
            if next_printed <= printed_start:
                raise RuntimeError(
                    f'Non-increasing TOC printed pages: Table {tnum} '
                    f'({printed_start}) followed by Table '
                    f'{toc_tables[idx + 1][0]} ({next_printed})')
            table_end_pdf = next_printed - 1 + offset
        else:
            if (next_section_printed is not None and
                    next_section_printed <= printed_start):
                raise RuntimeError(
                    f'Next section printed page ({next_section_printed}) '
                    f'does not follow last SDP Table {tnum} ({printed_start})')
            table_end_pdf = end_pdf
        expected_pages_per_table[tnum] = table_end_pdf - table_start_pdf + 1
        for pno in range(table_start_pdf, table_end_pdf + 1):
            expected_table_by_pdf_page[pno] = tnum
    return expected_table_by_pdf_page, expected_pages_per_table


def extract_sdp_tables_from_pdf(pdf_path: str, output_dir: str) -> list[str]:
    """Extracts all STATE DOMESTIC PRODUCT tables from the RBI Handbook PDF."""
    import tabula  # Imported lazily so primary Excel mode does not require it.

    total_pdf_pages = _get_pdf_page_count(pdf_path)
    toc_end = min(20, total_pdf_pages) if total_pdf_pages is not None else 20
    logging.info('Reading Table of Contents from %s (pages 1-%d)', pdf_path,
                 toc_end)
    toc_pages = tabula.read_pdf(
        pdf_path,
        pages=f'1-{toc_end}',
        stream=True,
        guess=False,
        output_format='json',
    )
    toc_tables, next_section_printed = parse_toc_sdp_tables(toc_pages)
    if not toc_tables:
        raise RuntimeError(
            f'No {SDP_SECTION_KEYWORD} tables found in TOC of {pdf_path}')

    expected_tnums = {tnum for tnum, _ in toc_tables}
    first_tnum, first_printed = toc_tables[0]
    last_tnum, last_printed = toc_tables[-1]
    offset = _find_pdf_page_offset(
        tabula,
        pdf_path,
        first_tnum,
        first_printed,
        total_pdf_pages=total_pdf_pages,
    )
    start_pdf = first_printed + offset
    if next_section_printed is not None:
        end_pdf = (next_section_printed - 1) + offset
    else:
        end_pdf = last_printed + offset + 4
        if total_pdf_pages is not None:
            end_pdf = min(end_pdf, total_pdf_pages)
    if end_pdf < start_pdf:
        raise RuntimeError(
            f'Invalid PDF page range {start_pdf}-{end_pdf} for {pdf_path}')
    expected_table_by_pdf_page, expected_pages_per_table = (
        _build_expected_table_page_map(toc_tables, next_section_printed, offset,
                                       end_pdf))
    logging.info(
        'Discovered %d SDP tables (%d..%d) in TOC; extracting PDF pages %d-%d '
        '(offset=%d)',
        len(toc_tables),
        min(expected_tnums),
        max(expected_tnums),
        start_pdf,
        end_pdf,
        offset,
    )

    pages = tabula.read_pdf(
        pdf_path,
        pages=f'{start_pdf}-{end_pdf}',
        stream=True,
        guess=False,
        output_format='json',
    )
    expected_total_pages = end_pdf - start_pdf + 1
    if next_section_printed is not None:
        if len(pages) != expected_total_pages:
            raise RuntimeError(
                f'PDF page extraction count mismatch for {pdf_path}: '
                f'requested {expected_total_pages} pages '
                f'({start_pdf}-{end_pdf}), got {len(pages)}')
    else:
        min_expected_pages = (last_printed + offset) - start_pdf + 1
        if len(pages) < min_expected_pages or len(pages) > expected_total_pages:
            raise RuntimeError(
                f'PDF page extraction count mismatch for {pdf_path}: '
                f'expected between {min_expected_pages} and '
                f'{expected_total_pages} pages ({start_pdf}-{end_pdf}), '
                f'got {len(pages)}')
        expected_pages_per_table[last_tnum] = ((start_pdf + len(pages) - 1) -
                                               (last_printed + offset) + 1)

    last_table_start_pdf = last_printed + offset
    saw_trailing_divider = False
    extracted: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    retry_pages: list[tuple[int, list[list[dict[str, Any]]], dict[str,
                                                                  Any]]] = []
    for pno, page in zip(range(start_pdf, start_pdf + len(pages)), pages):
        raw_data = page.get('data', [])
        expected_tnum = expected_table_by_pdf_page[pno]
        parsed = parse_pdf_table_page(raw_data)
        if not parsed:
            if (expected_tnum == last_tnum and pno > last_table_start_pdf and
                    _is_trailing_section_divider_or_blank(raw_data)):
                saw_trailing_divider = True
                expected_pages_per_table[last_tnum] -= 1
                continue
            raise RuntimeError(
                f'Failed to parse PDF page {pno} (expected Table '
                f'{expected_tnum}) in {pdf_path}')
        if saw_trailing_divider:
            raise RuntimeError(
                f'Unexpected Table {parsed["table_num"]} on PDF page {pno} '
                f'after trailing section divider in {pdf_path}')
        if parsed['table_num'] != expected_tnum:
            raise RuntimeError(
                f'PDF page {pno} parsed as Table {parsed["table_num"]}, '
                f'expected Table {expected_tnum} in {pdf_path}')
        if parsed['unparsed']:
            retry_pages.append((pno, raw_data, parsed))
        else:
            extracted.setdefault(parsed['table_num'], []).append((pno, parsed))

    for pno, raw_data, parsed in retry_pages:
        solved = False
        tried_split_x: set[float] = set()
        attempt_errors: list[str] = []
        for ratio in SPLIT_X_RATIOS:
            split_x = compute_split_x(raw_data, ratio=ratio)
            if split_x in tried_split_x:
                continue
            tried_split_x.add(split_x)
            retry_result = tabula.read_pdf(
                pdf_path,
                pages=str(pno),
                stream=True,
                guess=False,
                columns=[split_x],
                output_format='json',
            )
            if not retry_result:
                attempt_errors.append(f'split_x={split_x:.1f}: empty result')
                continue
            try:
                rows, unparsed = parse_split_body_rows(
                    retry_result[0].get('data', []), parsed['years'])
            except RuntimeError as exc:
                logging.warning(
                    'Split pass failed on PDF page %d (Table %d) at '
                    'split_x=%.1f: %s',
                    pno,
                    parsed['table_num'],
                    split_x,
                    exc,
                )
                attempt_errors.append(f'split_x={split_x:.1f}: {exc}')
                continue
            if rows and not unparsed:
                logging.info(
                    'Resolved wrapped rows on PDF page %d (Table %d) using '
                    'split_x=%.1f (%d rows)',
                    pno,
                    parsed['table_num'],
                    split_x,
                    len(rows),
                )
                parsed['rows'] = rows
                parsed['unparsed'] = []
                extracted.setdefault(parsed['table_num'], []).append(
                    (pno, parsed))
                solved = True
                break
            attempt_errors.append(f'split_x={split_x:.1f}: unparsed={unparsed}')
        if not solved:
            raise RuntimeError(
                f'Failed to parse wrapped rows on PDF page {pno} '
                f'(Table {parsed["table_num"]}): ' + '; '.join(attempt_errors))

    missing_tables = sorted(expected_tnums - set(extracted))
    if missing_tables:
        raise RuntimeError(
            f'Incomplete PDF extraction from {pdf_path}: missing SDP table(s) '
            f'{missing_tables} (expected {len(expected_tnums)}, '
            f'extracted {len(extracted)})')

    for tnum, expected_count in sorted(expected_pages_per_table.items()):
        actual_count = len(extracted.get(tnum, []))
        if actual_count != expected_count:
            raise RuntimeError(
                f'Incomplete PDF extraction for Table {tnum} in {pdf_path}: '
                f'expected {expected_count} page(s), extracted {actual_count}')

    os.makedirs(output_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_dir) as staged_dir:
        for tnum in sorted(extracted):
            page_entries = sorted(extracted[tnum], key=lambda item: item[0])
            seen_years: set[str] = set()
            for pno, parsed in page_entries:
                if not parsed['rows']:
                    raise RuntimeError(
                        f'Table {tnum} page {pno} produced 0 data rows.')
                overlap = seen_years.intersection(parsed['years'])
                if overlap:
                    raise RuntimeError(
                        f'Table {tnum} page {pno} has duplicate year columns: '
                        f'{sorted(overlap)}')
                seen_years.update(parsed['years'])
            write_table_xlsx(tnum, page_entries, staged_dir)
        return _publish_xlsx_directory(staged_dir, output_dir)


def preprocess_state_tables(
    config_path: str = DEFAULT_CONFIG_PATH,
    input_dir_override: str = '',
    output_dir_override: str = '',
    pdf_path_override: str = '',
) -> list[str]:
    """Converts a downloaded Handbook PDF into .xlsx workbooks if present.

    If direct .xlsx tables were already downloaded (no PDF present), verifies
    and returns them unchanged.
    """
    with open(config_path, 'r', encoding='utf-8') as config_file:
        config = json.load(config_file)

    if input_dir_override:
        input_dir = input_dir_override
    else:
        raw_dir = config['download_dir']
        input_dir = (raw_dir if os.path.isabs(raw_dir) else os.path.join(
            SCRIPT_DIR, raw_dir))
    output_dir = output_dir_override or input_dir

    if pdf_path_override:
        pdf_path = pdf_path_override
    else:
        if not os.path.isdir(input_dir):
            raise RuntimeError(f'Input directory does not exist: {input_dir}')
        pdf_files = sorted(
            os.path.join(input_dir, name)
            for name in os.listdir(input_dir)
            if name.lower().endswith('.pdf') and
            os.path.isfile(os.path.join(input_dir, name)))
        if not pdf_files:
            existing_xlsx = sorted(
                os.path.join(input_dir, name)
                for name in os.listdir(input_dir)
                if name.lower().endswith('.xlsx') and
                os.path.isfile(os.path.join(input_dir, name)))
            if not existing_xlsx:
                raise RuntimeError(
                    f'Neither Handbook PDF nor direct .xlsx files found in '
                    f'{input_dir}')
            if os.path.abspath(input_dir) != os.path.abspath(output_dir):
                os.makedirs(output_dir, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=output_dir) as staged_dir:
                    for src_path in existing_xlsx:
                        shutil.copy2(
                            src_path,
                            os.path.join(staged_dir,
                                         os.path.basename(src_path)))
                    published = _publish_xlsx_directory(staged_dir, output_dir)
                logging.info(
                    'No Handbook PDF in %s; published %d directly downloaded '
                    '.xlsx table(s) from %s to %s.',
                    input_dir,
                    len(published),
                    input_dir,
                    output_dir,
                )
                return published
            logging.info(
                'No Handbook PDF in %s; keeping %d directly downloaded .xlsx '
                'table(s) in %s.',
                input_dir,
                len(existing_xlsx),
                output_dir,
            )
            return existing_xlsx
        if len(pdf_files) > 1:
            pdf_files.sort(key=os.path.getmtime)
            logging.warning(
                'Multiple PDFs found in %s (%s); using most recent: %s',
                input_dir,
                pdf_files,
                pdf_files[-1],
            )
        pdf_path = pdf_files[-1]

    published = extract_sdp_tables_from_pdf(pdf_path, output_dir)
    logging.info(
        'Extracted and published %d SDP Excel table(s) from %s to %s',
        len(published),
        pdf_path,
        output_dir,
    )
    return published


def main(argv: Sequence[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError('Unexpected positional arguments.')
    preprocess_state_tables(
        config_path=flags.FLAGS.config_file,
        input_dir_override=flags.FLAGS.input_dir,
        output_dir_override=flags.FLAGS.output_dir,
        pdf_path_override=flags.FLAGS.pdf_path,
    )
    logging.info('Preprocessing completed successfully.')


if __name__ == '__main__':
    _define_flags()
    app.run(main)
