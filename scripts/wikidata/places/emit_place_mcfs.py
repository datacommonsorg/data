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
"""Stage 2A (Part 2): Emit WikidataGeos, WikidataI18nNames, and WikidataOtherIdGeos MCFs."""

from collections import OrderedDict
from datetime import datetime
from datetime import timezone
import gzip
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple
import unicodedata

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

_STATVAR_IMPORTER_DIR = os.path.join(_REPO_ROOT, 'tools', 'statvar_importer')
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
for _p in (_STATVAR_IMPORTER_DIR, _UTIL_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from counters import Counters
import mcf_file_util

from scripts.wikidata.common import config_loader
from scripts.wikidata.common import gcs_cache
from scripts.wikidata.common import wikidata_json

_WS_RE = re.compile(r'\s+')
_EMPTY_DEFAULT_PVS: Dict[str, str] = OrderedDict()


def escape_mcf_str(val: str) -> str:
    """Escapes backslashes, double quotes, and newlines for MCF string literals."""
    return (val.replace('\\', '\\\\').replace('"',
                                              '\\"').replace('\n', ' ').replace(
                                                  '\r', ' ').strip())


def sanitize_ascii_alias(val: str) -> str:
    """Normalizes and strips non-ASCII noise from English alternateName values."""
    if not val:
        return ''
    norm = unicodedata.normalize('NFKD', val)
    ascii_only = norm.encode('ascii', 'ignore').decode('ascii')
    cleaned = _WS_RE.sub(' ', ascii_only).strip()
    # Drop strings that had non-ASCII content stripped down to punctuation/empty.
    if not any(ch.isalnum() for ch in cleaned):
        return ''
    return cleaned


def extract_valid_earth_coords(
    claims: Dict[str, Any],) -> Optional[Tuple[float, float]]:
    """Returns valid (lat, lon) from P625 where globe == Q2 and bounds are valid."""
    best: Optional[Tuple[int, float, float]] = None
    for stmt in claims.get('P625', []):
        if stmt.get('rank') == 'deprecated':
            continue
        if stmt.get('snaktype', 'value') != 'value':
            continue
        val = stmt.get('value')
        if not isinstance(val, dict):
            continue
        globe = val.get('globe')
        if globe != wikidata_json.EARTH_GLOBE_QID:
            continue
        lat = val.get('latitude')
        lon = val.get('longitude')
        if lat is None or lon is None:
            continue
        try:
            lat_f = float(lat)
            lon_f = float(lon)
        except (TypeError, ValueError):
            continue
        if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
            continue
        prio = 0 if stmt.get('rank') == 'preferred' else 1
        if best is None or prio < best[0]:
            best = (prio, lat_f, lon_f)
    if best is None:
        return None
    return best[1], best[2]


def _format_ref_list(dcids: List[str]) -> str:
    return ', '.join(f'dcid:{d}' for d in dcids)


def _format_str_list(vals: List[str]) -> str:
    return ', '.join(f'"{escape_mcf_str(v)}"' for v in vals)


def resolve_place_types(rec: Dict[str, Any]) -> List[str]:
    """Resolves typeOf: existing_type_of -> matched_dc_types -> fallback ['Place']."""
    existing = sorted(
        {t.strip() for t in rec.get('existing_type_of', []) if t and t.strip()})
    if existing:
        return existing
    matched = sorted(
        {t.strip() for t in rec.get('matched_dc_types', []) if t and t.strip()})
    if matched:
        return matched
    return ['Place']


def _resolve_refresh_date(
    dump_metadata_json: Optional[str],
    gcs_base_path: Optional[str] = None,
    gcs_client=None,
) -> str:
    if dump_metadata_json and os.path.exists(dump_metadata_json):
        with open(dump_metadata_json, 'r', encoding='utf-8') as f:
            meta = json.load(f)
        dv = str(meta.get('dump_version', ''))
        if len(dv) == 8 and dv.isdigit():
            return f'{dv[:4]}-{dv[4:6]}-{dv[6:8]}'
    if gcs_base_path:
        snap = gcs_cache.find_latest_committed_snapshot(gcs_base_path,
                                                        client=gcs_client)
        if snap:
            dv = str(snap.get('dump_version', ''))
            if len(dv) == 8 and dv.isdigit():
                return f'{dv[:4]}-{dv[4:6]}-{dv[6:8]}'
    return datetime.now(timezone.utc).strftime('%Y-%m-%d')


def emit_place_mcfs(
    reconciled_places_jsonl_gz: str,
    extract_properties_json: str,
    output_dir: str,
    dump_metadata_json: Optional[str] = None,
    gcs_base_path: Optional[str] = None,
    gcs_client=None,
) -> Dict[str, Any]:
    """Emits WikidataGeos, WikidataI18nNames, WikidataOtherIdGeos, and dynamic provenance."""
    ep_cfg = config_loader.load_extract_properties(extract_properties_json)
    ext_id_props: Dict[str, Dict[str,
                                 Any]] = ep_cfg.get('external_id_properties',
                                                    {})

    geos_dir = os.path.join(output_dir, 'WikidataGeos')
    i18n_dir = os.path.join(output_dir, 'WikidataI18nNames')
    other_dir = os.path.join(output_dir, 'WikidataOtherIdGeos')
    for d in (geos_dir, i18n_dir, other_dir):
        os.makedirs(d, exist_ok=True)

    geos_mcf = os.path.join(geos_dir, 'wikidata_geos.mcf')
    i18n_mcf = os.path.join(i18n_dir, 'wikidata_i18n_names.mcf')
    other_mcf = os.path.join(other_dir, 'wikidata_other_id_geos.mcf')
    prov_mcf = os.path.join(output_dir, 'provenance_dynamic.mcf')

    counters = Counters()
    counters.set_counter('geos_nodes', 0)
    counters.set_counter('i18n_nodes', 0)
    counters.set_counter('other_id_nodes', 0)

    with (
            gzip.open(reconciled_places_jsonl_gz, 'rt', encoding='utf-8') as
            in_f,
            open(geos_mcf, 'w', encoding='utf-8') as f_geos,
            open(i18n_mcf, 'w', encoding='utf-8') as f_i18n,
            open(other_mcf, 'w', encoding='utf-8') as f_other,
    ):
        for line in in_f:
            line = line.strip()
            if not line:
                continue
            counters.add_counter('processed', 1)
            rec = json.loads(line)
            dcid = rec['dcid']
            qids = sorted(set(rec.get('qids', [])))
            claims = rec.get('claims', {})

            # 1. WikidataGeos node
            types = resolve_place_types(rec)
            type_of_str = _format_ref_list(types)
            geo_node: Dict[str, Any] = OrderedDict()
            geo_node['Node'] = f'dcid:{dcid}'
            geo_node['typeOf'] = type_of_str
            if qids:
                geo_node['wikidataId'] = _format_str_list(qids)

            # Single name rule: preserve existing_name if present, else use label_en.
            existing_name = (rec.get('existing_name') or '').strip()
            label_en = (rec.get('label_en') or '').strip()
            canonical_name = existing_name or label_en
            if canonical_name:
                geo_node['name'] = f'"{escape_mcf_str(canonical_name)}"'

            alt_candidates: List[str] = []
            if existing_name and label_en and label_en != existing_name:
                alt_candidates.append(label_en)
            alt_candidates.extend(rec.get('aliases_en', []))
            sanitized_alts: List[str] = []
            seen_lower = {canonical_name.lower()} if canonical_name else set()
            for cand in alt_candidates:
                clean = sanitize_ascii_alias(cand)
                if clean and clean.lower() not in seen_lower:
                    seen_lower.add(clean.lower())
                    sanitized_alts.append(clean)
            if sanitized_alts:
                geo_node['alternateName'] = _format_str_list(sanitized_alts)

            parents = rec.get('contained_in_place', [])
            if parents:
                geo_node['containedInPlace'] = _format_ref_list(parents)

            capitals = rec.get('administrative_capital', [])
            if capitals:
                geo_node['administrativeCapital'] = _format_ref_list(capitals)

            coords = extract_valid_earth_coords(claims)
            if coords is not None:
                geo_node['latitude'] = coords[0]
                geo_node['longitude'] = coords[1]

            same_as_uris = [
                f'https://www.wikidata.org/entity/{q}'
                for q in sorted(set(rec.get('same_as_qids', [])))
            ]
            for stmt in claims.get('P460', []):
                if stmt.get('rank') != 'deprecated' and isinstance(
                        stmt.get('value'), str):
                    uri = f"https://www.wikidata.org/entity/{stmt['value']}"
                    if uri not in same_as_uris:
                        same_as_uris.append(uri)
            if same_as_uris:
                geo_node['sameAs'] = _format_str_list(same_as_uris)

            superseded = rec.get('superseded_by', [])
            if superseded:
                geo_node['supersededBy'] = _format_ref_list(superseded)

            f_geos.write(
                mcf_file_util.node_dict_to_text(
                    geo_node, default_pvs=_EMPTY_DEFAULT_PVS) + '\n\n')
            counters.add_counter('geos_nodes', 1)

            # 2. WikidataI18nNames node (resolved typeOf + union nameWithLanguage)
            labels: Dict[str, str] = rec.get('labels', {})
            if labels:
                nwl = [
                    f'"{escape_mcf_str(text)}@{lang}"'
                    for lang, text in sorted(labels.items())
                    if text and lang
                ]
                if nwl:
                    i18n_node: Dict[str, Any] = OrderedDict([
                        ('Node', f'dcid:{dcid}'),
                        ('typeOf', type_of_str),
                        ('nameWithLanguage', ', '.join(nwl)),
                    ])
                    f_i18n.write(
                        mcf_file_util.node_dict_to_text(
                            i18n_node, default_pvs=_EMPTY_DEFAULT_PVS) + '\n\n')
                    counters.add_counter('i18n_nodes', 1)

            # 3. WikidataOtherIdGeos node (resolved typeOf + external IDs)
            other_node: Dict[str, Any] = OrderedDict([
                ('Node', f'dcid:{dcid}'),
                ('typeOf', type_of_str),
            ])
            has_ext = False
            for pid in sorted(ext_id_props):
                if pid not in claims:
                    continue
                dc_prop = ext_id_props[pid].get('dc_name', '')
                if not dc_prop:
                    continue
                vals: List[str] = []
                for stmt in claims[pid]:
                    if stmt.get('rank') == 'deprecated':
                        continue
                    v = stmt.get('value')
                    if isinstance(v,
                                  str) and v.strip() and v.strip() not in vals:
                        vals.append(v.strip())
                if vals:
                    other_node[dc_prop] = _format_str_list(vals)
                    has_ext = True
            if has_ext:
                f_other.write(
                    mcf_file_util.node_dict_to_text(
                        other_node, default_pvs=_EMPTY_DEFAULT_PVS) + '\n\n')
                counters.add_counter('other_id_nodes', 1)

    refresh_date = _resolve_refresh_date(dump_metadata_json,
                                         gcs_base_path=gcs_base_path,
                                         gcs_client=gcs_client)
    prov_nodes = {
        'dcid:dc/base/WikidataPlaces':
            OrderedDict([
                ('Node', 'dcid:dc/base/WikidataPlaces'),
                ('typeOf', 'dcs:Provenance'),
                ('sourceDataRefreshDate', f'"{refresh_date}"'),
            ])
    }
    mcf_file_util.write_mcf_nodes(prov_nodes,
                                  prov_mcf,
                                  default_pvs=_EMPTY_DEFAULT_PVS)

    counts = {
        'geos_nodes': counters.get_counter('geos_nodes'),
        'i18n_nodes': counters.get_counter('i18n_nodes'),
        'other_id_nodes': counters.get_counter('other_id_nodes'),
    }
    logging.info('emit_place_mcfs complete: %s', counts)
    return {
        'geos_mcf': geos_mcf,
        'i18n_mcf': i18n_mcf,
        'other_id_mcf': other_mcf,
        'provenance_dynamic_mcf': prov_mcf,
        'counts': counts,
    }


def _define_flags():
    flags.DEFINE_string(
        'reconciled_places_jsonl_gz',
        'reconcile_out/reconciled_places.jsonl.gz',
        'Path to reconciled_places.jsonl.gz from reconcile_places.py.')
    flags.DEFINE_string(
        'extract_properties_json',
        os.path.join(_REPO_ROOT, 'scripts', 'wikidata', 'extract',
                     'extract_properties.json'),
        'Path to extract_properties.json.')
    flags.DEFINE_string(
        'output_dir', 'output',
        'Output directory for MCF subdirs and dynamic provenance.')
    flags.DEFINE_string('dump_metadata_json', '',
                        'Optional Stage 0 metadata.json for refresh date.')
    flags.DEFINE_string(
        'gcs_base_path', '',
        'Optional GCS/local base path for resolving refresh date.')


def main(_):
    FLAGS = flags.FLAGS
    emit_place_mcfs(
        reconciled_places_jsonl_gz=FLAGS.reconciled_places_jsonl_gz,
        extract_properties_json=FLAGS.extract_properties_json,
        output_dir=FLAGS.output_dir,
        dump_metadata_json=FLAGS.dump_metadata_json or None,
        gcs_base_path=FLAGS.gcs_base_path or None,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
