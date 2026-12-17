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
import dataclasses
import numbers
from typing import Any, Optional
import urllib.parse

from . import keys
from . import registry
from . import text

_MAX_REDACTION_DEPTH = 64


def collect_secrets_from_obj(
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
                sensitive = under_sensitive_key or keys.is_sensitive_key(
                    keys.key_as_str(key))
                collect_secrets_from_obj(
                    value,
                    collected,
                    under_sensitive_key=sensitive,
                    seen=seen,
                )
        else:
            for item in obj:
                collect_secrets_from_obj(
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
    collect_secrets_from_obj(mapping, collected)
    if collected:
        registry.register_secrets(*collected)


def _redact_dict_key(key: Any) -> Any:
    if isinstance(key, str):
        return text.redact_text(key)
    if isinstance(key, bytes):
        decoded = key.decode('utf-8', errors='replace')
        scrubbed = text.redact_text(decoded)
        return scrubbed.encode('utf-8') if scrubbed != decoded else key
    return key


def _redact_parsed_url_tuple(
    obj: urllib.parse.ParseResult | urllib.parse.SplitResult,
) -> urllib.parse.ParseResult | urllib.parse.SplitResult:
    netloc = obj.netloc
    if '@' in netloc:
        _, hostport = netloc.rsplit('@', 1)
        netloc = f'{keys.REDACTED}@{hostport}'
    path = text.scrub_url_path(obj.path, parsed=True)
    query = text.redact_query_string(obj.query) if obj.query else obj.query
    fragment = (text.redact_url_fragment(obj.fragment)
                if obj.fragment else obj.fragment)
    if isinstance(obj, urllib.parse.ParseResult):
        params = (text.redact_query_string(obj.params)
                  if obj.params else obj.params)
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
    scrubbed_fields = []
    for field in raw_fields:
        if isinstance(field, str):
            field = text.scrub_secret_patterns(field)
            field = registry.scrub_registered_and_extra_secrets(field)
        scrubbed_fields.append(field)
    return type(obj)(*scrubbed_fields)


def redact_value(
    obj: Any,
    *,
    force_redact_strings: bool = False,
    redact_exceptions: bool = False,
    key_matcher: Callable[[str], bool] = keys.is_sensitive_key,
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
            return keys.REDACTED
        return obj

    if isinstance(obj, str):
        if force_redact_strings:
            return keys.REDACTED if obj else obj
        return text.redact_text(obj)

    if isinstance(obj, (bytes, bytearray)):
        if force_redact_strings:
            if obj:
                return keys.REDACTED
            return bytearray() if isinstance(obj, bytearray) else obj
        decoded = obj.decode('utf-8', errors='replace')
        scrubbed = text.redact_text(decoded)
        if scrubbed != decoded:
            encoded = scrubbed.encode('utf-8')
            return bytearray(encoded) if isinstance(obj, bytearray) else encoded
        return bytearray(obj) if isinstance(obj, bytearray) else obj

    if isinstance(obj, BaseException):
        if redact_exceptions:
            return text.redact_text(str(obj))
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
                return redact_value(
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
                        keys.key_as_str(key))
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
    return redact_value(obj)


def redact_headers(
        headers: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """Returns a redacted copy of an HTTP headers mapping."""
    if headers is None:
        return None
    return redact_value(
        headers,
        key_matcher=keys.is_sensitive_header,
        redact_numbers_under_sensitive=True,
    )


def redact_http_params(params: Any) -> Any:
    """Returns a redacted copy of HTTP query parameters (mapping or pairs)."""
    if params is None:
        return None
    if isinstance(params, Mapping):
        return redact_value(
            params,
            key_matcher=keys.is_sensitive_http_param,
            redact_numbers_under_sensitive=True,
        )
    if isinstance(params, (list, tuple)):
        redacted_pairs: list[Any] = []
        for item in params:
            if isinstance(item, tuple) and len(item) == 2:
                key, value = item
                sensitive = keys.is_sensitive_http_param(keys.key_as_str(key))
                redacted_pairs.append((
                    _redact_dict_key(key),
                    redact_value(
                        value,
                        force_redact_strings=sensitive,
                        key_matcher=keys.is_sensitive_http_param,
                        redact_numbers_under_sensitive=True,
                    ),
                ))
            else:
                redacted_pairs.append(
                    redact_value(
                        item,
                        key_matcher=keys.is_sensitive_http_param,
                        redact_numbers_under_sensitive=True,
                    ))
        return redacted_pairs if isinstance(params,
                                            list) else tuple(redacted_pairs)
    if isinstance(params, str):
        return (text.redact_query_string(params)
                if '=' in params else text.redact_text(params))
    return redact_value(
        params,
        key_matcher=keys.is_sensitive_http_param,
        redact_numbers_under_sensitive=True,
    )
