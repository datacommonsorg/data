# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#         https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Generates hermetic regression tests for StatVar processor imports.

Given an import directory under statvar_imports/, this tool:
1. Parses manifest.json to extract stat_var_processor.py command(s).
2. Fetches source input file(s) from the last accepted GCS run
   (gs://<bucket>/<manifest-dir>/<import-name>/latest_version.txt ->
   <version>/source_files/) or uses an explicit --source_input file.
3. Runs a local offline dry-run of stat_var_processor.py with '#input' enabled
   and applies greedy set-cover row selection so the sample input covers:
     - 100% of PVMap schema properties (at least one StatVar per property),
     - 100% of observed place types,
     - core StatVar templates, diverse constraint values (non-Cartesian),
       boundary numeric values, and #ignore / non-emitting rows,
     - while keeping the fixture small (target <= 80 rows, <= 40 StatVars,
       < 100 KB).
4. Generates a minimal test_data/existing_stat_vars.mcf containing only the
   StatVars produced by the sample input (reusing authoritative DCIDs from a
   local --existing_statvar_mcf_cache such as /tmp/stat_vars.mcf).
5. Writes statvar_test_config.json, generates expected CSV/TMCF/MCF outputs
   (stripping local '# Auto generated...' line-1 headers), and verifies the
   test passes deterministically twice via statvar_imports_test.py.
"""

from __future__ import annotations

import ast
import collections
import csv
import fnmatch
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.dirname(os.path.dirname(_SCRIPT_DIR))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(_REPO_DIR)
sys.path.append(os.path.join(_REPO_DIR, 'util'))

import file_util
import mcf_file_util
import stat_var_test_runner

_FLAGS = flags.FLAGS

_DEFAULT_GCS_BUCKET = 'datcom-prod-imports'
_DEFAULT_GCS_PROJECT = 'datcom-204919'
_DEFAULT_READONLY_SA = (
    'sa-dev-datacommons-readonly@datcom-dev-keys.iam.gserviceaccount.com')
_DEFAULT_GCLOUD_BIN = '/google/data/ro/teams/cloud-sdk/gcloud'

# Properties in PVMap/MCF that identify observations or metadata rather than
# StatVar schema dimensions.
_NON_SCHEMA_PVMAP_PROPS = frozenset({
    '',
    'Node',
    'dcid',
    'typeOf',
    'observationAbout',
    'observationDate',
    'value',
    'name',
    'description',
    'memberOf',
    'provenance',
})

# Core StatVar template properties whose distinct combinations should be covered.
_TEMPLATE_PROPS = (
    'populationType',
    'measuredProperty',
    'statType',
    'measurementDenominator',
    'unit',
    'measurementMethod',
    'scalingFactor',
)

# Weights for greedy set-cover target selection.
_TARGET_WEIGHTS = {
    'prop': 100,
    'place_type': 80,
    'template': 50,
    'boundary': 15,
    'prop_val': 10,
    'date': 5,
}
_MANDATORY_TARGET_KINDS = frozenset({'prop', 'place_type', 'template'})

# Flags rewritten or managed by stat_var_test_runner.py.
_OMITTED_TEST_ARGS = frozenset({'output_counters', 'intermediate_dir'})


def _define_flags():
    flags.DEFINE_string(
        'import_dir', '',
        'Path to the import directory (relative to repo root or absolute).')
    flags.DEFINE_string(
        'import_name', '',
        'Optional import_name filter when manifest.json has multiple specs.')
    flags.DEFINE_string(
        'source_input', '',
        'Optional local source CSV/XLSX input file to sample instead of '
        'fetching from GCS.')
    flags.DEFINE_string(
        'existing_statvar_mcf_cache', '/tmp/stat_vars.mcf',
        'Local copy of gs://unresolved_mcf/scripts/statvar/stat_vars.mcf used '
        'to generate minimal test_data/existing_stat_vars.mcf.')
    flags.DEFINE_string('gcs_bucket', _DEFAULT_GCS_BUCKET,
                        'GCS bucket holding prod import runs.')
    flags.DEFINE_string('gcs_project', _DEFAULT_GCS_PROJECT,
                        'GCP project for GCS read-only requests.')
    flags.DEFINE_string(
        'gcs_access_token_file', '',
        'Optional path to an OAuth access token file for read-only GCS access.')
    flags.DEFINE_integer('max_sample_rows', 80,
                         'Target maximum data rows in the sampled input CSV.')
    flags.DEFINE_integer(
        'max_sample_statvars', 40,
        'Soft cap on distinct StatVars in the sample (mandatory PVMap '
        'properties and place types are still covered).')
    flags.DEFINE_integer(
        'max_values_per_prop', 2,
        'Max representative values per high-cardinality constraint property '
        '(properties with <= 5 distinct values cover all values).')
    flags.DEFINE_integer(
        'max_dry_run_rows', 5000,
        'If a GCS source CSV exceeds this many rows, pre-sample (preserving '
        'distinct column values across the full file) before the dry-run '
        'trace.')
    flags.DEFINE_bool(
        'dry_run_only', False,
        'Only analyze coverage and print the report without writing files into '
        'the import directory.')
    flags.DEFINE_bool(
        'verify_twice', True,
        'Run statvar_imports_test.py twice on the import directory after '
        'generating files.')


def parse_svp_command(command: str) -> dict[str, str]:
    """Parses a stat_var_processor.py command string into {flag: value}."""
    tokens = shlex.split(command)
    args: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith('--'):
            body = tok[2:]
            if '=' in body:
                key, val = body.split('=', 1)
                args[key] = val
            elif i + 1 < len(tokens) and not tokens[i + 1].startswith('--'):
                args[body] = tokens[i + 1]
                i += 1
            else:
                args[body] = 'true'
        i += 1
    return args


def load_manifest_svp_specs(
    import_dir: str,
    import_name: str = '',
) -> list[dict]:
    """Loads stat_var_processor.py invocations from manifest.json.

    Returns a list of dicts:
      {
        'import_name': str,
        'spec': dict,
        'svp_commands': list[dict[str, str]],
      }
    """
    manifest_path = os.path.join(import_dir, 'manifest.json')
    if not os.path.isfile(manifest_path):
        raise FileNotFoundError(f'manifest.json not found in {import_dir}')
    with open(manifest_path, encoding='utf-8') as f:
        manifest = json.load(f)
    results = []
    for spec in manifest.get('import_specifications', []):
        name = spec.get('import_name', '')
        if import_name and name != import_name:
            continue
        svp_cmds = [
            parse_svp_command(cmd)
            for cmd in spec.get('scripts', [])
            if 'stat_var_processor.py' in cmd
        ]
        results.append({
            'import_name': name,
            'spec': spec,
            'svp_commands': svp_cmds,
        })
    return results


def _split_pvmap_files(pv_map_spec: str, import_dir: str) -> list[str]:
    """Resolves comma-separated pv_map entries (handling prefix:file syntax)."""
    paths = []
    for raw in str(pv_map_spec or '').split(','):
        entry = raw.strip()
        if not entry:
            continue
        if ':' in entry and not os.path.exists(os.path.join(import_dir, entry)):
            _, entry = entry.split(':', 1)
        full = entry if os.path.isabs(entry) else os.path.join(
            import_dir, entry)
        matched = glob.glob(full)
        paths.extend(sorted(matched) if matched else [full])
    return paths


def extract_pvmap_schema(pv_map_files: list[str]) -> dict:
    """Extracts schema properties and special directives from PVMap CSV files.

    Returns:
      {
        'properties': set[str],     # StatVar schema properties emitted
        'special_rules': set[str],  # e.g. '#ignore', '#Regex', '#Format', ...
        'has_ignore': bool,
      }
    """
    properties: set[str] = set()
    special_rules: set[str] = set()
    for path in pv_map_files:
        if not os.path.isfile(path):
            logging.warning(f'PVMap file not found: {path}')
            continue
        with open(path, encoding='utf-8-sig', errors='replace',
                  newline='') as f:
            reader = csv.reader(f)
            for row_idx, row in enumerate(reader):
                if not row:
                    continue
                first = row[0].strip()
                if not first or first.startswith('#'):
                    continue
                if row_idx == 0 and first.lower() in ('key', 'source',
                                                      'column'):
                    continue
                # PVMap rows are: key, prop1, val1, prop2, val2, ...
                for col_idx in range(1, len(row), 2):
                    prop = row[col_idx].strip()
                    if not prop:
                        continue
                    if prop.startswith('#'):
                        special_rules.add(prop)
                        continue
                    # Skip placeholder references like {Prop} or dynamic vars.
                    if prop.startswith('{') or prop.startswith('@'):
                        continue
                    if prop not in _NON_SCHEMA_PVMAP_PROPS:
                        properties.add(prop)
    return {
        'properties': properties,
        'special_rules': special_rules,
        'has_ignore': any(r.lower() == '#ignore' for r in special_rules),
    }


def classify_place_dcid(dcid: str) -> str:
    """Classifies a resolved place DCID into a coarse place type."""
    clean = str(dcid or '').strip().strip('"')
    for prefix in ('dcid:', 'dcs:'):
        if clean.startswith(prefix):
            clean = clean[len(prefix):]
    if not clean:
        return 'Unknown'
    if clean == 'Earth':
        return 'Planet'
    if clean.startswith('country/'):
        return 'Country'
    if clean.startswith('zip/'):
        return 'ZipCode'
    if clean.startswith('geoId/'):
        code = clean[len('geoId/'):]
        if code.isdigit():
            length = len(code)
            if length == 2:
                return 'USState'
            if length == 5:
                return 'USCounty'
            if length == 7:
                return 'USCity'
            if length == 11:
                return 'USCensusTract'
            if length == 12:
                return 'USCensusBlockGroup'
            return f'USGeoId_{length}'
        if code.startswith('sch'):
            return 'SchoolDistrict'
        if code.startswith('C'):
            return 'USCity'
        return f'geoId_{code[:3]}'
    if clean.startswith('nuts/'):
        code = clean[len('nuts/'):]
        return f'EurostatNUTS{max(0, len(code) - 2)}'
    if '/' in clean:
        return clean.split('/', 1)[0]
    return 'OtherPlace'


def _parse_input_row_ref(input_ref: str) -> tuple[str, int] | None:
    """Parses '#input' value '<filename>:<row>[:<col>]' into (basename, row)."""
    if not input_ref:
        return None
    clean = str(input_ref).strip().strip('"')
    # Match trailing :<row> or :<row>:<col>
    match = re.search(r':(\d+)(?::\d+)?$', clean)
    if not match:
        return None
    row_num = int(match.group(1))
    file_part = clean[:match.start()]
    return (os.path.basename(file_part), row_num)


def _classify_numeric_boundary(val: str) -> str | None:
    """Returns a boundary tag for 0, negative, or decimal values."""
    text = str(val or '').strip().strip('"')
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    if num == 0:
        return 'zero'
    if num < 0:
        return 'negative'
    if '.' in text and num != int(num):
        return 'decimal'
    return None


def select_exhaustive_sample_rows(
    row_observations: dict[int, list[dict]],
    statvar_pvs: dict[str, dict],
    target_pvmap_props: set[str] | None = None,
    non_emitting_rows: list[int] | None = None,
    max_rows: int = 80,
    max_statvars: int = 40,
    max_values_per_prop: int = 2,
) -> dict:
    """Selects a minimal set of source rows covering all schema & place types.

    Args:
      row_observations: mapping of 1-based source row number -> list of emitted
        SVObs dicts (keys: variableMeasured, observationAbout, observationDate,
        value, unit, scalingFactor, ...).
      statvar_pvs: mapping of StatVar DCID -> dict of StatVar PVs from
        _stat_vars.mcf.
      target_pvmap_props: optional set of schema properties extracted from the
        import's PVMap(s) for coverage reporting.
      non_emitting_rows: optional list of 1-based source row numbers that
        emitted no observations (e.g. #ignore or blank-value rows).
      max_rows: soft upper bound on selected data rows.
      max_statvars: soft upper bound on distinct StatVars (never drops
        mandatory PVMap property, place type, or core template targets).
      max_values_per_prop: max distinct values to target for high-cardinality
        constraint properties (properties with <= 5 distinct values cover all).

    Returns:
      {
        'selected_rows': list[int],  # sorted 1-based row numbers
        'coverage': {
          'pvmap_properties_total': int,
          'pvmap_properties_covered': int,
          'uncovered_pvmap_properties': list[str],
          'observed_properties_covered': list[str],
          'place_types_total': list[str],
          'place_types_covered': list[str],
          'distinct_statvars': int,
          'selected_row_count': int,
        },
      }
    """
    # Normalize StatVar DCID lookup (strip dcid:/dcs: prefix).
    norm_sv_pvs: dict[str, dict] = {}
    for dcid, pvs in statvar_pvs.items():
        clean = str(dcid).removeprefix('dcid:').removeprefix('dcs:')
        norm_sv_pvs[clean] = pvs

    # First pass: collect distinct values per constraint property, dates, and
    # place types across all traced observations.
    prop_all_values: dict[str, set[str]] = collections.defaultdict(set)
    all_place_types: set[str] = set()
    all_dates: set[str] = set()
    row_statvars: dict[int, set[str]] = {}

    for row_num, obs_list in row_observations.items():
        svs_for_row: set[str] = set()
        for obs in obs_list:
            sv = str(obs.get('variableMeasured', '')).strip().strip(
                '"').removeprefix('dcid:').removeprefix('dcs:')
            if sv:
                svs_for_row.add(sv)
                pvs = norm_sv_pvs.get(sv, {})
                for p, v in pvs.items():
                    if p not in _NON_SCHEMA_PVMAP_PROPS and not p.startswith(
                            '#'):
                        prop_all_values[p].add(str(v))
            place = obs.get('observationAbout', '')
            if place:
                all_place_types.add(classify_place_dcid(place))
            date = str(obs.get('observationDate', '')).strip().strip('"')
            if date:
                all_dates.add(date)
        row_statvars[row_num] = svs_for_row

    # Cap targeted values per property to avoid Cartesian explosion.
    prop_value_cap: dict[str, int] = {}
    for prop, vals in prop_all_values.items():
        prop_value_cap[prop] = len(vals) if len(
            vals) <= 5 else max_values_per_prop

    # Build per-row target sets.
    row_targets: dict[int, set[tuple]] = {}
    all_mandatory_targets: set[tuple] = set()
    for row_num, obs_list in row_observations.items():
        targets: set[tuple] = set()
        for obs in obs_list:
            sv = str(obs.get('variableMeasured', '')).strip().strip(
                '"').removeprefix('dcid:').removeprefix('dcs:')
            pvs = norm_sv_pvs.get(sv, {})
            tpl = tuple(
                str(pvs.get(tp, obs.get(tp, ''))) for tp in _TEMPLATE_PROPS)
            targets.add(('template', tpl))
            for p, v in pvs.items():
                if p in _NON_SCHEMA_PVMAP_PROPS or p.startswith('#'):
                    continue
                targets.add(('prop', p))
                targets.add(('prop_val', (p, str(v))))
            for obs_prop in ('unit', 'scalingFactor', 'measurementMethod',
                             'observationPeriod'):
                if obs.get(obs_prop):
                    targets.add(('prop', obs_prop))
            place = obs.get('observationAbout', '')
            if place:
                targets.add(('place_type', classify_place_dcid(place)))
            date = str(obs.get('observationDate', '')).strip().strip('"')
            if date:
                targets.add(('date', date))
            b_tag = _classify_numeric_boundary(obs.get('value', ''))
            if b_tag:
                targets.add(('boundary', b_tag))
        row_targets[row_num] = targets
        for t in targets:
            if t[0] in _MANDATORY_TARGET_KINDS:
                all_mandatory_targets.add(t)

    # Greedy set-cover loop.
    selected: list[int] = []
    selected_set: set[int] = set()
    selected_svs: set[str] = set()
    covered_targets: set[tuple] = set()
    covered_prop_vals_count: dict[str, int] = collections.defaultdict(int)
    covered_dates_count = 0
    max_target_dates = min(3, len(all_dates))

    def _effective_gain(row_num: int) -> tuple[int, int]:
        """Returns (mandatory_gain, total_weighted_gain) for row_num."""
        mandatory_gain = 0
        total_gain = 0
        for t in row_targets[row_num]:
            if t in covered_targets:
                continue
            kind, payload = t
            if kind == 'prop_val':
                prop = payload[0]
                if covered_prop_vals_count[prop] >= prop_value_cap.get(prop, 2):
                    continue
            elif kind == 'date':
                if covered_dates_count >= max_target_dates:
                    continue
            w = _TARGET_WEIGHTS.get(kind, 1)
            total_gain += w
            if kind in _MANDATORY_TARGET_KINDS:
                mandatory_gain += w
        return (mandatory_gain, total_gain)

    candidate_rows = sorted(row_targets.keys())
    while candidate_rows:
        best_row = None
        best_score = (0, 0, 0, 0)
        mandatory_remaining = bool(all_mandatory_targets - covered_targets)
        within_soft_budget = (len(selected) < max_rows and
                              len(selected_svs) < max_statvars)
        if not mandatory_remaining and not within_soft_budget:
            break
        for row_num in candidate_rows:
            if row_num in selected_set:
                continue
            m_gain, t_gain = _effective_gain(row_num)
            if t_gain <= 0:
                continue
            if not within_soft_budget and m_gain <= 0:
                continue
            new_svs = len(row_statvars[row_num] - selected_svs)
            # Maximize mandatory gain, then total gain, then prefer fewer new
            # StatVars, then earlier row number for determinism.
            score = (m_gain, t_gain, -new_svs, -row_num)
            if best_row is None or score > best_score:
                best_row = row_num
                best_score = score
        if best_row is None:
            break
        selected.append(best_row)
        selected_set.add(best_row)
        selected_svs.update(row_statvars[best_row])
        for t in row_targets[best_row]:
            if t not in covered_targets:
                covered_targets.add(t)
                if t[0] == 'prop_val':
                    covered_prop_vals_count[t[1][0]] += 1
                elif t[0] == 'date':
                    covered_dates_count += 1

    # Add up to 2 non-emitting rows (e.g. #ignore or blank-value rows) if room.
    for nr in (non_emitting_rows or [])[:2]:
        if nr not in selected_set and len(selected) < max_rows + 2:
            selected.append(nr)
            selected_set.add(nr)

    selected.sort()

    covered_props = sorted(t[1] for t in covered_targets if t[0] == 'prop')
    covered_place_types = sorted(
        t[1] for t in covered_targets if t[0] == 'place_type')
    pvmap_props = set(target_pvmap_props or ())
    uncovered_pvmap = sorted(pvmap_props - set(covered_props))
    return {
        'selected_rows': selected,
        'coverage': {
            'pvmap_properties_total': len(pvmap_props),
            'pvmap_properties_covered': len(pvmap_props) - len(uncovered_pvmap),
            'uncovered_pvmap_properties': uncovered_pvmap,
            'observed_properties_covered': covered_props,
            'place_types_total': sorted(all_place_types),
            'place_types_covered': covered_place_types,
            'distinct_statvars': len(selected_svs),
            'selected_row_count': len(selected),
        },
    }


def write_sampled_csv(
    src_csv: str,
    dst_csv: str,
    selected_rows: list[int],
    header_rows: int = 1,
):
    """Writes header rows + selected 1-based data rows from src_csv to dst_csv."""
    selected_set = set(selected_rows)
    os.makedirs(os.path.dirname(os.path.abspath(dst_csv)), exist_ok=True)
    with open(src_csv, encoding='utf-8-sig', errors='replace',
              newline='') as f_in:
        reader = csv.reader(f_in)
        with open(dst_csv, 'w', encoding='utf-8', newline='') as f_out:
            writer = csv.writer(f_out)
            for row_num, row in enumerate(reader, start=1):
                if row_num <= header_rows or row_num in selected_set:
                    writer.writerow(row)


def strip_autogenerated_header(mcf_path: str):
    """Removes '# Auto generated using command: ...' line 1 from an MCF file."""
    with open(mcf_path, encoding='utf-8') as f:
        lines = f.readlines()
    if lines and lines[0].startswith('# Auto generated'):
        lines = lines[1:]
        if lines and not lines[0].strip():
            lines = lines[1:]
        with open(mcf_path, 'w', encoding='utf-8') as f:
            f.writelines(lines)


def _get_header_rows(svp_args: dict[str, str], import_dir: str) -> int:
    """Reads header_rows from svp_args or config_file (default 1)."""
    if 'header_rows' in svp_args:
        try:
            return max(1, int(svp_args['header_rows']))
        except ValueError:
            pass
    cfg_spec = svp_args.get('config_file', '')
    if cfg_spec and not cfg_spec.strip().startswith('{'):
        cfg_files = []
        for entry in cfg_spec.split(','):
            entry = entry.strip()
            if not entry:
                continue
            full = entry if os.path.isabs(entry) else os.path.join(
                import_dir, entry)
            cfg_files.extend(file_util.file_get_matching(full))
        if cfg_files:
            cfg = file_util.file_load_py_dict(cfg_files)
            if 'header_rows' in cfg:
                try:
                    return max(1, int(cfg['header_rows']))
                except ValueError:
                    pass
    return 1


def _mint_readonly_token(token_file: str) -> str:
    """Mints an OAuth access token for sa-dev-datacommons-readonly via ADC."""
    if token_file and os.path.isfile(token_file):
        return token_file
    gcloud = _DEFAULT_GCLOUD_BIN if os.path.exists(
        _DEFAULT_GCLOUD_BIN) else 'gcloud'
    out_path = token_file or os.path.join(tempfile.gettempdir(),
                                          'dc_ro_tok.txt')
    cmd = [
        gcloud,
        'auth',
        'application-default',
        'print-access-token',
        f'--impersonate-service-account={_DEFAULT_READONLY_SA}',
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(res.stdout.strip())
    os.chmod(out_path, 0o600)
    return out_path


def _run_gcloud_storage(
    args: list[str],
    project: str,
    token_file: str,
) -> subprocess.CompletedProcess:
    gcloud = _DEFAULT_GCLOUD_BIN if os.path.exists(
        _DEFAULT_GCLOUD_BIN) else 'gcloud'
    env = dict(os.environ)
    # Prevent double-impersonation when active gcloud config sets an SA.
    env['CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT'] = ''
    cmd = [
        gcloud,
        'storage',
        *args,
        f'--project={project}',
        f'--access-token-file={token_file}',
    ]
    return subprocess.run(cmd,
                          check=False,
                          capture_output=True,
                          text=True,
                          env=env)


def fetch_gcs_latest_source_files(
    import_dir: str,
    import_name: str,
    dest_dir: str,
    input_pattern: str = '*.csv',
    gcs_bucket: str = _DEFAULT_GCS_BUCKET,
    gcs_project: str = _DEFAULT_GCS_PROJECT,
    token_file: str = '',
) -> list[str]:
    """Downloads matching source_files/ from the latest accepted GCS run."""
    rel_import_dir = os.path.relpath(os.path.abspath(import_dir), _REPO_DIR)
    base_uri = f'gs://{gcs_bucket}/{rel_import_dir}/{import_name}'
    tok = _mint_readonly_token(token_file)
    latest_res = _run_gcloud_storage(['cat', f'{base_uri}/latest_version.txt'],
                                     gcs_project, tok)
    if latest_res.returncode != 0 or not latest_res.stdout.strip():
        raise FileNotFoundError(
            f'No latest_version.txt at {base_uri}: {latest_res.stderr.strip()}')
    version = latest_res.stdout.strip().splitlines()[0].strip()
    source_prefix = f'{base_uri}/{version}/source_files/'
    ls_res = _run_gcloud_storage(['ls', '-r', source_prefix], gcs_project, tok)
    if ls_res.returncode != 0:
        raise FileNotFoundError(
            f'No source_files under {source_prefix}: {ls_res.stderr.strip()}')
    objects = [
        line.strip()
        for line in ls_res.stdout.splitlines()
        if line.strip().startswith('gs://') and not line.strip().endswith('/')
    ]
    # Filter BEFORE downloading so we never pull hundreds of raw JSONs/zips.
    base_pat = os.path.basename(input_pattern or '*.csv')
    candidates = [
        uri for uri in objects
        if '/counters/' not in uri and not uri.endswith('_counters.csv') and
        not uri.endswith('_pvmap.csv') and not uri.endswith('_metadata.csv')
    ]
    matched = [
        uri for uri in candidates
        if fnmatch.fnmatch(os.path.basename(uri), base_pat)
    ]
    selected_uris = matched[:3] if matched else [
        uri for uri in candidates if uri.lower().endswith('.csv')
    ][:3]

    downloaded = []
    os.makedirs(dest_dir, exist_ok=True)
    for uri in selected_uris:
        rel = uri[len(source_prefix):]
        local_path = os.path.join(dest_dir, rel)
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        cp_res = _run_gcloud_storage(['cp', uri, local_path], gcs_project, tok)
        if cp_res.returncode == 0:
            downloaded.append(local_path)
    return sorted(downloaded)


def presample_large_csv(
    src_csv: str,
    dst_csv: str,
    header_rows: int = 1,
    max_rows: int = 5000,
    max_uniques_per_col: int = 100,
) -> str:
    """Streams src_csv into a bounded pre-sample preserving unique cell values.

    Returns src_csv unchanged if it already has <= max_rows data rows.
    """
    seen_per_col: dict[int, set[str]] = collections.defaultdict(set)
    kept_rows: list[list[str]] = []
    headers: list[list[str]] = []
    total_data_rows = 0
    with open(src_csv, encoding='utf-8-sig', errors='replace', newline='') as f:
        reader = csv.reader(f)
        for row_num, row in enumerate(reader, start=1):
            if row_num <= header_rows:
                headers.append(row)
                continue
            total_data_rows += 1
            if len(kept_rows) < max_rows:
                is_novel = False
                for col_idx, cell in enumerate(row):
                    val = cell.strip()
                    if not val:
                        continue
                    seen = seen_per_col[col_idx]
                    if len(seen) < max_uniques_per_col and val not in seen:
                        seen.add(val)
                        is_novel = True
                if is_novel or total_data_rows <= 200 or total_data_rows % 50 == 0:
                    kept_rows.append(row)
    if total_data_rows <= max_rows:
        return src_csv
    os.makedirs(os.path.dirname(os.path.abspath(dst_csv)), exist_ok=True)
    with open(dst_csv, 'w', encoding='utf-8', newline='') as f_out:
        writer = csv.writer(f_out)
        writer.writerows(headers)
        writer.writerows(kept_rows)
    logging.info(f'Pre-sampled {src_csv} ({total_data_rows} data rows) -> '
                 f'{dst_csv} ({len(kept_rows)} data rows)')
    return dst_csv


def build_test_config_entry(
    import_name: str,
    svp_args: dict[str, str],
    sample_input_rel: str,
    output_stem: str,
    has_existing_statvar_mcf: bool,
) -> dict:
    """Builds a single statvar_test_config.json entry from manifest SVP args."""
    test_args = {}
    for k, v in svp_args.items():
        if k in _OMITTED_TEST_ARGS:
            continue
        if k == 'input_data':
            test_args['input_data'] = sample_input_rel
        elif k == 'output_path':
            test_args['output_path'] = f'output/{output_stem}'
        elif k == 'existing_statvar_mcf':
            test_args['existing_statvar_mcf'] = (
                'test_data/existing_stat_vars.mcf')
        else:
            test_args[k] = v
    if 'input_data' not in test_args:
        test_args['input_data'] = sample_input_rel
    if 'output_path' not in test_args:
        test_args['output_path'] = f'output/{output_stem}'
    if has_existing_statvar_mcf:
        test_args['existing_statvar_mcf'] = 'test_data/existing_stat_vars.mcf'

    safe_prefix = re.sub(r'[^A-Za-z0-9_]+', '_', import_name).strip('_')
    return {
        'test_name':
            f'Test_{safe_prefix}',
        'statvar_processor_args':
            test_args,
        'statvar_processor_outputs': [
            {
                'output_name': f'{safe_prefix}_output_csv',
                'output_file': f'output/{output_stem}.csv',
                'expected_output_file': f'test_data/{output_stem}.csv',
                'diff_config': {
                    'fingerprint_dcid': 1,
                },
            },
            {
                'output_name': f'{safe_prefix}_output_tmcf',
                'output_file': f'output/{output_stem}.tmcf',
                'expected_output_file': f'test_data/{output_stem}.tmcf',
            },
            {
                'output_name':
                    f'{safe_prefix}_output_stat_vars',
                'output_file':
                    f'output/{output_stem}_stat_vars.mcf',
                'expected_output_file':
                    (f'test_data/{output_stem}_stat_vars.mcf'),
            },
        ],
    }


def _trace_dry_run(
    import_dir: str,
    svp_args: dict[str, str],
    source_csv: str,
    work_dir: str,
) -> tuple[dict[int, list[dict]], dict[str, dict], list[int]]:
    """Runs stat_var_processor.py on source_csv with #input enabled."""
    dry_dir = os.path.join(work_dir, 'dry_run')
    os.makedirs(dry_dir, exist_ok=True)
    header_rows = _get_header_rows(svp_args, import_dir)

    # Determine output_columns including '#input'.
    output_cols = [
        'observationAbout',
        'observationDate',
        'observationPeriod',
        'variableMeasured',
        'value',
        'unit',
        'scalingFactor',
        'measurementMethod',
        '#input',
    ]
    override_cfg = dict(stat_var_test_runner._DEFAULT_TEST_PROCESSOR_CONFIG)
    override_cfg['output_columns'] = ','.join(output_cols)
    override_cfg['intermediate_dir'] = os.path.join(dry_dir, 'intermediate')
    override_cfg['output_counters'] = os.path.join(dry_dir, 'counters.csv')

    # Merge import's config_file if any.
    merged_cfg = {}
    cfg_spec = svp_args.get('config_file', '')
    if cfg_spec:
        if cfg_spec.strip().startswith('{'):
            merged_cfg.update(ast.literal_eval(cfg_spec.strip()))
        else:
            cfg_files = []
            for entry in cfg_spec.split(','):
                entry = entry.strip()
                if not entry:
                    continue
                full = entry if os.path.isabs(entry) else os.path.join(
                    import_dir, entry)
                cfg_files.extend(file_util.file_get_matching(full))
            if cfg_files:
                merged_cfg.update(file_util.file_load_py_dict(cfg_files))
    merged_cfg.update(override_cfg)
    merged_cfg['input_data'] = source_csv
    merged_cfg['output_path'] = os.path.join(dry_dir, 'out')
    if svp_args.get('places_resolved_csv'):
        pr_src = svp_args['places_resolved_csv']
        pr_full = pr_src if os.path.isabs(pr_src) else os.path.join(
            import_dir, pr_src)
        if os.path.isfile(pr_full):
            pr_copy = os.path.join(dry_dir, os.path.basename(pr_full))
            shutil.copyfile(pr_full, pr_copy)
            merged_cfg['places_resolved_csv'] = pr_copy
    merged_cfg.pop('existing_statvar_mcf', None)

    cfg_path = os.path.join(dry_dir, 'dry_run_config.py')
    with open(cfg_path, 'w', encoding='utf-8') as f:
        f.write(repr(merged_cfg))

    cmd = [
        sys.executable,
        os.path.join(_SCRIPT_DIR, 'stat_var_processor.py'),
        f'--config_file={cfg_path}',
        f'--input_data={source_csv}',
        f'--output_path={os.path.join(dry_dir, "out")}',
    ]
    if svp_args.get('pv_map'):
        cmd.append(f'--pv_map={svp_args["pv_map"]}')

    env = dict(os.environ)
    for k in stat_var_test_runner._API_KEY_ENV_VARS:
        env.pop(k, None)
    env['DC_HTTP_CACHE_DIR'] = override_cfg['intermediate_dir']
    env['TMPDIR'] = override_cfg['intermediate_dir']
    os.makedirs(override_cfg['intermediate_dir'], exist_ok=True)

    proc = subprocess.run(cmd,
                          cwd=import_dir,
                          env=env,
                          check=False,
                          capture_output=True,
                          text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f'Dry-run stat_var_processor failed (exit {proc.returncode}):\n'
            f'{proc.stderr[-1500:]}')

    sv_mcf = os.path.join(dry_dir, 'out_stat_vars.mcf')
    statvar_pvs = (mcf_file_util.load_mcf_nodes(sv_mcf)
                   if os.path.isfile(sv_mcf) else {})
    out_csv = os.path.join(dry_dir, 'out.csv')
    row_observations: dict[int, list[dict]] = collections.defaultdict(list)
    if os.path.isfile(out_csv):
        with open(out_csv, encoding='utf-8', errors='replace', newline='') as f:
            for obs in csv.DictReader(f):
                ref = _parse_input_row_ref(obs.get('#input', ''))
                if ref:
                    _, row_num = ref
                    row_observations[row_num].append(obs)

    # Identify non-emitting data rows (e.g. #ignore or blank-value rows).
    non_emitting: list[int] = []
    with open(source_csv, encoding='utf-8-sig', errors='replace',
              newline='') as f:
        for row_num, row in enumerate(csv.reader(f), start=1):
            if row_num <= header_rows:
                continue
            if row_num not in row_observations and any(c.strip() for c in row):
                non_emitting.append(row_num)
                if len(non_emitting) >= 5:
                    break
    return dict(row_observations), statvar_pvs, non_emitting


def _generate_existing_statvars_mcf(
    import_dir: str,
    svp_args: dict[str, str],
    sample_csv: str,
    stat_vars_cache: str,
    dst_mcf: str,
    work_dir: str,
):
    """Generates minimal existing_stat_vars.mcf for the sampled input."""
    if not os.path.isfile(stat_vars_cache):
        raise FileNotFoundError(
            f'Local existing_statvar_mcf cache not found: {stat_vars_cache}')
    ex_dir = os.path.join(work_dir, 'existing_sv')
    os.makedirs(ex_dir, exist_ok=True)
    runner = stat_var_test_runner.StatVarProcessorTestRunner(
        test_config=[{
            'test_name': 'Generate_Existing_StatVars',
            'statvar_processor_args': {
                **{
                    k: v for k, v in svp_args.items() if k not in _OMITTED_TEST_ARGS
                },
                'input_data': sample_csv,
                'existing_statvar_mcf': stat_vars_cache,
                'output_path': 'output/existing_sv',
            },
            'statvar_processor_config_override': {
                'output_only_new_statvars': False,
            },
        }],
        keep_temp_dir=True,
        quiet=True,
    )
    orig_cwd = os.getcwd()
    os.chdir(import_dir)
    try:
        status = runner.run_statvar_processor(runner.get_config()[0])
    finally:
        os.chdir(orig_cwd)
    try:
        if status.get('returncode') != 0:
            raise RuntimeError(
                f'Failed to generate existing_stat_vars.mcf: {status}')
        gen_mcf = os.path.join(status['output_dir'],
                               'existing_sv_stat_vars.mcf')
        if not os.path.isfile(gen_mcf):
            raise FileNotFoundError(
                f'Expected generated StatVar MCF not found: {gen_mcf}')
        os.makedirs(os.path.dirname(os.path.abspath(dst_mcf)), exist_ok=True)
        shutil.copyfile(gen_mcf, dst_mcf)
        strip_autogenerated_header(dst_mcf)
        os.chmod(dst_mcf, 0o644)
    finally:
        shutil.rmtree(runner._temp_dir_name, ignore_errors=True)


def generate_test_for_import(
    import_dir: str,
    import_name: str = '',
    source_input: str = '',
    existing_statvar_mcf_cache: str = '/tmp/stat_vars.mcf',
    gcs_bucket: str = _DEFAULT_GCS_BUCKET,
    gcs_project: str = _DEFAULT_GCS_PROJECT,
    gcs_access_token_file: str = '',
    max_sample_rows: int = 80,
    max_sample_statvars: int = 40,
    max_values_per_prop: int = 2,
    max_dry_run_rows: int = 5000,
    dry_run_only: bool = False,
    verify_twice: bool = True,
) -> dict:
    """Generates statvar_test_config.json and test_data/ for an import."""
    import_dir = os.path.abspath(import_dir)
    specs = load_manifest_svp_specs(import_dir, import_name=import_name)
    if not specs:
        raise ValueError(
            f'No import_specifications found in {import_dir}/manifest.json')
    spec_info = specs[0]
    spec_name = spec_info['import_name']
    svp_cmds = spec_info['svp_commands']
    if not svp_cmds:
        raise ValueError(
            f'No direct stat_var_processor.py command in {spec_name}')
    svp_args = svp_cmds[0]

    pvmap_files = _split_pvmap_files(svp_args.get('pv_map', ''), import_dir)
    pvmap_schema = extract_pvmap_schema(pvmap_files)
    header_rows = _get_header_rows(svp_args, import_dir)
    raw_stem = os.path.basename(svp_args.get('output_path', '').rstrip('/'))
    if raw_stem:
        slug = re.sub(r'_output$', '', raw_stem)
    else:
        slug = re.sub(r'[^a-z0-9]+', '_', spec_name.lower()).strip('_')

    with tempfile.TemporaryDirectory(prefix='gen_import_test_') as work_dir:
        if source_input:
            src_csv = os.path.abspath(source_input)
        else:
            gcs_dir = os.path.join(work_dir, 'gcs_source')
            downloaded = fetch_gcs_latest_source_files(
                import_dir,
                spec_name,
                gcs_dir,
                input_pattern=svp_args.get('input_data', '*.csv'),
                gcs_bucket=gcs_bucket,
                gcs_project=gcs_project,
                token_file=gcs_access_token_file,
            )
            csv_candidates = [
                f for f in downloaded if f.lower().endswith('.csv')
            ]
            if not csv_candidates:
                raise FileNotFoundError(
                    f'No CSV source files found in GCS for {spec_name}: '
                    f'{downloaded}')
            # Prefer a file matching --input_data basename pattern.
            input_pat = os.path.basename(svp_args.get('input_data', '*.csv'))
            matched = [
                f for f in csv_candidates
                if fnmatch.fnmatch(os.path.basename(f), input_pat)
            ]
            src_csv = matched[0] if matched else csv_candidates[0]

        trace_csv = presample_large_csv(
            src_csv,
            os.path.join(work_dir, 'presampled_' + os.path.basename(src_csv)),
            header_rows=header_rows,
            max_rows=max_dry_run_rows,
        )
        row_obs, sv_pvs, non_emitting = _trace_dry_run(import_dir, svp_args,
                                                       trace_csv, work_dir)
        selection = select_exhaustive_sample_rows(
            row_observations=row_obs,
            statvar_pvs=sv_pvs,
            target_pvmap_props=pvmap_schema['properties'],
            non_emitting_rows=non_emitting,
            max_rows=max_sample_rows,
            max_statvars=max_sample_statvars,
            max_values_per_prop=max_values_per_prop,
        )
        report = {
            'import_name': spec_name,
            'import_dir': import_dir,
            'source_csv': src_csv,
            'coverage': selection['coverage'],
            'special_rules': sorted(pvmap_schema['special_rules']),
        }
        if dry_run_only:
            return report

        sample_rel = f'test_data/{slug}_input.csv'
        sample_abs = os.path.join(import_dir, sample_rel)
        write_sampled_csv(trace_csv,
                          sample_abs,
                          selection['selected_rows'],
                          header_rows=header_rows)
        os.chmod(sample_abs, 0o644)

        has_existing_sv = 'existing_statvar_mcf' in svp_args
        if has_existing_sv:
            existing_dst = os.path.join(import_dir, 'test_data',
                                        'existing_stat_vars.mcf')
            _generate_existing_statvars_mcf(
                import_dir=import_dir,
                svp_args=svp_args,
                sample_csv=sample_abs,
                stat_vars_cache=existing_statvar_mcf_cache,
                dst_mcf=existing_dst,
                work_dir=work_dir,
            )

        output_stem = f'{slug}_output'
        entry = build_test_config_entry(
            import_name=spec_name,
            svp_args=svp_args,
            sample_input_rel=sample_rel,
            output_stem=output_stem,
            has_existing_statvar_mcf=has_existing_sv,
        )
        test_config_path = os.path.join(import_dir, 'statvar_test_config.json')
        with open(test_config_path, 'w', encoding='utf-8') as f:
            json.dump([entry], f, indent=2)
            f.write('\n')

        # Generate expected outputs with stat_var_test_runner.py.
        runner = stat_var_test_runner.StatVarProcessorTestRunner(
            test_config_file=test_config_path,
            keep_temp_dir=True,
            quiet=True,
        )
        try:
            gen_res = runner.run_tests()
            test_name = entry['test_name']
            out_dir = gen_res.get(test_name, {}).get('output_dir')
            if not out_dir or gen_res.get(test_name, {}).get('returncode') != 0:
                raise RuntimeError(
                    f'Expected output generation failed: {gen_res}')
            test_data_dir = os.path.join(import_dir, 'test_data')
            for fname in (f'{output_stem}.csv', f'{output_stem}.tmcf',
                          f'{output_stem}_stat_vars.mcf'):
                src_out = os.path.join(out_dir, fname)
                dst_out = os.path.join(test_data_dir, fname)
                shutil.copyfile(src_out, dst_out)
                if fname.endswith('.mcf'):
                    strip_autogenerated_header(dst_out)
                os.chmod(dst_out, 0o644)
        finally:
            shutil.rmtree(runner._temp_dir_name, ignore_errors=True)

        # Verify twice for determinism.
        if verify_twice:
            harness = os.path.join(_REPO_DIR, 'statvar_imports',
                                   'statvar_imports_test.py')
            for run_idx in range(2):
                ver = subprocess.run(
                    [sys.executable, harness, f'--test_root={import_dir}'],
                    cwd=_REPO_DIR,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                if ver.returncode != 0:
                    raise RuntimeError(
                        f'Verification run {run_idx + 1} failed:\n'
                        f'{ver.stdout}\n{ver.stderr}')
            report['verified_runs'] = 2

        report['test_config'] = test_config_path
        report['file_sizes_bytes'] = {
            fname: os.path.getsize(os.path.join(import_dir, 'test_data', fname))
            for fname in sorted(
                os.listdir(os.path.join(import_dir, 'test_data')))
            if os.path.isfile(os.path.join(import_dir, 'test_data', fname))
        }
        return report


def main(_):
    if not _FLAGS.import_dir:
        raise app.UsageError('--import_dir is required.')
    report = generate_test_for_import(
        import_dir=_FLAGS.import_dir,
        import_name=_FLAGS.import_name,
        source_input=_FLAGS.source_input,
        existing_statvar_mcf_cache=_FLAGS.existing_statvar_mcf_cache,
        gcs_bucket=_FLAGS.gcs_bucket,
        gcs_project=_FLAGS.gcs_project,
        gcs_access_token_file=_FLAGS.gcs_access_token_file,
        max_sample_rows=_FLAGS.max_sample_rows,
        max_sample_statvars=_FLAGS.max_sample_statvars,
        max_values_per_prop=_FLAGS.max_values_per_prop,
        max_dry_run_rows=_FLAGS.max_dry_run_rows,
        dry_run_only=_FLAGS.dry_run_only,
        verify_twice=_FLAGS.verify_twice,
    )
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    _define_flags()
    app.run(main)
