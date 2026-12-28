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
"""Deterministic manifest, config-flag, and runtime URL extractor for imports.

Scans manifest.json and companion scripts/configs under scripts/ and
statvar_imports/ to surface:
- config_override traps (skip_prod_ingestion, disable_import_workflow)
- http(s):// source URLs and gs:// external config/mirror paths
- potential hardcoded-year patterns in URLs or metadata CSVs (end_date,20XX)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

_URL_RE = re.compile(r'https?://[^\s\'"<>)\]]+')
_GCS_RE = re.compile(r'gs://[^\s\'"<>)\]]+')
_YEAR_URL_RE = re.compile(r'(?:19|20)\d{2}')
_END_DATE_RE = re.compile(r'end_date\s*,\s*((?:19|20)\d{2})', re.IGNORECASE)
_IGNORED_URL_HOSTS = ('apache.org/licenses', 'github.com/datacommonsorg',
                      'w3.org', 'example.org', 'example.com')
_SCAN_EXTS = {'.py', '.sh', '.json', '.ini', '.yaml', '.yml', '.csv', '.txt'}
_PROVENANCE_MCF_FIELDS = (
    'sourceDataUrl',
    'url',
    'cachedSourceDataUrl',
    'descriptionUrl',
    'license',
    'licenseType',
    'licenseAttribution',
    'sourceReleaseFrequency',
    'nextSourceReleaseDate',
    'latestObservationDate',
    'lastDataRefreshDate',
)
_MCF_PROP_RE = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+?)\s*$')
_MCF_QUOTED_RE = re.compile(r'"([^"]*)"')
_MAX_FILE_BYTES = 500_000


def parse_provenance_mcf(import_dir: Path,
                         import_name: str) -> dict[str, object]:
    """Extracts key freshness properties from an import's provenance MCF.

    Folders with several imports use `{import_name}_provenance.mcf`; the rest
    use `provenance.mcf`.
    """
    mcf_path = import_dir / f'{import_name}_provenance.mcf'
    if not mcf_path.is_file():
        mcf_path = import_dir / 'provenance.mcf'
    if not mcf_path.is_file():
        return {}
    try:
        text = mcf_path.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return {}
    wanted = set(_PROVENANCE_MCF_FIELDS)
    extracted: dict[str, list[str]] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        match = _MCF_PROP_RE.match(stripped)
        if not match:
            continue
        prop, raw_val = match.group(1), match.group(2)
        if prop in wanted:
            # One property can list several values: "url1","url2"
            values = _MCF_QUOTED_RE.findall(raw_val) or [
                raw_val.strip().strip("'")
            ]
            for val in values:
                if val:
                    extracted.setdefault(prop, []).append(val)
    return {
        k: (vals[0] if len(vals) == 1 else vals)
        for k, vals in sorted(extracted.items())
    }


def scan_import_dir(import_dir: Path) -> dict[str, object]:
    """Extracts HTTP URLs, GCS URIs, and hardcoded-year signals in one folder."""
    http_urls: set[str] = set()
    gcs_urls: set[str] = set()
    hardcoded_year_urls: set[str] = set()
    metadata_end_dates: set[str] = set()

    for path in sorted(import_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in _SCAN_EXTS:
            continue
        if path.name.endswith('_test.py') or path.name.startswith('test_'):
            continue
        if path.stat().st_size > _MAX_FILE_BYTES:
            continue
        text = path.read_text(encoding='utf-8', errors='ignore')
        for url in _URL_RE.findall(text):
            cleaned = url.rstrip('.,;')
            if any(h in cleaned for h in _IGNORED_URL_HOSTS):
                continue
            http_urls.add(cleaned)
            if _YEAR_URL_RE.search(cleaned):
                hardcoded_year_urls.add(cleaned)
        for gcs in _GCS_RE.findall(text):
            gcs_urls.add(gcs.rstrip('.,;'))
        if path.suffix.lower() == '.csv' and 'metadata' in path.name.lower():
            for match in _END_DATE_RE.findall(text):
                metadata_end_dates.add(match)

    return {
        # The lists below are cut short, so also report how many were found.
        'code_http_urls_total': len(http_urls),
        'code_http_urls': sorted(http_urls)[:25],
        'code_gcs_urls': sorted(gcs_urls)[:25],
        'hardcoded_year_urls': sorted(hardcoded_year_urls)[:15],
        'metadata_end_dates': sorted(metadata_end_dates),
    }


def extract_imports(repo_root: Path,
                    import_name: str | None = None) -> list[dict[str, object]]:
    """Scans manifest.json files under scripts/ and statvar_imports/."""
    results: list[dict[str, object]] = []
    for root_name in ('scripts', 'statvar_imports'):
        base = repo_root / root_name
        if not base.is_dir():
            continue
        for manifest_path in sorted(base.rglob('manifest.json')):
            try:
                data = json.loads(manifest_path.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError):
                continue
            specs = data.get('import_specifications', [])
            if not isinstance(specs, list):
                continue
            dir_scan = None
            for spec in specs:
                name = spec.get('import_name', '')
                if not name:
                    continue
                if import_name and name != import_name:
                    continue
                if dir_scan is None:
                    dir_scan = scan_import_dir(manifest_path.parent)
                override = spec.get('config_override') or {}
                results.append({
                    'import_name':
                        name,
                    'manifest_path':
                        str(manifest_path.relative_to(repo_root)),
                    'cron_schedule':
                        spec.get('cron_schedule', ''),
                    'provenance_url':
                        spec.get('provenance_url', ''),
                    'skip_prod_ingestion':
                        bool(override.get('skip_prod_ingestion')),
                    'disable_import_workflow':
                        bool(override.get('disable_import_workflow')),
                    'scripts':
                        spec.get('scripts', []),
                    **dir_scan,
                    'provenance_mcf_fields':
                        parse_provenance_mcf(manifest_path.parent, name),
                })
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo_root',
                        default='.',
                        help='Path to datacommonsorg/data repository root.')
    parser.add_argument('--import_name',
                        default=None,
                        help='Optional single import_name to extract.')
    args = parser.parse_args()
    records = extract_imports(Path(args.repo_root).resolve(), args.import_name)
    print(json.dumps(records, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
