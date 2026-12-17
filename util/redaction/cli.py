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
    if not val or not keys.is_sensitive_key(key):
        return match.group(0)
    return (f'{key_quote}{key}{key_quote}{sep}'
            f'{val_quote}{keys.REDACTED}{val_quote}')


def _redact_config_kv_pair(match: re.Match[str]) -> str:
    key = match.group(1)
    if not keys.is_sensitive_key(key):
        return match.group(0)
    val_quote = match.group(2)
    if val_quote:
        val = match.group(3)
        return (f'{key}={val_quote}{keys.REDACTED}{val_quote}'
                if val else match.group(0))
    val = match.group(4)
    return text.mask_preserving_punct(f'{key}=', val) or match.group(0)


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
            if keys.is_sensitive_cli_flag(flag):
                redacted.append(f'{flag}={keys.REDACTED}' if value else arg)
            else:
                redacted.append(f'{flag}={redact_config_string(value)}')
            index += 1
            continue

        if arg.startswith('-') and keys.is_sensitive_cli_flag(arg):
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


def register_secrets_from_cli_args(args: Sequence[Any]) -> None:
    """Extracts and registers runtime secrets present in CLI arguments."""
    if not args:
        return
    collected: list[str] = []

    def _collect_from_config(value: str) -> None:
        parsed_info = _try_parse_inline_container(value)
        if parsed_info is not None:
            _, parsed, _ = parsed_info
            containers.collect_secrets_from_obj(parsed, collected)
            return
        if ':' in value:
            for match in _CONFIG_QUOTED_PAIR_RE.finditer(value):
                if keys.is_sensitive_key(match.group(2)) and match.group(5):
                    collected.append(match.group(5))
        if '=' in value:
            for match in _CONFIG_KV_PAIR_RE.finditer(value):
                if keys.is_sensitive_key(match.group(1)):
                    val = match.group(3) if match.group(2) else match.group(4)
                    if val:
                        collected.append(val)

    index = 0
    total = len(args)
    while index < total:
        arg = _coerce_cli_arg(args[index])
        if arg.startswith('-') and '=' in arg:
            flag, value = arg.split('=', 1)
            if keys.is_sensitive_cli_flag(flag):
                if value:
                    collected.append(value)
            else:
                _collect_from_config(value)
            index += 1
            continue

        if arg.startswith('-') and keys.is_sensitive_cli_flag(arg):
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
        else:
            _collect_from_config(arg)
        index += 1

    if collected:
        registry.register_secrets(*collected)
