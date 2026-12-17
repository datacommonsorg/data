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
import io
import json
import logging
import os
import sys
import unittest
from unittest import mock

from google.cloud.logging.handlers import StructuredLogHandler

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SCRIPT_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import log_util
from util import redaction_util


class LogUtilTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction_util.clear_registered_secrets()
        self.root_logger = logging.getLogger()
        self.absl_logger = logging.getLogger('absl')
        self._saved_root_handlers = list(self.root_logger.handlers)
        self._saved_root_filters = list(self.root_logger.filters)
        self._saved_root_level = self.root_logger.level
        self._saved_absl_handlers = list(self.absl_logger.handlers)
        self._saved_absl_filters = list(self.absl_logger.filters)
        self._saved_absl_level = self.absl_logger.level
        self.root_logger.handlers[:] = []
        self.root_logger.filters[:] = []
        self.absl_logger.handlers[:] = []
        self.absl_logger.filters[:] = []
        self.addCleanup(self._restore_logging_state)

    def _restore_logging_state(self):
        self.root_logger.handlers[:] = self._saved_root_handlers
        self.root_logger.filters[:] = self._saved_root_filters
        self.root_logger.setLevel(self._saved_root_level)
        self.absl_logger.handlers[:] = self._saved_absl_handlers
        self.absl_logger.filters[:] = self._saved_absl_filters
        self.absl_logger.setLevel(self._saved_absl_level)
        redaction_util.clear_registered_secrets()

    def test_log_struct_redacts_message_and_labels(self):
        redaction_util.register_secrets('test-dc-key-1234')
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
                'api_key': redaction_util.REDACTED,
                'stage': 'SCRIPT',
                'rows': 10,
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
                'Auth: Bearer test-bearer-token-9999')

        self.assertEqual(len(self.root_logger.handlers), 1)
        self.assertIsInstance(handler, StructuredLogHandler)
        self.assertEqual(handler.filters, filters_before)
        self.assertIsInstance(handler.filters[-1],
                              redaction_util.SecretRedactingFilter)
        self.assertEqual(len(self.root_logger.filters), 1)
        output = buf.getvalue()
        self.assertIn(f'key={redaction_util.REDACTED}', output)
        self.assertIn(f'Bearer {redaction_util.REDACTED}', output)
        self.assertNotIn('test-dc-key-1234', output)
        self.assertNotIn('test-bearer-token-9999', output)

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
        self.assertIn(f'token={redaction_util.REDACTED}', output)
        self.assertIn(f'Bearer {redaction_util.REDACTED}', output)
        self.assertNotIn('test-dc-key-1234', output)
        self.assertNotIn('test-bearer-token-9999', output)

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
        self.assertIn(f'key={redaction_util.REDACTED}', output)
        self.assertNotIn('test-dc-key-1234', output)

    def test_log_function_call_redacts_exception_message_and_traceback(self):
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        self.root_logger.addHandler(handler)
        self.root_logger.setLevel(logging.DEBUG)
        log_util.install_redacting_filter()
        redaction_util.register_secrets('test-dc-key-1234')

        @log_util.log_function_call
        def failing_fn():
            raise RuntimeError(
                'Failed https://api.example.com/v1?key=test-dc-key-1234')

        with self.assertRaises(RuntimeError):
            failing_fn()

        output = buf.getvalue()
        self.assertIn('Function error: failing_fn:', output)
        self.assertIn('Traceback', output)
        self.assertIn(f'key={redaction_util.REDACTED}', output)
        self.assertNotIn('test-dc-key-1234', output)

    def test_log_struct_fails_closed_when_redaction_raises(self):
        buf = io.StringIO()

        with mock.patch.object(
                redaction_util,
                'redact_text',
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


if __name__ == '__main__':
    unittest.main()
