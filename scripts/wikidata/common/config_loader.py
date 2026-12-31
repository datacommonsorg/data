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
"""Loads and hashes place_types.json and extract_properties.json configs."""

import hashlib
import json
from typing import Any, Dict, Sequence, Set, Tuple


def _load_json_config(path: str,
                      required_keys: Sequence[str]) -> Dict[str, Any]:
    """Loads a JSON config file and validates that required dict sections exist."""
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    for required in required_keys:
        if required not in data or not isinstance(data[required], dict):
            raise ValueError(f'Missing or invalid "{required}" in {path}')
    return data


def load_place_types(path: str) -> Dict[str, Any]:
    """Loads and validates place_types.json."""
    return _load_json_config(path, ('base_types', 'excluded_types'))


def load_extract_properties(path: str) -> Dict[str, Any]:
    """Loads and validates extract_properties.json."""
    return _load_json_config(
        path,
        ('core_properties', 'external_id_properties', 'stat_properties',
         'rejected_properties'),
    )


def get_allowed_and_rejected_props(
    extract_props_cfg: Dict[str, Any],) -> Tuple[Set[str], Set[str]]:
    """Returns (allowed_property_ids, rejected_property_ids)."""
    allowed: Set[str] = set()
    for section in ('core_properties', 'external_id_properties',
                    'stat_properties'):
        allowed.update(extract_props_cfg.get(section, {}).keys())
    rejected = set(extract_props_cfg.get('rejected_properties', {}).keys())
    return allowed, rejected


def compute_config_hash(place_types_path: str,
                        extract_properties_path: str) -> str:
    """Computes a deterministic SHA256 hex digest over both Stage 1 configs."""
    pt = load_place_types(place_types_path)
    ep = load_extract_properties(extract_properties_path)
    canonical = json.dumps({
        'place_types': pt,
        'extract_properties': ep
    },
                           sort_keys=True,
                           separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()
