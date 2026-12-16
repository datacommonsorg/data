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

import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

_MODULE_DIR = os.path.dirname(__file__)
sys.path.insert(0, _MODULE_DIR)

try:
    from . import download_files as df
except ImportError:
    import download_files as df


def _mock_response(chunks=None,
                   text="",
                   content=None,
                   status_error=None,
                   status_code=200):
    resp = mock.MagicMock()
    resp.__enter__ = lambda s: s
    resp.__exit__ = lambda s, *args: False
    resp.status_code = status_code
    if status_error is not None:
        resp.raise_for_status.side_effect = status_error
    if chunks is not None:
        resp.iter_content.return_value = chunks
    if content is not None:
        resp.content = content
    resp.text = text
    return resp


class TestDownloadFiles(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_input_path = df._INPUT_FILE_PATH
        self.orig_page_size = df._CENSUS_TRACT_PAGE_SIZE
        df._INPUT_FILE_PATH = self.tmpdir.name

    def tearDown(self):
        df._INPUT_FILE_PATH = self.orig_input_path
        df._CENSUS_TRACT_PAGE_SIZE = self.orig_page_size
        self.tmpdir.cleanup()

    def test_stream_url_to_file_writes_chunks_and_checks_status(self):
        dest = os.path.join(self.tmpdir.name, "streamed.csv")
        resp = _mock_response(chunks=[b"a,b\n", b"", b"1,2\n"])
        with mock.patch.object(df.requests, "get", return_value=resp) as get_fn:
            df._stream_url_to_file("https://example.org/data.csv", dest)

        get_fn.assert_called_once_with("https://example.org/data.csv",
                                       stream=True,
                                       timeout=(30, 300))
        resp.raise_for_status.assert_called_once()
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"a,b\n1,2\n")

    def test_stream_url_to_file_raises_on_http_error(self):
        dest = os.path.join(self.tmpdir.name, "err.csv")
        err_body = b'{"message": "Service Unavailable"}'
        resp = _mock_response(
            chunks=[err_body],
            status_code=503,
            status_error=requests.exceptions.HTTPError("503 Server Error"))
        with mock.patch.object(df.requests, "get", return_value=resp):
            with self.assertRaises(requests.exceptions.HTTPError):
                df._stream_url_to_file("https://example.org/err.csv", dest)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), err_body)

    def test_stream_url_to_file_http_error_not_masked_by_stream_read_error(
            self):
        dest = os.path.join(self.tmpdir.name, "err_partial.csv")

        def broken_chunks(chunk_size=None):
            del chunk_size
            yield b"partial error "
            raise requests.exceptions.ChunkedEncodingError("stream cut")

        resp = _mock_response(
            status_code=503,
            status_error=requests.exceptions.HTTPError("503 Server Error"))
        resp.iter_content.side_effect = broken_chunks
        with mock.patch.object(df.requests, "get", return_value=resp):
            with self.assertRaises(requests.exceptions.HTTPError):
                df._stream_url_to_file("https://example.org/err.csv", dest)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"partial error ")

    def test_download_paginated_multi_page_and_boundary_newline(self):
        df._CENSUS_TRACT_PAGE_SIZE = 2
        seen_urls = []
        pages = [
            b"col1,col2\n1,a\n2,b",  # No trailing newline on page 0
            b"col1,col2\n3,c\n4,d\n",
            b"col1,col2\n5,e\n",
        ]

        def fake_get(url, stream=True, timeout=None):
            seen_urls.append(url)
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "5"}]')
            idx = len(seen_urls) - 2
            return _mock_response(chunks=[pages[idx]])

        cfg = [{
            "import_name":
                "CDC_OzoneCensusTract",
            "files": [{
                "url": "https://example.org/ozone.csv",
                "input_file_name": "ozone.csv"
            }]
        }]

        with mock.patch.object(df.requests, "get", side_effect=fake_get):
            df.download_files("CDC_OzoneCensusTract", cfg)

        self.assertEqual(seen_urls, [
            "https://example.org/ozone" + df.record_count_query,
            "https://example.org/ozone.csv?$limit=2&$offset=0&$order=:id",
            "https://example.org/ozone.csv?$limit=2&$offset=2&$order=:id",
            "https://example.org/ozone.csv?$limit=1&$offset=4&$order=:id",
        ])
        out_path = os.path.join(self.tmpdir.name, "ozone.csv")
        with open(out_path, "rb") as f:
            self.assertEqual(f.read(), b"col1,col2\n1,a\n2,b\n3,c\n4,d\n5,e\n")

    def test_download_paginated_retries_transient_error_and_incomplete_page(
            self):
        df._CENSUS_TRACT_PAGE_SIZE = 2
        attempt = {"count": 0}

        def fake_get(url, stream=True, timeout=None):
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "2"}]')
            attempt["count"] += 1
            if attempt["count"] == 1:
                raise requests.exceptions.ChunkedEncodingError("dropped")
            if attempt["count"] == 2:
                return _mock_response(chunks=[b"col1,col2\n1,a\n"])
            return _mock_response(chunks=[b"col1,col2\n1,a\n2,b\n"])

        cfg = [{
            "import_name":
                "CDC_PM25CensusTract",
            "files": [{
                "url": "https://example.org/pm25.csv",
                "input_file_name": "pm25.csv"
            }]
        }]

        with mock.patch.object(df.requests, "get", side_effect=fake_get), \
             mock.patch("retry.api.time.sleep"):
            df.download_files("CDC_PM25CensusTract", cfg)

        self.assertEqual(attempt["count"], 3)
        with open(os.path.join(self.tmpdir.name, "pm25.csv"), "rb") as f:
            self.assertEqual(f.read(), b"col1,col2\n1,a\n2,b\n")
        self.assertFalse(
            os.path.exists(
                os.path.join(self.tmpdir.name,
                             "pm25.csv.offset_0.attempt_1.error")))
        with open(
                os.path.join(self.tmpdir.name,
                             "pm25.csv.offset_0.attempt_2.error"), "rb") as f:
            self.assertEqual(f.read(), b"col1,col2\n1,a\n")
        with open(os.path.join(self.tmpdir.name, "pm25_record_count.json"),
                  "rb") as f:
            self.assertEqual(f.read(), b'[{"COLUMN_ALIAS_GUARD__count": "2"}]')

    def test_download_paginated_header_mismatch_fails_and_cleans_temp_files(
            self):
        df._CENSUS_TRACT_PAGE_SIZE = 2
        page_calls = {"n": 0}

        def fake_get(url, stream=True, timeout=None):
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "3"}]')
            page_calls["n"] += 1
            if page_calls["n"] == 1:
                return _mock_response(chunks=[b"col1,col2\n1,a\n2,b\n"])
            return _mock_response(chunks=[b"other1,other2\n3,c\n"])

        cfg = [{
            "import_name":
                "CDC_OzoneCensusTract",
            "files": [{
                "url": "https://example.org/ozone.csv",
                "input_file_name": "ozone.csv"
            }]
        }]

        with mock.patch.object(df.requests, "get", side_effect=fake_get), \
             mock.patch("retry.api.time.sleep"), \
             mock.patch.object(df.logging, "fatal", side_effect=RuntimeError("fatal")):
            with self.assertRaises(RuntimeError):
                df.download_files("CDC_OzoneCensusTract", cfg)

        self.assertEqual(page_calls["n"],
                         6)  # 1 for page0 + 5 retries for page1
        self.assertFalse(
            os.path.exists(os.path.join(self.tmpdir.name, "ozone.csv")))
        self.assertFalse(
            os.path.exists(os.path.join(self.tmpdir.name, "ozone.csv.tmp")))
        self.assertFalse(
            os.path.exists(os.path.join(self.tmpdir.name,
                                        "ozone.csv.tmp.page")))
        with open(os.path.join(self.tmpdir.name, "ozone.csv.partial"),
                  "rb") as f:
            self.assertEqual(f.read(), b"col1,col2\n1,a\n2,b\n")
        for attempt_num in range(1, 6):
            err_path = os.path.join(
                self.tmpdir.name,
                f"ozone.csv.offset_2.attempt_{attempt_num}.error")
            with open(err_path, "rb") as f:
                self.assertEqual(f.read(), b"other1,other2\n3,c\n")

    def test_download_paginated_non_transient_error_fails_fast(self):
        df._CENSUS_TRACT_PAGE_SIZE = 2
        page_calls = {"n": 0}

        def fake_get(url, stream=True, timeout=None):
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "2"}]')
            page_calls["n"] += 1
            raise KeyError("unexpected key error")

        cfg = [{
            "import_name":
                "CDC_PM25CensusTract",
            "files": [{
                "url": "https://example.org/pm25.csv",
                "input_file_name": "pm25.csv"
            }]
        }]

        with mock.patch.object(df.requests, "get", side_effect=fake_get), \
             mock.patch("retry.api.time.sleep"), \
             mock.patch.object(df.logging, "fatal", side_effect=RuntimeError("fatal")):
            with self.assertRaises(RuntimeError):
                df.download_files("CDC_PM25CensusTract", cfg)

        self.assertEqual(page_calls["n"], 1)

    def test_county_import_routes_to_single_stream_download(self):
        seen_urls = []

        def fake_get(url, stream=True, timeout=None):
            seen_urls.append(url)
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "2"}]')
            return _mock_response(chunks=[b"col1,col2\n1,a\n2,b\n"])

        cfg = [{
            "import_name":
                "CDC_PM25County",
            "files": [{
                "url": "https://example.org/county.csv",
                "input_file_name": "county.csv"
            }]
        }]

        with mock.patch.object(df.requests, "get", side_effect=fake_get):
            df.download_files("CDC_PM25County", cfg)

        self.assertEqual(seen_urls, [
            "https://example.org/county" + df.record_count_query,
            "https://example.org/county.csv?$limit=2&$offset=0",
        ])
        with open(os.path.join(self.tmpdir.name, "county.csv"), "rb") as f:
            self.assertEqual(f.read(), b"col1,col2\n1,a\n2,b\n")

    def test_cdcpm25_discovers_newest_socrata_dataset_and_paginates(self):
        df._CENSUS_TRACT_PAGE_SIZE = 2
        seen_urls = []
        catalog_json = ('{"results": ['
                        '{"resource": {"id": "old1-arch", '
                        '"name": "Daily County-Level PM2.5 2001-2025 ARCHIVED",'
                        ' "updatedAt": "2027-01-01T00:00:00Z", '
                        '"columns_field_name": ["year", "date", "statefips", '
                        '"countyfips", "pm25_mean_pred"]}},'
                        '{"resource": {"id": "ct99-tract", '
                        '"name": "Daily County Census Tract PM2.5 2001-2026", '
                        '"updatedAt": "2027-01-01T00:00:00Z", '
                        '"columns_field_name": ["year", "date", "statefips", '
                        '"countyfips", "ctfips", "pm25_mean_pred"]}},'
                        '{"resource": {"id": "53mz-4zqd", '
                        '"name": "Daily County-Level PM2.5 Concentrations '
                        '2001-2022", "updatedAt": "2026-09-22T23:03:29Z", '
                        '"columns_field_name": ["year", "date", "statefips", '
                        '"countyfips", "pm25_mean_pred"]}},'
                        '{"resource": {"id": "new9-2024", '
                        '"name": "Daily County-Level PM2.5 Concentrations '
                        '2001-2024", "updatedAt": "2027-03-15T10:00:00Z", '
                        '"columns_field_name": ["year", "date", "statefips", '
                        '"countyfips", "pm25_mean_pred", "pm25_max_pred"]}}'
                        ']}')
        csv_pages = [
            b"year,date,statefips,countyfips,pm25_mean_pred\n"
            b"2023,01JAN2023,1,1,9.1\n2023,02JAN2023,1,1,9.2\n",
            b"year,date,statefips,countyfips,pm25_mean_pred\n"
            b"2024,01JAN2024,1,1,8.5\n",
        ]

        def fake_get(url, stream=True, timeout=None):
            seen_urls.append(url)
            if "api.us.socrata.com/api/catalog/v1" in url:
                resp = _mock_response(text=catalog_json)
                resp.status_code = 200
                return resp
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "3"}]')
            page_idx = len(seen_urls) - 3
            return _mock_response(chunks=[csv_pages[page_idx]])

        cfg = [{
            "import_name":
                "CDCPM25",
            "socrata_discovery_query":
                "Daily County-Level PM2.5 Concentrations",
            "files": [{
                "url": "https://data.cdc.gov/resource/53mz-4zqd.csv",
                "input_file_name": "CDCPM25_input_0.csv"
            }]
        }]

        with mock.patch.object(df.requests, "get", side_effect=fake_get):
            df.download_files("CDCPM25", cfg)

        self.assertIn("api.us.socrata.com/api/catalog/v1", seen_urls[0])
        self.assertEqual(seen_urls[1:], [
            "https://data.cdc.gov/resource/new9-2024" + df.record_count_query,
            "https://data.cdc.gov/resource/new9-2024.csv"
            "?$limit=2&$offset=0&$order=:id",
            "https://data.cdc.gov/resource/new9-2024.csv"
            "?$limit=1&$offset=2&$order=:id",
        ])
        catalog_saved = os.path.join(self.tmpdir.name,
                                     "socrata_catalog_pm25_county.json")
        self.assertTrue(os.path.exists(catalog_saved))
        with open(catalog_saved, encoding="utf-8") as cf:
            self.assertEqual(cf.read(), catalog_json)
        count_saved = os.path.join(self.tmpdir.name,
                                   "CDCPM25_input_0_record_count.json")
        with open(count_saved, "rb") as cf:
            self.assertEqual(cf.read(), b'[{"COLUMN_ALIAS_GUARD__count": "3"}]')
        out_csv = os.path.join(self.tmpdir.name, "CDCPM25_input_0.csv")
        with open(out_csv, "rb") as f:
            self.assertEqual(
                f.read(),
                b"year,date,statefips,countyfips,pm25_mean_pred\n"
                b"2023,01JAN2023,1,1,9.1\n2023,02JAN2023,1,1,9.2\n"
                b"2024,01JAN2024,1,1,8.5\n",
            )

    def test_cdcpm25_falls_back_to_config_url_when_catalog_fails(self):
        df._CENSUS_TRACT_PAGE_SIZE = 5
        seen_urls = []

        catalog_attempts = {"n": 0}

        def fake_get(url, stream=True, timeout=None):
            seen_urls.append(url)
            if "api.us.socrata.com/api/catalog/v1" in url:
                catalog_attempts["n"] += 1
                return _mock_response(
                    text=f'{{"error": "unavailable {catalog_attempts["n"]}"}}',
                    status_code=503)
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "1"}]')
            return _mock_response(chunks=[
                b"year,date,statefips,countyfips,pm25_mean_pred\n"
                b"2022,31DEC2022,6,37,11.2\n"
            ])

        cfg = [{
            "import_name":
                "CDCPM25",
            "socrata_discovery_query":
                "Daily County-Level PM2.5 Concentrations",
            "files": [{
                "url": "https://data.cdc.gov/resource/53mz-4zqd.csv",
                "input_file_name": "CDCPM25_input_0.csv"
            }]
        }]

        with mock.patch.object(df.requests, "get", side_effect=fake_get), \
             mock.patch("retry.api.time.sleep"):
            df.download_files("CDCPM25", cfg)

        # 3 retries on 503 catalog, then fallback to 53mz-4zqd
        self.assertEqual(len(seen_urls), 5)
        self.assertEqual(
            seen_urls[3],
            "https://data.cdc.gov/resource/53mz-4zqd" + df.record_count_query)
        self.assertFalse(
            os.path.exists(
                os.path.join(self.tmpdir.name,
                             "socrata_catalog_pm25_county.json.tmp")))
        self.assertFalse(
            os.path.exists(
                os.path.join(self.tmpdir.name,
                             "socrata_catalog_pm25_county.json")))
        for attempt_num in (1, 2, 3):
            err_path = os.path.join(
                self.tmpdir.name,
                f"socrata_catalog_pm25_county.json.attempt_{attempt_num}.error")
            with open(err_path, encoding="utf-8") as ef:
                self.assertEqual(ef.read(),
                                 f'{{"error": "unavailable {attempt_num}"}}')
        # All archived artifacts must be flat files so `input_files/*` uploads
        # cleanly via GCSFileUploader without hitting subdirectories.
        for entry in os.listdir(self.tmpdir.name):
            self.assertTrue(
                os.path.isfile(os.path.join(self.tmpdir.name, entry)), entry)

    def test_download_paginated_soft_404_html_fails_fast(self):
        df._CENSUS_TRACT_PAGE_SIZE = 2
        page_calls = {"n": 0}

        def fake_get(url, stream=True, timeout=None):
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "2"}]')
            page_calls["n"] += 1
            return _mock_response(chunks=[
                b"<!DOCTYPE html><html><body>Not Found</body></html>\n"
            ])

        cfg = [{
            "import_name":
                "CDCPM25",
            "files": [{
                "url": "https://data.cdc.gov/resource/53mz-4zqd.csv",
                "input_file_name": "CDCPM25_input_0.csv"
            }]
        }]

        with mock.patch.object(df.requests, "get", side_effect=fake_get), \
             mock.patch("retry.api.time.sleep"), \
             mock.patch.object(df.logging, "fatal", side_effect=RuntimeError("fatal")):
            with self.assertRaises(RuntimeError):
                df.download_files("CDCPM25", cfg)

        self.assertEqual(page_calls["n"], 1)
        for suffix in ("", ".tmp", ".tmp.page", ".partial"):
            self.assertFalse(
                os.path.exists(
                    os.path.join(self.tmpdir.name,
                                 f"CDCPM25_input_0.csv{suffix}")))
        err_path = os.path.join(self.tmpdir.name,
                                "CDCPM25_input_0.csv.offset_0.attempt_1.error")
        with open(err_path, "rb") as ef:
            self.assertEqual(
                ef.read(),
                b"<!DOCTYPE html><html><body>Not Found</body></html>\n")

    def test_stream_url_to_file_logs_method_status_and_outcome(self):
        dest = os.path.join(self.tmpdir.name, "logged.csv")
        url = "https://example.org/data.csv?$limit=10&$offset=0"
        resp = _mock_response(chunks=[b"a,b\n1,2\n"], status_code=200)
        with mock.patch.object(df.requests, "get", return_value=resp), \
             mock.patch.object(df.logging, "info") as info_fn:
            df._stream_url_to_file(url, dest)

        info_msgs = [
            call.args[0] % call.args[1:] for call in info_fn.call_args_list
        ]
        self.assertTrue(
            any("method=GET" in m and url in m and "status_code=200" in m and
                "succeeded" in m for m in info_msgs), info_msgs)

        err_dest = os.path.join(self.tmpdir.name, "err_logged.csv")
        err_resp = _mock_response(
            status_code=503,
            status_error=requests.exceptions.HTTPError("503 Server Error"))
        with mock.patch.object(df.requests, "get", return_value=err_resp), \
             mock.patch.object(df.logging, "error") as err_fn:
            with self.assertRaises(requests.exceptions.HTTPError):
                df._stream_url_to_file(url, err_dest)

        err_msgs = [
            call.args[0] % call.args[1:] for call in err_fn.call_args_list
        ]
        self.assertTrue(
            any("method=GET" in m and url in m and "status_code=503" in m and
                "failed" in m for m in err_msgs), err_msgs)

    def test_record_count_logs_method_status_and_outcome(self):
        cfg = [{
            "import_name":
                "CDC_PM25County",
            "files": [{
                "url": "https://example.org/county.csv",
                "input_file_name": "county.csv"
            }]
        }]
        count_url = "https://example.org/county" + df.record_count_query

        def fake_get(url, stream=True, timeout=None):
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "2"}]',
                    status_code=200)
            return _mock_response(chunks=[b"col1,col2\n1,a\n2,b\n"],
                                  status_code=200)

        with mock.patch.object(df.requests, "get", side_effect=fake_get), \
             mock.patch.object(df.logging, "info") as info_fn:
            df.download_files("CDC_PM25County", cfg)

        info_msgs = [(call.args[0] %
                      call.args[1:] if len(call.args) > 1 else call.args[0])
                     for call in info_fn.call_args_list]
        self.assertTrue(
            any("method=GET" in m and count_url in m and
                "status_code=200" in m and "succeeded" in m
                for m in info_msgs), info_msgs)

        err_resp = _mock_response(
            text='{"message": "rate limited"}',
            status_code=429,
            status_error=requests.exceptions.HTTPError("429 Too Many Requests"))
        with mock.patch.object(df.requests, "get", return_value=err_resp), \
             mock.patch("retry.api.time.sleep"), \
             mock.patch.object(df.logging, "error") as err_fn, \
             mock.patch.object(df.logging, "fatal", side_effect=RuntimeError("fatal")):
            with self.assertRaises(RuntimeError):
                df.download_files("CDC_PM25County", cfg)

        err_msgs = [(call.args[0] %
                     call.args[1:] if len(call.args) > 1 else call.args[0])
                    for call in err_fn.call_args_list]
        self.assertTrue(
            any("method=GET" in m and count_url in m and
                "status_code=429" in m and "failed" in m
                for m in err_msgs), err_msgs)
        for attempt_num in (1, 2, 3):
            err_path = os.path.join(
                self.tmpdir.name,
                f"county_record_count.json.attempt_{attempt_num}.error")
            with open(err_path, encoding="utf-8") as ef:
                self.assertEqual(ef.read(), '{"message": "rate limited"}')

    def test_discover_latest_county_pm25_url_bare_path_and_null_id(self):
        catalog_json = (
            '{"results": ['
            '{"resource": {"id": null, '
            '"name": "Daily County-Level PM2.5 Concentrations 2001-2029", '
            '"updatedAt": "2029-01-01T00:00:00Z", '
            '"columns_field_name": ["year", "date", "statefips", '
            '"countyfips", "pm25_mean_pred"]}},'
            '{"resource": {"id": "53mz-4zqd", '
            '"name": "Daily County-Level PM2.5 Concentrations 2001-2022", '
            '"updatedAt": "2026-09-22T23:03:29Z", '
            '"columns_field_name": ["year", "date", "statefips", '
            '"countyfips", "pm25_mean_pred"]}}'
            ']}')
        resp = _mock_response(text=catalog_json, status_code=200)
        orig_cwd = os.getcwd()
        try:
            os.chdir(self.tmpdir.name)
            with mock.patch.object(df.requests, "get", return_value=resp):
                discovered = df.discover_latest_county_pm25_url(
                    "Daily County-Level PM2.5 Concentrations",
                    "https://data.cdc.gov/resource/fallback.csv",
                    raw_catalog_output_path="bare_catalog.json",
                )
        finally:
            os.chdir(orig_cwd)

        self.assertEqual(discovered,
                         "https://data.cdc.gov/resource/53mz-4zqd.csv")
        bare_saved = os.path.join(self.tmpdir.name, "bare_catalog.json")
        self.assertTrue(os.path.exists(bare_saved))
        with open(bare_saved, encoding="utf-8") as cf:
            self.assertEqual(cf.read(), catalog_json)

    def test_discover_latest_county_pm25_url_only_null_id_falls_back(self):
        catalog_json = (
            '{"results": ['
            '{"resource": {"id": null, '
            '"name": "Daily County-Level PM2.5 Concentrations 2001-2029", '
            '"updatedAt": "2029-01-01T00:00:00Z", '
            '"columns_field_name": ["year", "date", "statefips", '
            '"countyfips", "pm25_mean_pred"]}}'
            ']}')
        resp = _mock_response(text=catalog_json, status_code=200)
        fallback = "https://data.cdc.gov/resource/53mz-4zqd.csv"
        with mock.patch.object(df.requests, "get", return_value=resp):
            discovered = df.discover_latest_county_pm25_url(
                "Daily County-Level PM2.5 Concentrations", fallback)

        self.assertEqual(discovered, fallback)

    def test_discover_latest_county_pm25_url_saves_error_and_invalid_responses(
            self):
        fallback = "https://data.cdc.gov/resource/53mz-4zqd.csv"
        cases = [
            ("html",
             _mock_response(text="<html><body>404</body></html>",
                            status_code=200), b"<html><body>404</body></html>"),
            ("bad_json", _mock_response(text="{not-json",
                                        status_code=200), b"{not-json"),
            ("non_dict", _mock_response(text="[]", status_code=200), b"[]"),
            ("http_404",
             _mock_response(
                 content=b'{"error":"not found"}',
                 status_code=404,
                 status_error=requests.exceptions.HTTPError("404 Not Found")),
             b'{"error":"not found"}'),
        ]
        for label, resp, expected_bytes in cases:
            with self.subTest(label=label):
                out_path = os.path.join(self.tmpdir.name, f"{label}.json")
                with mock.patch.object(df.requests, "get", return_value=resp):
                    discovered = df.discover_latest_county_pm25_url(
                        "Daily County-Level PM2.5 Concentrations",
                        fallback,
                        raw_catalog_output_path=out_path,
                    )
                self.assertEqual(discovered, fallback)
                self.assertFalse(os.path.exists(out_path))
                with open(f"{out_path}.attempt_1.error", "rb") as ef:
                    self.assertEqual(ef.read(), expected_bytes)

        # Transient 503 followed by valid 200 retains both responses.
        retry_out = os.path.join(self.tmpdir.name, "retry_catalog.json")
        valid_json = '{"results": []}'
        responses = [
            _mock_response(content=b"upstream busy", status_code=503),
            _mock_response(text=valid_json, status_code=200),
        ]
        with mock.patch.object(df.requests, "get", side_effect=responses), \
             mock.patch("retry.api.time.sleep"):
            discovered = df.discover_latest_county_pm25_url(
                "Daily County-Level PM2.5 Concentrations",
                fallback,
                raw_catalog_output_path=retry_out,
            )
        self.assertEqual(discovered, fallback)
        with open(f"{retry_out}.attempt_1.error", "rb") as ef:
            self.assertEqual(ef.read(), b"upstream busy")
        with open(retry_out, encoding="utf-8") as cf:
            self.assertEqual(cf.read(), valid_json)

    def test_county_single_stream_http_error_preserves_error_body(self):
        attempts = {"n": 0}

        def fake_get(url, stream=True, timeout=None):
            if "COLUMN_ALIAS_GUARD__count" in url:
                return _mock_response(
                    text='[{"COLUMN_ALIAS_GUARD__count": "1"}]')
            attempts["n"] += 1
            if attempts["n"] == 1:
                return _mock_response(
                    chunks=[b"<html>500 Internal Server Error</html>"],
                    status_code=500,
                    status_error=requests.exceptions.HTTPError("500 Error"))
            return _mock_response(chunks=[b"col1,col2\n1,a\n"])

        cfg = [{
            "import_name":
                "CDC_PM25County",
            "files": [{
                "url": "https://example.org/county.csv",
                "input_file_name": "county.csv"
            }]
        }]
        with mock.patch.object(df.requests, "get", side_effect=fake_get), \
             mock.patch("retry.api.time.sleep"):
            df.download_files("CDC_PM25County", cfg)

        self.assertFalse(
            os.path.exists(os.path.join(self.tmpdir.name, "county.csv.tmp")))
        with open(os.path.join(self.tmpdir.name, "county.csv.attempt_1.error"),
                  "rb") as ef:
            self.assertEqual(ef.read(),
                             b"<html>500 Internal Server Error</html>")
        with open(os.path.join(self.tmpdir.name, "county.csv"), "rb") as f:
            self.assertEqual(f.read(), b"col1,col2\n1,a\n")


if __name__ == "__main__":
    unittest.main()
