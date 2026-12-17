# Copyright 2020 Google LLC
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
"""
Tests for app/utils.py and test/utils.py.
"""

import datetime
import hashlib
import tempfile
import unittest
from unittest import mock

import app.utils
import requests
import test.utils

from util import redaction_util


class AppUtilsTest(unittest.TestCase):
    """Tests for app/utils.py."""

    def test_pacific_time_to_datetime(self):
        """Tests that the string returned by pacific_time can be converted to
        a datetime object and the timezone component is correct."""
        time_iso = app.utils.pacific_time()
        time_datetime = datetime.datetime.fromisoformat(time_iso)
        offset = time_datetime.utcoffset().total_seconds()
        self.assertTrue(offset in (-(7 * 60 * 60), -(8 * 60 * 60)))
        tzname = time_datetime.tzname()
        self.assertTrue(tzname in ('UTC-07:00', 'UTC-08:00'))

    def test_pacific_time_to_datetime_then_back(self):
        """Tests that the string returned by pacific_time can be converted to
        a datetime object and remains the same when converted back."""
        time_iso = app.utils.pacific_time()
        time_datetime = datetime.datetime.fromisoformat(time_iso)
        self.assertEqual(time_iso, time_datetime.isoformat())

    def test_next_utc_date(self):
        """Tests next_utc_date."""
        # At 00:00 on Friday.
        cron_expression = '0 0 * * FRI'
        # Friday.
        from_time = datetime.datetime(2024, 12, 13)
        self.assertEqual(app.utils.next_utc_date(cron_expression, from_time),
                         '2024-12-20')

    def test_download_file(self):
        """Response does not have a Content-Disposition header."""
        url = ('https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/'
               'pdf/dummy.pdf')
        with tempfile.TemporaryDirectory() as dest_dir:
            path = app.utils.download_file(url, dest_dir)
            with open(path, 'rb') as file:
                self.assertEqual('90ffd2359008d82298821d16b21778c5c39aec36',
                                 hashlib.sha1(file.read()).hexdigest())

    def test_download_file_timeout(self):
        """Raises requests.Timeout exception."""
        url = ('https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/'
               'pdf/dummy.pdf')
        with tempfile.TemporaryDirectory() as dest_dir:
            self.assertRaises(requests.Timeout, app.utils.download_file, url,
                              dest_dir, 0.000000001)

    def test_download_file_timeout_redacts_secret_url(self):
        mock_response = mock.MagicMock()
        mock_response.__enter__.return_value = mock_response
        mock_response.headers.get.return_value = (
            'attachment; filename=data.csv')
        mock_response.iter_content.return_value = [b'chunk1', b'chunk2']
        url = ('https://api.example.com/data.csv'
               '?api_key=test-download-key&page=1')

        with tempfile.TemporaryDirectory() as dest_dir:
            with mock.patch('app.utils.requests.get',
                            return_value=mock_response):
                with mock.patch('app.utils.time.time', side_effect=[0.0, 10.0]):
                    with self.assertRaises(requests.Timeout) as ctx:
                        app.utils.download_file(url, dest_dir, timeout=1.0)

        self.assertEqual(
            str(ctx.exception),
            f'Downloading https://api.example.com/data.csv'
            f'?api_key={redaction_util.REDACTED}&page=1 timed out',
        )
        self.assertNotIn('test-download-key', str(ctx.exception))

    @mock.patch('requests.Response')
    def test_get_filename(self, response):
        response.headers.get.return_value = 'attachment; filename=FRB_H15.csv'
        self.assertEqual('FRB_H15.csv', app.utils._get_filename(response))
        response.headers.get.assert_called_once_with('Content-Disposition')

    @mock.patch('requests.Response')
    def test_get_filename_raise(self, response):
        response.headers.get.return_value = 'attachment'
        self.assertRaises(ValueError, app.utils._get_filename, response)
        response.headers.get.assert_called_once_with('Content-Disposition')


class TestUtilsTest(unittest.TestCase):
    """Tests for test/utils.py."""

    def test_compare_lines(self):
        lines = 100
        with tempfile.NamedTemporaryFile(mode='w+') as expected:
            for i in range(lines):
                expected.write(f'{i}\n')
            expected.flush()
            with tempfile.NamedTemporaryFile(mode='w+') as to_test:
                for i in range(lines):
                    to_test.write(f'{i}\n')
                to_test.flush()
                self.assertTrue(
                    test.utils.compare_lines(expected.name, to_test.name,
                                             lines))
                self.assertTrue(
                    test.utils.compare_lines(expected.name, to_test.name, lines,
                                             True))

                self.assertTrue(
                    test.utils.compare_lines(expected.name, to_test.name,
                                             999999))
                self.assertTrue(
                    test.utils.compare_lines(expected.name, to_test.name,
                                             999999, True))

                to_test.write('one-more-line-at-end\n')
                to_test.flush()
                self.assertTrue(
                    test.utils.compare_lines(expected.name, to_test.name,
                                             lines))
                self.assertFalse(
                    test.utils.compare_lines(expected.name, to_test.name, lines,
                                             True))

                to_test.seek(0)
                to_test.write('one-more-line-at-start\n')
                to_test.flush()
                self.assertFalse(
                    test.utils.compare_lines(expected.name, to_test.name,
                                             lines))
                self.assertFalse(
                    test.utils.compare_lines(expected.name, to_test.name, lines,
                                             True))
