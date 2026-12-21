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
"""Recursive redaction for dicts, containers, headers, and HTTP parameters."""

from collections.abc import Callable, Mapping
import numbers
from typing import Any, Optional

from . import keys
from . import registry
from . import text

_MAX_REDACTION_DEPTH = 64


def _collect_secrets_from_obj(
    obj: Any,
    collected: list[str],
    *,
    under_sensitive_key: bool = False,
    seen: Optional[set[int]] = None,
    depth: int = 0,
) -> None:
    """Recursively collects string values under sensitive keys into collected."""
    if depth > _MAX_REDACTION_DEPTH:
        return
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
        next_depth = depth + 1
        if isinstance(obj, Mapping):
            for key, value in obj.items():
                sensitive = under_sensitive_key or keys.is_sensitive_key(
                    str(key))
                _collect_secrets_from_obj(
                    value,
                    collected,
                    under_sensitive_key=sensitive,
                    seen=seen,
                    depth=next_depth,
                )
        else:
            for item in obj:
                _collect_secrets_from_obj(
                    item,
                    collected,
                    under_sensitive_key=under_sensitive_key,
                    seen=seen,
                    depth=next_depth,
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
        registry.register_secrets(*collected)


def redact_value(
    obj: Any,
    *,
    force_redact_strings: bool = False,
    redact_exceptions: bool = False,
    key_matcher: Callable[[str], bool] = keys.is_sensitive_key,
    seen: Optional[set[int]] = None,
    depth: int = 0,
) -> Any:
    """Recursively returns a redacted copy of obj without mutating inputs."""
    if depth > _MAX_REDACTION_DEPTH:
        return '<max depth exceeded>'

    if obj is None or isinstance(obj, (bool, int, float, numbers.Number)):
        return obj

    if isinstance(obj, str):
        if force_redact_strings:
            return keys.REDACTED if obj else obj
        return text.redact_text(obj)

    if isinstance(obj, (bytes, bytearray)):
        if force_redact_strings and obj:
            return keys.REDACTED
        return obj

    if isinstance(obj, BaseException):
        if force_redact_strings:
            return keys.REDACTED
        if redact_exceptions:
            return text.redact_text(str(obj))
        return obj

    if isinstance(obj, (Mapping, list, tuple, set, frozenset)):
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
                return redact_value(
                    item,
                    force_redact_strings=force,
                    redact_exceptions=redact_exceptions,
                    key_matcher=key_matcher,
                    seen=seen,
                    depth=next_depth,
                )

            if isinstance(obj, Mapping):
                result: dict[Any, Any] = {}
                for key, value in obj.items():
                    sensitive = force_redact_strings or key_matcher(str(key))
                    redacted_key = (text.redact_text(key) if isinstance(
                        key, str) else key)
                    result[redacted_key] = _recurse(value, force=sensitive)
                return result

            if isinstance(obj, list):
                ctor: Any = list
            elif isinstance(obj, tuple):
                ctor = tuple
            elif isinstance(obj, set):
                ctor = set
            else:
                ctor = frozenset
            return ctor(_recurse(item) for item in obj)
        finally:
            seen.remove(obj_id)

    if force_redact_strings:
        return keys.REDACTED
    return obj


def redact_dict(obj: Any) -> Any:
    """Returns a recursively redacted copy of a dict/container structure."""
    return redact_value(obj)


def redact_headers(
        headers: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """Returns a redacted copy of an HTTP headers mapping."""
    if headers is None:
        return None
    return redact_value(headers, key_matcher=keys.is_sensitive_header)


def redact_http_params(params: Any) -> Any:
    """Returns a redacted copy of an HTTP query parameters mapping."""
    if params is None:
        return None
    if isinstance(params, Mapping):
        return redact_value(params, key_matcher=keys.is_sensitive_http_param)
    return redact_dict(params)
