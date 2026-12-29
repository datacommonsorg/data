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
"""Unit tests for BLS_LAUS download.py."""

import importlib.util
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_DOWNLOAD_PATH = os.path.join(_SCRIPT_DIR, 'download.py')
_SPEC = importlib.util.spec_from_file_location('bls_laus_download',
                                               _DOWNLOAD_PATH)
assert _SPEC is not None and _SPEC.loader is not None
download = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(download)


class _FakeResponse:
    """Minimal fake streaming HTTP response for curl_cffi tests."""

    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self._body = body
        self.closed = False

    def iter_content(self, chunk_size: int = None):
        step = chunk_size or 1024
        for i in range(0, len(self._body), step):
            yield self._body[i:i + step]

    def close(self) -> None:
        self.closed = True


class DownloadTest(unittest.TestCase):

    @mock.patch.object(download.time, 'sleep', return_value=None)
    @mock.patch.object(download.curl_requests, 'get')
    def test_download_bls_file_retries_and_validates(self, mock_get,
                                                     mock_sleep):
        valid_body = b'area_type_code\tarea_code\tarea_text\nA\tST0600000000000\tCA\n'
        with tempfile.TemporaryDirectory() as tmpdir:
            # Transient 403 followed by 200 succeeds.
            mock_get.side_effect = [
                _FakeResponse(403, b'Forbidden'),
                _FakeResponse(200, valid_body),
            ]
            out = download.download_bls_file('la.area',
                                             tmpdir,
                                             max_attempts=3,
                                             retry_delay_secs=1)
            self.assertTrue(os.path.exists(out))
            with open(out, 'rb') as fh:
                self.assertEqual(fh.read(), valid_body)
            self.assertEqual(mock_get.call_count, 2)
            mock_sleep.assert_called_once()

            # Permanent 404 fails fast without retry.
            mock_get.reset_mock()
            mock_sleep.reset_mock()
            mock_get.side_effect = [_FakeResponse(404, b'Not Found')]
            with self.assertRaises(IOError):
                download.download_bls_file('la.data.2.AllStatesU',
                                           tmpdir,
                                           max_attempts=3,
                                           retry_delay_secs=1)
            self.assertEqual(mock_get.call_count, 1)
            mock_sleep.assert_not_called()

            # HTML soft-404 with HTTP 200 is rejected.
            mock_get.reset_mock()
            mock_get.side_effect = [
                _FakeResponse(200, b'<html><body>Access Denied</body></html>'),
                _FakeResponse(200, b'<html><body>Access Denied</body></html>'),
            ]
            with self.assertRaises(IOError):
                download.download_bls_file('la.area',
                                           tmpdir,
                                           max_attempts=2,
                                           retry_delay_secs=1)
            self.assertEqual(mock_get.call_count, 2)

            # Plain-text soft-404 and header-only truncated HTTP 200 are rejected.
            mock_get.reset_mock()
            mock_get.side_effect = [
                _FakeResponse(200, b'404 Not Found\n'),
                _FakeResponse(200, b'area_type_code\tarea_code\tarea_text\n'),
            ]
            with self.assertRaises(IOError):
                download.download_bls_file('la.area',
                                           tmpdir,
                                           max_attempts=2,
                                           retry_delay_secs=1)
            self.assertEqual(mock_get.call_count, 2)

    @mock.patch.object(download.time, 'sleep', return_value=None)
    @mock.patch.object(download.curl_requests, 'get')
    def test_download_bls_file_exponential_timeout_and_cap(
            self, mock_get, mock_sleep):
        valid_body = b'area_type_code\tarea_code\tarea_text\nA\tST0600000000000\tCA\n'
        with tempfile.TemporaryDirectory() as tmpdir:
            mock_get.side_effect = [
                OSError('timed out'),
                OSError('timed out'),
                _FakeResponse(200, valid_body),
            ]
            download.download_bls_file('la.area',
                                       tmpdir,
                                       max_attempts=3,
                                       retry_delay_secs=1)
            timeouts = [c.kwargs['timeout'] for c in mock_get.call_args_list]
            self.assertEqual(timeouts, [60, 120, 240])
            self.assertEqual(mock_sleep.call_args_list,
                             [mock.call(1), mock.call(2)])

            # Cap at max_timeout_secs when additional attempts exceed the cap.
            mock_get.reset_mock()
            mock_sleep.reset_mock()
            mock_get.side_effect = [
                OSError('timed out'),
                OSError('timed out'),
                OSError('timed out'),
                _FakeResponse(200, valid_body),
            ]
            download.download_bls_file('la.area',
                                       tmpdir,
                                       max_attempts=4,
                                       retry_delay_secs=1,
                                       timeout_secs=60,
                                       timeout_multiplier=2,
                                       max_timeout_secs=180)
            capped_timeouts = [
                c.kwargs['timeout'] for c in mock_get.call_args_list
            ]
            self.assertEqual(capped_timeouts, [60, 120, 180, 180])

    @mock.patch.object(download.curl_requests, 'Session')
    def test_download_all_files_reuses_session(self, mock_session_cls):
        session_instance = mock.MagicMock()
        mock_session_cls.return_value.__enter__.return_value = session_instance

        def fake_get(url, timeout, stream):
            del timeout, stream
            if url.endswith('/la.area'):
                return _FakeResponse(
                    200,
                    b'area_type_code\tarea_code\tarea_text\nA\tST0600000000000\tCA\n'
                )
            return _FakeResponse(
                200,
                b'series_id\tyear\tperiod\tvalue\nLAUST060000000000003\t2025\tM01\t4.0\n'
            )

        session_instance.get.side_effect = fake_get
        with tempfile.TemporaryDirectory() as tmpdir:
            files = download.download_all_files(tmpdir)
            self.assertEqual(len(files), 1 + len(download.OBS_FILES))
            self.assertEqual(session_instance.get.call_count,
                             1 + len(download.OBS_FILES))
            mock_session_cls.assert_called_once_with(
                impersonate=download.DOWNLOAD_IMPERSONATE)

    def test_main_configures_structured_logging_and_emits_events(self):
        with mock.patch.object(
                download.log_util,
                'configure_logging') as mock_cfg, mock.patch.object(
                    download,
                    'download_all_files') as mock_dl_all, mock.patch.object(
                        download, '_FLAGS',
                        SimpleNamespace(raw_dir='/tmp/raw_dir')):
            download.main(['download.py'])
            mock_cfg.assert_called_once_with(enable_cloud_logging=True)
            mock_dl_all.assert_called_once_with('/tmp/raw_dir')

    @mock.patch.object(download.time, 'sleep', return_value=None)
    @mock.patch.object(download.curl_requests, 'Session')
    def test_structured_logging_events_emitted(self, mock_session_cls,
                                               mock_sleep):
        del mock_sleep
        session_instance = mock.MagicMock()
        mock_session_cls.return_value.__enter__.return_value = session_instance
        valid_area = b'area_type_code\tarea_code\tarea_text\nA\tST0600000000000\tCA\n'
        valid_obs = b'series_id\tyear\tperiod\tvalue\nLAUST060000000000003\t2025\tM01\t4.0\n'

        session_instance.get.side_effect = [
            _FakeResponse(503, b'Service Unavailable'),
            _FakeResponse(200, valid_area),
            *[_FakeResponse(200, valid_obs) for _ in download.OBS_FILES],
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(download.log_util,
                                   'log_struct') as mock_log_struct:
                download.download_all_files(tmpdir)

                events = [
                    c.args[2]['event'] for c in mock_log_struct.call_args_list
                ]
                self.assertIn('download_retry', events)
                self.assertIn('download_success', events)
                self.assertEqual(events[-1], 'download_complete')

                retry_call = next(c for c in mock_log_struct.call_args_list
                                  if c.args[2]['event'] == 'download_retry')
                self.assertEqual(retry_call.args[0], 'WARNING')
                self.assertEqual(retry_call.args[2]['method'], 'GET')
                self.assertEqual(retry_call.args[2]['status_code'], 503)
                self.assertTrue(retry_call.args[2]['url'].endswith('/la.area'))

                # Permanent 404 emits download_failed.
                mock_log_struct.reset_mock()
                with mock.patch.object(download.curl_requests,
                                       'get',
                                       return_value=_FakeResponse(
                                           404, b'Not Found')):
                    with self.assertRaises(IOError):
                        download.download_bls_file('la.area', tmpdir)
                failed_call = mock_log_struct.call_args_list[-1]
                self.assertEqual(failed_call.args[0], 'ERROR')
                self.assertEqual(failed_call.args[2]['event'],
                                 'download_failed')
                self.assertEqual(failed_call.args[2]['method'], 'GET')
                self.assertEqual(failed_call.args[2]['status_code'], 404)
                self.assertTrue(failed_call.args[2]['url'].endswith('/la.area'))


if __name__ == '__main__':
    unittest.main()
