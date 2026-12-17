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
"""URL, auth-token, and free-form text secret redaction."""

from collections.abc import Iterable
import re
from typing import Optional
import urllib.parse

from . import keys
from . import registry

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


def mask_preserving_punct(prefix: str, value: str) -> Optional[str]:
    """Replaces value with REDACTED while keeping trailing sentence punctuation."""
    stripped = value.rstrip(_TRAILING_URL_PUNCTUATION)
    if not stripped:
        return None
    return f'{prefix}{keys.REDACTED}{value[len(stripped):]}'


def _replace_path_secret(match: re.Match[str]) -> str:
    return mask_preserving_punct(match.group(1),
                                 match.group(2)) or match.group(0)


def scrub_secret_patterns(text: str) -> str:
    """Scrubs high-precision credential patterns from text."""
    if _GOOGLE_API_KEY_PREFIX in text:
        text = _GOOGLE_API_KEY_RE.sub(keys.REDACTED, text)
    if 'gh' in text or 'github_pat_' in text:
        text = _GITHUB_TOKEN_RE.sub(keys.REDACTED, text)
    if 'b' in text or 'B' in text:
        lower = text.lower()
        if 'bearer' in lower:
            text = _BEARER_TOKEN_RE.sub(r'\g<1>' + keys.REDACTED, text)
        if 'basic' in lower and 'authorization' in lower:
            text = _BASIC_AUTH_RE.sub(r'\g<1>' + keys.REDACTED, text)
    return text


def scrub_url_path(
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
        return _URL_PATH_PARSED_RE.sub(r'\g<1>' + keys.REDACTED, path)
    if match_end:
        return _URL_PATH_FALLBACK_RE.sub(_replace_path_secret, path)
    if has_firms:
        path = _URL_PATH_FIRMS_RE.sub(_replace_path_secret, path)
    if has_key:
        path = _URL_PATH_KEY_TEXT_RE.sub(r'\g<1>' + keys.REDACTED, path)
        if 'with url:' in lower:
            path = _URLLIB3_PATH_KEY_RE.sub(_replace_path_secret, path)
    return path


def _redact_query_param_match(match: re.Match[str]) -> str:
    prefix, name, value = match.group(1), match.group(2), match.group(3)
    if not value or not keys.is_sensitive_http_param(
            urllib.parse.unquote(name)):
        return match.group(0)
    return mask_preserving_punct(f'{prefix}{name}=', value) or match.group(0)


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


def redact_query_string(raw: str) -> str:
    """Redacts sensitive parameter values in a URL query or fragment string."""
    parts = _QUERY_SPLIT_RE.split(raw)
    changed = False
    for idx in range(0, len(parts), 2):
        segment = parts[idx]
        if '=' not in segment:
            scrubbed = _scrub_url_fallback(segment)
        else:
            name, value = segment.split('=', 1)
            if keys.is_sensitive_http_param(urllib.parse.unquote(name)):
                scrubbed = f'{name}={keys.REDACTED}' if value else segment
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
        scrubbed = _URL_USERINFO_RE.sub(r'\g<1>' + keys.REDACTED + '@',
                                        scrubbed)
    scrubbed = _scrub_query_params(scrubbed, include_semicolon=True)
    if '/' in scrubbed:
        scrubbed = scrub_url_path(scrubbed, match_end=True)
    scrubbed = scrub_secret_patterns(scrubbed)
    scrubbed = registry.scrub_registered_and_extra_secrets(scrubbed)
    return scrubbed


def redact_url_fragment(fragment: str) -> str:
    """Redacts secrets inside a parsed URL fragment component."""
    if '?' in fragment:
        frag_path, frag_query = fragment.split('?', 1)
        return (f'{scrub_url_path(frag_path, parsed=True)}'
                f'?{redact_query_string(frag_query)}')
    if '=' in fragment:
        return redact_query_string(fragment)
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
        new_netloc = f'{keys.REDACTED}@{hostport}'
        if new_netloc != netloc:
            netloc = new_netloc
            changed = True

    path = scrub_url_path(parts.path, parsed=True)
    if path != parts.path:
        changed = True

    query = parts.query
    if query:
        scrubbed_query = redact_query_string(query)
        if scrubbed_query != query:
            query = scrubbed_query
            changed = True

    fragment = parts.fragment
    if fragment:
        scrubbed_fragment = redact_url_fragment(fragment)
        if scrubbed_fragment != fragment:
            fragment = scrubbed_fragment
            changed = True

    result = (urllib.parse.urlunsplit(
        (parts.scheme, netloc, path, query, fragment)) if changed else url)
    result = scrub_secret_patterns(result)
    result = registry.scrub_registered_and_extra_secrets(result)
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

    scrubbed = text
    if '://' in scrubbed:
        scrubbed = _INLINE_URL_RE.sub(_redact_inline_url_match, scrubbed)
        if '://' in scrubbed and '@' in scrubbed:
            scrubbed = _URL_USERINFO_RE.sub(r'\g<1>' + keys.REDACTED + '@',
                                            scrubbed)
    scrubbed = _scrub_query_params(scrubbed)
    if '/' in scrubbed:
        scrubbed = scrub_url_path(scrubbed, match_end=False)
    scrubbed = scrub_secret_patterns(scrubbed)
    scrubbed = registry.scrub_registered_and_extra_secrets(
        scrubbed, extra_secrets)
    return scrubbed
