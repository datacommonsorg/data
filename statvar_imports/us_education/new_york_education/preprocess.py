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
"""Preprocesses downloaded NYC DOE ELA & Math files for stat_var_processor.

Why preprocessing runs outside stat_var_processor ([rule-svp-no-preprocess]):
  1. Selective sheet extraction and overlap merging: NYC Open Data frozen
     2013-2023 workbooks and live NYCPS InfoHub 2018-present workbooks include
     unmodeled tabs (NOTES, Econ Status, ELL, School Profile) and overlap on
     years 2018-2023 where InfoHub omits closed schools. Merging by composite
     key (DBN/Borough, Grade, Year, Category) retains all frozen 2013-2023 rows
     while dynamically appending Year > max_frozen_year and InfoHub-only keys.
  2. Suppressed cell normalization: NYC DOE encodes FERPA-suppressed numeric
     cells as exact lowercase 's'; clearing 's' to '' lets stat_var_processor
     skip suppressed cells without numeric parse warnings/errors.
  3. Composite-key deduplication: removes duplicate source rows keyed on
     (DBN/Borough, Grade, Year, Category/Demographic).
"""

import csv
import json
import logging
import os
import shutil
import sys
import tempfile

import openpyxl
import pandas as pd

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '../../../'))
sys.path.append(os.path.join(_REPO_ROOT, 'util'))
import file_util
import log_util

_ALLOWED_SHEETS = {
    'SWD',
    'Ethnicity',
    'Gender',
    'ELA - SWD',
    'ELA - Ethnicity',
    'ELA - Gender',
    'Math - SWD',
    'Math - Ethnicity',
    'Math - Gender',
    'All  - with Math Regents',
}

_FROZEN_INFOHUB_PAIRS = (
    ('school-ela-results-2013-2023-(public)', 'school-ela-results-public'),
    ('04_school-math-results-2013-2023-(public)', 'school-math-results-public'),
    ('02_borough-math-results-2013-2023-(public)',
     'borough-math-results-public'),
)

_MERGE_CATEGORIES = ('SWD', 'Ethnicity', 'Gender')

_EXPECTED_MERGED_CSVS = tuple(f'{frozen_prefix}_{category}.csv'
                              for frozen_prefix, _ in _FROZEN_INFOHUB_PAIRS
                              for category in _MERGE_CATEGORIES)

_EXPECTED_STANDALONE_INFOHUB_CSVS = tuple(
    f'borough-ela-results-public_{category}.csv'
    for category in _MERGE_CATEGORIES)


def setup_logging():
    """Configures structured Cloud Logging on Cloud Batch, basic locally."""
    if log_util.running_on_cloud():
        log_util.configure_logging(enable_cloud_logging=True)
    else:
        logging.basicConfig(level=logging.INFO,
                            format='%(asctime)s - %(levelname)s - %(message)s',
                            datefmt='%Y-%m-%d %H:%M:%S')


def clean_directory(directory_path):
    """Deletes all files and subdirectories within a given directory."""
    if not os.path.isdir(directory_path):
        return
    for item_name in os.listdir(directory_path):
        item_path = os.path.join(directory_path, item_name)
        if os.path.isfile(item_path) or os.path.islink(item_path):
            os.unlink(item_path)
        elif os.path.isdir(item_path):
            shutil.rmtree(item_path)


def _clean_cell(value):
    """Normalizes an Excel cell value to string without float '.0' artifacts."""
    if value is None:
        return ''
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _normalize_sheet_output_name(sheet_name):
    """Strips InfoHub subject prefix and sanitizes sheet name for CSV output."""
    for prefix in ('ELA - ', 'Math - '):
        if sheet_name.startswith(prefix):
            sheet_name = sheet_name[len(prefix):]
            break
    return ''.join(
        c for c in sheet_name if c.isalnum() or c in (' ', '_')).rstrip()


def extract_sheets_from_xlsx(source_dir, work_dir):
    """Streams configured sheets from .xlsx files into work_dir and merges."""
    xlsx_files = sorted(
        f for f in os.listdir(source_dir) if f.endswith('.xlsx'))

    for xlsx_file in xlsx_files:
        file_path = os.path.join(source_dir, xlsx_file)
        base_name = os.path.splitext(xlsx_file)[0]

        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        try:
            target_sheets = [
                name for name in wb.sheetnames if name in _ALLOWED_SHEETS
            ]
            if not target_sheets:
                raise RuntimeError(f'No expected sheets found in {xlsx_file}; '
                                   f'available: {wb.sheetnames}')

            logging.info('Extracting sheets from %s: %s', xlsx_file,
                         target_sheets)
            for sheet_name in target_sheets:
                ws = wb[sheet_name]
                rows_iter = ws.iter_rows(values_only=True)
                raw_header = next(rows_iter, None)
                if not raw_header:
                    continue
                header = [_clean_cell(c) for c in raw_header]
                while header and not header[-1]:
                    header.pop()
                num_cols = len(header)

                clean_sheet_name = _normalize_sheet_output_name(sheet_name)
                output_csv_path = os.path.join(
                    work_dir, f'{base_name}_{clean_sheet_name}.csv')
                with open(output_csv_path, 'w', newline='',
                          encoding='utf-8') as f:
                    writer = csv.writer(f)
                    writer.writerow(header)
                    for raw_row in rows_iter:
                        row = [_clean_cell(c) for c in raw_row[:num_cols]]
                        if not any(row):
                            continue
                        if len(row) < num_cols:
                            row.extend([''] * (num_cols - len(row)))
                        writer.writerow(row)
        finally:
            wb.close()

    merge_frozen_and_infohub(work_dir)


def merge_frozen_and_infohub(directory_path):
    """Merges InfoHub 2018-present CSVs onto frozen 2013-2023 CSVs.

    Retains all frozen historical rows (preserving 2013-2017 and closed schools
    dropped in InfoHub), appends all InfoHub rows with Year > max frozen year
    plus any overlapping-year keys absent from the frozen file, and removes the
    redundant unmerged InfoHub CSV.
    """
    for frozen_prefix, infohub_prefix in _FROZEN_INFOHUB_PAIRS:
        for category in _MERGE_CATEGORIES:
            frozen_path = os.path.join(directory_path,
                                       f'{frozen_prefix}_{category}.csv')
            infohub_path = os.path.join(directory_path,
                                        f'{infohub_prefix}_{category}.csv')
            frozen_exists = os.path.isfile(frozen_path)
            infohub_exists = os.path.isfile(infohub_path)
            if not frozen_exists and not infohub_exists:
                continue
            if frozen_exists != infohub_exists:
                missing = infohub_path if frozen_exists else frozen_path
                present = frozen_path if frozen_exists else infohub_path
                raise RuntimeError(
                    f'Incomplete frozen/InfoHub pair for {category}: '
                    f'found {os.path.basename(present)} but missing '
                    f'{os.path.basename(missing)}.')

            with open(frozen_path, 'r', newline='', encoding='utf-8') as f:
                f_reader = csv.reader(f)
                header = [c.strip() for c in next(f_reader)]
                frozen_rows = list(f_reader)

            with open(infohub_path, 'r', newline='', encoding='utf-8') as f:
                i_reader = csv.reader(f)
                i_header = [c.strip() for c in next(i_reader)]
                infohub_rows = list(i_reader)

            key_indices = [
                header.index(c)
                for c in ('DBN', 'Borough', 'Grade', 'Year', 'Category')
                if c in header
            ]
            year_idx = header.index('Year')
            col_map = [i_header.index(c) for c in header]

            merged_rows = []
            seen_keys = set()
            max_frozen_year = 0
            for row in frozen_rows:
                key = tuple(row[i] for i in key_indices)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                merged_rows.append(row)
                if row[year_idx].isdigit():
                    max_frozen_year = max(max_frozen_year, int(row[year_idx]))

            added_new = 0
            added_backfill = 0
            for raw_row in infohub_rows:
                row = [raw_row[i] for i in col_map]
                key = tuple(row[i] for i in key_indices)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                merged_rows.append(row)
                yr = int(row[year_idx]) if row[year_idx].isdigit() else 0
                if yr > max_frozen_year:
                    added_new += 1
                else:
                    added_backfill += 1

            with open(frozen_path, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow(header)
                writer.writerows(merged_rows)
            os.remove(infohub_path)
            log_util.log_struct(
                'INFO',
                (f'Merged {os.path.basename(infohub_path)} into '
                 f'{os.path.basename(frozen_path)} (+{added_new} '
                 f'post-{max_frozen_year}, +{added_backfill} backfill)'),
                {
                    'event': 'merged_frozen_infohub',
                    'infohub_file': os.path.basename(infohub_path),
                    'frozen_file': os.path.basename(frozen_path),
                    'added_post_frozen': added_new,
                    'max_frozen_year': max_frozen_year,
                    'added_backfill': added_backfill,
                },
            )


def verify_expected_xlsx_outputs(work_dir):
    """Verifies all 9 merged CSVs and 3 standalone borough ELA CSVs exist."""
    expected = _EXPECTED_MERGED_CSVS + _EXPECTED_STANDALONE_INFOHUB_CSVS
    missing = [
        name for name in expected
        if not os.path.isfile(os.path.join(work_dir, name))
    ]
    if missing:
        raise RuntimeError(
            f'Missing expected extracted/merged CSV(s) before organizing '
            f'files: {missing}')


def organize_files(candidate_dirs, math_dir, english_dir, math_files,
                   english_files):
    """Copies matched CSV files from candidate_dirs into math_dir/english_dir."""
    for src_dir in candidate_dirs:
        for filename in sorted(os.listdir(src_dir)):
            if not filename.endswith('.csv'):
                continue
            source_path = os.path.join(src_dir, filename)
            if any(p.replace('.xlsx', '') in filename for p in math_files):
                shutil.copy2(source_path, os.path.join(math_dir, filename))
            elif any(p.replace('.xlsx', '') in filename for p in english_files):
                shutil.copy2(source_path, os.path.join(english_dir, filename))


def process_and_save_data(file_paths):
    """Cleans 's' placeholders and deduplicates CSVs on named composite keys.

    Deduplicates each file on the available composite-key columns
    (DBN/Borough, Grade, Year, Category/Demographic), keeping the first entry,
    and replaces exact NYC DOE 's' suppression placeholders with empty strings.
    """
    for file_path in file_paths:
        if not file_path.endswith('.csv'):
            continue
        df = pd.read_csv(file_path, dtype=str, keep_default_na=False)
        df.columns = [c.strip() for c in df.columns]
        df = df.apply(lambda col: col.astype(str).str.strip()).replace('s', '')

        subset_cols = [
            c for c in ('DBN', 'Borough', 'Grade', 'Year', 'Category',
                        'Demographic') if c in df.columns
        ]
        if not subset_cols and df.shape[1] >= 4:
            subset_cols = df.columns[:4].tolist()
        if subset_cols:
            df = df.drop_duplicates(subset=subset_cols, keep='first')

        df.to_csv(file_path, index=False)
        log_util.log_struct(
            'INFO',
            f'Processed {os.path.basename(file_path)} ({len(df)} rows)',
            {
                'event': 'csv_processed',
                'filename': os.path.basename(file_path),
                'rows': len(df),
            },
        )


def main():
    setup_logging()
    config_file_path = os.path.join(_MODULE_DIR, 'config.json')
    with file_util.FileIO(config_file_path, 'r') as f:
        config = json.load(f)

    source_files_path = os.path.join(_MODULE_DIR, 'source_folder')
    math_files_path = os.path.join(_MODULE_DIR, 'input_files/maths')
    english_files_path = os.path.join(_MODULE_DIR, 'input_files/english')

    os.makedirs(math_files_path, exist_ok=True)
    os.makedirs(english_files_path, exist_ok=True)
    clean_directory(math_files_path)
    clean_directory(english_files_path)

    with tempfile.TemporaryDirectory() as work_dir:
        extract_sheets_from_xlsx(source_files_path, work_dir)
        verify_expected_xlsx_outputs(work_dir)
        organize_files([source_files_path, work_dir], math_files_path,
                       english_files_path, config.get('math_files_to_keep', []),
                       config.get('english_files_to_keep', []))

    math_csvs = sorted(
        os.path.join(math_files_path, f) for f in os.listdir(math_files_path))
    english_csvs = sorted(
        os.path.join(english_files_path, f)
        for f in os.listdir(english_files_path))
    if not math_csvs or not english_csvs:
        raise RuntimeError(
            f'Expected preprocessed CSVs in both subjects, got '
            f'{len(english_csvs)} English and {len(math_csvs)} Math files.')

    process_and_save_data(math_csvs)
    process_and_save_data(english_csvs)
    log_util.log_struct(
        'INFO',
        'Preprocessing finished.',
        {
            'event': 'preprocess_complete',
            'english_csv_count': len(english_csvs),
            'math_csv_count': len(math_csvs),
        },
    )


if __name__ == '__main__':
    main()
