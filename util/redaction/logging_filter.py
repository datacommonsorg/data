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
"""Fail-closed Python logging filter for secret redaction."""

from collections.abc import Mapping
import logging
import traceback

from . import containers
from . import keys
from . import text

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
                record.msg = containers.redact_value(record.msg,
                                                     redact_exceptions=True)
            else:
                if isinstance(record.msg,
                              (Mapping, list, tuple, set, frozenset)):
                    record.msg = containers.redact_value(record.msg,
                                                         redact_exceptions=True)
                if record.args:
                    record.args = containers.redact_value(
                        record.args, redact_exceptions=True)
                rendered = record.getMessage()
                record.msg = text.redact_text(rendered)
                record.args = ()

            if record.exc_text:
                record.exc_text = text.redact_text(record.exc_text)
                if record.exc_info:
                    record.exc_info = None
            elif (record.exc_info and isinstance(record.exc_info, tuple) and
                  len(record.exc_info) == 3 and
                  (record.exc_info[0] is not None or
                   record.exc_info[1] is not None)):
                formatted_exc = ''.join(
                    traceback.format_exception(*record.exc_info)).rstrip('\n')
                record.exc_text = text.redact_text(formatted_exc)
                record.exc_info = None

            if record.stack_info and isinstance(record.stack_info, str):
                record.stack_info = text.redact_text(record.stack_info)

            for key in list(record.__dict__.keys()):
                if key not in _STANDARD_LOG_RECORD_ATTRS:
                    record.__dict__[key] = containers.redact_value(
                        record.__dict__[key],
                        force_redact_strings=keys.is_sensitive_key(key),
                        redact_exceptions=True,
                    )
        except Exception as exc:
            record.msg = (
                f'[REDACTED: log redaction failed ({type(exc).__name__})]')
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
            record.__dict__.pop('message', None)
            for key in list(record.__dict__.keys()):
                if key not in _STANDARD_LOG_RECORD_ATTRS:
                    value = record.__dict__.get(key)
                    if value is not None and not isinstance(value, bool):
                        record.__dict__.pop(key, None)

        record._dc_redacted = True
        return True
