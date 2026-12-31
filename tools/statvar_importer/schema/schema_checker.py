# Copyright 2024 Google LLC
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
"""Utilities to sanity and validate schema and StatisticalVariable MCF nodes.

It checks schema and StatisticalVariable nodes for:
  - Required StatisticalVariable properties (populationType, measuredProperty,
    statType) and valid statType values (matching stat_var_checker_test.cc).
  - Single-value enforcement on all non-text StatisticalVariable properties.
  - Single name enforcement (flagging multiple names as a warning since
    additional names belong in alternateName).
  - constraintProperties consistency (every listed property exists on the
    StatisticalVariable, is a single-valued reference/quantity, and none are
    outside the StatisticalVariable's constraint properties).
  - Duplicate / conflicting StatisticalVariable PV fingerprints across DCIDs
    and concatenated enum ('__' / '&') syntax.
  - Optional reference definition checks (CheckRefsHaveDefs) via multi-threaded
    dc_api_is_defined_dcid and optional provisional schema generation via
    schema_generator.py.
  - Spell errors in name, description, and CamelCase DCIDs.
  - Active URLs (optional or auto-detected based on internet connectivity).

The errors are reported in counters as well as optional output files
(--schema_check_output and --error_nodes_mcf).

To check a list of MCF files, run the command:
  python3 schema_checker.py --schema_input_mcf=<input-mcf-file> \
      --schema_check_output=<output-file-with-errors-per-node> \
      --error_nodes_mcf=<output-mcf-with-error-nodes>
"""

from collections import OrderedDict
import os
import re
import sys
from typing import Any, Optional, Union

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR))),
                 'util'))

# TODO: check if ',' needs to be allowed.
_URL_PATTERN = r'(?P<url>\bhttps?://[^ "\',]*)'
_URL_SEPERATORS = '/?&#,'


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string('schema_input_mcf', '', 'MCF file with nodes to check.')
    flags.DEFINE_string('url_allowlist',
                        os.path.join(_SCRIPT_DIR, 'urls_allowlist.csv'),
                        'File with list of URLs allowed')
    flags.DEFINE_string('schema_check_output', '',
                        'File with list of schema check errors.')
    flags.DEFINE_string('error_nodes_mcf', '',
                        'Optional MCF file to emit MCF nodes that had errors.')
    flags.DEFINE_string(
        'provisional_schema_mcf',
        '',
        'Optional MCF file to emit provisional schema nodes for missing'
        ' references.',
    )
    flags.DEFINE_string('url_regex', _URL_PATTERN,
                        'Regex pattern to match URLs.')
    flags.DEFINE_string('schema_check_config', '',
                        'File with config parameters.')
    flags.DEFINE_string('spell_allowlist',
                        os.path.join(_SCRIPT_DIR, 'words_allowlist.txt'),
                        'File with words to be allowed')
    flags.DEFINE_bool('spell_check_text_only', False,
                      'if True, spell check quoted text values only.')
    flags.DEFINE_bool(
        'check_statvar',
        True,
        'Whether to run StatisticalVariable structural and conflict checks.',
    )
    flags.DEFINE_bool(
        'check_statvar_refs',
        False,
        'Whether to verify that all referenced property, value, and unit DCIDs'
        ' in StatisticalVariable nodes are defined in the schema.',
    )
    flags.DEFINE_boolean(
        'check_url',
        None,
        'Whether to check URLs in MCF nodes. If None (default), automatically'
        ' runs URL checks only when internet access is available.',
    )


_FLAGS = flags.FLAGS

import config_flags
from config_map import ConfigMap
from counters import Counters
import dc_api_wrapper
import file_util
import mcf_file_util
import process_http_server
import schema_generator
import schema_resolver
import schema_spell_checker
import statvar_utils

# ---------------------------------------------------------------------------
# Connectivity & Reference / Duplicate Checks
# ---------------------------------------------------------------------------


def has_internet_access(
    probe_url: str = 'https://api.datacommons.org',
    timeout: float = 3.0,
) -> bool:
    """Returns True if external HTTP connectivity is available."""
    try:
        requests.head(probe_url, timeout=timeout)
        return True
    except (requests.exceptions.RequestException, OSError):
        return False


def check_statvar_duplicates(
    nodes: dict[str, dict],
    config: Optional[Union[ConfigMap, dict]] = None,
    counters: Optional[Counters] = None,
) -> list[dict]:
    """Checks StatisticalVariable nodes for duplicate defining PV fingerprints.

    Matches CheckDuplicates in stat_var_checker_test.cc.
    """
    del config
    duplicate_errors: list[dict] = []
    resolver = schema_resolver.SchemaResolver(counters=counters)
    for dcid, node in nodes.items():
        if (mcf_file_util.strip_namespace(node.get('typeOf', ''))
                != 'StatisticalVariable'):
            continue
        existing_node = resolver.resolve_node(node)
        if existing_node:
            existing_dcid = mcf_file_util.get_node_dcid(existing_node)
            if mcf_file_util.strip_namespace(
                    existing_dcid) != mcf_file_util.strip_namespace(dcid):
                msg = (f'Conflicting StatisticalVariable definition: {dcid} '
                       f'has identical defining PVs to {existing_dcid}')
                logging.error(msg)
                if counters is not None:
                    counters.add_counter(
                        'error-statvar-duplicate-pv-fingerprint', 1, dcid)
                duplicate_errors.append({
                    'dcid': dcid,
                    'conflicting_dcid': existing_dcid,
                    'property': 'pv_fingerprint',
                    'error': msg,
                })
                duplicate_errors.append({
                    'dcid': existing_dcid,
                    'conflicting_dcid': dcid,
                    'property': 'pv_fingerprint',
                    'error': msg,
                })
        resolver.add_node(node)
    return duplicate_errors


def _collect_missing_ref_usages(
    nodes: dict[str, dict],
    schema_dicts: list[Union[dict, set]],
) -> dict[str, list[tuple[str, str, bool]]]:
    """Collects property, value, and unit DCIDs not defined in `schema_dicts`.

    Returns:
      Dictionary mapping candidate_dcid -> list of (node_dcid, prop, is_prop_ref).
    """
    non_dcid_value_props = (
        mcf_file_util._STATVAR_DCID_IGNORE_PROPS - {'constraintProperties'}  # pylint: disable=protected-access
    )

    def _is_known_dcid(dcid_str: str) -> bool:
        clean = mcf_file_util.strip_namespace(dcid_str).strip()
        if not clean:
            return True
        ns_dcid = mcf_file_util.add_namespace(clean)
        return any(clean in d or ns_dcid in d for d in schema_dicts)

    ref_usages: dict[str, list[tuple[str, str, bool]]] = {}
    for dcid, node in nodes.items():
        for prop, raw_val in node.items():
            # Skip comments, node identifiers, and free-text properties.
            if (not prop or prop.startswith('#') or prop in ('Node', 'dcid') or
                    prop in mcf_file_util.TEXT_PROPS):
                continue

            # 1. Check whether the property DCID itself is defined.
            prop_clean = mcf_file_util.strip_namespace(prop).strip()
            if prop_clean and not _is_known_dcid(prop_clean):
                ref_usages.setdefault(prop_clean, []).append((dcid, prop, True))

            # 2. Skip value checks for non-DCID metadata properties (e.g. definition,
            # keyString, provenance) while keeping constraintProperties.
            if prop in non_dcid_value_props:
                continue
            val_str = str(raw_val).strip()
            if not val_str or mcf_file_util.is_leaf_object(val_str):
                continue

            # 3. Inspect each value item (quantity range unit or reference/enum DCID).
            for item in mcf_file_util.get_value_list(val_str):
                item_clean = mcf_file_util.strip_namespace(item).strip()
                if not item_clean or mcf_file_util.is_leaf_object(item_clean):
                    continue
                if item_clean.startswith('[') and item_clean.endswith(']'):
                    unit_dcid = mcf_file_util.extract_quantity_unit(item_clean)
                    if unit_dcid and not _is_known_dcid(unit_dcid):
                        ref_usages.setdefault(unit_dcid, []).append(
                            (dcid, prop, False))
                    continue

                # Split concatenated enums ('__' or '&') into individual enum DCIDs.
                parts = [item_clean]
                if '__' in item_clean:
                    parts = [p for p in item_clean.split('__') if p]
                elif '&' in item_clean:
                    parts = [p for p in item_clean.split('&') if p]
                for part in parts:
                    part_clean = mcf_file_util.strip_namespace(part).strip()
                    if part_clean and not _is_known_dcid(part_clean):
                        ref_usages.setdefault(part_clean, []).append(
                            (dcid, prop, False))

    return ref_usages


def _generate_provisional_schema_for_ref(
    ref_dcid: str,
    prop: str,
    is_prop_ref: bool,
    node_obj: dict[str, str],
    provisional_nodes: dict[str, dict],
) -> None:
    """Generates a provisional Property or Value schema node for an undefined reference."""
    if is_prop_ref:
        new_prop = schema_generator.generate_new_property_node(
            ref_dcid, node_obj, provisional_nodes)
        if new_prop:
            new_prop['isProvisional'] = 'dcs:True'
            mcf_file_util.add_mcf_node(new_prop, provisional_nodes)
    else:
        new_vals = schema_generator.generate_new_value_node(
            ref_dcid, prop, provisional_nodes)
        for val_node in new_vals:
            if val_node:
                val_node['isProvisional'] = 'dcs:True'
                mcf_file_util.add_mcf_node(val_node, provisional_nodes)


def check_statvar_refs_have_defs(
    nodes: dict[str, dict],
    schema_nodes: Optional[Union[dict[str, dict],
                                 set[str]]] = schema_generator._BASE_SCHEMA,  # pylint: disable=protected-access
    config: Optional[Union[ConfigMap, dict]] = None,
    counters: Optional[Counters] = None,
) -> tuple[list[dict], dict[str, dict]]:
    """Checks that all referenced property, value, and unit DCIDs in MCF nodes are defined.

    Optionally generates provisional schema nodes (`isProvisional: dcs:True`)
    using `schema_generator` when `provisional_schema_mcf` or
    `generate_provisional_schema` is configured.

    Args:
      nodes: Dictionary of MCF nodes keyed by DCID.
      schema_nodes: Additional schema nodes (or set of DCIDs) to check for
        referenced definitions. Defaults to `schema_generator._BASE_SCHEMA`.
      config: Optional ConfigMap or dict.
      counters: Optional Counters instance.

    Returns:
      Tuple of (ref_errors_list, provisional_schema_nodes_dict).
    """
    cfg_dict = (config.get_configs()
                if isinstance(config, ConfigMap) else dict(config or {}))
    ref_errors: list[dict] = []
    provisional_nodes: dict[str, dict] = OrderedDict()

    # Step 1: Assemble local schema dictionaries without copying node dicts.
    loaded_schema: dict[str, dict] = {}
    existing_schema_mcf = cfg_dict.get('existing_schema_mcf', '')
    if existing_schema_mcf:
        loaded_schema = mcf_file_util.load_mcf_nodes(existing_schema_mcf)
    schema_dicts = [d for d in (nodes, schema_nodes, loaded_schema) if d]

    # Step 2: Collect candidate DCIDs missing from local schema dictionaries
    # and query the Data Commons API in batches.
    ref_usages = _collect_missing_ref_usages(nodes, schema_dicts)
    candidates = sorted(ref_usages.keys())
    defined_map: dict[str, bool] = {}
    if candidates:
        if counters is not None:
            counters.add_counter('dc-api-ref-dcids-lookup', len(candidates))
        defined_map = dc_api_wrapper.dc_api_is_defined_dcid(
            candidates, cfg_dict)

    # Step 3: Record undefined reference errors and optionally generate
    # provisional schema definitions.
    provisional_mcf_path = cfg_dict.get('provisional_schema_mcf', '')
    should_gen_provisional = bool(
        provisional_mcf_path or
        cfg_dict.get('generate_provisional_schema', False))

    for cand in candidates:
        if defined_map.get(cand, False):
            continue
        for node_dcid, prop, is_prop_ref in ref_usages[cand]:
            kind = 'property' if is_prop_ref else 'value'
            msg = (f'Undefined {kind} reference "{cand}" on '
                   f'node {node_dcid} (property: {prop})')
            logging.error(msg)
            if counters is not None:
                counters.add_counter('error-mcf-undefined-ref', 1, node_dcid)
            ref_errors.append({
                'dcid': node_dcid,
                'property': prop,
                'undefined_ref': cand,
                'error': msg,
            })
            if should_gen_provisional:
                _generate_provisional_schema_for_ref(
                    cand,
                    prop,
                    is_prop_ref,
                    nodes.get(node_dcid, {}),
                    provisional_nodes,
                )

    if provisional_mcf_path and provisional_nodes:
        logging.info(
            'Writing %d provisional schema nodes for missing references to %s',
            len(provisional_nodes),
            provisional_mcf_path,
        )
        mcf_file_util.write_mcf_nodes([provisional_nodes],
                                      provisional_mcf_path,
                                      sort=False)
        if counters is not None:
            counters.add_counter('provisional-schema-nodes-generated',
                                 len(provisional_nodes))

    return ref_errors, provisional_nodes


def check_statvar_nodes(
    nodes: dict[str, dict],
    schema_nodes: Optional[Union[dict[str, dict],
                                 set[str]]] = schema_generator._BASE_SCHEMA,  # pylint: disable=protected-access
    config: Optional[Union[ConfigMap, dict]] = None,
    counters: Optional[Counters] = None,
) -> list[dict]:
    """Runs all StatisticalVariable checks (structural, duplicate PVs, and optional refs)."""
    if config is None:
        config = ConfigMap()
    if counters is None:
        counters = Counters()

    all_errors: list[dict] = []
    counters.add_counter('total', len(nodes))
    for dcid, node in nodes.items():
        counters.add_counter('processed', 1)
        if (mcf_file_util.strip_namespace(node.get('typeOf', ''))
                != 'StatisticalVariable'):
            continue
        node_errors = statvar_utils.check_statvar_node(dcid,
                                                       node,
                                                       config=config,
                                                       counters=counters)
        all_errors.extend(node_errors)

    dup_errors = check_statvar_duplicates(nodes,
                                          config=config,
                                          counters=counters)
    all_errors.extend(dup_errors)

    check_refs = (config.get('check_statvar_refs', False) or
                  bool(config.get('provisional_schema_mcf', '')))
    if check_refs:
        ref_errors, _ = check_statvar_refs_have_defs(
            nodes,
            schema_nodes=schema_nodes,
            config=config,
            counters=counters,
        )
        all_errors.extend(ref_errors)

    return all_errors


# ---------------------------------------------------------------------------
# Error Node Collection & Filtering
# ---------------------------------------------------------------------------


def _find_matching_dcid_key(dcid: str, node_map: dict) -> Optional[str]:
    """Returns the matching key in `node_map` for `dcid` (with or without namespace)."""
    stripped = mcf_file_util.strip_namespace(dcid)
    for key in (dcid, mcf_file_util.add_namespace(stripped), stripped):
        if key in node_map:
            return key
    return None


def _append_tagged_errors(
    target_list: list[dict],
    errors: list[dict],
    default_check: str,
) -> None:
    """Appends copies of `errors` to `target_list` with `check` defaulted to `default_check`."""
    for err in errors:
        err_copy = dict(err)
        err_copy.setdefault('check', default_check)
        target_list.append(err_copy)


def collect_error_nodes(
    nodes: dict[str, dict],
    errors: Union[dict, list[dict]],
    extra_error_nodes: Optional[dict[str, dict]] = None,
    output_error_nodes: Optional[dict[str, dict]] = None,
) -> dict[str, dict]:
    """Collects MCF nodes that had validation or merge errors with `# Error` comments."""
    error_nodes: dict[str, dict] = (output_error_nodes if output_error_nodes
                                    is not None else OrderedDict())
    if extra_error_nodes:
        for k, node in extra_error_nodes.items():
            node_copy = OrderedDict()
            for prop, val in node.items():
                node_copy[prop] = val
            error_nodes[k] = node_copy

    if not errors:
        return error_nodes

    error_list = list(errors.values()) if isinstance(errors,
                                                     dict) else list(errors)
    errors_by_dcid: dict[str, list[str]] = {}
    for err in error_list:
        if not isinstance(err, dict):
            continue
        dcid = err.get('dcid', '')
        if not dcid:
            continue
        check_type = err.get('check', 'STATVAR')
        if (check_type in ('MCF_MERGE_CONFLICT', 'PROVENANCE_CONFLICT') and
                extra_error_nodes):
            # Already captured in extra_error_nodes with all conflicting blocks.
            continue
        prop = err.get('property', '')
        msg = (err.get('error') or err.get('url_error_message') or
               err.get('url_status') or str(err))
        comment = f'# Error [{check_type}] {prop}: {msg}'
        matched_key = _find_matching_dcid_key(dcid, nodes)
        if matched_key is not None:
            errors_by_dcid.setdefault(matched_key, []).append(comment)

    for key, comments in errors_by_dcid.items():
        node_copy = OrderedDict()
        if key in error_nodes:
            for prop, val in error_nodes[key].items():
                if prop.startswith('#'):
                    node_copy[prop] = val
        for comment in comments:
            mcf_file_util.add_comment_to_node(comment, node_copy)
        for prop, val in nodes[key].items():
            if not prop.startswith('#'):
                node_copy[prop] = val
        error_nodes[key] = node_copy

    return error_nodes


def write_error_nodes_mcf(
    nodes: dict[str, dict],
    errors: Union[dict, list[dict]],
    output_mcf: str,
    mode: str = 'w',
    extra_error_nodes: Optional[dict[str, dict]] = None,
    output_error_nodes: Optional[dict[str, dict]] = None,
) -> dict[str, dict]:
    """Writes MCF nodes that had validation errors to `output_mcf` with `# Error` comments."""
    error_nodes = collect_error_nodes(
        nodes,
        errors,
        extra_error_nodes=extra_error_nodes,
        output_error_nodes=output_error_nodes,
    )
    if not output_mcf or not error_nodes:
        return error_nodes

    logging.info('Writing %d error MCF nodes to %s', len(error_nodes),
                 output_mcf)
    mcf_file_util.write_mcf_nodes([error_nodes],
                                  output_mcf,
                                  mode=mode,
                                  ignore_comments=False,
                                  sort=False)
    return error_nodes


def filter_valid_statvar_nodes(
    nodes: dict[str, dict[str, str]],
    config: Optional[Union[ConfigMap, dict[str, Any]]] = None,
    counters: Optional[Counters] = None,
    extra_error_nodes: Optional[dict[str, dict[str, str]]] = None,
    extra_errors: Optional[list[dict]] = None,
) -> dict[str, dict[str, str]]:
    """Validates StatisticalVariable nodes, drops invalid nodes, and checks duplicates/refs."""
    if config is None:
        config = {}
    if counters is None:
        counters = Counters()

    cfg_map = (config if isinstance(config, ConfigMap) else ConfigMap(
        dict(config)))
    valid_nodes: dict[str, dict[str, str]] = OrderedDict()
    collected_errors: list[dict] = list(extra_errors or [])
    all_candidate_nodes: dict[str, dict[str, str]] = OrderedDict()
    if extra_error_nodes:
        all_candidate_nodes.update(extra_error_nodes)
    all_candidate_nodes.update(nodes)

    # 1. Per-node structural validation (drops invalid StatisticalVariables).
    counters.add_counter('total', len(nodes))
    for dcid, node in nodes.items():
        counters.add_counter('processed', 1)
        node_errors = statvar_utils.check_statvar_node(dcid,
                                                       node,
                                                       config=cfg_map,
                                                       counters=counters)
        if node_errors:
            counters.add_counter('statvar-dropped-invalid-nodes', 1, dcid)
            _append_tagged_errors(collected_errors, node_errors, 'STATVAR')
            continue
        valid_nodes[dcid] = node

    # 2. Cross-node duplicate PV fingerprint check.
    dup_errors = check_statvar_duplicates(valid_nodes,
                                          config=cfg_map,
                                          counters=counters)
    _append_tagged_errors(collected_errors, dup_errors, 'STATVAR_DUPLICATE')

    # 3. Optional reference definition check and provisional schema generation.
    if cfg_map.get('check_statvar_refs', False) or cfg_map.get(
            'provisional_schema_mcf', ''):
        ref_errors, _ = check_statvar_refs_have_defs(valid_nodes,
                                                     config=cfg_map,
                                                     counters=counters)
        _append_tagged_errors(collected_errors, ref_errors, 'STATVAR_REF')

    # 4. Optional full spell & URL sanity check on valid nodes.
    if cfg_map.get('run_schema_check', False):
        run_cfg = ConfigMap(cfg_map.get_configs())
        # Avoid re-running check_statvar_node/duplicates/refs inside sanity_check_nodes.
        run_cfg.set_config('check_statvar', False)
        run_cfg.set_config('error_nodes_mcf', '')
        sanity_errors = sanity_check_nodes(valid_nodes,
                                           config=run_cfg,
                                           counters=counters)
        collected_errors.extend(sanity_errors.values())

    error_nodes_mcf = cfg_map.get('error_nodes_mcf', '')
    if error_nodes_mcf and (collected_errors or extra_error_nodes):
        write_error_nodes_mcf(
            all_candidate_nodes,
            collected_errors,
            error_nodes_mcf,
            extra_error_nodes=extra_error_nodes,
        )

    return valid_nodes


# ---------------------------------------------------------------------------
# URL Sanity Checks
# ---------------------------------------------------------------------------


# Check the URL
# Copied from https://github.com/datacommonsorg/schema/blob/main/test/url_checker.py
def get_url_status(url: str, timeout: int = 30) -> tuple[str, str]:
    """Gets the status for url.

  Args:
    url: URL to download.
    timeout: timeout in seconds.

  Returns:
    a tuple of (status, message)
      status: Status code and reason.
      message: Optional message providing additional details about response.
      Example:
        ('200 OK', ''),
        ('403 Forbidden', 'Access denied'),
        ('301 Moved Permanently','Redirected to https://abc.com')
  """
    try:
        resp = requests.get(url, timeout=timeout)

        # Check for redirects
        if resp.history:
            initial_resp = resp.history[0]
            return (
                str(initial_resp.status_code) + ' ' + initial_resp.reason
                if initial_resp.reason else str(initial_resp.status_code),
                'Redirected to ' + resp.url,
            )

        # Return the response code with reason
        status = str(resp.status_code)
        if resp.reason:
            status += ' ' + resp.reason
        return (status, '')

    except Exception as e:  # pylint: disable=broad-except
        return 'ERROR', str(e)


def get_url_regex(config: ConfigMap = None) -> re.Pattern:
    """Returns the compiled regex pattern for URLs."""
    if config:
        url_pattern = config.get('url_regex', _URL_PATTERN)
        if url_pattern:
            return re.compile(url_pattern)
    return re.compile(_URL_PATTERN)


def get_urls_in_string(value: str, url_regex: re.Pattern = None) -> list[str]:
    """Returns a list of URLs in the value string."""
    urls = []
    if url_regex is None:
        url_regex = get_url_regex()
    for matches in url_regex.finditer(str(value).strip()):
        url = matches.groupdict().get('url')
        if url:
            urls.append(url)
    return urls


def get_node_urls(node: dict[str, str],
                  url_regex: re.Pattern = None) -> dict[str, str]:
    """Returns a dictionary keyed by URLs with value as the property."""
    node_urls = {}
    if url_regex is None:
        url_regex = get_url_regex()
    for prop, value in node.items():
        if prop and prop.startswith('#'):
            # Ignore comments
            continue
        urls = get_urls_in_string(prop, url_regex)
        urls.extend(get_urls_in_string(value, url_regex))
        for url in urls:
            url_props = node_urls.get(url, '') + ',' + prop
            node_urls[url] = url_props.strip(',')
    return node_urls


def load_url_allowlist(url_file: str, url_regex: re.Pattern = None) -> set[str]:
    """Load list of URLs allowed."""
    urls = set()
    if not url_file or not os.path.exists(url_file):
        return urls
    if not url_regex:
        url_regex = get_url_regex()
    url_props = get_node_urls(file_util.file_load_csv_dict(url_file), url_regex)
    urls = set(url_props.keys())
    logging.info(f'Loaded {len(urls)} urls from {url_file}')
    return urls


def is_url_allowed(url: str, urls_allowlist: set[str]) -> bool:
    """Returns True if URL is in the allowlist."""
    if url in urls_allowlist:
        return True

    url_prefix = url
    while url_prefix:
        pos = -1
        for c in _URL_SEPERATORS:
            pos = url_prefix.rfind(c)
            if pos > 0:
                break
        if 0 < pos < len(url_prefix):
            url_prefix = url_prefix[:pos]
            if url_prefix in urls_allowlist:
                return True
        else:
            break
    return False


def check_mcf_urls(
    nodes: dict[str, dict],
    urls_allowed: set[str] | None = None,
    config: ConfigMap | None = None,
    counters: Counters | None = None,
    url_status_cache: dict | None = None,
) -> list[dict]:
    """Returns the URLs that don't load for each MCF node."""
    if not config:
        config = ConfigMap()
    if counters is None:
        counters = Counters(prefix='url_checker')
    if url_status_cache is None:
        url_status_cache = {}
    url_errors = []
    url_regex = get_url_regex(config)
    if urls_allowed is None:
        urls_allowed = load_url_allowlist(config.get('url_allowlist', ''),
                                          url_regex)
        counters.add_counter('urls-allowlist', len(urls_allowed))

    counters.add_counter('total', len(nodes))
    logging.level_debug() and logging.debug(f'Checking URLs in {len(nodes)}')
    for dcid, node in nodes.items():
        counters.add_counter('processed', 1)
        url_props = get_node_urls(node, url_regex)
        for url, props in url_props.items():
            if is_url_allowed(url, urls_allowed):
                counters.add_counter('url-allowed', 1)
                continue
            cached_url = url_status_cache.get(url)
            if cached_url:
                url_status = cached_url.get('status', '')
                msg = cached_url.get('message', '')
                counters.add_counter(f'url-cache-hits-{url_status}', 1)
            else:
                counters.add_counter('url-lookups', 1)
                url_status, msg = get_url_status(url)
                url_status_cache[url] = {'status': url_status, 'message': msg}
                counters.add_counter(f'url-status-{url_status}', 1)
            if url_status.startswith('200'):
                logging.level_debug() and logging.debug(
                    f'URL: {url} in {dcid} {url_status}')
            else:
                logging.error(
                    f'URL Error: {url}, dcid: {dcid}, props: {props}, '
                    f'status: {url_status}, msg: {msg}')
                err_node = {
                    'dcid': dcid,
                    'property': props,
                    'url': url,
                    'url_status': url_status,
                    'url_error_message': msg,
                }
                url_errors.append(err_node)
                counters.add_counter('error-url-status', 1)
    return url_errors


# ---------------------------------------------------------------------------
# End-to-End MCF Sanity Check Pipeline
# ---------------------------------------------------------------------------


def _get_nodes_from_file(
    filename: str,
    nodes: dict = None,
    counters: Counters = None,
    error_nodes: dict = None,
) -> dict:
    """Returns nodes from file, recording any merge conflicts in `error_nodes`."""
    if nodes is None:
        nodes = OrderedDict()
    if counters is None:
        counters = Counters()
    files = file_util.file_get_matching(filename)
    for file in files:
        if '.mcf' in file or '.csv' in file:
            mcf_file_util.load_mcf_nodes(file,
                                         nodes,
                                         counters=counters,
                                         error_nodes=error_nodes)
        else:
            with file_util.FileIO(file) as input_file:
                for line in input_file:
                    line = line.strip()
                    if ':' in line:
                        prop, value = line.split(':', 1)
                    else:
                        prop = line
                        value = ''
                    nodes[len(nodes)] = {prop: value}
    return nodes


def _should_check_url(config: ConfigMap) -> bool:
    """Determines whether URL checking should run based on config and connectivity."""
    check_url_cfg = config.get('check_url', None)
    if check_url_cfg is not None:
        return bool(check_url_cfg)
    online = has_internet_access()
    if not online:
        logging.info('Skipping URL sanity check (no internet access detected).')
    return online


def sanity_check_nodes(
    nodes: dict,
    context: dict = None,
    mcf_spell_checker=None,
    urls_allowed: set = None,
    config: ConfigMap = None,
    counters: Counters = None,
    url_cache: dict = None,
    error_nodes: dict = None,
) -> dict:
    """Sanity checks schema and StatisticalVariable nodes for errors."""
    if not config:
        config = ConfigMap()
    if counters is None:
        counters = Counters()

    if mcf_spell_checker is None:
        mcf_spell_checker = schema_spell_checker.get_spell_checker(
            config, counters)
    if urls_allowed is None:
        urls_allowed = load_url_allowlist(config.get('url_allowlist', ''))
        counters.add_counter('urls-allowlist', len(urls_allowed))

    if url_cache is None:
        url_cache = {}
    if context is None:
        context = {}

    errors = {}

    # 1. StatisticalVariable structural, duplicate PV, and reference checks.
    statvar_errors = []
    if config.get('check_statvar', True):
        statvar_errors = check_statvar_nodes(nodes,
                                             config=config,
                                             counters=counters)
        ctx = dict(context)
        ctx['check'] = 'STATVAR'
        _add_list_to_dict(statvar_errors, ctx, errors)

    # 2. Spell checks across name, description, and CamelCase DCIDs.
    spell_errors = []
    if config.get('spell_check', True):
        spell_errors = schema_spell_checker.spell_check_nodes(
            nodes, config, counters, mcf_spell_checker)
        ctx = dict(context)
        ctx['check'] = 'SPELL'
        _add_list_to_dict(spell_errors, ctx, errors)

    # 3. URL reachability checks (auto-skipped when offline unless forced).
    url_errors = []
    if _should_check_url(config):
        url_errors = check_mcf_urls(nodes, urls_allowed, config, counters,
                                    url_cache)
        ctx = dict(context)
        ctx['check'] = 'URL'
        _add_list_to_dict(url_errors, ctx, errors)

    error_nodes_mcf = config.get('error_nodes_mcf', '')
    if (error_nodes_mcf or error_nodes is not None) and errors:
        write_error_nodes_mcf(
            nodes,
            errors,
            error_nodes_mcf,
            output_error_nodes=error_nodes,
        )

    logging.info(f'Sanity checked: nodes: {len(nodes)}, '
                 f'statvar errors: {len(statvar_errors)}, '
                 f'spell errors: {len(spell_errors)}, '
                 f'URL errors: {len(url_errors)}')
    return errors


def sanity_check_mcf(
    input_mcf: Union[str, list[str]],
    config: ConfigMap = None,
    counters: Counters = None,
    error_nodes: dict = None,
) -> dict:
    """Sanity checks schema and StatisticalVariable nodes across one or more MCF files."""
    if not config:
        config = ConfigMap()
    if counters is None:
        counters = Counters()

    logging.info(f'Schema sanity check: {input_mcf} with config:'
                 f' {config.get_redacted_configs()}')

    mcf_spell_checker = schema_spell_checker.get_spell_checker(config, counters)
    urls_allowed = load_url_allowlist(config.get('url_allowlist', ''))
    counters.add_counter('urls-allowlist', len(urls_allowed))

    errors = {}
    all_loaded_nodes = OrderedDict()
    merge_error_nodes = OrderedDict()
    node_source_files: dict[str, str] = {}
    url_cache = {}
    input_files = file_util.file_get_matching(input_mcf)

    # Phase 1: Load and merge nodes across all input MCF files, capturing any
    # cross-file MCF merge conflicts.
    for mcf_file in input_files:
        before_keys = set(all_loaded_nodes.keys())
        before_err_keys = set(merge_error_nodes.keys())
        _get_nodes_from_file(
            mcf_file,
            nodes=all_loaded_nodes,
            counters=counters,
            error_nodes=merge_error_nodes,
        )
        new_keys = set(all_loaded_nodes.keys()) - before_keys
        for k in new_keys:
            node_source_files[k] = mcf_file
        new_err_keys = [
            k for k in merge_error_nodes.keys() if k not in before_err_keys
        ]
        for err_key in new_err_keys:
            if '#conflict_' not in str(err_key):
                continue
            base_dcid = str(err_key).split('#conflict_', 1)[0]
            first_file = node_source_files.get(base_dcid, mcf_file)
            errors[len(errors)] = {
                'file':
                    mcf_file,
                'first_file':
                    first_file,
                'check':
                    'MCF_MERGE_CONFLICT',
                'dcid':
                    base_dcid,
                'property':
                    'Node',
                'error': (f'Conflicting MCF node definition for {base_dcid} '
                          f'between {first_file} and {mcf_file}'),
            }
        counters.add_counter('sanity-input-mcf-file', 1, mcf_file)
        logging.info(
            f'Loaded {len(new_keys)} new nodes from file for sanity check: {mcf_file}'
        )

    # Phase 2: Run node-level sanity checks on all merged nodes and attribute
    # each error back to its originating MCF file.
    if all_loaded_nodes:
        file_cfg = ConfigMap(config.get_configs())
        # Defer writing error_nodes_mcf until merge + node check errors are combined.
        file_cfg.set_config('error_nodes_mcf', '')
        combined_errors = sanity_check_nodes(
            all_loaded_nodes,
            context={},
            mcf_spell_checker=mcf_spell_checker,
            urls_allowed=urls_allowed,
            config=file_cfg,
            counters=counters,
            url_cache=url_cache,
        )
        for err in combined_errors.values():
            dcid = err.get('dcid', '')
            if dcid and 'file' not in err:
                matched_key = _find_matching_dcid_key(dcid, node_source_files)
                if matched_key is not None:
                    err['file'] = node_source_files[matched_key]
                elif input_files:
                    err['file'] = input_files[0]
            errors[len(errors)] = err

    # Phase 3: Write structured error dictionary and error MCF nodes if requested.
    output_file = config.get('schema_check_output', '')
    if errors and output_file:
        output_file = file_util.file_get_name(output_file, file_ext='')
        logging.info(
            f'Writing {len(errors)} sanity check error into: {output_file}')
        file_util.file_write_py_dict(errors, output_file)

    error_nodes_mcf = config.get('error_nodes_mcf', '')
    if (errors or merge_error_nodes) and (error_nodes_mcf or
                                          error_nodes is not None):
        write_error_nodes_mcf(
            all_loaded_nodes,
            errors,
            error_nodes_mcf,
            extra_error_nodes=merge_error_nodes,
            output_error_nodes=error_nodes,
        )

    error_counts = {
        c: v for c, v in counters.get_counters().items() if 'error' in c
    }
    logging.info(f'Sanity check error counts: {error_counts}')

    return errors


def _add_list_to_dict(items: list[dict], context: dict, output: dict) -> dict:
    """Add a set of items into output dictionary with key as index."""
    if isinstance(items, dict):
        items_list = []
        for dcid, pvs in items.items():
            for prop, error in pvs.items():
                entry = {'dcid': dcid, 'property': prop, 'error': error}
                items_list.append(entry)
        items = items_list
    for item in items:
        if item:
            entry = dict(context)
            entry.update(item)
            output[len(output)] = entry
    return output


def main(_):
    # Launch a web server with a form for commandline args
    # if the command line flag --http_port is set.
    server_config = process_http_server.HttpServerConfig.from_flags(_FLAGS)
    form_fields = {
        f.name: f.help for f in _FLAGS.get_flags_for_module(__name__)
    }
    if process_http_server.run_http_server(
            server_config=server_config,
            script=__file__,
            form_fields=form_fields,
    ):
        return

    counters = Counters()
    config = ConfigMap()
    config.add_configs(
        config_flags.init_config(_FLAGS.schema_check_config).get_configs())
    schema_check_config = schema_spell_checker.get_default_spell_config()
    if _FLAGS.spell_allowlist:
        schema_check_config['spell_allowlist'] = _FLAGS.spell_allowlist
    else:
        schema_check_config.pop('spell_allowlist', None)
    if _FLAGS.spell_check_text_only:
        schema_check_config['spell_check_text_only'] = (
            _FLAGS.spell_check_text_only)
    schema_check_config.update({
        'url_allowlist': _FLAGS.url_allowlist,
        'schema_check_output': _FLAGS.schema_check_output,
        'error_nodes_mcf': _FLAGS.error_nodes_mcf,
        'provisional_schema_mcf': _FLAGS.provisional_schema_mcf,
        'url_regex': _FLAGS.url_regex,
        'check_statvar': _FLAGS.check_statvar,
        'check_statvar_refs': _FLAGS.check_statvar_refs,
        'check_url': _FLAGS.check_url,
    })
    config.add_configs(schema_check_config)
    sanity_check_mcf(_FLAGS.schema_input_mcf, config, counters)


if __name__ == '__main__':
    _define_flags()
    process_http_server.define_http_server_flags()
    app.run(main)
