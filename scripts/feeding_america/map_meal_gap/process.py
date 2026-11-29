#!/usr/bin/env python3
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
"""Downloads Feeding America Map the Meal Gap data (2020+), saves raw JSONs, and writes cleaned CSV."""

import argparse
import csv
import html
import http.client
import json
import logging
import math
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if os.path.join(_REPO_ROOT, 'util') not in sys.path:
    sys.path.append(os.path.join(_REPO_ROOT, 'util'))

import file_util  # pylint: disable=wrong-import-position

MAP_HOME_URL = 'https://map.feedingamerica.org/'
MAPDATA_URL = 'https://map.feedingamerica.org/mapdata?maptype=county&year={year}&type={dtype}'
BASELINE_GCS = (
    'gs://unresolved_mcf/feeding_america/map_meal_gap/latest/input_files/'
    'FeedingAmerica_MMG_baseline_2018_2019.csv')
BASELINE_LOCAL = os.path.join(_SCRIPT_DIR, 'input_files',
                              'FeedingAmerica_MMG_baseline_2018_2019.csv')
RAW_DATA_DIR = os.path.join(_SCRIPT_DIR, 'raw_data')
OUTPUT_CSV = os.path.join(_SCRIPT_DIR, 'output',
                          'feedingamerica_mapmealgap.csv')
DEFAULT_YEARS = ['2020', '2021', '2022', '2023', '2024']
MAX_RETRIES = 5

FIELDNAMES = [
    'dcid',
    'observationDate',
    'Count_Person_FoodInsecure',
    'Count_Person_FoodInsecure_EligibleForAllFederalBenefits',
    'Count_Person_FoodInsecure_EligibleForSomeFederalBenefits',
    'Count_Person_FoodInsecure_IneligibleForFederalBenefits',
    'Count_Child_FoodInsecure',
    'Count_Child_FoodInsecure_EligibleForManyChildNutritionBenefits',
    'Count_Child_FoodInsecure_IneligibleForChildNutritionBenefits',
    'Mean_MealCost_Person_FoodSecure',
    'Annual_FoodBudgetShortfall',
]


def _is_non_retryable_http_error(err):
    return (isinstance(err, urllib.error.HTTPError) and
            400 <= err.code < 500 and err.code != 429)


def write_bytes_atomic(output_path, raw_bytes):
    """Atomically writes exact unmodified raw bytes to output_path."""
    out_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(out_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
                mode='wb',
                dir=out_dir,
                prefix='.feedingamerica_raw_',
                suffix='.tmp',
                delete=False,
        ) as tmp_fp:
            tmp_path = tmp_fp.name
            tmp_fp.write(raw_bytes)
        os.replace(tmp_path, output_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


def fetch_json(url, max_retries=MAX_RETRIES, raw_output_path=None):
    """Fetches JSON from url with exponential backoff on transient HTTP/network errors.

    When raw_output_path is provided, validates the JSON object payload and
    atomically saves the exact unmodified HTTP response bytes to disk.
    """
    last_err = None
    for attempt in range(max_retries):
        logging.info('GET %s (attempt %d/%d)', url, attempt + 1, max_retries)
        try:
            req = urllib.request.Request(
                url,
                headers={
                    'User-Agent': 'Mozilla/5.0 (DataCommons Import)',
                    'Accept': 'application/json',
                    'X-Requested-With': 'XMLHttpRequest',
                },
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw_bytes = resp.read()
            data = json.loads(raw_bytes.decode('utf-8'))
            if not isinstance(data, dict):
                raise ValueError(
                    f'Expected JSON object from {url}, got {type(data).__name__}'
                )
            if raw_output_path:
                write_bytes_atomic(raw_output_path, raw_bytes)
            return data
        except urllib.error.HTTPError as e:
            if _is_non_retryable_http_error(e):
                raise RuntimeError(
                    f'Non-retryable HTTP {e.code} fetching {url}: {e}') from e
            last_err = e
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException,
                ValueError) as e:
            last_err = e
        if attempt + 1 < max_retries:
            wait_secs = 2**attempt
            logging.warning(
                'Request to %s failed (attempt %d/%d: %s); retrying in %ds...',
                url,
                attempt + 1,
                max_retries,
                last_err,
                wait_secs,
            )
            time.sleep(wait_secs)
    raise RuntimeError(
        f'Failed to fetch {url} after {max_retries} attempts: {last_err}'
    ) from last_err


def discover_years(max_retries=MAX_RETRIES):
    """Discovers available Map the Meal Gap years (2020+) from the homepage Inertia payload."""
    last_err = None
    for attempt in range(max_retries):
        logging.info('GET %s (discovering available years, attempt %d/%d)',
                     MAP_HOME_URL, attempt + 1, max_retries)
        try:
            req = urllib.request.Request(
                MAP_HOME_URL,
                headers={'User-Agent': 'Mozilla/5.0 (DataCommons Import)'})
            with urllib.request.urlopen(req, timeout=30) as resp:
                page = resp.read().decode('utf-8', errors='ignore')
            m = re.search(
                r'data-page="app"\s+type="application/json">(.*?)</script>',
                page)
            if m:
                payload = json.loads(m.group(1))
            else:
                m = re.search(r'data-page="([^"]+)"', page)
                if not m:
                    raise ValueError(
                        f'Missing data-page JSON payload in {MAP_HOME_URL}')
                payload = json.loads(html.unescape(m.group(1)))
            props = payload.get('props') if isinstance(payload, dict) else None
            filters = props.get('filters') if isinstance(props, dict) else None
            year_items = (filters.get('years')
                          if isinstance(filters, dict) else None) or []
            discovered = set()
            for item in year_items:
                if not isinstance(item, dict):
                    continue
                yr = str(item.get('year', '')).strip()
                if yr.isdigit() and int(yr) >= 2020:
                    discovered.add(yr)
            if not discovered:
                raise ValueError(
                    f'No valid years (>= 2020) found in {MAP_HOME_URL} '
                    'props.filters.years')
            return sorted(set(DEFAULT_YEARS) | discovered)
        except urllib.error.HTTPError as e:
            if _is_non_retryable_http_error(e):
                raise RuntimeError(
                    f'Non-retryable HTTP {e.code} discovering years from '
                    f'{MAP_HOME_URL}: {e}') from e
            last_err = e
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException,
                json.JSONDecodeError, ValueError) as e:
            last_err = e
        if attempt + 1 < max_retries:
            wait_secs = 2**attempt
            logging.warning(
                'Year discovery from %s failed (attempt %d/%d: %s); retrying in %ds...',
                MAP_HOME_URL,
                attempt + 1,
                max_retries,
                last_err,
                wait_secs,
            )
            time.sleep(wait_secs)
    raise RuntimeError(f'Failed to discover years from {MAP_HOME_URL} after '
                       f'{max_retries} attempts: {last_err}') from last_err


def _to_float(val):
    if val is None or val == '':
        return None
    try:
        num = float(val)
    except (ValueError, TypeError):
        logging.warning('Ignoring non-numeric value %r', val)
        return None
    if not math.isfinite(num):
        logging.warning('Ignoring non-finite value %r', val)
        return None
    return num


def _format_numeric(val):
    num = _to_float(val)
    if num is None:
        return ''
    return int(num) if num.is_integer() else num


def resolve_bands(low_band, mid_band, high_band):
    """Restores 0.0 when the complementary band(s) sum to 100% (1.0) and API serialized 0% as null."""
    low_val = _to_float(low_band)
    mid_val = _to_float(mid_band)
    high_val = _to_float(high_band)
    if high_val is None and low_val is not None:
        if round(low_val + (mid_val or 0.0), 4) >= 0.999:
            high_val = 0.0
    if low_val is None and high_val is not None:
        if round(high_val + (mid_val or 0.0), 4) >= 0.999:
            low_val = 0.0
    return low_val, mid_val, high_val


def compute_product(pop, band):
    pop_val = _to_float(pop)
    band_val = _to_float(band)
    if pop_val is None or band_val is None:
        return ''
    return round(pop_val * band_val, 2)


def format_dcid(level, fips):
    if not fips or not str(fips).strip().isdigit():
        return None
    code = int(str(fips).strip())
    if level == 'state':
        return f'dcid:geoId/{code:02d}'
    elif level == 'county':
        return f'dcid:geoId/{code:05d}'
    return None


def ensure_baseline(baseline_gcs=None, baseline_local=None):
    """Ensures the 2018-2019 historical baseline CSV exists locally, copying from GCS if absent."""
    baseline_gcs = baseline_gcs or BASELINE_GCS
    baseline_local = baseline_local or BASELINE_LOCAL
    out_dir = os.path.dirname(baseline_local) or '.'
    os.makedirs(out_dir, exist_ok=True)
    if os.path.exists(baseline_local) and os.path.getsize(baseline_local) > 0:
        return baseline_local
    matching = file_util.file_get_matching(baseline_gcs)
    if not matching:
        raise FileNotFoundError(
            f'Baseline file {baseline_local} is missing locally and '
            f'{baseline_gcs} was not found in GCS.')
    logging.info('Downloading historical baseline from %s to %s...',
                 baseline_gcs, baseline_local)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=out_dir,
                                         prefix='.feedingamerica_baseline_',
                                         suffix='.tmp',
                                         delete=False) as tmp_fp:
            tmp_path = tmp_fp.name
        file_util.file_copy(baseline_gcs, tmp_path)
        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            raise FileNotFoundError(
                f'Downloaded baseline from {baseline_gcs} is empty.')
        os.replace(tmp_path, baseline_local)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)
    return baseline_local


def parse_args(argv=None):
    """Parses optional CLI arguments for baseline, raw JSON archive, and output CSV."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--baseline_gcs',
        default=BASELINE_GCS,
        help='GCS URI for the 2018-2019 historical baseline CSV.',
    )
    parser.add_argument(
        '--baseline_local',
        default=BASELINE_LOCAL,
        help='Local path for the 2018-2019 historical baseline CSV.',
    )
    parser.add_argument(
        '--raw_data_dir',
        default=RAW_DATA_DIR,
        help=
        'Directory where unmodified raw /mapdata JSON responses are archived.',
    )
    parser.add_argument(
        '--output_csv',
        default=OUTPUT_CSV,
        help='Destination path for the final cleaned wide CSV.',
    )
    return parser.parse_args(argv if argv is not None else [])


def main(argv=None):
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)s %(message)s',
    )
    args = parse_args(argv)
    baseline_path = ensure_baseline(
        baseline_gcs=args.baseline_gcs,
        baseline_local=args.baseline_local,
    )
    rows_by_key = {}

    # 1. Load 2018-2019 historical baseline verbatim (preserving exact strings)
    with open(baseline_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            dcid = row['dcid'].strip()
            if not dcid.startswith('dcid:'):
                dcid = f'dcid:{dcid}'
            row['dcid'] = dcid
            year = row['observationDate'].strip()
            rows_by_key[(dcid, year)] = {k: row.get(k, '') for k in FIELDNAMES}
    logging.info('Loaded %d historical baseline rows from %s', len(rows_by_key),
                 baseline_path)

    # 2. Fetch 2020+ data live from map.feedingamerica.org/mapdata
    years = discover_years()
    logging.info('Fetching live API data for years: %s', years)
    for year in years:
        overall_raw = os.path.join(args.raw_data_dir,
                                   f'mapdata_{year}_county_overall.json')
        child_raw = os.path.join(args.raw_data_dir,
                                 f'mapdata_{year}_county_child.json')
        overall_data = fetch_json(
            MAPDATA_URL.format(year=year, dtype='overall'),
            raw_output_path=overall_raw,
        )
        child_data = fetch_json(
            MAPDATA_URL.format(year=year, dtype='child'),
            raw_output_path=child_raw,
        )

        for level in ('state', 'county'):
            overall_by_fips = {
                str(item.get('fips')).strip(): item
                for item in overall_data.get(level, [])
                if item.get('fips')
            }
            child_by_fips = {
                str(item.get('fips')).strip(): item
                for item in child_data.get(level, [])
                if item.get('fips')
            }
            added = 0
            for fips in sorted(set(overall_by_fips) | set(child_by_fips)):
                dcid = format_dcid(level, fips)
                if not dcid:
                    continue
                ov = overall_by_fips.get(fips, {})
                ch = child_by_fips.get(fips, {})
                ov_pop = ov.get('population')
                ch_pop = ch.get('population')
                ov_low, ov_mid, ov_high = resolve_bands(ov.get('low_band'),
                                                        ov.get('mid_band'),
                                                        ov.get('high_band'))
                ch_low, _, ch_high = resolve_bands(ch.get('low_band'), None,
                                                   ch.get('high_band'))
                cost_val = _to_float(ov.get('cost_per_meal'))
                rows_by_key[(dcid, year)] = {
                    'dcid':
                        dcid,
                    'observationDate':
                        year,
                    'Count_Person_FoodInsecure':
                        _format_numeric(ov_pop),
                    'Count_Person_FoodInsecure_EligibleForAllFederalBenefits':
                        compute_product(ov_pop, ov_low),
                    'Count_Person_FoodInsecure_EligibleForSomeFederalBenefits':
                        compute_product(ov_pop, ov_mid),
                    'Count_Person_FoodInsecure_IneligibleForFederalBenefits':
                        compute_product(ov_pop, ov_high),
                    'Count_Child_FoodInsecure':
                        _format_numeric(ch_pop),
                    'Count_Child_FoodInsecure_EligibleForManyChildNutritionBenefits':
                        compute_product(ch_pop, ch_low),
                    'Count_Child_FoodInsecure_IneligibleForChildNutritionBenefits':
                        compute_product(ch_pop, ch_high),
                    'Mean_MealCost_Person_FoodSecure':
                        ('' if cost_val is None else round(cost_val, 2)),
                    'Annual_FoodBudgetShortfall':
                        _format_numeric(ov.get('money_needed')),
                }
                added += 1
            logging.info('Year %s level=%s: merged %d rows', year, level, added)

    out_dir = os.path.dirname(os.path.abspath(args.output_csv)) or '.'
    os.makedirs(out_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode='w',
                                         dir=out_dir,
                                         prefix='.feedingamerica_output_',
                                         suffix='.tmp',
                                         newline='',
                                         encoding='utf-8',
                                         delete=False) as out_fp:
            tmp_path = out_fp.name
            writer = csv.DictWriter(out_fp, fieldnames=FIELDNAMES)
            writer.writeheader()
            for (_, _), row in sorted(rows_by_key.items()):
                writer.writerow(row)
        os.replace(tmp_path, args.output_csv)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)
    logging.info('Wrote %d rows to %s', len(rows_by_key), args.output_csv)


if __name__ == '__main__':
    main(sys.argv[1:])
