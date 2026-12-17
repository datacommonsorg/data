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
"""Utilities for redacting secrets from logs, URLs, HTTP metadata, and CLI args.

This module uses only the Python standard library so it can be imported in
minimal runtime environments.
"""

import ast
from collections.abc import Callable, Iterable, Mapping, Sequence
import dataclasses
import importlib
import importlib.util
import json
import logging
import numbers
import os
import re
import sys
import threading
import traceback
from typing import Any, Optional
import urllib.parse

REDACTED = '[REDACTED]'

# === Module canonicalization & secret registry ===

_MIN_SECRET_LENGTH = 8
_SECRETS_LOCK = threading.Lock()
_REGISTERED_SECRETS: set[str] = set()
_REGISTRY_SNAPSHOT: tuple[tuple[str, ...],
                          Optional[re.Pattern[str]]] = ((), None)


def _canonicalize_module_aliases() -> None:
    """Ensures 'redaction_util' and 'util.redaction_util' share one module."""
    self_module = sys.modules.get(__name__)
    if self_module is None:
        return
    if __name__ == 'util.redaction_util':
        sys.modules.setdefault('redaction_util', self_module)
    elif __name__ == 'redaction_util':
        sys.modules.setdefault('util.redaction_util', self_module)
        this_dir = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
        util_pkg = sys.modules.get('util')
        if util_pkg is None:
            spec = importlib.util.find_spec('util')
            if spec is not None and spec.submodule_search_locations:
                if any(
                        os.path.realpath(loc) == this_dir
                        for loc in spec.submodule_search_locations):
                    util_pkg = importlib.import_module('util')
        if util_pkg is not None:
            pkg_paths = getattr(util_pkg, '__path__', ())
            if any(os.path.realpath(loc) == this_dir for loc in pkg_paths):
                if not hasattr(util_pkg, 'redaction_util'):
                    util_pkg.redaction_util = self_module  # type: ignore[attr-defined]


_canonicalize_module_aliases()


def _compile_secrets_regex(secrets: Iterable[str]) -> Optional[re.Pattern[str]]:
    ordered = sorted(set(secrets), key=len, reverse=True)
    if not ordered:
        return None
    return re.compile('|'.join(re.escape(secret) for secret in ordered))


def register_secrets(*values: str) -> None:
    """Registers runtime secret values to be scrubbed from text and logs.

    Ignores None, non-string values, whitespace-only strings, strings shorter
    than 8 characters after stripping surrounding whitespace, and substrings of
    REDACTED. Also registers the URL-encoded form of each secret when distinct.
    """
    global _REGISTERED_SECRETS, _REGISTRY_SNAPSHOT
    candidates: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        stripped = value.strip()
        if len(stripped) < _MIN_SECRET_LENGTH or stripped in REDACTED:
            continue
        candidates.append(stripped)
        encoded = urllib.parse.quote(stripped, safe='')
        if (encoded != stripped and len(encoded) >= _MIN_SECRET_LENGTH and
                encoded not in REDACTED):
            candidates.append(encoded)
    if not candidates:
        return
    with _SECRETS_LOCK:
        updated = _REGISTERED_SECRETS | set(candidates)
        if len(updated) == len(_REGISTERED_SECRETS):
            return
        ordered = tuple(sorted(updated, key=len, reverse=True))
        pattern = _compile_secrets_regex(ordered)
        _REGISTERED_SECRETS = updated
        _REGISTRY_SNAPSHOT = (ordered, pattern)


def _collect_secrets_from_obj(
    obj: Any,
    collected: list[str],
    *,
    under_sensitive_key: bool = False,
    seen: Optional[set[int]] = None,
) -> None:
    """Recursively collects string values under sensitive keys into collected."""
    if isinstance(obj, str):
        if under_sensitive_key and obj:
            collected.append(obj)
        return
    if not isinstance(obj, (Mapping, list, tuple, set, frozenset)):
        return
    if seen is None:
        seen = set()
    obj_id = id(obj)
    if obj_id in seen:
        return
    seen.add(obj_id)
    try:
        if isinstance(obj, Mapping):
            for key, value in obj.items():
                sensitive = under_sensitive_key or is_sensitive_key(
                    _key_as_str(key))
                _collect_secrets_from_obj(
                    value,
                    collected,
                    under_sensitive_key=sensitive,
                    seen=seen,
                )
        else:
            for item in obj:
                _collect_secrets_from_obj(
                    item,
                    collected,
                    under_sensitive_key=under_sensitive_key,
                    seen=seen,
                )
    finally:
        seen.remove(obj_id)


def register_secrets_from_mapping(mapping: Optional[Mapping[str, Any]]) -> None:
    """Recursively registers string values under sensitive keys in mapping."""
    if not isinstance(mapping, Mapping):
        return
    collected: list[str] = []
    _collect_secrets_from_obj(mapping, collected)
    if collected:
        register_secrets(*collected)


def clear_registered_secrets() -> None:
    """Clears all runtime-registered secret values."""
    global _REGISTERED_SECRETS, _REGISTRY_SNAPSHOT
    with _SECRETS_LOCK:
        _REGISTERED_SECRETS = set()
        _REGISTRY_SNAPSHOT = ((), None)


def _scrub_registered_and_extra_secrets(
        text: str,
        extra_secrets: Iterable[str] = (),
) -> str:
    """Replaces registered runtime secrets and explicit extra_secrets."""
    if extra_secrets is None:
        raw_extras: Iterable[Any] = ()
    elif isinstance(extra_secrets, str):
        raw_extras = (extra_secrets,)
    elif isinstance(extra_secrets, (bytes, bytearray)):
        decoded = bytes(extra_secrets).decode('utf-8', errors='ignore')
        raw_extras = (decoded,) if decoded else ()
    else:
        raw_extras = extra_secrets

    cleaned_extras: list[str] = []
    for secret in raw_extras:
        if not isinstance(secret, str):
            continue
        stripped = secret.strip()
        if stripped and stripped not in REDACTED:
            cleaned_extras.append(stripped)

    registered, pattern = _REGISTRY_SNAPSHOT
    if not cleaned_extras:
        if pattern is None:
            return text
        if not any(secret in text for secret in registered):
            return text
        return pattern.sub(REDACTED, text)

    combined = set(registered)
    combined.update(cleaned_extras)
    if not any(secret in text for secret in combined):
        return text
    combined_pattern = _compile_secrets_regex(combined)
    if combined_pattern is None:
        return text
    return combined_pattern.sub(REDACTED, text)


# === Key classification ===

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
    'continuation_token',
    'max_tokens',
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
    'pwd',
})

_CAMEL_ACRONYM_RE = re.compile(r'([A-Z]+)([A-Z][a-z])')
_CAMEL_BOUNDARY_RE = re.compile(r'([a-z0-9])([A-Z])')
_KEY_SEPARATOR_RE = re.compile(r'[-.\s_]+')


def _normalize_key(key: str) -> str:
    """Normalizes a key name to lowercase snake_case."""
    normalized = _CAMEL_ACRONYM_RE.sub(r'\1_\2', key.strip())
    normalized = _CAMEL_BOUNDARY_RE.sub(r'\1_\2', normalized)
    return _KEY_SEPARATOR_RE.sub('_', normalized.lower()).strip('_')


def is_sensitive_key(key: str) -> bool:
    """Returns True if key name matches a known credential/secret pattern."""
    if not isinstance(key, str) or not key or '://' in key:
        return False
    normalized = _normalize_key(key)
    if not normalized:
        return False
    if (normalized in _NON_SECRET_KEYS or
            normalized.endswith(_NON_SECRET_KEY_SUFFIXES)):
        return False
    return any(pattern in normalized for pattern in _SENSITIVE_KEY_SUBSTRINGS)


def _is_sensitive_header(name: str) -> bool:
    """Returns True if an HTTP header name is sensitive."""
    if not isinstance(name, str) or not name:
        return False
    return (name.strip().lower() in _SENSITIVE_HEADER_NAMES or
            is_sensitive_key(name))


def _is_sensitive_http_param(name: str) -> bool:
    """Returns True if an HTTP query or fragment parameter name is sensitive."""
    if not isinstance(name, str) or not name:
        return False
    normalized = _normalize_key(name)
    if not normalized:
        return False
    if (normalized in _SENSITIVE_QUERY_PARAM_NAMES or
            normalized.endswith('_signature')):
        return True
    return is_sensitive_key(name)


def _is_sensitive_cli_flag(flag: str) -> bool:
    """Returns True if a CLI flag name is sensitive."""
    name = flag.lstrip('-').strip()
    if not name:
        return False
    return name.lower() == 'key' or is_sensitive_key(name)


# === Auth-token & URL redaction ===

# Standard prefix shared by Google API keys (e.g. Maps, Gemini, Data Commons).
_GOOGLE_API_KEY_PREFIX = 'AIza'
_GOOGLE_API_KEY_RE = re.compile(_GOOGLE_API_KEY_PREFIX + r'[0-9A-Za-z_-]{30,}')
_GITHUB_TOKEN_RE = re.compile(r'(?:(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}'
                              r'|github_pat_[0-9A-Za-z_]{20,})')
_BEARER_TOKEN_RE = re.compile(
    r'(\bBearer[ \t]+)[A-Za-z0-9._~+/=-]{16,}',
    re.IGNORECASE,
)
_BASIC_AUTH_RE = re.compile(
    r'(\b(?:Proxy-)?Authorization["\']?\s*[:=]\s*["\']?Basic[ \t]+)'
    r'[A-Za-z0-9+/=-]{8,}',
    re.IGNORECASE,
)

# Anchored scheme prefix (bounded to avoid O(N^2) backtracking on long runs).
_URL_SCHEME_PREFIX = r'(?<![a-zA-Z0-9+.-])[a-zA-Z][a-zA-Z0-9+.-]{0,31}://'
_URL_BRACKET_ATOM = r'(?:\[REDACTED\]|\[[0-9A-Fa-f:.%]{2,64}\])'
_INLINE_URL_RE = re.compile(
    _URL_SCHEME_PREFIX + f'(?:{_URL_BRACKET_ATOM}|' + r'[^\s/?#"\'<>)\]},;])+'
    r'(?:[/?#]' + f'(?:{_URL_BRACKET_ATOM}|' +
    r'[^\s"\'<>)\]},;]|,(?![a-zA-Z][a-zA-Z0-9+.-]{0,31}://))*)?')
_URL_USERINFO_RE = re.compile(f'({_URL_SCHEME_PREFIX})'
                              r'([^\s/?#"\'<>)\]},;]+@)')
_URL_QUERY_PARAM_RE = re.compile(r'([?&#;])([^=&#;\s"\'<>()\[\]{},]{1,128})='
                                 r'((?:\[REDACTED\]|[^&#;\s"\'<>)\]},])*)')
_QUERY_SPLIT_RE = re.compile(r'([&;])')

# Path-embedded secret patterns (parsed URL paths vs. free-form text).
_URL_SEG = r'(\[REDACTED\]|[^/?#\s"\'<>)\]},;]+)'
_URL_PATH_PARSED_RE = re.compile(
    r'(/api/area/csv/|/key/)(?:\[REDACTED\]|[^/?#]+)(?=/|$)',
    re.IGNORECASE,
)
_URL_PATH_FALLBACK_RE = re.compile(
    r'(/api/area/csv/|/key/)' + _URL_SEG + r'(?=/|$|[?#\s"\'<>)\]},;])',
    re.IGNORECASE,
)
_URL_PATH_FIRMS_RE = re.compile(
    r'(/api/area/csv/)' + _URL_SEG + r'(?=/|$|[?#\s"\'<>)\]},;])',
    re.IGNORECASE,
)
_URL_PATH_KEY_TEXT_RE = re.compile(
    r'(/key/)(?:\[REDACTED\]|[^/?#\s"\'<>)\]},;]+)(?=/|[?#])',
    re.IGNORECASE,
)
_URLLIB3_PATH_KEY_RE = re.compile(
    r'(\bwith url:\s*(?:/[^\s"\'<>)\]},;]*)?/key/)' + _URL_SEG,
    re.IGNORECASE,
)
_TRAILING_URL_PUNCTUATION = '.,:;!?'


def _mask_preserving_punct(prefix: str, value: str) -> Optional[str]:
    """Replaces value with REDACTED while keeping trailing sentence punctuation."""
    stripped = value.rstrip(_TRAILING_URL_PUNCTUATION)
    if not stripped:
        return None
    return f'{prefix}{REDACTED}{value[len(stripped):]}'


def _replace_path_secret(match: re.Match[str]) -> str:
    return _mask_preserving_punct(match.group(1),
                                  match.group(2)) or match.group(0)


def _scrub_secret_patterns(text: str) -> str:
    """Scrubs high-precision credential patterns from text."""
    if _GOOGLE_API_KEY_PREFIX in text:
        text = _GOOGLE_API_KEY_RE.sub(REDACTED, text)
    if 'gh' in text or 'github_pat_' in text:
        text = _GITHUB_TOKEN_RE.sub(REDACTED, text)
    if 'b' in text or 'B' in text:
        lower = text.lower()
        if 'bearer' in lower:
            text = _BEARER_TOKEN_RE.sub(r'\g<1>' + REDACTED, text)
        if 'basic' in lower and 'authorization' in lower:
            text = _BASIC_AUTH_RE.sub(r'\g<1>' + REDACTED, text)
    return text


def _scrub_url_path(
    path: str,
    *,
    parsed: bool = False,
    match_end: bool = False,
) -> str:
    """Masks known path-embedded secret segments."""
    if '/' not in path:
        return path
    lower = path.lower()
    has_firms = '/api/area/csv/' in lower
    has_key = '/key/' in lower
    if not (has_firms or has_key):
        return path
    if parsed:
        return _URL_PATH_PARSED_RE.sub(r'\g<1>' + REDACTED, path)
    if match_end:
        return _URL_PATH_FALLBACK_RE.sub(_replace_path_secret, path)
    if has_firms:
        path = _URL_PATH_FIRMS_RE.sub(_replace_path_secret, path)
    if has_key:
        path = _URL_PATH_KEY_TEXT_RE.sub(r'\g<1>' + REDACTED, path)
        if 'with url:' in lower:
            path = _URLLIB3_PATH_KEY_RE.sub(_replace_path_secret, path)
    return path


def _redact_query_param_match(match: re.Match[str]) -> str:
    prefix, name, value = match.group(1), match.group(2), match.group(3)
    if not value or not _is_sensitive_http_param(urllib.parse.unquote(name)):
        return match.group(0)
    return _mask_preserving_punct(f'{prefix}{name}=', value) or match.group(0)


def _scrub_query_params(text: str, *, include_semicolon: bool = False) -> str:
    """Masks sensitive query/fragment parameters via single-source key check."""
    if '=' not in text or not ('?' in text or '&' in text or '#' in text or
                               (include_semicolon and ';' in text)):
        return text
    return _URL_QUERY_PARAM_RE.sub(_redact_query_param_match, text)


def _scrub_query_param_value(value: str) -> str:
    """Scrubs embedded secrets from a non-sensitive query parameter value."""
    if not value:
        return value
    scrubbed = _scrub_url_fallback(value)
    if scrubbed != value:
        return scrubbed
    if '%' in value:
        unquoted = urllib.parse.unquote(value)
        if unquoted != value:
            scrubbed_unquoted = _scrub_url_fallback(unquoted)
            if scrubbed_unquoted != unquoted:
                return urllib.parse.quote(scrubbed_unquoted, safe=':/?&=+[],')
    return value


def _redact_query_string(raw: str) -> str:
    """Redacts sensitive parameter values in a URL query or fragment string."""
    parts = _QUERY_SPLIT_RE.split(raw)
    changed = False
    for idx in range(0, len(parts), 2):
        segment = parts[idx]
        if '=' not in segment:
            scrubbed = _scrub_url_fallback(segment)
        else:
            name, value = segment.split('=', 1)
            if _is_sensitive_http_param(urllib.parse.unquote(name)):
                scrubbed = f'{name}={REDACTED}' if value else segment
            else:
                scrubbed = f'{name}={_scrub_query_param_value(value)}'
        if scrubbed != segment:
            parts[idx] = scrubbed
            changed = True
    return ''.join(parts) if changed else raw


def _scrub_url_fallback(url: str) -> str:
    """Regex-based URL scrubbing fallback when urlsplit cannot parse a URL."""
    scrubbed = url
    if '://' in scrubbed and '@' in scrubbed:
        scrubbed = _URL_USERINFO_RE.sub(r'\g<1>' + REDACTED + '@', scrubbed)
    scrubbed = _scrub_query_params(scrubbed, include_semicolon=True)
    if '/' in scrubbed:
        scrubbed = _scrub_url_path(scrubbed, match_end=True)
    scrubbed = _scrub_secret_patterns(scrubbed)
    scrubbed = _scrub_registered_and_extra_secrets(scrubbed)
    return scrubbed


def _redact_url_fragment(fragment: str) -> str:
    """Redacts secrets inside a parsed URL fragment component."""
    if '?' in fragment:
        frag_path, frag_query = fragment.split('?', 1)
        return (f'{_scrub_url_path(frag_path, parsed=True)}'
                f'?{_redact_query_string(frag_query)}')
    if '=' in fragment:
        return _redact_query_string(fragment)
    return _scrub_url_fallback(fragment)


def redact_url(url: str) -> str:
    """Redacts credentials, sensitive query/fragment params, and secret paths."""
    if not isinstance(url, str) or not url:
        return url

    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return _scrub_url_fallback(url)

    changed = False

    netloc = parts.netloc
    if '@' in netloc:
        _, hostport = netloc.rsplit('@', 1)
        new_netloc = f'{REDACTED}@{hostport}'
        if new_netloc != netloc:
            netloc = new_netloc
            changed = True

    path = _scrub_url_path(parts.path, parsed=True)
    if path != parts.path:
        changed = True

    query = parts.query
    if query:
        scrubbed_query = _redact_query_string(query)
        if scrubbed_query != query:
            query = scrubbed_query
            changed = True

    fragment = parts.fragment
    if fragment:
        scrubbed_fragment = _redact_url_fragment(fragment)
        if scrubbed_fragment != fragment:
            fragment = scrubbed_fragment
            changed = True

    result = (urllib.parse.urlunsplit(
        (parts.scheme, netloc, path, query, fragment)) if changed else url)
    result = _scrub_secret_patterns(result)
    result = _scrub_registered_and_extra_secrets(result)
    return result


# === Text redaction ===


def _redact_inline_url_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    stripped = raw.rstrip(_TRAILING_URL_PUNCTUATION)
    trailing = raw[len(stripped):]
    if not stripped:
        return raw
    return redact_url(stripped) + trailing


def redact_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrubs URLs, known credential patterns, and registered secrets."""
    if not isinstance(text, str) or not text:
        return text

    scrubbed = text
    if '://' in scrubbed:
        scrubbed = _INLINE_URL_RE.sub(_redact_inline_url_match, scrubbed)
        if '://' in scrubbed and '@' in scrubbed:
            scrubbed = _URL_USERINFO_RE.sub(r'\g<1>' + REDACTED + '@', scrubbed)
    scrubbed = _scrub_query_params(scrubbed)
    if '/' in scrubbed:
        scrubbed = _scrub_url_path(scrubbed, match_end=False)
    scrubbed = _scrub_secret_patterns(scrubbed)
    scrubbed = _scrub_registered_and_extra_secrets(scrubbed, extra_secrets)
    return scrubbed


# === Container, header & HTTP parameter redaction ===

_MAX_REDACTION_DEPTH = 64


def _key_as_str(key: Any) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, (bytes, bytearray)):
        return key.decode('utf-8', errors='replace')
    return str(key)


def _redact_dict_key(key: Any) -> Any:
    if isinstance(key, str):
        return redact_text(key)
    if isinstance(key, bytes):
        decoded = key.decode('utf-8', errors='replace')
        scrubbed = redact_text(decoded)
        return scrubbed.encode('utf-8') if scrubbed != decoded else key
    return key


def _redact_parsed_url_tuple(
    obj: urllib.parse.ParseResult | urllib.parse.SplitResult,
) -> urllib.parse.ParseResult | urllib.parse.SplitResult:
    netloc = obj.netloc
    if '@' in netloc:
        _, hostport = netloc.rsplit('@', 1)
        netloc = f'{REDACTED}@{hostport}'
    path = _scrub_url_path(obj.path, parsed=True)
    query = _redact_query_string(obj.query) if obj.query else obj.query
    fragment = (_redact_url_fragment(obj.fragment)
                if obj.fragment else obj.fragment)
    if isinstance(obj, urllib.parse.ParseResult):
        params = _redact_query_string(obj.params) if obj.params else obj.params
        raw_fields: tuple[Any, ...] = (
            obj.scheme,
            netloc,
            path,
            params,
            query,
            fragment,
        )
    else:
        raw_fields = (obj.scheme, netloc, path, query, fragment)
    scrubbed_fields = tuple(
        _scrub_registered_and_extra_secrets(_scrub_secret_patterns(field))
        if isinstance(field, str) else field for field in raw_fields)
    return type(obj)(*scrubbed_fields)


def _redact_value(
    obj: Any,
    *,
    force_redact_strings: bool = False,
    redact_exceptions: bool = False,
    key_matcher: Callable[[str], bool] = is_sensitive_key,
    redact_numbers_under_sensitive: bool = False,
    seen: Optional[set[int]] = None,
    depth: int = 0,
) -> Any:
    """Recursively returns a redacted copy of obj without mutating inputs."""
    if depth > _MAX_REDACTION_DEPTH:
        return '<max depth exceeded>'

    if obj is None or isinstance(obj, bool):
        return obj

    if isinstance(obj, (int, float, numbers.Number)):
        if force_redact_strings and redact_numbers_under_sensitive:
            return REDACTED
        return obj

    if isinstance(obj, str):
        if force_redact_strings:
            return REDACTED if obj else obj
        return redact_text(obj)

    if isinstance(obj, (bytes, bytearray)):
        if force_redact_strings:
            if obj:
                return REDACTED
            return bytearray() if isinstance(obj, bytearray) else obj
        decoded = obj.decode('utf-8', errors='replace')
        scrubbed = redact_text(decoded)
        if scrubbed != decoded:
            encoded = scrubbed.encode('utf-8')
            return bytearray(encoded) if isinstance(obj, bytearray) else encoded
        return bytearray(obj) if isinstance(obj, bytearray) else obj

    if isinstance(obj, BaseException):
        if redact_exceptions:
            return redact_text(str(obj))
        return obj

    if isinstance(obj, (urllib.parse.ParseResult, urllib.parse.SplitResult)):
        return _redact_parsed_url_tuple(obj)

    is_dc = dataclasses.is_dataclass(obj) and not isinstance(obj, type)
    if is_dc or isinstance(obj, (Mapping, list, tuple, set, frozenset)):
        if seen is None:
            seen = set()
        obj_id = id(obj)
        if obj_id in seen:
            return '<circular reference>'
        seen.add(obj_id)
        try:
            next_depth = depth + 1

            def _recurse(item: Any,
                         *,
                         force: bool = force_redact_strings) -> Any:
                return _redact_value(
                    item,
                    force_redact_strings=force,
                    redact_exceptions=redact_exceptions,
                    key_matcher=key_matcher,
                    redact_numbers_under_sensitive=(
                        redact_numbers_under_sensitive),
                    seen=seen,
                    depth=next_depth,
                )

            if is_dc:
                dc_result: dict[str, Any] = {}
                for field in dataclasses.fields(obj):
                    if not hasattr(obj, field.name):
                        continue
                    sensitive = force_redact_strings or key_matcher(field.name)
                    dc_result[field.name] = _recurse(getattr(obj, field.name),
                                                     force=sensitive)
                return dc_result

            if isinstance(obj, Mapping):
                result: dict[Any, Any] = {}
                for key, value in obj.items():
                    sensitive = force_redact_strings or key_matcher(
                        _key_as_str(key))
                    result[_redact_dict_key(key)] = _recurse(value,
                                                             force=sensitive)
                return result

            if isinstance(obj, tuple) and hasattr(obj, '_fields'):
                redacted_values = [
                    _recurse(
                        field_value,
                        force=force_redact_strings or
                        key_matcher(str(field_name)),
                    ) for field_name, field_value in zip(obj._fields, obj)
                ]
                try:
                    return type(obj)(*redacted_values)
                except (TypeError, ValueError):
                    return tuple(redacted_values)

            if isinstance(obj, (set, frozenset)):
                redacted_items = []
                for item in obj:
                    redacted_item = _recurse(item)
                    try:
                        hash(redacted_item)
                    except TypeError:
                        redacted_item = repr(redacted_item)
                    redacted_items.append(redacted_item)
                return (set(redacted_items)
                        if isinstance(obj, set) else frozenset(redacted_items))

            ctor: Any = list if isinstance(obj, list) else tuple
            return ctor(_recurse(item) for item in obj)
        finally:
            seen.remove(obj_id)

    return obj


def redact_dict(obj: Any) -> Any:
    """Returns a recursively redacted copy of a dict/container structure."""
    return _redact_value(obj)


def redact_headers(
        headers: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """Returns a redacted copy of an HTTP headers mapping."""
    if headers is None:
        return None
    return _redact_value(
        headers,
        key_matcher=_is_sensitive_header,
        redact_numbers_under_sensitive=True,
    )


def redact_http_params(params: Any) -> Any:
    """Returns a redacted copy of HTTP query parameters (mapping or pairs)."""
    if params is None:
        return None
    if isinstance(params, Mapping):
        return _redact_value(
            params,
            key_matcher=_is_sensitive_http_param,
            redact_numbers_under_sensitive=True,
        )
    if isinstance(params, (list, tuple)):
        redacted_pairs: list[Any] = []
        for item in params:
            if isinstance(item, tuple) and len(item) == 2:
                key, value = item
                sensitive = _is_sensitive_http_param(_key_as_str(key))
                redacted_pairs.append((
                    _redact_dict_key(key),
                    _redact_value(
                        value,
                        force_redact_strings=sensitive,
                        key_matcher=_is_sensitive_http_param,
                        redact_numbers_under_sensitive=True,
                    ),
                ))
            else:
                redacted_pairs.append(
                    _redact_value(
                        item,
                        key_matcher=_is_sensitive_http_param,
                        redact_numbers_under_sensitive=True,
                    ))
        return redacted_pairs if isinstance(params,
                                            list) else tuple(redacted_pairs)
    if isinstance(params, str):
        return (_redact_query_string(params)
                if '=' in params else redact_text(params))
    return _redact_value(
        params,
        key_matcher=_is_sensitive_http_param,
        redact_numbers_under_sensitive=True,
    )


# === CLI argument redaction ===

_SHORT_FLAG_RE = re.compile(r'^-[a-zA-Z]$')
_ENV_ASSIGNMENT_RE = re.compile(r'^([A-Za-z_][A-Za-z0-9_.-]*)=(.+)$', re.DOTALL)
_CONFIG_QUOTED_PAIR_RE = re.compile(
    r'(["\'])([A-Za-z0-9_.-]{1,128})\1(\s*:\s*)(["\'])((?:\\.|(?!\4)[^\\])*?)\4'
)
_CONFIG_KV_PAIR_RE = re.compile(
    r'(?<![A-Za-z0-9_.-])([A-Za-z_][A-Za-z0-9_.-]{0,127})='
    r'(?:(["\'])((?:\\.|(?!\2)[^\\])*?)\2|([^\s,;}\])\&#"\']+))')


def _coerce_cli_arg(arg: Any) -> str:
    if isinstance(arg, str):
        return arg
    if isinstance(arg, os.PathLike):
        raw = os.fspath(arg)
        return (raw.decode('utf-8', errors='replace')
                if isinstance(raw, bytes) else raw)
    if isinstance(arg, (bytes, bytearray)):
        return arg.decode('utf-8', errors='replace')
    return str(arg)


def _looks_like_cli_flag(token: str) -> bool:
    return token.startswith('--') or bool(_SHORT_FLAG_RE.match(token))


def _try_parse_inline_container(value: str) -> Optional[tuple[str, Any, bool]]:
    """Tries to parse an inline JSON/Python dict or list string.

    Returns (outer_quote, parsed_obj, is_json) or None.
    """
    stripped = value.strip()
    if len(stripped) < 2:
        return None

    outer_quote = ''
    inner = stripped
    if stripped[0] in ('"', "'") and stripped[-1] == stripped[0]:
        candidate = stripped[1:-1].strip()
        if ((candidate.startswith('{') and candidate.endswith('}')) or
            (candidate.startswith('[') and candidate.endswith(']'))):
            outer_quote = stripped[0]
            inner = candidate

    is_container = ((inner.startswith('{') and inner.endswith('}')) or
                    (inner.startswith('[') and inner.endswith(']')))
    if not is_container:
        return None

    try:
        parsed = json.loads(inner)
        if isinstance(parsed, (dict, list)):
            return (outer_quote, parsed, True)
    except (ValueError, TypeError, MemoryError, RecursionError):
        pass

    try:
        parsed = ast.literal_eval(inner)
        if isinstance(parsed, (dict, list, tuple)):
            return (outer_quote, parsed, False)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        pass

    return None


def _redact_config_quoted_pair(match: re.Match[str]) -> str:
    key_quote, key, sep, val_quote, val = (
        match.group(1),
        match.group(2),
        match.group(3),
        match.group(4),
        match.group(5),
    )
    if not val or not is_sensitive_key(key):
        return match.group(0)
    return f'{key_quote}{key}{key_quote}{sep}{val_quote}{REDACTED}{val_quote}'


def _redact_config_kv_pair(match: re.Match[str]) -> str:
    key = match.group(1)
    if not is_sensitive_key(key):
        return match.group(0)
    val_quote = match.group(2)
    if val_quote:
        val = match.group(3)
        return (f'{key}={val_quote}{REDACTED}{val_quote}'
                if val else match.group(0))
    val = match.group(4)
    return _mask_preserving_punct(f'{key}=', val) or match.group(0)


def redact_config_string(value: str) -> str:
    """Redacts secrets from inline JSON/Python containers or key=val strings."""
    if not isinstance(value, str) or not value:
        return value

    parsed_info = _try_parse_inline_container(value)
    if parsed_info is not None:
        outer_quote, parsed, is_json = parsed_info
        redacted = redact_dict(parsed)
        formatted = json.dumps(redacted) if is_json else repr(redacted)
        return f'{outer_quote}{formatted}{outer_quote}'

    scrubbed = value
    if ':' in scrubbed:
        scrubbed = _CONFIG_QUOTED_PAIR_RE.sub(_redact_config_quoted_pair,
                                              scrubbed)
    if '=' in scrubbed:
        scrubbed = _CONFIG_KV_PAIR_RE.sub(_redact_config_kv_pair, scrubbed)
    return redact_text(scrubbed)


def redact_cli_args(args: Sequence[Any]) -> list[str]:
    """Returns a redacted copy of a CLI argument list without mutating input."""
    redacted: list[str] = []
    index = 0
    total = len(args)
    while index < total:
        arg = _coerce_cli_arg(args[index])

        if arg.startswith('-') and '=' in arg:
            flag, value = arg.split('=', 1)
            if _is_sensitive_cli_flag(flag):
                redacted.append(f'{flag}={REDACTED}' if value else arg)
            else:
                redacted.append(f'{flag}={redact_config_string(value)}')
            index += 1
            continue

        if arg.startswith('-') and _is_sensitive_cli_flag(arg):
            redacted.append(arg)
            if index + 1 < total:
                next_val = _coerce_cli_arg(args[index + 1])
                if not _looks_like_cli_flag(next_val):
                    redacted.append(REDACTED if next_val else next_val)
                    index += 2
                    continue
            index += 1
            continue

        env_match = _ENV_ASSIGNMENT_RE.match(arg)
        if env_match and is_sensitive_key(env_match.group(1)):
            redacted.append(f'{env_match.group(1)}={REDACTED}')
        else:
            redacted.append(redact_config_string(arg))
        index += 1

    return redacted


def register_secrets_from_cli_args(args: Sequence[Any]) -> None:
    """Extracts and registers runtime secrets present in CLI arguments."""
    if not args:
        return
    collected: list[str] = []

    def _collect_from_config(value: str) -> None:
        parsed_info = _try_parse_inline_container(value)
        if parsed_info is not None:
            _, parsed, _ = parsed_info
            _collect_secrets_from_obj(parsed, collected)
            return
        if ':' in value:
            for match in _CONFIG_QUOTED_PAIR_RE.finditer(value):
                if is_sensitive_key(match.group(2)) and match.group(5):
                    collected.append(match.group(5))
        if '=' in value:
            for match in _CONFIG_KV_PAIR_RE.finditer(value):
                if is_sensitive_key(match.group(1)):
                    val = match.group(3) if match.group(2) else match.group(4)
                    if val:
                        collected.append(val)

    index = 0
    total = len(args)
    while index < total:
        arg = _coerce_cli_arg(args[index])
        if arg.startswith('-') and '=' in arg:
            flag, value = arg.split('=', 1)
            if _is_sensitive_cli_flag(flag):
                if value:
                    collected.append(value)
            else:
                _collect_from_config(value)
            index += 1
            continue

        if arg.startswith('-') and _is_sensitive_cli_flag(arg):
            if index + 1 < total:
                next_val = _coerce_cli_arg(args[index + 1])
                if not _looks_like_cli_flag(next_val):
                    if next_val:
                        collected.append(next_val)
                    index += 2
                    continue
            index += 1
            continue

        env_match = _ENV_ASSIGNMENT_RE.match(arg)
        if env_match and is_sensitive_key(env_match.group(1)):
            collected.append(env_match.group(2))
        else:
            _collect_from_config(arg)
        index += 1

    if collected:
        register_secrets(*collected)


# === Logging filter ===

_STANDARD_LOG_RECORD_ATTRS = frozenset(
    logging.LogRecord('', 0, '', 0, '', (), None).__dict__.keys()) | {
        'message',
        'asctime',
        '_dc_redacted',
    }


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts secrets from LogRecords before emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, '_dc_redacted', False):
            return True

        try:
            if not record.args and isinstance(record.msg, Mapping):
                record.msg = _redact_value(record.msg, redact_exceptions=True)
            else:
                if (isinstance(record.msg,
                               (Mapping, list, tuple, set, frozenset)) or
                    (dataclasses.is_dataclass(record.msg) and
                     not isinstance(record.msg, type))):
                    record.msg = _redact_value(record.msg,
                                               redact_exceptions=True)
                if record.args:
                    record.args = _redact_value(record.args,
                                                redact_exceptions=True)
                rendered = record.getMessage()
                record.msg = redact_text(rendered)
                record.args = ()

            if record.exc_text:
                record.exc_text = redact_text(record.exc_text)
                if record.exc_info:
                    record.exc_info = None
            elif (record.exc_info and isinstance(record.exc_info, tuple) and
                  len(record.exc_info) == 3 and
                  (record.exc_info[0] is not None or
                   record.exc_info[1] is not None)):
                formatted_exc = ''.join(
                    traceback.format_exception(*record.exc_info)).rstrip('\n')
                record.exc_text = redact_text(formatted_exc)
                record.exc_info = None

            if record.stack_info and isinstance(record.stack_info, str):
                record.stack_info = redact_text(record.stack_info)

            for key in list(record.__dict__.keys()):
                if key not in _STANDARD_LOG_RECORD_ATTRS:
                    record.__dict__[key] = _redact_value(
                        record.__dict__[key],
                        force_redact_strings=is_sensitive_key(key),
                        redact_exceptions=True,
                    )
        except Exception as exc:
            record.msg = (
                f'[REDACTED: log redaction failed ({type(exc).__name__})]')
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
            for key in list(record.__dict__.keys()):
                if key not in _STANDARD_LOG_RECORD_ATTRS:
                    del record.__dict__[key]

        record._dc_redacted = True
        return True
