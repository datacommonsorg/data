#!/usr/bin/env python3
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#           https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Merge rolling-window NCSES SED workbooks from source_files/ to input_files/.

Preprocessing outside stat_var_processor.py is required because NCSES SED
publishes a rolling 11-year window per edition (for example, SED 2021 covers
2011-2021 while SED 2025 covers 2015-2025 and drops 2011-2014).
stat_var_processor.py cannot merge year columns across overlapping editions
while overwriting older overlapping cells with newer NSF revisions and
enforcing exact 41-row Column A label schema equality across editions.
"""

import json
import os
import re
import sys

from absl import app
from absl import logging
import openpyxl

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '../../..'))
_UTIL_DIR = os.path.join(_PROJECT_ROOT, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

from log_util import configure_logging

HEADER_ROW = 4
DATA_START_ROW = 5
DATA_END_ROW = 41
MANIFEST_FILENAME = 'download_manifest.json'
EXPECTED_TABLES = ('tab001-009', 'tab001-010')

YEAR_HEADER_PATTERN = re.compile(r'^\s*(\d{4})([a-zA-Z*#].*|\s+.*)?$',
                                 re.DOTALL)


def normalize_year_header(raw_value: object) -> int:
    """Normalizes a row-4 year header (e.g. 2015.0 or '2023a') to int."""
    if isinstance(raw_value, bool):
        raise ValueError(f'Invalid boolean year header: {raw_value!r}')
    if isinstance(raw_value, int):
        if 1900 <= raw_value <= 2100:
            return raw_value
        raise ValueError(f'Year header out of range: {raw_value!r}')
    if isinstance(raw_value, float):
        if raw_value.is_integer() and 1900 <= int(raw_value) <= 2100:
            return int(raw_value)
        raise ValueError(f'Invalid float year header: {raw_value!r}')
    if isinstance(raw_value, str):
        match = YEAR_HEADER_PATTERN.match(raw_value)
        if match:
            return int(match.group(1))
    raise ValueError(f'Unrecognized year header value: {raw_value!r}')


def load_workbook_table(
    file_path: str
) -> tuple[str, list[object], object, list[str], list[object], dict[
        int, list[object]]]:
    """Loads header metadata, row 5-41 labels, and year columns from an XLSX."""
    if file_path.lower().endswith('.xls'):
        raise ValueError(
            f'Legacy .xls format is not supported by openpyxl: {file_path}')
    wb = openpyxl.load_workbook(file_path, data_only=True)
    try:
        ws = wb.active
        if ws.max_row < DATA_END_ROW:
            raise ValueError(
                f"Workbook '{file_path}' has {ws.max_row} rows; expected >= {DATA_END_ROW}."
            )
        sheet_title = ws.title
        top_rows = [ws.cell(r, 1).value for r in range(1, HEADER_ROW)]
        col_a_header = ws.cell(HEADER_ROW, 1).value
        raw_labels = [
            ws.cell(r, 1).value for r in range(DATA_START_ROW, DATA_END_ROW + 1)
        ]
        normalized_labels = [
            str(label).strip() if label is not None else ''
            for label in raw_labels
        ]

        year_columns: dict[int, list[object]] = {}
        for col_idx in range(2, ws.max_column + 1):
            raw_year = ws.cell(HEADER_ROW, col_idx).value
            col_values = [
                ws.cell(r, col_idx).value
                for r in range(DATA_START_ROW, DATA_END_ROW + 1)
            ]
            if raw_year is None:
                if any(v is not None for v in col_values):
                    raise ValueError(
                        f"Workbook '{file_path}' column {col_idx} has data without a row-{HEADER_ROW} year header."
                    )
                continue
            year = normalize_year_header(raw_year)
            if year in year_columns:
                raise ValueError(
                    f"Duplicate year column {year} found in '{file_path}'.")
            year_columns[year] = col_values

        if not year_columns:
            raise ValueError(
                f"Workbook '{file_path}' contains no year columns in row {HEADER_ROW}."
            )
        return (sheet_title, top_rows, col_a_header, normalized_labels,
                raw_labels, year_columns)
    finally:
        wb.close()


def merge_workbooks(workbook_paths: list[str], output_path: str) -> list[int]:
    """Merges rolling-window workbooks (oldest to newest) into one XLSX."""
    if not workbook_paths:
        raise ValueError('workbook_paths cannot be empty.')

    baseline_labels: list[str] | None = None
    latest_meta: tuple[str, list[object], object, list[object]] | None = None
    merged_by_year: dict[int, list[object]] = {}

    for path in workbook_paths:
        (sheet_title, top_rows, col_a_header, norm_labels, raw_labels,
         year_columns) = load_workbook_table(path)
        if baseline_labels is None:
            baseline_labels = norm_labels
        elif norm_labels != baseline_labels:
            for offset, (expected,
                         actual) in enumerate(zip(baseline_labels,
                                                  norm_labels)):
                if expected != actual:
                    raise ValueError(
                        f"Schema mismatch in '{path}' at row {DATA_START_ROW + offset}: "
                        f"expected {expected!r}, got {actual!r}.")
            raise ValueError(f"Schema mismatch in '{path}'.")

        latest_meta = (sheet_title, top_rows, col_a_header, raw_labels)
        for year, col_values in year_columns.items():
            merged_by_year[year] = col_values

    sorted_years = sorted(merged_by_year.keys())
    expected_years = list(range(sorted_years[0], sorted_years[-1] + 1))
    if sorted_years != expected_years:
        missing = sorted(set(expected_years) - set(sorted_years))
        raise ValueError(
            f'Merged year columns have gaps: missing {missing} (got {sorted_years}).'
        )

    assert latest_meta is not None
    sheet_title, top_rows, col_a_header, latest_raw_labels = latest_meta

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    stem, ext = os.path.splitext(output_path)
    tmp_path = f'{stem}.tmp{ext}'

    out_wb = openpyxl.Workbook()
    try:
        out_ws = out_wb.active
        out_ws.title = sheet_title
        for row_idx, val in enumerate(top_rows, start=1):
            out_ws.cell(row_idx, 1, val)

        out_ws.cell(HEADER_ROW, 1, col_a_header)
        for col_offset, year in enumerate(sorted_years, start=2):
            out_ws.cell(HEADER_ROW, col_offset, year)

        for row_offset, label in enumerate(latest_raw_labels):
            row_idx = DATA_START_ROW + row_offset
            out_ws.cell(row_idx, 1, label)
            for col_offset, year in enumerate(sorted_years, start=2):
                out_ws.cell(row_idx, col_offset,
                            merged_by_year[year][row_offset])

        out_wb.save(tmp_path)
        os.replace(tmp_path, output_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
    finally:
        out_wb.close()

    logging.info(
        "Wrote merged workbook '%s' covering years %d-%d (%d columns).",
        output_path, sorted_years[0], sorted_years[-1], len(sorted_years))
    return sorted_years


def load_download_manifest(source_dir: str) -> dict[str, list[str]]:
    """Loads and validates source_files/download_manifest.json."""
    manifest_path = os.path.join(source_dir, MANIFEST_FILENAME)
    if not os.path.isfile(manifest_path):
        raise FileNotFoundError(
            f"Download manifest not found at '{manifest_path}'. "
            f"Run download.py first to populate '{source_dir}'.")

    with open(manifest_path, encoding='utf-8') as fp:
        raw_manifest = json.load(fp)
    if not isinstance(raw_manifest, dict):
        raise ValueError(
            f"Invalid download manifest in '{manifest_path}': expected JSON object."
        )

    validated: dict[str, list[str]] = {}
    for table_id in EXPECTED_TABLES:
        filenames = raw_manifest.get(table_id)
        if not isinstance(filenames, list) or not filenames:
            raise ValueError(
                f"Download manifest '{manifest_path}' must provide a non-empty "
                f"list of filenames for '{table_id}'.")
        table_files: list[str] = []
        for filename in filenames:
            if (not isinstance(filename, str) or filename in ('', '.', '..') or
                    '/' in filename or '\\' in filename or
                    os.path.basename(filename) != filename):
                raise ValueError(
                    f"Invalid manifest filename {filename!r} for '{table_id}' in '{manifest_path}'."
                )
            full_path = os.path.join(source_dir, filename)
            if not os.path.isfile(full_path):
                raise FileNotFoundError(
                    f"Manifest entry '{filename}' for '{table_id}' not found at '{full_path}'."
                )
            table_files.append(filename)
        validated[table_id] = table_files

    return validated


def run(source_dir: str, input_dir: str) -> dict[str, list[int]]:
    """Merges downloaded SED workbooks listed in source_dir into input_dir."""
    os.makedirs(input_dir, exist_ok=True)
    manifest_by_table = load_download_manifest(source_dir)

    merged_years_by_table: dict[str, list[int]] = {}
    for table_id in EXPECTED_TABLES:
        workbook_paths = [
            os.path.join(source_dir, filename)
            for filename in manifest_by_table[table_id]
        ]
        output_path = os.path.join(input_dir, f'{table_id}.xlsx')
        merged_years_by_table[table_id] = merge_workbooks(
            workbook_paths, output_path)

    return merged_years_by_table


def main(_argv) -> None:
    configure_logging(enable_cloud_logging=True)
    source_dir = os.path.join(_SCRIPT_DIR, 'source_files')
    input_dir = os.path.join(_SCRIPT_DIR, 'input_files')
    merged_years = run(source_dir=source_dir, input_dir=input_dir)
    logging.info('Completed SED merge: %s', merged_years)


if __name__ == '__main__':
    app.run(main)
