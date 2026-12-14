# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Preprocesses raw USDA QuickStats JSON responses into a staged CSV.

Separated from download.py so HTTP API acquisition and CSV transformation are
independent pipeline stages. Each transformation below is done here rather than
inside stat_var_processor.py because:
  1. JSON flattening & schema normalization: QuickStats responses are nested JSON
     arrays ({"data": [...]}) whose fields must be flattened into tabular rows
     (observationAbout, observationDate, data_item, obs_value).
  2. Composite PV-map key construction: combining short_desc and optional
     domaincat_desc (when present and not "NOT SPECIFIED") via "%%" followed by
     punctuation/case normalization matches the normalized data_item keys in
     usda_agriculture_survey_pvmap.csv.
  3. Suppression & aggregate code filtering: USDA returns non-numeric
     suppression codes like "(D)", "(Z)", "(S)" and pseudo-county "998"
     ("OTHER"); filtering them here avoids spurious StatVarProcessor dropped
     or error counters.
  4. Place DCID & numeric formatting: combining state_fips_code + county_code
     into geoId/{state}{county} (or country/USA when state_fips_code is empty),
     stripping thousand-separator commas, and validating finite numbers ensures
     clean deterministic inputs.
  5. Partition deduplication: overlapping state, county, and commodity API
     fallback queries can return duplicate records across raw JSON files;
     deduplicating and sorting here yields a deterministic CSV for
     stat_var_processor.py.
"""

import csv
import datetime
import json
import math
import os
import re
from typing import Any

from absl import app
from absl import flags
from absl import logging

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
_FLAGS = flags.FLAGS

STAGED_CSV_COLUMNS = [
    'observationAbout',
    'observationDate',
    'data_item',
    'obs_value',
]

# Non-numeric USDA QuickStats confidentiality/suppression tokens.
SKIPPED_VALUES = {'(D)', '(Z)', '(NA)', '(S)', '(X)', '(L)', '(H)'}

# USDA pseudo-county code for unallocated "OTHER (COMBINED) COUNTIES".
SKIPPED_COUNTY_CODES = frozenset({
    '998',
})


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    if 'input_dir' not in _FLAGS:
        flags.DEFINE_string(
            'input_dir',
            os.path.join(_SCRIPT_PATH, 'input_files'),
            'Directory containing raw JSON responses under raw/<year>/.',
        )
    if 'output_csv' not in _FLAGS:
        flags.DEFINE_string(
            'output_csv',
            os.path.join(_SCRIPT_PATH, 'input_files',
                         'usda_agriculture_survey.csv'),
            'Output path for the staged CSV consumed by stat_var_processor.py.',
        )
    if 'start_year' not in _FLAGS:
        flags.DEFINE_integer(
            'start_year',
            2024,
            'First survey year to preprocess.',
        )
    if 'end_year' not in _FLAGS:
        flags.DEFINE_integer(
            'end_year',
            0,
            'Optional inclusive end year (<= 0 uses current year).',
        )


def _get_input_dir() -> str:
    if _FLAGS.is_parsed() and 'input_dir' in _FLAGS:
        return _FLAGS.input_dir
    return os.path.join(_SCRIPT_PATH, 'input_files')


def _get_output_csv() -> str:
    if _FLAGS.is_parsed() and 'output_csv' in _FLAGS:
        return _FLAGS.output_csv
    return os.path.join(_get_input_dir(), 'usda_agriculture_survey.csv')


def _get_start_year() -> int:
    if _FLAGS.is_parsed() and 'start_year' in _FLAGS:
        return _FLAGS.start_year
    return 2024


def _get_end_year() -> int:
    if _FLAGS.is_parsed() and 'end_year' in _FLAGS and _FLAGS.end_year > 0:
        return _FLAGS.end_year
    return datetime.datetime.now().year


def get_raw_dir(input_dir: str, year: int) -> str:
    return os.path.join(input_dir, 'raw', str(year))


def _normalize_data_payload(payload: Any, context: str) -> dict[str, Any]:
    """Validates a QuickStats JSON payload and warns if 'data' is missing or invalid."""
    if not isinstance(payload, dict) or 'data' not in payload:
        payload_info = (f'keys={list(payload.keys())}' if isinstance(
            payload, dict) else f'type={type(payload).__name__}')
        logging.warning(f"JSON payload missing 'data' key for {context} "
                        f'({payload_info}); treating as empty.')
        return {'data': []}
    if not isinstance(payload['data'], list):
        logging.warning(
            f"JSON payload has non-list 'data' "
            f"(type={type(payload['data']).__name__}) for {context}; "
            'treating as empty.')
        return {'data': []}
    return payload


def normalize_data_item(raw_name: Any) -> str:
    """Normalizes QuickStats short_desc/domaincat_desc keys to lowercase tokens."""
    return re.sub(r'[^a-z0-9]+', ' ', str(raw_name or '').lower()).strip()


def _parse_numeric_value(raw_value: Any) -> str | None:
    """Normalizes numeric strings and filters out USDA suppression placeholders."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    cleaned = str(raw_value).strip().replace(',', '')
    if not cleaned or cleaned in SKIPPED_VALUES or cleaned.startswith('('):
        return None
    try:
        parsed = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(parsed):
        return None
    if re.fullmatch(r'[+-]?\d+', cleaned):
        return str(int(cleaned))
    return cleaned


def extract_staged_rows(api_data: dict[str, Any]) -> list[dict[str, str]]:
    """Extracts flat long-format rows from a normalized QuickStats JSON payload."""
    staged_rows: list[dict[str, str]] = []
    for row in (api_data or {}).get('data', []):
        if not isinstance(row, dict):
            continue
        short_desc = str(row.get('short_desc') or '').strip()
        if not short_desc:
            continue

        # Combine short_desc with domaincat_desc (when specified) to preserve
        # sub-category qualifiers required for unique PV-map lookups.
        domaincat_desc = str(row.get('domaincat_desc') or '').strip()
        if domaincat_desc and domaincat_desc != 'NOT SPECIFIED':
            raw_name = f'{short_desc}%%{domaincat_desc}'
        else:
            raw_name = short_desc
        data_item = normalize_data_item(raw_name)
        if not data_item:
            continue

        county_code = str(row.get('county_code') or '').strip()
        if not county_code or county_code in SKIPPED_COUNTY_CODES:
            continue

        raw_val = row['value'] if 'value' in row else row.get('Value', '')
        obs_value = _parse_numeric_value(raw_val)
        if obs_value is None:
            continue

        obs_date = str(row.get('year') or '').strip()
        if not obs_date:
            continue

        # Synthesize DCID directly from FIPS codes before stat_var_processor.py.
        state_fips = str(row.get('state_fips_code') or '').strip()
        observation_about = (f'geoId/{state_fips}{county_code}'
                             if state_fips else 'country/USA')

        staged_rows.append({
            'observationAbout': observation_about,
            'observationDate': obs_date,
            'data_item': data_item,
            'obs_value': obs_value,
        })
    return staged_rows


def stage_csv_from_raw_responses(
    input_dir: str,
    years: list[int] | range,
    output_csv_path: str,
) -> int:
    """Flattens raw JSON files into one deduplicated, sorted CSV for StatVarProcessor."""
    seen: set[tuple[str, str, str, str]] = set()
    all_rows: list[dict[str, str]] = []

    for year in years:
        raw_dir = get_raw_dir(input_dir, int(year))
        if not os.path.exists(raw_dir):
            raise FileNotFoundError(
                f'Raw response directory not found: {raw_dir}')
        json_files = sorted(
            f for f in os.listdir(raw_dir) if f.endswith('.json'))
        for fname in json_files:
            file_path = os.path.join(raw_dir, fname)
            with open(file_path, 'r', encoding='utf-8') as f:
                payload = json.load(f)
            normalized = _normalize_data_payload(payload, f'file {file_path}')
            for staged_row in extract_staged_rows(normalized):
                dedup_key = tuple(staged_row[col] for col in STAGED_CSV_COLUMNS)
                if dedup_key not in seen:
                    seen.add(dedup_key)
                    all_rows.append(staged_row)

    if not all_rows:
        raise RuntimeError(
            f'No staged observations extracted from {input_dir} for years '
            f'{list(years)}.')

    all_rows.sort(key=lambda r: (
        r['observationDate'],
        r['data_item'],
        r['observationAbout'],
        r['obs_value'],
    ))

    os.makedirs(os.path.dirname(os.path.abspath(output_csv_path)),
                exist_ok=True)
    tmp_path = f'{output_csv_path}.{os.getpid()}.tmp'
    with open(tmp_path, 'w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f,
                                fieldnames=STAGED_CSV_COLUMNS,
                                lineterminator='\n')
        writer.writeheader()
        writer.writerows(all_rows)
    os.replace(tmp_path, output_csv_path)
    logging.info(f'Wrote {len(all_rows)} staged rows to {output_csv_path}')
    return len(all_rows)


def preprocess_years(
    start_year: int | None = None,
    end_year: int | None = None,
    input_dir: str | None = None,
    output_csv: str | None = None,
) -> int:
    """Stages combined CSV from downloaded raw JSON files across configured years."""
    start = datetime.datetime.now()
    logging.info(f'Start USDA Agriculture Survey preprocessing: {start}')

    resolved_start = start_year if start_year is not None else _get_start_year()
    resolved_end = end_year if end_year is not None else _get_end_year()
    if resolved_end < resolved_start:
        raise ValueError(
            f'end_year ({resolved_end}) must be >= start_year ({resolved_start})'
        )
    resolved_input_dir = (input_dir
                          if input_dir is not None else _get_input_dir())
    resolved_output_csv = (output_csv if output_csv is not None else (
        os.path.join(resolved_input_dir, 'usda_agriculture_survey.csv')
        if input_dir is not None else _get_output_csv()))
    years = list(range(resolved_start, resolved_end + 1))

    row_count = stage_csv_from_raw_responses(resolved_input_dir, years,
                                             resolved_output_csv)

    end = datetime.datetime.now()
    logging.info(
        f'Completed USDA Agriculture Survey preprocessing in {end - start}')
    return row_count


def main(_) -> None:
    preprocess_years()


if __name__ == '__main__':
    _define_flags()
    app.run(main)
