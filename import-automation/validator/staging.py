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
"""Helpers for staging the executor directory layout and GOLDENS_CHECK files."""

import fnmatch
import glob
import json
import os
from typing import Callable, List, Tuple

import file_util
from google.cloud import storage


def prepare_workspace(tmpdir: str, relative_import_dir: str, import_name: str,
                      version: str, input_prefixes: List[str], bucket_name: str,
                      output_dir: str) -> Tuple[str, str]:
    """Creates the 4-level executor layout and downloads summary/lint reports.

    Downloading reports for all input prefixes upfront ensures cross-input
    relative paths (e.g. ``../../input1/genmcf/summary_report.csv``) resolve
    when validating earlier inputs.

    Returns:
        ``(staged_import_dir, version_local_dir)`` paths under ``tmpdir``.
    """
    staged_import_dir = os.path.join(tmpdir, relative_import_dir)
    version_local_dir = os.path.join(staged_import_dir, import_name, version)
    for input_prefix in input_prefixes:
        genmcf_local_dir = os.path.join(version_local_dir, input_prefix,
                                        'genmcf')
        val_local_dir = os.path.join(version_local_dir, input_prefix,
                                     'validation')
        os.makedirs(genmcf_local_dir, exist_ok=True)
        os.makedirs(val_local_dir, exist_ok=True)
        for fname in ('summary_report.csv', 'report.json'):
            gcs_path = (
                f'gs://{bucket_name}/{output_dir}/{version}/{input_prefix}/genmcf/{fname}'
            )
            if file_util.file_get_matching(gcs_path):
                file_util.file_copy(gcs_path,
                                    os.path.join(genmcf_local_dir, fname))
    return staged_import_dir, version_local_dir


def stage_goldens_files(val_config_path: str, val_local_dir: str,
                        staged_import_dir: str, version_local_dir: str,
                        repo_import_dir: str, client: storage.Client,
                        bucket_name: str, output_dir: str,
                        version: str) -> None:
    """Stages repo golden_files and GCS input_files for enabled GOLDENS_CHECK rules."""
    if not os.path.isfile(val_config_path):
        return
    with open(val_config_path, encoding='utf-8') as f:
        config = json.load(f)

    rules = [
        r for r in config.get('rules', [])
        if r.get('enabled', True) and r.get('validator') == 'GOLDENS_CHECK'
    ]
    if not rules:
        return

    staged_import_abs = os.path.abspath(staged_import_dir)
    version_abs = os.path.abspath(version_local_dir)
    repo_import_abs = os.path.abspath(repo_import_dir)
    version_prefix = f'{output_dir}/{version}/'
    top_level_blobs = None

    def _get_top_level_blobs() -> List[str]:
        nonlocal top_level_blobs
        if top_level_blobs is None:
            bucket = client.bucket(bucket_name)
            top_level_blobs = [
                os.path.basename(b.name)
                for b in client.list_blobs(
                    bucket, prefix=version_prefix, delimiter='/')
                if not b.name.endswith('/')
            ]
        return top_level_blobs

    for rule in rules:
        params = rule.get('params', {})
        _stage_golden_files(params.get('golden_files'), val_local_dir,
                            staged_import_abs, repo_import_abs)
        _stage_input_files(params.get('input_files'), val_local_dir,
                           staged_import_abs, version_abs, bucket_name,
                           version_prefix, _get_top_level_blobs)


def _as_path_list(value) -> List[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str) and v]
    return []


def _is_within_dir(path: str, parent: str) -> bool:
    try:
        return os.path.commonpath([path, parent]) == parent
    except ValueError:
        return False


def _download_if_missing(gcs_uri: str, dest_path: str) -> None:
    if os.path.exists(dest_path):
        return
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    file_util.file_copy(gcs_uri, dest_path)


def _stage_golden_files(raw_paths, val_local_dir: str, staged_import_abs: str,
                        repo_import_abs: str) -> None:
    """Symlinks matching relative golden_files from the repo into the staged dir."""
    for raw_golden in _as_path_list(raw_paths):
        if os.path.isabs(raw_golden) or not file_util.file_is_local(raw_golden):
            continue
        target = os.path.normpath(os.path.join(val_local_dir, raw_golden))
        if not _is_within_dir(target, staged_import_abs):
            continue
        rel = os.path.relpath(target, staged_import_abs)
        for match in file_util.file_get_matching(
                os.path.join(repo_import_abs, rel)):
            match_abs = os.path.abspath(match)
            if not _is_within_dir(match_abs, repo_import_abs):
                continue
            dest = os.path.join(staged_import_abs,
                                os.path.relpath(match_abs, repo_import_abs))
            if not os.path.lexists(dest):
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                os.symlink(match_abs, dest)


def _stage_input_files(raw_paths, val_local_dir: str, staged_import_abs: str,
                       version_abs: str, bucket_name: str, version_prefix: str,
                       get_top_level_blobs: Callable[[], List[str]]) -> None:
    """Downloads matching relative input_files from GCS into the staged dir."""
    uri_prefix = f'gs://{bucket_name}/{version_prefix}'
    for raw_input in _as_path_list(raw_paths):
        if os.path.isabs(raw_input) or not file_util.file_is_local(raw_input):
            continue
        target = os.path.normpath(os.path.join(val_local_dir, raw_input))
        if _is_within_dir(target, version_abs):
            _stage_version_input(target, version_abs, uri_prefix)
        elif _is_within_dir(target, staged_import_abs):
            _stage_import_input(target, staged_import_abs, uri_prefix,
                                get_top_level_blobs)


def _stage_version_input(target: str, version_abs: str,
                         uri_prefix: str) -> None:
    rel_ver = os.path.relpath(target, version_abs).replace(os.sep, '/')
    if not glob.has_magic(rel_ver) and os.path.exists(target):
        return
    for uri in file_util.file_get_matching(f'{uri_prefix}{rel_ver}'):
        if uri.startswith(uri_prefix):
            _download_if_missing(
                uri, os.path.join(version_abs, uri[len(uri_prefix):]))


def _stage_import_input(target: str, staged_import_abs: str, uri_prefix: str,
                        get_top_level_blobs: Callable[[], List[str]]) -> None:
    rel = os.path.relpath(target, staged_import_abs)
    basename_pat = os.path.basename(rel)
    if glob.has_magic(rel):
        rel_dir = os.path.dirname(rel)
        parts = [
            '_' if glob.has_magic(p) else p for p in rel_dir.split(os.sep) if p
        ]
        safe_dir = os.path.join(*parts) if parts else ''
        for blob_name in get_top_level_blobs():
            if fnmatch.fnmatchcase(blob_name, basename_pat):
                _download_if_missing(
                    f'{uri_prefix}{blob_name}',
                    os.path.join(staged_import_abs, safe_dir, blob_name))
    elif not os.path.exists(target):
        gcs_uri = f'{uri_prefix}{basename_pat}'
        if file_util.file_get_matching(gcs_uri):
            _download_if_missing(gcs_uri, target)
