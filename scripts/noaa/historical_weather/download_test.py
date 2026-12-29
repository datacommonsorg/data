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
"""Unit tests for download.py."""

import gzip
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)

import download


def _make_response(status_code: int,
                   content: bytes = b'',
                   headers: dict | None = None) -> mock.MagicMock:
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = headers or {'Content-Length': str(len(content))}
    resp.iter_content.return_value = [content] if content else []
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def _gzip_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode='wb') as gz:
        gz.write(text.encode('utf-8'))
    return buf.getvalue()


class DownloadTest(unittest.TestCase):

    def test_primary_success_and_atomic_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, '2024.csv.gz')
            payload = _gzip_bytes('USW00094846,20240101,TMAX,100,,,W,2400\n')
            session = mock.create_autospec(requests.Session, instance=True)
            session.get.return_value = _make_response(
                200,
                content=payload,
                headers={
                    'ETag': '"abc"',
                    'Content-Length': str(len(payload)),
                },
            )

            result = download.download_file_atomic(
                session,
                [
                    'https://primary.example/2024.csv.gz',
                    'https://fallback.example/2024.csv.gz',
                ],
                dest,
                validate_gzip=True,
            )

            self.assertEqual(result['status'], 'downloaded')
            self.assertEqual(result['url'],
                             'https://primary.example/2024.csv.gz')
            self.assertTrue(os.path.exists(dest))
            self.assertFalse(os.path.exists(f'{dest}.tmp'))
            session.get.assert_called_once()

    def test_fallback_when_primary_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, 'stations.txt')
            session = mock.create_autospec(requests.Session, instance=True)
            session.get.side_effect = [
                _make_response(404),
                _make_response(200, content=b'station-data'),
            ]

            result = download.download_file_atomic(
                session,
                [
                    'https://primary.example/stations.txt',
                    'https://fallback.example/stations.txt',
                ],
                dest,
            )

            self.assertEqual(result['status'], 'downloaded')
            self.assertEqual(result['url'],
                             'https://fallback.example/stations.txt')
            with open(dest, 'rb') as f:
                self.assertEqual(f.read(), b'station-data')

    def test_raises_when_all_mirrors_fail(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, '2024.csv.gz')
            session = mock.create_autospec(requests.Session, instance=True)
            session.get.side_effect = [
                _make_response(503),
                requests.ConnectionError('network down'),
            ]

            with self.assertRaises(download.DownloadError):
                download.download_file_atomic(
                    session,
                    [
                        'https://primary.example/2024.csv.gz',
                        'https://fallback.example/2024.csv.gz',
                    ],
                    dest,
                    validate_gzip=True,
                )
            self.assertFalse(os.path.exists(dest))
            self.assertFalse(os.path.exists(f'{dest}.tmp'))

    def test_rejects_corrupt_gzip_and_cleans_tmp(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, '2024.csv.gz')
            session = mock.create_autospec(requests.Session, instance=True)
            session.get.return_value = _make_response(200, content=b'not-gzip')

            with self.assertRaises(download.DownloadError):
                download.download_file_atomic(
                    session,
                    ['https://primary.example/2024.csv.gz'],
                    dest,
                    validate_gzip=True,
                )
            self.assertFalse(os.path.exists(dest))
            self.assertFalse(os.path.exists(f'{dest}.tmp'))

    def test_rejects_html_soft_404_and_falls_back(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, 'stations.txt')
            session = mock.create_autospec(requests.Session, instance=True)
            session.get.side_effect = [
                _make_response(
                    200,
                    content=
                    b'<!DOCTYPE html><html><title>404 Not Found</title></html>',
                ),
                _make_response(200, content=b'USW00094846  41.9950  -87.9336'),
            ]

            result = download.download_file_atomic(
                session,
                [
                    'https://primary.example/stations.txt',
                    'https://fallback.example/stations.txt',
                ],
                dest,
            )

            self.assertEqual(result['status'], 'downloaded')
            self.assertEqual(result['url'],
                             'https://fallback.example/stations.txt')
            with open(dest, 'rb') as f:
                self.assertEqual(f.read(), b'USW00094846  41.9950  -87.9336')

    def test_reuses_cached_file_when_etag_matches(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, '2024.csv.gz')
            payload = _gzip_bytes('USW00094846,20240101,TMAX,100,,,W,2400\n')
            session = mock.create_autospec(requests.Session, instance=True)
            headers = {
                'ETag': '"v1"',
                'Content-Length': str(len(payload)),
            }
            session.get.return_value = _make_response(200,
                                                      content=payload,
                                                      headers=headers)
            download.download_file_atomic(
                session,
                ['https://primary.example/2024.csv.gz'],
                dest,
                validate_gzip=True,
            )

            session.get.reset_mock()
            session.head.return_value = _make_response(200, headers=headers)
            reused = download.download_file_atomic(
                session,
                ['https://primary.example/2024.csv.gz'],
                dest,
                validate_gzip=True,
                reuse_if_unchanged=True,
            )

            self.assertEqual(reused['status'], 'reused')
            session.get.assert_not_called()

    def test_redownloads_when_etag_changes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, '2024.csv.gz')
            payload1 = _gzip_bytes('USW00094846,20240101,TMAX,100,,,W,2400\n')
            payload2 = _gzip_bytes('USW00094846,20240102,TMAX,120,,,W,2400\n')
            session = mock.create_autospec(requests.Session, instance=True)
            session.get.return_value = _make_response(
                200,
                content=payload1,
                headers={
                    'ETag': '"v1"',
                    'Content-Length': str(len(payload1)),
                },
            )
            download.download_file_atomic(
                session,
                ['https://primary.example/2024.csv.gz'],
                dest,
                validate_gzip=True,
            )

            session.head.return_value = _make_response(
                200,
                headers={
                    'ETag': '"v2"',
                    'Content-Length': str(len(payload2)),
                },
            )
            session.get.return_value = _make_response(
                200,
                content=payload2,
                headers={
                    'ETag': '"v2"',
                    'Content-Length': str(len(payload2)),
                },
            )
            updated = download.download_file_atomic(
                session,
                ['https://primary.example/2024.csv.gz'],
                dest,
                validate_gzip=True,
                reuse_if_unchanged=True,
            )
            self.assertEqual(updated['status'], 'downloaded')

    def test_cleanup_stale_year_files_and_year_validation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for yr in (2022, 2024, 2025):
                p = os.path.join(tmpdir, f'{yr}.csv.gz')
                with open(p, 'wb') as f:
                    f.write(b'data')
                with open(f'{p}.meta.json', 'w', encoding='utf-8') as f:
                    f.write('{}')

            removed = download.cleanup_stale_year_files(tmpdir, {2024, 2025})
            self.assertEqual(removed, [os.path.join(tmpdir, '2022.csv.gz')])
            self.assertFalse(os.path.exists(os.path.join(tmpdir,
                                                         '2022.csv.gz')))
            self.assertFalse(
                os.path.exists(os.path.join(tmpdir, '2022.csv.gz.meta.json')))
            self.assertTrue(os.path.exists(os.path.join(tmpdir, '2024.csv.gz')))

        with self.assertRaises(ValueError):
            download.resolve_year_range(1700, 2024)
        with self.assertRaises(ValueError):
            download.resolve_year_range(2025, 2024)


if __name__ == '__main__':
    unittest.main()
