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
"""Stage 2B (Part 2): Offline outlier, parent-child, cross-source checks & provenance."""

from collections import OrderedDict
from collections import defaultdict
import csv
from datetime import datetime
from datetime import timezone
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

_STATVAR_IMPORTER_DIR = os.path.join(_REPO_ROOT, 'tools', 'statvar_importer')
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
for _p in (_STATVAR_IMPORTER_DIR, _UTIL_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config_map import ConfigMap
from counters import Counters
import filter_data_outliers
import mcf_file_util

from scripts.wikidata.common import gcs_cache

_EMPTY_DEFAULT_PVS: Dict[str, str] = OrderedDict()

DEFAULT_MIN_VALUE = 0.0
DEFAULT_MAX_VALUE = 10_000_000_000.0
DEFAULT_MAX_YEARLY_CHANGE_RATIO = 5.0
DEFAULT_PARENT_TOLERANCE = 1.05
DEFAULT_CROSS_SOURCE_HIGH_RATIO = 5.0
DEFAULT_CROSS_SOURCE_LOW_RATIO = 0.2
DEFAULT_ZERO_LARGE_PLACE_THRESHOLD = 10_000.0


def _obs_year(obs_date: str) -> int:
    return int(obs_date[:4])


def load_parent_map(
    reconciled_places_jsonl_gz: Optional[str] = None,
    existing_places_csv: Optional[str] = None,
) -> Dict[str, List[str]]:
    """Loads child_dcid -> [parent_dcids] from Stage 2A reconciled places or existing CSV."""
    parents: Dict[str, List[str]] = defaultdict(list)
    if reconciled_places_jsonl_gz and os.path.exists(
            reconciled_places_jsonl_gz):
        with gzip.open(reconciled_places_jsonl_gz, 'rt', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                dcid = rec.get('dcid', '')
                for p in rec.get('contained_in_place', []):
                    if p and p != dcid and p not in parents[dcid]:
                        parents[dcid].append(p)
    elif existing_places_csv and os.path.exists(existing_places_csv):
        with open(existing_places_csv, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                dcid = (row.get('dcid') or '').strip()
                raw_p = (row.get('existing_contained_in') or '').strip()
                if dcid and raw_p:
                    for p in raw_p.split('|'):
                        p = p.strip()
                        if p and p != dcid and p not in parents[dcid]:
                            parents[dcid].append(p)
    return dict(parents)


def load_existing_place_dcids(existing_places_csv: str) -> Set[str]:
    """Loads existing prod DC place DCIDs from baselines/existing_places.csv."""
    dcids: Set[str] = set()
    with open(existing_places_csv, 'r', encoding='utf-8') as f:
        for row in csv.DictReader(f):
            dcid = (row.get('dcid') or '').strip()
            if dcid:
                dcids.add(dcid)
    return dcids


def filter_undefined_places(
    rows: List[Dict[str, Any]],
    existing_place_dcids: Set[str],
) -> Tuple[List[Dict[str, Any]], List[Tuple[str, int, str, str]]]:
    """Post-processes final rows to drop places not yet defined in prod KG."""
    kept: List[Dict[str, Any]] = []
    skipped_stats: Dict[str, List[str]] = defaultdict(list)
    for r in rows:
        dcid = r['observationAbout']
        if dcid in existing_place_dcids:
            kept.append(r)
        else:
            skipped_stats[dcid].append(r['observationDate'])
    skipped_audit = [(dcid, len(dates), min(dates), max(dates))
                     for dcid, dates in sorted(skipped_stats.items())]
    return kept, skipped_audit


def load_non_wikidata_baseline(
    baseline_csv: Optional[str],) -> Dict[str, Tuple[str, str, float]]:
    """Loads non_wikidata_pop_baseline.csv -> {dcid: (provenance, date, value)}."""
    baseline: Dict[str, Tuple[str, str, float]] = {}
    if not baseline_csv or not os.path.exists(baseline_csv):
        return baseline
    with open(baseline_csv, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            dcid = (row.get('dcid') or '').strip()
            val_str = (row.get('value') or '').strip()
            if not dcid or not val_str:
                continue
            try:
                val = float(val_str)
            except ValueError:
                continue
            baseline[dcid] = (
                (row.get('provenance') or '').strip(),
                (row.get('observation_date') or '').strip(),
                val,
            )
    return baseline


def _normalize_date_for_outlier_filter(obs_date: str) -> str:
    """Normalizes YYYY-MM to YYYY-MM-01 to work around filter_data_outliers.py ISO parsing."""
    if len(obs_date) == 7 and obs_date[4] == '-':
        return f'{obs_date}-01'
    return obs_date


def _run_undata_outlier_filter(
    rows: List[Dict[str, Any]],
    min_value: float = DEFAULT_MIN_VALUE,
    max_value: float = DEFAULT_MAX_VALUE,
    max_yearly_change_ratio: float = DEFAULT_MAX_YEARLY_CHANGE_RATIO,
    keep_recent: bool = True,
) -> Tuple[List[Dict[str, Any]], List[Tuple[str, str, str, str, str, str]]]:
    """Runs tools/statvar_importer/filter_data_outliers.py safely (zero-safe & YYYY-MM safe)."""
    # Sort deterministically so results never depend on input row order.
    sorted_rows = sorted(
        rows,
        key=lambda r:
        (r['observationAbout'], r['observationDate'], int(r['value'])),
    )

    # Guard filter_data_outliers.py against ZeroDivisionError when value == 0,
    # ValueError on YYYY-MM / invalid dates, and ZeroDivisionError when two
    # observations map to the same effective calendar day (e.g., YYYY and
    # YYYY-12-31). Every positive row is checked against [min_value, max_value]
    # and filter_data_outliers.py (colliding effective-day rows are evaluated in
    # separate passes against the place's non-colliding series).
    positive_svobs: Dict[str, Dict[str, Any]] = {}
    zero_rows: List[Dict[str, Any]] = []
    colliding_rows: List[Tuple[Dict[str, Any], str, str]] = []
    anomalies: List[Tuple[str, str, str, str, str, str]] = []

    seen_norm_dates: Dict[str, set] = defaultdict(set)
    for idx, row in enumerate(sorted_rows):
        dcid = row['observationAbout']
        orig_date = row['observationDate']
        val = int(row['value'])
        norm_date = _normalize_date_for_outlier_filter(orig_date)
        eff_day = f'{norm_date}-12-31' if len(norm_date) == 4 else norm_date
        try:
            datetime.fromisoformat(eff_day)
        except ValueError:
            anomalies.append((
                dcid,
                orig_date,
                str(val),
                'invalid_date',
                'dropped',
                'invalid_calendar_date',
            ))
            continue

        if val < min_value or val > max_value:
            anomalies.append((
                dcid,
                orig_date,
                str(val),
                'value_out_of_bounds',
                'dropped',
                f'outside_bounds[{min_value},{max_value}]',
            ))
            continue

        if val == 0:
            zero_rows.append(row)
        elif eff_day in seen_norm_dates[dcid]:
            colliding_rows.append((row, norm_date, eff_day))
        else:
            seen_norm_dates[dcid].add(eff_day)
            positive_svobs[str(idx)] = {
                'observationAbout': dcid,
                'observationDate': norm_date,
                'value': str(val),
                '_eff_day': eff_day,
            }

    config = ConfigMap({
        'filter_data_min_value': min_value,
        'filter_data_max_value': max_value,
        'filter_data_max_yearly_change_ratio': max_yearly_change_ratio,
        'filter_data_keep_recent': keep_recent,
        'data_series_value_properties': ['value'],
        'data_series_date_properties': ['observationDate'],
    })
    counters = Counters()
    primary_input = {
        k: {
            'observationAbout': v['observationAbout'],
            'observationDate': v['observationDate'],
            'value': v['value'],
        } for k, v in positive_svobs.items()
    }
    kept_pos = filter_data_outliers.filter_data_svobs(primary_input,
                                                      config=config,
                                                      counters=counters)

    kept_rows: List[Dict[str, Any]] = []
    kept_context_by_dcid: Dict[str, List[Tuple[str, str,
                                               str]]] = defaultdict(list)
    for idx_str, orig_pvs in positive_svobs.items():
        orig_row = sorted_rows[int(idx_str)]
        if idx_str in kept_pos:
            kept_rows.append(orig_row)
            kept_context_by_dcid[orig_row['observationAbout']].append((
                orig_pvs['_eff_day'],
                orig_pvs['observationDate'],
                orig_pvs['value'],
            ))
        else:
            anomalies.append((
                orig_row['observationAbout'],
                orig_row['observationDate'],
                str(orig_row['value']),
                'time_series_outlier',
                'dropped',
                f'filter_data_outliers(max_yearly_change_ratio={max_yearly_change_ratio})',
            ))

    # Evaluate colliding effective-day rows against the place's non-colliding
    # kept series so no observation ever bypasses filter_data_outliers.py.
    if colliding_rows:
        prev_verbosity = logging.get_verbosity()
        logging.set_verbosity(logging.WARNING)
        try:
            for row, norm_date, eff_day in colliding_rows:
                dcid = row['observationAbout']
                mini_svobs: Dict[str, Dict[str, Any]] = {
                    'target': {
                        'observationAbout': dcid,
                        'observationDate': norm_date,
                        'value': str(row['value']),
                    }
                }
                for c_idx, (c_eff, c_norm, c_val) in enumerate(
                        kept_context_by_dcid.get(dcid, [])):
                    if c_eff == eff_day:
                        continue
                    mini_svobs[f'ctx_{c_idx}'] = {
                        'observationAbout': dcid,
                        'observationDate': c_norm,
                        'value': c_val,
                    }
                kept_mini = filter_data_outliers.filter_data_svobs(
                    mini_svobs, config=config, counters=Counters())
                if 'target' in kept_mini:
                    kept_rows.append(row)
                else:
                    anomalies.append((
                        dcid,
                        row['observationDate'],
                        str(row['value']),
                        'time_series_outlier',
                        'dropped',
                        f'filter_data_outliers(max_yearly_change_ratio={max_yearly_change_ratio})',
                    ))
        finally:
            logging.set_verbosity(prev_verbosity)

    # Keep zero rows (uninhabited places), unless the same place has a >10k
    # positive observation, in which case flag (or drop) as anomalous zero.
    max_pos_by_dcid: Dict[str, int] = defaultdict(int)
    for r in kept_rows:
        d = r['observationAbout']
        v = int(r['value'])
        if v > max_pos_by_dcid[d]:
            max_pos_by_dcid[d] = v

    for zr in zero_rows:
        d = zr['observationAbout']
        if max_pos_by_dcid.get(d, 0) > DEFAULT_ZERO_LARGE_PLACE_THRESHOLD:
            anomalies.append((
                d,
                zr['observationDate'],
                '0',
                'time_series_zero_drop',
                'dropped',
                f'zero_in_series_with_max={max_pos_by_dcid[d]}',
            ))
        else:
            kept_rows.append(zr)

    kept_rows.sort(key=lambda r: (r['observationAbout'], r['observationDate']))
    return kept_rows, anomalies


def _check_parent_child_hierarchy(
    rows: List[Dict[str, Any]],
    parent_map: Dict[str, List[str]],
    tolerance: float = DEFAULT_PARENT_TOLERANCE,
    drop_violations: bool = False,
) -> Tuple[List[Dict[str, Any]], List[Tuple[str, str, str, str, str, str]]]:
    """Checks child_pop <= parent_pop * tolerance for same or nearest year (<=3y)."""
    if not parent_map:
        return rows, []

    by_dcid: Dict[str, List[Tuple[int, str, int]]] = defaultdict(list)
    for r in rows:
        by_dcid[r['observationAbout']].append(
            (_obs_year(r['observationDate']), r['observationDate'],
             int(r['value'])))

    anomalies: List[Tuple[str, str, str, str, str, str]] = []
    kept: List[Dict[str, Any]] = []

    for r in rows:
        dcid = r['observationAbout']
        obs_date = r['observationDate']
        yr = _obs_year(obs_date)
        child_val = int(r['value'])
        violated = False

        for parent_dcid in parent_map.get(dcid, []):
            p_series = by_dcid.get(parent_dcid)
            if not p_series:
                continue
            # Find nearest parent observation within 3 years.
            best_p = min(p_series, key=lambda item: abs(item[0] - yr))
            if abs(best_p[0] - yr) > 3:
                continue
            parent_val = best_p[2]
            if parent_val > 0 and child_val > parent_val * tolerance:
                action = 'dropped' if drop_violations else 'flagged'
                anomalies.append((
                    dcid,
                    obs_date,
                    str(child_val),
                    'parent_child_exceeds',
                    action,
                    f'parent={parent_dcid} parent_date={best_p[1]} parent_val={parent_val}',
                ))
                violated = True
                break

        if not (violated and drop_violations):
            kept.append(r)
    return kept, anomalies


def _check_cross_source_baseline(
    rows: List[Dict[str, Any]],
    baseline: Dict[str, Tuple[str, str, float]],
    high_ratio: float = DEFAULT_CROSS_SOURCE_HIGH_RATIO,
    low_ratio: float = DEFAULT_CROSS_SOURCE_LOW_RATIO,
    zero_threshold: float = DEFAULT_ZERO_LARGE_PLACE_THRESHOLD,
) -> List[Tuple[str, str, str, str, str, str]]:
    """Compares latest Wikidata population per place against non-Wikidata baseline."""
    if not baseline:
        return []
    latest_by_dcid: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        d = r['observationAbout']
        prev = latest_by_dcid.get(d)
        if prev is None or r['observationDate'] > prev['observationDate']:
            latest_by_dcid[d] = r

    anomalies: List[Tuple[str, str, str, str, str, str]] = []
    for dcid, r in sorted(latest_by_dcid.items()):
        if dcid not in baseline:
            continue
        prov, b_date, b_val = baseline[dcid]
        if b_val <= 0:
            continue
        wd_val = float(r['value'])
        if wd_val == 0 and b_val > zero_threshold:
            anomalies.append((
                dcid,
                r['observationDate'],
                '0',
                'cross_source_zero_on_large_place',
                'flagged',
                f'baseline_prov={prov} baseline_date={b_date} baseline_val={b_val:.0f}',
            ))
        elif wd_val > 0:
            ratio = wd_val / b_val
            if ratio > high_ratio:
                anomalies.append((
                    dcid,
                    r['observationDate'],
                    str(r['value']),
                    'cross_source_high_divergence',
                    'flagged',
                    f'ratio={ratio:.2f}x baseline_prov={prov} baseline_date={b_date} baseline_val={b_val:.0f}',
                ))
            elif ratio < low_ratio:
                anomalies.append((
                    dcid,
                    r['observationDate'],
                    str(r['value']),
                    'cross_source_low_divergence',
                    'flagged',
                    f'ratio={ratio:.2f}x baseline_prov={prov} baseline_date={b_date} baseline_val={b_val:.0f}',
                ))
    return anomalies


def write_dynamic_provenance_mcf(
    output_mcf: str,
    source_refresh_date: str,
    earliest_date: str,
    latest_date: str,
) -> None:
    """Writes runtime provenance_dynamic.mcf for dc/base/WikidataPopulation."""
    os.makedirs(os.path.dirname(os.path.abspath(output_mcf)), exist_ok=True)
    node: Dict[str, str] = OrderedDict([
        ('Node', 'dcid:dc/base/WikidataPopulation'),
        ('typeOf', 'dcs:Provenance'),
        ('sourceDataRefreshDate', f'"{source_refresh_date}"'),
    ])
    if earliest_date:
        node['earliestObservationDate'] = f'"{earliest_date}"'
    if latest_date:
        node['latestObservationDate'] = f'"{latest_date}"'
    mcf_file_util.write_mcf_nodes({'dcid:dc/base/WikidataPopulation': node},
                                  output_mcf,
                                  default_pvs=_EMPTY_DEFAULT_PVS)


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


def validate_anomalies(
    raw_population_csv: str,
    output_dir: str,
    reconciled_places_jsonl_gz: Optional[str] = None,
    existing_places_csv: Optional[str] = None,
    baseline_pop_csv: Optional[str] = None,
    dump_metadata_json: Optional[str] = None,
    max_yearly_change_ratio: float = DEFAULT_MAX_YEARLY_CHANGE_RATIO,
    parent_tolerance: float = DEFAULT_PARENT_TOLERANCE,
    drop_parent_child_anomalies: bool = False,
    skip_undefined_places: bool = False,
    gcs_base_path: Optional[str] = None,
    gcs_client=None,
) -> Dict[str, Any]:
    """Runs offline outlier, parent-child, and cross-source checks and writes outputs."""
    os.makedirs(output_dir, exist_ok=True)
    counters = Counters()
    rows: List[Dict[str, Any]] = []
    with open(raw_population_csv, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for r in reader:
            rows.append({
                'observationAbout': r['observationAbout'].strip(),
                'observationDate': r['observationDate'].strip(),
                'value': int(r['value']),
            })
    counters.set_counter('input_rows', len(rows))
    counters.set_counter('total', len(rows))

    with tempfile.TemporaryDirectory(prefix='wd_val_cache_') as cache_dir:
        if gcs_base_path:
            if not reconciled_places_jsonl_gz and not existing_places_csv:
                latest_rec = gcs_cache.find_latest_reconciled_meta(
                    gcs_base_path, client=gcs_client)
                if latest_rec:
                    cand = gcs_cache.join_path(latest_rec['reconcile_dir'],
                                               'reconciled_places.jsonl.gz')
                    if gcs_cache.path_exists(cand, client=gcs_client):
                        reconciled_places_jsonl_gz = cand
                if not reconciled_places_jsonl_gz:
                    cand_ex = gcs_cache.join_path(gcs_base_path, 'baselines',
                                                  'existing_places.csv')
                    if gcs_cache.path_exists(cand_ex, client=gcs_client):
                        existing_places_csv = cand_ex
            if skip_undefined_places and not existing_places_csv:
                cand_ex = gcs_cache.join_path(gcs_base_path, 'baselines',
                                              'existing_places.csv')
                if gcs_cache.path_exists(cand_ex, client=gcs_client):
                    existing_places_csv = cand_ex
            if not baseline_pop_csv:
                cand_base = gcs_cache.join_path(
                    gcs_base_path, 'baselines', 'non_wikidata_pop_baseline.csv')
                if gcs_cache.path_exists(cand_base, client=gcs_client):
                    baseline_pop_csv = cand_base

        if reconciled_places_jsonl_gz:
            reconciled_places_jsonl_gz = gcs_cache.materialize_file(
                reconciled_places_jsonl_gz,
                os.path.join(cache_dir, 'reconciled_places.jsonl.gz'),
                client=gcs_client)
        if existing_places_csv:
            existing_places_csv = gcs_cache.materialize_file(
                existing_places_csv,
                os.path.join(cache_dir, 'existing_places.csv'),
                client=gcs_client)
        if baseline_pop_csv:
            baseline_pop_csv = gcs_cache.materialize_file(
                baseline_pop_csv,
                os.path.join(cache_dir, 'non_wikidata_pop_baseline.csv'),
                client=gcs_client)

        anomalies: List[Tuple[str, str, str, str, str, str]] = []
        kept, ts_anomalies = _run_undata_outlier_filter(
            rows,
            max_yearly_change_ratio=max_yearly_change_ratio,
        )
        anomalies.extend(ts_anomalies)
        counters.set_counter('anomalies_time_series', len(ts_anomalies))

        parent_map = load_parent_map(
            reconciled_places_jsonl_gz=reconciled_places_jsonl_gz,
            existing_places_csv=existing_places_csv,
        )
        kept, pc_anomalies = _check_parent_child_hierarchy(
            kept,
            parent_map,
            tolerance=parent_tolerance,
            drop_violations=drop_parent_child_anomalies,
        )
        anomalies.extend(pc_anomalies)
        counters.set_counter('anomalies_parent_child', len(pc_anomalies))

        baseline = load_non_wikidata_baseline(baseline_pop_csv)
        cs_anomalies = _check_cross_source_baseline(kept, baseline)
        anomalies.extend(cs_anomalies)
        counters.set_counter('anomalies_cross_source', len(cs_anomalies))

        skipped_places_csv: Optional[str] = None
        skipped_rows_count = 0
        skipped_places_count = 0
        if skip_undefined_places:
            if not existing_places_csv or not os.path.exists(
                    existing_places_csv):
                raise FileNotFoundError(
                    'skip_undefined_places=True requires existing_places.csv '
                    '(pass --existing_places_csv or stage baselines/existing_places.csv under --gcs_base_path).'
                )
            existing_dcids = load_existing_place_dcids(existing_places_csv)
            pre_count = len(kept)
            kept, skipped_audit = filter_undefined_places(kept, existing_dcids)
            skipped_rows_count = pre_count - len(kept)
            skipped_places_count = len(skipped_audit)
            skipped_places_csv = os.path.join(output_dir,
                                              'skipped_undefined_places.csv')
            with open(skipped_places_csv, 'w', encoding='utf-8',
                      newline='') as f:
                writer = csv.writer(f)
                writer.writerow([
                    'dcid', 'observation_count', 'earliest_date', 'latest_date'
                ])
                writer.writerows(skipped_audit)
            logging.info(
                'skip_undefined_places: dropped %d rows across %d undefined places -> %s',
                skipped_rows_count, skipped_places_count, skipped_places_csv)

    anomalies.sort()
    counters.add_counter('processed', len(rows))
    counters.set_counter('output_rows', len(kept))
    counters.set_counter('anomalies_total', len(anomalies))
    counters.set_counter('skipped_undefined_places_rows', skipped_rows_count)
    counters.set_counter('skipped_undefined_places_count', skipped_places_count)

    anomalies_csv = os.path.join(output_dir, 'anomalies_audit.csv')
    with open(anomalies_csv, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([
            'dcid', 'observationDate', 'value', 'check_type', 'action', 'detail'
        ])
        writer.writerows(anomalies)

    counters_csv = os.path.join(output_dir, 'validation_counters.csv')
    gcs_cache.export_counters_csv(counters, counters_csv)

    final_csv_dir = os.path.join(output_dir, 'output')
    os.makedirs(final_csv_dir, exist_ok=True)
    final_csv = os.path.join(final_csv_dir, 'wikidata_population.csv')
    with open(final_csv, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['observationAbout', 'observationDate', 'value'])
        for r in kept:
            writer.writerow(
                [r['observationAbout'], r['observationDate'], r['value']])

    dates = [r['observationDate'] for r in kept]
    earliest_date = min(dates) if dates else ''
    latest_date = max(dates) if dates else ''
    refresh_date = _resolve_refresh_date(dump_metadata_json,
                                         gcs_base_path=gcs_base_path,
                                         gcs_client=gcs_client)
    prov_mcf = os.path.join(final_csv_dir, 'provenance_dynamic.mcf')
    write_dynamic_provenance_mcf(prov_mcf, refresh_date, earliest_date,
                                 latest_date)

    logging.info(
        'validate_anomalies complete: input=%d kept=%d anomalies=%d -> %s',
        len(rows), len(kept), len(anomalies), final_csv)
    return {
        'output_csv': final_csv,
        'provenance_dynamic_mcf': prov_mcf,
        'anomalies_audit_csv': anomalies_csv,
        'skipped_undefined_places_csv': skipped_places_csv,
        'counters_csv': counters_csv,
        'input_rows': len(rows),
        'output_rows': len(kept),
        'anomalies_count': len(anomalies),
        'skipped_undefined_places_rows': skipped_rows_count,
        'skipped_undefined_places_count': skipped_places_count,
        'earliest_date': earliest_date,
        'latest_date': latest_date,
    }


def _define_flags():
    flags.DEFINE_string('raw_population_csv', 'pop_work/raw_population.csv',
                        'Input raw_population.csv from process_population.py.')
    flags.DEFINE_string('output_dir', '.',
                        'Directory where anomalies_audit.csv and output/ go.')
    flags.DEFINE_string(
        'reconciled_places_jsonl_gz', '',
        'Optional Stage 2A reconciled_places.jsonl.gz for parent-child check.')
    flags.DEFINE_string(
        'existing_places_csv', '',
        'Optional fallback existing_places.csv for parent-child check.')
    flags.DEFINE_string('baseline_pop_csv', '',
                        'Optional non_wikidata_pop_baseline.csv.')
    flags.DEFINE_string('dump_metadata_json', '',
                        'Optional Stage 0 metadata.json for refresh date.')
    flags.DEFINE_float('max_yearly_change_ratio',
                       DEFAULT_MAX_YEARLY_CHANGE_RATIO,
                       'Max yearly change ratio for filter_data_outliers.py.')
    flags.DEFINE_float(
        'parent_tolerance', DEFAULT_PARENT_TOLERANCE,
        'Allowed child/parent population ratio before flagging.')
    flags.DEFINE_bool('drop_parent_child_anomalies', False,
                      'If True, drop parent-child violations instead of flag.')
    flags.DEFINE_bool(
        'skip_undefined_places', False,
        'If True, post-process final output to drop places not present in existing_places.csv.'
    )
    flags.DEFINE_string(
        'gcs_base_path', '',
        'Optional GCS/local base path for resolving Stage 1 / Stage 2A inputs.')


def main(_):
    FLAGS = flags.FLAGS
    gcs_base = (os.environ.get('WIKIDATA_GCS_BASE_PATH') or
                FLAGS.gcs_base_path or None)
    validate_anomalies(
        raw_population_csv=FLAGS.raw_population_csv,
        output_dir=FLAGS.output_dir,
        reconciled_places_jsonl_gz=FLAGS.reconciled_places_jsonl_gz or None,
        existing_places_csv=FLAGS.existing_places_csv or None,
        baseline_pop_csv=FLAGS.baseline_pop_csv or None,
        dump_metadata_json=FLAGS.dump_metadata_json or None,
        max_yearly_change_ratio=FLAGS.max_yearly_change_ratio,
        parent_tolerance=FLAGS.parent_tolerance,
        drop_parent_child_anomalies=FLAGS.drop_parent_child_anomalies,
        skip_undefined_places=FLAGS.skip_undefined_places,
        gcs_base_path=gcs_base,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
