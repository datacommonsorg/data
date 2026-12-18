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
"""Hermetic unit tests for download."""

import os
import tempfile
import unittest
from unittest import mock

import requests

from scripts.india_niti.india_poverty import download


class DownloadIndiaPovertyTest(unittest.TestCase):

    def test_download_pdf_rejects_non_pdf_payload(self):
        fake_resp = mock.MagicMock()
        fake_resp.status_code = 200
        fake_resp.headers = {"Content-Type": "text/html"}
        fake_resp.content = b"<html>404 Not Found</html>"
        fake_session = mock.MagicMock()
        fake_session.get.return_value = fake_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, "out.pdf")
            with self.assertRaisesRegex(ValueError, "%PDF magic bytes"):
                download.download_pdf(download.MPI_2023_PDF_URL,
                                      dest,
                                      session=fake_session)
            self.assertFalse(os.path.exists(dest))
            fake_session.close.assert_not_called()

    def test_download_pdf_closes_owned_session(self):
        fake_resp = mock.MagicMock()
        fake_resp.status_code = 200
        fake_resp.headers = {"Content-Type": "application/pdf"}
        fake_resp.content = b"%PDF-1.7\n"
        fake_session = mock.MagicMock()
        fake_session.get.return_value = fake_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, "out.pdf")
            with mock.patch.object(download,
                                   "_create_http_session",
                                   return_value=fake_session):
                download.download_pdf(download.MPI_2023_PDF_URL, dest)
            self.assertTrue(os.path.exists(dest))
            fake_session.close.assert_called_once()

    def test_download_pdf_propagates_http_error(self):
        fake_resp = mock.MagicMock()
        fake_resp.status_code = 503
        fake_resp.headers = {"Content-Type": "text/html"}
        fake_resp.content = b""
        fake_resp.raise_for_status.side_effect = requests.HTTPError(
            "503 Server Error")
        fake_session = mock.MagicMock()
        fake_session.get.return_value = fake_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, "out.pdf")
            with mock.patch.object(download,
                                   "_create_http_session",
                                   return_value=fake_session):
                with self.assertRaisesRegex(requests.HTTPError,
                                            "503 Server Error"):
                    download.download_pdf(download.MPI_2023_PDF_URL, dest)
            self.assertFalse(os.path.exists(dest))
            fake_session.close.assert_called_once()

    def test_main_passes_output_path_to_download_pdf(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_out = os.path.join(tmpdir, "custom.pdf")
            with mock.patch.object(download,
                                   "download_pdf",
                                   return_value=custom_out) as mock_dl:
                download.main(["--output_path", custom_out])
            mock_dl.assert_called_once_with(download.MPI_2023_PDF_URL,
                                            custom_out)


if __name__ == "__main__":
    unittest.main()
