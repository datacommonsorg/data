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
from collections.abc import Iterable, Mapping, Sequence
import json
import logging
import numbers
import re
import threading
import traceback
from typing import Any, Optional
import urllib.parse

REDACTED = '[REDACTED]'

_MIN_SECRET_LENGTH = 8
_SECRETS_LOCK = threading.Lock()
_REGISTERED_SECRETS: set[str] = set()
_REGISTERED_SECRETS_RE: Optional[re.Pattern[str]] = None

# Substrings matched against normalized (lowercased, hyphen/space -> underscore)
# config keys to identify secret-bearing fields. Intentionally excludes bare
# 'key' so non-secret operational '*_key' config fields are not masked.
_SENSITIVE_KEY_SUBSTRINGS = (
    'api_key',
    'apikey',
    'maps_key',
    'genai_key',
    'search_key',
    'access_key',
    'private_key',
    'secret',
    'token',
    'password',
    'passwd',
    'pwd',
    'credential',
    'authorization',
    'auth_token',
    'bearer',
    'cookie',
    'x_api_key',
    'x_goog_api_key',
    'x_app_token',
    'x_clientid',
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

_SENSITIVE_QUERY_PARAM_NAMES = frozenset({
    'key',
    'api_key',
    'apikey',
    'api-key',
    'apitoken',
    'token',
    'access_token',
    'auth',
    'auth_token',
    'secret',
    'password',
    'passwd',
    'pwd',
    'sig',
    'signature',
    'credential',
    'client_secret',
})

_KEY_SEPARATOR_RE = re.compile(r'[-\s]+')

# High-precision token patterns for free-form text.
_GOOGLE_API_KEY_RE = re.compile(r'AIza[0-9A-Za-z_-]{30,}')
_GITHUB_TOKEN_RE = re.compile(r'(?:(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}'
                              r'|github_pat_[0-9A-Za-z_]{20,})')
_BEARER_TOKEN_RE = re.compile(
    r'(Bearer\s+)[A-Za-z0-9._~+/-]{16,}=*',
    re.IGNORECASE,
)

# Inline URL and URL-component patterns.
_INLINE_URL_RE = re.compile(
    r'[a-zA-Z][a-zA-Z0-9+.-]*://'
    r'(?:(?:\[REDACTED\]|\[[0-9A-Fa-f:]+\])|[^\s"\'<>)\]},;])+')
_URL_USERINFO_RE = re.compile(r'([a-zA-Z][a-zA-Z0-9+.-]*://)([^\s/?#"\'<>)]+@)')
_URL_QUERY_SECRET_RE = re.compile(
    r'([?&](?:key|auth|sig|signature|'
    r'[A-Za-z0-9_-]*(?:api_?key|api-key|maps_key|genai_key|search_key|'
    r'access_key|private_key|token|secret|password|passwd|pwd|credential))'
    r'=)(?:\[REDACTED\]|[^&\s#"\'<>)\]},;]+)',
    re.IGNORECASE,
)
_URL_PATH_KEY_END_RE = re.compile(
    r'(/key/)(?:\[REDACTED\]|[^/?#\s"\'<>)\]},;]+)(?=/|$|[?#])',
    re.IGNORECASE,
)
_URL_PATH_KEY_SLASH_RE = re.compile(
    r'(/key/)(?:\[REDACTED\]|[^/?#\s"\'<>)\]},;]+)(/)',
    re.IGNORECASE,
)
_URL_PATH_FIRMS_RE = re.compile(
    r'(/api/area/csv/)(?:\[REDACTED\]|[^/?#\s"\'<>)\]},;]+)(/)',
    re.IGNORECASE,
)
_TRAILING_URL_PUNCTUATION = '.,:;!?'


def _compile_secrets_regex(secrets: Iterable[str]) -> Optional[re.Pattern[str]]:
    ordered = sorted(set(secrets), key=len, reverse=True)
    if not ordered:
        return None
    return re.compile('|'.join(re.escape(secret) for secret in ordered))


def register_secrets(*values: str) -> None:
    """Registers runtime secret values to be scrubbed from text and logs.

    Ignores None, non-string values, whitespace-only strings, and strings
    shorter than 8 characters after stripping surrounding whitespace.
    """
    global _REGISTERED_SECRETS_RE
    candidates: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        stripped = value.strip()
        if len(stripped) < _MIN_SECRET_LENGTH:
            continue
        candidates.append(stripped)
    if not candidates:
        return
    with _SECRETS_LOCK:
        before = len(_REGISTERED_SECRETS)
        _REGISTERED_SECRETS.update(candidates)
        if len(_REGISTERED_SECRETS) != before:
            _REGISTERED_SECRETS_RE = _compile_secrets_regex(_REGISTERED_SECRETS)


def clear_registered_secrets() -> None:
    """Clears all runtime-registered secret values."""
    global _REGISTERED_SECRETS_RE
    with _SECRETS_LOCK:
        _REGISTERED_SECRETS.clear()
        _REGISTERED_SECRETS_RE = None


def _scrub_registered_and_extra_secrets(
        text: str,
        extra_secrets: Iterable[str] = (),
) -> str:
    """Replaces registered runtime secrets and explicit extra_secrets."""
    cleaned_extras: list[str] = []
    for secret in extra_secrets:
        if not isinstance(secret, str):
            continue
        stripped = secret.strip()
        if stripped:
            cleaned_extras.append(stripped)

    if not cleaned_extras:
        with _SECRETS_LOCK:
            pattern = _REGISTERED_SECRETS_RE
        if pattern is None:
            return text
        return pattern.sub(REDACTED, text)

    with _SECRETS_LOCK:
        combined = set(_REGISTERED_SECRETS)
    combined.update(cleaned_extras)
    pattern = _compile_secrets_regex(combined)
    if pattern is None:
        return text
    return pattern.sub(REDACTED, text)


def _scrub_secret_patterns(text: str) -> str:
    """Scrubs high-precision credential patterns from text."""
    text = _GOOGLE_API_KEY_RE.sub(REDACTED, text)
    text = _GITHUB_TOKEN_RE.sub(REDACTED, text)
    text = _BEARER_TOKEN_RE.sub(r'\g<1>' + REDACTED, text)
    return text


def _scrub_url_path(path: str, *, match_end: bool) -> str:
    """Masks known path-embedded secret segments."""
    path = _URL_PATH_FIRMS_RE.sub(r'\g<1>' + REDACTED + r'\g<2>', path)
    if match_end:
        path = _URL_PATH_KEY_END_RE.sub(r'\g<1>' + REDACTED, path)
    else:
        path = _URL_PATH_KEY_SLASH_RE.sub(r'\g<1>' + REDACTED + r'\g<2>', path)
    return path


def _scrub_url_fallback(url: str) -> str:
    """Regex-based URL scrubbing fallback when urlsplit cannot parse a URL."""
    scrubbed = _URL_USERINFO_RE.sub(r'\g<1>' + REDACTED + '@', url)
    scrubbed = _URL_QUERY_SECRET_RE.sub(r'\g<1>' + REDACTED, scrubbed)
    scrubbed = _scrub_url_path(scrubbed, match_end=True)
    scrubbed = _scrub_secret_patterns(scrubbed)
    scrubbed = _scrub_registered_and_extra_secrets(scrubbed)
    return scrubbed


def is_sensitive_key(key: str) -> bool:
    """Returns True if key name matches a known credential/secret pattern."""
    if not isinstance(key, str) or not key:
        return False
    normalized = _KEY_SEPARATOR_RE.sub('_', key.strip().lower())
    return any(pattern in normalized for pattern in _SENSITIVE_KEY_SUBSTRINGS)


def _is_sensitive_http_param(name: str) -> bool:
    """Returns True if an HTTP query parameter name is sensitive."""
    if not isinstance(name, str) or not name:
        return False
    lower = name.strip().lower()
    return lower in _SENSITIVE_QUERY_PARAM_NAMES or is_sensitive_key(name)


def _is_sensitive_cli_flag(flag: str) -> bool:
    """Returns True if a CLI flag name is sensitive."""
    name = flag.lstrip('-').strip().lower()
    if not name:
        return False
    return name == 'key' or is_sensitive_key(name)


def redact_url(url: str) -> str:
    """Redacts credentials, sensitive query params, and secret path segments."""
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

    path = _scrub_url_path(parts.path, match_end=True)
    if path != parts.path:
        changed = True

    query = parts.query
    if query:
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
        query_changed = False
        redacted_pairs: list[tuple[str, str]] = []
        for param_name, param_value in pairs:
            if _is_sensitive_http_param(param_name):
                if param_value:
                    if param_value != REDACTED:
                        query_changed = True
                    redacted_pairs.append((param_name, REDACTED))
                else:
                    redacted_pairs.append((param_name, param_value))
            else:
                scrubbed_value = _scrub_url_fallback(param_value)
                if scrubbed_value != param_value:
                    query_changed = True
                redacted_pairs.append((param_name, scrubbed_value))
        if query_changed:
            query = urllib.parse.urlencode(redacted_pairs, safe='[]')
            changed = True

    fragment = parts.fragment
    if fragment:
        scrubbed_fragment = _scrub_url_fallback(fragment)
        if scrubbed_fragment != fragment:
            fragment = scrubbed_fragment
            changed = True

    result = (urllib.parse.urlunsplit(
        (parts.scheme, netloc, path, query, fragment)) if changed else url)
    result = _scrub_secret_patterns(result)
    result = _scrub_registered_and_extra_secrets(result)
    return result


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

    scrubbed = _INLINE_URL_RE.sub(_redact_inline_url_match, text)
    scrubbed = _URL_USERINFO_RE.sub(r'\g<1>' + REDACTED + '@', scrubbed)
    scrubbed = _URL_QUERY_SECRET_RE.sub(r'\g<1>' + REDACTED, scrubbed)
    scrubbed = _scrub_url_path(scrubbed, match_end=False)
    scrubbed = _scrub_secret_patterns(scrubbed)
    scrubbed = _scrub_registered_and_extra_secrets(scrubbed, extra_secrets)
    return scrubbed


def _redact_value(
    obj: Any,
    *,
    force_redact_strings: bool = False,
    redact_exceptions: bool = False,
    seen: Optional[set[int]] = None,
) -> Any:
    """Recursively returns a redacted copy of obj without mutating inputs."""
    if obj is None or isinstance(obj, (bool, int, float, numbers.Number)):
        return obj

    if isinstance(obj, str):
        if force_redact_strings:
            return REDACTED if obj else obj
        return redact_text(obj)

    if isinstance(obj, (bytes, bytearray)):
        if force_redact_strings and obj:
            return REDACTED
        return obj

    if isinstance(obj, BaseException):
        if redact_exceptions:
            return redact_text(str(obj))
        return obj

    if isinstance(obj, (Mapping, list, tuple, set, frozenset)):
        if seen is None:
            seen = set()
        obj_id = id(obj)
        if obj_id in seen:
            return '<circular reference>'
        seen.add(obj_id)
        try:
            if isinstance(obj, Mapping):
                result: dict[Any, Any] = {}
                for key, value in obj.items():
                    sensitive = force_redact_strings or is_sensitive_key(
                        str(key))
                    result[key] = _redact_value(
                        value,
                        force_redact_strings=sensitive,
                        redact_exceptions=redact_exceptions,
                        seen=seen,
                    )
                return result
            if isinstance(obj, list):
                return [
                    _redact_value(
                        item,
                        force_redact_strings=force_redact_strings,
                        redact_exceptions=redact_exceptions,
                        seen=seen,
                    ) for item in obj
                ]
            if isinstance(obj, tuple):
                return tuple(
                    _redact_value(
                        item,
                        force_redact_strings=force_redact_strings,
                        redact_exceptions=redact_exceptions,
                        seen=seen,
                    ) for item in obj)
            if isinstance(obj, set):
                return {
                    _redact_value(
                        item,
                        force_redact_strings=force_redact_strings,
                        redact_exceptions=redact_exceptions,
                        seen=seen,
                    ) for item in obj
                }
            if isinstance(obj, frozenset):
                return frozenset(
                    _redact_value(
                        item,
                        force_redact_strings=force_redact_strings,
                        redact_exceptions=redact_exceptions,
                        seen=seen,
                    ) for item in obj)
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
    result: dict[str, Any] = {}
    for key, value in headers.items():
        key_str = str(key)
        sensitive = (key_str.strip().lower() in _SENSITIVE_HEADER_NAMES or
                     is_sensitive_key(key_str))
        result[key] = _redact_value(value, force_redact_strings=sensitive)
    return result


def redact_http_params(
        params: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """Returns a redacted copy of an HTTP query parameters mapping."""
    if params is None:
        return None
    result: dict[str, Any] = {}
    for key, value in params.items():
        sensitive = _is_sensitive_http_param(str(key))
        result[key] = _redact_value(value, force_redact_strings=sensitive)
    return result


def _redact_inline_dict_string(value: str) -> Optional[str]:
    """Attempts to parse and redact a dict-like CLI argument value.

    Returns the reformatted redacted string if value parses as a dict, or None
    if value is not a valid dict literal or JSON object.
    """
    stripped = value.strip()
    if len(stripped) < 2:
        return None

    outer_quote = ''
    inner = stripped
    if stripped[0] in ('"', "'") and stripped[-1] == stripped[0]:
        candidate = stripped[1:-1].strip()
        if candidate.startswith('{') and candidate.endswith('}'):
            outer_quote = stripped[0]
            inner = candidate

    if not (inner.startswith('{') and inner.endswith('}')):
        return None

    try:
        parsed = ast.literal_eval(inner)
        if isinstance(parsed, dict):
            formatted = repr(redact_dict(parsed))
            return f'{outer_quote}{formatted}{outer_quote}'
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        pass

    try:
        parsed = json.loads(inner)
        if isinstance(parsed, dict):
            formatted = json.dumps(redact_dict(parsed))
            return f'{outer_quote}{formatted}{outer_quote}'
    except (ValueError, TypeError, MemoryError, RecursionError):
        pass

    return None


def redact_cli_args(args: Sequence[str]) -> list[str]:
    """Returns a redacted copy of a CLI argument list without mutating input."""
    redacted: list[str] = []
    index = 0
    total = len(args)
    while index < total:
        arg = args[index]
        if not isinstance(arg, str):
            redacted.append(arg)
            index += 1
            continue

        if arg.startswith('-') and '=' in arg:
            flag, value = arg.split('=', 1)
            if _is_sensitive_cli_flag(flag):
                redacted.append(f'{flag}={REDACTED}' if value else arg)
            else:
                dict_redacted = _redact_inline_dict_string(value)
                if dict_redacted is not None:
                    redacted.append(f'{flag}={dict_redacted}')
                else:
                    redacted.append(f'{flag}={redact_text(value)}')
            index += 1
            continue

        if arg.startswith('-') and _is_sensitive_cli_flag(arg):
            redacted.append(arg)
            if index + 1 < total and isinstance(
                    args[index + 1],
                    str) and not args[index + 1].startswith('-'):
                next_val = args[index + 1]
                redacted.append(REDACTED if next_val else next_val)
                index += 2
                continue
            index += 1
            continue

        dict_redacted = _redact_inline_dict_string(arg)
        if dict_redacted is not None:
            redacted.append(dict_redacted)
        else:
            redacted.append(redact_text(arg))
        index += 1

    return redacted


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts secrets from LogRecords before emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = redact_text(record.msg)
            elif isinstance(
                    record.msg,
                (Mapping, list, tuple, set, frozenset, BaseException)):
                record.msg = _redact_value(record.msg, redact_exceptions=True)

            if record.args:
                if isinstance(record.args, Mapping):
                    record.args = _redact_value(record.args,
                                                redact_exceptions=True)
                elif isinstance(record.args, tuple):
                    record.args = tuple(
                        _redact_value(arg, redact_exceptions=True)
                        for arg in record.args)
                else:
                    record.args = _redact_value(record.args,
                                                redact_exceptions=True)

            if record.exc_text:
                record.exc_text = redact_text(record.exc_text)
                if record.exc_info:
                    record.exc_info = None
            elif (record.exc_info and isinstance(record.exc_info, tuple) and
                  len(record.exc_info) == 3 and record.exc_info[0] is not None):
                formatted_exc = ''.join(
                    traceback.format_exception(*record.exc_info)).rstrip('\n')
                record.exc_text = redact_text(formatted_exc)
                record.exc_info = None

            if record.stack_info and isinstance(record.stack_info, str):
                record.stack_info = redact_text(record.stack_info)
        except Exception as exc:
            record.msg = (
                f'[REDACTED: log redaction failed ({type(exc).__name__})]')
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None

        return True
