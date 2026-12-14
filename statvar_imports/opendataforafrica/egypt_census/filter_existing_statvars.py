# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Filters generated *_stat_vars.mcf files against a local existing_statvar_mcf."""

import argparse
import glob
import logging
import os
import re
import sys
import tempfile

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..'))
_UTIL_DIR = os.path.join(_REPO_ROOT, 'util')
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)
if _UTIL_DIR not in sys.path:
    sys.path.append(_UTIL_DIR)

from util import mcf_dict_util

_SINGLE_VALUED_SV_PROPS = frozenset(
    ('name', 'alternateName', 'measurementDenominator', 'description'))
_MULTI_QUOTED_RE = re.compile(r'"\s*,\s*"')
_UNEXPANDED_REF_RE = re.compile(r'\{@?[A-Za-z0-9_]+\}')
_KNOWN_NS_PREFIXES = ('dcid:', 'dcs:', 'schema:')


def _strip_inline_comment(val: str) -> str:
    """Strips trailing unquoted '#' comments from an MCF value."""
    in_quotes = False
    for idx, ch in enumerate(val):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == '#' and not in_quotes:
            return val[:idx]
    return val


def _clean_dcid_token(val: str) -> str:
    """Strips inline comments, outer quotes, and standard DCID prefixes."""
    cleaned = _strip_inline_comment(val).strip().strip('"').strip()
    for prefix in _KNOWN_NS_PREFIXES:
        if cleaned.startswith(prefix):
            return cleaned[len(prefix):].strip()
    return cleaned


def _resolve_canonical_dcid(cur_node: str | None,
                            cur_dcid: str | None) -> str | None:
    """Resolves a block's canonical DCID, letting dcid: override local Node:."""
    if cur_dcid:
        return cur_dcid
    if cur_node and not cur_node.startswith(
        ('l:', 'E:')) and '->' not in cur_node:
        return cur_node
    return None


def _node_dict_canonical_dcid(node_dict: dict) -> str | None:
    """Extracts a canonical DCID from an mcf_dict_util node dict.

    Delegates standard `Node: dcid:...` / `dcid:` extraction to
    `mcf_dict_util.get_dcid_node()`, while ensuring an explicit `dcid:` property
    overrides local/alias `Node:` names and stripping surrounding quotes or
    inline comments that `mcf_dict_util.get_dcid_node()` preserves verbatim.
    """
    if 'dcid' in node_dict:
        dcid_ns = node_dict['dcid'].get('namespace', '')
        dcid_val = node_dict['dcid'].get('value', '')
        raw_dcid = f'{dcid_ns}:{dcid_val}' if dcid_ns else dcid_val
        cleaned = _clean_dcid_token(raw_dcid)
        if cleaned:
            return cleaned
    util_dcid = _clean_dcid_token(mcf_dict_util.get_dcid_node(node_dict))
    if util_dcid:
        return util_dcid
    if 'Node' in node_dict:
        node_ns = node_dict['Node'].get('namespace', '')
        node_val = node_dict['Node'].get('value', '')
        raw_node = f'{node_ns}:{node_val}' if node_ns else node_val
        return _resolve_canonical_dcid(_clean_dcid_token(raw_node), None)
    return None


# NOTE: Streaming extraction is used here instead of
# `mcf_dict_util.mcf_file_to_dict_list()` because the global KG `stat_vars.mcf`
# (~90 MB, >180k nodes) contains URLs and colons inside quoted `description:` /
# `name:` strings (which trigger thousands of warnings under `mcf_dict_util.py`
# Caveats and allocate ~1 GB of OrderedDicts when only `Node:`/`dcid:` IDs are
# needed), and `mcf_dict_util.get_dcid_node()` does not strip quotes/inline
# comments or handle unprefixed/`schema:` `Node:` headers.
def load_existing_dcids(mcf_path: str) -> set[str]:
    """Extracts all defined node DCIDs from an MCF file."""
    if not os.path.isfile(mcf_path):
        raise FileNotFoundError(f'Existing StatVar MCF not found: {mcf_path}')
    dcids: set[str] = set()
    cur_node: str | None = None
    cur_dcid: str | None = None
    with open(mcf_path, encoding='utf-8') as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith('#'):
                continue
            if line.startswith('Node:'):
                canonical_dcid = _resolve_canonical_dcid(cur_node, cur_dcid)
                if canonical_dcid:
                    dcids.add(canonical_dcid)
                cur_node = _clean_dcid_token(line.split(':', 1)[1])
                cur_dcid = None
            elif line.startswith('dcid:'):
                cur_dcid = _clean_dcid_token(line.split(':', 1)[1])
        canonical_dcid = _resolve_canonical_dcid(cur_node, cur_dcid)
        if canonical_dcid:
            dcids.add(canonical_dcid)
    dcids.discard('')
    return dcids


# NOTE: Why these StatVar MCF syntax checks cannot be expressed in
# `validation_config.json`:
#   `validation_config.json` evaluates post-`genmcf` pipeline outputs
#   (`summary_report.csv`, differ metrics, and `MISSING_REFS_COUNT` /
#   `LINT_ERROR_COUNT` counters) and provides no validator capable of
#   inspecting raw per-StatVar MCF blocks in `output/*_stat_vars.mcf` for
#   repeated single-valued property lines (`name:`, `alternateName:`,
#   `measurementDenominator:`, `description:`), comma-joined multi-quoted
#   values from PVMap double-expansion regressions, or unexpanded `{@Ref}`
#   template tokens before `genmcf` merges/ingests them.
#   Validation also runs on raw block lines before `mcf_dict_util.mcf_to_dict_list`
#   because `mcf_dict_util.py` stores each node as an OrderedDict that silently
#   overwrites repeated keys (see `util/mcf_dict_util.py` Caveats).
def _validate_statvar_block(canonical_dcid: str | None, raw_block: str,
                            mcf_path: str) -> None:
    """Rejects duplicated or unexpanded metadata in a kept StatVar block."""
    seen_props: set[str] = set()
    node_label = canonical_dcid or '<unknown>'
    for raw_line in raw_block.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#') or ':' not in stripped:
            continue
        prop, raw_val = stripped.split(':', 1)
        prop = prop.strip()
        if prop not in _SINGLE_VALUED_SV_PROPS:
            continue
        val = _strip_inline_comment(raw_val).strip()
        if prop in seen_props:
            raise ValueError(
                f'{mcf_path}: StatVar {node_label} has repeated {prop}: property'
            )
        seen_props.add(prop)
        if _MULTI_QUOTED_RE.search(val):
            raise ValueError(
                f'{mcf_path}: StatVar {node_label} has multi-valued {prop}: {val}'
            )
        if prop == 'measurementDenominator' and ',' in val:
            raise ValueError(
                f'{mcf_path}: StatVar {node_label} has multi-valued '
                f'measurementDenominator: {val}')
        if _UNEXPANDED_REF_RE.search(val):
            raise ValueError(
                f'{mcf_path}: StatVar {node_label} has unexpanded placeholder '
                f'in {prop}: {val}')


def _repair_quoted_colon_values(node_dict: dict, raw_block: str) -> None:
    """Restores quoted string values split by mcf_dict_util on internal colons.

    `util/mcf_dict_util.py` (Caveats) splits lines containing a second ':'
    inside double-quoted strings (e.g. `name: "Number of persons: 1 to 4..."`)
    into namespace/value parts, dropping spaces around the colon on writeback.
    """
    raw_props: dict[str, str] = {}
    for raw_line in raw_block.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#') or ':' not in stripped:
            continue
        prop, raw_val = stripped.split(':', 1)
        val = raw_val.strip()
        if val.startswith('"'):
            raw_props[prop.strip()] = val
    for prop, prop_info in node_dict.items():
        if isinstance(prop_info, dict) and prop in raw_props:
            if prop_info.get('namespace', '').startswith('"'):
                prop_info['namespace'] = ''
                prop_info['value'] = raw_props[prop]


def filter_statvar_mcf_file(mcf_path: str,
                            existing_dcids: set[str]) -> tuple[int, int]:
    """Retains only MCF node blocks not present in existing_dcids; removes empty MCFs.

    Uses `util/mcf_dict_util.py` (`mcf_to_dict_list`, `get_dcid_node`,
    `drop_nodes`, `dict_list_to_mcf_str`) to parse, filter, and serialize the
    per-table generated StatVar MCF blocks.
    """
    with open(mcf_path, encoding='utf-8') as f:
        raw_text = f.read().strip()
    if not raw_text:
        os.remove(mcf_path)
        return (0, 0)

    normalized_text = re.sub(r'\n{3,}', '\n\n', raw_text)
    raw_blocks = normalized_text.split('\n\n')
    node_list = mcf_dict_util.mcf_to_dict_list(normalized_text)

    total_nodes = 0
    candidate_drop_keys: list[tuple[str, str]] = []
    kept_non_util_indices: set[int] = set()
    kept_util_keys: set[str] = set()
    for idx, (raw_block, node_dict) in enumerate(zip(raw_blocks, node_list)):
        if 'Node' not in node_dict:
            continue
        total_nodes += 1
        canonical_dcid = _node_dict_canonical_dcid(node_dict)
        util_key = mcf_dict_util.get_dcid_node(node_dict)
        if canonical_dcid and canonical_dcid in existing_dcids:
            if util_key and util_key == canonical_dcid:
                candidate_drop_keys.append((util_key, canonical_dcid))
            continue
        _validate_statvar_block(canonical_dcid, raw_block, mcf_path)
        _repair_quoted_colon_values(node_dict, raw_block)
        kept_non_util_indices.add(idx)
        if util_key:
            kept_util_keys.add(util_key)

    # Filter through mcf_dict_util.drop_nodes only for exact, unaliased dcid
    # keys that do not collide with any kept node's Node: label, while dropping
    # aliased or non-dcid-prefixed existing nodes directly via index filtering.
    drop_util_keys = {
        util_key for util_key, _ in candidate_drop_keys
        if util_key not in kept_util_keys
    }
    filtered_candidates = [
        node_dict for idx, node_dict in enumerate(node_list)
        if 'Node' not in node_dict or idx in kept_non_util_indices or
        mcf_dict_util.get_dcid_node(node_dict) in drop_util_keys
    ]
    kept_nodes = mcf_dict_util.drop_nodes(filtered_candidates,
                                          list(drop_util_keys))
    kept_count = sum(1 for node_dict in kept_nodes if 'Node' in node_dict)
    dropped_count = total_nodes - kept_count

    if kept_count == 0:
        os.remove(mcf_path)
        return (0, dropped_count)

    mcf_output = mcf_dict_util.dict_list_to_mcf_str(kept_nodes)
    out_dir = os.path.dirname(os.path.abspath(mcf_path))
    fd, tmp_path = tempfile.mkstemp(dir=out_dir, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as out_f:
            out_f.write(mcf_output)
        os.replace(tmp_path, mcf_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    return (kept_count, dropped_count)


def filter_statvar_mcf_dir(statvar_mcf_dir: str,
                           existing_statvar_mcf: str) -> None:
    """Filters all *_stat_vars.mcf files in statvar_mcf_dir against existing_statvar_mcf."""
    if not os.path.isdir(statvar_mcf_dir):
        raise FileNotFoundError(
            f'StatVar MCF directory not found: {statvar_mcf_dir}')
    existing_dcids = load_existing_dcids(existing_statvar_mcf)
    pattern = os.path.join(statvar_mcf_dir, '*_stat_vars.mcf')
    mcf_files = sorted(glob.glob(pattern))
    total_kept = 0
    total_dropped = 0
    for mcf_file in mcf_files:
        kept, dropped = filter_statvar_mcf_file(mcf_file, existing_dcids)
        total_kept += kept
        total_dropped += dropped
        logging.info('Filtered %s: kept=%d new StatVars, dropped=%d existing',
                     mcf_file, kept, dropped)
    logging.info(
        'Completed filtering %d files against %d existing StatVars (kept=%d, dropped=%d)',
        len(mcf_files), len(existing_dcids), total_kept, total_dropped)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(message)s',
    )
    parser = argparse.ArgumentParser(
        description=
        'Filter generated *_stat_vars.mcf files against existing_statvar_mcf.')
    parser.add_argument(
        '--statvar_mcf_dir',
        default=os.path.join(_MODULE_DIR, 'output'),
        help='Directory containing *_stat_vars.mcf files (default: output)',
    )
    parser.add_argument(
        '--existing_statvar_mcf',
        required=True,
        help='Path to local existing_statvar_mcf file',
    )
    args = parser.parse_args()
    filter_statvar_mcf_dir(args.statvar_mcf_dir, args.existing_statvar_mcf)


if __name__ == '__main__':
    main()
