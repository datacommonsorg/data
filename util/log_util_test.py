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
"""Unit tests for util.log_util."""

import contextlib
import datetime
import io
import itertools
import json
import logging
import os
import sys
import unittest
from unittest import mock

from google.cloud.logging.handlers import StructuredLogHandler

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SCRIPT_DIR)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import log_util

from util import redaction


def _collect_logger_handlers(obj):
    return list(obj.handlers) if isinstance(obj, logging.Logger) else []


def _snapshot_handler_filters(handler: logging.Handler):
    return (handler, list(handler.filters))


def _restore_handler_filters(entry):
    handler, saved_filters = entry
    handler.filters[:] = saved_filters


class LogUtilTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction.clear_registered_secrets()
        self.root_logger = logging.getLogger()
        self._saved_root_handlers = list(self.root_logger.handlers)
        self._saved_root_filters = list(self.root_logger.filters)
        self._saved_root_level = self.root_logger.level
        self._saved_last_resort_filters = (list(logging.lastResort.filters)
                                           if logging.lastResort is not None
                                           else None)
        absl_logging = sys.modules.get('absl.logging')
        get_handler = (getattr(absl_logging, 'get_absl_handler', None)
                       if absl_logging is not None else None)
        self._absl_handler = get_handler() if callable(get_handler) else None
        self._saved_absl_handler_filters = (list(self._absl_handler.filters)
                                            if self._absl_handler is not None
                                            else None)
        all_handlers = (list(self._saved_root_handlers) + list(
            itertools.chain.from_iterable(
                map(_collect_logger_handlers,
                    logging.Logger.manager.loggerDict.values()))))
        self._saved_handler_filters = list(
            map(_snapshot_handler_filters, all_handlers))
        existing_absl = logging.Logger.manager.loggerDict.get('absl')
        self._absl_logger = (existing_absl if isinstance(
            existing_absl, logging.Logger) else None)
        if self._absl_logger is not None:
            self._saved_absl_handlers = list(self._absl_logger.handlers)
            self._saved_absl_filters = list(self._absl_logger.filters)
            self._saved_absl_level = self._absl_logger.level
            self._absl_logger.handlers[:] = []
            self._absl_logger.filters[:] = []
        self.root_logger.handlers[:] = []
        self.root_logger.filters[:] = []
        if logging.lastResort is not None:
            logging.lastResort.filters[:] = []
        self.addCleanup(self._restore_logging_state)

    def _restore_logging_state(self):
        self.root_logger.handlers[:] = self._saved_root_handlers
        self.root_logger.filters[:] = self._saved_root_filters
        self.root_logger.setLevel(self._saved_root_level)
        if (logging.lastResort is not None and
                self._saved_last_resort_filters is not None):
            logging.lastResort.filters[:] = self._saved_last_resort_filters
        if (self._absl_handler is not None and
                self._saved_absl_handler_filters is not None):
            self._absl_handler.filters[:] = self._saved_absl_handler_filters
        list(map(_restore_handler_filters, self._saved_handler_filters))
        if self._absl_logger is not None:
            self._absl_logger.handlers[:] = self._saved_absl_handlers
            self._absl_logger.filters[:] = self._saved_absl_filters
            self._absl_logger.setLevel(self._saved_absl_level)
        redaction.clear_registered_secrets()

    def test_log_struct_redacts_message_and_labels(self):
        redaction.register_secrets('test-dc-key-1234')
        buf = io.StringIO()

        with contextlib.redirect_stdout(buf):
            log_util.log_struct(
                'INFO',
                'Fetched https://api.example.com?key=test-url-key using'
                ' test-dc-key-1234',
                {
                    'api_key': 'test-dc-key-1234',
                    'stage': 'SCRIPT',
                    'rows': 10,
                },
            )

        payload = json.loads(buf.getvalue())
        self.assertEqual(
            payload,
            {
                'message': ('Fetched https://api.example.com?key=[REDACTED]'
                            ' using [REDACTED]'),
                'severity': 'INFO',
                'api_key': redaction.REDACTED,
                'stage': 'SCRIPT',
                'rows': 10,
            },
        )

    def test_log_struct_redacts_dict_list_message_and_non_json_labels(self):

        class _CustomPayload:

            def __str__(self) -> str:
                return 'https://api.example.com/v1?token=custom-obj-secret'

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            log_util.log_struct(
                'INFO',
                {
                    'dc_api_key': 'dict-msg-secret',
                    'urls': ['https://api.example.com?key=list-url-secret'],
                },  # type: ignore[arg-type]
                {
                    'api_key': 'label-secret',
                    'ts': datetime.datetime(2026, 1, 2, 3, 4, 5),
                    'custom': _CustomPayload(),
                },
            )

        payload = json.loads(buf.getvalue())
        self.assertEqual(
            payload,
            {
                'message': {
                    'dc_api_key': redaction.REDACTED,
                    'urls': ['https://api.example.com?key=[REDACTED]'],
                },
                'severity': 'INFO',
                'api_key': redaction.REDACTED,
                'ts': '2026-01-02 03:04:05',
                'custom': 'https://api.example.com/v1?token=[REDACTED]',
            },
        )

    def test_log_metric_handles_none_and_redacts_secret_labels(self):
        buf_none = io.StringIO()
        with contextlib.redirect_stdout(buf_none):
            log_util.log_metric('my_metric', 'INFO', 'Run ok', None)

        self.assertEqual(
            json.loads(buf_none.getvalue()),
            {
                'message': 'Run ok',
                'severity': 'INFO',
                'log_type': 'my_metric',
            },
        )

        buf_secret = io.StringIO()
        with contextlib.redirect_stdout(buf_secret):
            log_util.log_metric(
                'my_metric',
                'INFO',
                'Used https://api.example.com?key=metric-url-secret',
                {
                    'api_key': 'metric-label-secret',
                    'stage': 'SCRIPT',
                },
            )

        self.assertEqual(
            json.loads(buf_secret.getvalue()),
            {
                'message': 'Used https://api.example.com?key=[REDACTED]',
                'severity': 'INFO',
                'log_type': 'my_metric',
                'api_key': redaction.REDACTED,
                'stage': 'SCRIPT',
            },
        )

    def test_configure_cloud_logging_attaches_filter_idempotently_and_redacts(
            self):
        buf = io.StringIO()

        with mock.patch('sys.stdout', buf):
            log_util.configure_cloud_logging()
            log_util.configure_cloud_logging()
            handler = self.root_logger.handlers[0]
            filters_before = list(handler.filters)
            log_util.install_redacting_filter()
            logging.info('URL: https://api.example.com/v1?key=test-dc-key-1234')
            logging.getLogger('child.cloud').info(
                'Auth: Bearer test-bearer-token-9999',
                extra={'labels': {
                    'api_key': 'cloud-label-secret-5555'
                }},
            )

        self.assertEqual(len(self.root_logger.handlers), 1)
        self.assertIsInstance(handler, StructuredLogHandler)
        self.assertEqual(handler.filters, filters_before)
        self.assertIsInstance(handler.filters[0],
                              redaction.SecretRedactingFilter)
        self.assertEqual(len(self.root_logger.filters), 1)
        output = buf.getvalue()
        self.assertIn(f'key={redaction.REDACTED}', output)
        self.assertIn(f'Bearer {redaction.REDACTED}', output)
        self.assertIn(f'"api_key": "{redaction.REDACTED}"', output)
        self.assertNotIn('test-dc-key-1234', output)
        self.assertNotIn('test-bearer-token-9999', output)
        self.assertNotIn('cloud-label-secret-5555', output)

    def test_configure_logging_cloud_enabled_on_cloud_installs_structured_handler(
            self):
        buf = io.StringIO()

        with mock.patch('sys.stdout', buf):
            with mock.patch.object(log_util,
                                   'running_on_cloud',
                                   return_value=True):
                log_util.configure_logging(enable_cloud_logging=True)
            logging.info('URL: https://api.example.com/v1?key=cloud-on-secret')

        self.assertEqual(len(self.root_logger.handlers), 1)
        self.assertIsInstance(self.root_logger.handlers[0],
                              StructuredLogHandler)
        output = buf.getvalue()
        self.assertIn(f'key={redaction.REDACTED}', output)
        self.assertNotIn('cloud-on-secret', output)

    def test_configure_logging_local_path_installs_filter_and_redacts(self):
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        self.root_logger.addHandler(handler)
        self.root_logger.setLevel(logging.INFO)

        with mock.patch.object(log_util, 'running_on_cloud',
                               return_value=False):
            log_util.configure_logging(enable_cloud_logging=False)
        logging.info('URL: https://api.example.com/v1?token=test-dc-key-1234')
        logging.getLogger('child.local').info(
            'Auth: Bearer test-bearer-token-9999')

        output = buf.getvalue()
        self.assertEqual(len(handler.filters), 1)
        self.assertIn(f'token={redaction.REDACTED}', output)
        self.assertIn(f'Bearer {redaction.REDACTED}', output)
        self.assertNotIn('test-dc-key-1234', output)
        self.assertNotIn('test-bearer-token-9999', output)

    def test_configure_logging_local_with_empty_handlers_redacts_child_and_last_resort(
            self):
        buf = io.StringIO()

        with mock.patch('sys.stderr', buf):
            with mock.patch.object(log_util,
                                   'running_on_cloud',
                                   return_value=False):
                log_util.configure_logging(enable_cloud_logging=False)
            logging.getLogger('urllib3.connectionpool').warning(
                'Retrying https://api.example.com/v1?key=urllib3-child-secret')

        output = buf.getvalue()
        self.assertIn(f'key={redaction.REDACTED}', output)
        self.assertNotIn('urllib3-child-secret', output)
        self.assertIsNotNone(logging.lastResort)
        self.assertIsInstance(logging.lastResort.filters[-1],
                              redaction.SecretRedactingFilter)

    def test_configure_logging_cloud_disabled_installs_filter(self):
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        self.root_logger.addHandler(handler)
        self.root_logger.setLevel(logging.INFO)

        with mock.patch.object(log_util, 'running_on_cloud', return_value=True):
            log_util.configure_logging(enable_cloud_logging=False)
        logging.info('URL: https://api.example.com/v1?key=test-dc-key-1234')

        output = buf.getvalue()
        self.assertEqual(len(handler.filters), 1)
        self.assertIn(f'key={redaction.REDACTED}', output)
        self.assertNotIn('test-dc-key-1234', output)

    def test_log_function_call_redacts_without_filter_installed(self):
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        self.root_logger.addHandler(handler)
        self.root_logger.setLevel(logging.DEBUG)
        redaction.register_secrets('test-dc-key-1234')

        @log_util.log_function_call
        def failing_fn():
            raise RuntimeError(
                'Failed https://api.example.com/v1?key=test-dc-key-1234')

        with self.assertRaises(RuntimeError):
            failing_fn()

        output = buf.getvalue()
        self.assertEqual(len(handler.filters), 0)
        self.assertIn('Function error: failing_fn:', output)
        self.assertIn('Traceback', output)
        self.assertIn(f'key={redaction.REDACTED}', output)
        self.assertNotIn('test-dc-key-1234', output)

    def test_log_function_call_preserves_original_exception_when_str_raises(
            self):

        class _BrokenError(RuntimeError):

            def __str__(self) -> str:
                raise ValueError('secret-from-broken-str-999')

        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        self.root_logger.addHandler(handler)
        self.root_logger.setLevel(logging.DEBUG)

        @log_util.log_function_call
        def failing_fn():
            raise _BrokenError()

        with self.assertRaises(_BrokenError):
            failing_fn()

        output = buf.getvalue()
        self.assertIn('[REDACTED: log redaction failed (ValueError)]', output)
        self.assertNotIn('secret-from-broken-str-999', output)

    def test_log_struct_fails_closed_when_redaction_raises(self):
        buf = io.StringIO()

        with mock.patch.object(
                redaction,
                'redact_dict',
                side_effect=RuntimeError('secret-from-exc-9999'),
        ):
            with contextlib.redirect_stdout(buf):
                log_util.log_struct(
                    'ERROR',
                    'Raw secret-msg-1111',
                    {
                        'api_key': 'secret-label-2222',
                        'stage': 'SCRIPT',
                    },
                )

        raw_output = buf.getvalue()
        payload = json.loads(raw_output)
        self.assertEqual(
            payload,
            {
                'message': '[REDACTED: log redaction failed (RuntimeError)]',
                'severity': 'ERROR',
            },
        )
        self.assertNotIn('secret-from-exc-9999', raw_output)
        self.assertNotIn('secret-msg-1111', raw_output)
        self.assertNotIn('secret-label-2222', raw_output)

    def test_log_struct_redacts_url_in_level(self):
        buf = io.StringIO()

        with contextlib.redirect_stdout(buf):
            log_util.log_struct(
                'https://api.example.com/v1?key=level-val-123',
                'ok',
                {},
            )

        raw_output = buf.getvalue()
        payload = json.loads(raw_output)
        self.assertEqual(
            payload,
            {
                'message': 'ok',
                'severity': 'https://api.example.com/v1?key=[REDACTED]',
            },
        )
        self.assertNotIn('level-val-123', raw_output)

    def test_log_struct_fails_closed_when_level_str_raises(self):

        class _BrokenLevel:

            def __str__(self) -> str:
                raise RuntimeError('broken-level-val-999')

        buf = io.StringIO()

        with contextlib.redirect_stdout(buf):
            log_util.log_struct(_BrokenLevel(), 'ok', {})

        raw_output = buf.getvalue()
        payload = json.loads(raw_output)
        self.assertEqual(
            payload,
            {
                'message': '[REDACTED: log redaction failed (RuntimeError)]',
                'severity': 'ERROR',
            },
        )
        self.assertNotIn('broken-level-val-999', raw_output)


if __name__ == '__main__':
    unittest.main()
