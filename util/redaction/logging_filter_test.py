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
"""Unit tests for util.redaction.logging_filter."""

import copy
import io
import logging
import os
import sys
import unittest
from unittest import mock

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util.redaction import keys
from util.redaction import logging_filter
from util.redaction import registry
from util.redaction import text


def _make_fake_google_key() -> str:
    # Assemble at runtime so static secret scanners do not flag test literals.
    return 'AIza' + 'SyFakeTestKey' + '0' * 22


class SecretRedactingFilterTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        registry.clear_registered_secrets()
        self.stream = io.StringIO()
        self.handler = logging.StreamHandler(self.stream)
        self.handler.setFormatter(
            logging.Formatter('%(levelname)s:%(message)s'))
        self.filter = logging_filter.SecretRedactingFilter()
        self.handler.addFilter(self.filter)
        self.logger = logging.getLogger(f'{__name__}.{self.id()}')
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False
        self.logger.handlers = [self.handler]

    def tearDown(self):
        self.logger.handlers.clear()
        registry.clear_registered_secrets()
        super().tearDown()

    def test_redacts_string_msg_and_preserves_numeric_and_bool_tuple_args(self):
        fake_google = _make_fake_google_key()
        self.logger.info(
            'Fetched %d rows in %.2fs ok=%s extra=%s from %s (key=%s)',
            42,
            1.25,
            True,
            None,
            'https://api.example.com/v1?key=fake-url-secret&page=2',
            fake_google,
        )

        self.assertEqual(
            self.stream.getvalue(),
            'INFO:Fetched 42 rows in 1.25s ok=True extra=None from '
            'https://api.example.com/v1?key=[REDACTED]&page=2 '
            '(key=[REDACTED])\n',
        )

    def test_redacts_dict_args_for_named_formatting_without_mutating_input(
            self):
        payload = {
            'dc_api_key': 'fake-dc-secret',
            'count': 7,
            'ratio': 0.75,
            'url': 'https://user:pass@example.com/v1',
        }
        snapshot = copy.deepcopy(payload)

        self.logger.info(
            'key=%(dc_api_key)s count=%(count)d ratio=%(ratio).2f url=%(url)s',
            payload,
        )

        self.assertEqual(
            self.stream.getvalue(),
            'INFO:key=[REDACTED] count=7 ratio=0.75 '
            'url=https://[REDACTED]@example.com/v1\n',
        )
        self.assertEqual(payload, snapshot)

    def test_redacts_exception_argument(self):
        err = RuntimeError('Request failed for https://api.example.com?key=sec')

        self.logger.error('Download error: %s', err)

        self.assertEqual(
            self.stream.getvalue(),
            'ERROR:Download error: Request failed for '
            'https://api.example.com?key=[REDACTED]\n',
        )

    def test_redacts_exc_info_traceback_and_clears_raw_exc_info(self):
        registry.register_secrets('traceback-secret-9876')
        captured_records: list[logging.LogRecord] = []

        class _CaptureHandler(logging.Handler):

            def emit(self, record: logging.LogRecord) -> None:
                captured_records.append(record)

        capture = _CaptureHandler()
        capture.addFilter(self.filter)
        self.logger.addHandler(capture)

        try:
            raise ValueError(
                'Failed https://user:fake-trace-pw-99@api.example.com'
                '?token=tok123 with traceback-secret-9876')
        except ValueError:
            self.logger.exception('Operation failed')

        output = self.stream.getvalue()
        self.assertIn('ERROR:Operation failed', output)
        self.assertIn(
            'ValueError: Failed https://[REDACTED]@api.example.com'
            '?token=[REDACTED] with [REDACTED]',
            output,
        )
        self.assertNotIn('fake-trace-pw-99', output)
        self.assertNotIn('tok123', output)
        self.assertNotIn('traceback-secret-9876', output)
        self.assertEqual(len(captured_records), 1)
        self.assertIsNone(captured_records[0].exc_info)

    def test_redacts_preformatted_exc_text_and_stack_info(self):
        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg='Failure with https://api.example.com?key=msg-secret',
            args=(),
            exc_info=None,
            sinfo='Stack frame: https://api.example.com?token=stack-secret',
        )
        record.exc_text = 'Traceback: Bearer supersecretbearertoken123456'

        allowed = self.filter.filter(record)

        self.assertTrue(allowed)
        self.assertEqual(
            record.msg,
            'Failure with https://api.example.com?key=[REDACTED]',
        )
        self.assertEqual(record.exc_text, 'Traceback: Bearer [REDACTED]')
        self.assertEqual(
            record.stack_info,
            'Stack frame: https://api.example.com?token=[REDACTED]',
        )

    def test_redacts_non_string_dict_msg_without_mutating_original(self):
        msg_dict = {
            'dc_api_key': 'fake-dict-msg-secret',
            'count': 3,
            'strip_api_keys': True,
        }
        snapshot = copy.deepcopy(msg_dict)

        self.logger.info(msg_dict)

        self.assertEqual(
            self.stream.getvalue(),
            "INFO:{'dc_api_key': '[REDACTED]', 'count': 3, "
            "'strip_api_keys': True}\n",
        )
        self.assertEqual(msg_dict, snapshot)

    def test_fails_closed_without_crashing_when_redaction_raises(self):

        class _BrokenException(Exception):

            def __str__(self) -> str:
                raise RuntimeError('secret-from-exc-9999')

        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg='Raw secret-msg-1111: %s %s',
            args=(_BrokenException(), 'secret-arg-2222'),
            exc_info=(ValueError, ValueError('secret-exc-3333'), None),
            sinfo='Stack secret-stack-5555',
        )
        record.exc_text = 'Traceback secret-trace-4444'

        self.logger.handle(record)

        output = self.stream.getvalue()
        self.assertEqual(
            output,
            'ERROR:[REDACTED: log redaction failed (RuntimeError)]\n',
        )
        self.assertEqual(record.args, ())
        self.assertIsNone(record.exc_info)
        self.assertIsNone(record.exc_text)
        self.assertIsNone(record.stack_info)
        self.assertNotIn('secret-from-exc-9999', output)
        self.assertNotIn('secret-msg-1111', output)
        self.assertNotIn('secret-arg-2222', output)
        self.assertNotIn('secret-exc-3333', output)
        self.assertNotIn('secret-trace-4444', output)
        self.assertNotIn('secret-stack-5555', output)

    def test_formats_percent_urls_before_redacting_without_type_or_padding_errors(
            self):
        self.logger.info('GET https://api.example.com/v1?key=%s',
                         'my-query-secret')
        self.logger.info('GET https://%s:%s@api.example.com/v1', 'alice',
                         'superpass')
        self.logger.info('GET https://api.example.com/v1/key/%s/items',
                         'my-path-secret')
        self.logger.info(
            'GET https://api.example.com/v1?api_key=real-key&page=%d&rate=%.2f '
            '(100%%)',
            3,
            1.25,
        )

        self.assertEqual(
            self.stream.getvalue(),
            'INFO:GET https://api.example.com/v1?key=[REDACTED]\n'
            'INFO:GET https://[REDACTED]@api.example.com/v1\n'
            'INFO:GET https://api.example.com/v1/key/[REDACTED]/items\n'
            'INFO:GET https://api.example.com/v1?api_key=[REDACTED]'
            '&page=3&rate=1.25 (100%)\n',
        )

    def test_redacts_split_bearer_custom_objects_bytes_and_dict_percent_s_arg(
            self):

        class _UrlHolder:

            def __str__(self) -> str:
                return 'https://api.example.com/v1?key=custom-obj-secret'

        cfg = {'dc_api_key': 'dict-arg-secret', 'count': 5}
        snapshot = copy.deepcopy(cfg)

        self.logger.info('Authorization: Bearer %s',
                         'eyJhbGciOiJIUzI1NiJ9.payload1234')
        self.logger.info(_UrlHolder())
        self.logger.info('got %s', _UrlHolder())
        self.logger.info('bytes %s',
                         b'https://api.example.com/v1?key=bytes-secret')
        self.logger.info('cfg=%s', cfg)

        self.assertEqual(
            self.stream.getvalue(),
            'INFO:Authorization: Bearer [REDACTED]\n'
            'INFO:https://api.example.com/v1?key=[REDACTED]\n'
            'INFO:got https://api.example.com/v1?key=[REDACTED]\n'
            "INFO:bytes b'https://api.example.com/v1?key=[REDACTED]'\n"
            "INFO:cfg={'dc_api_key': '[REDACTED]', 'count': 5}\n",
        )
        self.assertEqual(cfg, snapshot)

    def test_broken_custom_object_str_fails_closed(self):

        class _BrokenObject:

            def __str__(self) -> str:
                raise RuntimeError('secret-from-custom-str-8888')

        self.logger.info(_BrokenObject())
        self.logger.info('got %s', _BrokenObject())

        output = self.stream.getvalue()
        self.assertEqual(
            output,
            'INFO:[REDACTED: log redaction failed (RuntimeError)]\n'
            'INFO:[REDACTED: log redaction failed (RuntimeError)]\n',
        )
        self.assertNotIn('secret-from-custom-str-8888', output)

    def test_redacts_extra_and_cloud_logging_record_attributes(self):
        captured_records: list[logging.LogRecord] = []

        class _CaptureHandler(logging.Handler):

            def emit(self, record: logging.LogRecord) -> None:
                captured_records.append(record)

        capture = _CaptureHandler()
        capture.addFilter(self.filter)
        self.logger.handlers = [capture]

        json_fields = {
            'dc_api_key': 'extra-json-secret',
            'url': 'https://api.example.com/v1?key=extra-url-secret',
            'count': 2,
        }
        labels = {'api_key': 'extra-label-secret', 'env': 'test'}
        http_request = {
            'requestUrl': 'https://api.example.com/v1?token=extra-http-secret',
        }
        http_request_str = (
            '{"requestUrl": "https://api.example.com?key=str-secret"}')
        json_snapshot = copy.deepcopy(json_fields)
        labels_snapshot = copy.deepcopy(labels)
        http_snapshot = copy.deepcopy(http_request)

        self.logger.info(
            'Structured event',
            extra={
                'json_fields': json_fields,
                'labels': labels,
                'http_request': http_request,
                'dc_api_key': 'top-level-extra-secret',
                '_http_request_str': http_request_str,
            },
        )

        self.assertEqual(len(captured_records), 1)
        rec = captured_records[0]
        self.assertEqual(
            rec.json_fields,
            {
                'dc_api_key': keys.REDACTED,
                'url': 'https://api.example.com/v1?key=[REDACTED]',
                'count': 2,
            },
        )
        self.assertEqual(
            rec.labels,
            {
                'api_key': keys.REDACTED,
                'env': 'test',
            },
        )
        self.assertEqual(
            rec.http_request,
            {
                'requestUrl': 'https://api.example.com/v1?token=[REDACTED]',
            },
        )
        self.assertEqual(rec.dc_api_key, keys.REDACTED)
        self.assertEqual(
            rec._http_request_str,
            '{"requestUrl": "https://api.example.com?key=[REDACTED]"}',
        )
        self.assertEqual(json_fields, json_snapshot)
        self.assertEqual(labels, labels_snapshot)
        self.assertEqual(http_request, http_snapshot)

    def test_fail_closed_removes_extra_record_attributes(self):

        class _BrokenObject:

            def __str__(self) -> str:
                raise RuntimeError('secret-in-broken-str')

        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg=_BrokenObject(),
            args=(),
            exc_info=None,
        )
        record.json_fields = {'dc_api_key': 'secret-in-json-fields'}
        record.labels = {'token': 'secret-in-labels'}
        record.http_request = {
            'requestUrl': 'https://api.example.com?key=secret-in-http',
        }

        self.logger.handle(record)

        self.assertEqual(
            self.stream.getvalue(),
            'ERROR:[REDACTED: log redaction failed (RuntimeError)]\n',
        )
        self.assertFalse(hasattr(record, 'json_fields'))
        self.assertFalse(hasattr(record, 'labels'))
        self.assertFalse(hasattr(record, 'http_request'))
        self.assertTrue(getattr(record, '_dc_redacted', False))

    def test_fail_closed_preserves_bool_and_none_extras_while_removing_others(
            self):

        class _BrokenObj:

            def __str__(self) -> str:
                raise RuntimeError('broken-str-value')

        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg=_BrokenObj(),
            args=(),
            exc_info=None,
        )
        record.message = 'stale-unredacted-message'
        record._fatal_flag = True
        record.none_flag = None
        record.raw_field = 'raw-extra-value'
        record.nested_field = {'field': 'nested-value'}

        self.filter.filter(record)

        self.assertEqual(
            record.msg,
            '[REDACTED: log redaction failed (RuntimeError)]',
        )
        self.assertIs(record._fatal_flag, True)
        self.assertIsNone(record.none_flag)
        self.assertFalse(hasattr(record, 'message'))
        self.assertFalse(hasattr(record, 'raw_field'))
        self.assertFalse(hasattr(record, 'nested_field'))
        self.assertTrue(getattr(record, '_dc_redacted', False))

    def test_redacts_exc_info_tuple_with_none_type_and_exception_instance(self):
        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg='Failed',
            args=(),
            exc_info=(
                None,
                ValueError('https://api.example.com/v1?key=tuple-secret'),
                None,
            ),
        )

        self.filter.filter(record)

        self.assertIsNone(record.exc_info)
        self.assertIn(
            'ValueError: https://api.example.com/v1?key=[REDACTED]',
            record.exc_text or '',
        )
        self.assertNotIn('tuple-secret', record.exc_text or '')

    def test_filter_is_idempotent_across_logger_and_handler(self):
        self.logger.addFilter(logging_filter.SecretRedactingFilter())
        self.addCleanup(self.logger.filters.clear)

        with mock.patch.object(
                text,
                'redact_text',
                wraps=text.redact_text,
        ) as mock_redact:
            self.logger.info('GET https://api.example.com/v1?key=idem-secret')

        self.assertEqual(mock_redact.call_count, 1)
        self.assertEqual(
            self.stream.getvalue(),
            'INFO:GET https://api.example.com/v1?key=[REDACTED]\n',
        )


if __name__ == '__main__':
    unittest.main()
