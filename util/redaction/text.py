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

import re
from typing import Optional
import urllib.parse

from . import keys
from . import registry

# Standard prefix shared by Google API keys (e.g. Maps, Gemini, Data Commons).
_GOOGLE_API_KEY_PREFIX = 'AIza'
# Matches Google API keys: "AIzaSy..." (prefix plus 30+ URL-safe characters).
_GOOGLE_API_KEY_RE = re.compile(_GOOGLE_API_KEY_PREFIX + r'[0-9A-Za-z_-]{30,}')
# Standard prefix for Google OAuth2 access tokens ("ya29" + ".").
_GOOGLE_ACCESS_PREFIX = 'ya29' + '.'
# Matches Google OAuth2 access tokens (prefix plus 16+ URL-safe/dot chars).
_GOOGLE_ACCESS_RE = re.compile(r'(?<![0-9A-Za-z._-])' +
                               re.escape(_GOOGLE_ACCESS_PREFIX) +
                               r'[0-9A-Za-z._-]{16,}')
# Markers delimiting PEM-encoded private blocks (assembled to avoid scanner hits).
_PEM_BEGIN_PREFIX = '-----BEGIN '
_PEM_END_PREFIX = '-----END '
_PEM_PRIVATE_SUFFIX = 'PRIVATE ' + 'KEY-----'
# Matches full PEM private blocks (RSA, EC, OPENSSH, PKCS#8), leaving public
# certificates untouched. Negative lookahead on BEGIN/END keeps matching O(N).
_PEM_BLOCK_RE = re.compile(
    rf"""
    {re.escape(_PEM_BEGIN_PREFIX)}
    (?P<label>[A-Z0-9 ]{{0,32}})                     # Optional algorithm label
    {re.escape(_PEM_PRIVATE_SUFFIX)}                 # Opening PEM suffix
    (?:(?!(?:-----BEGIN[ ]|-----END[ ]))[\s\S])*?    # Encoded body (linear)
    {re.escape(_PEM_END_PREFIX)}
    (?P=label)                                       # Matching algorithm label
    {re.escape(_PEM_PRIVATE_SUFFIX)}                 # Closing PEM suffix
    """,
    re.VERBOSE,
)
# Matches classic ("ghp_...") and fine-grained ("github_pat_...") GitHub tokens.
_GITHUB_TOKEN_RE = re.compile(
    r"""
    (?:
        (?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}  # Classic GitHub tokens
        | github_pat_[0-9A-Za-z_]{20,}            # Fine-grained PATs
    )
    """,
    re.VERBOSE,
)
# Matches HTTP Bearer auth values: "Bearer eyJhbGci..." (16+ token chars).
# Uses "[ \t]+" so it does not match across newlines or prose like "Bearer of".
_BEARER_TOKEN_RE = re.compile(
    r"""
    (\bBearer[ \t]+)          # Scheme keyword + horizontal whitespace
    [A-Za-z0-9._~+/=-]{16,}   # Credential payload (16+ chars avoids prose)
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Matches a URL scheme prefix such as "https://" or "gs://".
# The lookbehind and 31-char cap prevent O(N^2) backtracking on long runs.
_URL_SCHEME_PREFIX = r'(?<![a-zA-Z])[a-zA-Z][a-zA-Z0-9+.-]{0,31}://'
# Matches an already-redacted marker "[REDACTED]" or bracketed IPv6 "[::1]".
_URL_BRACKET_ATOM = r'(?:\[REDACTED\]|\[[0-9A-Fa-f:.]{2,45}\])'
# Matches inline URLs embedded in prose, logs, JSON, or CSV rows.
# Stops at whitespace, quotes, brackets, commas, semicolons, and backslashes.
# Example: "Failed fetching https://user:pass@api.example.com/v1?key=abc."
_INLINE_URL_RE = re.compile(
    rf"""
    {_URL_SCHEME_PREFIX}                             # Scheme: "https://"
    (?:{_URL_BRACKET_ATOM}|[^\s/?\#"'<>)\]}},;\\])+  # Host / authority
    (?:
        [/?\#]                                       # Optional path/query/frag
        (?:{_URL_BRACKET_ATOM}|[^\s"'<>)\]}},;\\])*
    )?
    """,
    re.VERBOSE,
)
# Matches "https://user:pass@" so we can mask "user:pass" as "[REDACTED]".
_URL_USERINFO_RE = re.compile(
    rf"""
    ({_URL_SCHEME_PREFIX})            # Group 1: scheme ("https://")
    ([^\s/?\#"'<>)\]}},;\\]+@)        # Group 2: userinfo + "@" ("user:pass@")
    """,
    re.VERBOSE,
)
# Matches query or fragment key=value pairs in free text.
# Examples: "?api_key=abc123", "&token=xyz", "#access_token=tok".
_URL_QUERY_PARAM_RE = re.compile(
    r"""
    ([?&\#])                                       # Group 1: delimiter
    ([^?&\#;=\s"'<>()\[\]{},\\]{1,128})=           # Group 2: param name + "="
    ((?:\[REDACTED\]|[^?&\#;\s"'<>)\]},\\])*)      # Group 3: param value
    """,
    re.VERBOSE,
)

# Matches a single URL path segment (or "[REDACTED]") in free text.
_URL_SEG = r'(\[REDACTED\]|[^/?#\s"\'<>)\]},;\\]+)'
# Matches path secrets in already-parsed URL paths (allows commas/semicolons).
# Examples: "/v1/key/sec,1;2)/items", "/api/area/csv/firms_key/world".
_URL_PARSED_PATH_RE = re.compile(
    r'(/api/area/csv/|/key/)(\[REDACTED\]|[^/?#]+)',
    re.IGNORECASE,
)
# Matches NASA FIRMS path keys in free text: "/api/area/csv/<val>".
_URL_PATH_FIRMS_RE = re.compile(
    r'(/api/area/csv/)' + _URL_SEG + r'(?=/|$|[?#\s"\'<>)\]},;\\])',
    re.IGNORECASE,
)
# Matches mid-path "/key/<val>/" or "/key/<val>?..." segments in free text.
_URL_PATH_MID_RE = re.compile(
    r'(/key/)' + _URL_SEG + r'(?=/|[?#])',
    re.IGNORECASE,
)
# Matches "/key/<val>" at end of a root-anchored path token or before "/?#".
_URL_PATH_END_RE = re.compile(
    r'(/key/)' + _URL_SEG + r'(?=/|$|[?#])',
    re.IGNORECASE,
)
# Matches root-anchored URL path tokens in logs/errors (e.g. urllib3 errors
# like "with url: /v1/api/key/abc123 (Caused by ...)"), skipping prose like
# "path/key/value".
_ROOT_PATH_SEGMENT_RE = re.compile(
    r"""
    (?:^|(?<=[\s"'<>(\[{=:;,]))            # Start of line or path delimiter
    /(?:\[REDACTED\]|[^\s"'<>)\]},;\\])+   # Root "/" + non-delimiter path chars
    """,
    re.VERBOSE,
)
_TRAILING_URL_PUNCTUATION = '.,:;!?'


def mask_preserving_punct(prefix: str, value: str) -> Optional[str]:
    """Replaces value with REDACTED while keeping trailing sentence punctuation."""
    stripped = value.rstrip(_TRAILING_URL_PUNCTUATION)
    if not stripped:
        return None
    return f'{prefix}{keys.REDACTED}{value[len(stripped):]}'


def _replace_path_value(match: re.Match[str]) -> str:
    return mask_preserving_punct(match.group(1),
                                 match.group(2)) or match.group(0)


def _replace_access_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    stripped = raw.rstrip(_TRAILING_URL_PUNCTUATION)
    if len(stripped) < len(_GOOGLE_ACCESS_PREFIX) + 16:
        return raw
    return f'{keys.REDACTED}{raw[len(stripped):]}'


def _scrub_known_patterns(text: str) -> str:
    """Scrubs high-precision credential patterns from text."""
    if _GOOGLE_API_KEY_PREFIX in text:
        text = _GOOGLE_API_KEY_RE.sub(keys.REDACTED, text)
    if _GOOGLE_ACCESS_PREFIX in text:
        text = _GOOGLE_ACCESS_RE.sub(_replace_access_match, text)
    if (_PEM_BEGIN_PREFIX in text and _PEM_END_PREFIX in text and
            _PEM_PRIVATE_SUFFIX in text):
        text = _PEM_BLOCK_RE.sub(keys.REDACTED, text)
    if 'gh' in text or 'github_pat_' in text:
        text = _GITHUB_TOKEN_RE.sub(keys.REDACTED, text)
    if ('b' in text or 'B' in text) and 'bearer' in text.lower():
        text = _BEARER_TOKEN_RE.sub(r'\g<1>' + keys.REDACTED, text)
    return text


def _scrub_root_path_segment(match: re.Match[str]) -> str:
    segment = match.group(0)
    if '/key/' not in segment.lower():
        return segment
    return _URL_PATH_END_RE.sub(_replace_path_value, segment)


def _scrub_url_path(path: str, *, parsed: bool = False) -> str:
    """Masks known path-embedded secret segments."""
    if '/' not in path:
        return path
    lower = path.lower()
    has_firms = '/api/area/csv/' in lower
    has_key = '/key/' in lower
    if not has_firms and not has_key:
        return path
    if parsed:
        return _URL_PARSED_PATH_RE.sub(r'\g<1>' + keys.REDACTED, path)
    if has_firms:
        path = _URL_PATH_FIRMS_RE.sub(_replace_path_value, path)
    if has_key:
        path = _ROOT_PATH_SEGMENT_RE.sub(_scrub_root_path_segment, path)
        path = _URL_PATH_MID_RE.sub(_replace_path_value, path)
    return path


def _redact_query_param_match(match: re.Match[str]) -> str:
    prefix, name, value = match.group(1), match.group(2), match.group(3)
    if not value or not keys.is_sensitive_http_param(
            urllib.parse.unquote(name)):
        return match.group(0)
    return mask_preserving_punct(f'{prefix}{name}=', value) or match.group(0)


def _scrub_query_params(text: str) -> str:
    """Masks sensitive query/fragment parameters via single-source key check."""
    if '=' not in text or not ('?' in text or '&' in text or '#' in text):
        return text
    return _URL_QUERY_PARAM_RE.sub(_redact_query_param_match, text)


def _redact_query_string(raw: str) -> str:
    """Redacts sensitive parameter values in a URL query or fragment string."""
    parts = raw.split('&')
    changed = False
    for idx, segment in enumerate(parts):
        if '=' not in segment:
            scrubbed = _scrub_url_fallback(segment)
        else:
            name, value = segment.split('=', 1)
            if keys.is_sensitive_http_param(urllib.parse.unquote(name)):
                scrubbed = f'{name}={keys.REDACTED}' if value else segment
            else:
                scrubbed = f'{name}={_scrub_url_fallback(value)}'
        if scrubbed != segment:
            parts[idx] = scrubbed
            changed = True
    return '&'.join(parts) if changed else raw


def _scrub_url_fallback(url: str) -> str:
    """Regex-based URL scrubbing fallback when urlsplit cannot parse a URL."""
    scrubbed = url
    if '://' in scrubbed and '@' in scrubbed:
        scrubbed = _URL_USERINFO_RE.sub(r'\g<1>' + keys.REDACTED + '@',
                                        scrubbed)
    scrubbed = _scrub_query_params(scrubbed)
    if '/' in scrubbed:
        scrubbed = _scrub_url_path(scrubbed)
    scrubbed = _scrub_known_patterns(scrubbed)
    scrubbed = registry.scrub_registered_values(scrubbed)
    return scrubbed


def _redact_url_fragment(fragment: str) -> str:
    """Redacts secrets inside a parsed URL fragment component."""
    q_idx = fragment.find('?')
    eq_idx = fragment.find('=')
    if q_idx != -1 and (eq_idx == -1 or q_idx < eq_idx):
        frag_path = fragment[:q_idx]
        frag_query = fragment[q_idx + 1:]
        return (f'{_scrub_url_fallback(frag_path)}?'
                f'{_redact_query_string(frag_query)}')
    if eq_idx != -1:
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
        new_netloc = f'{keys.REDACTED}@{hostport}'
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
    result = _scrub_known_patterns(result)
    result = registry.scrub_registered_values(result)
    return result


def _redact_inline_url_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    stripped = raw.rstrip(_TRAILING_URL_PUNCTUATION)
    trailing = raw[len(stripped):]
    if not stripped:
        return raw
    return redact_url(stripped) + trailing


def redact_text(text: str) -> str:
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
        scrubbed = _scrub_url_path(scrubbed)
    scrubbed = _scrub_known_patterns(scrubbed)
    scrubbed = registry.scrub_registered_values(scrubbed)
    return scrubbed
