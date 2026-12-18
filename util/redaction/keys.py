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
"""Key, header, HTTP parameter, and CLI flag sensitivity classification."""

import re

REDACTED = '[REDACTED]'

# Substrings matched against normalized snake_case config keys to identify
# secret-bearing fields. Intentionally excludes bare 'key' so non-secret
# operational '*_key' config fields are not masked.
_SENSITIVE_KEY_SUBSTRINGS = (
    'api_key',
    'apikey',
    'maps_key',
    'genai_key',
    'search_key',
    'access_key',
    'private_key',
    'auth_key',
    'subscription_key',
    'registration_key',
    'registrationkey',
    'secret',
    'token',
    'password',
    'passwd',
    'passphrase',
    'pwd',
    'credential',
    'authorization',
    'bearer',
    'cookie',
    'jsessionid',
    'session_id',
    'x_clientid',
    'x_client_id',
    'gh_pat',
)

# Exact normalized key names that match a sensitive substring above but hold
# operational flags, shell paths, pagination cursors, or Secret Manager names
# rather than raw credentials.
_NON_SECRET_KEYS = frozenset({
    'pwd',
    'oldpwd',
    'google_application_credentials',
    'strip_api_keys',
    'nostrip_api_keys',
    'ignore_tokens',
    'missing_tokens',
    'token_list',
    'get_tokens',
    'noget_tokens',
    'page_token',
    'next_page_token',
    'next_token',
    'continuation_token',
    'max_tokens',
    'max_output_tokens',
    'prompt_tokens',
    'completion_tokens',
    'total_tokens',
    'token_count',
    'tokenizer',
    'cookie_worked',
    'import_config_secret',
})

# Suffixes for normalized keys that point to file paths, directories, or Secret
# Manager resource identifiers rather than raw secret values.
_NON_SECRET_KEY_SUFFIXES = (
    '_path',
    '_file',
    '_dir',
    '_directory',
    '_resource',
    '_secret_name',
)

_SENSITIVE_HEADER_NAMES = frozenset({
    'authorization',
    'proxy-authorization',
    'x-api-key',
    'x-goog-api-key',
    'x-app-token',
    'x-clientid',
    'cookie',
    'set-cookie',
})

# Extra normalized parameter names that are sensitive in HTTP query/fragment
# positions beyond is_sensitive_key() (e.g. bare 'key', 'auth', 'sig', 'pwd').
_SENSITIVE_QUERY_PARAM_NAMES = frozenset({
    'key',
    'auth',
    'sig',
    'signature',
    'x_goog_signature',
    'x_amz_signature',
    'pwd',
})

# Splits acronym-to-word camelCase boundaries: "APIKey" -> "API_Key".
_CAMEL_ACRONYM_RE = re.compile(r'([A-Z])([A-Z][a-z])')
# Splits lowercase/digit-to-uppercase boundaries: "mapsKey" -> "maps_Key".
_CAMEL_BOUNDARY_RE = re.compile(r'([a-z0-9])([A-Z])')
# Collapses dashes, dots, whitespace, and underscores into a single "_".
# Example: "X-Goog.Api Key" -> "x_goog_api_key".
_KEY_SEPARATOR_RE = re.compile(r'[-.\s_]+')


def normalize_key(key: str) -> str:
    """Normalizes a key name to lowercase snake_case."""
    normalized = _CAMEL_ACRONYM_RE.sub(r'\1_\2', key.strip())
    normalized = _CAMEL_BOUNDARY_RE.sub(r'\1_\2', normalized)
    return _KEY_SEPARATOR_RE.sub('_', normalized.lower()).strip('_')


def is_sensitive_key(key: str) -> bool:
    """Returns True if key name matches a known credential/secret pattern."""
    if not isinstance(key, str) or not key or '://' in key:
        return False
    normalized = normalize_key(key)
    if not normalized:
        return False
    if (normalized in _NON_SECRET_KEYS or
            normalized.endswith(_NON_SECRET_KEY_SUFFIXES)):
        return False
    return any(pattern in normalized for pattern in _SENSITIVE_KEY_SUBSTRINGS)


def is_sensitive_header(name: str) -> bool:
    """Returns True if an HTTP header name is sensitive."""
    if not isinstance(name, str) or not name:
        return False
    return (name.strip().lower() in _SENSITIVE_HEADER_NAMES or
            is_sensitive_key(name))


def is_sensitive_http_param(name: str) -> bool:
    """Returns True if an HTTP query or fragment parameter name is sensitive."""
    if not isinstance(name, str) or not name:
        return False
    normalized = normalize_key(name)
    if not normalized:
        return False
    return (normalized in _SENSITIVE_QUERY_PARAM_NAMES or
            is_sensitive_key(name))


def is_sensitive_cli_flag(flag: str) -> bool:
    """Returns True if a CLI flag name is sensitive."""
    name = flag.lstrip('-').strip()
    if not name:
        return False
    return name.lower() == 'key' or is_sensitive_key(name)
