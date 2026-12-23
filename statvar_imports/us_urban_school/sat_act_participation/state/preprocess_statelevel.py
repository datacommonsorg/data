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
"""Aggregates raw CRDC school-level SAT/ACT CSVs to state & national tables.

Why preprocessing is required before stat_var_processor.py:
  1. This import emits 27 derived percentage StatVars (`_AsAFractionOf_`)
     alongside 30 count StatVars for each state and the U.S. national total.
     `stat_var_processor.py` can sum counts via `#Aggregate`, but cannot compute
     post-aggregation ratios (`100 * sum(subgroup) / sum(sex_total)`) across
     aggregated rows.
  2. CRDC school-level public-use CSVs change column names across releases
     (`SCH_SATACT_LEP_*` -> `SCH_SATACT_EL_*` in 2021-22; `JJ` -> `SCH_JUST`
     and 10 nonbinary `*_X` columns added in 2023-24) and encode missing,
     suppressed, or not-applicable values as negative sentinel integers
     (`-3`, `-5`, `-6`, `-9`, `-10`, `-11`) that must be excluded before summing.

Raw source files under `input_files_state/crdc_raw/` are never modified; each
aggregated year is written atomically to a separate staged CSV under
`staged_inputs/<year>_sat_act_participation.csv` and then mapped to all 57
StatVars by `stat_var_processor.py` using `config/SATorACT_Participation_pvmap.csv`
with `measurementMethod` set to `dcs:DataCommonsAggregate`.
"""

import csv
import glob
import os
import re
import sys
from typing import Dict, List, Sequence, Tuple

from absl import app
from absl import flags
from absl import logging

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util

_FLAGS = flags.FLAGS

_IMPORT_NAME = 'US_SAT_ACT_Participation_state'
_DEFAULT_INPUT_DIR = os.path.join('input_files_state', 'crdc_raw')
_DEFAULT_OUTPUT_DIR = 'staged_inputs'
_YEAR_PREFIX_RE = re.compile(r'^(\d{4})_')

# Matches the place labels already mapped in config/SATorACT_Participation_pvmap.csv.
NATIONAL_PLACE_LABEL = '50 states, District of Columbia, and Puerto Rico'
MEASUREMENT_METHOD_KEY = 'DataCommonsAggregate'

STATE_ABBR_TO_NAME: Dict[str, str] = {
    'AL': 'Alabama',
    'AK': 'Alaska',
    'AZ': 'Arizona',
    'AR': 'Arkansas',
    'CA': 'California',
    'CO': 'Colorado',
    'CT': 'Connecticut',
    'DE': 'Delaware',
    'DC': 'District of Columbia',
    'FL': 'Florida',
    'GA': 'Georgia',
    'HI': 'Hawaii',
    'ID': 'Idaho',
    'IL': 'Illinois',
    'IN': 'Indiana',
    'IA': 'Iowa',
    'KS': 'Kansas',
    'KY': 'Kentucky',
    'LA': 'Louisiana',
    'ME': 'Maine',
    'MD': 'Maryland',
    'MA': 'Massachusetts',
    'MI': 'Michigan',
    'MN': 'Minnesota',
    'MS': 'Mississippi',
    'MO': 'Missouri',
    'MT': 'Montana',
    'NE': 'Nebraska',
    'NV': 'Nevada',
    'NH': 'New Hampshire',
    'NJ': 'New Jersey',
    'NM': 'New Mexico',
    'NY': 'New York',
    'NC': 'North Carolina',
    'ND': 'North Dakota',
    'OH': 'Ohio',
    'OK': 'Oklahoma',
    'OR': 'Oregon',
    'PA': 'Pennsylvania',
    'RI': 'Rhode Island',
    'SC': 'South Carolina',
    'SD': 'South Dakota',
    'TN': 'Tennessee',
    'TX': 'Texas',
    'UT': 'Utah',
    'VT': 'Vermont',
    'VA': 'Virginia',
    'WA': 'Washington',
    'WV': 'West Virginia',
    'WI': 'Wisconsin',
    'WY': 'Wyoming',
}

# Territories included in OCR's national rollup ("50 states, District of
# Columbia, and Puerto Rico") without emitting a separate state row.
_NATIONAL_ONLY_ABBRS = frozenset({'PR'})

# Subgroup column definitions: (PVMap header label, candidate CRDC column
# prefixes ordered newest-first).
SUBGROUP_COLUMNS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ('American Indian or Alaska Native', ('SCH_SATACT_AM',)),
    ('Asian', ('SCH_SATACT_AS',)),
    ('Hispanic or Latino of any race', ('SCH_SATACT_HI',)),
    ('Black or African American', ('SCH_SATACT_BL',)),
    ('White', ('SCH_SATACT_WH',)),
    ('Native Hawaiian or Other Pacific Islander', ('SCH_SATACT_HP',)),
    ('Two or more races', ('SCH_SATACT_TR',)),
    ('Students With Disabilities Served Under IDEA', ('SCH_SATACT_IDEA',)),
    ('English Language Learners', ('SCH_SATACT_EL', 'SCH_SATACT_LEP')),
)

SEX_GROUPS: Tuple[Tuple[str, str], ...] = (
    ('total', 'Number and percentage of public school students'),
    ('male', 'Number and percentage of public school male students'),
    ('female', 'Number and percentage of public school female students'),
)


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'input_dir',
        _DEFAULT_INPUT_DIR,
        'Directory containing raw CRDC school CSVs (`<year>_crdc_sat_act_school.csv`).',
    )
    flags.DEFINE_string(
        'output_dir',
        _DEFAULT_OUTPUT_DIR,
        'Directory where aggregated state CSVs (`<year>_sat_act_participation.csv`) '
        'are written.',
    )


def _resolve_dir(path: str) -> str:
    """Resolves relative paths against this script's directory."""
    return path if os.path.isabs(path) else os.path.join(_MODULE_DIR, path)


def parse_non_negative_int(raw_value: object) -> int:
    """Parses a CRDC cell as a non-negative integer, excluding negative sentinels.

    CRDC public-use files encode not-applicable, skipped, and suppressed values
    as negative integers (-3, -5, -6, -9, -10, -11). Those sentinel codes and
    blank/non-numeric placeholders contribute 0 to state/national sums.
    """
    if raw_value is None:
        return 0
    text = str(raw_value).strip()
    if not text or not text.isascii():
        return 0
    if text.isdigit():
        return int(text)
    # Exclude negative CRDC sentinels and non-numeric strings; also accept
    # whole-number decimal strings like "15.0" while rejecting non-ASCII digits.
    if text.startswith('-'):
        return 0
    if text.count('.') == 1:
        whole, frac = text.split('.', 1)
        if whole.isdigit() and (not frac or
                                (frac.isdigit() and int(frac) == 0)):
            return int(whole)
    return 0


def format_percentage(numerator: int, denominator: int) -> str:
    """Formats 100 * numerator / denominator to up to 4 decimals; '' if den<=0."""
    if denominator <= 0:
        return ''
    pct = 100.0 * numerator / denominator
    formatted = f'{pct:.4f}'.rstrip('0').rstrip('.')
    return formatted if formatted else '0'


def resolve_crdc_columns(fieldnames: Sequence[str],) -> List[Tuple[str, str]]:
    """Validates required CRDC columns and resolves subgroup column prefixes.

    Args:
        fieldnames: Header column names from the CRDC school CSV.

    Returns:
        List of (pvmap_subgroup_label, resolved_prefix) pairs.

    Raises:
        RuntimeError: If required total or subgroup columns are missing.
    """
    col_set = {c.strip() for c in fieldnames if c}
    required_base = ('LEA_STATE', 'TOT_SATACT_M', 'TOT_SATACT_F')
    missing = [col for col in required_base if col not in col_set]
    if missing:
        raise RuntimeError(
            f'CRDC SAT/ACT CSV missing required columns: {missing}')

    resolved: List[Tuple[str, str]] = []
    for label, candidate_prefixes in SUBGROUP_COLUMNS:
        matched = next(
            (prefix for prefix in candidate_prefixes
             if f'{prefix}_M' in col_set and f'{prefix}_F' in col_set),
            None,
        )
        if not matched:
            raise RuntimeError(
                f'CRDC SAT/ACT CSV missing male/female columns for '
                f'{label!r} (checked prefixes: {candidate_prefixes})')
        resolved.append((label, matched))
    return resolved


def aggregate_crdc_school_csv(
    input_csv_path: str,
    observation_year: str,
    output_csv_path: str,
) -> Dict[str, int]:
    """Aggregates one CRDC school CSV into a state & national SVP input CSV.

    Args:
        input_csv_path: Path to raw `<year>_crdc_sat_act_school.csv`.
        observation_year: Four-digit observation year (e.g., '2024').
        output_csv_path: Destination path for staged CSV.

    Returns:
        Summary metrics dict (school_rows, national_total, places_written).

    Raises:
        RuntimeError: If the CSV has missing columns, zero rows, or zero
            national participants.
    """
    if not os.path.isfile(input_csv_path):
        raise RuntimeError(f'Raw CRDC CSV not found: {input_csv_path}')

    # CRDC files occasionally contain Latin-1 characters in school/district
    # names. Since we only read ASCII state abbreviations and numeric counts,
    # stream with UTF-8 BOM support and replace any invalid bytes to avoid
    # loading the entire file into memory.
    with open(
            input_csv_path,
            'r',
            encoding='utf-8-sig',
            errors='replace',
            newline='',
    ) as fp:
        reader = csv.DictReader(fp)
        if not reader.fieldnames:
            raise RuntimeError(f'CRDC CSV has empty header: {input_csv_path}')
        # Strip leading/trailing whitespace from headers while preserving
        # positional alignment when blank column headers are present.
        reader.fieldnames = [
            name.strip() if name else '' for name in reader.fieldnames
        ]
        resolved_subgroups = resolve_crdc_columns(reader.fieldnames)
        col_set = {c for c in reader.fieldnames if c}
        has_tot_x = 'TOT_SATACT_X' in col_set
        subgroups_with_x = [(label, pref, f'{pref}_X' in col_set)
                            for label, pref in resolved_subgroups]

        def _empty_place_bucket() -> Dict[str, Dict[str, int]]:
            return {
                sex_key: {
                    'TOTAL': 0,
                    **{
                        label: 0 for label, _ in resolved_subgroups
                    },
                } for sex_key, _ in SEX_GROUPS
            }

        totals: Dict[str, Dict[str, Dict[str, int]]] = {
            NATIONAL_PLACE_LABEL: _empty_place_bucket(),
        }
        for state_name in STATE_ABBR_TO_NAME.values():
            totals[state_name] = _empty_place_bucket()

        school_rows = 0
        unknown_states = set()
        for row in reader:
            school_rows += 1
            abbr = (row.get('LEA_STATE') or '').strip().upper()
            if abbr in STATE_ABBR_TO_NAME:
                targets = (STATE_ABBR_TO_NAME[abbr], NATIONAL_PLACE_LABEL)
            elif abbr in _NATIONAL_ONLY_ABBRS:
                targets = (NATIONAL_PLACE_LABEL,)
            else:
                if abbr:
                    unknown_states.add(abbr)
                continue

            tot_m = parse_non_negative_int(row.get('TOT_SATACT_M'))
            tot_f = parse_non_negative_int(row.get('TOT_SATACT_F'))
            tot_x = (parse_non_negative_int(row.get('TOT_SATACT_X'))
                     if has_tot_x else 0)
            tot_all = tot_m + tot_f + tot_x

            for place in targets:
                totals[place]['male']['TOTAL'] += tot_m
                totals[place]['female']['TOTAL'] += tot_f
                totals[place]['total']['TOTAL'] += tot_all

            for label, pref, has_x in subgroups_with_x:
                sub_m = parse_non_negative_int(row.get(f'{pref}_M'))
                sub_f = parse_non_negative_int(row.get(f'{pref}_F'))
                sub_x = (parse_non_negative_int(row.get(f'{pref}_X'))
                         if has_x else 0)
                sub_all = sub_m + sub_f + sub_x
                for place in targets:
                    totals[place]['male'][label] += sub_m
                    totals[place]['female'][label] += sub_f
                    totals[place]['total'][label] += sub_all

    if school_rows == 0:
        raise RuntimeError(
            f'Raw CRDC CSV contains 0 data rows: {input_csv_path}')
    national_total = totals[NATIONAL_PLACE_LABEL]['total']['TOTAL']
    if national_total <= 0:
        raise RuntimeError(
            f'Aggregated national total is 0 for {input_csv_path}; refusing '
            f'to emit empty state-level table')
    if unknown_states:
        logging.warning(
            'Skipped unrecognized LEA_STATE values in %s: %s',
            input_csv_path,
            sorted(unknown_states),
        )

    header1 = [
        'observation_year',
        'measurement_method',
        'State',
        'SexGroup',
        'Total Students',
    ]
    header2 = ['', '', '', '', 'Number']
    for label, _ in resolved_subgroups:
        header1.extend([label, ''])
        header2.extend(['Number', 'Percent'])

    os.makedirs(os.path.dirname(output_csv_path), exist_ok=True)
    tmp_path = f'{output_csv_path}.tmp'
    ordered_places = [NATIONAL_PLACE_LABEL] + sorted(
        STATE_ABBR_TO_NAME.values())

    try:
        with open(tmp_path, 'w', encoding='utf-8', newline='') as out_fp:
            writer = csv.writer(out_fp)
            writer.writerow(header1)
            writer.writerow(header2)
            for sex_key, sex_label in SEX_GROUPS:
                for place in ordered_places:
                    bucket = totals[place][sex_key]
                    total_count = bucket['TOTAL']
                    out_row: List[object] = [
                        observation_year,
                        MEASUREMENT_METHOD_KEY,
                        place,
                        sex_label,
                        total_count,
                    ]
                    for label, _ in resolved_subgroups:
                        count = bucket[label]
                        pct = format_percentage(count, total_count)
                        out_row.extend([count, pct])
                    writer.writerow(out_row)
        os.replace(tmp_path, output_csv_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    summary = {
        'school_rows': school_rows,
        'national_total': national_total,
        'places_written': len(ordered_places),
    }
    log_util.log_struct(
        'INFO',
        'Aggregated CRDC school CSV to state/national table',
        {
            'import_name': _IMPORT_NAME,
            'observation_year': observation_year,
            'input_path': input_csv_path,
            'output_path': output_csv_path,
            **summary,
            'status': 'success',
        },
    )
    return summary


def preprocess_all(
    input_dir: str = _DEFAULT_INPUT_DIR,
    output_dir: str = _DEFAULT_OUTPUT_DIR,
) -> List[str]:
    """Processes all raw CRDC CSVs in input_dir into staged CSVs in output_dir.

    Args:
        input_dir: Directory containing `<year>_crdc_sat_act_school.csv` files.
        output_dir: Destination directory for staged CSVs.

    Returns:
        Sorted list of written staged CSV paths.

    Raises:
        RuntimeError: If no raw CRDC CSVs are found or any file fails.
    """
    resolved_in = _resolve_dir(input_dir)
    resolved_out = _resolve_dir(output_dir)
    raw_files = sorted(
        glob.glob(os.path.join(resolved_in, '*_crdc_sat_act_school.csv')))
    if not raw_files:
        raise RuntimeError(
            f'No raw CRDC SAT/ACT school CSVs found in {resolved_in}')

    os.makedirs(resolved_out, exist_ok=True)
    # Remove any stale staged outputs from prior local runs before writing.
    for old_file in glob.glob(
            os.path.join(resolved_out, '*_sat_act_participation.csv')):
        os.remove(old_file)

    output_paths: List[str] = []
    for raw_path in raw_files:
        basename = os.path.basename(raw_path)
        match = _YEAR_PREFIX_RE.match(basename)
        if not match:
            raise RuntimeError(
                f'Cannot extract 4-digit observation year from {basename!r}')
        year = match.group(1)
        out_path = os.path.join(resolved_out,
                                f'{year}_sat_act_participation.csv')
        aggregate_crdc_school_csv(raw_path, year, out_path)
        output_paths.append(out_path)

    logging.info(
        'Aggregated %d CRDC school CSVs into %s',
        len(output_paths),
        resolved_out,
    )
    return output_paths


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    preprocess_all(
        input_dir=_FLAGS.input_dir,
        output_dir=_FLAGS.output_dir,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
