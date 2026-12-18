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
"""Stage 2B (Part 1): Filter, normalize, and deduplicate Wikidata P1082 population."""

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
from typing import Any, Dict, Optional, Set, Tuple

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

from scripts.wikidata.common import gcs_cache
from scripts.wikidata.common import wikidata_json

# Wikidata QIDs for census determination methods (P459).
CENSUS_METHOD_QIDS = frozenset({'Q39825', 'Q15911027', 'Q29051383'})


def load_redirects(redirects_csv: Optional[str]) -> Dict[str, str]:
    """Loads transitive redirect chains q_old -> final q_new from redirects.csv."""
    raw_map: Dict[str, str] = {}
    if not redirects_csv or not os.path.exists(redirects_csv):
        return raw_map
    with open(redirects_csv, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            if (row.get('status') or '').strip() != 'redirected':
                continue
            q_old = (row.get('q_old') or '').strip()
            q_new = (row.get('q_new') or '').strip()
            if q_old and q_new and q_old != q_new:
                raw_map[q_old] = q_new

    resolved: Dict[str, str] = {}
    for src in raw_map:
        curr = src
        visited = {curr}
        while curr in raw_map:
            nxt = raw_map[curr]
            if nxt in visited:
                break
            visited.add(nxt)
            curr = nxt
        resolved[src] = curr
    return resolved


def load_qid_to_dcid(
    qid_to_dcid_csv: str,
    redirects: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Loads QID -> canonical DCID map and propagates redirects with rankedIDProps precedence."""
    qid_to_dcids: Dict[str, Set[str]] = defaultdict(set)
    with open(qid_to_dcid_csv, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            qid = (row.get('qid') or '').strip()
            dcid = (row.get('dcid') or '').strip()
            if qid and dcid:
                qid_to_dcids[qid].add(dcid)

    qid_to_dcid: Dict[str, str] = {
        qid: min(dcids, key=lambda d: wikidata_json.dcid_precedence_key(d, qid))
        for qid, dcids in qid_to_dcids.items()
    }

    if redirects:
        # Collect all DCID candidates converging onto each redirect target q_new
        # and pick the highest-precedence DCID deterministically.
        redirect_candidates: Dict[str, Set[str]] = defaultdict(set)
        for q_old, q_new in redirects.items():
            if q_old in qid_to_dcid:
                redirect_candidates[q_new].add(qid_to_dcid[q_old])
        for q_new, pool in redirect_candidates.items():
            if q_new in qid_to_dcids:
                pool = pool | qid_to_dcids[q_new]
            qid_to_dcid[q_new] = min(
                pool,
                key=lambda d: wikidata_json.dcid_precedence_key(d, q_new),
            )
    return qid_to_dcid


def _is_future_date(obs_date: str, run_date_iso: str) -> bool:
    """Returns True if obs_date (YYYY, YYYY-MM, or YYYY-MM-DD) exceeds run_date_iso."""
    obs_parts = tuple(int(p) for p in obs_date.split('-'))
    run_parts = tuple(int(p) for p in run_date_iso.split('-'))[:len(obs_parts)]
    return obs_parts > run_parts


def maybe_round_to_year(obs_date: str) -> str:
    """Rounds YYYY-01-01 -> YYYY and YYYY-12-31 -> YYYY+1 for parity with google3."""
    if len(obs_date) != 10:
        return obs_date
    if obs_date.endswith('-12-31'):
        return f'{int(obs_date[:4]) + 1:04d}'
    if obs_date.endswith('-01-01'):
        return obs_date[:4]
    return obs_date


def _extract_p585_date(
    stmt: Dict[str, Any],
    run_date_iso: str,
) -> Tuple[Optional[str], Optional[str], str]:
    """Extracts and validates P585 point-in-time qualifier -> (obs_date, err, raw_str)."""
    p585_list = stmt.get('qualifiers', {}).get('P585', [])
    if not p585_list:
        return None, 'missing_date', ''
    first = p585_list[0]
    if not isinstance(first, dict):
        return None, 'unparseable_date', str(first)
    raw_time = first.get('time') or ''
    precision = first.get('precision')
    obs_date, err = wikidata_json.format_wikidata_time(raw_time, precision)
    if err:
        return None, err, str(raw_time)
    assert obs_date is not None
    if _is_future_date(obs_date, run_date_iso):
        return None, 'future_date', str(raw_time)
    return maybe_round_to_year(obs_date), None, str(raw_time)


def _is_census_statement(stmt: Dict[str, Any]) -> bool:
    """Returns True if any P459 determination method qualifier indicates a census."""
    p459_list = stmt.get('qualifiers', {}).get('P459', [])
    return any(val in CENSUS_METHOD_QIDS for val in p459_list)


def _dedup_rank_key(candidate: Dict[str, Any]) -> Tuple[int, int, str]:
    """Deterministic dedup sort key (smaller is better): preferred, census, stmt_id."""
    return (
        0 if candidate['rank'] == 'preferred' else 1,
        0 if candidate['is_census'] else 1,
        candidate['statement_id'],
    )


def _iter_snapshot_records(snapshot_dir: str):
    """Yields parsed JSON records from places_snapshot_*.jsonl.gz in sorted order."""
    pattern = os.path.join(snapshot_dir, 'places_snapshot_*.jsonl.gz')
    paths = sorted(glob.glob(pattern))
    if not paths:
        alt = os.path.join(snapshot_dir, 'places_snapshot.jsonl.gz')
        if os.path.exists(alt):
            paths = [alt]
    if not paths:
        raise FileNotFoundError(
            f'No places_snapshot_*.jsonl.gz shards found in {snapshot_dir}')
    for path in paths:
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line:
                    yield json.loads(line)


def process_population(
    snapshot_dir: str,
    qid_to_dcid_csv: str,
    output_dir: str,
    redirects_csv: Optional[str] = None,
    run_date: Optional[str] = None,
    gcs_base_path: Optional[str] = None,
    gcs_client=None,
) -> Dict[str, Any]:
    """Extracts, filters, normalizes, and deduplicates P1082 observations."""
    os.makedirs(output_dir, exist_ok=True)
    run_date_iso = run_date or datetime.now(timezone.utc).strftime('%Y-%m-%d')

    counters = Counters()
    counters.set_counter('entities_scanned', 0)
    counters.set_counter('observations_kept', 0)
    counters.set_counter('rows_dropped_total', 0)
    best_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    dropped_csv = os.path.join(output_dir, 'dropped_rows_audit.csv')
    dropped_tmp = f'{dropped_csv}.tmp'

    with tempfile.TemporaryDirectory(prefix='wd_pop_cache_') as cache_dir:
        if gcs_base_path:
            if not snapshot_dir:
                latest_snap = gcs_cache.find_latest_committed_snapshot(
                    gcs_base_path, client=gcs_client)
                if not latest_snap:
                    raise FileNotFoundError(
                        f'No committed Stage 1 snapshot found under {gcs_base_path}'
                    )
                snapshot_dir = latest_snap['snapshot_dir']
            if not qid_to_dcid_csv:
                latest_rec = gcs_cache.find_latest_reconciled_meta(
                    gcs_base_path, client=gcs_client)
                if latest_rec:
                    qid_to_dcid_csv = gcs_cache.join_path(
                        latest_rec['reconcile_dir'], 'qid_to_dcid.csv')
                else:
                    qid_to_dcid_csv = gcs_cache.join_path(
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
        qid_to_dcid_csv = gcs_cache.materialize_file(qid_to_dcid_csv,
                                                     os.path.join(
                                                         cache_dir,
                                                         'qid_to_dcid.csv'),
                                                     client=gcs_client)
        if redirects_csv:
            redirects_csv = gcs_cache.materialize_file(redirects_csv,
                                                       os.path.join(
                                                           cache_dir,
                                                           'redirects.csv'),
                                                       client=gcs_client)

        redirects = load_redirects(redirects_csv)
        qid_to_dcid = load_qid_to_dcid(qid_to_dcid_csv, redirects=redirects)
        counters.set_counter('total', len(qid_to_dcid))

        try:
            with open(dropped_tmp, 'w', encoding='utf-8', newline='') as drop_f:
                drop_writer = csv.writer(drop_f)
                drop_writer.writerow([
                    'qid', 'dcid', 'statement_id', 'reason', 'raw_date',
                    'raw_value'
                ])

                def _record_drop(qid: str, dcid: str, stmt_id: str, reason: str,
                                 raw_date: str, raw_value: str) -> None:
                    counters.add_counter(f'dropped:{reason}', 1)
                    counters.add_counter('rows_dropped_total', 1)
                    drop_writer.writerow(
                        [qid, dcid, stmt_id, reason, raw_date, raw_value])

                for rec in _iter_snapshot_records(snapshot_dir):
                    counters.add_counter('processed', 1)
                    counters.add_counter('entities_scanned', 1)
                    qid = rec.get('qid', '')
                    resolved_qid = redirects.get(qid, qid)
                    dcid = qid_to_dcid.get(resolved_qid) or qid_to_dcid.get(qid)
                    if not dcid:
                        counters.add_counter('entities_unmapped_dcid', 1)
                        continue

                    p1082_stmts = rec.get('claims', {}).get('P1082', [])
                    if not p1082_stmts:
                        continue
                    counters.add_counter('entities_with_p1082', 1)

                    for stmt in p1082_stmts:
                        counters.add_counter('p1082_statements_seen', 1)
                        stmt_id = stmt.get('id', '')
                        rank = stmt.get('rank', 'normal')
                        snaktype = stmt.get('snaktype', 'value')
                        raw_val_obj = stmt.get('value')
                        raw_val_str = ''
                        if isinstance(raw_val_obj, dict):
                            raw_val_str = str(raw_val_obj.get('amount', ''))
                        elif raw_val_obj is not None:
                            raw_val_str = str(raw_val_obj)

                        p585_raw = ''
                        p585_list = stmt.get('qualifiers', {}).get('P585', [])
                        if p585_list and isinstance(p585_list[0], dict):
                            p585_raw = str(p585_list[0].get('time', ''))

                        if rank == 'deprecated':
                            _record_drop(qid, dcid, stmt_id, 'deprecated_rank',
                                         p585_raw, raw_val_str)
                            continue

                        if snaktype != 'value':
                            reason = f'non_value_snak:{snaktype}'
                            _record_drop(qid, dcid, stmt_id, reason, p585_raw,
                                         raw_val_str)
                            continue

                        if not isinstance(raw_val_obj, dict):
                            _record_drop(qid, dcid, stmt_id,
                                         'malformed_quantity', p585_raw,
                                         raw_val_str)
                            continue

                        val_int, val_err = wikidata_json.normalize_quantity_int(
                            raw_val_obj.get('amount'),
                            raw_val_obj.get('unit', '1'))
                        if val_err:
                            _record_drop(qid, dcid, stmt_id, val_err, p585_raw,
                                         raw_val_str)
                            continue

                        obs_date, date_err, raw_date = _extract_p585_date(
                            stmt, run_date_iso)
                        if date_err:
                            _record_drop(qid, dcid, stmt_id, date_err, raw_date,
                                         raw_val_str)
                            continue

                        assert val_int is not None and obs_date is not None
                        candidate = {
                            'observationAbout': dcid,
                            'observationDate': obs_date,
                            'value': val_int,
                            'qid': qid,
                            'statement_id': stmt_id,
                            'rank': rank,
                            'is_census': _is_census_statement(stmt),
                        }
                        key = (dcid, obs_date)
                        existing = best_by_key.get(key)
                        if existing is None:
                            best_by_key[key] = candidate
                        elif _dedup_rank_key(candidate) < _dedup_rank_key(
                                existing):
                            _record_drop(existing['qid'], dcid,
                                         existing['statement_id'],
                                         'dedup_loser', obs_date,
                                         str(existing['value']))
                            best_by_key[key] = candidate
                        else:
                            _record_drop(qid, dcid, stmt_id, 'dedup_loser',
                                         obs_date, str(val_int))
            os.replace(dropped_tmp, dropped_csv)
        except Exception:
            if os.path.exists(dropped_tmp):
                try:
                    os.remove(dropped_tmp)
                except OSError:
                    pass
            raise

    counters.set_counter('observations_kept', len(best_by_key))

    raw_pop_csv = os.path.join(output_dir, 'raw_population.csv')
    with open(raw_pop_csv, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([
            'observationAbout', 'observationDate', 'value', 'qid',
            'statement_id', 'rank', 'is_census'
        ])
        for key in sorted(best_by_key):
            row = best_by_key[key]
            writer.writerow([
                row['observationAbout'],
                row['observationDate'],
                row['value'],
                row['qid'],
                row['statement_id'],
                row['rank'],
                '1' if row['is_census'] else '0',
            ])

    counters_csv = os.path.join(output_dir, 'counters.csv')
    gcs_cache.export_counters_csv(counters, counters_csv)
    domain_counters = dict(gcs_cache.get_domain_counters(counters))

    logging.info(
        'process_population complete: scanned=%d kept=%d dropped=%d -> %s',
        domain_counters['entities_scanned'],
        domain_counters['observations_kept'],
        domain_counters['rows_dropped_total'], raw_pop_csv)
    return {
        'raw_population_csv': raw_pop_csv,
        'dropped_rows_audit_csv': dropped_csv,
        'counters_csv': counters_csv,
        'counters': domain_counters,
    }


def _define_flags():
    flags.DEFINE_string(
        'snapshot_dir', '',
        'Directory containing Stage 1 places_snapshot_*.jsonl.gz.')
    flags.DEFINE_string(
        'qid_to_dcid_csv', '',
        'Path to qid_to_dcid.csv (from Stage 2A or existing_places.csv).')
    flags.DEFINE_string('redirects_csv', '',
                        'Optional path to Stage 1 redirects.csv.')
    flags.DEFINE_string('output_dir', 'pop_work',
                        'Working directory for raw_population.csv and audits.')
    flags.DEFINE_string(
        'run_date', '',
        'Optional ISO date YYYY-MM-DD for future-date filtering (default today UTC).'
    )
    flags.DEFINE_string(
        'gcs_base_path', '',
        'Optional GCS/local base path for resolving Stage 1 / Stage 2A inputs.')


def main(_):
    FLAGS = flags.FLAGS
    gcs_base = (os.environ.get('WIKIDATA_GCS_BASE_PATH') or
                FLAGS.gcs_base_path or None)
    process_population(
        snapshot_dir=FLAGS.snapshot_dir,
        qid_to_dcid_csv=FLAGS.qid_to_dcid_csv,
        output_dir=FLAGS.output_dir,
        redirects_csv=FLAGS.redirects_csv or None,
        run_date=FLAGS.run_date or None,
        gcs_base_path=gcs_base,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
