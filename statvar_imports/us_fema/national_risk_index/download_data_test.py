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
"""Unit tests for FEMA National Risk Index download_data.py."""

import csv
import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_fema.national_risk_index import download_data


def _make_response(payload=None,
                   status_code=200,
                   status_error=None,
                   json_error=None,
                   text=""):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.text = text
    if status_error is not None:
        resp.raise_for_status.side_effect = status_error
    else:
        resp.raise_for_status.return_value = None
    if json_error is not None:
        resp.json.side_effect = json_error
    else:
        resp.json.return_value = payload
    return resp


class DownloadDataTest(unittest.TestCase):

    def test_download_dataset_paginates_and_writes_atomically(self):
        page1 = {
            "exceededTransferLimit":
                True,
            "features": [
                {
                    "attributes": {
                        "STCOFIPS": "01001",
                        "RISK_SCORE": 12.5,
                        "NRI_VER": "December 2025",
                    }
                },
                {
                    "attributes": {
                        "STCOFIPS": "01003",
                        "RISK_SCORE": 45.2,
                        "NRI_VER": "December 2025",
                    }
                },
            ],
        }
        page2 = {
            "exceededTransferLimit":
                False,
            "features": [{
                "attributes": {
                    "STCOFIPS": "06001",
                    "RISK_SCORE": 99.1,
                    "NRI_VER": "December 2025",
                }
            }],
        }
        session = mock.MagicMock()
        session.get.side_effect = [_make_response(page1), _make_response(page2)]

        with tempfile.TemporaryDirectory() as tmpdir:
            download_data.download_dataset(session,
                                           "https://example.test/query",
                                           tmpdir,
                                           "NRI_Table_Counties.csv",
                                           record_count=2)

            self.assertEqual(os.listdir(tmpdir), ["NRI_Table_Counties.csv"])
            out_path = os.path.join(tmpdir, "NRI_Table_Counties.csv")
            with open(out_path, encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))

            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["STCOFIPS"], "01001")
            self.assertEqual(rows[2]["STCOFIPS"], "06001")

        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(
            session.get.call_args_list[0].kwargs["params"]["resultOffset"], 0)
        self.assertEqual(
            session.get.call_args_list[1].kwargs["params"]["resultOffset"], 2)
        self.assertEqual(session.get.call_args_list[0].kwargs["timeout"], 120)

    def test_download_dataset_continues_when_server_caps_below_record_count(
            self):
        # Server caps page size to 1 (< record_count=10) with exceededTransferLimit=True.
        page1 = {
            "exceededTransferLimit":
                True,
            "features": [{
                "attributes": {
                    "STCOFIPS": "01001",
                    "RISK_SCORE": 12.5,
                }
            }],
        }
        page2 = {
            "exceededTransferLimit":
                False,
            "features": [{
                "attributes": {
                    "STCOFIPS": "01003",
                    "RISK_SCORE": 45.2,
                }
            }],
        }
        session = mock.MagicMock()
        session.get.side_effect = [_make_response(page1), _make_response(page2)]

        with tempfile.TemporaryDirectory() as tmpdir:
            download_data.download_dataset(session,
                                           "https://example.test/query",
                                           tmpdir,
                                           "NRI_Table_Counties.csv",
                                           record_count=10)

            out_path = os.path.join(tmpdir, "NRI_Table_Counties.csv")
            with open(out_path, encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))

        self.assertEqual([r["STCOFIPS"] for r in rows], ["01001", "01003"])
        self.assertEqual(
            session.get.call_args_list[1].kwargs["params"]["resultOffset"], 1)

    def test_download_dataset_handles_exact_multiple_of_record_count(self):
        # When exceededTransferLimit is absent and page 1 has exactly record_count items,
        # page 2 returns an empty features list and terminates cleanly.
        page1 = {
            "features": [
                {
                    "attributes": {
                        "STCOFIPS": "01001"
                    }
                },
                {
                    "attributes": {
                        "STCOFIPS": "01003"
                    }
                },
            ]
        }
        page2 = {"features": []}
        session = mock.MagicMock()
        session.get.side_effect = [_make_response(page1), _make_response(page2)]

        with tempfile.TemporaryDirectory() as tmpdir:
            download_data.download_dataset(session,
                                           "https://example.test/query",
                                           tmpdir,
                                           "NRI_Table_Counties.csv",
                                           record_count=2)

            out_path = os.path.join(tmpdir, "NRI_Table_Counties.csv")
            with open(out_path, encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))

        self.assertEqual(len(rows), 2)
        self.assertEqual(session.get.call_count, 2)

    def test_download_dataset_retries_transient_arcgis_json_error(self):
        transient_error = {
            "error": {
                "code": 503,
                "message": "Service temporarily unavailable",
            }
        }
        success_page = {
            "exceededTransferLimit":
                False,
            "features": [{
                "attributes": {
                    "STCOFIPS": "01001",
                    "RISK_SCORE": 12.5,
                }
            }],
        }
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(transient_error),
            _make_response(success_page),
        ]
        sleep_mock = mock.MagicMock()

        with tempfile.TemporaryDirectory() as tmpdir:
            download_data.download_dataset(session,
                                           "https://example.test/query",
                                           tmpdir,
                                           "NRI_Table_Counties.csv",
                                           max_json_retries=2,
                                           backoff_factor=0.5,
                                           sleep_fn=sleep_mock)

            out_path = os.path.join(tmpdir, "NRI_Table_Counties.csv")
            with open(out_path, encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))

        self.assertEqual(len(rows), 1)
        self.assertEqual(session.get.call_count, 2)
        sleep_mock.assert_called_once_with(0.5)

    def test_download_dataset_exhausts_transient_arcgis_json_retries(self):
        transient_error = {
            "error": {
                "code": 503,
                "message": "Service temporarily unavailable",
            }
        }
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(transient_error),
            _make_response(transient_error),
            _make_response(transient_error),
        ]
        sleep_mock = mock.MagicMock()

        with tempfile.TemporaryDirectory() as tmpdir:
            existing_path = os.path.join(tmpdir, "NRI_Table_Counties.csv")
            with open(existing_path, "w", encoding="utf-8") as f:
                f.write("previous-content\n")

            with self.assertRaisesRegex(RuntimeError, "ArcGIS API error"):
                download_data.download_dataset(session,
                                               "https://example.test/query",
                                               tmpdir,
                                               "NRI_Table_Counties.csv",
                                               max_json_retries=2,
                                               backoff_factor=0.5,
                                               sleep_fn=sleep_mock)

            self.assertEqual(os.listdir(tmpdir), ["NRI_Table_Counties.csv"])
            with open(existing_path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "previous-content\n")

        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(sleep_mock.call_args_list,
                         [mock.call(0.5), mock.call(1.0)])

    def test_download_dataset_raises_immediately_on_permanent_arcgis_error(
            self):
        error_payload = {
            "error": {
                "code": 400,
                "message": "Invalid query parameter",
            }
        }
        session = mock.MagicMock()
        session.get.return_value = _make_response(error_payload)
        sleep_mock = mock.MagicMock()

        with tempfile.TemporaryDirectory() as tmpdir:
            existing_path = os.path.join(tmpdir, "NRI_Table_Counties.csv")
            with open(existing_path, "w", encoding="utf-8") as f:
                f.write("previous-content\n")

            with self.assertRaisesRegex(RuntimeError, "ArcGIS API error"):
                download_data.download_dataset(session,
                                               "https://example.test/query",
                                               tmpdir,
                                               "NRI_Table_Counties.csv",
                                               max_json_retries=3,
                                               sleep_fn=sleep_mock)

            self.assertEqual(os.listdir(tmpdir), ["NRI_Table_Counties.csv"])
            with open(existing_path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "previous-content\n")

        self.assertEqual(session.get.call_count, 1)
        sleep_mock.assert_not_called()

    def test_download_dataset_raises_on_non_json_soft_404(self):
        session = mock.MagicMock()
        session.get.return_value = _make_response(
            status_code=200,
            json_error=ValueError("Expecting value"),
            text="<html><body>404 Not Found</body></html>")

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(RuntimeError, "Non-JSON response"):
                download_data.download_dataset(session,
                                               "https://example.test/query",
                                               tmpdir, "NRI_Table_Counties.csv")
            self.assertEqual(os.listdir(tmpdir), [])

    def test_download_dataset_raises_on_non_dict_json_payload(self):
        session = mock.MagicMock()
        session.get.return_value = _make_response(payload=["unexpected"])

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(RuntimeError, "Expected JSON object"):
                download_data.download_dataset(session,
                                               "https://example.test/query",
                                               tmpdir, "NRI_Table_Counties.csv")
            self.assertEqual(os.listdir(tmpdir), [])

    def test_download_dataset_raises_on_missing_or_invalid_features_mid_pagination(
            self):
        page1 = {
            "exceededTransferLimit": True,
            "features": [{
                "attributes": {
                    "STCOFIPS": "01001"
                }
            }],
        }
        for bad_page in ({}, {
                "message": "gateway timeout"
        }, {
                "features": None
        }):
            with self.subTest(bad_page=bad_page):
                session = mock.MagicMock()
                session.get.side_effect = [
                    _make_response(page1),
                    _make_response(bad_page),
                ]
                with tempfile.TemporaryDirectory() as tmpdir:
                    existing_path = os.path.join(tmpdir,
                                                 "NRI_Table_Counties.csv")
                    with open(existing_path, "w", encoding="utf-8") as f:
                        f.write("previous-content\n")

                    with self.assertRaisesRegex(
                            RuntimeError, "Missing or invalid 'features' list"):
                        download_data.download_dataset(
                            session,
                            "https://example.test/query",
                            tmpdir,
                            "NRI_Table_Counties.csv",
                            record_count=1)

                    self.assertEqual(os.listdir(tmpdir),
                                     ["NRI_Table_Counties.csv"])
                    with open(existing_path, encoding="utf-8") as f:
                        self.assertEqual(f.read(), "previous-content\n")

    def test_download_dataset_raises_on_empty_initial_response(self):
        session = mock.MagicMock()
        session.get.return_value = _make_response({"features": []})

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(RuntimeError, "No features returned"):
                download_data.download_dataset(session,
                                               "https://example.test/query",
                                               tmpdir, "NRI_Table_Counties.csv")
            self.assertEqual(os.listdir(tmpdir), [])

    def test_download_dataset_cleans_up_temp_file_on_mid_pagination_error(self):
        page1 = {
            "exceededTransferLimit": True,
            "features": [{
                "attributes": {
                    "STCOFIPS": "01001"
                }
            }],
        }
        session = mock.MagicMock()
        session.get.side_effect = [
            _make_response(page1),
            _make_response(status_code=503,
                           status_error=requests.HTTPError("503 Server Error")),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            existing_path = os.path.join(tmpdir, "NRI_Table_Counties.csv")
            with open(existing_path, "w", encoding="utf-8") as f:
                f.write("previous-content\n")

            with self.assertRaises(requests.HTTPError):
                download_data.download_dataset(session,
                                               "https://example.test/query",
                                               tmpdir,
                                               "NRI_Table_Counties.csv",
                                               record_count=1)

            self.assertEqual(os.listdir(tmpdir), ["NRI_Table_Counties.csv"])
            with open(existing_path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "previous-content\n")

    @mock.patch.object(download_data, "download_dataset")
    @mock.patch.object(download_data, "get_retry_session")
    @mock.patch.object(download_data.log_util, "configure_logging")
    def test_main_uses_output_dir_flag_and_closes_session(
            self, mock_configure_logging, mock_session_fn, mock_download):
        mock_session = mock.MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_session_fn.return_value = mock_session

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = os.path.join(tmpdir, "custom_input_files")
            download_data.main(["--output_dir", out_dir])
            self.assertTrue(os.path.isdir(out_dir))

        mock_configure_logging.assert_called_once_with(
            enable_cloud_logging=True)
        mock_session.__exit__.assert_called_once()
        self.assertEqual(mock_download.call_count, 2)
        mock_download.assert_any_call(mock_session, download_data.COUNTIES_API,
                                      out_dir, "NRI_Table_Counties.csv")
        mock_download.assert_any_call(mock_session, download_data.TRACTS_API,
                                      out_dir, "NRI_Table_CensusTracts.csv")

    @mock.patch.object(download_data, "download_dataset")
    @mock.patch.object(download_data, "get_retry_session")
    @mock.patch.object(download_data.log_util, "configure_logging")
    def test_main_resolves_relative_output_dir_against_module_dir(
            self, mock_configure_logging, mock_session_fn, mock_download):
        mock_session = mock.MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_session_fn.return_value = mock_session

        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(download_data, "_MODULE_DIR", tmpdir):
                download_data.main(
                    ["--output_dir", "artifacts/custom_input_files"])
            expected_dir = os.path.join(tmpdir, "artifacts/custom_input_files")
            self.assertTrue(os.path.isdir(expected_dir))

        mock_configure_logging.assert_called_once_with(
            enable_cloud_logging=True)
        mock_session.__exit__.assert_called_once()
        self.assertEqual(mock_download.call_count, 2)
        mock_download.assert_any_call(mock_session, download_data.COUNTIES_API,
                                      expected_dir, "NRI_Table_Counties.csv")
        mock_download.assert_any_call(mock_session, download_data.TRACTS_API,
                                      expected_dir,
                                      "NRI_Table_CensusTracts.csv")


if __name__ == "__main__":
    unittest.main()
