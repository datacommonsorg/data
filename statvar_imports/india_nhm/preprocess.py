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
"""Syncs staged HMIS Excel/HTML workbooks from GCS and normalizes them for StatVarProcessor.

MoHFW's HMIS portal (https://hmis.mohfw.gov.in/#!/standardReports) is geo-fenced
and serves reports interactively, so raw annual State-wise (.xls/.xlsx) and
District-wise (.xlsx/.xls) workbooks are downloaded manually from an India-based
network and staged verbatim under:
  gs://unresolved_mcf/india_nhm/raw_source_files/states/
  gs://unresolved_mcf/india_nhm/raw_source_files/districts/

This script:
1. Syncs the verbatim raw workbooks from GCS into local raw_files/{states,districts}/.
2. Parses multi-header HMIS tables across all available financial years dynamically.
3. Normalizes indicator headers into lowercase punctuation-free keys matching
   india_nhm_pvmap.csv so stat_var_processor.py performs all StatVar, scalingFactor,
   measurementMethod, and observationPeriod mappings.
4. Maps Indian Country/States/UTs via INDIA_STATE_ISO_CODES -> INDIA_ISO_TO_DCID
   and disambiguates Indian Districts by inferred/explicit state against
   india_nhm_lgd_districts.csv to emit canonical Data Commons DCIDs directly.
5. Atomically writes input_files/india_nhm_states.csv and input_files/india_nhm_districts.csv.
"""

from collections import Counter
import csv
import difflib
import os
import re
import sys
import tempfile
from typing import Dict, List, Optional, Sequence, Set, Tuple

from absl import app
from absl import flags
from absl import logging
import pandas as pd

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_MODULE_DIR))
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
for _path in (_REPO_ROOT, _UTIL_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import file_util

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines CLI flags when preprocess.py is executed as a script."""
    flags.DEFINE_string(
        'gcs_source_prefix',
        'gs://unresolved_mcf/india_nhm/raw_source_files',
        'GCS prefix containing states/ and districts/ raw HMIS workbooks.',
    )
    flags.DEFINE_boolean(
        'skip_gcs_sync',
        False,
        'If true, skip copying raw workbooks from GCS and read directly from --raw_dir.',
    )
    flags.DEFINE_string(
        'raw_dir',
        os.path.join(_MODULE_DIR, 'raw_files'),
        'Local directory storing verbatim raw HMIS workbooks under states/ and districts/.',
    )
    flags.DEFINE_string(
        'output_dir',
        os.path.join(_MODULE_DIR, 'input_files'),
        'Directory where normalized CSVs for stat_var_processor.py are written.',
    )
    flags.DEFINE_string(
        'pv_map_path',
        os.path.join(_MODULE_DIR, 'india_nhm_pvmap.csv'),
        'Path to india_nhm_pvmap.csv used to determine target normalized HMIS indicator keys.',
    )
    flags.DEFINE_string(
        'lgd_csv_path',
        os.path.join(_MODULE_DIR, 'india_nhm_lgd_districts.csv'),
        'Path to the Local Government Directory (LGD) district crosswalk CSV.',
    )


# Canonical mapping from HMIS State/UT labels (normalized lowercase) to ISO 3166-2 codes.
INDIA_STATE_ISO_CODES: Dict[str, str] = {
    'all india': 'IN',
    'all-india': 'IN',
    'andhra pradesh': 'IN-AP',
    'andhra pradesh old': 'IN-AP',
    'arunachal pradesh': 'IN-AR',
    'assam': 'IN-AS',
    'bihar': 'IN-BR',
    'chattisgarh': 'IN-CT',
    'chhattisgarh': 'IN-CT',
    'goa': 'IN-GA',
    'gujarat': 'IN-GJ',
    'haryana': 'IN-HR',
    'himachal pradesh': 'IN-HP',
    'jharkhand': 'IN-JH',
    'jharkhand#': 'IN-JH',
    'karnataka': 'IN-KA',
    'kerala': 'IN-KL',
    'madhya pradesh': 'IN-MP',
    'madhya pradesh#': 'IN-MP',
    'maharashtra': 'IN-MH',
    'manipur': 'IN-MN',
    'meghalaya': 'IN-ML',
    'mizoram': 'IN-MZ',
    'nagaland': 'IN-NL',
    'nagaland#': 'IN-NL',
    'odisha': 'IN-OR',
    'orissa': 'IN-OR',
    'punjab': 'IN-PB',
    'rajasthan': 'IN-RJ',
    'sikkim': 'IN-SK',
    'tamil nadu': 'IN-TN',
    'tamilnadu': 'IN-TN',
    'telengana': 'IN-TG',
    'telangana': 'IN-TG',
    'tripura': 'IN-TR',
    'uttarakhand': 'IN-UT',
    'uttaranchal': 'IN-UT',
    'uttar pradesh': 'IN-UP',
    'west bengal': 'IN-WB',
    'andaman and nicobar islands': 'IN-AN',
    'andaman & nicobar islands': 'IN-AN',
    'andaman & n. island': 'IN-AN',
    'andaman & n island': 'IN-AN',
    'a & n islands': 'IN-AN',
    'chandigarh': 'IN-CH',
    'dadra and nagar haveli': 'IN-DN',
    'dadra & nagar haveli': 'IN-DN',
    'dadar nagar haveli': 'IN-DN',
    'daman and diu': 'IN-DD',
    'daman & diu': 'IN-DD',
    'dadra and nagar haveli and daman and diu': 'IN-DN_DD',
    'the dadra and nagar haveli and daman and diu': 'IN-DN_DD',
    'dnh & dd': 'IN-DN_DD',
    'delhi': 'IN-DL',
    'nct of delhi': 'IN-DL',
    'jammu and kashmir': 'IN-JK',
    'jammu & kashmir': 'IN-JK',
    'ladakh': 'IN-LA',
    'lakshadweep': 'IN-LD',
    'lakshwadeep': 'IN-LD',
    'pondicherry': 'IN-PY',
    'puducherry': 'IN-PY',
    'puduchery': 'IN-PY',
}

# Canonical Data Commons DCIDs for India and all Indian States/UTs (KG-verified).
INDIA_ISO_TO_DCID: Dict[str, str] = {
    'IN': 'country/IND',
    'IN-AN': 'wikidataId/Q40888',
    'IN-AP': 'wikidataId/Q1159',
    'IN-AR': 'wikidataId/Q1162',
    'IN-AS': 'wikidataId/Q1164',
    'IN-BR': 'wikidataId/Q1165',
    'IN-CH': 'wikidataId/Q43433',
    'IN-CT': 'wikidataId/Q1168',
    'IN-DD': 'wikidataId/Q66710',
    'IN-DL': 'wikidataId/Q1353',
    'IN-DN': 'wikidataId/Q46107',
    'IN-DN_DD': 'wikidataId/Q77997266',
    'IN-GA': 'wikidataId/Q1171',
    'IN-GJ': 'wikidataId/Q1061',
    'IN-HP': 'wikidataId/Q1177',
    'IN-HR': 'wikidataId/Q1174',
    'IN-JH': 'wikidataId/Q1184',
    'IN-JK': 'wikidataId/Q66278313',
    'IN-KA': 'wikidataId/Q1185',
    'IN-KL': 'wikidataId/Q1186',
    'IN-LA': 'wikidataId/Q200667',
    'IN-LD': 'wikidataId/Q26927',
    'IN-MH': 'wikidataId/Q1191',
    'IN-ML': 'wikidataId/Q1195',
    'IN-MN': 'wikidataId/Q1193',
    'IN-MP': 'wikidataId/Q1188',
    'IN-MZ': 'wikidataId/Q1502',
    'IN-NL': 'wikidataId/Q1599',
    'IN-OR': 'wikidataId/Q22048',
    'IN-PB': 'wikidataId/Q22424',
    'IN-PY': 'wikidataId/Q66743',
    'IN-RJ': 'wikidataId/Q1437',
    'IN-SK': 'wikidataId/Q1505',
    'IN-TG': 'wikidataId/Q677037',
    'IN-TN': 'wikidataId/Q1445',
    'IN-TR': 'wikidataId/Q1363',
    'IN-UP': 'wikidataId/Q1498',
    'IN-UT': 'wikidataId/Q1499',
    'IN-WB': 'wikidataId/Q1356',
}

# Canonical mapping from ISO 3166-2 State/UT codes to uppercase StateName values
# in india_nhm_lgd_districts.csv (used to normalize explicit State columns).
INDIA_ISO_TO_LGD_STATE_NAME: Dict[str, str] = {
    'IN-AN': 'ANDAMAN AND NICOBAR ISLANDS',
    'IN-AP': 'ANDHRA PRADESH',
    'IN-AR': 'ARUNACHAL PRADESH',
    'IN-AS': 'ASSAM',
    'IN-BR': 'BIHAR',
    'IN-CH': 'CHANDIGARH',
    'IN-CT': 'CHHATTISGARH',
    'IN-DD': 'THE DADRA AND NAGAR HAVELI AND DAMAN AND DIU',
    'IN-DL': 'DELHI',
    'IN-DN': 'THE DADRA AND NAGAR HAVELI AND DAMAN AND DIU',
    'IN-DN_DD': 'THE DADRA AND NAGAR HAVELI AND DAMAN AND DIU',
    'IN-GA': 'GOA',
    'IN-GJ': 'GUJARAT',
    'IN-HP': 'HIMACHAL PRADESH',
    'IN-HR': 'HARYANA',
    'IN-JH': 'JHARKHAND',
    'IN-JK': 'JAMMU AND KASHMIR',
    'IN-KA': 'KARNATAKA',
    'IN-KL': 'KERALA',
    'IN-LA': 'LADAKH',
    'IN-LD': 'LAKSHADWEEP',
    'IN-MH': 'MAHARASHTRA',
    'IN-ML': 'MEGHALAYA',
    'IN-MN': 'MANIPUR',
    'IN-MP': 'MADHYA PRADESH',
    'IN-MZ': 'MIZORAM',
    'IN-NL': 'NAGALAND',
    'IN-OR': 'ODISHA',
    'IN-PB': 'PUNJAB',
    'IN-PY': 'PUDUCHERRY',
    'IN-RJ': 'RAJASTHAN',
    'IN-SK': 'SIKKIM',
    'IN-TG': 'TELANGANA',
    'IN-TN': 'TAMIL NADU',
    'IN-TR': 'TRIPURA',
    'IN-UP': 'UTTAR PRADESH',
    'IN-UT': 'UTTARAKHAND',
    'IN-WB': 'WEST BENGAL',
}


def normalize_lgd_state_name(raw_state: str) -> str:
    """Normalizes a raw State/UT label to the canonical uppercase LGD StateName."""
    cleaned = str(raw_state).strip()
    if not cleaned:
        return ''
    iso_code = INDIA_STATE_ISO_CODES.get(cleaned.lower())
    if iso_code and iso_code in INDIA_ISO_TO_LGD_STATE_NAME:
        return INDIA_ISO_TO_LGD_STATE_NAME[iso_code]
    return cleaned.upper()


# Explicit (STATE_UPPER, DISTRICT_UPPER) -> 3-digit LGD code overrides for historical
# district renames and twin district names across states.
EXPLICIT_DISTRICT_ALIASES: Dict[Tuple[str, str], str] = {
    ('ANDHRA PRADESH', 'NELLORE'): '515',
    ('ASSAM', 'NORTH CACHAR HILLS'): '299',
    ('CHHATTISGARH', 'KAWARDHA'): '382',
    ('DELHI', 'EAST'): '078',
    ('DELHI', 'NORTH'): '080',
    ('DELHI', 'SOUTH'): '083',
    ('DELHI', 'WEST'): '085',
    ('KARNATAKA', 'BIJAPUR'): '530',
    ('MAHARASHTRA', 'RAIGARH'): '491',
    ('SIKKIM', 'EAST'): '225',
    ('SIKKIM', 'NORTH'): '226',
    ('SIKKIM', 'SOUTH'): '227',
    ('SIKKIM', 'WEST'): '228',
    ('UTTAR PRADESH', 'ALLAHABAD'): '120',
    ('UTTAR PRADESH', 'FAIZABAD'): '140',
    ('UTTAR PRADESH', 'SANT KABIR NAGAR'): '178',
    ('UTTAR PRADESH', 'SANT RAVIDAS NAGAR'): '179',
    ('UTTARAKHAND', 'GARHWAL'): '052',
    ('WEST BENGAL', 'HAORA'): '313',
    ('WEST BENGAL', 'NORTH 24 PARGANAS'): '303',
    ('WEST BENGAL', 'NORTH TWENTY FOUR PARGANAS'): '303',
    ('WEST BENGAL', 'SOUTH 24 PARGANAS'): '304',
    ('WEST BENGAL', 'SOUTH TWENTY FOUR PARGANAS'): '304',
}

# Mizoram HMIS splits Aizawl district into two sub-district health zones
# (Aizawl East and Aizawl West) without individual LGD codes; percentages cannot be
# summed across sub-zones without denominators and emitting one zone under full-district
# LGD 261 would undercount Aizawl. Exclude these two sub-district rows explicitly.
EXCLUDED_SUBDISTRICT_HEALTH_ZONES: Set[str] = {
    'AIZAWL EAST',
    'AIZAWL WEST',
}

_RESERVED_PVMAP_KEYS: Set[str] = {
    'PlaceKey',
    'Date',
    'Level:State',
    'Level:District',
}

_SIKKIM_DISTRICTS_UPPER: Set[str] = {
    'EAST',
    'NORTH',
    'SOUTH',
    'WEST',
    'EAST DISTRICT',
    'NORTH DISTRICT',
    'SOUTH DISTRICT',
    'WEST DISTRICT',
    'EAST SIKKIM',
    'NORTH SIKKIM',
    'SOUTH SIKKIM',
    'WEST SIKKIM',
}

_NON_NUMERIC_PLACEHOLDERS: Set[str] = {
    '',
    '-',
    '--',
    'na',
    'n/a',
    'nan',
    'null',
    'none',
    'nil',
    'nr',
}


def normalize_indicator_key(text: str) -> str:
    """Normalizes an HMIS indicator header to lowercase alphanumeric tokens."""
    normalized = str(text).strip().lower()
    normalized = normalized.replace('%', 'percent ')
    normalized = re.sub(r'[^a-z0-9]+', ' ', normalized)
    return re.sub(r'\s+', ' ', normalized).strip()


def parse_fiscal_year_metadata(filename: str) -> Tuple[str, str]:
    """Extracts (short_fy_label, observation_date) from an HMIS workbook filename.

    Examples:
      '2008-09.xls' -> ('2008-09', '2009-03')
      '2019-2020.xlsx' -> ('2019-20', '2020-03')
      'HMIS_State_2024-25.xlsx' -> ('2024-25', '2025-03')

    Raises:
      ValueError: If no Indian financial year range (YYYY-YY or YYYY-YYYY) is found
        or the end year is not start_year + 1.
    """
    stem = os.path.splitext(os.path.basename(filename))[0]
    match = re.search(r'(\d{4})\s*[-_]\s*(\d{2,4})', stem)
    if not match:
        raise ValueError(
            f'Cannot extract financial year (YYYY-YY or YYYY-YYYY) from filename: {filename!r}'
        )
    start_year = int(match.group(1))
    end_token = match.group(2)
    if len(end_token) == 2:
        century = (start_year // 100) * 100
        end_year = century + int(end_token)
        if end_year < start_year:
            end_year += 100
    else:
        end_year = int(end_token)
    if end_year != start_year + 1:
        raise ValueError(
            f'Invalid financial year span {start_year}-{end_year} in filename: {filename!r}'
        )
    short_fy = f'{start_year}-{str(end_year)[-2:]}'
    obs_date = f'{end_year:04d}-03'
    return short_fy, obs_date


def load_target_indicator_keys(pv_map_path: str) -> List[str]:
    """Loads ordered normalized HMIS indicator keys from india_nhm_pvmap.csv."""
    keys: List[str] = []
    seen: Set[str] = set()
    with open(pv_map_path, mode='r', encoding='utf-8', newline='') as f:
        reader = csv.reader(f)
        for row in reader:
            if not row:
                continue
            key = row[0].strip()
            if not key or key.startswith('#') or key in _RESERVED_PVMAP_KEYS:
                continue
            if key not in seen:
                keys.append(key)
                seen.add(key)
    if not keys:
        raise ValueError(f'No indicator keys found in PV map: {pv_map_path}')
    return keys


def _is_html_workbook(filepath: str) -> bool:
    """Detects whether an .xls file is actually an HTML table export (SAS/HMIS)."""
    with open(filepath, 'rb') as f:
        head = f.read(512).lstrip().lower()
    return (head.startswith(b'<html') or head.startswith(b'<!doctype') or
            b'<table' in head or b'<html' in head)


def _clean_numeric_cell(value: object) -> str:
    """Returns a cleaned numeric string, or empty string for NaN/placeholder cells."""
    if value is None or pd.isna(value):
        return ''
    text = str(value).strip()
    if text.lower() in _NON_NUMERIC_PLACEHOLDERS:
        return ''
    cleaned = text.replace(',', '').strip()
    try:
        float(cleaned)
    except ValueError:
        return ''
    return cleaned


def _atomic_write_csv(
    output_path: str,
    fieldnames: Sequence[str],
    rows: Sequence[Dict[str, str]],
) -> None:
    """Writes rows atomically to output_path via a temporary file and os.replace."""
    output_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(output_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=output_dir, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, output_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def sync_raw_files_from_gcs(gcs_prefix: str,
                            local_raw_dir: str) -> Dict[str, int]:
    """Copies verbatim raw State and District HMIS workbooks from GCS to local_raw_dir."""
    counts: Dict[str, int] = {'states': 0, 'districts': 0}
    prefix = gcs_prefix.rstrip('/')
    for subdir in ('states', 'districts'):
        dst_dir = os.path.join(local_raw_dir, subdir)
        os.makedirs(dst_dir, exist_ok=True)
        matched: List[str] = []
        for ext in ('*.xls', '*.xlsx'):
            pattern = f'{prefix}/{subdir}/{ext}'
            matched.extend(file_util.file_get_matching(pattern))
        matched = sorted(set(matched))
        if not matched:
            raise FileNotFoundError(
                f'No raw .xls/.xlsx workbooks found under {prefix}/{subdir}/')
        for src_uri in matched:
            filename = os.path.basename(src_uri)
            dst_path = os.path.join(dst_dir, filename)
            logging.info('Copying %s -> %s', src_uri, dst_path)
            file_util.file_copy(src_uri, dst_path)
            counts[subdir] += 1
    logging.info(
        'Synced %d state and %d district raw workbooks from %s',
        counts['states'],
        counts['districts'],
        gcs_prefix,
    )
    return counts


class LgdDistrictResolver:
    """Deterministic state-aware resolver mapping HMIS district names to LGD codes and DCIDs."""

    def __init__(self, lgd_csv_path: str):
        self.state_to_entries: Dict[str, List[Tuple[str, str, str]]] = {}
        self.dname_to_states: Dict[str, Set[str]] = {}
        self.valid_codes: Set[str] = set()
        self.code_to_dcid: Dict[str, str] = {}
        self._load(lgd_csv_path)

    def _load(self, lgd_csv_path: str) -> None:
        with open(lgd_csv_path, mode='r', encoding='utf-8', newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                state = row['StateName'].strip().upper()
                code = row['DistrictCode'].strip().zfill(3)
                dname = row['DistrictName'].strip().upper()
                alt = (row.get('AlternateLabel') or '').strip().upper()
                dcid = (row.get('dcid') or '').strip()
                if not dcid:
                    raise ValueError(
                        f'Missing DCID for LGD district code {code} ({state} / {dname}) in {lgd_csv_path}'
                    )
                if code in self.code_to_dcid and self.code_to_dcid[code] != dcid:
                    raise ValueError(
                        f'Conflicting DCIDs for LGD district code {code} in {lgd_csv_path}: '
                        f'{self.code_to_dcid[code]} vs {dcid}')
                self.valid_codes.add(code)
                self.code_to_dcid[code] = dcid
                self.state_to_entries.setdefault(state, []).append(
                    (dname, alt, code))
                self.dname_to_states.setdefault(dname, set()).add(state)
                if alt:
                    self.dname_to_states.setdefault(alt, set()).add(state)
        if not self.valid_codes:
            raise ValueError(
                f'Loaded 0 districts from LGD crosswalk: {lgd_csv_path}')

    def infer_block_state(self, district_names: Sequence[str]) -> str:
        """Infers the Indian State/UT name for a contiguous block of districts."""
        upper_names = [d.upper().strip() for d in district_names if d.strip()]
        if upper_names and set(upper_names) <= _SIKKIM_DISTRICTS_UPPER and len(
                upper_names) <= 4:
            return 'SIKKIM'
        votes: Counter = Counter()
        all_keys = list(self.dname_to_states.keys())
        for dname in upper_names:
            if dname in self.dname_to_states:
                for st in self.dname_to_states[dname]:
                    votes[st] += 1
            else:
                matches = difflib.get_close_matches(dname,
                                                    all_keys,
                                                    n=1,
                                                    cutoff=0.85)
                if matches:
                    for st in self.dname_to_states[matches[0]]:
                        votes[st] += 1
        if not votes:
            return 'UNKNOWN'
        return votes.most_common(1)[0][0]

    def resolve(self, state: str, raw_district_name: str) -> Optional[str]:
        """Resolves (state, raw_district_name) to a 3-digit LGD code, or None."""
        st_upper = normalize_lgd_state_name(state)
        du = raw_district_name.upper().strip()
        if (st_upper, du) in EXPLICIT_DISTRICT_ALIASES:
            return EXPLICIT_DISTRICT_ALIASES[(st_upper, du)]

        # Handle historical administrative splits/mergers across years.
        candidate_states = [st_upper]
        if st_upper == 'JAMMU AND KASHMIR':
            candidate_states.append('LADAKH')
        elif st_upper == 'LADAKH':
            candidate_states.append('JAMMU AND KASHMIR')
        elif st_upper == 'ANDHRA PRADESH':
            candidate_states.append('TELANGANA')
        elif st_upper == 'TELANGANA':
            candidate_states.append('ANDHRA PRADESH')
        elif st_upper in ('DADRA AND NAGAR HAVELI', 'DAMAN AND DIU',
                          'DADRA AND NAGAR HAVELI AND DAMAN AND DIU'):
            candidate_states.append(
                'THE DADRA AND NAGAR HAVELI AND DAMAN AND DIU')

        entries: List[Tuple[str, str, str]] = []
        for cand in candidate_states:
            entries.extend(self.state_to_entries.get(cand, []))

        # 1. Exact match on canonical DistrictName or AlternateLabel.
        for dname, alt, code in entries:
            if du == dname or (alt and du == alt):
                return code

        # 2. Alphanumeric-normalized match within candidate state(s).
        du_alnum = re.sub(r'[^A-Z0-9]+', '', du)
        for dname, alt, code in entries:
            if du_alnum == re.sub(r'[^A-Z0-9]+', '', dname):
                return code
            if alt and du_alnum == re.sub(r'[^A-Z0-9]+', '', alt):
                return code

        # 3. State-scoped fuzzy fallback for minor HMIS spelling variations
        #    (e.g., 'Anugul' vs 'Angul', 'Bagalkote' vs 'Bagalkot').
        names = [dname for dname, _, _ in entries]
        close = difflib.get_close_matches(du, names, n=1, cutoff=0.78)
        if close:
            for dname, _, code in entries:
                if dname == close[0]:
                    return code
        alts = [alt for _, alt, _ in entries if alt]
        close_alt = difflib.get_close_matches(du, alts, n=1, cutoff=0.78)
        if close_alt:
            for _, alt, code in entries:
                if alt == close_alt[0]:
                    return code
        return None


def _matches_fy_label(cell_text: str, short_fy: str) -> bool:
    """Checks whether a year subheader matches target short_fy (e.g. '2019-20')."""
    text = str(cell_text).strip()
    if text == short_fy:
        return True
    start_yr = short_fy[:4]
    end_yr = f'{int(start_yr) + 1:04d}'
    return text in (f'{start_yr}-{end_yr}', f'{start_yr} - {short_fy[-2:]}',
                    f'{start_yr} - {end_yr}')


def _parse_state_workbook(
    filepath: str,
    target_keys: Set[str],
) -> List[Dict[str, str]]:
    """Parses one State-level HMIS workbook (.xls HTML table or .xlsx) into normalized rows."""
    short_fy, obs_date = parse_fiscal_year_metadata(filepath)
    if _is_html_workbook(filepath):
        tables = pd.read_html(filepath)
        if not tables:
            raise ValueError(
                f'No HTML tables found in state workbook: {filepath}')
        raw_df = tables[0]
    else:
        ext = os.path.splitext(filepath)[1].lower()
        engine = 'openpyxl' if ext == '.xlsx' else None
        raw_df = pd.read_excel(filepath, engine=engine)

    # Extract state series and indicator->series mapping for both MultiIndex (SAS HTML)
    # and flat/2-row header Excel exports.
    indicator_series: Dict[str, pd.Series] = {}
    state_series: Optional[pd.Series] = None

    if isinstance(raw_df.columns, pd.MultiIndex):
        # Standard HMIS SAS HTML export: 3 header levels (index_num, indicator_name, fy).
        df = raw_df.copy()
        if df.columns.nlevels >= 3:
            df.columns = df.columns.droplevel(0)
        df = df.drop_duplicates().reset_index(drop=True)
        # Locate State name column (usually ('Indicators', 'Indicators.1') or column 1).
        for ci, col_tuple in enumerate(df.columns):
            lvl0 = str(col_tuple[0]).strip().lower()
            lvl1 = str(col_tuple[1]).strip().lower()
            if 'indicator' in lvl0 and ('indicators.1' in lvl1 or
                                        'state' in lvl1):
                state_series = df.iloc[:, ci]
                break
        if state_series is None:
            state_series = df.iloc[:, 1]

        for ci, col_tuple in enumerate(df.columns):
            ind_name = str(col_tuple[0]).strip()
            yr_label = str(col_tuple[1]).strip()
            norm_key = normalize_indicator_key(ind_name)
            if norm_key in target_keys and _matches_fy_label(
                    yr_label, short_fy):
                if norm_key not in indicator_series:
                    indicator_series[norm_key] = df.iloc[:, ci]
    else:
        # Flat Excel workbook where row 0 may contain FY subheaders (like 2019-20 / 2018-19).
        df = raw_df.copy()
        first_row_vals = [str(v).strip() for v in df.iloc[0].tolist()
                         ] if len(df) else []
        has_fy_subheader = any(
            _matches_fy_label(v, short_fy) for v in first_row_vals)
        data_start = 1 if has_fy_subheader else 0
        # Skip leading blank/header rows after FY subheader.
        while data_start < len(df):
            row_vals = df.iloc[data_start, :min(2, df.shape[1])].tolist()
            if any(
                    pd.notna(v) and str(v).strip().lower() not in (
                        '', 'indicators', 'indicators.1', 'state', 'state/ut')
                    for v in row_vals):
                break
            data_start += 1
        data_df = df.iloc[data_start:].reset_index(drop=True)
        # Pick the column containing recognizable state names (col 1 or col 0).
        col_idx_state = 1 if data_df.shape[1] > 1 else 0
        for ci in range(min(3, data_df.shape[1])):
            sample_vals = {
                str(v).strip().lower() for v in data_df.iloc[:10, ci].dropna()
            }
            if sample_vals & set(INDIA_STATE_ISO_CODES.keys()):
                col_idx_state = ci
                break
        state_series = data_df.iloc[:, col_idx_state]

        last_indicator = ''
        for ci, col_name in enumerate(df.columns):
            col_str = str(col_name).strip()
            if not col_str.startswith('Unnamed:'):
                last_indicator = col_str
            norm_key = normalize_indicator_key(last_indicator)
            if norm_key not in target_keys:
                continue
            if has_fy_subheader:
                yr_label = first_row_vals[ci]
                if not _matches_fy_label(yr_label, short_fy):
                    continue
            if norm_key not in indicator_series:
                indicator_series[norm_key] = data_df.iloc[:, ci]

    if not indicator_series:
        raise ValueError(
            f'Matched 0 target HMIS indicators in state workbook {filepath} for FY {short_fy}'
        )

    rows: List[Dict[str, str]] = []
    unmapped_states: List[str] = []
    seen_keys: Set[Tuple[str, str]] = set()
    for idx, raw_state in state_series.items():
        if pd.isna(raw_state):
            continue
        state_str = str(raw_state).strip()
        if not state_str or state_str.lower() in ('indicators', 'indicators.1',
                                                  'state', 'state/ut'):
            continue
        iso_code = INDIA_STATE_ISO_CODES.get(state_str.lower())
        if not iso_code:
            unmapped_states.append(state_str)
            continue
        place_key = INDIA_ISO_TO_DCID.get(iso_code)
        if not place_key:
            raise ValueError(
                f'Missing DCID mapping for ISO code {iso_code!r} (raw={state_str!r}) in {filepath}'
            )
        if (place_key, obs_date) in seen_keys:
            raise ValueError(
                f'Duplicate state key {(place_key, obs_date)} (raw={state_str!r}) in {filepath}'
            )
        seen_keys.add((place_key, obs_date))
        row: Dict[str, str] = {
            'Level': 'Level:State',
            'PlaceKey': place_key,
            'Date': obs_date,
        }
        for norm_key, series in indicator_series.items():
            row[norm_key] = _clean_numeric_cell(series.iloc[idx])
        rows.append(row)

    if unmapped_states:
        raise ValueError(
            f'Unmapped State/UT names in {filepath}: {sorted(set(unmapped_states))}'
        )
    if not rows:
        raise ValueError(f'Extracted 0 state rows from {filepath}')
    return rows


def _split_district_state_blocks(
    data_df: pd.DataFrame,
    sn_col: int,
    district_col: int,
    explicit_state_col: Optional[int],
) -> List[Tuple[Optional[str], List[Tuple[int, str]]]]:
    """Groups district rows into state blocks for deterministic LGD disambiguation."""
    if explicit_state_col is not None:
        by_state: Dict[str, List[Tuple[int, str]]] = {}
        for row_idx in range(len(data_df)):
            raw_d = data_df.iat[row_idx, district_col]
            raw_s = data_df.iat[row_idx, explicit_state_col]
            if pd.isna(raw_d) or not str(raw_d).strip():
                continue
            st_val = (normalize_lgd_state_name(str(raw_s))
                      if pd.notna(raw_s) else '')
            by_state.setdefault(st_val, []).append(
                (row_idx, str(raw_d).strip()))
        return [(st or None, entries) for st, entries in by_state.items()]

    blocks: List[Tuple[Optional[str], List[Tuple[int, str]]]] = []
    current: List[Tuple[int, str]] = []
    prev_sn: Optional[float] = None
    prev_dname = ''
    for row_idx in range(len(data_df)):
        raw_d = data_df.iat[row_idx, district_col]
        if pd.isna(raw_d):
            continue
        dname = str(raw_d).strip()
        if not dname or dname.lower() in ('indicators', 'indicators.1',
                                          'district', 'all india'):
            continue
        raw_sn = data_df.iat[row_idx, sn_col]
        sn_val: Optional[float] = None
        if pd.notna(raw_sn):
            try:
                sn_val = float(str(raw_sn).strip())
            except ValueError:
                sn_val = None

        is_new_block = False
        if current:
            if sn_val == 1.0:
                is_new_block = True
            elif prev_sn is not None and sn_val is not None and sn_val <= prev_sn:
                is_new_block = True
            elif (prev_dname and dname[0].upper() < prev_dname[0].upper() and
                  prev_dname[0].upper() >= 'T' and dname[0].upper() <= 'C'):
                # Catches files (such as 2018-2019.xlsx) where a state boundary omits
                # resetting the serial number to 1 (e.g., Yamunanagar -> Bilaspur).
                is_new_block = True

        if is_new_block:
            blocks.append((None, current))
            current = []
        current.append((row_idx, dname))
        prev_sn = sn_val
        prev_dname = dname
    if current:
        blocks.append((None, current))
    return blocks


def _parse_district_workbook(
    filepath: str,
    target_keys: Set[str],
    resolver: LgdDistrictResolver,
) -> Tuple[List[Dict[str, str]], int]:
    """Parses one District-level HMIS workbook (.xlsx/.xls) into normalized rows."""
    short_fy, obs_date = parse_fiscal_year_metadata(filepath)
    if _is_html_workbook(filepath):
        tables = pd.read_html(filepath)
        if not tables:
            raise ValueError(
                f'No HTML tables found in district workbook: {filepath}')
        raw_df = tables[0]
    else:
        ext = os.path.splitext(filepath)[1].lower()
        engine = 'openpyxl' if ext == '.xlsx' else None
        raw_df = pd.read_excel(filepath, engine=engine)

    if raw_df.empty:
        raise ValueError(f'Empty district workbook: {filepath}')

    is_multiindex = isinstance(raw_df.columns, pd.MultiIndex)
    has_multiindex_fy = is_multiindex and any(
        len(c) >= 2 and _matches_fy_label(str(c[-1]).strip(), short_fy)
        for c in raw_df.columns)
    first_row_vals = [str(v).strip() for v in raw_df.iloc[0].tolist()]
    has_fy_subheader = (not has_multiindex_fy) and any(
        _matches_fy_label(v, short_fy) for v in first_row_vals)

    # Identify the first data row dynamically (no blind iloc[2:] slice).
    data_start = 1 if has_fy_subheader else 0
    while data_start < len(raw_df):
        row_vals = raw_df.iloc[data_start, :min(3, raw_df.shape[1])].tolist()
        non_empty = [
            str(v).strip()
            for v in row_vals
            if pd.notna(v) and str(v).strip().lower() not in ('', 'indicators',
                                                              'indicators.1',
                                                              's.no.', 'sr.no.')
        ]
        if non_empty:
            break
        data_start += 1

    data_df = raw_df.iloc[data_start:].reset_index(drop=True)

    # Detect explicit State/District columns if present in newer HMIS exports;
    # historical workbooks place serial number in col 0 and district name in col 2.
    explicit_state_col: Optional[int] = None
    sn_col = 0
    district_col = 2
    for ci, col in enumerate(raw_df.columns[:5]):
        parts = ([str(p).strip().lower() for p in col] if isinstance(
            col, tuple) else [str(col).strip().lower()])
        if any(p in ('state', 'state name', 'state/ut') for p in parts):
            explicit_state_col = ci
        elif any(p in ('district', 'district name') for p in parts):
            district_col = ci

    # Map normalized target indicator keys to their exact target-FY column index.
    indicator_col_idx: Dict[str, int] = {}
    if is_multiindex:
        for ci, col_tuple in enumerate(raw_df.columns):
            if len(col_tuple) >= 2:
                ind_name = str(col_tuple[-2]).strip()
                yr_label = str(col_tuple[-1]).strip()
            else:
                ind_name = str(col_tuple[0]).strip()
                yr_label = ''
            norm_key = normalize_indicator_key(ind_name)
            if norm_key not in target_keys:
                continue
            if has_multiindex_fy and not _matches_fy_label(yr_label, short_fy):
                continue
            if has_fy_subheader and not _matches_fy_label(
                    first_row_vals[ci], short_fy):
                continue
            if norm_key not in indicator_col_idx:
                indicator_col_idx[norm_key] = ci
    else:
        last_indicator = ''
        for ci, col_name in enumerate(raw_df.columns):
            col_str = str(col_name).strip()
            if not col_str.startswith('Unnamed:'):
                last_indicator = col_str
            norm_key = normalize_indicator_key(last_indicator)
            if norm_key not in target_keys:
                continue
            if has_fy_subheader:
                yr_label = first_row_vals[ci]
                if not _matches_fy_label(yr_label, short_fy):
                    continue
            if norm_key not in indicator_col_idx:
                indicator_col_idx[norm_key] = ci

    if not indicator_col_idx:
        raise ValueError(
            f'Matched 0 target HMIS indicators in district workbook {filepath} for FY {short_fy}'
        )

    blocks = _split_district_state_blocks(data_df, sn_col, district_col,
                                          explicit_state_col)
    rows: List[Dict[str, str]] = []
    seen_keys: Dict[Tuple[str, str], Tuple[str, str]] = {}
    unresolved: List[Tuple[str, str]] = []
    excluded_subdistrict_count = 0

    for explicit_state, entries in blocks:
        inferred_state = explicit_state or resolver.infer_block_state(
            [d for _, d in entries])
        for row_idx, raw_district in entries:
            if raw_district.upper().strip(
            ) in EXCLUDED_SUBDISTRICT_HEALTH_ZONES:
                excluded_subdistrict_count += 1
                continue
            lgd_code = resolver.resolve(inferred_state, raw_district)
            if not lgd_code:
                unresolved.append((inferred_state, raw_district))
                continue
            place_key = resolver.code_to_dcid.get(lgd_code)
            if not place_key:
                raise ValueError(
                    f'Missing DCID mapping for LGD code {lgd_code!r} '
                    f'({inferred_state}, {raw_district!r}) in {filepath}')
            dedup_key = (place_key, obs_date)
            if dedup_key in seen_keys:
                prev_state, prev_name = seen_keys[dedup_key]
                raise ValueError(
                    f'Duplicate district key {dedup_key} in {filepath}: '
                    f'({prev_state}, {prev_name!r}) vs ({inferred_state}, {raw_district!r})'
                )
            seen_keys[dedup_key] = (inferred_state, raw_district)
            row: Dict[str, str] = {
                'Level': 'Level:District',
                'PlaceKey': place_key,
                'Date': obs_date,
            }
            for norm_key, ci in indicator_col_idx.items():
                row[norm_key] = _clean_numeric_cell(data_df.iat[row_idx, ci])
            rows.append(row)

    if unresolved:
        raise ValueError(
            f'Unresolved districts in {filepath} ({len(unresolved)}): {unresolved[:15]}'
        )
    if not rows:
        raise ValueError(f'Extracted 0 district rows from {filepath}')
    return rows, excluded_subdistrict_count


def _discover_workbooks(directory: str) -> List[str]:
    """Returns sorted list of .xls/.xlsx files in directory."""
    if not os.path.isdir(directory):
        raise FileNotFoundError(
            f'Raw workbook directory does not exist: {directory}')
    files = [
        os.path.join(directory, name)
        for name in sorted(os.listdir(directory))
        if os.path.splitext(name)[1].lower() in (
            '.xls', '.xlsx') and not name.startswith('~$')
    ]
    if not files:
        raise FileNotFoundError(f'No .xls/.xlsx workbooks found in {directory}')
    return files


def process_all_workbooks(
    raw_dir: str,
    output_dir: str,
    pv_map_path: str,
    lgd_csv_path: str,
) -> Dict[str, int]:
    """Normalizes all State and District HMIS workbooks into StatVarProcessor input CSVs."""
    ordered_keys = load_target_indicator_keys(pv_map_path)
    target_key_set = set(ordered_keys)
    resolver = LgdDistrictResolver(lgd_csv_path)

    # 1. Process State-level workbooks.
    state_files = _discover_workbooks(os.path.join(raw_dir, 'states'))
    state_rows: List[Dict[str, str]] = []
    state_seen_keys: Set[Tuple[str, str]] = set()
    state_used_keys: Set[str] = set()
    for filepath in state_files:
        file_rows = _parse_state_workbook(filepath, target_key_set)
        for row in file_rows:
            k = (row['PlaceKey'], row['Date'])
            if k in state_seen_keys:
                raise ValueError(
                    f'Duplicate state observation key {k} across files ({filepath})'
                )
            state_seen_keys.add(k)
            state_used_keys.update(col for col in row if col in target_key_set)
            state_rows.append(row)
    state_columns = ['Level', 'PlaceKey', 'Date'
                    ] + [k for k in ordered_keys if k in state_used_keys]
    state_csv_path = os.path.join(output_dir, 'india_nhm_states.csv')
    _atomic_write_csv(state_csv_path, state_columns, state_rows)
    logging.info(
        'Wrote %d state rows across %d workbooks (%d indicator columns) to %s',
        len(state_rows),
        len(state_files),
        len(state_columns) - 3,
        state_csv_path,
    )

    # 2. Process District-level workbooks.
    district_files = _discover_workbooks(os.path.join(raw_dir, 'districts'))
    district_rows: List[Dict[str, str]] = []
    district_seen_keys: Set[Tuple[str, str]] = set()
    district_used_keys: Set[str] = set()
    total_excluded_subdistricts = 0
    for filepath in district_files:
        file_rows, excluded_cnt = _parse_district_workbook(
            filepath, target_key_set, resolver)
        total_excluded_subdistricts += excluded_cnt
        for row in file_rows:
            k = (row['PlaceKey'], row['Date'])
            if k in district_seen_keys:
                raise ValueError(
                    f'Duplicate district observation key {k} across files ({filepath})'
                )
            district_seen_keys.add(k)
            district_used_keys.update(
                col for col in row if col in target_key_set)
            district_rows.append(row)
    district_columns = ['Level', 'PlaceKey', 'Date'
                       ] + [k for k in ordered_keys if k in district_used_keys]
    district_csv_path = os.path.join(output_dir, 'india_nhm_districts.csv')
    _atomic_write_csv(district_csv_path, district_columns, district_rows)
    logging.info(
        'Wrote %d district rows across %d workbooks (%d indicator columns; '
        'excluded %d sub-district health zone rows) to %s',
        len(district_rows),
        len(district_files),
        len(district_columns) - 3,
        total_excluded_subdistricts,
        district_csv_path,
    )

    return {
        'state_files': len(state_files),
        'state_rows': len(state_rows),
        'district_files': len(district_files),
        'district_rows': len(district_rows),
        'excluded_subdistrict_rows': total_excluded_subdistricts,
    }


def main(argv: Sequence[str]) -> None:
    del argv
    if not FLAGS.skip_gcs_sync:
        sync_raw_files_from_gcs(FLAGS.gcs_source_prefix, FLAGS.raw_dir)
    stats = process_all_workbooks(
        raw_dir=FLAGS.raw_dir,
        output_dir=FLAGS.output_dir,
        pv_map_path=FLAGS.pv_map_path,
        lgd_csv_path=FLAGS.lgd_csv_path,
    )
    logging.info('IndiaNHM preprocessing complete: %s', stats)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
