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
"""Stdlib-only secret redaction package for logs, URLs, configs, and CLI args."""

import importlib
import importlib.util
import os
import sys

_SUBMODULES = (
    'keys',
    'registry',
    'text',
    'containers',
    'cli',
    'logging_filter',
)


def _find_existing_canonical_module():
    """Returns the already-loaded canonical module if loaded under its alias."""
    alt_name = {
        'util.redaction': 'redaction',
        'redaction': 'util.redaction',
    }.get(__name__)
    if alt_name is None:
        return None, None
    existing = sys.modules.get(alt_name)
    if existing is None:
        return None, None
    existing_file = getattr(existing, '__file__', None)
    if (existing_file and
            os.path.realpath(existing_file) == os.path.realpath(__file__)):
        return alt_name, existing
    return None, None


_ALT_NAME, _EXISTING_MODULE = _find_existing_canonical_module()
if _EXISTING_MODULE is not None and _ALT_NAME is not None:
    sys.modules[__name__] = _EXISTING_MODULE
    for _sub in _SUBMODULES:
        _sub_mod = sys.modules.get(f'{_ALT_NAME}.{_sub}')
        if _sub_mod is not None:
            sys.modules[f'{__name__}.{_sub}'] = _sub_mod
else:
    from . import cli
    from . import containers
    from . import keys
    from . import logging_filter
    from . import registry
    from . import text

    REDACTED = keys.REDACTED
    SecretRedactingFilter = logging_filter.SecretRedactingFilter
    clear_registered_secrets = registry.clear_registered_secrets
    is_sensitive_key = keys.is_sensitive_key
    redact_cli_args = cli.redact_cli_args
    redact_config_string = cli.redact_config_string
    redact_dict = containers.redact_dict
    redact_headers = containers.redact_headers
    redact_http_params = containers.redact_http_params
    redact_text = text.redact_text
    redact_url = text.redact_url
    register_secrets = registry.register_secrets
    register_secrets_from_cli_args = cli.register_secrets_from_cli_args
    register_secrets_from_mapping = containers.register_secrets_from_mapping

    def _canonicalize_module_aliases() -> None:
        """Aliases 'redaction' and 'util.redaction' (and submodules) to one module.

        Ensures callers importing via either `from util import redaction` or
        `import redaction` share the exact same module objects and secret
        registry without polluting a shadowing `util` package.
        """
        self_module = sys.modules.get(__name__)
        if self_module is None:
            return
        if __name__ == 'util.redaction':
            sys.modules.setdefault('redaction', self_module)
            for sub in _SUBMODULES:
                sub_mod = sys.modules.get(f'util.redaction.{sub}')
                if sub_mod is not None:
                    sys.modules.setdefault(f'redaction.{sub}', sub_mod)
        elif __name__ == 'redaction':
            real_util_dir = os.path.realpath(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            util_pkg = sys.modules.get('util')
            if util_pkg is None:
                spec = importlib.util.find_spec('util')
                if spec is not None and spec.submodule_search_locations:
                    if any(
                            os.path.realpath(loc) == real_util_dir
                            for loc in spec.submodule_search_locations):
                        util_pkg = importlib.import_module('util')
            if util_pkg is not None:
                pkg_paths = getattr(util_pkg, '__path__', ())
                if any(
                        os.path.realpath(loc) == real_util_dir
                        for loc in pkg_paths):
                    sys.modules.setdefault('util.redaction', self_module)
                    for sub in _SUBMODULES:
                        sub_mod = sys.modules.get(f'redaction.{sub}')
                        if sub_mod is not None:
                            sys.modules.setdefault(f'util.redaction.{sub}',
                                                   sub_mod)
                    if not hasattr(util_pkg, 'redaction'):
                        util_pkg.redaction = self_module  # type: ignore[attr-defined]

    _canonicalize_module_aliases()

__all__ = [
    'REDACTED',
    'SecretRedactingFilter',
    'clear_registered_secrets',
    'is_sensitive_key',
    'redact_cli_args',
    'redact_config_string',
    'redact_dict',
    'redact_headers',
    'redact_http_params',
    'redact_text',
    'redact_url',
    'register_secrets',
    'register_secrets_from_cli_args',
    'register_secrets_from_mapping',
]
