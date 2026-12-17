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
"""Thread-safe runtime secret registry with lock-free read snapshots."""

from collections.abc import Iterable
import re
import threading
from typing import Any, Optional
import urllib.parse

from . import keys

_MIN_SECRET_LENGTH = 8
_SECRETS_LOCK = threading.Lock()
_REGISTERED_SECRETS: set[str] = set()
_REGISTRY_SNAPSHOT: tuple[tuple[str, ...],
                          Optional[re.Pattern[str]]] = ((), None)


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
        if len(stripped) < _MIN_SECRET_LENGTH or stripped in keys.REDACTED:
            continue
        candidates.append(stripped)
        encoded = urllib.parse.quote(stripped, safe='')
        if (encoded != stripped and len(encoded) >= _MIN_SECRET_LENGTH and
                encoded not in keys.REDACTED):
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


def clear_registered_secrets() -> None:
    """Clears all runtime-registered secret values."""
    global _REGISTERED_SECRETS, _REGISTRY_SNAPSHOT
    with _SECRETS_LOCK:
        _REGISTERED_SECRETS = set()
        _REGISTRY_SNAPSHOT = ((), None)


def scrub_registered_and_extra_secrets(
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
        if stripped and stripped not in keys.REDACTED:
            cleaned_extras.append(stripped)

    registered, pattern = _REGISTRY_SNAPSHOT
    if not cleaned_extras:
        if pattern is None:
            return text
        if not any(secret in text for secret in registered):
            return text
        return pattern.sub(keys.REDACTED, text)

    combined = set(registered)
    combined.update(cleaned_extras)
    if not any(secret in text for secret in combined):
        return text
    combined_pattern = _compile_secrets_regex(combined)
    if combined_pattern is None:
        return text
    return combined_pattern.sub(keys.REDACTED, text)
