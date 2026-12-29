# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for probe_source_url.py."""

import contextlib
import importlib.util
import io
from pathlib import Path
import unittest
from unittest import mock
import urllib.error
import urllib.request

_MODULE_PATH = Path(__file__).with_name('probe_source_url.py')
_SPEC = importlib.util.spec_from_file_location('probe_source_url', _MODULE_PATH)
probe_source_url = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe_source_url)


class ProbeSourceUrlTest(unittest.TestCase):

    def test_rejects_non_http_scheme(self):
        with self.assertRaises(ValueError):
            probe_source_url._check_public_host('file:///etc/passwd')

    def test_rejects_localhost_and_internal_suffixes(self):
        for url in (
                'http://localhost:8080/data.csv',
                'https://metadata.google.internal/computeMetadata/v1/',
                'http://printer.local/status',
        ):
            with self.assertRaises(ValueError):
                probe_source_url._check_public_host(url)

    def test_expects_data_payload(self):
        self.assertTrue(
            probe_source_url._expects_data_payload(
                'https://example.org/files/data_2025.CSV'))
        self.assertTrue(
            probe_source_url._expects_data_payload(
                'https://example.org/files/archive.zip?download=1'))
        self.assertFalse(
            probe_source_url._expects_data_payload(
                'https://example.org/datasets/overview'))

    def test_retries_without_range_only_on_416(self):
        url = 'https://example.org/page'
        for code, calls in ((416, 2), (404, 1)):
            request = urllib.request.Request(url,
                                             headers={'Range': 'bytes=0-1'})
            error = urllib.error.HTTPError(url, code, 'error', None, None)
            opener = mock.Mock()
            opener.open.side_effect = [error, 'page']
            if code == 416:
                self.assertEqual(probe_source_url._open(opener, request, 5),
                                 'page')
                self.assertFalse(request.has_header('Range'))
            else:
                with self.assertRaises(urllib.error.HTTPError):
                    probe_source_url._open(opener, request, 5)
            self.assertEqual(opener.open.call_count, calls)

    def test_logs_error_and_records_status_on_redirect(self):
        old_url = 'https://old.example.org/data.csv'
        new_url = 'https://new.example.org/data.csv'
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.getcode.return_value = 200
        resp.headers = {'Content-Type': 'text/csv'}
        resp.read.return_value = b'col1,col2\n1,2\n'
        resp.geturl.return_value = new_url

        def fake_build_opener(handler):
            opener = mock.Mock()

            def fake_open(req, timeout):
                del timeout
                handler.redirect_request(req, None, 302, 'Found', {}, new_url)
                return resp

            opener.open.side_effect = fake_open
            return opener

        stderr_buf = io.StringIO()
        with (
                mock.patch.object(probe_source_url, '_check_public_host'),
                mock.patch.object(urllib.request,
                                  'build_opener',
                                  side_effect=fake_build_opener),
                contextlib.redirect_stderr(stderr_buf),
        ):
            result = probe_source_url.probe(old_url, 5.0)

        self.assertEqual(result['http_status'], 200)
        self.assertEqual(result['redirect_status'], 302)
        self.assertEqual(result['final_url'], new_url)
        self.assertIsNone(result['error'])
        self.assertIn('ERROR:', stderr_buf.getvalue())
        self.assertIn('HTTP 302', stderr_buf.getvalue())
        self.assertIn(new_url, stderr_buf.getvalue())


if __name__ == '__main__':
    unittest.main()
