# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Preprocesses RBI Handbook State-wise Life Expectancy files into tidy CSV.

Why preprocessing is required outside stat_var_processor ([rule-svp-no-preprocess]):
1. RBI currently publishes "Table 7: State-wise Life Expectancy" exclusively as
   a multi-page PDF with 4 five-year rolling period blocks per page and
   repeated Male/Female/Total subheaders; stat_var_processor cannot read PDF
   tables natively.
2. Both the PDF and Excel layouts represent rolling 5-year SRS periods as
   merged multi-column headers (e.g. "1993-97", "1996-2000", "2020-24") above
   gender subheaders ("Male", "Female", "Total"). Unpivoting the two-level
   header and resolving both YYYY-YY (including century rollovers like 1996-00)
   and YYYY-YYYY period strings into canonical 4-digit end years (OBS_Year)
   keeps downstream stat_var_processor mapping simple and schema-compatible.

Reads the unmodified raw .xlsx or .pdf file from source_files/ and atomically
writes input_files/India_LifeExpectancy_input.csv.

How to run:
    python3 preprocess.py
"""

from collections.abc import Sequence
import csv
import json
import os
import re
import tempfile
from typing import Any

from absl import app
from absl import flags
from absl import logging
import openpyxl

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, 'config.json')

OUTPUT_COLUMNS = (
    'Country',
    'State/UT',
    'Time period',
    'OBS_Year',
    'Gender',
    'Life expectancy in years',
)

VALID_GENDERS = ('Male', 'Female', 'Total')
GENDER_CANONICAL = {g.lower(): g for g in VALID_GENDERS}

PERIOD_TOKEN_RE = re.compile(r'\b(\d{4}\s*[-–—]\s*(?:\d{4}|\d{2}))\b')
PERIOD_EXACT_RE = re.compile(r'^(\d{4})\s*[-–—]\s*(\d{4}|\d{2})$')
VALUE_TOKEN_RE = re.compile(r'^(?:-|\.\.|NA|N\.?A\.?|\d+(?:\.\d+)?)$',
                            re.IGNORECASE)
NUMERIC_VALUE_RE = re.compile(r'^\d+(?:\.\d+)?$')
MISSING_PLACEHOLDERS = frozenset({'', '-', '--', '..', '...', 'na', 'n.a.'})

TABLE_TITLE_KEYWORD = 'LIFE EXPECTANCY'
FOOTER_PREFIXES = (
    'note',
    'source',
    '-:',
    '- :',
    '(continued)',
    '(concld.)',
    '*: ',
)


def _define_flags() -> None:
    """Defines command-line flags for the preprocessing script."""
    flags.DEFINE_string(
        'config_file',
        DEFAULT_CONFIG_PATH,
        'Path to JSON config file containing source_dir, input_dir, and '
        'output_filename.',
    )
    flags.DEFINE_string(
        'source_dir',
        '',
        'Optional override for directory containing downloaded raw RBI '
        'source files (.xlsx or .pdf).',
    )
    flags.DEFINE_string(
        'output_csv',
        '',
        'Optional override for output CSV file path.',
    )


def _normalize_whitespace(text: str) -> str:
    """Collapses internal whitespace and normalizes non-breaking spaces."""
    return re.sub(r'\s+', ' ', text.replace('\xa0', ' ')).strip()


def normalize_period_str(period: str) -> str:
    """Normalizes dashes and whitespace in a period string like '1993-97'."""
    match = PERIOD_EXACT_RE.match(_normalize_whitespace(period))
    if not match:
        raise ValueError(f'Invalid rolling period format: {period!r}')
    return f'{match.group(1)}-{match.group(2)}'


def parse_period_end_year(period: str) -> int:
    """Resolves a rolling 5-year SRS period string to its 4-digit end year.

    Handles both 2-digit and 4-digit end years as well as century rollovers
    (e.g. '1993-97' -> 1997, '1996-00' -> 2000, '1996-2000' -> 2000,
    '2020-24' -> 2024, '2020-2024' -> 2024).

    Raises:
        ValueError: If period does not match YYYY-YY / YYYY-YYYY or does not
            represent a 4-year span (5-year inclusive SRS window).
    """
    match = PERIOD_EXACT_RE.match(_normalize_whitespace(period))
    if not match:
        raise ValueError(f'Invalid rolling period format: {period!r}')

    start_year = int(match.group(1))
    end_part = match.group(2)
    if len(end_part) == 2:
        century = (start_year // 100) * 100
        end_year = century + int(end_part)
        if end_year < start_year:
            end_year += 100
    else:
        end_year = int(end_part)

    if end_year - start_year != 4:
        raise ValueError(
            f'Expected 4-year SRS period span (P4Y), got {period!r} '
            f'({start_year} to {end_year})')
    return end_year


def _clean_value(raw_value: Any) -> str:
    """Normalizes a numeric cell or maps source missing placeholders to ''."""
    if raw_value is None:
        return ''
    text = _normalize_whitespace(str(raw_value)).replace(',', '')
    if text.lower() in MISSING_PLACEHOLDERS:
        return ''
    if not NUMERIC_VALUE_RE.match(text):
        raise ValueError(f'Unexpected non-numeric value cell: {raw_value!r}')
    # Preserve clean decimal formatting while rejecting NaN/negative/out-of-range
    num = float(text)
    if num <= 0 or num > 150:
        raise ValueError(
            f'Life expectancy value out of plausible range (0, 150]: {text!r}')
    return text


def _is_footer_line(line: str) -> bool:
    """Returns True if line marks table footnotes, source citation, or end."""
    lower = line.strip().lower()
    return any(lower.startswith(prefix) for prefix in FOOTER_PREFIXES)


def _is_column_number_line(tokens: list[str]) -> bool:
    """Returns True if every token on the line is a plain integer (col nums)."""
    return bool(tokens) and all(token.isdigit() for token in tokens)


def _is_state_header_line(line: str) -> bool:
    """Returns True for the table header row containing 'State/Union Territory'."""
    upper = _normalize_whitespace(line).upper()
    return 'STATE' in upper and ('TERRITORY' in upper or 'MALE' in upper)


def parse_pdf_page_texts(page_texts: Sequence[str]) -> list[dict[str, Any]]:
    """Parses RBI Table 7 State-wise Life Expectancy pages into tidy records.

    Works on both standalone Table 7 PDFs and full combined Handbook PDFs by
    selecting pages whose header block names LIFE EXPECTANCY and contains both
    a rolling-period header row and a Male/Female/Total subheader row.

    Args:
        page_texts: Sequence of layout-extracted page strings.

    Returns:
        List of row dicts with keys matching OUTPUT_COLUMNS.

    Raises:
        RuntimeError: If no Life Expectancy data pages are parsed, if duplicate
            (State/UT, Time period, Gender) entries occur, or if a data row
            fails column-count validation.
    """
    records: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    parsed_pages = 0

    for page_idx, page_text in enumerate(page_texts, start=1):
        lines = [line for line in page_text.splitlines() if line.strip()]
        if not lines:
            continue

        # Identify Life Expectancy table pages (skip TOC / unrelated tables).
        header_window = ' '.join(lines[:4]).upper()
        if TABLE_TITLE_KEYWORD not in header_window:
            continue

        periods: list[str] = []
        genders: list[str] = []
        data_start_idx = 0

        for idx, line in enumerate(lines):
            if _is_footer_line(line):
                break
            if not periods:
                found_periods = PERIOD_TOKEN_RE.findall(line)
                if found_periods and 'TABLE' not in line.upper():
                    valid_periods: list[str] = []
                    for candidate in found_periods:
                        try:
                            norm = normalize_period_str(candidate)
                            parse_period_end_year(norm)
                            valid_periods.append(norm)
                        except ValueError:
                            valid_periods = []
                            break
                    if valid_periods:
                        periods = valid_periods
                        continue
            elif not genders:
                matched_genders = [
                    GENDER_CANONICAL[tok.lower()]
                    for tok in line.split()
                    if tok.lower() in GENDER_CANONICAL
                ]
                if len(matched_genders) == 3 * len(periods):
                    genders = matched_genders
                    data_start_idx = idx + 1
                    break

        if not periods or not genders:
            # A TOC page in a combined Handbook mentions the table title but
            # has no period/gender header block; skip it safely.
            continue

        period_end_years = [
            (period, parse_period_end_year(period)) for period in periods
        ]
        num_cols = len(genders)
        page_row_count = 0
        pending_state_prefix = ''

        for line in lines[data_start_idx:]:
            stripped = _normalize_whitespace(line)
            if not stripped:
                continue
            if _is_footer_line(stripped):
                break
            if _is_state_header_line(stripped):
                continue

            tokens = stripped.split()
            if _is_column_number_line(tokens):
                continue

            if len(tokens) > num_cols:
                val_tokens = tokens[-num_cols:]
                if all(VALUE_TOKEN_RE.match(t) for t in val_tokens):
                    state_name = ' '.join(tokens[:-num_cols]).strip()
                    if pending_state_prefix:
                        state_name = f'{pending_state_prefix} {state_name}'
                        pending_state_prefix = ''
                    state_name = _normalize_whitespace(state_name)

                    for col_idx, raw_val in enumerate(val_tokens):
                        period_str, obs_year = period_end_years[col_idx // 3]
                        gender = genders[col_idx]
                        key = (state_name.lower(), period_str, gender)
                        if key in seen_keys:
                            raise RuntimeError(
                                f'Duplicate entry on page {page_idx}: '
                                f'state={state_name!r}, period={period_str!r}, '
                                f'gender={gender!r}')
                        seen_keys.add(key)
                        records.append({
                            'Country': 'India',
                            'State/UT': state_name,
                            'Time period': period_str,
                            'OBS_Year': obs_year,
                            'Gender': gender,
                            'Life expectancy in years': _clean_value(raw_val),
                        })
                    page_row_count += 1
                    continue

            # Handle a wrapped state name line (pure text, no numeric tokens).
            if not any(VALUE_TOKEN_RE.match(t) for t in tokens):
                pending_state_prefix = (f'{pending_state_prefix} {stripped}'
                                        if pending_state_prefix else stripped)
                continue

            raise RuntimeError(
                f'Unparseable data row on PDF page {page_idx} '
                f'(expected {num_cols} value columns): {stripped!r}')

        if page_row_count == 0:
            raise RuntimeError(
                f'Life Expectancy header found on PDF page {page_idx} '
                f'(periods={periods}), but 0 data rows were parsed.')
        parsed_pages += 1

    if parsed_pages == 0 or not records:
        raise RuntimeError(
            'No State-wise Life Expectancy table pages found in PDF.')

    non_empty = sum(1 for r in records if r['Life expectancy in years'] != '')
    if non_empty == 0:
        raise RuntimeError(
            'Parsed Life Expectancy PDF rows contained zero numeric values.')

    logging.info(
        'Parsed %d PDF page(s): %d rows (%d non-empty observations).',
        parsed_pages,
        len(records),
        non_empty,
    )
    return records


def extract_pdf_page_texts(pdf_path: str) -> list[str]:
    """Extracts layout-preserved text for every page of pdf_path via pypdf."""
    try:
        import pypdf
    except ImportError as exc:
        raise ImportError(
            'pypdf is required to parse RBI Life Expectancy PDFs. '
            'Install dependencies via: pip install -r '
            'statvar_imports/india_ndap/ndap/requirements.txt') from exc

    reader = pypdf.PdfReader(pdf_path)
    return [
        page.extract_text(extraction_mode='layout') or ''
        for page in reader.pages
    ]


def parse_excel_file(xlsx_path: str) -> list[dict[str, Any]]:
    """Parses an RBI State-wise Life Expectancy Excel (.xlsx) workbook.

    Supports both single-sheet and multi-sheet RBI Handbook Excel layouts where
    a period header row ('YYYY-YY' or 'YYYY-YYYY') sits above a 'Male'/'Female'/
    'Total' subheader row.
    """
    workbook = openpyxl.load_workbook(xlsx_path, data_only=True)
    records: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    try:
        for sheet in workbook.worksheets:
            rows = list(sheet.iter_rows(values_only=True))
            if not rows:
                continue

            period_row_idx: int | None = None
            gender_row_idx: int | None = None
            col_specs: list[tuple[int, str, int, str]] = []

            for r_idx, row in enumerate(rows[:20]):
                cells = [
                    _normalize_whitespace(str(c)) if c is not None else ''
                    for c in row
                ]
                period_cols: list[tuple[int, str, int]] = []
                for c_idx, cell in enumerate(cells):
                    if PERIOD_EXACT_RE.match(cell):
                        try:
                            norm_p = normalize_period_str(cell)
                            end_yr = parse_period_end_year(norm_p)
                            period_cols.append((c_idx, norm_p, end_yr))
                        except ValueError:
                            continue
                if period_cols:
                    for offset in (1, 2):
                        if r_idx + offset >= len(rows):
                            break
                        next_cells = [
                            _normalize_whitespace(str(c))
                            if c is not None else ''
                            for c in rows[r_idx + offset]
                        ]
                        specs: list[tuple[int, str, int, str]] = []
                        for p_idx, (start_col, p_str,
                                    obs_year) in enumerate(period_cols):
                            next_start = (period_cols[p_idx + 1][0] if p_idx +
                                          1 < len(period_cols) else
                                          len(next_cells))
                            block_end = min(next_start, start_col + 3)
                            block_genders = []
                            for c_idx in range(start_col, block_end):
                                low = next_cells[c_idx].lower()
                                if low in GENDER_CANONICAL:
                                    block_genders.append(
                                        (c_idx, p_str, obs_year,
                                         GENDER_CANONICAL[low]))
                            if len(block_genders) == 3:
                                specs.extend(block_genders)
                        if specs:
                            period_row_idx = r_idx
                            gender_row_idx = r_idx + offset
                            col_specs = specs
                            break
                    if col_specs:
                        break

            if period_row_idx is None or gender_row_idx is None or not col_specs:
                continue

            first_val_col = col_specs[0][0]
            for row in rows[gender_row_idx + 1:]:
                label_cells = [
                    _normalize_whitespace(str(c))
                    for c in row[:first_val_col]
                    if c is not None and _normalize_whitespace(str(c))
                ]
                if not label_cells:
                    continue
                state_name = label_cells[-1]
                if _is_footer_line(state_name) or _is_state_header_line(
                        state_name):
                    if _is_footer_line(state_name):
                        break
                    continue
                if state_name.isdigit():
                    continue

                # Skip column-number row if all data cells are sequential ints
                # and no state name is present; already handled by label check,
                # also guard against '1' in label column.
                for c_idx, p_str, obs_year, gender in col_specs:
                    raw_val = row[c_idx] if c_idx < len(row) else None
                    key = (state_name.lower(), p_str, gender)
                    if key in seen_keys:
                        raise RuntimeError(
                            f'Duplicate entry in sheet {sheet.title!r}: '
                            f'state={state_name!r}, period={p_str!r}, '
                            f'gender={gender!r}')
                    seen_keys.add(key)
                    records.append({
                        'Country': 'India',
                        'State/UT': state_name,
                        'Time period': p_str,
                        'OBS_Year': obs_year,
                        'Gender': gender,
                        'Life expectancy in years': _clean_value(raw_val),
                    })
    finally:
        workbook.close()

    if not records:
        raise RuntimeError(
            f'No State-wise Life Expectancy table data found in {xlsx_path}')

    non_empty = sum(1 for r in records if r['Life expectancy in years'] != '')
    if non_empty == 0:
        raise RuntimeError(
            f'Parsed Excel rows from {xlsx_path} contained zero numeric values.'
        )

    logging.info(
        'Parsed Excel %s: %d rows (%d non-empty observations).',
        xlsx_path,
        len(records),
        non_empty,
    )
    return records


def _discover_source_file(source_dir: str) -> tuple[str, str]:
    """Finds the single downloaded .xlsx or .pdf file inside source_dir."""
    if not os.path.isdir(source_dir):
        raise FileNotFoundError(
            f'Source directory does not exist: {source_dir}')

    xlsx_files = sorted(
        f for f in os.listdir(source_dir) if f.lower().endswith('.xlsx'))
    if xlsx_files:
        if len(xlsx_files) > 1:
            raise RuntimeError(
                f'Expected 1 .xlsx file in {source_dir}, found: {xlsx_files}')
        return ('xlsx', os.path.join(source_dir, xlsx_files[0]))

    pdf_files = sorted(
        f for f in os.listdir(source_dir) if f.lower().endswith('.pdf'))
    if pdf_files:
        if len(pdf_files) > 1:
            raise RuntimeError(
                f'Expected 1 .pdf file in {source_dir}, found: {pdf_files}')
        return ('pdf', os.path.join(source_dir, pdf_files[0]))

    raise FileNotFoundError(
        f'No .xlsx or .pdf source file found in {source_dir}. '
        'Run download_script.py first.')


def _write_csv_atomically(
    output_csv: str,
    records: Sequence[dict[str, Any]],
) -> None:
    """Atomically writes sorted tidy records to output_csv."""
    gender_order = {'Female': 0, 'Male': 1, 'Total': 2}
    sorted_records = sorted(
        records,
        key=lambda r: (
            r['State/UT'].lower(),
            int(r['OBS_Year']),
            gender_order.get(r['Gender'], 99),
        ),
    )

    parent_dir = os.path.dirname(os.path.abspath(output_csv))
    os.makedirs(parent_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent_dir, suffix='.csv.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as tmp_file:
            writer = csv.DictWriter(tmp_file, fieldnames=OUTPUT_COLUMNS)
            writer.writeheader()
            writer.writerows(sorted_records)
        os.replace(tmp_path, output_csv)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _resolve_dir(raw_dir: str) -> str:
    """Resolves a config directory path relative to SCRIPT_DIR."""
    return raw_dir if os.path.isabs(raw_dir) else os.path.join(
        SCRIPT_DIR, raw_dir)


def preprocess_life_expectancy(
    config_path: str = DEFAULT_CONFIG_PATH,
    source_dir_override: str = '',
    output_csv_override: str = '',
) -> str:
    """Converts downloaded RBI source file into India_LifeExpectancy_input.csv.

    Args:
        config_path: Path to JSON config with source_dir, input_dir, and
            output_filename.
        source_dir_override: Optional override for directory containing raw
            source files.
        output_csv_override: Optional override for destination CSV path.

    Returns:
        Absolute path to the written CSV file.
    """
    with open(config_path, 'r', encoding='utf-8') as config_file:
        config = json.load(config_file)

    source_dir = (source_dir_override if source_dir_override else _resolve_dir(
        config['source_dir']))
    if output_csv_override:
        output_csv = output_csv_override
    else:
        input_dir = _resolve_dir(config['input_dir'])
        output_csv = os.path.join(input_dir, config['output_filename'])

    mode, source_path = _discover_source_file(source_dir)
    logging.info('Preprocessing RBI source (%s): %s', mode, source_path)

    if mode == 'xlsx':
        records = parse_excel_file(source_path)
    else:
        page_texts = extract_pdf_page_texts(source_path)
        records = parse_pdf_page_texts(page_texts)

    _write_csv_atomically(output_csv, records)
    years = sorted({int(r['OBS_Year']) for r in records})
    states = sorted({r['State/UT'] for r in records})
    non_empty = sum(1 for r in records if r['Life expectancy in years'] != '')
    logging.info(
        'Wrote %s: %d rows (%d observations), %d places, years %d-%d.',
        output_csv,
        len(records),
        non_empty,
        len(states),
        years[0],
        years[-1],
    )
    return output_csv


def main(argv: Sequence[str]) -> None:
    if len(argv) > 1:
        raise app.UsageError('Unexpected positional arguments.')
    preprocess_life_expectancy(
        config_path=flags.FLAGS.config_file,
        source_dir_override=flags.FLAGS.source_dir,
        output_csv_override=flags.FLAGS.output_csv,
    )
    logging.info('Preprocessing completed successfully.')


if __name__ == '__main__':
    _define_flags()
    app.run(main)
