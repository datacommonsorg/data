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
"""Stage 1b: Fetch transitive Wikidata redirects via wbgetentities for missing DC QIDs."""

import csv
import os
import sys
import time
from typing import Dict, List, Optional, Set, Tuple

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

from counters import Counters

from scripts.wikidata.common import gcs_cache

WIKIDATA_API_URL = 'https://www.wikidata.org/w/api.php'
USER_AGENT = ('DataCommonsWikidataRedirectFetcher/1.0 '
              '(https://datacommons.org; support@datacommons.org)')
MAX_BATCH_SIZE = 50


def compute_missing_qids(existing_places_csv: str,
                         seen_qids_path: str) -> List[str]:
    """Returns sorted existing DC QIDs not present in Stage 1 seen_qids.txt."""
    seen: Set[str] = set()
    with open(seen_qids_path, 'r', encoding='utf-8') as f:
        for line in f:
            q = line.strip()
            if q:
                seen.add(q)
    missing: Set[str] = set()
    with open(existing_places_csv, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            q = (row.get('qid') or '').strip()
            if q and q not in seen:
                missing.add(q)
    return sorted(missing)


def fetch_redirects_batch(
    session: requests.Session,
    qids: List[str],
    api_url: str = WIKIDATA_API_URL,
    max_retries: int = 5,
) -> List[Tuple[str, str, str]]:
    """Queries wbgetentities?redirects=yes for up to 50 QIDs -> [(q_old, q_new, status)]."""
    params = {
        'action': 'wbgetentities',
        'ids': '|'.join(qids),
        'redirects': 'yes',
        'props': 'info',
        'format': 'json',
    }
    headers = {'User-Agent': USER_AGENT}
    data: Optional[Dict] = None
    for attempt in range(max_retries):
        try:
            resp = session.get(api_url,
                               params=params,
                               headers=headers,
                               timeout=30)
            if resp.status_code in (429, 500, 502, 503, 504):
                retry_after = gcs_cache.parse_retry_after(
                    resp.headers.get('Retry-After'))
                sleep_s = max(retry_after, min(60, 2**(attempt + 1)))
                logging.warning('HTTP %d from wbgetentities; sleeping %ds.',
                                resp.status_code, sleep_s)
                time.sleep(sleep_s)
                continue
            resp.raise_for_status()
            data = resp.json()
            break
        except requests.RequestException as exc:
            if attempt + 1 >= max_retries:
                raise RuntimeError(
                    f'wbgetentities failed after {max_retries} retries: {exc}'
                ) from exc
            time.sleep(min(60, 2**(attempt + 1)))

    if data is None:
        raise RuntimeError('wbgetentities returned no data after retries.')

    entities = data.get('entities', {})
    # Map any redirected source QID to its resolved target QID.
    redirect_map: Dict[str, str] = {}
    for target_qid, ent in entities.items():
        redirects_info = ent.get('redirects')
        if isinstance(redirects_info, dict):
            src = redirects_info.get('from')
            dst = redirects_info.get('to', target_qid)
            if src:
                redirect_map[src] = dst

    rows: List[Tuple[str, str, str]] = []
    for q in qids:
        if q in redirect_map:
            rows.append((q, redirect_map[q], 'redirected'))
        elif q in entities and 'missing' in entities[q]:
            rows.append((q, '', 'missing'))
        elif q in entities:
            rows.append((q, q, 'active'))
        else:
            rows.append((q, '', 'missing'))
    return rows


def run_fetch_redirects(
    existing_places_csv: str,
    seen_qids_path: str,
    output_csv: str,
    sleep_sec: float = 0.5,
    force_refresh: bool = False,
    gcs_base_path: Optional[str] = None,
    session: Optional[requests.Session] = None,
    gcs_client=None,
) -> Dict[str, int]:
    """Fetches redirects for all missing DC QIDs and writes redirects.csv atomically."""
    if not force_refresh and os.path.exists(output_csv):
        logging.info('Stage 1b cache hit: %s already exists.', output_csv)
        return {'skipped': 1}

    if (not seen_qids_path or
            not os.path.exists(seen_qids_path)) and gcs_base_path:
        latest_snap = gcs_cache.find_latest_committed_snapshot(
            gcs_base_path, client=gcs_client)
        if latest_snap and latest_snap.get('snapshot_dir'):
            remote_seen = gcs_cache.join_path(latest_snap['snapshot_dir'],
                                              'seen_qids.txt')
            if gcs_cache.path_exists(remote_seen, client=gcs_client):
                target_seen = seen_qids_path or os.path.join(
                    os.path.dirname(os.path.abspath(output_csv)),
                    'seen_qids.txt')
                os.makedirs(os.path.dirname(os.path.abspath(target_seen)),
                            exist_ok=True)
                gcs_cache.copy_file(remote_seen, target_seen, client=gcs_client)
                seen_qids_path = target_seen
                logging.info('Resolved seen_qids.txt from %s to %s.',
                             remote_seen, target_seen)

    missing = compute_missing_qids(existing_places_csv, seen_qids_path)
    logging.info('Found %d existing DC QIDs missing from JSON dump.',
                 len(missing))
    owns_session = session is None
    sess = session or requests.Session()
    os.makedirs(os.path.dirname(os.path.abspath(output_csv)), exist_ok=True)
    tmp_csv = f'{output_csv}.tmp'

    counts = {'redirected': 0, 'missing': 0, 'active': 0}
    already_done: Set[str] = set()
    resuming = not force_refresh and os.path.exists(tmp_csv)
    if resuming:
        with open(tmp_csv, 'r', encoding='utf-8') as prev_f:
            for row in csv.DictReader(prev_f):
                q_old = (row.get('q_old') or '').strip()
                status = (row.get('status') or '').strip()
                if q_old:
                    already_done.add(q_old)
                    if status in counts:
                        counts[status] += 1
        logging.info(
            'Stage 1b resuming from %s: %d QIDs already fetched.',
            tmp_csv,
            len(already_done),
        )

    remaining = [q for q in missing if q not in already_done]
    counters = Counters()
    counters.set_counter('total', len(missing))
    if already_done:
        counters.add_counter('processed', len(already_done))
    total_batches = (len(remaining) + MAX_BATCH_SIZE - 1) // MAX_BATCH_SIZE
    t0 = time.time()
    try:
        mode = 'a' if resuming and already_done else 'w'
        with open(tmp_csv, mode, encoding='utf-8', newline='') as f:
            writer = csv.writer(f)
            if mode == 'w':
                writer.writerow(['q_old', 'q_new', 'status'])
            for b_idx, i in enumerate(range(0, len(remaining), MAX_BATCH_SIZE),
                                      start=1):
                batch = remaining[i:i + MAX_BATCH_SIZE]
                rows = fetch_redirects_batch(sess, batch)
                for q_old, q_new, status in rows:
                    writer.writerow([q_old, q_new, status])
                    counts[status] = counts.get(status, 0) + 1
                counters.add_counter('processed', len(batch))
                f.flush()
                if b_idx == total_batches or b_idx % 50 == 0:
                    elapsed = max(0.001, time.time() - t0)
                    done_now = min(i + len(batch), len(remaining))
                    rate = done_now / elapsed
                    eta_min = ((len(remaining) - done_now) /
                               rate) / 60.0 if rate else 0.0
                    logging.info(
                        'Stage 1b progress: batch %d/%d (%d/%d remaining QIDs), '
                        'counts=%s, %.1f qids/s, ETA %.1f min',
                        b_idx,
                        total_batches,
                        done_now,
                        len(remaining),
                        counts,
                        rate,
                        eta_min,
                    )
                if sleep_sec > 0 and i + MAX_BATCH_SIZE < len(remaining):
                    time.sleep(sleep_sec)
        os.replace(tmp_csv, output_csv)
    finally:
        if owns_session:
            sess.close()

    for status_key, status_val in counts.items():
        counters.set_counter(f'redirects_{status_key}', status_val)
    counters_csv = os.path.join(
        os.path.dirname(os.path.abspath(output_csv)),
        'redirects_counters.csv',
    )
    gcs_cache.export_counters_csv(counters, counters_csv)

    if gcs_base_path:
        latest_snap = gcs_cache.find_latest_committed_snapshot(
            gcs_base_path, client=gcs_client)
        if latest_snap and latest_snap.get('snapshot_dir'):
            for local_p, dst_name in (
                (output_csv, 'redirects.csv'),
                (counters_csv, 'redirects_counters.csv'),
            ):
                dst_uri = gcs_cache.join_path(latest_snap['snapshot_dir'],
                                              dst_name)
                if gcs_cache.is_gcs_path(dst_uri) or os.path.abspath(
                        local_p) != os.path.abspath(dst_uri):
                    gcs_cache.copy_file(local_p, dst_uri, client=gcs_client)

    logging.info('Wrote %s: %s', output_csv, counts)
    return counts


def _define_flags():
    flags.DEFINE_string('existing_places_csv', '',
                        'Path to existing_places.csv.')
    flags.DEFINE_string('seen_qids_path', '',
                        'Path to seen_qids.txt from Stage 1.')
    flags.DEFINE_string('output_csv', 'redirects.csv',
                        'Output path for redirects.csv.')
    flags.DEFINE_float(
        'sleep_sec', 0.5,
        'Polite pause in seconds between wbgetentities batches.')
    flags.DEFINE_bool('force_refresh', False,
                      'Overwrite existing redirects.csv if present.')
    flags.DEFINE_string(
        'gcs_base_path', '',
        'Optional GCS base path to upload redirects.csv alongside latest snapshot.'
    )


def main(_):
    FLAGS = flags.FLAGS
    run_fetch_redirects(
        existing_places_csv=FLAGS.existing_places_csv,
        seen_qids_path=FLAGS.seen_qids_path,
        output_csv=FLAGS.output_csv,
        sleep_sec=FLAGS.sleep_sec,
        force_refresh=FLAGS.force_refresh,
        gcs_base_path=gcs_cache.resolve_gcs_base_path(FLAGS.gcs_base_path),
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
