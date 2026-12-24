#!/usr/bin/env python3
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
"""Unit tests for SouthKorea_Education KOSIS download.py."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_SCRIPT_DIR, '../../..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from statvar_imports.southkorea_statistics.education import download


def _make_response(
    status_code: int = 200,
    *,
    content: bytes | None = None,
    text: str = '',
    headers: dict[str, str] | None = None,
) -> mock.MagicMock:
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.content = content if content is not None else text.encode('utf-8')
    resp.headers = headers if headers is not None else {}
    if not resp.ok:
        resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            f'HTTP {status_code}', response=resp)
    return resp


def _sample_content_html(
    years: list[int] | None = None,
    *,
    acd_total: int = 2,
    include_default_period: bool = True,
) -> str:
    years = years if years is not None else [2024, 2025, 2026, 2027]
    options = '\n'.join(f'<option value="{y}">{y}</option>' for y in years)
    default_period = (f'defaultPeriodArr.Y = [{max(years)}];'
                      if include_default_period and years else '')
    return f"""
    <html><body>
      <form id="ParamInfo">
        <input type="hidden" name="orgId" value="334" />
        <input type="hidden" name="tblId" value="DT_1963003_001" />
        <input type="hidden" name="note" value="A &amp; B" />
        <input type="radio" name="prdSort" value="asc" checked="checked" />
        <input type="radio" name="prdSort" value="desc" />
        <input type="checkbox" name="optFlag" value="Y" />
      </form>
      <select id="selectStrtTimeY">{options}</select>
      <select id="selectEndTimeY">{options}</select>
      <script>
        var defaultClassId = "STCODE_11";
        var defaultClassId = "STCODE_12";
        var defaultClassId = "ACD01";
        var defaultClassId = "STCODE_11";
        defaultTempClass.push("STCODE_11^1#00");
        defaultTempClass.push("STCODE_12^1#1");
        defaultTempClass.push("ACD01^1#A1");
        defaultTempClass.push("ACD01^2#A2");
        classLvlObj.objVarId = "STCODE_11"; classLvlObj.lvl = "1"; classLvlObj.lvlCnt = "1";
        classLvlObj.objVarId = "STCODE_12"; classLvlObj.lvl = "1"; classLvlObj.lvlCnt = "1";
        classLvlObj.objVarId = "ACD01"; classLvlObj.lvl = "1"; classLvlObj.lvlCnt = "1";
        classLvlObj.objVarId = "ACD01"; classLvlObj.lvl = "2"; classLvlObj.lvlCnt = "{acd_total - 1}";
        defaultTempItem.push("00");
        obj.targetId = "ITM_ID"; obj.targetValue = "00";
        defaultRowList.push("STCODE_11");
        defaultRowList.push("STCODE_12");
        defaultColList.push("TIME");
        defaultColList.push("ACD01");
        {default_period}
      </script>
    </body></html>
    """


def _sample_csv_bytes(years: list[int],
                      *,
                      header_rows: int = 3,
                      bom: bool = False) -> bytes:
    yr_cols = ','.join(f'"{y}"' for y in years)
    metric_cols = ','.join('"Kindergarten (Each)"' for _ in years)
    sub_cols = ','.join('"Sub Summary"' for _ in years)
    val_cols = ','.join(str(8000 - i) for i, _ in enumerate(years))
    lines = [f'"By province(1)","Classification(1)",{yr_cols}']
    if header_rows >= 2:
        lines.append(f'"By province(1)","Classification(1)",{metric_cols}')
    for _ in range(header_rows - 2):
        lines.append(f'"By province(1)","Classification(1)",{sub_cols}')
    lines.append(f'"Total","Total",{val_cols}')
    lines.append(f'"Seoul","Public",{val_cols}')
    raw = ('\r\n'.join(lines) + '\r\n').encode('utf-8')
    return (b'\xef\xbb\xbf' + raw) if bom else raw


class DownloadTest(unittest.TestCase):

    def setUp(self) -> None:
        super().setUp()
        self.log_patcher = mock.patch.object(download.log_util, 'log_struct')
        self.mock_log = self.log_patcher.start()
        self.addCleanup(self.log_patcher.stop)

    def test_parse_table_metadata_discovers_future_years_and_form(self) -> None:
        meta = download.parse_table_metadata(
            _sample_content_html([2027, 2026, 2025, 2024]), 'DT_1963003_001')
        self.assertEqual(meta.available_years, [2024, 2025, 2026, 2027])
        self.assertEqual(meta.default_period_years, [2027])
        self.assertEqual(meta.form_data['note'], 'A & B')
        self.assertEqual(meta.form_data['prdSort'], 'asc')
        self.assertNotIn('optFlag', meta.form_data)
        self.assertEqual(meta.class_ids, ['STCODE_11', 'STCODE_12', 'ACD01'])
        self.assertEqual(meta.class_level_totals, {
            'STCODE_11': 1,
            'STCODE_12': 1,
            'ACD01': 2,
        })
        self.assertEqual(meta.item_ids, ['00'])
        self.assertEqual(meta.row_axis, 'STCODE_11,STCODE_12')
        self.assertEqual(meta.col_axis, 'TIME,ACD01')

    def test_parse_table_metadata_falls_back_to_latest_year(self) -> None:
        meta = download.parse_table_metadata(
            _sample_content_html([2024, 2028], include_default_period=False),
            'DT_1963003_001')
        self.assertEqual(meta.default_period_years, [2028])

    def test_parse_table_metadata_rejects_soft_error_page(self) -> None:
        with self.assertRaisesRegex(download.KosisDownloadError, 'ParamInfo'):
            download.parse_table_metadata('<html><body>404</body></html>',
                                          'DT_1963003_001')

    def test_parse_table_metadata_rejects_missing_years(self) -> None:
        with self.assertRaisesRegex(download.KosisDownloadError,
                                    'available_years'):
            download.parse_table_metadata(_sample_content_html([]),
                                          'DT_1963003_001')

    def test_parse_table_metadata_rejects_malformed_class_entry(self) -> None:
        bad_html = _sample_content_html().replace('STCODE_11^1#00', 'BROKEN')
        with self.assertRaisesRegex(download.KosisDownloadError,
                                    'defaultTempClass'):
            download.parse_table_metadata(bad_html, 'DT_1963003_001')

    def test_parse_tree_info_codes_expands_and_deduplicates(self) -> None:
        tree_html = """
        var tempClassArr = new Array;
        obj.value = "00"+"@";
        var tempClassArr = new Array();
        obj.value = "1"+"@";
        var tempClassArr = new Array;
        obj.value = "A1"+"@";
        obj.value = "A2"+"@";
        obj.value = "A3"+"@";
        obj.value = "A2"+"@";
        """
        resolved = download.parse_tree_info_codes(
            tree_html,
            ['STCODE_11', 'STCODE_12', 'ACD01'],
            {
                'STCODE_11': ['00'],
                'STCODE_12': ['1'],
                'ACD01': ['A1'],
            },
            {
                'STCODE_11': 1,
                'STCODE_12': 1,
                'ACD01': 3,
            },
            'DT_1963003_001',
        )
        self.assertEqual(resolved['ACD01'], ['A1', 'A2', 'A3'])

    def test_parse_tree_info_codes_rejects_incomplete_response(self) -> None:
        with self.assertRaisesRegex(download.KosisDownloadError,
                                    'tempClassArr'):
            download.parse_tree_info_codes('<html>error</html>', ['STCODE_11'],
                                           {}, {'STCODE_11': 1},
                                           'DT_1963003_001')

        short_tree = 'var tempClassArr = new Array; obj.value = "A1"+"@";'
        with self.assertRaisesRegex(download.KosisDownloadError,
                                    'expected at least 2'):
            download.parse_tree_info_codes(short_tree, ['ACD01'],
                                           {'ACD01': ['A1']}, {'ACD01': 2},
                                           'DT_1963003_001')

    def test_select_and_chunk_years(self) -> None:
        chunks = download.select_and_chunk_years(
            [2020, 2021, 2022, 2023, 2025, 2026, 2027],
            start_year=2021,
            chunk_size=4,
        )
        self.assertEqual(chunks, [[2021, 2022, 2023, 2025], [2026, 2027]])

        bounded = download.select_and_chunk_years(
            [2021, 2022, 2023, 2024],
            start_year=2021,
            end_year=2022,
            chunk_size=5,
        )
        self.assertEqual(bounded, [[2021, 2022]])

    def test_select_and_chunk_years_rejects_invalid_args(self) -> None:
        with self.assertRaises(ValueError):
            download.select_and_chunk_years([2025], 2025, chunk_size=6)
        with self.assertRaises(ValueError):
            download.select_and_chunk_years([2025], 2025, chunk_size=0)
        with self.assertRaises(ValueError):
            download.select_and_chunk_years([2025], 2025, end_year=2024)
        with self.assertRaises(download.KosisDownloadError):
            download.select_and_chunk_years([2020, 2021], 2025)

    def test_validate_csv_bytes_accepts_bom_and_rejects_bad_payloads(
            self) -> None:
        spec = download.TableSpec('kindergarten', 'DT_1963003_001', 2014, 3)
        rows, cols = download.validate_csv_bytes(
            _sample_csv_bytes([2025, 2026], bom=True),
            spec,
            [2025, 2026],
            content_type='application/octet-stream',
        )
        self.assertEqual((rows, cols), (5, 4))

        with self.assertRaisesRegex(download.KosisDownloadError, 'empty'):
            download.validate_csv_bytes(b'', spec, [2025])
        with self.assertRaisesRegex(download.KosisDownloadError,
                                    'Content-Type'):
            download.validate_csv_bytes(_sample_csv_bytes([2025]),
                                        spec, [2025],
                                        content_type='text/html; charset=utf-8')
        with self.assertRaisesRegex(download.KosisDownloadError, 'HTML error'):
            download.validate_csv_bytes(b'<!DOCTYPE html><html>err</html>',
                                        spec, [2025])
        with self.assertRaisesRegex(download.KosisDownloadError, 'UTF-8'):
            download.validate_csv_bytes(b'\xff\xfe\x00', spec, [2025])
        with self.assertRaisesRegex(download.KosisDownloadError,
                                    'header depth'):
            download.validate_csv_bytes(
                _sample_csv_bytes([2025], header_rows=4), spec, [2025])
        with self.assertRaisesRegex(download.KosisDownloadError,
                                    'missing requested years'):
            download.validate_csv_bytes(_sample_csv_bytes([2025]), spec,
                                        [2025, 2026])
        ragged = _sample_csv_bytes([2025]) + b'"Busan","Public"\r\n'
        with self.assertRaisesRegex(download.KosisDownloadError, 'ragged'):
            download.validate_csv_bytes(ragged, spec, [2025])
        header_only = b'\r\n'.join(_sample_csv_bytes([2025]).splitlines()[:3])
        with self.assertRaisesRegex(download.KosisDownloadError,
                                    'more than 3 header rows'):
            download.validate_csv_bytes(header_only, spec, [2025])

    def test_request_with_retry_retries_transient_then_succeeds(self) -> None:
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            requests.exceptions.ChunkedEncodingError('reset'),
            _make_response(503, text='busy'),
            _make_response(429, text='slow down'),
            _make_response(200, text='ok'),
        ]
        with mock.patch.object(download.time, 'sleep') as mock_sleep:
            resp = download.request_with_retry(
                session,
                'POST',
                download.DOWN_GRID_URL,
                data={
                    'api_key': 'secret-val',
                    'tblId': 'DT_1963003_001'
                },
                max_retries=4,
                retry_delay=1.0,
                retry_backoff=2.0,
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(session.request.call_count, 4)
        self.assertEqual([c.args[0] for c in mock_sleep.call_args_list],
                         [1.0, 2.0, 4.0])
        last_labels = self.mock_log.call_args.args[2]
        self.assertEqual(last_labels['status'], 'success')
        self.assertEqual(last_labels['status_code'], 200)
        self.assertNotEqual(last_labels['request_body']['api_key'],
                            'secret-val')

    def test_request_with_retry_does_not_retry_permanent_4xx(self) -> None:
        session = mock.MagicMock(spec=requests.Session)
        session.request.return_value = _make_response(404, text='missing')
        with self.assertRaises(requests.exceptions.HTTPError):
            download.request_with_retry(
                session,
                'GET',
                download.STAT_HTML_URL,
                max_retries=3,
                retry_delay=0,
            )
        self.assertEqual(session.request.call_count, 1)

    def test_request_with_retry_exhausts_retries(self) -> None:
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = requests.exceptions.Timeout('timed out')
        with self.assertRaisesRegex(download.KosisDownloadError,
                                    'Exhausted 2 attempts'):
            download.request_with_retry(
                session,
                'GET',
                download.STAT_HTML_URL,
                max_retries=2,
                retry_delay=0,
            )
        self.assertEqual(session.request.call_count, 2)

    def test_download_table_expands_tree_preserves_bytes_and_prunes_stale(
            self) -> None:
        spec = download.TableSpec('kindergarten', 'DT_1963003_001', 2024, 3)
        chunk1_bytes = _sample_csv_bytes([2024, 2025], bom=True)
        chunk2_bytes = _sample_csv_bytes([2026, 2027], bom=True)
        tree_html = ('var tempClassArr = new Array; obj.value = "00"+"@";'
                     'var tempClassArr = new Array; obj.value = "1"+"@";'
                     'var tempClassArr = new Array; obj.value = "A1"+"@";'
                     'obj.value = "A2"+"@"; obj.value = "A3"+"@";')
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200,
                           text=_sample_content_html([2024, 2025, 2026, 2027],
                                                     acd_total=3)),
            _make_response(200, text=tree_html),
            _make_response(200, text=json.dumps({'file': 'tok1.csv'})),
            _make_response(200, content=chunk1_bytes),
            _make_response(200, text=json.dumps({'file': 'tok2.csv'})),
            _make_response(200, content=chunk2_bytes),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            stale = os.path.join(tmpdir, 'kindergarten_2026_2026.csv')
            other = os.path.join(tmpdir, 'high_school_2021_2024.csv')
            with open(stale, 'wb') as f:
                f.write(b'old')
            with open(other, 'wb') as f:
                f.write(b'keep')

            written = download.download_table(
                spec,
                tmpdir,
                session=session,
                chunk_size=2,
                retry_delay=0,
            )
            self.assertEqual(
                sorted(os.path.basename(p) for p in written),
                ['kindergarten_2024_2025.csv', 'kindergarten_2026_2027.csv'],
            )
            with open(os.path.join(tmpdir, 'kindergarten_2024_2025.csv'),
                      'rb') as f:
                self.assertEqual(f.read(), chunk1_bytes)
            with open(os.path.join(tmpdir, 'kindergarten_2026_2027.csv'),
                      'rb') as f:
                self.assertEqual(f.read(), chunk2_bytes)
            self.assertFalse(os.path.exists(stale))
            self.assertTrue(os.path.exists(other))

        # Verify KOSIS's defaulPeriodArr spelling and expanded ACD01 code.
        tree_call = session.request.call_args_list[2]
        self.assertEqual(tree_call.args[1], download.TREE_INFO_URL)
        self.assertEqual(
            json.loads(tree_call.kwargs['data']['defaulPeriodArr']),
            {'Y': [2027]})
        grid_call = session.request.call_args_list[3]
        field_list = json.loads(grid_call.kwargs['data']['fieldList'])
        self.assertEqual(field_list[0]['prdValue'], 'Y,2024,2025,@')
        self.assertIn(
            {
                'targetId': 'OV_L3_ID',
                'targetValue': 'A3',
                'prdValue': ''
            },
            field_list,
        )
        # Caller-provided session is not closed by download_table.
        session.close.assert_not_called()

    def test_download_table_leaves_existing_files_intact_on_chunk_failure(
            self) -> None:
        spec = download.TableSpec('kindergarten', 'DT_1963003_001', 2024, 3)
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200,
                           text=_sample_content_html([2024, 2025, 2026],
                                                     acd_total=2)),
            _make_response(200, text=json.dumps({'file': 'tok1.csv'})),
            _make_response(200, content=_sample_csv_bytes([2024, 2025])),
            _make_response(200, text=json.dumps({'error': 'limit exceeded'})),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            prior = os.path.join(tmpdir, 'kindergarten_2024_2024.csv')
            with open(prior, 'wb') as f:
                f.write(b'prior')
            with self.assertRaisesRegex(download.KosisDownloadError,
                                        'missing "file" token'):
                download.download_table(
                    spec,
                    tmpdir,
                    session=session,
                    chunk_size=2,
                    retry_delay=0,
                )
            self.assertEqual(os.listdir(tmpdir), ['kindergarten_2024_2024.csv'])

    def test_download_table_rejects_non_json_down_grid(self) -> None:
        spec = download.TableSpec('kindergarten', 'DT_1963003_001', 2026, 3)
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200, text=_sample_content_html([2026], acd_total=2)),
            _make_response(200, text='<html>session expired</html>'),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(download.KosisDownloadError,
                                        'non-JSON'):
                download.download_table(spec,
                                        tmpdir,
                                        session=session,
                                        retry_delay=0)

    def test_download_all_validates_chunk_size_and_runs_all_tables(
            self) -> None:
        with self.assertRaises(ValueError):
            download.download_all('/tmp/unused', chunk_size=10)
        specs = download.TABLES[:2]
        with mock.patch.object(download,
                               'download_table',
                               side_effect=[['a.csv'], ['b.csv',
                                                        'c.csv']]) as mock_dl:
            result = download.download_all('/tmp/out', tables=specs)
        self.assertEqual(result, ['a.csv', 'b.csv', 'c.csv'])
        self.assertEqual(mock_dl.call_count, 2)


if __name__ == '__main__':
    unittest.main()
