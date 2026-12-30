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
"""Unit tests for download_common.py."""

import gzip
import io
import os
import re
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

import requests

_REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather import download_common


def _make_response(
    status_code: int,
    content: bytes = b'',
    headers: dict | None = None,
) -> mock.MagicMock:
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.content = content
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


def _tar_gz_bytes(filename: str, content: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tf:
        info = tarfile.TarInfo(name=filename)
        info.size = len(content)
        tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


class DownloadCommonTest(unittest.TestCase):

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

            result = download_common.download_file_atomic(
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

            result = download_common.download_file_atomic(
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

            with self.assertRaises(download_common.DownloadError):
                download_common.download_file_atomic(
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

            with self.assertRaises(download_common.DownloadError):
                download_common.download_file_atomic(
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

            result = download_common.download_file_atomic(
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

    def test_reuses_cached_file_when_etag_and_url_match(self):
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
            download_common.download_file_atomic(
                session,
                ['https://primary.example/2024.csv.gz'],
                dest,
                validate_gzip=True,
            )

            session.get.reset_mock()
            session.head.return_value = _make_response(200, headers=headers)
            reused = download_common.download_file_atomic(
                session,
                ['https://primary.example/2024.csv.gz'],
                dest,
                validate_gzip=True,
                reuse_if_unchanged=True,
            )

            self.assertEqual(reused['status'], 'reused')
            session.get.assert_not_called()

    def test_url_change_invalidates_cached_reuse(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, 'ssod_2026.tar.gz')
            payload = _tar_gz_bytes('a.csv', b'col\n1\n')
            headers = {
                'ETag': '"same"',
                'Content-Length': str(len(payload)),
            }
            session = mock.create_autospec(requests.Session, instance=True)
            session.get.return_value = _make_response(200,
                                                      content=payload,
                                                      headers=headers)
            download_common.download_file_atomic(
                session,
                ['https://example.org/ssod_v2.0.0_d2026_c20261201.tar.gz'],
                dest,
                validate_tar_gz=True,
            )

            session.head.return_value = _make_response(200, headers=headers)
            session.get.return_value = _make_response(200,
                                                      content=payload,
                                                      headers=headers)
            updated = download_common.download_file_atomic(
                session,
                ['https://example.org/ssod_v2.0.0_d2026_c20261229.tar.gz'],
                dest,
                validate_tar_gz=True,
                reuse_if_unchanged=True,
            )
            self.assertEqual(updated['status'], 'downloaded')

    def test_validate_tar_gz_accepts_valid_and_rejects_non_tar(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            good = os.path.join(tmpdir, 'good.tar.gz')
            bad = os.path.join(tmpdir, 'bad.tar.gz')
            session = mock.create_autospec(requests.Session, instance=True)
            good_bytes = _tar_gz_bytes('ST.csv', b'STATION\nUSW00094846\n')
            bad_bytes = _gzip_bytes('plain text not tar')
            session.get.return_value = _make_response(200, content=good_bytes)
            res = download_common.download_file_atomic(
                session,
                ['https://example.org/good.tar.gz'],
                good,
                validate_tar_gz=True,
            )
            self.assertEqual(res['status'], 'downloaded')

            session.get.return_value = _make_response(200, content=bad_bytes)
            with self.assertRaises(download_common.DownloadError):
                download_common.download_file_atomic(
                    session,
                    ['https://example.org/bad.tar.gz'],
                    bad,
                    validate_tar_gz=True,
                )
            self.assertFalse(os.path.exists(bad))

    def test_cleanup_stale_files_and_year_validation(self):
        pattern = re.compile(r'^(\d{4})\.csv\.gz$')
        with tempfile.TemporaryDirectory() as tmpdir:
            for yr in (2022, 2024, 2025):
                p = os.path.join(tmpdir, f'{yr}.csv.gz')
                with open(p, 'wb') as f:
                    f.write(b'data')
                with open(f'{p}.meta.json', 'w', encoding='utf-8') as f:
                    f.write('{}')

            removed = download_common.cleanup_stale_files(
                tmpdir, pattern, {2024, 2025})
            self.assertEqual(removed, [os.path.join(tmpdir, '2022.csv.gz')])
            self.assertFalse(os.path.exists(os.path.join(tmpdir,
                                                         '2022.csv.gz')))
            self.assertFalse(
                os.path.exists(os.path.join(tmpdir, '2022.csv.gz.meta.json')))
            self.assertTrue(os.path.exists(os.path.join(tmpdir, '2024.csv.gz')))

        with self.assertRaises(ValueError):
            download_common.resolve_year_range(1700, 2024, min_year=1763)
        with self.assertRaises(ValueError):
            download_common.resolve_year_range(2025, 2024)

    def test_discover_ncei_year_archives_pagination_and_latest_build(self):
        page1 = b"""<?xml version="1.0" encoding="UTF-8"?>
        <ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
          <IsTruncated>true</IsTruncated>
          <NextContinuationToken>tok2</NextContinuationToken>
          <Contents><Key>v2/archive/ssod_v2.0.0_d2025_c20260110.tar.gz</Key></Contents>
          <Contents><Key>v2/archive/ssod_v2.0.0_d2026_c20261201.tar.gz</Key></Contents>
          <Contents><Key>v2/archive/README.txt</Key></Contents>
        </ListBucketResult>"""
        page2 = b"""<?xml version="1.0" encoding="UTF-8"?>
        <ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
          <IsTruncated>false</IsTruncated>
          <Contents><Key>v2/archive/ssod_v2.0.0_d2025_c20261127.tar.gz</Key></Contents>
          <Contents><Key>v2/archive/ssod_v2.0.0_d2026_c20261229.tar.gz</Key></Contents>
        </ListBucketResult>"""
        session = mock.create_autospec(requests.Session, instance=True)
        session.get.side_effect = [
            _make_response(200, content=page1),
            _make_response(200, content=page2),
        ]
        pattern = re.compile(r'ssod_v\d+\.\d+\.\d+_d(\d{4})_c(\d{8})\.tar\.gz$')
        result = download_common.discover_ncei_year_archives(
            session,
            'https://www.ncei.noaa.gov/oa/synoptic-summary-of-the-day',
            'v2/archive/',
            pattern,
        )
        self.assertEqual(
            result,
            {
                2025: 'v2/archive/ssod_v2.0.0_d2025_c20261127.tar.gz',
                2026: 'v2/archive/ssod_v2.0.0_d2026_c20261229.tar.gz',
            },
        )
        self.assertEqual(session.get.call_count, 2)


if __name__ == '__main__':
    unittest.main()
