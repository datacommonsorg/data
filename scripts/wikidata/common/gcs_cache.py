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
"""Versioned GCS and local filesystem caching helpers for Wikidata pipelines."""

from collections import OrderedDict
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from email.utils import parsedate_to_datetime
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from absl import logging
import tenacity

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.insert(0, _UTIL_DIR)

from counters import Counters
import file_util

DEFAULT_PROD_GCS_BASE = 'gs://datcom-prod-imports/scripts/wikidata'
DEFAULT_TEST_GCS_BASE = 'gs://datcom-import-test/scripts/wikidata'
_VERSION_DIR_RE = re.compile(r'^\d{8}$')
_INTERNAL_COUNTER_KEYS = frozenset({
    'start_time',
    'processed',
    'process-mem',
    'process-mem-rss',
    'process-time-user-secs',
    'process-time-sys-secs',
    'process_elapsed_time',
    'processing_rate',
    'process_remaining_time',
})


def is_gcs_path(path: str) -> bool:
    """Returns True if path is a gs:// URI."""
    return bool(path) and file_util.file_is_gcs(path)


def parse_retry_after(header_val: Optional[str]) -> int:
    """Parses HTTP Retry-After header (delta-seconds or RFC 7231 HTTP-date)."""
    if not header_val:
        return 0
    raw = str(header_val).strip()
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = int((dt - datetime.now(timezone.utc)).total_seconds())
        return max(0, min(delta, 300))
    except (ValueError, TypeError, OverflowError):
        return 0


def _is_retryable_sparql_error(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (429, 500, 502, 503, 504)
    return isinstance(exc, (urllib.error.URLError, TimeoutError, OSError))


def _sparql_retry_wait(retry_state: tenacity.RetryCallState) -> float:
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    retry_after = 0
    if isinstance(exc, urllib.error.HTTPError) and exc.headers:
        retry_after = parse_retry_after(exc.headers.get('Retry-After'))
    backoff = min(60, 2**retry_state.attempt_number)
    return float(max(retry_after, backoff))


def query_sparql_json(
    query: str,
    endpoint: str,
    user_agent: str,
    timeout: int = 90,
    max_retries: int = 5,
) -> Dict[str, Any]:
    """Executes a SPARQL JSON query with bounded exponential backoff & Retry-After."""
    url = endpoint + '?' + urllib.parse.urlencode({
        'query': query,
        'format': 'json',
    })
    req = urllib.request.Request(
        url,
        headers={
            'Accept': 'application/sparql-results+json',
            'User-Agent': user_agent,
        })

    def _log_retry(retry_state: tenacity.RetryCallState) -> None:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        sleep_s = retry_state.next_action.sleep if retry_state.next_action else 0
        logging.warning(
            'SPARQL transient error from %s (attempt %d/%d): %s; sleeping %.0fs.',
            endpoint, retry_state.attempt_number, max_retries, exc, sleep_s)

    retrying = tenacity.Retrying(
        stop=tenacity.stop_after_attempt(max_retries),
        retry=tenacity.retry_if_exception(_is_retryable_sparql_error),
        wait=_sparql_retry_wait,
        before_sleep=_log_retry,
        reraise=True,
    )
    for attempt in retrying:
        with attempt:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
    raise RuntimeError(f'SPARQL query failed after {max_retries} retries.')


def export_counters_csv(
    counters: Counters,
    output_csv: str,
    exclude_internal: bool = False,
) -> None:
    """Exports Counters (including total/processed/rate) atomically via file_write_csv_dict."""
    os.makedirs(os.path.dirname(os.path.abspath(output_csv)), exist_ok=True)
    # Refresh periodic rate/memory/elapsed counters before snapshotting.
    counters.print_counters()
    tmp_path = f'{output_csv}.tmp'
    raw = counters.get_counters()
    rows_dict = OrderedDict()
    for k in sorted(raw):
        if exclude_internal and k in _INTERNAL_COUNTER_KEYS:
            continue
        rows_dict[k] = {'counter': k, 'count': raw[k]}
    file_util.file_write_csv_dict(
        rows_dict,
        tmp_path,
        columns=['counter', 'count'],
        key_column_name=None,
    )
    os.replace(tmp_path, output_csv)


def get_domain_counters(counters: Counters) -> Dict[str, Any]:
    """Returns a plain dict of non-internal counters from a Counters instance."""
    return OrderedDict((k, v)
                       for k, v in sorted(counters.get_counters().items())
                       if k not in _INTERNAL_COUNTER_KEYS)


def _blob_from_uri(uri: str, client=None):
    from google.cloud import storage  # pylint: disable=import-outside-toplevel
    factory = getattr(storage.Blob, 'from_uri', storage.Blob.from_string)
    return factory(uri, client=client)


def parse_gcs_uri(uri: str) -> Tuple[str, str]:
    """Splits gs://bucket/path/to/obj into (bucket, blob_name)."""
    if not is_gcs_path(uri):
        raise ValueError(f'Not a GCS URI: {uri}')
    try:
        blob = _blob_from_uri(uri)
        return blob.bucket.name, blob.name.strip('/')
    except (ImportError, ValueError):
        without_scheme = uri[len('gs://'):]
        parts = without_scheme.split('/', 1)
        bucket = parts[0]
        blob_name = parts[1].strip('/') if len(parts) > 1 else ''
        return bucket, blob_name


def join_path(base: str, *parts: str) -> str:
    """Joins path segments cleanly for both gs:// URIs and local paths."""
    cleaned = [p.strip('/') for p in parts if p]
    if is_gcs_path(base):
        base_clean = base.rstrip('/')
        return '/'.join([base_clean] + cleaned) if cleaned else base_clean
    return os.path.join(base, *cleaned) if cleaned else base


def _get_gcs_client():
    from google.cloud import storage  # pylint: disable=import-outside-toplevel
    return storage.Client()


def path_exists(path: str, client=None) -> bool:
    """Checks whether a GCS object or local file exists."""
    if is_gcs_path(path):
        if client is not None:
            bucket_name, blob_name = parse_gcs_uri(path)
            return client.bucket(bucket_name).blob(blob_name).exists()
        return _blob_from_uri(path, client=_get_gcs_client()).exists()
    return os.path.exists(path)


def read_json(path: str, client=None) -> Optional[Dict[str, Any]]:
    """Reads a JSON file from GCS or local disk; returns None if missing."""
    if is_gcs_path(path):
        client = client or _get_gcs_client()
        bucket_name, blob_name = parse_gcs_uri(path)
        blob = client.bucket(bucket_name).blob(blob_name)
        if not blob.exists():
            return None
        return json.loads(blob.download_as_text(encoding='utf-8'))
    if not os.path.exists(path):
        return None
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def write_json_atomic(path: str, payload: Dict[str, Any], client=None) -> None:
    """Writes a JSON commit marker atomically to GCS or local disk."""
    serialized = json.dumps(payload, indent=2, sort_keys=True) + '\n'
    if is_gcs_path(path):
        client = client or _get_gcs_client()
        bucket_name, blob_name = parse_gcs_uri(path)
        blob = client.bucket(bucket_name).blob(blob_name)
        blob.upload_from_string(serialized, content_type='application/json')
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp_path = f'{path}.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as f:
        f.write(serialized)
    os.replace(tmp_path, path)


def list_version_dirs(base_dir: str, client=None) -> List[str]:
    """Lists YYYYMMDD version directories under base_dir, sorted newest first."""
    versions = set()
    if is_gcs_path(base_dir):
        client = client or _get_gcs_client()
        bucket_name, prefix = parse_gcs_uri(base_dir)
        prefix_slash = f'{prefix}/' if prefix else ''
        iterator = client.list_blobs(bucket_name,
                                     prefix=prefix_slash,
                                     delimiter='/')
        # Consume pages so iterator.prefixes is populated.
        for _ in iterator:
            pass
        for p in iterator.prefixes:
            name = p[len(prefix_slash):].strip('/')
            if _VERSION_DIR_RE.match(name):
                versions.add(name)
    elif os.path.isdir(base_dir):
        for entry in os.listdir(base_dir):
            if _VERSION_DIR_RE.match(entry) and os.path.isdir(
                    os.path.join(base_dir, entry)):
                versions.add(entry)
    return sorted(versions, reverse=True)


def find_latest_valid_dump(
    gcs_base_path: str,
    max_age_days: int = 6,
    expected_etag: Optional[str] = None,
    now_utc: Optional[datetime] = None,
    client=None,
) -> Optional[Dict[str, Any]]:
    """Returns metadata.json of the newest valid raw dump if fresh or matching ETag."""
    raw_dumps_dir = join_path(gcs_base_path, 'raw_dumps')
    now_utc = now_utc or datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(days=max_age_days)

    for version in list_version_dirs(raw_dumps_dir, client=client):
        meta_path = join_path(raw_dumps_dir, version, 'metadata.json')
        meta = read_json(meta_path, client=client)
        if not meta or meta.get('status') != 'COMMITTED':
            continue
        if expected_etag and meta.get('etag') == expected_etag:
            return meta
        created_str = meta.get('created_utc')
        if created_str:
            try:
                created_dt = datetime.fromisoformat(
                    created_str.replace('Z', '+00:00'))
                if created_dt >= cutoff:
                    return meta
            except ValueError:
                continue
    return None


def copy_file(src_path: str, dst_path: str, client=None) -> None:
    """Copies a file between local disk and/or GCS using util/file_util or mock client."""
    if (not is_gcs_path(src_path) and not is_gcs_path(dst_path) and
            os.path.abspath(src_path) == os.path.abspath(dst_path)):
        return
    if client is not None and (is_gcs_path(src_path) or is_gcs_path(dst_path)):
        if is_gcs_path(dst_path) and not is_gcs_path(src_path):
            bucket_name, blob_name = parse_gcs_uri(dst_path)
            blob = client.bucket(bucket_name).blob(blob_name)
            with open(src_path, 'rb') as f:
                blob.upload_from_string(f.read())
            return
        if is_gcs_path(src_path) and not is_gcs_path(dst_path):
            os.makedirs(os.path.dirname(os.path.abspath(dst_path)),
                        exist_ok=True)
            bucket_name, blob_name = parse_gcs_uri(src_path)
            blob = client.bucket(bucket_name).blob(blob_name)
            with open(dst_path, 'wb') as f:
                f.write(blob.download_as_bytes())
            return
    if not is_gcs_path(dst_path):
        os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
    file_util.file_copy(src_path, dst_path)


def upload_dir_files(
    local_dir: str,
    dst_dir: str,
    filenames: List[str],
    client=None,
) -> List[str]:
    """Uploads or copies listed files from local_dir to dst_dir; returns dst paths."""
    existing_names = [
        name for name in filenames
        if os.path.isfile(os.path.join(local_dir, name))
    ]
    if not existing_names:
        return []
    if is_gcs_path(dst_dir) and client is None:
        from google.cloud.storage import transfer_manager  # pylint: disable=import-outside-toplevel
        gcs_client = _get_gcs_client()
        bucket_name, prefix = parse_gcs_uri(dst_dir)
        bucket = gcs_client.bucket(bucket_name)
        blob_prefix = f'{prefix}/' if prefix else ''
        results = transfer_manager.upload_many_from_filename(
            bucket,
            existing_names,
            source_directory=local_dir,
            blob_name_prefix=blob_prefix,
            raise_exception=True,
        )
        for res in results:
            if isinstance(res, Exception):
                raise res
        return [join_path(dst_dir, name) for name in existing_names]

    uploaded: List[str] = []
    for name in existing_names:
        src = os.path.join(local_dir, name)
        dst = join_path(dst_dir, name)
        copy_file(src, dst, client=client)
        uploaded.append(dst)
    return uploaded


def materialize_file(src_path: str, local_dst: str, client=None) -> str:
    """Ensures src_path is available locally; downloads from GCS if needed."""
    if not is_gcs_path(src_path):
        return src_path
    copy_file(src_path, local_dst, client=client)
    return local_dst


def materialize_snapshot_dir(
    snapshot_dir: str,
    local_cache_dir: str,
    client=None,
) -> str:
    """Ensures snapshot shards in snapshot_dir are available locally."""
    if not is_gcs_path(snapshot_dir):
        return snapshot_dir
    os.makedirs(local_cache_dir, exist_ok=True)
    if client is not None:
        bucket_name, prefix = parse_gcs_uri(snapshot_dir)
        prefix_slash = f'{prefix}/' if prefix else ''
        for blob in client.list_blobs(bucket_name, prefix=prefix_slash):
            basename = os.path.basename(blob.name)
            if basename.startswith('places_snapshot') and basename.endswith(
                    '.jsonl.gz'):
                local_path = os.path.join(local_cache_dir, basename)
                with open(local_path, 'wb') as f:
                    f.write(blob.download_as_bytes())
        return local_cache_dir
    pattern = join_path(snapshot_dir, 'places_snapshot*.jsonl.gz')
    for uri in sorted(file_util.file_get_matching(pattern)):
        local_path = os.path.join(local_cache_dir, os.path.basename(uri))
        file_util.file_copy(uri, local_path)
    return local_cache_dir


def find_latest_committed_snapshot(
    gcs_base_path: str,
    client=None,
) -> Optional[Dict[str, Any]]:
    """Returns metadata of newest COMMITTED Stage 1 snapshot with snapshot_dir."""
    snapshots_dir = join_path(gcs_base_path, 'snapshots')
    for version in list_version_dirs(snapshots_dir, client=client):
        snap_dir = join_path(snapshots_dir, version)
        meta = read_json(join_path(snap_dir, 'snapshot_meta.json'),
                         client=client)
        if meta and meta.get('status') == 'COMMITTED':
            result = dict(meta)
            result['snapshot_dir'] = snap_dir
            return result
    return None


def find_latest_reconciled_meta(
    gcs_base_path: str,
    client=None,
) -> Optional[Dict[str, Any]]:
    """Returns metadata of newest COMMITTED Stage 2A reconcile run with reconcile_dir."""
    places_dir = join_path(gcs_base_path, 'places')
    for version in list_version_dirs(places_dir, client=client):
        rec_dir = join_path(places_dir, version)
        meta = read_json(join_path(rec_dir, 'reconcile_meta.json'),
                         client=client)
        if meta and meta.get('status') == 'COMMITTED':
            result = dict(meta)
            result['reconcile_dir'] = rec_dir
            return result
    return None


def find_valid_snapshot(
    gcs_base_path: str,
    dump_version: str,
    config_hash: str,
    client=None,
) -> Optional[Dict[str, Any]]:
    """Returns snapshot_meta.json if a committed snapshot matches dump_version and config_hash."""
    meta_path = join_path(gcs_base_path, 'snapshots', dump_version,
                          'snapshot_meta.json')
    meta = read_json(meta_path, client=client)
    if not meta or meta.get('status') != 'COMMITTED':
        return None
    if (meta.get('dump_version') == dump_version and
            meta.get('config_hash') == config_hash):
        return meta
    return None


DEFAULT_GCS_BASE_PATH = 'gs://datcom-prod-imports/scripts/wikidata'


def resolve_gcs_base_path(
    flag_value: Optional[str] = None,
    default: Optional[str] = DEFAULT_GCS_BASE_PATH,
) -> Optional[str]:
    """Resolves the Wikidata GCS/local base path.

    Precedence: WIKIDATA_GCS_BASE_PATH env var > CLI flag_value > default.
    """
    env_val = os.environ.get('WIKIDATA_GCS_BASE_PATH', '').strip()
    if env_val:
        return env_val
    if flag_value and flag_value.strip():
        return flag_value.strip()
    return default


def resolve_refresh_date(
    dump_metadata_json: Optional[str],
    gcs_base_path: Optional[str] = None,
    gcs_client=None,
) -> str:
    """Resolves YYYY-MM-DD refresh date from dump metadata, GCS snapshot, or today UTC."""
    if dump_metadata_json and os.path.exists(dump_metadata_json):
        with open(dump_metadata_json, 'r', encoding='utf-8') as f:
            meta = json.load(f)
        dv = str(meta.get('dump_version', ''))
        if len(dv) == 8 and dv.isdigit():
            return f'{dv[:4]}-{dv[4:6]}-{dv[6:8]}'
    if gcs_base_path:
        snap = find_latest_committed_snapshot(gcs_base_path, client=gcs_client)
        if snap:
            dv = str(snap.get('dump_version', ''))
            if len(dv) == 8 and dv.isdigit():
                return f'{dv[:4]}-{dv[4:6]}-{dv[6:8]}'
    return datetime.now(timezone.utc).strftime('%Y-%m-%d')


def write_csv_atomic(path: str, header: list, rows) -> None:
    """Writes a CSV file atomically via a temporary file and os.replace()."""
    import csv as _csv

    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f'{path}.tmp.{os.getpid()}'
    try:
        with open(tmp_path, 'w', encoding='utf-8', newline='') as f:
            writer = _csv.writer(f)
            writer.writerow(header)
            writer.writerows(rows)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
