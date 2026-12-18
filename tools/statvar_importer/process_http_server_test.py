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
"""Unit tests for process_http_server.py."""

import copy
import io
import itertools
import logging as std_logging
import os
import sys
import unittest
from unittest import mock

from absl import logging

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_SCRIPT_DIR))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(_REPO_ROOT)
sys.path.append(os.path.join(_REPO_ROOT, 'util'))

import process_http_server
import redaction


def _collect_logger_handlers(obj):
    return list(obj.handlers) if isinstance(obj, std_logging.Logger) else []


def _snapshot_handler_filters(handler: std_logging.Handler):
    return (handler, list(handler.filters))


def _restore_handler_filters(entry):
    handler, saved_filters = entry
    handler.filters[:] = saved_filters


class ProcessHttpServerTest(unittest.TestCase):

    def test_do_post_redacts_stream_output_and_handles_none_stderr(self):
        handler = object.__new__(process_http_server.ProcessHandler)
        handler.wfile = io.BytesIO()
        handler.send_response = mock.MagicMock()
        handler.send_header = mock.MagicMock()
        handler.end_headers = mock.MagicMock()
        handler.parse_form_data = mock.MagicMock(return_value={
            'dc_api_key': 'test-form-val-1111',
            'input_data': 'sample.csv',
        })

        mock_proc = mock.MagicMock(
            stdout=[b'Fetched https://api.example.com/v1?key=test-url-val\n'],
            stderr=None,
            returncode=0,
        )
        fake_config = {'script': 'worker.py', 'forms': [{}]}
        with mock.patch.dict(process_http_server._HTTP_CONFIG,
                             fake_config,
                             clear=True), mock.patch.object(
                                 sys, 'argv', ['server.py']), mock.patch.object(
                                     process_http_server.subprocess,
                                     'Popen',
                                     return_value=mock_proc,
                                 ):
            with self.assertLogs('absl', level='INFO') as logs:
                handler.do_POST()

        response_text = handler.wfile.getvalue().decode('utf-8')
        all_logs = '\n'.join(logs.output)

        self.assertIn(f'--dc_api_key={redaction.REDACTED}', response_text)
        self.assertIn(f'key={redaction.REDACTED}', response_text)
        self.assertNotIn('test-form-val-1111', response_text)
        self.assertNotIn('test-url-val', response_text)
        self.assertIn(f'--dc_api_key={redaction.REDACTED}', all_logs)
        self.assertIn(f'key={redaction.REDACTED}', all_logs)
        self.assertNotIn('test-form-val-1111', all_logs)
        self.assertNotIn('test-url-val', all_logs)

    def test_run_http_server_installs_redacting_filter(self):
        root_logger = std_logging.getLogger()
        absl_logger = std_logging.getLogger('absl')
        absl_handler = logging.get_absl_handler()
        last_resort = std_logging.lastResort

        orig_root_filters = list(root_logger.filters)
        orig_absl_filters = list(absl_logger.filters)
        all_handlers = (list(root_logger.handlers) + list(
            itertools.chain.from_iterable(
                map(_collect_logger_handlers,
                    std_logging.Logger.manager.loggerDict.values()))))
        orig_handler_filters = list(map(_snapshot_handler_filters,
                                        all_handlers))
        orig_absl_handler_filters = (list(absl_handler.filters)
                                     if absl_handler is not None else None)
        orig_last_resort_filters = (list(last_resort.filters)
                                    if last_resort is not None else None)
        orig_http_config = copy.deepcopy(process_http_server._HTTP_CONFIG)

        def _restore():
            root_logger.filters[:] = orig_root_filters
            absl_logger.filters[:] = orig_absl_filters
            list(map(_restore_handler_filters, orig_handler_filters))
            if absl_handler is not None and orig_absl_handler_filters is not None:
                absl_handler.filters[:] = orig_absl_handler_filters
            if last_resort is not None and orig_last_resort_filters is not None:
                last_resort.filters[:] = orig_last_resort_filters

        self.addCleanup(_restore)
        self.addCleanup(setattr, process_http_server, '_HTTP_CONFIG',
                        orig_http_config)
        root_logger.filters.clear()
        absl_logger.filters.clear()

        fake_flags = mock.MagicMock(
            http_port=8080,
            http_config='',
            http_server_threads=1,
            http_server_timeout=1,
        )
        fake_flags.get_flags_for_module.return_value = []
        with mock.patch.object(process_http_server, '_FLAGS',
                               fake_flags), mock.patch.object(
                                   process_http_server,
                                   'ThreadedHTTPServer',
                               ):
            started = process_http_server.run_http_server(
                http_port=8080,
                script='worker.py',
                config={'forms': [{}]},
            )

        self.assertTrue(started)
        with self.assertLogs('absl', level='INFO') as logs:
            logging.info(
                'HTTP fetch https://api.example.com/v1?key=test-srv-val')

        self.assertEqual(len(logs.output), 1)
        self.assertIn(f'key={redaction.REDACTED}', logs.output[0])
        self.assertNotIn('test-srv-val', logs.output[0])


if __name__ == '__main__':
    unittest.main()
