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
"""Unit tests for download_script.py."""

import io
import os
import tempfile
import unittest
from unittest import mock
import zipfile

from statvar_imports.statistics_new_zealand.new_zealand_census import config
from statvar_imports.statistics_new_zealand.new_zealand_census import download_script


def _make_response(
    status_code: int = 200,
    text: str = "",
    content: bytes | None = None,
    content_type: str = "text/html; charset=utf-8",
) -> mock.MagicMock:
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.content = content if content is not None else text.encode("utf-8")
    resp.headers = {"Content-Type": content_type}
    return resp


def _make_zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buf.getvalue()


class DownloadScriptTest(unittest.TestCase):

    def test_discover_national_xlsx_url_picks_latest_year(self):
        html_body = (
            '{"DocumentLink":"\\/assets\\/Topics\\/Population\\/'
            'Summary-figures-for-the-NZ-population-1991-2023.xlsx"}'
            '{"DocumentLink":"\\/assets\\/Topics\\/Population\\/'
            'Summary-figures-for-the-NZ-population-1991-2025-update.xlsx"}')
        session = mock.MagicMock()
        session.get.return_value = _make_response(200, text=html_body)

        url = download_script.discover_national_xlsx_url(session)
        self.assertEqual(
            url,
            "https://www.stats.govt.nz/assets/Topics/Population/"
            "Summary-figures-for-the-NZ-population-1991-2025-update.xlsx",
        )

    def test_discover_national_xlsx_url_prefers_revised_same_year(self):
        html_body = (
            '{"DocumentLink":"\\/assets\\/Topics\\/Population\\/'
            'Summary-figures-for-the-NZ-population-1991-2025-update.xlsx"}'
            '{"DocumentLink":"\\/assets\\/Topics\\/Population\\/'
            'Summary-figures-for-the-NZ-population-1991-2025.xlsx"}')
        session = mock.MagicMock()
        session.get.return_value = _make_response(200, text=html_body)

        url = download_script.discover_national_xlsx_url(session)
        self.assertTrue(
            url.endswith(
                "Summary-figures-for-the-NZ-population-1991-2025-update.xlsx"))

    def test_discover_subnational_prefers_corrected_same_year(self):
        html_body = (
            '{"DocumentLink":"\\/assets\\/Uploads\\/'
            'Subnational-population-estimates\\/'
            'Subnational-population-estimates-At-30-June-2026\\/Download-data\\/'
            'subnational-population-estimates-at-30-june-2026-provisional-'
            'corrected-27-november-2026.xlsx"}'
            '{"DocumentLink":"\\/assets\\/Uploads\\/'
            'Subnational-population-estimates\\/'
            'Subnational-population-estimates-At-30-June-2026\\/Download-data\\/'
            'subnational-population-estimates-at-30-june-2026-provisional.xlsx"}'
        )
        session = mock.MagicMock()
        session.get.return_value = _make_response(200, text=html_body)

        url = download_script.discover_subnational_xlsx_url(session, 2026)
        self.assertTrue(url.endswith("-corrected-27-november-2026.xlsx"))

    def test_config_import_is_package_scoped(self):
        self.assertIs(download_script.config, config)

    def test_discover_national_xlsx_url_raises_on_soft_404(self):
        session = mock.MagicMock()
        session.get.return_value = _make_response(
            200, text="<html><head><title>Page not found</title></head></html>")
        with self.assertRaisesRegex(RuntimeError, "Soft 404"):
            download_script.discover_national_xlsx_url(session)

    def test_discover_subnational_falls_back_to_provisional_slug(self):
        provisional_html = (
            '{"DocumentLink":"\\/assets\\/Uploads\\/'
            'Subnational-population-estimates\\/'
            'Subnational-population-estimates-At-30-June-2022-provisional\\/'
            'Download-data\\/'
            'Subnational-population-estimates-At-30-June-2022-provisional.xlsx"}'
        )
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(404, text="Not Found"),
            _make_response(200, text=provisional_html),
        ]

        url = download_script.discover_subnational_xlsx_url(session, 2022)
        self.assertTrue(url.endswith("At-30-June-2022-provisional.xlsx"))
        self.assertEqual(session.get.call_count, 2)

    def test_discover_subnational_returns_none_when_year_missing(self):
        session = mock.MagicMock()
        session.get.return_value = _make_response(404, text="Not Found")
        self.assertIsNone(
            download_script.discover_subnational_xlsx_url(session, 2024))

    def test_download_all_success_and_stale_cleanup(self):
        nat_xlsx_bytes = _make_zip_bytes({"xl/workbook.xml": b"<wb/>"})
        sub_2026_bytes = _make_zip_bytes({"xl/workbook.xml": b"<wb/>"})
        legacy_zip_bytes = _make_zip_bytes({
            config.SUBNATIONAL_LEGACY_CSV_FILENAME: (
                b"name,erp18,erp21,chg2021num\nAuckland,1654800,1715600,-1280\n"
            ),
            "snpe-at30june21-components-change.csv": b"ignored\n",
        })

        nat_html = (
            '{"DocumentLink":"\\/assets\\/Topics\\/Population\\/'
            'Summary-figures-for-the-NZ-population-1991-2025-update.xlsx"}')
        sub_2026_html = (
            '{"DocumentLink":"\\/assets\\/Uploads\\/'
            'Subnational-population-estimates\\/'
            'Subnational-population-estimates-At-30-June-2026\\/Download-data\\/'
            'subnational-population-estimates-at-30-june-2026.xlsx"}')

        url_map = {
            config.NATIONAL_TOPIC_URL:
                _make_response(200, text=nat_html),
            ("https://www.stats.govt.nz/assets/Topics/Population/"
             "Summary-figures-for-the-NZ-population-1991-2025-update.xlsx"):
                _make_response(
                    200,
                    content=nat_xlsx_bytes,
                    content_type=(
                        "application/vnd.openxmlformats-officedocument."
                        "spreadsheetml.sheet"),
                ),
            config.SUBNATIONAL_LEGACY_2021_ZIP_URL:
                _make_response(
                    200,
                    content=legacy_zip_bytes,
                    content_type="application/zip",
                ),
            ("https://www.stats.govt.nz/information-releases/"
             "subnational-population-estimates-at-30-june-2026/"):
                _make_response(200, text=sub_2026_html),
            ("https://www.stats.govt.nz/assets/Uploads/"
             "Subnational-population-estimates/"
             "Subnational-population-estimates-At-30-June-2026/"
             "Download-data/"
             "subnational-population-estimates-at-30-june-2026.xlsx"):
                _make_response(
                    200,
                    content=sub_2026_bytes,
                    content_type=(
                        "application/vnd.openxmlformats-officedocument."
                        "spreadsheetml.sheet"),
                ),
        }

        def fake_get(url, timeout=None):
            del timeout
            return url_map.get(url, _make_response(404, text="Not Found"))

        session = mock.MagicMock()
        session.get.side_effect = fake_get

        with tempfile.TemporaryDirectory() as tmpdir:
            stale_file = os.path.join(tmpdir, "national_old_2023.xlsx")
            with open(stale_file, "wb") as handle:
                handle.write(b"stale")

            result = download_script.download_all(output_dir=tmpdir,
                                                  end_year=2026,
                                                  session=session)

            self.assertEqual(len(result["national"]), 1)
            self.assertFalse(os.path.exists(stale_file))
            self.assertTrue(
                os.path.isfile(
                    os.path.join(tmpdir,
                                 config.SUBNATIONAL_LEGACY_CSV_FILENAME)))
            self.assertTrue(
                os.path.isfile(
                    os.path.join(
                        tmpdir,
                        "subnational_2026_"
                        "subnational-population-estimates-at-30-june-2026.xlsx",
                    )))

    def test_download_binary_rejects_html_soft_404(self):
        session = mock.MagicMock()
        session.get.return_value = _make_response(
            200,
            text="<html>Not really an excel file</html>",
            content_type="text/html",
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "out.xlsx")
            with self.assertRaisesRegex(RuntimeError, "Invalid ZIP/XLSX"):
                download_script._download_binary_file(
                    session, "https://www.stats.govt.nz/fake.xlsx", target)
            self.assertFalse(os.path.exists(target))

    def test_download_all_fails_when_no_modern_subnational_found(self):
        nat_xlsx_bytes = _make_zip_bytes({"xl/workbook.xml": b"<wb/>"})
        legacy_zip_bytes = _make_zip_bytes({
            config.SUBNATIONAL_LEGACY_CSV_FILENAME: (
                b"name,erp18,erp21,chg2021num\nAuckland,1654800,1715600,-1280\n"
            ),
        })
        nat_html = (
            '{"DocumentLink":"\\/assets\\/Topics\\/Population\\/'
            'Summary-figures-for-the-NZ-population-1991-2025-update.xlsx"}')

        def fake_get(url, timeout=None):
            del timeout
            if url == config.NATIONAL_TOPIC_URL:
                return _make_response(200, text=nat_html)
            if url.endswith(".xlsx"):
                return _make_response(
                    200,
                    content=nat_xlsx_bytes,
                    content_type="application/octet-stream",
                )
            if url == config.SUBNATIONAL_LEGACY_2021_ZIP_URL:
                return _make_response(
                    200,
                    content=legacy_zip_bytes,
                    content_type="application/zip",
                )
            return _make_response(404, text="Not Found")

        session = mock.MagicMock()
        session.get.side_effect = fake_get

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(
                    RuntimeError, "Failed to discover any subnational XLSX"):
                download_script.download_all(output_dir=tmpdir,
                                             end_year=2023,
                                             session=session)


if __name__ == "__main__":
    unittest.main()
