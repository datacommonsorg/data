# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Shared config loading helper for CDC environmental health imports."""

import json
import os
import sys

from absl import logging

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_UTIL_DIR = os.path.abspath(os.path.join(_MODULE_DIR, '../../../util'))
if _UTIL_DIR not in sys.path:
    sys.path.append(_UTIL_DIR)
import file_util


def load_configs(config_file: str,
                 importname: str,
                 module_dir: str = _MODULE_DIR) -> list:
    """Loads import_configs.json, resolving script-relative paths and fallback."""
    resolved = config_file
    if (not resolved.startswith('gs://') and not os.path.isabs(resolved) and
            not os.path.exists(resolved)):
        resolved = os.path.join(module_dir, resolved)
    logging.info('Loading config: %s', resolved)
    with file_util.FileIO(resolved, 'r') as f:
        configs = json.load(f)
    if not any(c.get('import_name') == importname for c in configs):
        local_cfg = os.path.join(module_dir, 'import_configs.json')
        if os.path.exists(local_cfg) and os.path.abspath(
                local_cfg) != os.path.abspath(resolved):
            logging.info('Import %s not found in %s; loading local config %s',
                         importname, resolved, local_cfg)
            with file_util.FileIO(local_cfg, 'r') as f:
                configs = json.load(f)
    return configs
