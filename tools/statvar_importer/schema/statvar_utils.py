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
"""Common utility functions for StatisticalVariable MCF nodes.

Provides shared StatisticalVariable utilities used across
download_statvar_mcf.py and schema_checker.py:
  - StatisticalVariable property classification (VALID_STAT_TYPES,
    STATVAR_METADATA_PROPS, NON_CONSTRAINT_STATVAR_PROPS,
    get_statvar_non_text_props, get_statvar_constraint_props).
  - Constraint property reconciliation and canonical property ordering
    (reconcile_constraint_properties, order_statvar_node).
  - Single-node StatisticalVariable structural validation
    (check_statvar_required_props, check_statvar_property_values,
    check_statvar_constraint_properties, check_statvar_node,
    is_valid_statvar_node, is_schemaless_statvar).

General MCF node utilities (TEXT_PROPS, extract_quantity_unit,
format_mcf_edge_value, consolidate_node_names) live in mcf_file_util.py.
"""

from collections import OrderedDict
import os
import sys
from typing import Any, Optional, Union

from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(_SCRIPT_DIR))),
                 'util'))

import config_flags
from config_map import ConfigMap
from counters import Counters
import mcf_file_util

# --- Constants & Property Classification ---

# Valid statType values on a StatisticalVariable, matching IsValidStatTypeVal()
# in google3/datacommons/prophet/util/util.cc.
VALID_STAT_TYPES = frozenset({
    'minValue',
    'maxValue',
    'meanValue',
    'medianValue',
    'measuredValue',
    'stdDeviationValue',
    'sampleSize',
    'growthRate',
    'sumValue',
    'percentile10',
    'percentile25',
    'percentile75',
    'percentile90',
    'measurementResult',
    'marginOfError',
    'stdError',
    'meanStdError',
    'confidenceIntervalLowerLimit',
    'confidenceIntervalUpperLimit',
    'kurtosisValue',
    'skewnessValue',
    'varianceValue',
    'palmaRatio',
    'decileValue',
    'rankingValue',
    'percentDeviationValue',
    'percentileRankValue',
})

# Internal / graph-bookkeeping properties on StatisticalVariable nodes in KG
# that are not part of its defining or constraint properties.
STATVAR_METADATA_PROPS = frozenset(
    set(mcf_file_util._STATVAR_DCID_IGNORE_PROPS)  # pylint: disable=protected-access
    | {
        'Node',
        'dcid',
        'member',
        'relevantVariable',
        'statVarGroup',
        'isProvisional',
        'resMCFFile',
    })

# Properties on a StatisticalVariable that are not constraint properties,
# derived from mcf_file_util._DEFAULT_NODE_PVS, TEXT_PROPS, and
# STATVAR_METADATA_PROPS.
NON_CONSTRAINT_STATVAR_PROPS = frozenset(
    set(mcf_file_util._DEFAULT_NODE_PVS.keys())  # pylint: disable=protected-access
    | set(mcf_file_util.TEXT_PROPS) | STATVAR_METADATA_PROPS | {
        'measurementMethod',
        'scalingFactor',
        'unit',
        'url',
    })

# Leading core StatisticalVariable properties in canonical MCF order.
_CANONICAL_LEADING_STATVAR_PROPS = (
    'typeOf',
    'populationType',
    'measuredProperty',
    'statType',
    'measurementQualifier',
    'measurementDenominator',
    'constraintProperties',
)

# Trailing descriptive properties placed after all constraint properties.
_CANONICAL_TRAILING_STATVAR_PROPS = (
    'name',
    'description',
    'descriptionUrl',
    'alternateName',
)


def get_statvar_non_text_props(node: dict[str, Any]) -> set[str]:
    """Returns all non-text defining and constraint properties on a StatVar node."""
    ignore_props = set(mcf_file_util.TEXT_PROPS) | STATVAR_METADATA_PROPS
    return mcf_file_util.get_non_name_props(node, ignore_props=ignore_props)


def get_statvar_constraint_props(node: dict[str, Any]) -> set[str]:
    """Returns the constraint properties present on a StatisticalVariable node."""
    return mcf_file_util.get_non_name_props(
        node, ignore_props=NON_CONSTRAINT_STATVAR_PROPS)


# --- StatisticalVariable Normalization & Ordering ---


def reconcile_constraint_properties(
    dcid: str,
    raw_node: dict[str, str],
    counters: Optional[Counters] = None,
) -> dict[str, str]:
    """Reconciles declared constraintProperties against actual constraint properties.

    - If constraintProperties equals the full set of actual constraint properties
      on the node, it is autogenerated and stripped.
    - If constraintProperties is a proper subset of actual constraint properties,
      it is retained in normalized sorted order.
    - If constraintProperties contains properties not present on the node, it is
      retained so schema validation flags the inconsistency.
    """
    if 'constraintProperties' not in raw_node:
        return raw_node
    declared_raw = raw_node.get('constraintProperties', '')
    declared_cprops = {
        mcf_file_util.strip_namespace(p)
        for p in mcf_file_util.get_value_list(declared_raw)
        if p
    }
    actual_cprops = get_statvar_constraint_props(raw_node)
    if declared_cprops == actual_cprops:
        # Autogenerated and matches all non-text constraints: strip it.
        raw_node.pop('constraintProperties', None)
        if counters is not None:
            counters.add_counter(
                'statvar-stripped-autogenerated-constraintProperties', 1, dcid)
    elif declared_cprops < actual_cprops:
        # Proper subset: keep it as it may be user-configured.
        raw_node['constraintProperties'] = ','.join(
            mcf_file_util.add_namespace(p) for p in sorted(declared_cprops))
        if counters is not None:
            counters.add_counter('statvar-retained-subset-constraintProperties',
                                 1, dcid)
    else:
        # Contains properties outside actual_cprops: keep it so schema_checker
        # flags the invalid extra constraintProperties error.
        raw_node['constraintProperties'] = ','.join(
            mcf_file_util.add_namespace(p) for p in sorted(declared_cprops))
    return raw_node


def order_statvar_node(
    node: dict[str, str],
    dcid: str = '',
    ignore_comments: bool = False,
    quantity_range_to_dcid: bool = False,
) -> dict[str, str]:
    """Normalizes and orders a StatisticalVariable MCF node into canonical layout.

    Canonical property order:
      1. Node
      2. Core StatVar properties (typeOf, populationType, measuredProperty,
         statType, measurementQualifier, measurementDenominator,
         constraintProperties)
      3. Alphabetically sorted constraint/remaining properties
      4. Trailing text properties (name, description, descriptionUrl,
         alternateName)
    """
    normalized = mcf_file_util.normalize_mcf_node(
        node,
        ignore_comments=ignore_comments,
        quantity_range_to_dcid=quantity_range_to_dcid,
    )
    # Preserve original quoted text property values without re-splitting commas.
    for text_prop in mcf_file_util.TEXT_PROPS:
        if text_prop in node and node[text_prop]:
            normalized[text_prop] = node[text_prop]

    node_dcid = dcid or mcf_file_util.get_node_dcid(normalized)
    ordered_node: dict[str, str] = OrderedDict()
    if node_dcid:
        ordered_node['Node'] = mcf_file_util.add_namespace(
            mcf_file_util.strip_namespace(node_dcid))

    # Place core defining properties first.
    for first_prop in _CANONICAL_LEADING_STATVAR_PROPS:
        if first_prop in normalized:
            ordered_node[first_prop] = normalized.pop(first_prop)

    # Extract trailing descriptive properties to append after constraint PVs.
    saved_trailing: dict[str, str] = OrderedDict()
    for t_prop in _CANONICAL_TRAILING_STATVAR_PROPS:
        if t_prop in normalized:
            saved_trailing[t_prop] = normalized.pop(t_prop)

    # Add remaining (constraint) properties in alphabetical order.
    for prop, val in normalized.items():
        if prop not in ('Node', 'dcid'):
            ordered_node[prop] = val

    # Append trailing text properties at the end of the node.
    for t_prop, val in saved_trailing.items():
        ordered_node[t_prop] = val

    return ordered_node


def is_schemaless_statvar(dcid: str, node: dict[str, str]) -> bool:
    """Returns True if the StatisticalVariable is a schemaless StatVar.

    Schemaless StatVars either have an underscore in populationType or have a
    path-style measuredProperty identical to the StatVar DCID.
    """
    pop_type = mcf_file_util.strip_namespace(node.get('populationType', ''))
    mprop = mcf_file_util.strip_namespace(node.get('measuredProperty', ''))
    stripped_dcid = mcf_file_util.strip_namespace(dcid)
    return '_' in pop_type or (stripped_dcid.lower() == mprop.lower() and
                               '/' in mprop)


# --- StatisticalVariable Structural Validation ---


def check_statvar_required_props(
    dcid: str,
    node: dict[str, str],
    config: Optional[Union[ConfigMap, dict[str, Any]]] = None,
    counters: Optional[Counters] = None,
) -> list[dict[str, Any]]:
    """Checks required StatisticalVariable properties and valid statType value.

    Matches CheckRequiredProps and IsValidStatTypeVal in stat_var_checker_test.cc.
    """
    errors: list[dict[str, Any]] = []
    if not dcid or not node:
        if counters is not None:
            counters.add_counter('statvar-invalid-empty-node', 1)
        errors.append({
            'dcid': dcid or '',
            'property': 'Node',
            'error': 'Empty StatisticalVariable dcid or node',
        })
        return errors

    typeof_val = mcf_file_util.strip_namespace(node.get('typeOf', ''))
    if typeof_val != 'StatisticalVariable':
        if counters is not None:
            counters.add_counter('statvar-invalid-missing-typeof', 1, dcid)
        errors.append({
            'dcid': dcid,
            'property': 'typeOf',
            'error': f'Expected typeOf StatisticalVariable, got {typeof_val}',
        })
        return errors

    # Combine configured required properties with the mandatory StatVar triad.
    default_req_props = config_flags.get_default_config().get(
        'required_statvar_properties', ['measuredProperty', 'populationType'])
    cfg_req_props = (config.get('required_statvar_properties',
                                default_req_props)
                     if config else default_req_props)
    required_props = list(
        OrderedDict.fromkeys(
            list(cfg_req_props) +
            ['populationType', 'measuredProperty', 'statType']))

    for req_prop in required_props:
        val = str(node.get(req_prop, '')).strip()
        if not val:
            if counters is not None:
                counters.add_counter(f'statvar-invalid-missing-{req_prop}', 1,
                                     dcid)
            errors.append({
                'dcid': dcid,
                'property': req_prop,
                'error': f'Missing required property {req_prop}',
            })

    # Validate that statType is a known statistical measurement type.
    stat_type = mcf_file_util.strip_namespace(
        str(node.get('statType', '')).strip())
    if stat_type and ',' not in stat_type and stat_type not in VALID_STAT_TYPES:
        if counters is not None:
            counters.add_counter('statvar-invalid-statType', 1, dcid)
        errors.append({
            'dcid': dcid,
            'property': 'statType',
            'error': f'Invalid statType value: {stat_type}',
        })

    return errors


def check_statvar_property_values(
    dcid: str,
    node: dict[str, str],
    counters: Optional[Counters] = None,
) -> list[dict[str, Any]]:
    """Checks non-empty values, single-value non-text PVs, name count, and '&'/'__' syntax."""
    errors: list[dict[str, Any]] = []
    if not dcid or not node:
        return errors

    non_text_props = get_statvar_non_text_props(node)
    for prop, raw_val in node.items():
        if not prop or prop.startswith('#') or prop in ('Node', 'dcid'):
            continue
        val_str = str(raw_val).strip() if raw_val is not None else ''
        if not val_str:
            if counters is not None:
                counters.add_counter(f'statvar-invalid-empty-{prop}', 1, dcid)
            errors.append({
                'dcid': dcid,
                'property': prop,
                'error': f'Empty value for property {prop}',
            })
            continue

        # Warn if 'name' has multiple values (extra names belong in alternateName).
        if prop == 'name':
            name_vals = mcf_file_util.get_value_list(val_str)
            if len(name_vals) > 1:
                logging.warning(
                    'StatisticalVariable %s has multiple names %s; '
                    'statvars should have a single name and additional names '
                    'in alternateName.',
                    dcid,
                    name_vals,
                )
                if counters is not None:
                    counters.add_counter('warning-statvar-multiple-names', 1,
                                         dcid)

        # Enforce single-value and valid concatenated enum syntax on non-text PVs.
        if prop in non_text_props:
            val_list = mcf_file_util.get_value_list(val_str)
            if len(val_list) > 1:
                if counters is not None:
                    counters.add_counter(f'statvar-invalid-multi-value-{prop}',
                                         1, dcid)
                errors.append({
                    'dcid': dcid,
                    'property': prop,
                    'error':
                        f'Non-text property {prop} must have a single value, '
                        f'got: {val_str}',
                })
            if '&' in val_str and '__' in val_str:
                if counters is not None:
                    counters.add_counter('statvar-invalid-concatenated-enum', 1,
                                         dcid)
                errors.append({
                    'dcid': dcid,
                    'property': prop,
                    'error':
                        f'Concatenated enum value in {prop} cannot mix "&" and '
                        f'"__": {val_str}',
                })

    return errors


def check_statvar_constraint_properties(
    dcid: str,
    node: dict[str, str],
    counters: Optional[Counters] = None,
) -> list[dict[str, Any]]:
    """Checks that constraintProperties entries are valid constraint properties on the node.

    Matches CheckConstraintProperties in stat_var_checker_test.cc.
    """
    errors: list[dict[str, Any]] = []
    if not dcid or not node or 'constraintProperties' not in node:
        return errors

    cprop_raw = str(node.get('constraintProperties', '')).strip()
    declared_cprops = [
        mcf_file_util.strip_namespace(p)
        for p in mcf_file_util.get_value_list(cprop_raw)
        if p
    ]
    actual_cprops = get_statvar_constraint_props(node)
    for cprop in declared_cprops:
        # Every listed constraintProperty must exist on the node as a constraint.
        if cprop not in node or cprop not in actual_cprops:
            if counters is not None:
                counters.add_counter(
                    'statvar-invalid-constraintProperties-extra', 1, dcid)
            errors.append({
                'dcid': dcid,
                'property': 'constraintProperties',
                'error':
                    f'constraintProperties entry "{cprop}" is not a '
                    f'constraint property on {dcid} '
                    f'(actual constraint properties: {sorted(actual_cprops)})',
            })
            continue

        # Each constraint property must have a single reference or quantity value.
        cval = str(node.get(cprop, '')).strip()
        if ',' in cval or len(mcf_file_util.get_value_list(cval)) != 1:
            if counters is not None:
                counters.add_counter(
                    'statvar-invalid-constraintProperties-multi-val', 1, dcid)
            errors.append({
                'dcid':
                    dcid,
                'property':
                    cprop,
                'error':
                    f'Constraint property {cprop} has multiple values: {cval}',
            })
        if cval.startswith('"') and cval.endswith('"'):
            if counters is not None:
                counters.add_counter(
                    'statvar-invalid-constraintProperties-type', 1, dcid)
            errors.append({
                'dcid': dcid,
                'property': cprop,
                'error': f'Constraint property {cprop} must be a reference or '
                         f'quantity, not text: {cval}',
            })
    if set(declared_cprops) < actual_cprops and counters is not None:
        counters.add_counter('statvar-constraintProperties-subset', 1, dcid)

    return errors


def check_statvar_node(
    dcid: str,
    node: dict[str, str],
    config: Optional[Union[ConfigMap, dict[str, Any]]] = None,
    counters: Optional[Counters] = None,
) -> list[dict[str, Any]]:
    """Validates a single StatisticalVariable node against stat_var_checker_test.cc rules.

    Delegates to:
      1. check_statvar_required_props (non-empty node, typeOf, required props, statType)
      2. check_statvar_property_values (non-empty values, single-value non-text PVs, '&'/'__')
      3. check_statvar_constraint_properties (constraintProperties consistency)
    """
    if not dcid or not node:
        return check_statvar_required_props(dcid,
                                            node,
                                            config=config,
                                            counters=counters)
    typeof_val = mcf_file_util.strip_namespace(node.get('typeOf', ''))
    if typeof_val != 'StatisticalVariable':
        return check_statvar_required_props(dcid,
                                            node,
                                            config=config,
                                            counters=counters)

    errors: list[dict[str, Any]] = []
    errors.extend(
        check_statvar_required_props(dcid,
                                     node,
                                     config=config,
                                     counters=counters))
    errors.extend(check_statvar_property_values(dcid, node, counters=counters))
    errors.extend(
        check_statvar_constraint_properties(dcid, node, counters=counters))
    return errors


def is_valid_statvar_node(
    dcid: str,
    node: dict[str, str],
    config: Optional[Union[ConfigMap, dict[str, Any]]] = None,
    counters: Optional[Counters] = None,
) -> bool:
    """Returns True if the StatisticalVariable node passes all structural checks."""
    return not check_statvar_node(dcid, node, config=config, counters=counters)
