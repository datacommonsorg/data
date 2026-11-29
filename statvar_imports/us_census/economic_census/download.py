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
"""Downloads and normalizes US Economic Census EWKS (.dat) archives.

Supports two execution modes:
  - auto_refresh (default): Dynamically discovers and processes quinquennial
    Economic Census releases starting from --start_year (default 2022) up to
    the current year.
  - historical: Processes historical releases (2002, 2007, 2012, 2017 by
    default; configurable via --end_year or --years).

Downloads reuse util/download_util_script.py:download_file() for HTTP retries,
streaming, Last-Modified staleness checks, and zip extraction. Raw archives and
extracted .dat/.txt files are preserved unchanged under --raw_dir, while
filtered and normalized UTF-8 CSV shards (deterministically grouped by US Census
Division and state FIPS, independent of year so multi-year time series remain in
a single shard) are published atomically to --shards_dir for parallel StatVar
Processor execution.
"""

import contextlib
import csv
import datetime
import glob
import os
import shutil
import sys
import tempfile
import time
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util.download_util_script import download_file

FLAGS = flags.FLAGS

_CENSUS_BASE_URL = (
    'https://www2.census.gov/programs-surveys/economic-census/data')

HISTORICAL_URLS: Dict[int, str] = {
    2002: f'{_CENSUS_BASE_URL}/2002/sector00/ec0200a1.zip',
    2007: f'{_CENSUS_BASE_URL}/2007/sector00/ec0700a1.zip',
    2012: f'{_CENSUS_BASE_URL}/2012/sector00/ec1200a1.zip',
    2017: f'{_CENSUS_BASE_URL}/2017/sector00/EC1700BASIC.zip',
}

# Only the 2007 EWKS file contains non-UTF-8 (latin-1) rows.
LATIN1_YEARS: FrozenSet[int] = frozenset({2007})

# Maps each 2-digit NAICS sector prefix to its RCPTOT output column stem,
# matching legacy generate_ewks_mcf.py (_RCPTOT_SUBCLASS_MAP).
SECTOR_TO_RCPTOT_COL: Dict[str, str] = {
    '00': 'RCPTOT_RECEIPTS_OR_REVENUE',
    '11': 'RCPTOT_RECEIPTS_OR_REVENUE',
    '21': 'RCPTOT_SHIPMENTS_OR_RECEIPTS',
    '22': 'RCPTOT_REVENUE',
    '23': 'RCPTOT_RECEIPTS_BILLINGS_OR_SALES',
    '31': 'RCPTOT_SHIPMENTS_OR_RECEIPTS',
    '32': 'RCPTOT_SHIPMENTS_OR_RECEIPTS',
    '33': 'RCPTOT_SHIPMENTS_OR_RECEIPTS',
    '42': 'RCPTOT_SALES',
    '44': 'RCPTOT_SALES',
    '45': 'RCPTOT_SALES',
    '48': 'RCPTOT_REVENUE',
    '49': 'RCPTOT_REVENUE',
    '51': 'RCPTOT_RECEIPTS_OR_REVENUE',
    '52': 'RCPTOT_REVENUE',
    '53': 'RCPTOT_REVENUE',
    '54': 'RCPTOT_RECEIPTS_OR_REVENUE',
    '55': 'RCPTOT_REVENUE',
    '56': 'RCPTOT_RECEIPTS',
    '61': 'RCPTOT_RECEIPTS_OR_REVENUE',
    '62': 'RCPTOT_RECEIPTS_OR_REVENUE',
    '71': 'RCPTOT_RECEIPTS_OR_REVENUE',
    '72': 'RCPTOT_SALES',
    '81': 'RCPTOT_RECEIPTS_OR_REVENUE',
    '92': 'RCPTOT_RECEIPTS_OR_REVENUE',
}

RCPTOT_COLUMNS: Tuple[str, ...] = (
    'RCPTOT_RECEIPTS_OR_REVENUE',
    'RCPTOT_SHIPMENTS_OR_RECEIPTS',
    'RCPTOT_REVENUE',
    'RCPTOT_RECEIPTS_BILLINGS_OR_SALES',
    'RCPTOT_SALES',
    'RCPTOT_RECEIPTS',
)

OUTPUT_FIELDNAMES: Tuple[str, ...] = (
    'YEAR',
    'LOCATION_DCID',
    'NAICS',
    'TYPOP',
    'TAXSTAT',
    'ESTAB',
    'ESTAB_SUPPRESSED',
    'PAYANN',
    'PAYANN_SUPPRESSED',
    'EMP',
    'EMP_SUPPRESSED',
    'FIRM',
    'FIRM_SUPPRESSED',
    *tuple(
        col for base in RCPTOT_COLUMNS for col in (base, f'{base}_SUPPRESSED')),
)

# Metric flags skipped without emitting an observation:
#   N/Q/X: not available, not comparable, or not applicable
#   s/r: superscripts
#   a..c, e..m: Census employee size-class range codes (non-numeric)
SKIP_FLAGS: FrozenSet[str] = frozenset({
    'N',
    'Q',
    'X',
    's',
    'r',
    'a',
    'b',
    'c',
    'e',
    'f',
    'g',
    'h',
    'i',
    'j',
    'k',
    'l',
    'm',
})
SUPPRESSED_FLAGS: FrozenSet[str] = frozenset({'S', 'D'})

VALID_TYPOP: FrozenSet[int] = frozenset({0, 10, 20})
VALID_TAXSTAT: FrozenSet[str] = frozenset({'00', 'T', 'Y', 'N'})

# Number of leading label columns in OUTPUT_FIELDNAMES (YEAR..TAXSTAT).
_NUM_LABEL_COLUMNS = 5

# Canonical 9 US Census Divisions used for deterministic, year-independent
# geographic sharding so every (place, StatVar) time series across all census
# years remains in the same shard and manifest.json:import_inputs entry.
CENSUS_DIVISIONS: Tuple[str, ...] = (
    'div1_new_england',
    'div2_mid_atlantic',
    'div3_east_north_central',
    'div4_west_north_central',
    'div5_south_atlantic',
    'div6_east_south_central',
    'div7_west_south_central',
    'div8_mountain',
    'div9_pacific_and_us',
)

# Maps every 2-digit state/territory FIPS code and 'US' to its US Census
# Division. National ('US') and US territories (AS/GU/MP/PR/VI) are grouped
# deterministically into div9_pacific_and_us so manifest.json stays fixed.
GEO_TO_DIVISION: Dict[str, str] = {
    # Division 1: New England
    '09': 'div1_new_england',
    '23': 'div1_new_england',
    '25': 'div1_new_england',
    '33': 'div1_new_england',
    '44': 'div1_new_england',
    '50': 'div1_new_england',
    # Division 2: Middle Atlantic
    '34': 'div2_mid_atlantic',
    '36': 'div2_mid_atlantic',
    '42': 'div2_mid_atlantic',
    # Division 3: East North Central
    '17': 'div3_east_north_central',
    '18': 'div3_east_north_central',
    '26': 'div3_east_north_central',
    '39': 'div3_east_north_central',
    '55': 'div3_east_north_central',
    # Division 4: West North Central
    '19': 'div4_west_north_central',
    '20': 'div4_west_north_central',
    '27': 'div4_west_north_central',
    '29': 'div4_west_north_central',
    '31': 'div4_west_north_central',
    '38': 'div4_west_north_central',
    '46': 'div4_west_north_central',
    # Division 5: South Atlantic
    '10': 'div5_south_atlantic',
    '11': 'div5_south_atlantic',
    '12': 'div5_south_atlantic',
    '13': 'div5_south_atlantic',
    '24': 'div5_south_atlantic',
    '37': 'div5_south_atlantic',
    '45': 'div5_south_atlantic',
    '51': 'div5_south_atlantic',
    '54': 'div5_south_atlantic',
    # Division 6: East South Central
    '01': 'div6_east_south_central',
    '21': 'div6_east_south_central',
    '28': 'div6_east_south_central',
    '47': 'div6_east_south_central',
    # Division 7: West South Central
    '05': 'div7_west_south_central',
    '22': 'div7_west_south_central',
    '40': 'div7_west_south_central',
    '48': 'div7_west_south_central',
    # Division 8: Mountain
    '04': 'div8_mountain',
    '08': 'div8_mountain',
    '16': 'div8_mountain',
    '30': 'div8_mountain',
    '32': 'div8_mountain',
    '35': 'div8_mountain',
    '49': 'div8_mountain',
    '56': 'div8_mountain',
    # Division 9: Pacific + US national + US territories (AS, GU, MP, PR, VI)
    '02': 'div9_pacific_and_us',
    '06': 'div9_pacific_and_us',
    '15': 'div9_pacific_and_us',
    '41': 'div9_pacific_and_us',
    '53': 'div9_pacific_and_us',
    'US': 'div9_pacific_and_us',
    '60': 'div9_pacific_and_us',
    '66': 'div9_pacific_and_us',
    '69': 'div9_pacific_and_us',
    '72': 'div9_pacific_and_us',
    '78': 'div9_pacific_and_us',
}


def get_division_for_geo(shard_geo: str) -> str:
    """Returns the canonical US Census Division ID for a state/territory geo."""
    geo = shard_geo.strip().upper()
    if geo in GEO_TO_DIVISION:
        return GEO_TO_DIVISION[geo]
    if geo.isdigit() and int(geo) >= 60:
        return 'div9_pacific_and_us'
    raise ValueError(f'Unknown geography shard key {shard_geo!r}: '
                     'cannot map to a US Census Division.')


def _define_flags() -> None:
    """Defines CLI flags for this script."""
    flags.DEFINE_enum(
        'mode',
        'auto_refresh',
        ['auto_refresh', 'historical'],
        'Execution mode: auto_refresh (2022+ dynamic discovery) or historical '
        '(2002-2017 static archives).',
    )
    flags.DEFINE_integer(
        'start_year',
        2022,
        'First Economic Census year for auto_refresh mode (must be a '
        'quinquennial census year ending in 2 or 7).',
    )
    flags.DEFINE_integer(
        'end_year',
        0,
        'Optional inclusive upper year bound. Defaults to the current calendar '
        'year in auto_refresh mode and 2017 in historical mode.',
    )
    flags.DEFINE_list(
        'years',
        [],
        'Optional explicit comma-separated census years (e.g. 2022 or '
        '2002,2007,2012,2017) overriding --mode/--start_year/--end_year.',
    )
    flags.DEFINE_string(
        'raw_dir',
        os.path.join(_SCRIPT_DIR, 'input_files', 'raw'),
        'Directory where raw source archives and extracted .dat files are kept.',
    )
    flags.DEFINE_string(
        'shards_dir',
        os.path.join(_SCRIPT_DIR, 'input_files', 'shards'),
        'Directory where normalized UTF-8 CSV shards are written.',
    )
    flags.DEFINE_string(
        'places_file',
        os.path.join(_SCRIPT_DIR, 'places.txt'),
        'Path to newline-delimited 7-digit place FIPS allowlist.',
    )
    flags.DEFINE_integer(
        'retry_tries',
        3,
        'Number of retry attempts for HTTP requests.',
    )
    flags.DEFINE_integer(
        'retry_delay',
        5,
        'Initial delay in seconds between retries.',
    )
    flags.DEFINE_integer(
        'retry_backoff',
        2,
        'Exponential backoff multiplier between retries.',
    )
    flags.DEFINE_integer(
        'head_timeout',
        15,
        'Timeout in seconds for HTTP HEAD availability probes.',
    )


def build_ewks_url(year: int) -> str:
    """Returns the upstream Census Sector 00 EWKS zip URL for a census year."""
    if year in HISTORICAL_URLS:
        return HISTORICAL_URLS[year]
    if year < 2002 or (year - 2002) % 5 != 0:
        raise ValueError(
            f'Invalid US Economic Census year {year}: expected a quinquennial '
            'year ending in 2 or 7 starting from 2002.')
    return (f'{_CENSUS_BASE_URL}/{year}/sector00/'
            f'EC{year % 100:02d}00BASIC.zip')


def get_file_encoding(year: int) -> str:
    """Returns the input file encoding for a given Economic Census year."""
    return 'latin-1' if year in LATIN1_YEARS else 'utf-8'


def load_allowed_places(places_file: str) -> FrozenSet[str]:
    """Loads the 7-digit FIPS place allowlist (e.g., '0100100') from disk."""
    if not os.path.exists(places_file):
        raise FileNotFoundError(
            f'Place allowlist file not found: {places_file}')
    allowed = set()
    with open(places_file, 'r', encoding='utf-8') as fp:
        for line in fp:
            code = line.strip()
            if not code or code.startswith('#'):
                continue
            if code.startswith('geoId/'):
                code = code[len('geoId/'):]
            allowed.add(code)
    if not allowed:
        raise ValueError(f'Place allowlist file is empty: {places_file}')
    return frozenset(allowed)


def _is_url_available(
    url: str,
    session: requests.Session,
    timeout: int = 15,
    tries: int = 3,
    delay: int = 5,
    backoff: int = 2,
) -> bool:
    """Checks via HTTP HEAD whether a Census zip URL is published.

    Returns True for HTTP 200 non-HTML responses, False for HTTP 404 or HTML
    soft-404 responses, and raises RuntimeError on persistent network/5xx
    errors so transient upstream failures are never silently ignored.
    """
    current_delay = delay
    last_error: Optional[Exception] = None
    for attempt in range(1, max(tries, 1) + 1):
        logging.info('HEAD %s (attempt %d/%d)', url, attempt, max(tries, 1))
        try:
            response = session.head(url, allow_redirects=True, timeout=timeout)
            status = response.status_code
            content_type = response.headers.get('Content-Type', '').lower()
            if status == 404:
                return False
            if status == 200:
                if 'text/html' in content_type:
                    logging.warning(
                        'Soft-404 HTML response for %s (Content-Type: %s)',
                        url,
                        content_type,
                    )
                    return False
                return True
            if 400 <= status < 500:
                raise RuntimeError(
                    f'Unexpected client HTTP {status} probing {url}')
            last_error = RuntimeError(
                f'Transient server HTTP {status} probing {url}')
        except requests.exceptions.RequestException as exc:
            last_error = exc

        if attempt < tries:
            logging.warning(
                'HEAD probe failed for %s (%s); retrying in %ds...',
                url,
                last_error,
                current_delay,
            )
            time.sleep(current_delay)
            current_delay *= backoff

    raise RuntimeError(
        f'Failed to probe availability of {url} after {tries} attempts: '
        f'{last_error}') from last_error


def resolve_target_years(
    mode: str,
    start_year: int = 2022,
    end_year: int = 0,
    explicit_years: Optional[Sequence[int]] = None,
    session: Optional[requests.Session] = None,
    current_year: Optional[int] = None,
    head_timeout: int = 15,
    retry_tries: int = 3,
    retry_delay: int = 5,
    retry_backoff: int = 2,
) -> List[Tuple[int, str]]:
    """Resolves the ordered list of (year, url) pairs to download and process."""
    if explicit_years:
        years = sorted(int(y) for y in explicit_years)
        return [(year, build_ewks_url(year)) for year in years]

    if mode == 'historical':
        upper = end_year if end_year > 0 else 2017
        years = [
            year for year in range(2002, upper + 1, 5)
            if year in HISTORICAL_URLS or year >= 2022
        ]
        if not years:
            raise ValueError(
                f'No historical census years found for end_year={upper}.')
        return [(year, build_ewks_url(year)) for year in years]

    if mode != 'auto_refresh':
        raise ValueError(f'Unsupported mode: {mode!r}')

    if start_year < 2002 or (start_year - 2002) % 5 != 0:
        raise ValueError(
            f'Invalid --start_year={start_year}: must be a quinquennial '
            'Economic Census year ending in 2 or 7.')

    now_year = (current_year if current_year is not None else
                datetime.datetime.now(datetime.timezone.utc).year)
    upper = end_year if end_year > 0 else now_year
    if upper < start_year:
        raise ValueError(
            f'Invalid year range: start_year={start_year} > end_year={upper}.')

    candidate_years = list(range(start_year, upper + 1, 5))
    own_session = session is None
    active_session = session if session is not None else requests.Session()
    discovered: List[Tuple[int, str]] = []
    try:
        for year in candidate_years:
            url = build_ewks_url(year)
            available = _is_url_available(
                url=url,
                session=active_session,
                timeout=head_timeout,
                tries=retry_tries,
                delay=retry_delay,
                backoff=retry_backoff,
            )
            if available:
                discovered.append((year, url))
            elif year == start_year:
                raise RuntimeError(
                    f'Required baseline Economic Census archive for {year} is '
                    f'unavailable at {url}.')
            else:
                logging.info(
                    'Economic Census %d archive not yet published at %s; '
                    'skipping.',
                    year,
                    url,
                )
    finally:
        if own_session:
            active_session.close()

    if not discovered:
        raise RuntimeError(
            f'No Economic Census archives found for years {candidate_years}.')
    return discovered


def get_location_dcid(
    row: Dict[str, str],
    allowed_places: FrozenSet[str],
) -> Tuple[Optional[str], Optional[str]]:
    """Resolves a raw EWKS row to (location_dcid, shard_geo_key).

    Preserves exact geography and contamination filtering from legacy
    generate_ewks_mcf.py (country, state, county, and places.txt allowlist).
    Returns (None, None) when the row should be excluded.
    """
    raw_geotype = (row.get('#GEOTYPE') or row.get('GEOTYPE') or '').strip()
    if not raw_geotype:
        return None, None
    try:
        geo_type = int(raw_geotype)
    except ValueError:
        return None, None

    geo_component = (row.get('GEO_COMP') or row.get('GEOCOMP') or '').strip()

    if geo_type == 1:
        if 'R' in geo_component:
            return None, None
        return 'dcid:country/USA', 'US'

    st = (row.get('ST') or '').strip()
    if not st:
        return None, None
    try:
        st_int = int(st)
    except ValueError:
        return None, None

    if geo_type == 2:
        csa_raw = (row.get('CSA') or '').strip()
        if csa_raw and (not csa_raw.isdigit() or int(csa_raw) != 0):
            return None, None
        if geo_component not in ('G0', 'R0') and st_int < 80:
            return f'dcid:geoId/{st}', st
        return None, None

    if geo_type == 3:
        county = (row.get('COUNTY') or '').strip()
        if (county and geo_component != 'S0' and county.isdigit() and
                int(county) != 100):
            return f'dcid:geoId/{st}{county}', st
        return None, None

    if geo_type == 5:
        place = (row.get('PLACE') or '').strip()
        if place and place.isdigit() and int(place) != 99999:
            place_fips = f'{st}{place}'
            if place_fips in allowed_places:
                return f'dcid:geoId/{place_fips}', st
        return None, None

    return None, None


def get_typop_taxstat(row: Dict[str, str], row_year: str) -> Tuple[str, str]:
    """Normalizes business operation type and tax status across census schemas.

    2017+ uses split TYPOP and TAXSTAT columns; 2002-2012 uses combined OPTAX.
    """
    if int(row_year) >= 2017:
        raw_typop = (row.get('TYPOP') or '').strip()
        biz_op_type = int(raw_typop) if raw_typop.isdigit() else -1
        tax_status = (row.get('TAXSTAT') or '').strip()
        if biz_op_type not in VALID_TYPOP:
            raise ValueError(
                f'Unknown TYPOP value {raw_typop!r} in year {row_year}')
        if tax_status not in VALID_TAXSTAT:
            raise ValueError(
                f'Unknown TAXSTAT value {tax_status!r} in year {row_year}')
    else:
        optax = (row.get('OPTAX') or '').strip()
        if optax in ('A', '99', '00'):
            biz_op_type, tax_status = 0, '00'
        elif optax == 'T':
            biz_op_type, tax_status = 0, 'T'
        elif optax in ('N', 'Y'):
            biz_op_type, tax_status = 0, 'N'
        elif optax == '10':
            biz_op_type, tax_status = 10, '00'
        elif optax == '20':
            biz_op_type, tax_status = 20, '00'
        else:
            raise ValueError(
                f'Unknown OPTAX value {optax!r} in year {row_year}')

    return f'TYPOP_{biz_op_type}', f'TAXSTAT_{tax_status}'


def extract_metric(
    row: Dict[str, str],
    col_name: str,
    out_row: Dict[str, str],
    target_col: str,
    suppressed_col: str,
) -> None:
    """Extracts a single metric or suppression marker into out_row."""
    flag = (row.get(f'{col_name}_F') or '').strip()
    if flag in SKIP_FLAGS:
        return
    if flag in SUPPRESSED_FLAGS:
        out_row[suppressed_col] = 'dcs:DataSuppressed'
        return
    if flag:
        raise ValueError(
            f'Unknown flag {flag!r} for metric {col_name} in row year '
            f'{row.get("YEAR", "")!r}')
    val = (row.get(col_name) or '').strip()
    if val:
        out_row[target_col] = str(int(val))


def find_dat_files(year_dir: str) -> List[str]:
    """Finds extracted .dat files inside year_dir (flat or nested)."""
    dat_files = sorted(
        set(
            glob.glob(os.path.join(year_dir, '*.dat')) +
            glob.glob(os.path.join(year_dir, '*', '*.dat'))))
    if not dat_files:
        raise FileNotFoundError(
            f'No .dat files found after extracting archive in {year_dir}')
    return dat_files


def normalize_dat_file_to_shards(
    dat_file: str,
    year: int,
    allowed_places: FrozenSet[str],
    staging_dir: str,
    encoding: Optional[str] = None,
) -> Dict[str, int]:
    """Streams one raw .dat file into state-partitioned UTF-8 CSV shards.

    Returns processing counts: rows_read, rows_written, rows_skipped_geo,
    rows_skipped_naics, rows_skipped_no_metrics, shards_written.
    """
    file_encoding = encoding or get_file_encoding(year)
    counts = {
        'rows_read': 0,
        'rows_written': 0,
        'rows_skipped_geo': 0,
        'rows_skipped_naics': 0,
        'rows_skipped_no_metrics': 0,
        'shards_written': 0,
    }
    shard_writers: Dict[str, csv.DictWriter] = {}

    with contextlib.ExitStack() as stack:
        in_fp = stack.enter_context(
            open(dat_file, 'r', encoding=file_encoding, newline=''))
        reader = csv.DictReader(in_fp, delimiter='|')
        if not reader.fieldnames:
            raise ValueError(f'Empty or headerless .dat file: {dat_file}')
        # Strip trailing spaces present in 2002 (EMP_F ) and 2007 (NRCPTOT_F ).
        reader.fieldnames = [name.strip() for name in reader.fieldnames]
        field_set = set(reader.fieldnames)
        pay_col = 'PAYANT' if 'PAYANT' in field_set else 'PAYANN'
        has_firm = 'FIRM' in field_set

        for row in reader:
            counts['rows_read'] += 1
            row_year = (row.get('YEAR') or str(year)).strip()

            location_dcid, shard_geo = get_location_dcid(row, allowed_places)
            if not location_dcid or not shard_geo:
                counts['rows_skipped_geo'] += 1
                continue

            naics = (row.get(f'NAICS{row_year}') or '').strip()
            if not naics:
                counts['rows_skipped_naics'] += 1
                continue

            raw_sector = (row.get('SECTOR') or '').strip() or naics[:2]
            rcptot_base = SECTOR_TO_RCPTOT_COL.get(raw_sector[:2])
            if not rcptot_base:
                counts['rows_skipped_naics'] += 1
                continue

            typop, taxstat = get_typop_taxstat(row, row_year)
            out_row: Dict[str, str] = {
                'YEAR': row_year,
                'LOCATION_DCID': location_dcid,
                'NAICS': naics,
                'TYPOP': typop,
                'TAXSTAT': taxstat,
            }

            extract_metric(row, 'ESTAB', out_row, 'ESTAB', 'ESTAB_SUPPRESSED')
            extract_metric(
                row,
                'RCPTOT',
                out_row,
                rcptot_base,
                f'{rcptot_base}_SUPPRESSED',
            )
            extract_metric(row, pay_col, out_row, 'PAYANN', 'PAYANN_SUPPRESSED')
            extract_metric(row, 'EMP', out_row, 'EMP', 'EMP_SUPPRESSED')
            if has_firm:
                extract_metric(row, 'FIRM', out_row, 'FIRM', 'FIRM_SUPPRESSED')

            if len(out_row) <= _NUM_LABEL_COLUMNS:
                counts['rows_skipped_no_metrics'] += 1
                continue

            division = get_division_for_geo(shard_geo)
            shard_name = f'{division}__{shard_geo}.csv'
            writer = shard_writers.get(shard_name)
            if writer is None:
                shard_path = os.path.join(staging_dir, shard_name)
                file_exists = os.path.exists(shard_path)
                out_fp = stack.enter_context(
                    open(shard_path, 'a', encoding='utf-8', newline=''))
                writer = csv.DictWriter(
                    out_fp,
                    fieldnames=OUTPUT_FIELDNAMES,
                    extrasaction='raise',
                )
                if not file_exists:
                    writer.writeheader()
                shard_writers[shard_name] = writer

            writer.writerow(out_row)
            counts['rows_written'] += 1

    counts['shards_written'] = len(shard_writers)
    return counts


def _publish_staged_shards(staging_dir: str, shards_dir: str) -> List[str]:
    """Atomically publishes staged CSV shards into shards_dir."""
    staged_files = sorted(glob.glob(os.path.join(staging_dir, '*.csv')))
    if not staged_files:
        raise RuntimeError(
            f'Normalization produced zero output shards in {staging_dir}.')

    os.makedirs(shards_dir, exist_ok=True)
    published_names = set()
    published_paths: List[str] = []
    for src in staged_files:
        basename = os.path.basename(src)
        dst = os.path.join(shards_dir, basename)
        os.replace(src, dst)
        published_names.add(basename)
        published_paths.append(dst)

    # Remove stale shards left over from prior runs so SVP only sees this run.
    for existing in glob.glob(os.path.join(shards_dir, '*.csv')):
        if os.path.basename(existing) not in published_names:
            os.remove(existing)

    return published_paths


def download_and_normalize(
    mode: str,
    raw_dir: str,
    shards_dir: str,
    places_file: str,
    start_year: int = 2022,
    end_year: int = 0,
    explicit_years: Optional[Sequence[int]] = None,
    retry_tries: int = 3,
    retry_delay: int = 5,
    retry_backoff: int = 2,
    head_timeout: int = 15,
    session: Optional[requests.Session] = None,
) -> List[str]:
    """Downloads EWKS archives and publishes normalized UTF-8 CSV shards."""
    allowed_places = load_allowed_places(places_file)
    logging.info('Loaded %d allowed place FIPS codes from %s',
                 len(allowed_places), places_file)

    os.makedirs(raw_dir, exist_ok=True)
    os.makedirs(shards_dir, exist_ok=True)

    own_session = session is None
    active_session = session if session is not None else requests.Session()
    staging_dir = tempfile.mkdtemp(prefix='.staging_', dir=shards_dir)
    try:
        targets = resolve_target_years(
            mode=mode,
            start_year=start_year,
            end_year=end_year,
            explicit_years=explicit_years,
            session=active_session,
            head_timeout=head_timeout,
            retry_tries=retry_tries,
            retry_delay=retry_delay,
            retry_backoff=retry_backoff,
        )
        logging.info('Resolved %d Economic Census archive(s): %s', len(targets),
                     [year for year, _ in targets])

        total_written = 0
        for year, url in targets:
            year_dir = os.path.join(raw_dir, str(year))
            os.makedirs(year_dir, exist_ok=True)
            logging.info('Downloading and extracting %d archive: GET %s -> %s',
                         year, url, year_dir)
            ok = download_file(
                url=url,
                output_folder=year_dir,
                unzip=True,
                tries=retry_tries,
                delay=retry_delay,
                backoff=retry_backoff,
                session=active_session,
            )
            if not ok:
                raise RuntimeError(
                    f'Failed to download or extract Economic Census {year} '
                    f'archive from {url}')

            dat_files = find_dat_files(year_dir)
            for dat_file in dat_files:
                logging.info(
                    'Normalizing %s (year=%d, encoding=%s)...',
                    dat_file,
                    year,
                    get_file_encoding(year),
                )
                counts = normalize_dat_file_to_shards(
                    dat_file=dat_file,
                    year=year,
                    allowed_places=allowed_places,
                    staging_dir=staging_dir,
                )
                logging.info('Normalized %s: %s', dat_file, counts)
                total_written += counts['rows_written']

        if total_written == 0:
            raise RuntimeError(
                'Zero normalized rows written across all processed archives.')

        published = _publish_staged_shards(staging_dir, shards_dir)
        logging.info(
            'Published %d normalized CSV shard(s) (%d total rows) into %s',
            len(published),
            total_written,
            shards_dir,
        )
        return published
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
        if own_session:
            active_session.close()


def main(_):
    explicit_years = [int(y.strip()) for y in FLAGS.years if y.strip()]
    download_and_normalize(
        mode=FLAGS.mode,
        raw_dir=FLAGS.raw_dir,
        shards_dir=FLAGS.shards_dir,
        places_file=FLAGS.places_file,
        start_year=FLAGS.start_year,
        end_year=FLAGS.end_year,
        explicit_years=explicit_years or None,
        retry_tries=FLAGS.retry_tries,
        retry_delay=FLAGS.retry_delay,
        retry_backoff=FLAGS.retry_backoff,
        head_timeout=FLAGS.head_timeout,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
