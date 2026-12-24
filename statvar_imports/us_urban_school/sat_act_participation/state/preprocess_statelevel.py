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

Why preprocessing runs before stat_var_processor.py ([rule-svp-no-preprocess]):
  This import emits 27 derived percentage StatVars (`_AsAFractionOf_`) alongside
  30 count StatVars per state and for the U.S. total. While stat_var_processor
  can filter negative CRDC sentinels, alias renamed columns, and sum counts via
  `#Aggregate`, it cannot compute post-aggregation ratios across two different
  StatVars (`100 * sum(subgroup) / sum(sex_total)`). Aggregating school counts
  and computing the 27 ratios here writes compact staged CSVs matching the
  legacy Excel layout so stat_var_processor reuses the existing PV map for all
  57 StatVars with `measurementMethod: dcs:DataCommonsAggregate`.
"""

import csv
import glob
import os
import re
import sys
from typing import Dict, List, Optional, Sequence, Tuple

from absl import app
from absl import flags
from absl import logging

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util
from util import name_to_alpha2

_FLAGS = flags.FLAGS
_IMPORT_NAME = 'US_SAT_ACT_Participation_state'
_DEFAULT_INPUT_DIR = os.path.join('input_files_state', 'crdc_raw')
_DEFAULT_OUTPUT_DIR = 'staged_inputs'
_YEAR_PREFIX_RE = re.compile(r'^(\d{4})_')

# Matches place and method keys in config/SATorACT_Participation_pvmap.csv.
NATIONAL_PLACE_LABEL = '50 states, District of Columbia, and Puerto Rico'
MEASUREMENT_METHOD_KEY = 'DataCommonsAggregate'
_NATIONAL_ONLY_ABBRS = frozenset({'PR'})

# 50 U.S. states + District of Columbia, derived from shared util state map.
STATE_ABBR_TO_NAME: Dict[str, str] = {
    abbr: name
    for name, abbr in name_to_alpha2.USSTATE_MAP_SPACE.items()
    if abbr not in {'GU', 'PR', 'US'} and name != 'District Of Columbia'
}

# (PVMap header label, candidate CRDC column prefixes ordered newest-first).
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
    flags.DEFINE_string('input_dir', _DEFAULT_INPUT_DIR,
                        'Directory containing raw CRDC school CSVs.')
    flags.DEFINE_string('output_dir', _DEFAULT_OUTPUT_DIR,
                        'Directory for staged state/national CSVs.')


def parse_crdc_count(raw_value: object) -> Tuple[Optional[int], bool]:
    """Parses a CRDC count cell into (non_negative_int_or_none, is_unexpected).

    Non-negative ASCII integers (including exact '.0' floats) return
    (int, False). Blanks and negative CRDC sentinels (< 0) return (None, False).
    Any other token returns (None, True) so callers can warn on schema drift.
    """
    if raw_value is None:
        return None, False
    text = str(raw_value).strip()
    if not text:
        return None, False
    if not text.isascii():
        return None, True
    if text.isdigit():
        return int(text), False
    if text.startswith('-'):
        unsigned = text[1:]
        if unsigned.isdigit():
            return None, False
        if unsigned.count('.') == 1:
            whole, frac = unsigned.split('.', 1)
            if whole.isdigit() and (not frac or
                                    (frac.isdigit() and int(frac) == 0)):
                return None, False
        return None, True
    if text.count('.') == 1:
        whole, frac = text.split('.', 1)
        if whole.isdigit() and (not frac or
                                (frac.isdigit() and int(frac) == 0)):
            return int(whole), False
    return None, True


def format_percentage(numerator: int, denominator: int) -> str:
    """Formats 100 * numerator / denominator to <=4 decimals; '' if den <= 0."""
    if denominator <= 0:
        return ''
    return f'{100.0 * numerator / denominator:.4f}'.rstrip('0').rstrip(
        '.') or '0'


def resolve_crdc_columns(fieldnames: Sequence[str]) -> List[Tuple[str, str]]:
    """Validates required CRDC columns and resolves subgroup column prefixes."""
    col_set = {c.strip() for c in fieldnames if c}
    missing = [
        c for c in ('LEA_STATE', 'TOT_SATACT_M', 'TOT_SATACT_F')
        if c not in col_set
    ]
    if missing:
        raise RuntimeError(f'CRDC CSV missing required columns: {missing}')
    resolved: List[Tuple[str, str]] = []
    for label, prefixes in SUBGROUP_COLUMNS:
        matched = next((
            p for p in prefixes if f'{p}_M' in col_set and f'{p}_F' in col_set),
                       None)
        if not matched:
            raise RuntimeError(
                f'CRDC CSV missing _M/_F columns for {label!r}: {prefixes}')
        resolved.append((label, matched))
    return resolved


def aggregate_crdc_school_csv(
    input_csv_path: str,
    observation_year: str,
    output_csv_path: str,
) -> Dict[str, int]:
    """Aggregates one CRDC school CSV into a state & national SVP input CSV."""
    if not os.path.isfile(input_csv_path):
        raise RuntimeError(f'Raw CRDC CSV not found: {input_csv_path}')

    # Stream with UTF-8 BOM support; non-UTF-8 bytes in school names are safely
    # replaced since only ASCII state abbreviations and counts are read.
    with open(input_csv_path,
              'r',
              encoding='utf-8-sig',
              errors='replace',
              newline='') as fp:
        reader = csv.DictReader(fp)
        if not reader.fieldnames:
            raise RuntimeError(f'CRDC CSV has empty header: {input_csv_path}')
        reader.fieldnames = [n.strip() if n else '' for n in reader.fieldnames]
        subgroups = resolve_crdc_columns(reader.fieldnames)
        col_set = set(reader.fieldnames)
        metrics = [('TOTAL', 'TOT_SATACT', 'TOT_SATACT_X' in col_set)] + [
            (label, pref, f'{pref}_X' in col_set) for label, pref in subgroups
        ]
        ordered_places = [NATIONAL_PLACE_LABEL] + sorted(
            STATE_ABBR_TO_NAME.values())
        totals: Dict[str, Dict[str, Dict[str, int]]] = {
            p: {
                s: {
                    k: 0 for k, _, _ in metrics
                } for s, _ in SEX_GROUPS
            } for p in ordered_places
        }
        has_valid: Dict[str, Dict[str, Dict[str, bool]]] = {
            p: {
                s: {
                    k: False for k, _, _ in metrics
                } for s, _ in SEX_GROUPS
            } for p in ordered_places
        }

        school_rows, unknown_states = 0, set()
        unexpected_count = 0
        unexpected_samples: List[str] = []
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
            for key, pref, has_x in metrics:
                raw_m = row.get(f'{pref}_M')
                raw_f = row.get(f'{pref}_F')
                val_m, bad_m = parse_crdc_count(raw_m)
                val_f, bad_f = parse_crdc_count(raw_f)
                if has_x:
                    raw_x = row.get(f'{pref}_X')
                    val_x, bad_x = parse_crdc_count(raw_x)
                else:
                    raw_x, val_x, bad_x = None, None, False
                for col_suffix, raw_val, is_bad in (('M', raw_m, bad_m),
                                                    ('F', raw_f, bad_f),
                                                    ('X', raw_x, bad_x)):
                    if is_bad:
                        unexpected_count += 1
                        if len(unexpected_samples) < 5:
                            unexpected_samples.append(
                                f'{pref}_{col_suffix}={raw_val!r}')
                for place in targets:
                    if val_m is not None:
                        totals[place]['male'][key] += val_m
                        has_valid[place]['male'][key] = True
                    if val_f is not None:
                        totals[place]['female'][key] += val_f
                        has_valid[place]['female'][key] = True
                    if (val_m is not None or val_f is not None or
                            val_x is not None):
                        totals[place]['total'][key] += ((val_m or 0) +
                                                        (val_f or 0) +
                                                        (val_x or 0))
                        has_valid[place]['total'][key] = True

    if school_rows == 0:
        raise RuntimeError(f'Raw CRDC CSV has 0 rows: {input_csv_path}')
    national_total = totals[NATIONAL_PLACE_LABEL]['total']['TOTAL']
    if not has_valid[NATIONAL_PLACE_LABEL]['total'][
            'TOTAL'] or national_total <= 0:
        raise RuntimeError(
            f'Aggregated national total is 0 for {input_csv_path}')
    if unknown_states:
        logging.warning('Skipped unrecognized LEA_STATE in %s: %s',
                        input_csv_path, sorted(unknown_states))
    if unexpected_count:
        logging.warning(
            'Ignored %d unexpected non-sentinel CRDC count tokens in %s '
            '(samples: %s)', unexpected_count, input_csv_path,
            unexpected_samples)

    header1 = [
        'observation_year', 'measurement_method', 'State', 'SexGroup',
        'Total Students'
    ]
    header2 = ['', '', '', '', 'Number']
    for label, _ in subgroups:
        header1.extend([label, ''])
        header2.extend(['Number', 'Percent'])

    out_dir = os.path.dirname(output_csv_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    tmp_path = f'{output_csv_path}.tmp'
    try:
        with open(tmp_path, 'w', encoding='utf-8', newline='') as out_fp:
            writer = csv.writer(out_fp)
            writer.writerow(header1)
            writer.writerow(header2)
            for sex_key, sex_label in SEX_GROUPS:
                for place in ordered_places:
                    bucket = totals[place][sex_key]
                    valid_bucket = has_valid[place][sex_key]
                    total_valid = valid_bucket['TOTAL']
                    total_count = bucket['TOTAL']
                    out_row: List[object] = [
                        observation_year,
                        MEASUREMENT_METHOD_KEY,
                        place,
                        sex_label,
                        total_count if total_valid else '',
                    ]
                    for label, _ in subgroups:
                        if valid_bucket[label]:
                            count = bucket[label]
                            pct = (format_percentage(count, total_count)
                                   if total_valid else '')
                            out_row.extend([count, pct])
                        else:
                            out_row.extend(['', ''])
                    writer.writerow(out_row)
        os.replace(tmp_path, output_csv_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    places_with_data = sum(
        1 for p in ordered_places if has_valid[p]['total']['TOTAL'])
    summary = {
        'school_rows': school_rows,
        'national_total': national_total,
        'places_written': len(ordered_places),
        'places_with_data': places_with_data,
        'unexpected_tokens': unexpected_count,
    }
    log_util.log_struct(
        'INFO', 'Aggregated CRDC school CSV', {
            'import_name': _IMPORT_NAME,
            'observation_year': observation_year,
            'output_path': output_csv_path,
            **summary,
            'status': 'success',
        })
    return summary


def preprocess_all(
    input_dir: str = _DEFAULT_INPUT_DIR,
    output_dir: str = _DEFAULT_OUTPUT_DIR,
) -> List[str]:
    """Processes all raw CRDC CSVs in input_dir into staged CSVs in output_dir."""
    resolved_in = (input_dir if os.path.isabs(input_dir) else os.path.join(
        _MODULE_DIR, input_dir))
    resolved_out = (output_dir if os.path.isabs(output_dir) else os.path.join(
        _MODULE_DIR, output_dir))
    raw_files = sorted(
        glob.glob(os.path.join(resolved_in, '*_crdc_sat_act_school.csv')))
    if not raw_files:
        raise RuntimeError(f'No raw CRDC SAT/ACT CSVs in {resolved_in}')
    os.makedirs(resolved_out, exist_ok=True)
    for old in glob.glob(
            os.path.join(resolved_out, '*_sat_act_participation.csv')):
        os.remove(old)

    outputs: List[str] = []
    for raw_path in raw_files:
        match = _YEAR_PREFIX_RE.match(os.path.basename(raw_path))
        if not match:
            raise RuntimeError(f'Cannot extract year from {raw_path!r}')
        year = match.group(1)
        out_path = os.path.join(resolved_out,
                                f'{year}_sat_act_participation.csv')
        aggregate_crdc_school_csv(raw_path, year, out_path)
        outputs.append(out_path)
    logging.info('Aggregated %d CRDC CSVs into %s', len(outputs), resolved_out)
    return outputs


def main(_) -> None:
    log_util.configure_logging(enable_cloud_logging=True)
    preprocess_all(_FLAGS.input_dir, _FLAGS.output_dir)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
