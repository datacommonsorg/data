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
"""CLI argument and inline config-string secret redaction."""

import ast
from collections.abc import Sequence
import json
import os
import re
from typing import Any, Optional

from . import containers
from . import keys
from . import registry
from . import text

# Matches a single-letter short flag such as "-v" or "-k".
_SHORT_FLAG_RE = re.compile(r'^-[a-zA-Z]$')
# Matches a CLI flag name (single or double dash): "--dc_api_key", "-token".
_FLAG_NAME_RE = re.compile(r'^--?[A-Za-z][A-Za-z0-9_.-]*$')
# Matches a long flag with optional "=value": "--verbose", "--output=out.csv".
# Does not match PEM headers like "-----BEGIN..." since char 3 must be a letter.
_LONG_FLAG_RE = re.compile(r'^--[A-Za-z][A-Za-z0-9_.-]*(?:=.*)?$')
# Matches shell-style positional env assignments: "DC_API_KEY=secret123".
_ENV_ASSIGNMENT_RE = re.compile(
    r"""
    ^([A-Za-z_][A-Za-z0-9_.-]*)  # Group 1: environment variable name
    =(.+)$                       # Group 2: non-empty value (may span lines)
    """,
    re.DOTALL | re.VERBOSE,
)
# Fallback for malformed JSON/Python dicts: "'dc_api_key': 'secret'".
_CONFIG_QUOTED_PAIR_RE = re.compile(
    r"""
    (["'])                         # Group 1: key quote (' or ")
    ([A-Za-z0-9_.-]{1,128})\1      # Group 2: key name + matching closing quote
    (\s*:\s*)                      # Group 3: colon separator
    (["'])                         # Group 4: value quote (' or ")
    ((?:\\.|(?!\4)[^\\])*?)\4      # Group 5: quoted value (supports escapes)
    """,
    re.VERBOSE,
)
# Matches inline key=value and --flag=value pairs in config or shell strings.
# Examples: "dc_api_key = secret", "dc_api_key='my val'", "--dc_api_key=secret".
_CONFIG_KV_PAIR_RE = re.compile(
    r"""
    (?<![A-Za-z0-9_.-])                      # Not inside a larger identifier
    (-{0,2})                                 # Group 1: optional "-" or "--"
    ([A-Za-z_][A-Za-z0-9_.-]{0,127})         # Group 2: key or flag name
    ([ \t]*=[ \t]*)                          # Group 3: "=" with optional spaces
    (?:
        (["'])                               # Group 4: opening quote (' or ")
        ((?:\\.|(?!\4)[^\\])*?)\4            # Group 5: quoted value
        | ((?:\[REDACTED\]|[^\s,;}\])&\#"'])+)  # Group 6: unquoted value
    )
    """,
    re.VERBOSE,
)


def _coerce_cli_arg(arg: Any) -> str:
    return os.fspath(arg) if isinstance(arg, os.PathLike) else str(arg)


def _looks_like_cli_flag(token: str) -> bool:
    return (token == '--' or bool(_LONG_FLAG_RE.match(token)) or
            bool(_SHORT_FLAG_RE.match(token)))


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
    if not val or not keys.is_sensitive_key(key):
        return match.group(0)
    return (f'{key_quote}{key}{key_quote}{sep}'
            f'{val_quote}{keys.REDACTED}{val_quote}')


def _redact_config_kv_pair(match: re.Match[str]) -> str:
    prefix, key, sep = match.group(1), match.group(2), match.group(3)
    is_sensitive = (keys.is_sensitive_cli_flag(prefix + key)
                    if prefix else keys.is_sensitive_key(key))
    if not is_sensitive:
        return match.group(0)
    val_quote = match.group(4)
    if val_quote:
        val = match.group(5)
        return (f'{prefix}{key}{sep}{val_quote}{keys.REDACTED}{val_quote}'
                if val else match.group(0))
    val = match.group(6)
    return text.mask_preserving_punct(f'{prefix}{key}{sep}',
                                      val) or match.group(0)


def redact_config_string(value: str) -> str:
    """Redacts secrets from inline JSON/Python containers or key=val strings."""
    if not isinstance(value, str) or not value:
        return value

    parsed_info = _try_parse_inline_container(value)
    if parsed_info is not None:
        outer_quote, parsed, is_json = parsed_info
        redacted = containers.redact_dict(parsed)
        formatted = json.dumps(redacted) if is_json else repr(redacted)
        return f'{outer_quote}{formatted}{outer_quote}'

    scrubbed = value
    if ':' in scrubbed:
        scrubbed = _CONFIG_QUOTED_PAIR_RE.sub(_redact_config_quoted_pair,
                                              scrubbed)
    if '=' in scrubbed:
        scrubbed = _CONFIG_KV_PAIR_RE.sub(_redact_config_kv_pair, scrubbed)
    return text.redact_text(scrubbed)


def redact_cli_args(args: Sequence[Any]) -> list[str]:
    """Returns a redacted copy of a CLI argument list without mutating input."""
    redacted: list[str] = []
    index = 0
    total = len(args)
    while index < total:
        arg = _coerce_cli_arg(args[index])

        if arg.startswith('-') and '=' in arg:
            flag, value = arg.split('=', 1)
            if _FLAG_NAME_RE.match(flag):
                if keys.is_sensitive_cli_flag(flag):
                    redacted.append(f'{flag}={keys.REDACTED}' if value else arg)
                else:
                    redacted.append(f'{flag}={redact_config_string(value)}')
                index += 1
                continue

        if _FLAG_NAME_RE.match(arg) and keys.is_sensitive_cli_flag(arg):
            redacted.append(arg)
            if index + 1 < total:
                next_val = _coerce_cli_arg(args[index + 1])
                if not _looks_like_cli_flag(next_val):
                    redacted.append(keys.REDACTED if next_val else next_val)
                    index += 2
                    continue
            index += 1
            continue

        env_match = _ENV_ASSIGNMENT_RE.match(arg)
        if env_match and keys.is_sensitive_key(env_match.group(1)):
            redacted.append(f'{env_match.group(1)}={keys.REDACTED}')
        else:
            redacted.append(redact_config_string(arg))
        index += 1

    return redacted


def register_secrets_from_cli_args(args: Optional[Sequence[Any]]) -> None:
    """Registers sensitive values found in a CLI argument sequence."""
    if not args or isinstance(args, (str, bytes, bytearray)):
        return
    collected: list[str] = []
    index = 0
    total = len(args)
    while index < total:
        arg = _coerce_cli_arg(args[index])

        if arg.startswith('-') and '=' in arg:
            flag, value = arg.split('=', 1)
            if _FLAG_NAME_RE.match(flag):
                if keys.is_sensitive_cli_flag(flag) and value:
                    collected.append(value)
                index += 1
                continue

        if _FLAG_NAME_RE.match(arg) and keys.is_sensitive_cli_flag(arg):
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
        if env_match and keys.is_sensitive_key(env_match.group(1)):
            collected.append(env_match.group(2))
        index += 1

    if collected:
        registry.register_secrets(*collected)
