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
"""Preprocesses CDC Wonder Natality raw TSVs and historical CSVs for StatVarProcessor.

Why preprocessing is required before stat_var_processor.py ([rule-svp-no-preprocess]):
1. CDC WONDER raw TSV caveat footer stripping ("---" sentinel), "Total" subtotal
   row removal, and fail-fast measure-column validation: CDC WONDER appends
   multi-line citation/caveat prose containing years, state names, and measure
   terms after a "---" row. stat_var_processor cannot stop at a mid-file
   sentinel and would parse footer prose or silently miss missing columns.
2. Invalid FIPS filtering (99/00/99999/00000/*999), demographic code
   allowlisting (dropping unmapped codes like NR/10), excluding Average Age of
   Mother on the Age of Mother 13 slice (matching legacy KG schema), and
   dropping non-numeric placeholders (Unreliable, Suppressed, Not Applicable):
   prevents dc-import genmcf lint errors under allowNanSVObs=false and avoids
   emitting StatVars that do not exist in the KG.
3. Chronological merge and deduplication (keep='last') across the 4 historical
   baseline brackets (95-02 < 03-06 < 07-20 < 16-22) and live CDC WONDER TSVs,
   plus filtering 0.0 placeholder rows on Not Available unknown/unstated slices
   for Year >= 2016: stat_var_processor drops conflicting duplicate
   (place, date, StatVar) observations rather than applying chronological
   bracket precedence.
4. National Country (country/USA) aggregation of Count_* StatVars from final
   deduplicated State observations with measurementMethod=DataCommonsAggregate:
   requires cross-file, post-deduplication aggregation before StatVarProcessor.
5. Canonical wide-format pivoting (~8x row reduction across 9 measures) and
   deterministic crc32(place) % num_shards County partitioning: enables parallel
   stat_var_processor.py execution in run_processor.sh while keeping all
   observations for each county in one shard.
"""

import csv
import glob
import math
import os
import re
import sys
from typing import Dict, List, Optional, Sequence, Tuple
import zlib

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

import log_util

_DEFAULT_RAW_DIR = os.path.join(_SCRIPT_DIR, 'input_files', 'raw')
_DEFAULT_HISTORICAL_DIR = os.path.join(_SCRIPT_DIR, 'input_files', 'historical')
_DEFAULT_STAGED_DIR = os.path.join(_SCRIPT_DIR, 'input_files', 'staged')
_DEFAULT_NUM_COUNTY_SHARDS = 12


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'raw_dir',
        _DEFAULT_RAW_DIR,
        'Directory containing unmodified raw CDC WONDER TSV exports.',
    )
    flags.DEFINE_string(
        'historical_dir',
        _DEFAULT_HISTORICAL_DIR,
        'Directory containing historical GCS baseline CSVs (states/ and county/).',
    )
    flags.DEFINE_string(
        'staged_dir',
        _DEFAULT_STAGED_DIR,
        'Output directory for canonical wide CSVs consumed by stat_var_processor.py.',
    )
    flags.DEFINE_integer(
        'num_county_shards',
        _DEFAULT_NUM_COUNTY_SHARDS,
        'Number of deterministic place shards for county staged CSVs.',
    )


_FLAGS = flags.FLAGS

# Ordered measure definitions: (raw TSV header, canonical staged column,
# legacy StatVar prefix, is_count).
_MEASURE_SPECS: Tuple[Tuple[str, str, str, bool], ...] = (
    ('Births', 'births', 'Count_BirthEvent_LiveBirth', True),
    (
        'Average Age of Mother (years)',
        'avg_mothers_age',
        'Mean_MothersAge_BirthEvent_LiveBirth',
        False,
    ),
    (
        'Average OE Gestational Age (weeks)',
        'avg_oe_gestational_age',
        'Mean_OeGestationalAge_BirthEvent_LiveBirth',
        False,
    ),
    (
        'Average LMP Gestational Age (weeks)',
        'avg_lmp_gestational_age',
        'Mean_LmpGestationalAge_BirthEvent_LiveBirth',
        False,
    ),
    (
        'Average Birth Weight (grams)',
        'avg_birth_weight',
        'Mean_BirthWeight_BirthEvent_LiveBirth',
        False,
    ),
    (
        'Average Pre-pregnancy BMI',
        'avg_pre_pregnancy_bmi',
        'Mean_PrePregnancyBMI_BirthEvent_LiveBirth',
        False,
    ),
    (
        'Average Number of Prenatal Visits',
        'avg_prenatal_visits',
        'Mean_PrenatalVisitCount_BirthEvent_LiveBirth',
        False,
    ),
    (
        'Average Interval Since Last Live Birth (months)',
        'avg_interval_last_live_birth',
        'Mean_IntervalSinceLastBirth_BirthEvent_LiveBirth',
        False,
    ),
    (
        'Average Interval Since Last Other Pregnancy Outcome (months)',
        'avg_interval_last_other_outcome',
        'Mean_IntervalSinceLastPregnancyOutcomeNotLiveBirth_BirthEvent_LiveBirth',
        False,
    ),
)

_NUM_MEASURES = len(_MEASURE_SPECS)
_STAGED_MEASURE_COLS = [spec[1] for spec in _MEASURE_SPECS]
_STAGED_HEADER = [
    'demographic',
    'place',
    'year',
    'measurement_method',
] + _STAGED_MEASURE_COLS
_COUNTRY_HEADER = [
    'demographic',
    'place',
    'year',
    'measurement_method',
    'births',
]

# Sorted longest prefix first so prefix decomposition is unambiguous.
_STATVAR_PREFIXES_BY_LEN: Tuple[Tuple[str, int, bool], ...] = tuple(
    sorted(
        [(spec[2], idx, spec[3]) for idx, spec in enumerate(_MEASURE_SPECS)],
        key=lambda item: len(item[0]),
        reverse=True,
    ))

# Maps raw CDC WONDER demographic codes to normalized lowercase PV-map keys.
_DEMOGRAPHIC_CODE_MAP: Dict[str, Dict[str, str]] = {
    'Age of Mother 13 Code': {
        '15-': 'mother15ormoreyears',
        '15': 'mother15years',
        '16': 'mother16years',
        '17': 'mother17years',
        '18': 'mother18years',
        '19': 'mother19years',
        '20-24': 'mother20to24years',
        '25-29': 'mother25to29years',
        '30-34': 'mother30to34years',
        '35-39': 'mother35to39years',
        '40-44': 'mother40to44years',
        '45-49': 'mother45to49years',
        '50+': 'mother50ormoreyears',
    },
    "Mother's Single Race 15 Code": {
        '1': 'motherwhitealone',
        '2': 'motherblackorafricanamericanalone',
        '3': 'motheramericanindianoralaskanativealone',
        '4': 'motherasianindian',
        '5': 'motherchinese',
        '6': 'motherfilipino',
        '7': 'motherjapanese',
        '8': 'motherkorean',
        '9': 'mothervietnamese',
        '10': 'motherotherasian',
        '11': 'mothernativehawaiian',
        '12': 'motherguamanianorchamorro',
        '13': 'mothersamoan',
        '14': 'motherotherpacificislander',
        '15': 'mothertwoormoreraces',
        '99': 'motherraceunknownornotstated',
    },
    "Mother's Education Code": {
        '1': 'motherlessthan9thgrade',
        '2': 'mother9thto12thgradenodiploma',
        '3': 'motherhighschoolgraduategedoralternative',
        '4': 'mothersomecollegenodegree',
        '5': 'motherassociatesdegree',
        '6': 'motherbachelorsdegree',
        '7': 'mothermastersdegree',
        '8': 'motherdoctoratedegreeorprofessionalschooldegree',
        'Unk': 'mothereducationalattainmentunknownornotstated',
    },
    "Mother's Hispanic Origin Code": {
        '2135-2': 'motherhispanicorlatino',
        '2186-5': 'mothernothispanicorlatino',
        '9': 'motherethnicityunknownornotstated',
    },
    'Marital Status Code': {
        '1': 'mothernowmarried',
        '2': 'motherunmarried',
        '9': 'mothermaritalstatusunknownornotstated',
    },
    "Mother's Nativity Code": {
        '1': 'mothernative',
        '2': 'motherforeignborn',
        '3': 'mothernativityunknownornotstated',
    },
}

_ZERO_PLACEHOLDER_DEMOGRAPHICS = frozenset({
    'mothermaritalstatusunknownornotstated',
    'motherraceunknownornotstated',
})

_NON_NUMERIC_PLACEHOLDERS = frozenset({
    '',
    'unreliable',
    'suppressed',
    'missing',
    'not available',
    'not applicable',
})

_YEAR_RE = re.compile(r'^\d{4}$')
_STATE_FIPS_RE = re.compile(r'^\d{2}$')
_COUNTY_FIPS_RE = re.compile(r'^\d{5}$')
_STATE_GEO_RE = re.compile(r'^geoId/(\d{2})$')
_COUNTY_GEO_RE = re.compile(r'^geoId/(\d{5})$')


def _is_valid_geo(geo_dcid: str, geo_type: str) -> bool:
    """Validates canonical Data Commons state/county geoId DCIDs."""
    if geo_type == 'state':
        match = _STATE_GEO_RE.match(geo_dcid)
        if not match:
            return False
        return match.group(1) not in ('99', '00')
    match = _COUNTY_GEO_RE.match(geo_dcid)
    if not match:
        return False
    fips = match.group(1)
    return fips not in ('99999', '00000') and not fips.endswith('999')


def _is_zero_unknown_placeholder(year_str: str, demographic: str,
                                 num_val: float) -> bool:
    """Returns True for 0.0 placeholder rows on Not Available unknown slices."""
    if demographic not in _ZERO_PLACEHOLDER_DEMOGRAPHICS:
        return False
    if not _YEAR_RE.match(year_str):
        return False
    return int(year_str) >= 2016 and num_val == 0.0


def _format_measure_value(
        raw_val: str, is_count: bool,
        preserve_mean_str: bool) -> Optional[Tuple[str, float]]:
    """Parses and formats a numeric observation value, or returns None."""
    cleaned = raw_val.strip()
    if cleaned.lower() in _NON_NUMERIC_PLACEHOLDERS:
        return None
    try:
        num = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(num):
        return None
    if is_count:
        return (str(int(round(num))), num)
    if preserve_mean_str:
        return (cleaned, num)
    return (f'{num:.2f}', num)


def decompose_statvar(statvar: str) -> Tuple[int, str, bool]:
    """Decomposes a historical StatVar DCID into (measure_idx, demographic, is_count)."""
    sv = statvar.strip()
    for prefix, idx, is_count in _STATVAR_PREFIXES_BY_LEN:
        if sv == prefix:
            return (idx, '', is_count)
        if sv.startswith(f'{prefix}_'):
            suffix = sv[len(prefix) + 1:].lower()
            return (idx, suffix, is_count)
    raise ValueError(f'Unrecognized historical StatVar DCID: {statvar}')


def extract_year_bracket(filepath: str) -> Tuple[int, int]:
    """Extracts (start_year, end_year) tuple from historical bracket filename."""
    basename = os.path.basename(filepath)
    m4 = re.search(r'(\d{4})-(\d{4})', basename)
    if m4:
        return (int(m4.group(1)), int(m4.group(2)))
    m2 = re.search(r'(\d{2})-(\d{2})', basename)
    if m2:
        s_yr = int(m2.group(1))
        e_yr = int(m2.group(2))
        start_year = 1900 + s_yr if s_yr >= 50 else 2000 + s_yr
        end_year = 1900 + e_yr if e_yr >= 50 else 2000 + e_yr
        return (start_year, end_year)
    m_single = re.search(r'(\d{4})', basename)
    if m_single:
        yr = int(m_single.group(1))
        return (yr, yr)
    return (9999, 9999)


def shard_index_for_place(place_dcid: str, num_shards: int) -> int:
    """Computes a deterministic shard index in [0, num_shards) for a place DCID."""
    if num_shards <= 0:
        raise ValueError(f'num_shards must be positive, got {num_shards}')
    return zlib.crc32(place_dcid.encode('utf-8')) % num_shards


def ingest_historical_csv(
    csv_path: str,
    geo_type: str,
    wide_rows: Dict[Tuple[str, str, str], List[str]],
) -> int:
    """Reads one historical cleaned CSV bracket and merges it into wide_rows."""
    required_cols = {'Year', 'Geo', 'StatVar', 'Quantity'}
    added = 0
    with open(csv_path, 'r', encoding='utf-8', errors='replace',
              newline='') as fin:
        reader = csv.DictReader(fin)
        if not reader.fieldnames or not required_cols.issubset(
                set(reader.fieldnames)):
            raise ValueError(
                f'Historical {geo_type} file {csv_path} is empty or missing '
                f'required columns {sorted(required_cols)}.')
        has_any_row = False
        for row in reader:
            has_any_row = True
            year_str = (row.get('Year') or '').strip()
            geo_dcid = (row.get('Geo') or '').strip()
            statvar = (row.get('StatVar') or '').strip()
            qty_raw = (row.get('Quantity') or '').strip()
            if not _YEAR_RE.match(year_str) or not _is_valid_geo(
                    geo_dcid, geo_type):
                continue
            measure_idx, demographic, is_count = decompose_statvar(statvar)
            parsed = _format_measure_value(qty_raw,
                                           is_count=is_count,
                                           preserve_mean_str=True)
            if parsed is None:
                continue
            val_str, num_val = parsed
            if _is_zero_unknown_placeholder(year_str, demographic, num_val):
                continue
            key = (geo_dcid, year_str, demographic)
            slot = wide_rows.get(key)
            if slot is None:
                slot = [''] * _NUM_MEASURES
                wide_rows[key] = slot
            slot[measure_idx] = val_str
            added += 1

        if not has_any_row:
            raise ValueError(
                f'Historical {geo_type} file {csv_path} contains no data rows.')
    return added


def ingest_wonder_tsv(
    tsv_path: str,
    geo_type: str,
    wide_rows: Dict[Tuple[str, str, str], List[str]],
) -> int:
    """Parses one raw CDC WONDER TSV export and merges observations into wide_rows."""
    if not os.path.exists(tsv_path) or os.path.getsize(tsv_path) == 0:
        return 0

    valid_lines: List[str] = []
    with open(tsv_path, 'r', encoding='utf-8', errors='replace') as fin:
        for line in fin:
            stripped = line.strip()
            if not stripped:
                continue
            # [rule-svp-no-preprocess] Stop at CDC WONDER caveat footer sentinel.
            if (stripped.startswith('"---"') or stripped.startswith('---') or
                    stripped.startswith('Caveats:') or
                    stripped.startswith('"Query Date:')):
                break
            if stripped.startswith('"Total"') or stripped.startswith('Total'):
                continue
            valid_lines.append(line.rstrip('\r\n'))

    if not valid_lines:
        return 0

    reader = csv.reader(valid_lines, delimiter='\t')
    try:
        header = [col.strip().strip('"') for col in next(reader)]
    except StopIteration:
        return 0

    expected_measure_headers = [spec[0] for spec in _MEASURE_SPECS]
    missing_measures = [
        col for col in expected_measure_headers if col not in header
    ]
    if missing_measures:
        raise ValueError(
            f'Missing expected measure columns in {tsv_path}: {missing_measures}'
        )

    code_col_idx: Optional[int] = None
    year_col_idx: Optional[int] = None
    demo_col_name: Optional[str] = None
    demo_col_idx: Optional[int] = None
    for idx, col in enumerate(header):
        if 'Code' in col and ('State' in col or 'County' in col):
            code_col_idx = idx
        elif col in ('Year', 'Year Code') and year_col_idx is None:
            year_col_idx = idx
        elif col in _DEMOGRAPHIC_CODE_MAP and demo_col_idx is None:
            demo_col_name = col
            demo_col_idx = idx

    if code_col_idx is None:
        raise ValueError(f'Missing State or County Code column in {tsv_path}')
    if year_col_idx is None:
        raise ValueError(f'Missing Year column in {tsv_path}')

    measure_col_indices = [
        header.index(col_name) for col_name in expected_measure_headers
    ]

    added = 0
    for line_parts in reader:
        parts = [p.strip().strip('"') for p in line_parts]
        if len(parts) != len(header):
            continue

        fips = parts[code_col_idx]
        year_str = parts[year_col_idx]
        if not _YEAR_RE.match(year_str):
            continue

        if geo_type == 'state':
            if not _STATE_FIPS_RE.match(fips):
                continue
            geo_dcid = f'geoId/{fips}'
        else:
            if not _COUNTY_FIPS_RE.match(fips):
                continue
            geo_dcid = f'geoId/{fips}'

        if not _is_valid_geo(geo_dcid, geo_type):
            continue

        demographic = ''
        if demo_col_idx is not None and demo_col_name is not None:
            demo_code = parts[demo_col_idx]
            code_map = _DEMOGRAPHIC_CODE_MAP[demo_col_name]
            if demo_code not in code_map:
                continue
            demographic = code_map[demo_code]

        key = (geo_dcid, year_str, demographic)
        slot: Optional[List[str]] = wide_rows.get(key)
        for measure_idx, (raw_col_name, _, _,
                          is_count) in enumerate(_MEASURE_SPECS):
            # Exclude Average Age of Mother when grouped by Age of Mother 13
            # (matching legacy KG schema and historical brackets).
            if (demo_col_name == 'Age of Mother 13 Code' and
                    raw_col_name == 'Average Age of Mother (years)'):
                continue
            raw_val = parts[measure_col_indices[measure_idx]]
            parsed = _format_measure_value(raw_val,
                                           is_count=is_count,
                                           preserve_mean_str=False)
            if parsed is None:
                continue
            val_str, num_val = parsed
            if _is_zero_unknown_placeholder(year_str, demographic, num_val):
                continue
            if slot is None:
                slot = [''] * _NUM_MEASURES
                wide_rows[key] = slot
            slot[measure_idx] = val_str
            added += 1

    return added


def aggregate_state_to_country(
    state_wide_rows: Dict[Tuple[str, str, str], List[str]],
) -> Dict[Tuple[str, str], int]:
    """Aggregates deduplicated state Births (Count_*) to country/USA totals."""
    country_totals: Dict[Tuple[str, str], int] = {}
    for (_, year_str, demographic), slot in state_wide_rows.items():
        births_str = slot[0].strip()
        if not births_str:
            continue
        if '.' in births_str:
            int_part, frac_part = births_str.split('.', 1)
            if not (int_part.isascii() and int_part.isdigit() and
                    frac_part.isascii() and frac_part.isdigit()):
                raise ValueError(
                    f'Invalid float births count {births_str!r} for '
                    f'year={year_str}, demographic={demographic!r}.')
            births_val = int(round(float(births_str)))
        else:
            if not (births_str.isascii() and births_str.isdigit()):
                raise ValueError(
                    f'Invalid non-integer births count {births_str!r} for '
                    f'year={year_str}, demographic={demographic!r}.')
            births_val = int(births_str)
        key = (year_str, demographic)
        country_totals[key] = country_totals.get(key, 0) + births_val
    return country_totals


def _discover_historical_csvs(historical_dir: str, geo_type: str) -> List[str]:
    """Finds historical baseline CSVs for state or county in chronological order."""
    if not os.path.isdir(historical_dir):
        return []
    level_subdir = 'states' if geo_type == 'state' else 'county'
    nested_dir = os.path.join(historical_dir, level_subdir)
    found: List[str] = []
    if os.path.isdir(nested_dir):
        found.extend(glob.glob(os.path.join(nested_dir, '*.csv')))
    # Also support flat historical CSVs prefixed with state_/county_.
    for fname in os.listdir(historical_dir):
        fpath = os.path.join(historical_dir, fname)
        if (os.path.isfile(fpath) and fname.lower().endswith('.csv') and
                geo_type in fname.lower()):
            found.append(fpath)
    found = sorted(set(found), key=extract_year_bracket)
    return found


def _discover_raw_tsvs(raw_dir: str, geo_type: str) -> List[str]:
    """Finds raw CDC WONDER TSV files for state or county in deterministic order."""
    if not os.path.isdir(raw_dir):
        return []
    candidates = [os.path.join(raw_dir, f'{geo_type}_raw.tsv')] + sorted(
        glob.glob(os.path.join(raw_dir, f'{geo_type}_*_raw.tsv')))
    return [
        p for p in candidates if os.path.exists(p) and os.path.getsize(p) > 0
    ]


def _write_csv_atomically(dest_path: str, header: Sequence[str],
                          rows: Sequence[Sequence[str]]) -> None:
    """Writes CSV rows atomically via a temporary file and os.replace()."""
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    tmp_path = f'{dest_path}.tmp'
    try:
        with open(tmp_path, 'w', encoding='utf-8', newline='') as fout:
            writer = csv.writer(fout)
            writer.writerow(header)
            writer.writerows(rows)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def stage_all(
    raw_dir: str,
    historical_dir: str,
    staged_dir: str,
    num_county_shards: int = _DEFAULT_NUM_COUNTY_SHARDS,
) -> Dict[str, int]:
    """Preprocesses historical + live files and writes canonical staged CSVs."""
    if num_county_shards <= 0:
        raise ValueError(
            f'num_county_shards must be positive, got {num_county_shards}')

    state_hist_csvs = _discover_historical_csvs(historical_dir, 'state')
    county_hist_csvs = _discover_historical_csvs(historical_dir, 'county')
    state_raw_tsvs = _discover_raw_tsvs(raw_dir, 'state')
    county_raw_tsvs = _discover_raw_tsvs(raw_dir, 'county')

    if not (state_hist_csvs or state_raw_tsvs):
        raise ValueError(
            f'No state historical CSVs in {historical_dir} or raw TSVs in '
            f'{raw_dir}. Ensure download.py ran successfully.')
    if not (county_hist_csvs or county_raw_tsvs):
        raise ValueError(
            f'No county historical CSVs in {historical_dir} or raw TSVs in '
            f'{raw_dir}. Ensure download.py ran successfully.')

    # 1. Merge historical state brackets (chronological) + live state TSVs.
    state_wide: Dict[Tuple[str, str, str], List[str]] = {}
    for csv_path in state_hist_csvs:
        count = ingest_historical_csv(csv_path, 'state', state_wide)
        logging.info('Ingested historical state CSV %s (%d obs)', csv_path,
                     count)
    for tsv_path in state_raw_tsvs:
        count = ingest_wonder_tsv(tsv_path, 'state', state_wide)
        logging.info('Ingested live state TSV %s (%d obs)', tsv_path, count)

    if not state_wide:
        raise ValueError('No valid state observations after preprocessing.')

    # 2. Aggregate national country totals from deduplicated state Births.
    country_totals = aggregate_state_to_country(state_wide)
    if not country_totals:
        raise ValueError(
            'No valid country observations aggregated from state data.')

    # 3. Merge historical county brackets (chronological) + live county TSVs.
    county_wide: Dict[Tuple[str, str, str], List[str]] = {}
    for csv_path in county_hist_csvs:
        count = ingest_historical_csv(csv_path, 'county', county_wide)
        logging.info('Ingested historical county CSV %s (%d obs)', csv_path,
                     count)
    for tsv_path in county_raw_tsvs:
        count = ingest_wonder_tsv(tsv_path, 'county', county_wide)
        logging.info('Ingested live county TSV %s (%d obs)', tsv_path, count)

    if not county_wide:
        raise ValueError('No valid county observations after preprocessing.')

    # Remove stale staged files before publishing fresh staged CSVs.
    os.makedirs(staged_dir, exist_ok=True)
    for stale in glob.glob(os.path.join(staged_dir, '*.csv')):
        os.remove(stale)

    # Write staged country CSV.
    country_rows = [[
        demographic,
        'country/USA',
        year_str,
        'DataCommonsAggregate',
        str(total_births),
    ] for (year_str, demographic), total_births in sorted(
        country_totals.items(), key=lambda item: (item[0][0], item[0][1]))]
    country_out = os.path.join(staged_dir, 'country.csv')
    _write_csv_atomically(country_out, _COUNTRY_HEADER, country_rows)

    # Write staged state wide CSV.
    state_rows = [[demographic, geo_dcid, year_str, ''] + slot
                  for (geo_dcid, year_str,
                       demographic), slot in sorted(state_wide.items())]
    state_out = os.path.join(staged_dir, 'state.csv')
    _write_csv_atomically(state_out, _STAGED_HEADER, state_rows)

    # Partition county wide rows into deterministic place shards.
    sharded_county: List[List[List[str]]] = [
        [] for _ in range(num_county_shards)
    ]
    for (geo_dcid, year_str, demographic), slot in sorted(county_wide.items()):
        shard_idx = shard_index_for_place(geo_dcid, num_county_shards)
        sharded_county[shard_idx].append([demographic, geo_dcid, year_str, ''] +
                                         slot)

    shards_written = 0
    for shard_idx, rows in enumerate(sharded_county):
        if not rows:
            continue
        shard_path = os.path.join(staged_dir,
                                  f'county_shard_{shard_idx:02d}.csv')
        _write_csv_atomically(shard_path, _STAGED_HEADER, rows)
        shards_written += 1

    stats = {
        'country_rows': len(country_rows),
        'state_wide_rows': len(state_rows),
        'county_wide_rows': len(county_wide),
        'county_shards_written': shards_written,
    }
    logging.info('Staging completed: %s', stats)
    return stats


def main(argv: Sequence[str]) -> None:
    del argv
    log_util.configure_logging(enable_cloud_logging=True)
    log_util.install_redacting_filter()
    raw_dir = os.path.abspath(_FLAGS.raw_dir)
    historical_dir = os.path.abspath(_FLAGS.historical_dir)
    staged_dir = os.path.abspath(_FLAGS.staged_dir)
    log_util.log_struct(
        'INFO',
        'Starting CDC Wonder Natality preprocessing',
        {
            'import_name': 'CDCWonderNatality',
            'stage': 'preprocess',
            'raw_dir': raw_dir,
            'historical_dir': historical_dir,
            'staged_dir': staged_dir,
            'num_county_shards': _FLAGS.num_county_shards,
        },
    )
    stats = stage_all(
        raw_dir=raw_dir,
        historical_dir=historical_dir,
        staged_dir=staged_dir,
        num_county_shards=_FLAGS.num_county_shards,
    )
    log_util.log_struct(
        'INFO',
        'CDC Wonder Natality preprocessing completed successfully',
        {
            'import_name': 'CDCWonderNatality',
            'stage': 'preprocess',
            'status': 'ok',
            **stats,
        },
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
