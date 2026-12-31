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
"""Stage 2A (Part 1): Reconcile Wikidata places, enforce unique QID->DCID, verify hierarchy."""

from collections import defaultdict
import csv
from datetime import datetime
from datetime import timezone
import glob
import gzip
import json
import os
import sys
import tempfile
from typing import Any, Dict, List, Optional, Set, Tuple

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

from counters import Counters

from scripts.wikidata.common import config_loader
from scripts.wikidata.common import gcs_cache
from scripts.wikidata.common import wikidata_json

EARTH_DCID = 'Earth'
EARTH_QID = 'Q2'
DEFAULT_ROOT_ANCHORS = frozenset({
    EARTH_DCID,
    'africa',
    'antarctica',
    'asia',
    'europe',
    'northamerica',
    'oceania',
    'southamerica',
})


def dcid_precedence_key(dcid: str, qid: str) -> Tuple[int, int, int, str]:
    """Deterministic tie-breaking key for SHARED_QID collisions (smaller wins)."""
    return wikidata_json.dcid_precedence_key(dcid, qid)


def load_redirects(redirects_csv: Optional[str]) -> Dict[str, str]:
    """Loads transitive redirects q_old -> final q_new."""
    raw_map: Dict[str, str] = {}
    if not redirects_csv or not os.path.exists(redirects_csv):
        return raw_map
    with open(redirects_csv, 'r', encoding='utf-8') as f:
        for row in csv.DictReader(f):
            if (row.get('status') or '').strip() != 'redirected':
                continue
            q_old = (row.get('q_old') or '').strip()
            q_new = (row.get('q_new') or '').strip()
            if q_old and q_new and q_old != q_new:
                raw_map[q_old] = q_new

    resolved: Dict[str, str] = {}
    for src in raw_map:
        curr = src
        seen = {curr}
        while curr in raw_map:
            nxt = raw_map[curr]
            if nxt in seen:
                break
            seen.add(nxt)
            curr = nxt
        resolved[src] = curr
    return resolved


def load_existing_places(
    existing_places_csv: str,
) -> Tuple[Dict[str, Set[str]], Dict[str, Dict[str, Any]]]:
    """Loads existing DC places -> (qid_to_dcids, dcid_metadata)."""
    qid_to_dcids: Dict[str, Set[str]] = defaultdict(set)
    dcid_meta: Dict[str, Dict[str, Any]] = {}
    with open(existing_places_csv, 'r', encoding='utf-8') as f:
        for row in csv.DictReader(f):
            dcid = (row.get('dcid') or '').strip()
            qid = (row.get('qid') or '').strip()
            if not dcid or not qid:
                continue
            qid_to_dcids[qid].add(dcid)
            meta = dcid_meta.setdefault(
                dcid, {
                    'qids': set(),
                    'existing_type_of': set(),
                    'existing_name': '',
                    'existing_contained_in': set(),
                })
            meta['qids'].add(qid)
            for t in (row.get('existing_type_of') or '').split('|'):
                if t.strip():
                    meta['existing_type_of'].add(t.strip())
            name = (row.get('existing_name') or '').strip()
            if name and not meta['existing_name']:
                meta['existing_name'] = name
            for p in (row.get('existing_contained_in') or '').split('|'):
                if p.strip():
                    meta['existing_contained_in'].add(p.strip())
    return qid_to_dcids, dcid_meta


def resolve_qid_collisions(
    qid_to_dcids: Dict[str, Set[str]],
    redirects: Dict[str, str],
) -> Tuple[Dict[str, str], List[Tuple[str, str, str, str]]]:
    """Strictly enforces QID -> unique DCID while allowing 1 DCID -> multiple QIDs."""
    qid_to_dcid: Dict[str, str] = {}
    collisions_by_qid: Dict[str, Tuple[str, str, str, str]] = {}

    for qid in sorted(qid_to_dcids):
        candidates = sorted(qid_to_dcids[qid],
                            key=lambda d: dcid_precedence_key(d, qid))
        winner = candidates[0]
        qid_to_dcid[qid] = winner
        if len(candidates) > 1:
            losers = candidates[1:]
            same_prefix = len({c.split('/', 1)[0] for c in candidates}) == 1
            rule = 'same_prefix_tiebreaker' if same_prefix else 'rankedIDProps'
            collisions_by_qid[qid] = (qid, winner, '|'.join(losers), rule)

    # Propagate redirects using the same rankedIDProps precedence + tie-breaker
    # when multiple QIDs converge on the same redirect target q_new.
    redirect_candidates: Dict[str, Set[str]] = defaultdict(set)
    for q_old, q_new in redirects.items():
        if q_old in qid_to_dcid:
            redirect_candidates[q_new].add(qid_to_dcid[q_old])

    for q_new in sorted(redirect_candidates):
        pool = set(redirect_candidates[q_new])
        if q_new in qid_to_dcids:
            pool |= set(qid_to_dcids[q_new])
        candidates = sorted(pool, key=lambda d: dcid_precedence_key(d, q_new))
        winner = candidates[0]
        qid_to_dcid[q_new] = winner
        if len(candidates) > 1:
            losers = candidates[1:]
            same_prefix = len({c.split('/', 1)[0] for c in candidates}) == 1
            rule = ('redirect_same_prefix_tiebreaker'
                    if same_prefix else 'redirect_rankedIDProps')
            collisions_by_qid[q_new] = (q_new, winner, '|'.join(losers), rule)

    collisions = [collisions_by_qid[q] for q in sorted(collisions_by_qid)]
    return qid_to_dcid, collisions


def extract_active_item_qids(
    claims: Dict[str, Any],
    prop_id: str,
    drop_end_dated: bool = True,
) -> List[str]:
    """Extracts non-deprecated item QIDs for prop_id, dropping P582 end-dated statements."""
    result: List[str] = []
    for stmt in claims.get(prop_id, []):
        if stmt.get('rank') == 'deprecated':
            continue
        if stmt.get('snaktype', 'value') != 'value':
            continue
        if drop_end_dated and stmt.get('qualifiers', {}).get('P582'):
            continue
        val = stmt.get('value')
        if isinstance(val, str) and val.startswith('Q') and val not in result:
            result.append(val)
    return result


def break_cycles_and_check_earth(
    parent_graph: Dict[str, List[str]],
    root_dcid: str = EARTH_DCID,
    root_anchors: Optional[Set[str]] = None,
) -> Tuple[Dict[str, List[str]], List[Tuple[str, str, str]]]:
    """Runs iterative DFS cycle detection (breaking back-edges) and Earth reachability check."""
    cleaned: Dict[str, List[str]] = {k: list(v) for k, v in parent_graph.items()}
    audit_rows: List[Tuple[str, str, str]] = []
    anchors = set(DEFAULT_ROOT_ANCHORS) if root_anchors is None else set(
        root_anchors)
    anchors.add(root_dcid)

    # 0 = unvisited, 1 = on current DFS stack, 2 = fully explored
    state: Dict[str, int] = {}
    for start in sorted(cleaned):
        if state.get(start, 0) != 0:
            continue
        stack: List[Tuple[str, int]] = [(start, 0)]
        state[start] = 1
        while stack:
            node, idx = stack[-1]
            neighbors = cleaned.get(node, [])
            if idx < len(neighbors):
                stack[-1] = (node, idx + 1)
                nxt = neighbors[idx]
                if nxt == node or state.get(nxt, 0) == 1:
                    # Cycle detected: mark for removal.
                    audit_rows.append(
                        (node, 'cycle_broken', f'removed_parent={nxt}'))
                    neighbors[idx] = ''
                elif state.get(nxt, 0) == 0:
                    state[nxt] = 1
                    stack.append((nxt, 0))
            else:
                cleaned[node] = [p for p in neighbors if p]
                state[node] = 2
                stack.pop()

    # Check Earth reachability via memoized traversal.
    # Countries (country/*) and continents are valid top-level DC KG root anchors
    # because Wikidata does not assert P131=Earth on sovereign states.
    reaches_earth: Dict[str, bool] = {a: True for a in anchors}

    def _is_root_anchor(node: str) -> bool:
        return node in anchors or node.startswith('country/')

    def _can_reach_earth(node: str) -> bool:
        if node in reaches_earth:
            return reaches_earth[node]
        if _is_root_anchor(node):
            reaches_earth[node] = True
            return True
        visited: Set[str] = set()
        queue = [node]
        found = False
        while queue:
            curr = queue.pop()
            if _is_root_anchor(curr) or reaches_earth.get(curr, False):
                found = True
                break
            if curr in visited:
                continue
            visited.add(curr)
            for p in cleaned.get(curr, []):
                if p not in visited:
                    queue.append(p)
        reaches_earth[node] = found
        return found

    for dcid in sorted(cleaned):
        if _is_root_anchor(dcid):
            continue
        if not _can_reach_earth(dcid):
            audit_rows.append((
                dcid,
                'unreachable_earth',
                f"parents={'|'.join(cleaned.get(dcid, [])) or 'NONE'}",
            ))

    audit_rows.sort()
    return cleaned, audit_rows


def _merge_claims(
    dst_claims: Dict[str, List[Dict[str, Any]]],
    src_claims: Dict[str, List[Dict[str, Any]]],
) -> None:
    """Losslessly merges Wikidata claim statements per property, deduplicating by ID."""
    for pid, stmts in src_claims.items():
        if not stmts:
            continue
        existing = dst_claims.setdefault(pid, [])
        seen_keys = {
            (s.get('id') or json.dumps(s, sort_keys=True)) for s in existing
        }
        for stmt in stmts:
            key = stmt.get('id') or json.dumps(stmt, sort_keys=True)
            if key not in seen_keys:
                seen_keys.add(key)
                existing.append(stmt)


def _iter_snapshot_records(snapshot_dir: str):
    pattern = os.path.join(snapshot_dir, 'places_snapshot_*.jsonl.gz')
    paths = sorted(glob.glob(pattern))
    if not paths:
        alt = os.path.join(snapshot_dir, 'places_snapshot.jsonl.gz')
        if os.path.exists(alt):
            paths = [alt]
    for path in paths:
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line:
                    yield json.loads(line)


def reconcile_places(
    snapshot_dir: str,
    existing_places_csv: str,
    place_types_json: str,
    output_dir: str,
    redirects_csv: Optional[str] = None,
    gcs_base_path: Optional[str] = None,
    gcs_client=None,
) -> Dict[str, Any]:
    """Reconciles Stage 1 snapshot with existing DC places and emits Stage 2A artifacts."""
    os.makedirs(output_dir, exist_ok=True)
    counters = Counters()
    snap_version = ''

    with tempfile.TemporaryDirectory(prefix='wd_reconcile_cache_') as cache_dir:
        if gcs_base_path:
            if not snapshot_dir:
                latest_snap = gcs_cache.find_latest_committed_snapshot(
                    gcs_base_path, client=gcs_client)
                if not latest_snap:
                    raise FileNotFoundError(
                        f'No committed Stage 1 snapshot found under {gcs_base_path}'
                    )
                snapshot_dir = latest_snap['snapshot_dir']
                snap_version = latest_snap.get('dump_version', '')
            if not existing_places_csv:
                existing_places_csv = gcs_cache.join_path(
                    gcs_base_path, 'baselines', 'existing_places.csv')
            if not redirects_csv:
                cand_redir = gcs_cache.join_path(snapshot_dir, 'redirects.csv')
                if gcs_cache.path_exists(cand_redir, client=gcs_client):
                    redirects_csv = cand_redir

        snapshot_dir = gcs_cache.materialize_snapshot_dir(snapshot_dir,
                                                          os.path.join(
                                                              cache_dir,
                                                              'snapshot'),
                                                          client=gcs_client)
        existing_places_csv = gcs_cache.materialize_file(
            existing_places_csv,
            os.path.join(cache_dir, 'existing_places.csv'),
            client=gcs_client)
        if redirects_csv:
            redirects_csv = gcs_cache.materialize_file(redirects_csv,
                                                       os.path.join(
                                                           cache_dir,
                                                           'redirects.csv'),
                                                       client=gcs_client)

        pt_cfg = config_loader.load_place_types(place_types_json)
        base_type_names: Dict[str, str] = pt_cfg['base_types']

        redirects = load_redirects(redirects_csv)
        qid_to_dcids, dcid_meta = load_existing_places(existing_places_csv)
        if not qid_to_dcids:
            raise ValueError(
                f'Refusing to reconcile with empty existing_places.csv: '
                f'{existing_places_csv}')
        qid_to_dcid, collisions = resolve_qid_collisions(
            qid_to_dcids, redirects)
        qid_to_dcid.setdefault(EARTH_QID, EARTH_DCID)

        # First pass over snapshot: assign DCIDs to net-new QIDs so P131/P36 targets resolve.
        snapshot_records: List[Dict[str, Any]] = []
        for rec in _iter_snapshot_records(snapshot_dir):
            counters.add_counter('snapshot_records_read', 1)
            qid = rec['qid']
            resolved_qid = redirects.get(qid, qid)
            if resolved_qid not in qid_to_dcid:
                qid_to_dcid[resolved_qid] = f'wikidataId/{resolved_qid}'
            if qid not in qid_to_dcid:
                qid_to_dcid[qid] = qid_to_dcid[resolved_qid]
            snapshot_records.append(rec)

    # Reverse redirects: target_qid -> [old_qids] for sameAs emission.
    reverse_redirects: Dict[str, List[str]] = defaultdict(list)
    for q_old, q_new in sorted(redirects.items()):
        reverse_redirects[q_new].append(q_old)

    # Sort snapshot records deterministically (self-matching QID first, then
    # numeric QID) so multi-QID DCID merges are completely independent of shard
    # or parallel extraction order.
    snapshot_records.sort(key=lambda r: (
        0 if qid_to_dcid.get(redirects.get(r['qid'], r['qid'])) ==
        f"wikidataId/{r['qid']}" else 1,
        wikidata_json.parse_qid_int(r['qid']) or 10**18,
        r['qid'],
    ))

    # Build per-DCID reconciled records (merging multi-QID DCIDs deterministically).
    reconciled_by_dcid: Dict[str, Dict[str, Any]] = {}
    parent_graph: Dict[str, List[str]] = {}
    counters.set_counter('total', len(snapshot_records))

    for rec in snapshot_records:
        counters.add_counter('processed', 1)
        qid = rec['qid']
        resolved_qid = redirects.get(qid, qid)
        dcid = qid_to_dcid[resolved_qid]
        existing = dcid_meta.get(dcid, {})
        claims = rec.get('claims', {})

        # Resolve containedInPlace: P131 (active) -> fallback P17 -> P30 -> existing -> Earth (for Country/Continent).
        p131_qids = extract_active_item_qids(claims,
                                             'P131',
                                             drop_end_dated=True)
        resolved_parents = [
            qid_to_dcid[redirects.get(pq, pq)]
            for pq in p131_qids
            if redirects.get(pq, pq) in qid_to_dcid
        ]
        if not resolved_parents and dcid != EARTH_DCID:
            p17_qids = extract_active_item_qids(claims,
                                                'P17',
                                                drop_end_dated=True)
            resolved_parents = [
                qid_to_dcid[redirects.get(pq, pq)]
                for pq in p17_qids
                if redirects.get(pq, pq) in qid_to_dcid
            ]
        if not resolved_parents and dcid != EARTH_DCID:
            p30_qids = extract_active_item_qids(claims,
                                                'P30',
                                                drop_end_dated=True)
            resolved_parents = [
                qid_to_dcid[redirects.get(pq, pq)]
                for pq in p30_qids
                if redirects.get(pq, pq) in qid_to_dcid
            ]
        if not resolved_parents and existing.get('existing_contained_in'):
            resolved_parents = sorted(existing['existing_contained_in'])

        matched_dc_types = sorted({
            base_type_names[bt]
            for bt in rec.get('matched_base_types', [])
            if bt in base_type_names
        })
        if (not resolved_parents and dcid != EARTH_DCID and
                any(t in ('Country', 'Continent') for t in matched_dc_types)):
            resolved_parents = [EARTH_DCID]

        # Remove self-loops up front.
        resolved_parents = [
            p for p in dict.fromkeys(resolved_parents) if p != dcid
        ]

        # Resolve P36 (administrativeCapital) and P1366 (supersededBy).
        p36_dcids = [
            qid_to_dcid[redirects.get(cq, cq)]
            for cq in extract_active_item_qids(
                claims, 'P36', drop_end_dated=True)
            if redirects.get(cq, cq) in qid_to_dcid
        ]
        p1366_dcids = [
            qid_to_dcid.get(redirects.get(sq, sq), f'wikidataId/{sq}') for sq in
            extract_active_item_qids(claims, 'P1366', drop_end_dated=False)
        ]

        entry = reconciled_by_dcid.get(dcid)
        if entry is None:
            entry = {
                'dcid':
                    dcid,
                'qids':
                    sorted(set(existing.get('qids', set())) | {qid}),
                'primary_qid':
                    qid,
                'is_existing_dc':
                    bool(existing),
                'existing_name':
                    existing.get('existing_name', ''),
                'existing_type_of':
                    sorted(existing.get('existing_type_of', set())),
                'matched_dc_types':
                    matched_dc_types,
                'label_en':
                    rec.get('label_en', ''),
                'aliases_en':
                    list(rec.get('aliases_en', [])),
                'labels':
                    dict(rec.get('labels', {})),
                'contained_in_place':
                    resolved_parents,
                'administrative_capital':
                    p36_dcids,
                'superseded_by':
                    p1366_dcids,
                'same_as_qids':
                    list(reverse_redirects.get(qid, [])),
                'claims': {
                    pid: list(stmts) for pid, stmts in claims.items()
                },
            }
            reconciled_by_dcid[dcid] = entry
        else:
            # Multi-QID DCID merge: preserve all QIDs, claims, labels, types, parents.
            entry['qids'] = sorted(set(entry['qids']) | {qid})
            entry['matched_dc_types'] = sorted(
                set(entry['matched_dc_types']) | set(matched_dc_types))
            entry['contained_in_place'] = list(
                dict.fromkeys(entry['contained_in_place'] + resolved_parents))
            entry['administrative_capital'] = list(
                dict.fromkeys(entry['administrative_capital'] + p36_dcids))
            entry['superseded_by'] = list(
                dict.fromkeys(entry['superseded_by'] + p1366_dcids))
            entry['same_as_qids'] = sorted(
                set(entry['same_as_qids']) |
                set(reverse_redirects.get(qid, [])))
            for lang, lbl in rec.get('labels', {}).items():
                entry['labels'].setdefault(lang, lbl)
            rec_label_en = (rec.get('label_en') or '').strip()
            if rec_label_en:
                if not entry['label_en']:
                    entry['label_en'] = rec_label_en
                elif rec_label_en != entry['label_en']:
                    entry['aliases_en'].append(rec_label_en)
            entry['aliases_en'] = list(
                dict.fromkeys(entry['aliases_en'] +
                              list(rec.get('aliases_en', []))))
            _merge_claims(entry['claims'], claims)

    # Build full parent graph (including existing DC places not in partial snapshot)
    # so Earth reachability can traverse through known existing parents.
    for dcid, meta in dcid_meta.items():
        if dcid not in reconciled_by_dcid:
            parent_graph[dcid] = sorted(meta.get('existing_contained_in',
                                                 set()))
    for dcid, entry in reconciled_by_dcid.items():
        parent_graph[dcid] = list(entry['contained_in_place'])

    cleaned_graph, hierarchy_audit = break_cycles_and_check_earth(parent_graph)
    for dcid, entry in reconciled_by_dcid.items():
        entry['contained_in_place'] = cleaned_graph.get(dcid, [])

    reconciled_path = os.path.join(output_dir, 'reconciled_places.jsonl.gz')
    with gzip.open(reconciled_path, 'wt', encoding='utf-8') as f:
        for dcid in sorted(reconciled_by_dcid):
            f.write(
                json.dumps(reconciled_by_dcid[dcid], separators=(',', ':')) +
                '\n')

    qid_to_dcid_csv = os.path.join(output_dir, 'qid_to_dcid.csv')
    with open(qid_to_dcid_csv, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['qid', 'dcid', 'is_existing_dc'])
        for qid in sorted(qid_to_dcid):
            dcid = qid_to_dcid[qid]
            writer.writerow([qid, dcid, '1' if dcid in dcid_meta else '0'])

    collision_csv = os.path.join(output_dir, 'collision_report.csv')
    with open(collision_csv, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['qid', 'winner_dcid', 'loser_dcids', 'rule'])
        writer.writerows(collisions)

    hierarchy_csv = os.path.join(output_dir, 'hierarchy_audit.csv')
    with open(hierarchy_csv, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['dcid', 'issue_type', 'detail'])
        writer.writerows(sorted(hierarchy_audit))

    counters.set_counter('places_count', len(reconciled_by_dcid))
    counters.set_counter('qids_mapped', len(qid_to_dcid))
    counters.set_counter('collisions_count', len(collisions))
    counters.set_counter('hierarchy_issues_count', len(hierarchy_audit))
    counters_csv = os.path.join(output_dir, 'counters.csv')
    gcs_cache.export_counters_csv(counters, counters_csv)

    if gcs_base_path and gcs_cache.is_gcs_path(gcs_base_path):
        version = snap_version or datetime.now(timezone.utc).strftime('%Y%m%d')
        places_dir_uri = gcs_cache.join_path(gcs_base_path, 'places', version)
        gcs_cache.upload_dir_files(
            local_dir=output_dir,
            dst_dir=places_dir_uri,
            filenames=[
                'reconciled_places.jsonl.gz',
                'qid_to_dcid.csv',
                'collision_report.csv',
                'hierarchy_audit.csv',
                'counters.csv',
            ],
            client=gcs_client,
        )
        gcs_cache.write_json_atomic(
            gcs_cache.join_path(places_dir_uri, 'reconcile_meta.json'),
            {
                'status': 'COMMITTED',
                'dump_version': version,
                'places_count': len(reconciled_by_dcid),
                'qids_mapped': len(qid_to_dcid),
                'created_utc': datetime.now(timezone.utc).isoformat(),
            },
            client=gcs_client,
        )

    logging.info(
        'reconcile_places complete: places=%d qids=%d collisions=%d hierarchy_issues=%d',
        len(reconciled_by_dcid), len(qid_to_dcid), len(collisions),
        len(hierarchy_audit))
    return {
        'reconciled_places_jsonl_gz': reconciled_path,
        'qid_to_dcid_csv': qid_to_dcid_csv,
        'collision_report_csv': collision_csv,
        'hierarchy_audit_csv': hierarchy_csv,
        'counters_csv': counters_csv,
        'places_count': len(reconciled_by_dcid),
        'qids_mapped': len(qid_to_dcid),
        'collisions_count': len(collisions),
        'hierarchy_issues_count': len(hierarchy_audit),
    }


def _define_flags():
    flags.DEFINE_string('snapshot_dir', '',
                        'Directory containing places_snapshot_*.jsonl.gz.')
    flags.DEFINE_string('existing_places_csv', '',
                        'Path to existing_places.csv.')
    flags.DEFINE_string(
        'place_types_json',
        os.path.join(_REPO_ROOT, 'scripts', 'wikidata', 'extract',
                     'place_types.json'), 'Path to place_types.json.')
    flags.DEFINE_string('redirects_csv', '', 'Optional path to redirects.csv.')
    flags.DEFINE_string('output_dir', 'reconcile_out',
                        'Output directory for reconciled artifacts.')
    flags.DEFINE_string(
        'gcs_base_path', '',
        'Optional GCS/local base path for resolving Stage 1 inputs and uploading outputs.'
    )


def main(_):
    FLAGS = flags.FLAGS
    reconcile_places(
        snapshot_dir=FLAGS.snapshot_dir,
        existing_places_csv=FLAGS.existing_places_csv,
        place_types_json=FLAGS.place_types_json,
        output_dir=FLAGS.output_dir,
        redirects_csv=FLAGS.redirects_csv or None,
        gcs_base_path=gcs_cache.resolve_gcs_base_path(FLAGS.gcs_base_path),
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
