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
"""Stage 1: Stream-filter Wikidata JSON dump into a lossless place+stats snapshot."""

from array import array
from bisect import bisect_left
import bz2
from collections import Counter
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import as_completed
import csv
from datetime import datetime
from datetime import timezone
import glob
import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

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

SPARQL_ENDPOINT = 'https://query-next.wikidata.org/sparql'
USER_AGENT = ('DataCommonsWikidataExtractor/1.0 '
              '(https://datacommons.org; support@datacommons.org)')
_DEFAULT_BATCH_LINES = 512

# Per-process worker globals initialized once by _init_extract_worker.
_WORKER_STATE: Dict[str, Any] = {}


class CompactQidSet:
    """Memory-efficient sorted uint32 QID lookup (~11.7 MB for 2.92M QIDs)."""

    def __init__(self, qids: Iterable[str]):
        ints = sorted({
            v for q in qids if (v := wikidata_json.parse_qid_int(q)) is not None
        })
        self._arr = array('I', ints)

    def __len__(self) -> int:
        return len(self._arr)

    def contains_int(self, qid_int: int) -> bool:
        idx = bisect_left(self._arr, qid_int)
        return idx < len(self._arr) and self._arr[idx] == qid_int

    def __contains__(self, qid: str) -> bool:
        val = wikidata_json.parse_qid_int(qid)
        return val is not None and self.contains_int(val)


def load_existing_dc_qids(existing_places_csv: str) -> CompactQidSet:
    """Loads all QIDs from existing_places.csv into a compact sorted uint32 array."""
    qids: List[str] = []
    with open(existing_places_csv, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            qid = (row.get('qid') or '').strip()
            if qid:
                qids.append(qid)
    return CompactQidSet(qids)


def fetch_p279_closure(
    base_types: Dict[str, str],
    endpoint: str = SPARQL_ENDPOINT,
    max_retries: int = 5,
) -> Dict[str, List[str]]:
    """Queries query-next.wikidata.org for P279* subclass closure -> {sub_qid: [base_qids]}."""
    values = ' '.join(f'wd:{q}' for q in sorted(base_types))
    query = f"""
    SELECT DISTINCT ?sub ?base WHERE {{
      VALUES ?base {{ {values} }}
      ?sub wdt:P279* ?base .
    }}
    """
    data = gcs_cache.query_sparql_json(
        query=query,
        endpoint=endpoint,
        user_agent=USER_AGENT,
        timeout=90,
        max_retries=max_retries,
    )
    sub_to_bases: Dict[str, Set[str]] = defaultdict(set)
    for row in data.get('results', {}).get('bindings', []):
        sub = row['sub']['value'].rsplit('/', 1)[-1]
        base = row['base']['value'].rsplit('/', 1)[-1]
        sub_to_bases[sub].add(base)
    return {k: sorted(v) for k, v in sorted(sub_to_bases.items())}


def _iter_entity_lines(
    dump_path: str,
    gcs_client=None,
    allow_truncated_bz2: bool = False,
) -> Iterable[str]:
    """Streams raw JSON entity lines from local or GCS .bz2 / .gz / .jsonl files."""
    if gcs_cache.is_gcs_path(dump_path):
        from google.cloud import storage  # pylint: disable=import-outside-toplevel
        client = gcs_client or storage.Client()
        bucket_name, blob_name = gcs_cache.parse_gcs_uri(dump_path)
        blob = client.bucket(bucket_name).blob(blob_name)
        raw_stream = blob.open('rb')
    else:
        raw_stream = open(dump_path, 'rb')

    try:
        if dump_path.endswith('.bz2'):
            decompressor = shutil.which('lbzip2') or shutil.which('pbzip2')
            if decompressor and not allow_truncated_bz2:
                is_gcs = gcs_cache.is_gcs_path(dump_path)
                feeder_error: List[BaseException] = []
                feeder_thread: Optional[threading.Thread] = None
                if is_gcs:
                    proc = subprocess.Popen([decompressor, '-dc'],
                                            stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE,
                                            text=False)

                    def _feed_gcs_to_stdin() -> None:
                        assert proc.stdin is not None
                        try:
                            while True:
                                chunk = raw_stream.read(4 * 1024 * 1024)
                                if not chunk:
                                    break
                                proc.stdin.write(chunk)
                        except BrokenPipeError:
                            pass
                        except BaseException as exc:  # pylint: disable=broad-except
                            feeder_error.append(exc)
                        finally:
                            try:
                                proc.stdin.close()
                            except OSError:
                                pass

                    feeder_thread = threading.Thread(target=_feed_gcs_to_stdin,
                                                     daemon=True)
                    feeder_thread.start()
                else:
                    raw_stream.close()
                    proc = subprocess.Popen([decompressor, '-dc', dump_path],
                                            stdout=subprocess.PIPE,
                                            text=False)
                finished_normally = False
                try:
                    assert proc.stdout is not None
                    for line_bytes in proc.stdout:
                        yield (line_bytes.decode('utf-8') if isinstance(
                            line_bytes, bytes) else line_bytes)
                    finished_normally = True
                finally:
                    if proc.stdout is not None and not proc.stdout.closed:
                        proc.stdout.close()
                    if not finished_normally and proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                    else:
                        proc.wait()
                    if feeder_thread is not None:
                        feeder_thread.join(timeout=10)
                if feeder_error:
                    raise RuntimeError(
                        f'Failed streaming {dump_path} into {decompressor}: '
                        f'{feeder_error[0]}') from feeder_error[0]
                if finished_normally and proc.returncode != 0:
                    raise RuntimeError(
                        f'{decompressor} exited with status {proc.returncode} '
                        f'while decompressing {dump_path}')
                return
            if allow_truncated_bz2:
                dec = bz2.BZ2Decompressor()
                buf = b''
                last_stream_eof = False
                while True:
                    chunk = raw_stream.read(1024 * 1024)
                    if not chunk:
                        break
                    data = chunk
                    while data:
                        last_stream_eof = False
                        try:
                            out = dec.decompress(data)
                        except EOFError:
                            data = b''
                            break
                        if out:
                            buf += out
                            lines = buf.split(b'\n')
                            buf = lines.pop()
                            for ln in lines:
                                yield ln.decode('utf-8', errors='replace')
                        if dec.eof:
                            last_stream_eof = True
                            unused = dec.unused_data
                            dec = bz2.BZ2Decompressor()
                            data = unused
                        else:
                            data = b''
                if last_stream_eof and buf:
                    yield buf.decode('utf-8', errors='replace')
                return
            with bz2.BZ2File(raw_stream, 'rb') as bz:
                for line_bytes in bz:
                    yield line_bytes.decode('utf-8')
        elif dump_path.endswith('.gz'):
            with gzip.GzipFile(fileobj=raw_stream, mode='rb') as gz:
                for line_bytes in gz:
                    yield line_bytes.decode('utf-8')
        else:
            with io.TextIOWrapper(raw_stream, encoding='utf-8') as txt:
                for line in txt:
                    yield line
    finally:
        if not raw_stream.closed:
            raw_stream.close()


def _has_active_dissolved_claim(
    claims: Dict[str, Any],
    dissolved_prop: str,
) -> bool:
    """Returns True if entity has a non-deprecated, non-novalue dissolved claim."""
    for stmt in claims.get(dissolved_prop, []):
        if stmt.get('rank') == 'deprecated':
            continue
        snaktype = stmt.get('mainsnak', {}).get('snaktype', 'value')
        if snaktype == 'novalue':
            continue
        return True
    return False


def _extract_first_item_qids(claims: Dict[str, Any], prop_id: str) -> List[str]:
    qids = []
    for stmt in claims.get(prop_id, []):
        if stmt.get('rank') == 'deprecated':
            continue
        ms = stmt.get('mainsnak', {})
        if ms.get('snaktype') == 'value':
            qid = ms.get('datavalue', {}).get('value', {}).get('id')
            if qid:
                qids.append(qid)
    return qids


def project_entity(
    entity: Dict[str, Any],
    allowed_props: Set[str],
    is_existing_dc: bool,
    matched_base_types: List[str],
) -> Dict[str, Any]:
    """Projects an entity to a lossless compact record covering all allowed_props."""
    claims = entity.get('claims', {})
    projected_claims: Dict[str, List[Dict[str, Any]]] = {}
    for pid in sorted(allowed_props):
        if pid in claims:
            projected_claims[pid] = wikidata_json.extract_claim_statements(
                claims, pid, include_qualifiers=True)
    record = {
        'qid': entity['id'],
        'is_existing_dc': is_existing_dc,
        'matched_base_types': matched_base_types,
        'claims': projected_claims,
    }
    record.update(wikidata_json.extract_labels_and_aliases(entity))
    return record


class StratifiedAuditTracker:
    """Tracks Option B missing P31 types and 4-signal stratified property audits."""

    def __init__(
        self,
        allowed_props: Set[str],
        rejected_props: Set[str],
        allowed_subtypes: Set[str],
        excluded_types: Set[str],
    ):
        self.allowed_props = allowed_props
        self.rejected_props = rejected_props
        self.allowed_subtypes = allowed_subtypes
        self.excluded_types = excluded_types

        self.missing_p31_counts: Counter = Counter()
        self.prop_global_counts: Counter = Counter()
        self.prop_datatypes: Dict[str, str] = {}
        self.prop_country_counts: Dict[str, Counter] = defaultdict(Counter)
        self.prop_parent_counts: Dict[str, Counter] = defaultdict(Counter)
        self.prop_type_counts: Dict[str, Counter] = defaultdict(Counter)
        self.total_by_country: Counter = Counter()
        self.total_by_parent: Counter = Counter()
        self.total_by_type: Counter = Counter()

    def record_matched_entity(
        self,
        entity: Dict[str, Any],
        p31_qids: List[str],
        matched_base_types: List[str],
    ) -> None:
        claims = entity.get('claims', {})
        for t in p31_qids:
            if t not in self.allowed_subtypes and t not in self.excluded_types:
                self.missing_p31_counts[t] += 1

        countries = _extract_first_item_qids(claims, 'P17')
        parents = _extract_first_item_qids(claims, 'P131')
        for c in countries:
            self.total_by_country[c] += 1
        for p in parents:
            self.total_by_parent[p] += 1
        for bt in matched_base_types:
            self.total_by_type[bt] += 1

        for pid, stmts in claims.items():
            if pid in self.allowed_props or pid in self.rejected_props:
                continue
            self.prop_global_counts[pid] += 1
            if pid not in self.prop_datatypes and stmts:
                self.prop_datatypes[pid] = stmts[0].get('mainsnak',
                                                        {}).get('datatype', '')
            for c in countries:
                self.prop_country_counts[pid][c] += 1
            for p in parents:
                self.prop_parent_counts[pid][p] += 1
            for bt in matched_base_types:
                self.prop_type_counts[pid][bt] += 1

    def export_state(self) -> Dict[str, Any]:
        """Exports picklable counters for parallel worker aggregation."""
        return {
            'missing_p31_counts': dict(self.missing_p31_counts),
            'prop_global_counts': dict(self.prop_global_counts),
            'prop_datatypes': dict(self.prop_datatypes),
            'prop_country_counts': {
                k: dict(v) for k, v in self.prop_country_counts.items()
            },
            'prop_parent_counts': {
                k: dict(v) for k, v in self.prop_parent_counts.items()
            },
            'prop_type_counts': {
                k: dict(v) for k, v in self.prop_type_counts.items()
            },
            'total_by_country': dict(self.total_by_country),
            'total_by_parent': dict(self.total_by_parent),
            'total_by_type': dict(self.total_by_type),
        }

    def merge_state(self, state: Dict[str, Any]) -> None:
        """Merges exported worker counter state into this tracker."""
        self.missing_p31_counts.update(state['missing_p31_counts'])
        self.prop_global_counts.update(state['prop_global_counts'])
        for pid, dt in state['prop_datatypes'].items():
            self.prop_datatypes.setdefault(pid, dt)
        for pid, counts in state['prop_country_counts'].items():
            self.prop_country_counts[pid].update(counts)
        for pid, counts in state['prop_parent_counts'].items():
            self.prop_parent_counts[pid].update(counts)
        for pid, counts in state['prop_type_counts'].items():
            self.prop_type_counts[pid].update(counts)
        self.total_by_country.update(state['total_by_country'])
        self.total_by_parent.update(state['total_by_parent'])
        self.total_by_type.update(state['total_by_type'])

    def write_missing_types_csv(self,
                                output_path: str,
                                min_count: int = 1) -> int:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)),
                    exist_ok=True)
        written = 0
        with open(output_path, 'w', encoding='utf-8', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['p31_qid', 'entity_count'])
            for qid, cnt in self.missing_p31_counts.most_common():
                if cnt < min_count:
                    continue
                writer.writerow([qid, cnt])
                written += 1
        return written

    def write_property_audit_csv(
        self,
        output_path: str,
        min_global: int = 500,
        min_country_cov: float = 0.15,
        min_country_cnt: int = 20,
        min_parent_cov: float = 0.25,
        min_parent_cnt: int = 20,
        min_type_cov: float = 0.25,
        min_type_cnt: int = 20,
    ) -> int:
        """Writes 4-signal stratified property_audit.csv catching regional/country IDs."""
        os.makedirs(os.path.dirname(os.path.abspath(output_path)),
                    exist_ok=True)
        rows = []
        for pid, g_cnt in self.prop_global_counts.items():
            top_c, max_c_cov, top_c_cnt = '', 0.0, 0
            for c, cnt in self.prop_country_counts.get(pid, {}).items():
                denom = self.total_by_country.get(c, 0)
                if denom > 0:
                    cov = cnt / denom
                    if cov > max_c_cov:
                        top_c, max_c_cov, top_c_cnt = c, cov, cnt

            top_p, max_p_cov, top_p_cnt = '', 0.0, 0
            for p, cnt in self.prop_parent_counts.get(pid, {}).items():
                denom = self.total_by_parent.get(p, 0)
                if denom > 0:
                    cov = cnt / denom
                    if cov > max_p_cov:
                        top_p, max_p_cov, top_p_cnt = p, cov, cnt

            top_t, max_t_cov, top_t_cnt = '', 0.0, 0
            for t, cnt in self.prop_type_counts.get(pid, {}).items():
                denom = self.total_by_type.get(t, 0)
                if denom > 0:
                    cov = cnt / denom
                    if cov > max_t_cov:
                        top_t, max_t_cov, top_t_cnt = t, cov, cnt

            triggers = []
            if g_cnt >= min_global:
                triggers.append('global')
            if max_c_cov >= min_country_cov and top_c_cnt >= min_country_cnt:
                triggers.append('country')
            if max_p_cov >= min_parent_cov and top_p_cnt >= min_parent_cnt:
                triggers.append('parent')
            if max_t_cov >= min_type_cov and top_t_cnt >= min_type_cnt:
                triggers.append('base_type')

            if not triggers:
                continue
            rows.append((
                pid,
                self.prop_datatypes.get(pid, ''),
                g_cnt,
                top_c,
                round(max_c_cov, 4),
                top_c_cnt,
                top_p,
                round(max_p_cov, 4),
                top_p_cnt,
                top_t,
                round(max_t_cov, 4),
                top_t_cnt,
                '|'.join(triggers),
            ))

        rows.sort(key=lambda r: (-r[2], -r[4], r[0]))
        with open(output_path, 'w', encoding='utf-8', newline='') as f:
            writer = csv.writer(f)
            writer.writerow([
                'property_id', 'datatype', 'global_count', 'top_country',
                'max_country_coverage', 'top_country_count', 'top_parent',
                'max_parent_coverage', 'top_parent_count', 'top_base_type',
                'max_type_coverage', 'top_type_count', 'trigger_reasons'
            ])
            writer.writerows(rows)
        return len(rows)


def _init_extract_worker(
    existing_places_csv: str,
    sub_to_bases: Dict[str, List[str]],
    base_types: Set[str],
    allowed_props: Set[str],
    rejected_props: Set[str],
    allowed_subtypes: Set[str],
    excluded_types: Set[str],
    dissolved_prop: str,
    num_shards: int,
) -> None:
    """Initializes read-only lookup structures once per worker process."""
    _WORKER_STATE.clear()
    _WORKER_STATE.update({
        'existing_qids': load_existing_dc_qids(existing_places_csv),
        'sub_to_bases': sub_to_bases,
        'base_types': base_types,
        'allowed_props': allowed_props,
        'rejected_props': rejected_props,
        'allowed_subtypes': allowed_subtypes,
        'excluded_types': excluded_types,
        'dissolved_prop': dissolved_prop,
        'num_shards': num_shards,
    })


def _process_lines_core(
    lines: Iterable[str],
    existing_qids: CompactQidSet,
    sub_to_bases: Dict[str, List[str]],
    base_types: Set[str],
    allowed_props: Set[str],
    rejected_props: Set[str],
    allowed_subtypes: Set[str],
    excluded_types: Set[str],
    dissolved_prop: str,
    num_shards: int,
    start_line: int = 1,
) -> Tuple[int, int, int, List[Tuple[int, str, str]], Dict[str, Any]]:
    """Filters and projects an iterable of raw entity JSON lines."""
    audit = StratifiedAuditTracker(allowed_props, rejected_props,
                                   allowed_subtypes, excluded_types)
    scanned = 0
    matched_existing = 0
    matched_new = 0
    emitted: List[Tuple[int, str, str]] = []

    for line_num, raw_line in enumerate(lines, start=start_line):
        line = raw_line.strip()
        if not line or line in ('[', ']'):
            continue
        if line.endswith(','):
            line = line[:-1]
        try:
            entity = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f'Malformed JSON entity at line {line_num}: {exc}') from exc
        if entity.get('type') != 'item':
            continue
        qid = entity.get('id', '')
        qid_int = wikidata_json.parse_qid_int(qid)
        if qid_int is None:
            continue
        scanned += 1

        is_existing = existing_qids.contains_int(qid_int)
        p31_qids = wikidata_json.extract_p31_qids(entity)
        matched_bases = sorted({
            b for t in p31_qids
            for b in sub_to_bases.get(t, [t] if t in base_types else [])
        })

        keep = False
        if is_existing:
            keep = True
            matched_existing += 1
        elif matched_bases:
            has_excluded = any(t in excluded_types for t in p31_qids)
            is_dissolved = _has_active_dissolved_claim(entity.get('claims', {}),
                                                       dissolved_prop)
            if not has_excluded and not is_dissolved:
                keep = True
                matched_new += 1

        if not keep:
            continue

        record = project_entity(entity, allowed_props, is_existing,
                                matched_bases)
        shard_idx = qid_int % num_shards
        emitted.append((shard_idx, qid, json.dumps(record,
                                                   separators=(',', ':'))))
        audit.record_matched_entity(entity, p31_qids, matched_bases)

    return scanned, matched_existing, matched_new, emitted, audit.export_state()


def _worker_process_batch(
    batch_args: Tuple[int, List[str]],
) -> Tuple[int, int, int, List[Tuple[int, str, str]], Dict[str, Any]]:
    start_line, lines = batch_args
    st = _WORKER_STATE
    return _process_lines_core(
        lines=lines,
        existing_qids=st['existing_qids'],
        sub_to_bases=st['sub_to_bases'],
        base_types=st['base_types'],
        allowed_props=st['allowed_props'],
        rejected_props=st['rejected_props'],
        allowed_subtypes=st['allowed_subtypes'],
        excluded_types=st['excluded_types'],
        dissolved_prop=st['dissolved_prop'],
        num_shards=st['num_shards'],
        start_line=start_line,
    )


def _worker_process_part_file(
    args: Tuple[str, bool],
) -> Tuple[int, int, int, List[Tuple[int, str, str]], Dict[str, Any]]:
    part_path, allow_truncated_bz2 = args
    st = _WORKER_STATE
    return _process_lines_core(
        lines=_iter_entity_lines(part_path,
                                 allow_truncated_bz2=allow_truncated_bz2),
        existing_qids=st['existing_qids'],
        sub_to_bases=st['sub_to_bases'],
        base_types=st['base_types'],
        allowed_props=st['allowed_props'],
        rejected_props=st['rejected_props'],
        allowed_subtypes=st['allowed_subtypes'],
        excluded_types=st['excluded_types'],
        dissolved_prop=st['dissolved_prop'],
        num_shards=st['num_shards'],
    )


def _resolve_input_files(dump_path: str) -> List[str]:
    """Resolves a single file or directory of part files into a sorted list."""
    if not gcs_cache.is_gcs_path(dump_path) and os.path.isdir(dump_path):
        candidates = sorted(
            p for p in glob.glob(os.path.join(dump_path, '*'))
            if os.path.isfile(p) and p.endswith(('.bz2', '.gz', '.jsonl',
                                                 '.json')))
        if not candidates:
            raise ValueError(f'No dump part files found in {dump_path}')
        return candidates
    return [dump_path]


def run_extract(
    dump_path: str,
    dump_version: str,
    gcs_base_path: str,
    existing_places_csv: str,
    place_types_path: str,
    extract_properties_path: str,
    output_local_dir: str,
    num_shards: int = 16,
    num_workers: int = 1,
    batch_lines: int = _DEFAULT_BATCH_LINES,
    allow_truncated_bz2: bool = False,
    resolved_subtypes_json: Optional[str] = None,
    force_extract: bool = False,
    min_global_audit: int = 500,
    min_stratified_count: int = 20,
    expected_total_entities: int = 118_000_000,
    gcs_client=None,
) -> Dict[str, Any]:
    """Runs Stage 1 streaming extraction (single-process or ProcessPoolExecutor parallel)."""
    if not dump_path:
        latest_dump = gcs_cache.find_latest_valid_dump(
            gcs_base_path,
            max_age_days=6,
            client=gcs_client,
        ) or gcs_cache.find_latest_valid_dump(
            gcs_base_path,
            max_age_days=36500,
            client=gcs_client,
        )
        if not latest_dump or not latest_dump.get('gcs_uri'):
            raise FileNotFoundError(
                f'No committed raw dump found under '
                f'{gcs_cache.join_path(gcs_base_path, "raw_dumps")}; '
                'pass --dump_path explicitly or run download_dump.py first.')
        dump_path = latest_dump['gcs_uri']
        if not dump_version:
            dump_version = latest_dump.get('dump_version', '')
        logging.info('Auto-discovered latest raw dump: version=%s path=%s',
                     dump_version, dump_path)

    if not dump_version:
        m = re.search(r'(\d{8})', os.path.basename(dump_path.rstrip('/')))
        dump_version = m.group(1) if m else datetime.now(
            timezone.utc).strftime('%Y%m%d')

    config_hash = config_loader.compute_config_hash(place_types_path,
                                                    extract_properties_path)
    if not force_extract:
        cached = gcs_cache.find_valid_snapshot(gcs_base_path,
                                               dump_version,
                                               config_hash,
                                               client=gcs_client)
        if cached:
            logging.info('Stage 1 cache hit: reusing snapshot %s (hash=%s).',
                         dump_version, config_hash[:12])
            if output_local_dir:
                local_seen = os.path.join(output_local_dir, 'seen_qids.txt')
                if not os.path.exists(local_seen):
                    snap_dir = (cached.get('snapshot_dir') or
                                gcs_cache.join_path(gcs_base_path, 'snapshots',
                                                    dump_version))
                    remote_seen = gcs_cache.join_path(snap_dir, 'seen_qids.txt')
                    if gcs_cache.path_exists(remote_seen, client=gcs_client):
                        os.makedirs(output_local_dir, exist_ok=True)
                        gcs_cache.copy_file(remote_seen,
                                            local_seen,
                                            client=gcs_client)
                        logging.info('Materialized cached seen_qids.txt to %s.',
                                     local_seen)
            return cached

    pt_cfg = config_loader.load_place_types(place_types_path)
    ep_cfg = config_loader.load_extract_properties(extract_properties_path)
    allowed_props, rejected_props = config_loader.get_allowed_and_rejected_props(
        ep_cfg)
    base_types_set = set(pt_cfg['base_types'].keys())
    excluded_types = set(pt_cfg['excluded_types'].keys())
    dissolved_prop = pt_cfg.get('exclude_dissolved_property', 'P576')

    os.makedirs(output_local_dir, exist_ok=True)
    resolved_subtypes_out = os.path.join(output_local_dir,
                                         'resolved_subtypes.json')
    if resolved_subtypes_json and os.path.exists(resolved_subtypes_json):
        with open(resolved_subtypes_json, 'r', encoding='utf-8') as f:
            sub_to_bases = json.load(f)
        if os.path.abspath(resolved_subtypes_json) != os.path.abspath(
                resolved_subtypes_out):
            shutil.copyfile(resolved_subtypes_json, resolved_subtypes_out)
    else:
        logging.info('Fetching P279* closure for %d base types...',
                     len(pt_cfg['base_types']))
        sub_to_bases = fetch_p279_closure(pt_cfg['base_types'])
        with open(resolved_subtypes_out, 'w', encoding='utf-8') as f:
            json.dump(sub_to_bases, f, indent=2, sort_keys=True)

    allowed_subtypes = set(sub_to_bases.keys()) | base_types_set
    existing_qids = load_existing_dc_qids(existing_places_csv)
    input_files = _resolve_input_files(dump_path)
    logging.info(
        'Loaded %d existing DC QIDs, %d allowed P31 subtypes; %d input file(s), workers=%d.',
        len(existing_qids), len(allowed_subtypes), len(input_files),
        num_workers)

    audit = StratifiedAuditTracker(allowed_props, rejected_props,
                                   allowed_subtypes, excluded_types)

    shard_paths = [
        os.path.join(output_local_dir, f'places_snapshot_{i:02d}.jsonl.gz')
        for i in range(num_shards)
    ]
    shard_files = [gzip.open(p, 'wt', encoding='utf-8') for p in shard_paths]
    seen_qids_path = os.path.join(output_local_dir, 'seen_qids.txt')

    counters = Counters()
    if expected_total_entities > 0:
        counters.set_counter('total', expected_total_entities)
    counters.set_counter('total_scanned', 0)
    counters.set_counter('total_matched', 0)
    counters.set_counter('matched_existing', 0)
    counters.set_counter('matched_new', 0)
    t0 = time.time()
    last_log_state = {'t': t0, 'scanned': 0}
    progress_path = os.path.join(output_local_dir, 'extract_progress.json')

    def _consume_result(res_tuple, seen_f):
        sc, m_ex, m_new, emitted, audit_state = res_tuple
        counters.add_counter('processed', sc)
        counters.add_counter('total_scanned', sc)
        counters.add_counter('matched_existing', m_ex)
        counters.add_counter('matched_new', m_new)
        counters.add_counter('total_matched', len(emitted))
        for shard_idx, qid, json_line in emitted:
            seen_f.write(f'{qid}\n')
            shard_files[shard_idx].write(json_line + '\n')
        audit.merge_state(audit_state)
        now = time.time()
        cur_scanned = counters.get_counter('total_scanned')
        if (cur_scanned - last_log_state['scanned'] >= 500000 or
                now - last_log_state['t'] >= 60.0):
            elapsed = max(0.001, now - t0)
            rate = cur_scanned / elapsed
            cur_matched = counters.get_counter('total_matched')
            eta_min = (max(0, expected_total_entities - cur_scanned) / rate /
                       60.0
                       if expected_total_entities > 0 and rate > 0 else 0.0)
            logging.info(
                'Stage 1 progress: scanned=%d matched=%d (existing=%d, new=%d), '
                '%.0f entities/s, elapsed=%.1f min, ETA=%.1f min',
                cur_scanned,
                cur_matched,
                counters.get_counter('matched_existing'),
                counters.get_counter('matched_new'),
                rate,
                elapsed / 60.0,
                eta_min,
            )
            gcs_cache.write_json_atomic(
                progress_path, {
                    'total_scanned':
                        cur_scanned,
                    'total_matched':
                        cur_matched,
                    'matched_existing':
                        counters.get_counter('matched_existing'),
                    'matched_new':
                        counters.get_counter('matched_new'),
                    'entities_per_sec':
                        round(rate, 1),
                    'elapsed_sec':
                        round(elapsed, 1),
                    'eta_min':
                        round(eta_min, 1),
                })
            last_log_state['t'] = now
            last_log_state['scanned'] = cur_scanned

    try:
        with open(seen_qids_path, 'w', encoding='utf-8') as seen_f:
            if num_workers <= 1:
                for inp in input_files:
                    res = _process_lines_core(
                        lines=_iter_entity_lines(
                            inp,
                            gcs_client=gcs_client,
                            allow_truncated_bz2=allow_truncated_bz2),
                        existing_qids=existing_qids,
                        sub_to_bases=sub_to_bases,
                        base_types=base_types_set,
                        allowed_props=allowed_props,
                        rejected_props=rejected_props,
                        allowed_subtypes=allowed_subtypes,
                        excluded_types=excluded_types,
                        dissolved_prop=dissolved_prop,
                        num_shards=num_shards,
                    )
                    _consume_result(res, seen_f)
            else:
                init_args = (
                    existing_places_csv,
                    sub_to_bases,
                    base_types_set,
                    allowed_props,
                    rejected_props,
                    allowed_subtypes,
                    excluded_types,
                    dissolved_prop,
                    num_shards,
                )
                with ProcessPoolExecutor(
                        max_workers=num_workers,
                        initializer=_init_extract_worker,
                        initargs=init_args,
                ) as pool:
                    if len(input_files) > 1:
                        # Mode A: Parallel part-file decompression + extraction.
                        futures = [
                            pool.submit(_worker_process_part_file,
                                        (p, allow_truncated_bz2))
                            for p in input_files
                        ]
                        for fut in as_completed(futures):
                            _consume_result(fut.result(), seen_f)
                    else:
                        # Mode B: Pipelined stream decompression + parallel JSON batch workers.
                        in_flight = set()
                        max_in_flight = num_workers * 2
                        batch: List[str] = []
                        batch_start_line = 1
                        for line_num, raw_line in enumerate(_iter_entity_lines(
                                input_files[0],
                                gcs_client=gcs_client,
                                allow_truncated_bz2=allow_truncated_bz2),
                                                            start=1):
                            if not batch:
                                batch_start_line = line_num
                            batch.append(raw_line)
                            if len(batch) >= batch_lines:
                                in_flight.add(
                                    pool.submit(_worker_process_batch,
                                                (batch_start_line, batch)))
                                batch = []
                                while len(in_flight) >= max_in_flight:
                                    done = next(as_completed(in_flight))
                                    in_flight.remove(done)
                                    _consume_result(done.result(), seen_f)
                        if batch:
                            in_flight.add(
                                pool.submit(_worker_process_batch,
                                            (batch_start_line, batch)))
                        for fut in as_completed(in_flight):
                            _consume_result(fut.result(), seen_f)
    finally:
        for sf in shard_files:
            sf.close()

    missing_types_csv = os.path.join(output_local_dir,
                                     'missing_types_audit.csv')
    property_audit_csv = os.path.join(output_local_dir, 'property_audit.csv')
    counters_csv = os.path.join(output_local_dir, 'counters.csv')
    n_missing_types = audit.write_missing_types_csv(missing_types_csv)
    n_prop_audit = audit.write_property_audit_csv(
        property_audit_csv,
        min_global=min_global_audit,
        min_country_cnt=min_stratified_count,
        min_parent_cnt=min_stratified_count,
        min_type_cnt=min_stratified_count,
    )
    if counters.get_counter('total') <= 0:
        counters.set_counter('total', counters.get_counter('total_scanned'))
    counters.set_counter('missing_types_count', n_missing_types)
    counters.set_counter('property_audit_count', n_prop_audit)
    gcs_cache.export_counters_csv(counters, counters_csv)

    total_scanned = counters.get_counter('total_scanned')
    total_matched = counters.get_counter('total_matched')
    matched_existing = counters.get_counter('matched_existing')
    matched_new = counters.get_counter('matched_new')

    snapshot_dir_uri = gcs_cache.join_path(gcs_base_path, 'snapshots',
                                           dump_version)
    upload_filenames = [os.path.basename(p) for p in shard_paths] + [
        'seen_qids.txt',
        'resolved_subtypes.json',
        'missing_types_audit.csv',
        'property_audit.csv',
        'counters.csv',
    ]
    if gcs_cache.is_gcs_path(gcs_base_path) or os.path.abspath(
            output_local_dir) != os.path.abspath(snapshot_dir_uri):
        logging.info('Publishing %d snapshot artifacts to %s...',
                     len(upload_filenames), snapshot_dir_uri)
        gcs_cache.upload_dir_files(
            local_dir=output_local_dir,
            dst_dir=snapshot_dir_uri,
            filenames=upload_filenames,
            client=gcs_client,
        )

    elapsed = round(time.time() - t0, 2)
    meta = {
        'status': 'COMMITTED',
        'dump_version': dump_version,
        'config_hash': config_hash,
        'total_scanned': total_scanned,
        'total_matched': total_matched,
        'matched_existing': matched_existing,
        'matched_new': matched_new,
        'num_shards': num_shards,
        'num_workers': num_workers,
        'missing_types_count': n_missing_types,
        'property_audit_count': n_prop_audit,
        'elapsed_sec': elapsed,
        'created_utc': datetime.now(timezone.utc).isoformat(),
    }
    meta_path = gcs_cache.join_path(snapshot_dir_uri, 'snapshot_meta.json')
    gcs_cache.write_json_atomic(meta_path, meta, client=gcs_client)
    logging.info(
        'Stage 1 complete in %.1fs (workers=%d): scanned=%d matched=%d (existing=%d, new=%d).',
        elapsed, num_workers, total_scanned, total_matched, matched_existing,
        matched_new)
    return meta


def _define_flags():
    flags.DEFINE_string(
        'dump_path', '',
        'GCS or local path to wikidata-YYYYMMDD-all.json.bz2 or directory of parts.'
    )
    flags.DEFINE_string('dump_version', '', 'Dump version YYYYMMDD.')
    flags.DEFINE_string('gcs_base_path', gcs_cache.DEFAULT_TEST_GCS_BASE,
                        'Base GCS or local cache path.')
    flags.DEFINE_string(
        'existing_places_csv', '',
        'Path to existing_places.csv from export_dc_baseline.py.')
    flags.DEFINE_string('place_types_json',
                        os.path.join(_SCRIPT_DIR, 'place_types.json'),
                        'Path to place_types.json.')
    flags.DEFINE_string('extract_properties_json',
                        os.path.join(_SCRIPT_DIR, 'extract_properties.json'),
                        'Path to extract_properties.json.')
    flags.DEFINE_string(
        'output_local_dir', 'snapshot_out',
        'Local output directory for sharded snapshot and audits.')
    flags.DEFINE_string('resolved_subtypes_json', '',
                        'Optional precomputed P279* subtypes JSON.')
    flags.DEFINE_integer('num_shards', 16, 'Number of JSONL.gz output shards.')
    flags.DEFINE_integer(
        'num_workers', max(1, min(16, (os.cpu_count() or 4))),
        'Number of ProcessPoolExecutor workers (1 = single-process).')
    flags.DEFINE_integer('batch_lines', _DEFAULT_BATCH_LINES,
                         'Lines per worker batch in single-stream mode.')
    flags.DEFINE_bool(
        'allow_truncated_bz2', False,
        'Stop cleanly on EOFError for partial-dump bz2 benchmarks.')
    flags.DEFINE_bool('force_extract', False,
                      'Bypass snapshot cache and force re-extraction.')


def main(_):
    FLAGS = flags.FLAGS
    run_extract(
        dump_path=FLAGS.dump_path,
        dump_version=FLAGS.dump_version,
        gcs_base_path=gcs_cache.resolve_gcs_base_path(FLAGS.gcs_base_path),
        existing_places_csv=FLAGS.existing_places_csv,
        place_types_path=FLAGS.place_types_json,
        extract_properties_path=FLAGS.extract_properties_json,
        output_local_dir=FLAGS.output_local_dir,
        num_shards=FLAGS.num_shards,
        num_workers=FLAGS.num_workers,
        batch_lines=FLAGS.batch_lines,
        allow_truncated_bz2=FLAGS.allow_truncated_bz2,
        resolved_subtypes_json=FLAGS.resolved_subtypes_json or None,
        force_extract=FLAGS.force_extract,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
