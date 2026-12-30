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
"""Unit tests for scripts/noaa/weather/lcdv2/download.py."""

import io
import os
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

import requests

_REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..',
                 '..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from scripts.noaa.weather.lcdv2 import download


def _make_response(status_code: int, content: bytes = b'') -> mock.MagicMock:
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.content = content
    resp.headers = {'Content-Length': str(len(content))}
    resp.iter_content.return_value = [content] if content else []
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def _tar_gz_bytes(filename: str, content: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tf:
        info = tarfile.TarInfo(name=filename)
        info.size = len(content)
        tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


class Lcdv2DownloadTest(unittest.TestCase):

    def test_downloads_station_list_and_latest_archive(self):
        listing_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
          <IsTruncated>false</IsTruncated>
          <Contents><Key>v2/archive/lcd_v2.0.0_d2026_c20261201.tar.gz</Key></Contents>
          <Contents><Key>v2/archive/lcd_v2.0.0_d2026_c20261223.tar.gz</Key></Contents>
        </ListBucketResult>"""
        tar_bytes = _tar_gz_bytes('LCD_USW00094846_2026.csv',
                                  b'STATION,DATE\nUSW00094846,2026-01-01\n')
        session = mock.create_autospec(requests.Session, instance=True)
        session.get.side_effect = [
            _make_response(
                200, content=b'USW00094846  41.9950  -87.9336  201.8 OHARE\n'),
            _make_response(200, content=listing_xml),
            _make_response(200, content=tar_bytes),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            summary = download.download_lcdv2(
                output_dir=tmpdir,
                start_year=2026,
                end_year=2026,
                session=session,
            )
            self.assertEqual(len(summary['files']), 2)
            self.assertTrue(summary['files'][1]['url'].endswith(
                'lcd_v2.0.0_d2026_c20261223.tar.gz'))
            self.assertTrue(
                os.path.exists(os.path.join(tmpdir, 'lcdv2-station-list.txt')))
            self.assertTrue(
                os.path.exists(os.path.join(tmpdir, 'lcd_2026.tar.gz')))


if __name__ == '__main__':
    unittest.main()
