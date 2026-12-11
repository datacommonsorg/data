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
"""Deterministic Wikidata JSON entity, claim, quantity, and timestamp parsers."""

import calendar
from decimal import Decimal
from decimal import InvalidOperation
import re
from typing import Any, Dict, List, Optional, Tuple

EARTH_GLOBE_QID = 'Q2'
QUALIFIER_PROPS_OF_INTEREST = ('P585', 'P580', 'P582', 'P459', 'P518')
_QID_RE = re.compile(r'^Q(\d+)$')
_TIME_RE = re.compile(r'^([+-])(\d{4,})-(\d{2})-(\d{2})T')


def parse_qid_int(qid: str) -> Optional[int]:
    """Converts 'Q42' to 42; returns None for non-QID strings."""
    if not qid:
        return None
    match = _QID_RE.match(qid.strip())
    return int(match.group(1)) if match else None


def normalize_unit(unit_uri: Optional[str]) -> str:
    """Normalizes Wikidata quantity unit ('1' or '.../entity/Q...' -> '1' or 'Q...')."""
    if not unit_uri or unit_uri == '1':
        return '1'
    if '/entity/' in unit_uri:
        return unit_uri.rsplit('/entity/', 1)[-1]
    return unit_uri


def normalize_quantity_int(
    amount_str: Optional[str],
    unit_uri: Optional[str] = '1',
) -> Tuple[Optional[int], Optional[str]]:
    """Parses a Wikidata quantity amount into a non-negative integer.

    Strips leading '+', normalizes trailing '.0' decimals, requires unit == '1',
    and rejects negative or non-integer values with a structured reason code.
    """
    if amount_str is None or str(amount_str).strip() == '':
        return None, 'missing_value'
    unit = normalize_unit(unit_uri)
    if unit != '1':
        return None, f'non_unit_1:{unit}'
    cleaned = str(amount_str).strip()
    if cleaned.startswith('+'):
        cleaned = cleaned[1:]
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None, 'non_numeric'
    if not dec.is_finite():
        return None, 'non_finite'
    if dec < 0:
        return None, 'negative_value'
    if dec != dec.to_integral_value():
        return None, 'non_integer'
    return int(dec), None


def format_wikidata_time(
    time_str: Optional[str],
    precision: Optional[int],
) -> Tuple[Optional[str], Optional[str]]:
    """Formats a Wikidata timestamp strictly by precision (9=YYYY, 10=YYYY-MM, 11=YYYY-MM-DD)."""
    if not time_str:
        return None, 'missing_date'
    match = _TIME_RE.match(time_str.strip())
    if not match:
        return None, 'unparseable_date'
    sign, year_str, month_str, day_str = match.groups()
    if sign == '-':
        return None, 'bce_date'
    year = int(year_str)
    if year < 1000:
        return None, 'pre_1000_date'
    if precision is None or precision < 9:
        return None, f'low_date_precision:{precision}'
    if precision == 9 or month_str == '00':
        return f'{year:04d}', None
    month = int(month_str)
    if not 1 <= month <= 12:
        return None, 'invalid_month'
    if precision == 10 or day_str == '00':
        return f'{year:04d}-{month:02d}', None
    day = int(day_str)
    max_day = calendar.monthrange(year, month)[1]
    if not 1 <= day <= max_day:
        return None, 'invalid_day'
    return f'{year:04d}-{month:02d}-{day:02d}', None


def _parse_datavalue(datavalue: Dict[str, Any]) -> Tuple[Any, Optional[str]]:
    """Extracts a compact representation from a Wikidata snak datavalue."""
    dv_type = datavalue.get('type')
    val = datavalue.get('value')
    if dv_type == 'wikibase-entityid' and isinstance(val, dict):
        return val.get('id'), dv_type
    if dv_type == 'string':
        return val, dv_type
    if dv_type == 'monolingualtext' and isinstance(val, dict):
        return {
            'text': val.get('text'),
            'language': val.get('language')
        }, dv_type
    if dv_type == 'quantity' and isinstance(val, dict):
        return {
            'amount': val.get('amount'),
            'unit': normalize_unit(val.get('unit')),
        }, dv_type
    if dv_type == 'time' and isinstance(val, dict):
        return {
            'time': val.get('time'),
            'precision': val.get('precision'),
        }, dv_type
    if dv_type == 'globecoordinate' and isinstance(val, dict):
        return {
            'latitude': val.get('latitude'),
            'longitude': val.get('longitude'),
            'globe': normalize_unit(val.get('globe')),
        }, dv_type
    return val, dv_type


def extract_claim_statements(
    claims: Dict[str, Any],
    prop_id: str,
    include_qualifiers: bool = True,
) -> List[Dict[str, Any]]:
    """Extracts all statements for prop_id, preserving rank and temporal/method qualifiers."""
    raw_list = claims.get(prop_id, [])
    results: List[Dict[str, Any]] = []
    for stmt in raw_list:
        mainsnak = stmt.get('mainsnak', {})
        snaktype = mainsnak.get('snaktype', 'value')
        entry: Dict[str, Any] = {
            'id': stmt.get('id', ''),
            'rank': stmt.get('rank', 'normal'),
            'snaktype': snaktype,
            'datatype': mainsnak.get('datatype', ''),
        }
        if snaktype == 'value' and 'datavalue' in mainsnak:
            parsed_val, dv_type = _parse_datavalue(mainsnak['datavalue'])
            entry['value'] = parsed_val
            if dv_type:
                entry['dv_type'] = dv_type
        else:
            entry['value'] = None

        if include_qualifiers and 'qualifiers' in stmt:
            quals_out: Dict[str, List[Any]] = {}
            for q_pid in QUALIFIER_PROPS_OF_INTEREST:
                if q_pid not in stmt['qualifiers']:
                    continue
                q_vals = []
                for q_snak in stmt['qualifiers'][q_pid]:
                    if q_snak.get(
                            'snaktype') == 'value' and 'datavalue' in q_snak:
                        pv, _ = _parse_datavalue(q_snak['datavalue'])
                        q_vals.append(pv)
                if q_vals:
                    quals_out[q_pid] = q_vals
            if quals_out:
                entry['qualifiers'] = quals_out
        results.append(entry)
    return results


def extract_p31_qids(entity: Dict[str, Any]) -> List[str]:
    """Returns all non-deprecated wikibase-item QIDs from P31 (instance of)."""
    qids = []
    for stmt in entity.get('claims', {}).get('P31', []):
        if stmt.get('rank') == 'deprecated':
            continue
        mainsnak = stmt.get('mainsnak', {})
        if mainsnak.get('snaktype') != 'value':
            continue
        qid = mainsnak.get('datavalue', {}).get('value', {}).get('id')
        if qid:
            qids.append(qid)
    return qids


def extract_labels_and_aliases(entity: Dict[str, Any]) -> Dict[str, Any]:
    """Extracts English label/description/aliases and all language labels."""
    labels_raw = entity.get('labels', {})
    i18n_labels = {
        lang: item['value']
        for lang, item in labels_raw.items()
        if isinstance(item, dict) and 'value' in item
    }
    en_aliases = [
        item['value']
        for item in entity.get('aliases', {}).get('en', [])
        if isinstance(item, dict) and 'value' in item
    ]
    en_desc = entity.get('descriptions', {}).get('en', {}).get('value', '')
    return {
        'label_en': i18n_labels.get('en', ''),
        'description_en': en_desc,
        'aliases_en': en_aliases,
        'labels': i18n_labels,
    }


# Precedence order matching rankedIDProps: country/ > geoId/ > nuts/ > isoCode > wikidataId/
_DCID_PREFIX_PRECEDENCE = (
    ('country/', 0),
    ('geoId/', 1),
    ('nuts/', 2),
    ('isoCode/', 3),
    ('wikidataId/', 5),
)


def dcid_precedence_key(dcid: str, qid: str) -> Tuple[int, int, int, str]:
    """Deterministic tie-breaking key for SHARED_QID / redirect collisions (smaller wins).

    1. rankedIDProps prefix tier: country/ (0) > geoId/ (1) > nuts/ (2) >
       isoCode/ (3) > other canonical prefixes (4) > wikidataId/ (5).
    2. For wikidataId/ ties, prefer exact self-match wikidataId/<qid>.
    3. For same-prefix ties (e.g., French NUTS 2016 nuts/FRB vs legacy nuts/FR24),
       prefer shorter code length, then lexicographically smaller DCID.
    """
    tier = 4
    for prefix, rank in _DCID_PREFIX_PRECEDENCE:
        if dcid.startswith(prefix):
            tier = rank
            break
    is_not_self_qid = 0 if dcid == f'wikidataId/{qid}' else 1
    return (tier, is_not_self_qid, len(dcid), dcid)
