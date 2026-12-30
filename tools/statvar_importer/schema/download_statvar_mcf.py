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
"""Script to download StatisticalVariable MCF from Data Commons v2/node API.

Downloads all StatisticalVariable nodes and their outgoing edges (including name
and description) using the Data Commons v2/node API, checks for conflicting
definitions across provenances without merging, validates nodes via
schema_checker.py, and writes the resulting MCF file locally and optionally to
GCS.

Usage:
  python3 tools/statvar_importer/schema/download_statvar_mcf.py \
      --statvar_output_mcf=stat_vars.mcf
"""

from collections import OrderedDict
import os
import sys
from typing import Any, Optional

from absl import app
from absl import flags
from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(_REPO_DIR)
sys.path.append(os.path.join(_REPO_DIR, 'util'))

import counters as counters_lib
import dc_api_wrapper
import file_util
import mcf_diff
import mcf_file_util
import schema_checker
import statvar_utils

_FLAGS = flags.FLAGS

# Default internal KG properties to exclude from downloaded StatisticalVariable
# MCF nodes because they represent serving/grouping metadata rather than schema.
_DEFAULT_IGNORE_PROPERTIES = [
    'provenance',
    'memberOf',
    'member',
    'relevantVariable',
    'statVarGroup',
    'isProvisional',
    'definition',
    'keyString',
]

_DEFAULT_URL_ALLOWLIST = os.path.join(_SCRIPT_DIR, 'urls_allowlist.csv')
_DEFAULT_SPELL_ALLOWLIST = os.path.join(_SCRIPT_DIR, 'words_allowlist.txt')


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'statvar_output_mcf',
        'stat_vars.mcf',
        'Output MCF file path for downloaded StatisticalVariable definitions.',
    )
    flags.DEFINE_string(
        'gcs_output',
        '',
        'Optional GCS file path to copy the downloaded StatisticalVariable MCF'
        ' to (e.g. gs://unresolved_mcf/scripts/statvar/stat_vars.mcf).',
    )
    flags.DEFINE_list(
        'statvar_dcids',
        [],
        'Optional comma-separated list of StatisticalVariable DCIDs to'
        ' download. If empty, downloads all StatisticalVariable DCIDs via'
        ' v2/node API.',
    )
    flags.DEFINE_string(
        'statvar_dcids_file',
        '',
        'Optional file path containing StatisticalVariable DCIDs to download '
        '(one DCID per line).',
    )
    flags.DEFINE_list(
        'ignore_provenances',
        ['dc/base/ExperimentalStatVars'],
        'List of provenance DCIDs to ignore when downloading'
        ' StatisticalVariables.',
    )
    flags.DEFINE_list(
        'ignore_properties',
        list(_DEFAULT_IGNORE_PROPERTIES),
        'List of internal KG properties to exclude from output'
        ' StatisticalVariable MCF nodes.',
    )
    flags.DEFINE_bool(
        'skip_schemaless',
        True,
        'Whether to skip schemaless StatisticalVariables.',
    )
    flags.DEFINE_list(
        'ignore_statvars_with_pvs',
        ['populationType:Allele'],
        'List of property:value pairs; StatisticalVariables matching any of'
        ' these are skipped.',
    )
    flags.DEFINE_bool(
        'run_schema_check',
        False,
        'Whether to run spell and URL sanity checks via schema_checker.',
    )
    flags.DEFINE_string(
        'error_nodes_mcf',
        '',
        'Optional MCF file to emit StatisticalVariable nodes that had errors'
        ' or provenance conflicts.',
    )
    flags.DEFINE_string(
        'provisional_schema_mcf',
        '',
        'Optional MCF file to emit provisional schema nodes for missing'
        ' references.',
    )
    flags.DEFINE_bool(
        'check_statvar_refs',
        False,
        'Whether to verify that all referenced property, value, and unit DCIDs'
        ' in StatisticalVariable nodes are defined in the schema.',
    )
    flags.DEFINE_bool(
        'check_url',
        False,
        'Whether to check URLs in StatisticalVariable MCF nodes.',
    )
    flags.DEFINE_bool(
        'spell_check',
        True,
        'Whether to run spell checks when --run_schema_check is enabled.',
    )
    flags.DEFINE_string(
        'url_allowlist',
        _DEFAULT_URL_ALLOWLIST,
        'File with list of URLs allowed during URL checks.',
    )
    flags.DEFINE_string(
        'spell_allowlist',
        _DEFAULT_SPELL_ALLOWLIST,
        'File with words allowed during spell checks.',
    )
    flags.DEFINE_integer(
        'dc_api_batch_size',
        500,
        'Number of StatisticalVariable DCIDs to fetch per v2/node batch'
        ' request.',
    )
    flags.DEFINE_integer(
        'max_workers',
        int(os.environ.get('DC_API_MAX_WORKERS', '10')),
        'Maximum number of parallel worker threads when fetching '
        'StatisticalVariable definitions in batches (set to 1 for'
        ' single-threaded).',
    )


_DEFAULT_CONFIG = {
    'dc_api_batch_size': 500,
    'dc_api_max_retries': 3,
    'dc_api_retries': 3,
    'dc_api_retry_secs': 5,
    'dc_api_use_cache': False,
    'dc_api_max_workers': int(os.environ.get('DC_API_MAX_WORKERS', '10')),
    'max_workers': int(os.environ.get('DC_API_MAX_WORKERS', '10')),
    'ignore_provenances': ['dc/base/ExperimentalStatVars'],
    'ignore_properties': list(_DEFAULT_IGNORE_PROPERTIES),
    'skip_schemaless': True,
    'ignore_statvars_with_pvs': ['populationType:Allele'],
    'run_schema_check': False,
    'check_statvar_refs': False,
    'check_url': False,
    'spell_check': True,
    'url_allowlist': _DEFAULT_URL_ALLOWLIST,
    'spell_allowlist': _DEFAULT_SPELL_ALLOWLIST,
    'error_nodes_mcf': '',
    'provisional_schema_mcf': '',
    'schemaless_statvar_comment_undefined_pvs': False,
}

# ---------------------------------------------------------------------------
# Configuration & DCID Discovery
# ---------------------------------------------------------------------------


def get_default_config() -> dict[str, Any]:
    """Returns default configuration dictionary merged with parsed flag values."""
    cfg = dict(_DEFAULT_CONFIG)
    if _FLAGS.is_parsed():
        for flag_name, is_list in (
            ('ignore_provenances', True),
            ('ignore_properties', True),
            ('skip_schemaless', False),
            ('ignore_statvars_with_pvs', True),
            ('run_schema_check', False),
            ('dc_api_batch_size', False),
            ('max_workers', False),
            ('check_statvar_refs', False),
            ('check_url', False),
            ('spell_check', False),
            ('url_allowlist', False),
            ('spell_allowlist', False),
            ('error_nodes_mcf', False),
            ('provisional_schema_mcf', False),
        ):
            if flag_name in _FLAGS:
                val = getattr(_FLAGS, flag_name)
                cfg[flag_name] = list(val) if is_list else val
        if 'max_workers' in _FLAGS:
            cfg['dc_api_max_workers'] = _FLAGS.max_workers
    return cfg


def load_statvar_dcids_from_file(filepath: str) -> list[str]:
    """Loads StatisticalVariable DCIDs from a file using file_util.file_load_csv_dict."""
    if not filepath:
        return []
    csv_dict = file_util.file_load_csv_dict(filepath)
    dcids = {
        mcf_file_util.strip_namespace(
            mcf_file_util.strip_namespace(str(k).strip()))
        for k in csv_dict.keys()
        if str(k).strip() and not str(k).strip().startswith('#')
    }
    return sorted(d for d in dcids if d)


def download_statvar_dcids(
    config: dict[str, Any],
    counters: counters_lib.Counters,
    client: Any = None,
) -> list[str]:
    """Downloads all StatisticalVariable DCIDs using the Data Commons v2/node API.

    Queries `<-typeOf` on `StatisticalVariable` via `dc_api_wrapper` (which
    automatically paginates using `nextToken`) and skips edges from ignored
    provenances.

    Args:
      config: Configuration dictionary.
      counters: Counters object to track API calls and node counts.
      client: Optional DataCommonsClient instance (used for testing/injection).

    Returns:
      Sorted list of unique StatisticalVariable DCIDs.
    """
    if client is None:
        client = dc_api_wrapper.get_datacommons_client(config)

    ignore_provs: set[str] = set(config.get('ignore_provenances', []))
    statvar_dcids: set[str] = set()

    fetch_args = {
        'node_dcids': ['StatisticalVariable'],
        'expression': '<-typeOf',
        'all_pages': False,
    }
    response = dc_api_wrapper.dc_api_wrapper(
        function=client.node.fetch,
        args=fetch_args,
        retries=config.get('dc_api_max_retries', 3),
        retry_secs=config.get('dc_api_retry_secs', 5),
        use_cache=config.get('dc_api_use_cache', False),
    )
    if not response:
        logging.error(
            'Empty response from v2/node when downloading StatisticalVariable DCIDs.'
        )
        return []

    resp_dict = (response.to_dict()
                 if hasattr(response, 'to_dict') else response)
    data = resp_dict.get('data', resp_dict)
    nodes = (data.get('StatisticalVariable',
                      {}).get('arcs', {}).get('typeOf', {}).get('nodes', []))
    for node in nodes:
        dcid = node.get('dcid') or node.get('value')
        if not dcid:
            continue
        prov = node.get('provenanceId', '')
        if prov and prov in ignore_provs:
            counters.add_counter('statvar-dcids-ignored-provenance', 1, dcid)
            continue
        statvar_dcids.add(dcid)

    counters.set_counter('statvar-dcids-fetched', len(statvar_dcids))
    logging.info('Downloaded %d StatisticalVariable DCIDs.', len(statvar_dcids))
    return sorted(statvar_dcids)


# ---------------------------------------------------------------------------
# Per-Provenance Construction, Conflict Detection & Filtering
# ---------------------------------------------------------------------------


def _build_statvar_nodes_by_provenance(
    dcid: str,
    arcs: dict[str, Any],
    ignore_provs: set[str],
    ignore_props: set[str],
    counters: Optional[counters_lib.Counters] = None,
) -> Optional[dict[str, dict[str, str]]]:
    """Builds complete StatisticalVariable MCF definitions keyed by provenance."""
    node_dcid = mcf_file_util.add_namespace(mcf_file_util.strip_namespace(dcid))
    prov_raw_nodes: dict[str, dict[str, str]] = {}

    # Group outgoing property-value edges by their source provenanceId.
    for prop, arc_obj in arcs.items():
        if prop in ignore_props or not isinstance(arc_obj, dict):
            continue
        edge_nodes = arc_obj.get('nodes', [])
        if not edge_nodes:
            continue
        for edge in edge_nodes:
            if not isinstance(edge, dict):
                continue
            prov = edge.get('provenanceId', '')
            if prov and prov in ignore_provs:
                continue
            has_dcid = bool(edge.get('dcid'))
            raw_val = edge.get('dcid') or edge.get('value') or ''
            raw_val = str(raw_val).strip()
            if not raw_val:
                continue
            formatted_val = mcf_file_util.format_mcf_edge_value(
                prop, raw_val, has_dcid)
            if not formatted_val:
                continue
            raw_node = prov_raw_nodes.setdefault(
                prov,
                OrderedDict({
                    'Node': node_dcid,
                    'typeOf': 'dcid:StatisticalVariable',
                }),
            )
            mcf_file_util.add_pv_to_node(
                prop,
                formatted_val,
                raw_node,
                append_value=True,
                normalize=False,
            )

    if not prov_raw_nodes:
        if counters:
            counters.add_counter('statvar-skipped-ignored-provenance', 1)
        return None

    # Reconcile constraintProperties and canonicalize property order per provenance.
    prov_nodes: dict[str, dict[str, str]] = {}
    for prov, raw_node in prov_raw_nodes.items():
        statvar_utils.reconcile_constraint_properties(dcid,
                                                      raw_node,
                                                      counters=counters)
        prov_nodes[prov] = statvar_utils.order_statvar_node(raw_node, dcid=dcid)

    return prov_nodes


def _merge_statvar_provenance_nodes(
    dcid: str,
    prov_nodes: dict[str, dict[str, str]],
    ignore_props: set[str],
    counters: Optional[counters_lib.Counters] = None,
    conflict_error_nodes: Optional[dict[str, dict[str, str]]] = None,
    conflict_errors: Optional[list[dict[str, Any]]] = None,
) -> Optional[dict[str, str]]:
    """Merges per-provenance StatVar nodes or drops all provenances on conflict.

    Compares each secondary provenance node against the primary provenance node
    using `mcf_diff.diff_mcf_node_pvs` (ignoring text and metadata properties)
    and `mcf_file_util.add_mcf_node`. If any provenance disagrees on defining
    PVs, records every provenance's node in `conflict_error_nodes` and returns
    None.
    """
    sorted_provs = sorted(prov_nodes.keys())
    primary_prov = sorted_provs[0]
    primary_node = prov_nodes[primary_prov]
    node_key = primary_node.get('Node', mcf_file_util.add_namespace(dcid))
    merged_nodes: dict[str, dict[str, str]] = {}
    mcf_file_util.add_mcf_node(primary_node, merged_nodes, counters=counters)

    if len(sorted_provs) <= 1:
        return merged_nodes.get(node_key, primary_node)

    if counters:
        counters.add_counter('statvar-multi-provenance-nodes', 1)

    diff_config = {
        'ignore_property':
            sorted(
                set(mcf_file_util._STATVAR_DCID_IGNORE_PROPS)  # pylint: disable=protected-access
                | set(mcf_file_util.TEXT_PROPS) | ignore_props),
    }
    has_node_conflict = False
    conflict_messages: list[str] = []

    for other_prov in sorted_provs[1:]:
        other_node = prov_nodes[other_prov]
        has_diff, diff_str, pvs_added, pvs_deleted, pvs_modified = (
            mcf_diff.diff_mcf_node_pvs(
                primary_node,
                other_node,
                config=diff_config,
            ))
        can_merge = mcf_file_util.add_mcf_node(
            other_node,
            merged_nodes,
            counters=counters,
        )
        if has_diff or not can_merge:
            has_node_conflict = True
            conflicting_props = sorted(pvs_added | pvs_deleted | pvs_modified)
            msg = (f'Conflicting StatisticalVariable definition for {dcid} '
                   f'between provenances {primary_prov} and {other_prov} on '
                   f'non-text properties {conflicting_props}')
            conflict_messages.append(msg)
            logging.error('%s:\n%s', msg, diff_str)
            if counters:
                counters.add_counter(
                    'statvar-reconciled-conflicting-props',
                    max(1, len(conflicting_props)),
                    dcid,
                )
                for prop in conflicting_props:
                    counters.add_counter(f'statvar-reconciled-conflict-{prop}',
                                         1, dcid)
            if conflict_errors is not None:
                conflict_errors.append({
                    'dcid': dcid,
                    'check': 'PROVENANCE_CONFLICT',
                    'property': ','.join(conflicting_props) or 'provenance',
                    'error': msg,
                })

    # If any provenance conflicted, drop the StatisticalVariable and record
    # every provenance's individual MCF definition for inspection.
    if has_node_conflict:
        if counters:
            counters.add_counter('error-statvar-provenance-conflict', 1, dcid)
            counters.add_counter('statvar-dropped-provenance-conflict', 1, dcid)
        if conflict_error_nodes is not None:
            summary_msg = '; '.join(conflict_messages) or (
                f'Conflicting StatisticalVariable definitions across '
                f'provenances for {dcid}')
            for idx, prov in enumerate(sorted_provs):
                prov_copy = OrderedDict()
                mcf_file_util.add_comment_to_node(
                    f'# Error [PROVENANCE_CONFLICT] provenance ({prov}): {summary_msg}',
                    prov_copy,
                )
                for k, v in prov_nodes[prov].items():
                    prov_copy[k] = v
                err_key = dcid if idx == 0 else f'{dcid}#prov_{prov}'
                conflict_error_nodes[err_key] = prov_copy
        return None

    return merged_nodes.get(node_key, primary_node)


def _should_skip_statvar_node(
    dcid: str,
    node: dict[str, str],
    config: dict[str, Any],
    counters: Optional[counters_lib.Counters] = None,
) -> bool:
    """Returns True if the StatVar matches ignored PV filters or is schemaless."""
    # 1. Filter out StatVars matching ignore_statvars_with_pvs (e.g. populationType:Allele).
    ignore_pvs = config.get('ignore_statvars_with_pvs',
                            ['populationType:Allele'])
    if ignore_pvs:
        filtered = mcf_file_util.filter_mcf_nodes(
            {dcid: node},
            ignore_nodes_with_pv=ignore_pvs,
        )
        if not filtered:
            if counters:
                counters.add_counter('statvar-skipped-ignored-pv', 1, dcid)
                if (mcf_file_util.strip_namespace(node.get(
                        'populationType', '')) == 'Allele'):
                    counters.add_counter('statvar-skipped-allele', 1, dcid)
            return True

    # 2. Filter out schemaless StatVars if configured.
    if config.get('skip_schemaless',
                  True) and statvar_utils.is_schemaless_statvar(dcid, node):
        if counters:
            counters.add_counter('statvar-skipped-schemaless', 1, dcid)
        return True

    return False


def extract_statvar_arcs(
    dcid: str,
    arcs: dict[str, Any],
    config: dict[str, Any],
    counters: Optional[counters_lib.Counters] = None,
    conflict_error_nodes: Optional[dict[str, dict[str, str]]] = None,
    conflict_errors: Optional[list[dict[str, Any]]] = None,
) -> Optional[dict[str, str]]:
    """Extracts and validates a StatisticalVariable definition across provenances.

    Builds the complete StatisticalVariable definition per provenance and merges
    across provenances using `_merge_statvar_provenance_nodes`:
      - If any non-text property conflicts across provenances, logs an error,
        records all provenance definitions for `--error_nodes_mcf`, and returns
        None (dropping the conflicting StatVar from `stat_vars.mcf`).
      - If all provenances agree on non-text properties, retains merged text
        properties, deduplicates names (keeping the shortest in 'name' and
        moving the rest to 'alternateName'), and returns the canonical MCF node.

    Args:
      dcid: The StatisticalVariable DCID.
      arcs: Dictionary of outgoing property -> {'nodes': [...]} from v2/node.
      config: Configuration dictionary.
      counters: Optional Counters instance.
      conflict_error_nodes: Optional dict to populate with dropped conflict nodes.
      conflict_errors: Optional list to populate with conflict error dicts.

    Returns:
      MCF node dictionary ready for `mcf_file_util.write_mcf_nodes`, or None if
      the node is skipped or dropped due to a provenance conflict.
    """
    if not arcs:
        if counters:
            counters.add_counter('statvar-skipped-empty-arcs', 1)
        return None

    ignore_provs: set[str] = set(config.get('ignore_provenances', []))
    ignore_props: set[str] = set(config.get('ignore_properties', []))

    prov_nodes = _build_statvar_nodes_by_provenance(
        dcid=dcid,
        arcs=arcs,
        ignore_provs=ignore_provs,
        ignore_props=ignore_props,
        counters=counters,
    )
    if not prov_nodes:
        return None

    final_node = _merge_statvar_provenance_nodes(
        dcid=dcid,
        prov_nodes=prov_nodes,
        ignore_props=ignore_props,
        counters=counters,
        conflict_error_nodes=conflict_error_nodes,
        conflict_errors=conflict_errors,
    )
    if final_node is None:
        return None

    mcf_file_util.consolidate_node_names(dcid, final_node, counters=counters)
    final_node = statvar_utils.order_statvar_node(final_node, dcid=dcid)

    if _should_skip_statvar_node(dcid, final_node, config, counters=counters):
        return None

    return final_node


# ---------------------------------------------------------------------------
# Batch Download & End-to-End Pipeline
# ---------------------------------------------------------------------------


def download_and_extract_statvars(
    dcids: list[str],
    config: dict[str, Any],
    counters: counters_lib.Counters,
    client: Any = None,
    conflict_error_nodes: Optional[dict[str, dict[str, str]]] = None,
    conflict_errors: Optional[list[dict[str, Any]]] = None,
) -> dict[str, dict[str, str]]:
    """Downloads outgoing edges for StatisticalVariable DCIDs in parallel batches and extracts MCF nodes.

    Uses `dc_api_wrapper.dc_api_batched_wrapper` for multi-threaded batch fetching.

    Args:
      dcids: List of StatisticalVariable DCIDs to download.
      config: Configuration dictionary.
      counters: Counters instance.
      client: Optional DataCommonsClient instance.
      conflict_error_nodes: Optional dict to populate with dropped conflict nodes.
      conflict_errors: Optional list to populate with conflict error dicts.

    Returns:
      Dictionary mapping StatisticalVariable DCID to its extracted MCF node.
    """
    if not dcids:
        return OrderedDict()

    if client is None:
        client = dc_api_wrapper.get_datacommons_client(config)

    batched_config = dict(config)
    batched_config.setdefault('dc_api_batch_size', 500)
    if 'max_workers' in batched_config and 'dc_api_max_workers' not in batched_config:
        batched_config['dc_api_max_workers'] = batched_config['max_workers']
    if ('dc_api_max_retries' in batched_config and
            'dc_api_retries' not in batched_config):
        batched_config['dc_api_retries'] = batched_config['dc_api_max_retries']

    counters.add_counter('total', len(dcids))
    processed_before = counters.get_counter('processed')
    api_result = dc_api_wrapper.dc_api_batched_wrapper(
        function=client.node.fetch,
        dcids=dcids,
        args={
            'expression': '->*',
            'all_pages': False,
        },
        dcid_arg_kw='node_dcids',
        config=batched_config,
        counters=counters,
    )
    batch_updated_processed = counters.get_counter(
        'processed') > processed_before

    extracted_nodes: dict[str, dict[str, str]] = OrderedDict()
    data = api_result.get('data', api_result) if isinstance(api_result,
                                                            dict) else {}
    for dcid in dcids:
        if not batch_updated_processed:
            counters.add_counter('processed', 1)
        stripped_dcid = mcf_file_util.strip_namespace(dcid)
        node_data = data.get(stripped_dcid, data.get(dcid, {}))
        arcs = node_data.get('arcs', {}) if isinstance(node_data, dict) else {}
        node_mcf = extract_statvar_arcs(
            stripped_dcid,
            arcs,
            config,
            counters,
            conflict_error_nodes=conflict_error_nodes,
            conflict_errors=conflict_errors,
        )
        if node_mcf is not None:
            extracted_nodes[stripped_dcid] = node_mcf
            counters.add_counter('statvar-reconciled-nodes', 1)

    return extracted_nodes


def download_statvar_mcf(
    output_mcf: str,
    gcs_output: str = '',
    statvar_dcids: Optional[list[str]] = None,
    statvar_dcids_file: str = '',
    config: Optional[dict[str, Any]] = None,
    counters: Optional[counters_lib.Counters] = None,
    client: Any = None,
) -> dict[str, dict[str, str]]:
    """Downloads the StatisticalVariable MCF file from the Data Commons v2/node API.

    Args:
      output_mcf: Path to write the downloaded MCF file.
      gcs_output: Optional GCS path to copy the downloaded MCF file to.
      statvar_dcids: Optional list of specific StatisticalVariable DCIDs.
      statvar_dcids_file: Optional file containing StatisticalVariable DCIDs
        (one per line).
      config: Optional configuration dictionary.
      counters: Optional Counters instance.
      client: Optional DataCommonsClient instance.

    Returns:
      Dictionary of validated StatisticalVariable MCF nodes keyed by DCID.
    """
    if config is None:
        config = get_default_config()
    if counters is None:
        counters = counters_lib.Counters()
    if client is None:
        client = dc_api_wrapper.get_datacommons_client(config)

    # Phase 1: Resolve target StatisticalVariable DCIDs and fetch their arcs.
    counters.set_prefix('1:download_statvars_')
    combined_dcids: set[str] = set()
    if statvar_dcids:
        for dcid in statvar_dcids:
            cleaned = mcf_file_util.strip_namespace(str(dcid).strip())
            if cleaned:
                combined_dcids.add(cleaned)
    if statvar_dcids_file:
        combined_dcids.update(load_statvar_dcids_from_file(statvar_dcids_file))

    if not combined_dcids:
        dcid_list = download_statvar_dcids(config, counters, client=client)
    else:
        dcid_list = sorted(combined_dcids)

    logging.info(
        'Downloading and extracting definitions for %d StatisticalVariables...',
        len(dcid_list),
    )
    conflict_error_nodes: dict[str, dict[str, str]] = OrderedDict()
    conflict_errors: list[dict[str, Any]] = []
    nodes = download_and_extract_statvars(
        dcid_list,
        config,
        counters,
        client=client,
        conflict_error_nodes=conflict_error_nodes,
        conflict_errors=conflict_errors,
    )

    # Phase 2: Validate extracted StatisticalVariables and filter invalid nodes.
    counters.set_prefix('2:validate_statvars_')
    nodes = schema_checker.filter_valid_statvar_nodes(
        nodes,
        config,
        counters,
        extra_error_nodes=conflict_error_nodes,
        extra_errors=conflict_errors,
    )

    # Phase 3: Write output MCF locally and optionally copy to GCS.
    logging.info(
        'Writing %d StatisticalVariable MCF nodes to %s',
        len(nodes),
        output_mcf,
    )
    mcf_file_util.write_mcf_nodes(
        node_dicts=[nodes],
        filename=output_mcf,
        sort=False,
    )
    counters.set_counter('statvar-output-mcf-nodes', len(nodes))

    if gcs_output:
        if not nodes:
            raise RuntimeError(
                f'Refusing to copy empty StatisticalVariable MCF to '
                f'{gcs_output}: 0 valid StatisticalVariable nodes extracted.')
        logging.info(
            'Copying downloaded StatisticalVariable MCF from %s to %s',
            output_mcf,
            gcs_output,
        )
        file_util.file_copy(output_mcf, gcs_output)

    counters.print_counters()
    return nodes


def main(_):
    config = get_default_config()
    output_mcf = _FLAGS.statvar_output_mcf or 'stat_vars.mcf'
    download_statvar_mcf(
        output_mcf=output_mcf,
        gcs_output=_FLAGS.gcs_output,
        statvar_dcids=_FLAGS.statvar_dcids,
        statvar_dcids_file=_FLAGS.statvar_dcids_file,
        config=config,
    )


if __name__ == '__main__':
    _define_flags()
    app.run(main)
