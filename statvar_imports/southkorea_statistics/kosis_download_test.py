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
"""Unit tests for shared KOSIS CSV export helper kosis_download.py."""

import datetime
from email import utils as email_utils
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from absl import flags
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.abspath(os.path.join(_SCRIPT_DIR, '../..'))
if _REPO_DIR not in sys.path:
    sys.path.insert(0, _REPO_DIR)

from statvar_imports.southkorea_statistics import kosis_download


def _make_response(
    status_code: int = 200,
    *,
    content: bytes | None = None,
    text: str = '',
    headers: dict[str, str] | None = None,
    url: str = kosis_download.STAT_HTML_URL,
    history: list[requests.Response] | None = None,
) -> mock.MagicMock:
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.content = content if content is not None else text.encode('utf-8')
    resp.headers = headers if headers is not None else {}
    resp.url = url
    resp.history = list(history) if history is not None else []
    if not resp.ok:
        resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            f'HTTP {status_code}', response=resp)
    return resp


def _edu_spec(start_year: int = 2014) -> kosis_download.TableSpec:
    return kosis_download.TableSpec(
        name='kindergarten',
        tbl_id='DT_1963003_001',
        org_id='334',
        view_code='MT_ETITLE',
        list_id='H1_2',
        start_year=start_year,
        header_rows=3,
        expected_leading_headers=('By province(1)', 'Classification(1)'),
    )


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


class KosisDownloadTest(unittest.TestCase):

    def setUp(self) -> None:
        super().setUp()
        self.log_patcher = mock.patch.object(kosis_download.log_util,
                                             'log_struct',
                                             autospec=True)
        self.mock_log = self.log_patcher.start()
        self.addCleanup(self.log_patcher.stop)

    def test_spec_and_selection_validation(self) -> None:
        with self.assertRaises(ValueError):
            kosis_download.ClassSelection(levels=(1,), codes=('00',))
        with self.assertRaises(ValueError):
            kosis_download.TableSpec(
                name='bad',
                tbl_id='T',
                org_id='101',
                view_code='MT_ETITLE',
                list_id='L',
                start_year=2020,
                header_rows=1,
                expected_leading_headers=(),
            )
        with self.assertRaises(ValueError):
            kosis_download.TableSpec(
                name='bad',
                tbl_id='T',
                org_id='101',
                view_code='MT_ETITLE',
                list_id='L',
                start_year=2020,
                header_rows=1,
                expected_leading_headers=('A',),
                batch_class_id='A',
            )
        with self.assertRaises(ValueError):
            kosis_download.TableSpec(
                name='bad',
                tbl_id='T',
                org_id='101',
                view_code='MT_ETITLE',
                list_id='L',
                start_year=2020,
                fixed_end_year=2019,
                header_rows=1,
                expected_leading_headers=('A',),
            )
        with self.assertRaises(ValueError):
            kosis_download.TableSpec(
                name='bad',
                tbl_id='T',
                org_id='101',
                view_code='MT_ETITLE',
                list_id='L',
                start_year=2020,
                header_rows=1,
                expected_leading_headers=('A',),
                year_col_index=1,
            )
        with self.assertRaisesRegex(ValueError, 'duplicate level'):
            kosis_download.ClassSelection(extra_level_prefixes=((3, ('11',)),
                                                                (3, ('21',))),)
        with self.assertRaisesRegex(ValueError, 'duplicate class_id'):
            kosis_download.TableSpec(
                name='bad',
                tbl_id='T',
                org_id='101',
                view_code='MT_ETITLE',
                list_id='L',
                start_year=2020,
                header_rows=1,
                expected_leading_headers=('A',),
                class_selections=(
                    ('A', kosis_download.ClassSelection(levels=(1,))),
                    ('A', kosis_download.ClassSelection(levels=(2,))),
                ),
            )
        with self.assertRaisesRegex(ValueError, 'min_cols_per_year'):
            kosis_download.TableSpec(
                name='bad',
                tbl_id='T',
                org_id='101',
                view_code='MT_ETITLE',
                list_id='L',
                start_year=2020,
                header_rows=1,
                expected_leading_headers=('A', 'Period'),
                year_col_index=1,
                min_cols_per_year=2,
            )
        with self.assertRaisesRegex(ValueError, 'min_rows_per_year'):
            kosis_download.TableSpec(
                name='bad',
                tbl_id='T',
                org_id='101',
                view_code='MT_ETITLE',
                list_id='L',
                start_year=2020,
                header_rows=1,
                expected_leading_headers=('A',),
                min_rows_per_year=2,
            )
        with self.assertRaisesRegex(ValueError, 'min_total_rows_per_year'):
            kosis_download.TableSpec(
                name='bad',
                tbl_id='T',
                org_id='101',
                view_code='MT_ETITLE',
                list_id='L',
                start_year=2020,
                header_rows=1,
                expected_leading_headers=('A',),
                min_total_rows_per_year=10,
            )
        with self.assertRaisesRegex(ValueError, 'min_data_cols'):
            kosis_download.TableSpec(
                name='bad',
                tbl_id='T',
                org_id='101',
                view_code='MT_ETITLE',
                list_id='L',
                start_year=2020,
                header_rows=1,
                expected_leading_headers=('A',),
                min_data_cols=0,
            )

    def test_parse_table_metadata_discovers_future_years_and_form(self) -> None:
        meta = kosis_download.parse_table_metadata(
            _sample_content_html([2027, 2026, 2025, 2024]), 'DT_1963003_001')
        self.assertEqual(meta.available_years, [2024, 2025, 2026, 2027])
        self.assertEqual(meta.default_period_years, [2027])
        self.assertEqual(meta.form_data['note'], 'A & B')
        self.assertEqual(meta.form_data['prdSort'], 'asc')
        self.assertNotIn('optFlag', meta.form_data)
        self.assertEqual(meta.class_ids, ['STCODE_11', 'STCODE_12', 'ACD01'])
        self.assertEqual(meta.class_level_counts[('ACD01', 2)], 1)
        self.assertEqual(meta.class_level_totals, {
            'STCODE_11': 1,
            'STCODE_12': 1,
            'ACD01': 2,
        })
        self.assertEqual(meta.item_ids, ['00'])
        self.assertEqual(meta.row_axis, 'STCODE_11,STCODE_12')
        self.assertEqual(meta.col_axis, 'TIME,ACD01')

    def test_parse_table_metadata_falls_back_to_latest_year(self) -> None:
        meta = kosis_download.parse_table_metadata(
            _sample_content_html([2024, 2028], include_default_period=False),
            'DT_1963003_001')
        self.assertEqual(meta.default_period_years, [2028])

    def test_parse_table_metadata_rejects_bad_html(self) -> None:
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'ParamInfo'):
            kosis_download.parse_table_metadata('<html><body>404</body></html>',
                                                'DT_1963003_001')
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'available_years'):
            kosis_download.parse_table_metadata(_sample_content_html([]),
                                                'DT_1963003_001')
        bad_html = _sample_content_html().replace('STCODE_11^1#00', 'BROKEN')
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'defaultTempClass'):
            kosis_download.parse_table_metadata(bad_html, 'DT_1963003_001')
        missing_lvl_html = _sample_content_html().replace(
            'classLvlObj.objVarId = "STCODE_12"; classLvlObj.lvl = "1"; '
            'classLvlObj.lvlCnt = "1";',
            '',
        )
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'missing classLvlObj counts.*STCODE_12'):
            kosis_download.parse_table_metadata(missing_lvl_html,
                                                'DT_1963003_001')
        dup_line = (
            'classLvlObj.objVarId = "STCODE_11"; classLvlObj.lvl = "1"; '
            'classLvlObj.lvlCnt = "1";')
        dup_lvl_html = _sample_content_html().replace(
            dup_line, f'{dup_line}\n{dup_line}')
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'duplicate classLvlObj'):
            kosis_download.parse_table_metadata(dup_lvl_html, 'DT_1963003_001')

    def test_parse_tree_info_entries_dedupes_and_uses_fallback(self) -> None:
        tree_html = """
        var tempClassArr = new Array;
        obj.lvlInfo = "1"; obj.value = "00"+"@"+"1";
        var tempClassArr = new Array();
        var tempClassArr = new Array;
        obj.lvlInfo = "1"; obj.value = "A1"+"@"+"1";
        obj.lvlInfo = "2"; obj.value = "A2"+"@"+"2";
        obj.lvlInfo = "3"; obj.value = "A3"+"@"+"3";
        obj.lvlInfo = "2"; obj.value = "A2"+"@"+"2";
        """
        entries = kosis_download.parse_tree_info_entries(
            tree_html,
            ['STCODE_11', 'STCODE_12', 'ACD01'],
            {
                'STCODE_11': [(1, '00')],
                'STCODE_12': [(1, '1')],
                'ACD01': [(1, 'A1')],
            },
            {
                'STCODE_11': 1,
                'STCODE_12': 1,
                'ACD01': 3,
            },
            'DT_1963003_001',
        )
        self.assertEqual(entries['STCODE_12'], [(1, '1')])
        self.assertEqual(entries['ACD01'], [(1, 'A1'), (2, 'A2'), (3, 'A3')])

    def test_parse_tree_info_entries_rejects_incomplete_response(self) -> None:
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'tempClassArr'):
            kosis_download.parse_tree_info_entries('<html>error</html>',
                                                   ['STCODE_11'], {},
                                                   {'STCODE_11': 1},
                                                   'DT_1963003_001')

        short_tree = 'var tempClassArr = new Array; obj.value = "A1"+"@";'
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'expected at least 2'):
            kosis_download.parse_tree_info_entries(short_tree, ['ACD01'],
                                                   {'ACD01': [(1, 'A1')]},
                                                   {'ACD01': 2},
                                                   'DT_1963003_001')
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'missing classLvlObj total'):
            kosis_download.parse_tree_info_entries(short_tree, ['ACD01'],
                                                   {'ACD01': [(1, 'A1')]}, {},
                                                   'DT_1963003_001')

    def test_apply_class_selection_levels_prefixes_and_codes(self) -> None:
        entries = [
            (1, '00'),
            (1, '11'),
            (2, '11010'),
            (3, '11010510'),
            (2, '31010'),
            (3, '31010510'),
        ]
        sel = kosis_download.ClassSelection(
            levels=(1, 2),
            extra_level_prefixes=((3, ('11',)),),
        )
        self.assertEqual(
            kosis_download.apply_class_selection(entries, sel, 'A', 'T'),
            ['00', '11', '11010', '11010510', '31010'],
        )
        self.assertEqual(
            kosis_download.apply_class_selection(
                entries, kosis_download.ClassSelection(codes=('11',)), 'A',
                'T'),
            ['11'],
        )
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'missing requested codes'):
            kosis_download.apply_class_selection(
                entries, kosis_download.ClassSelection(codes=('99',)), 'A', 'T')
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'lvlInfo'):
            kosis_download.apply_class_selection([(None, '00')], sel, 'A', 'T')
        with self.assertRaisesRegex(ValueError, 'non-empty'):
            kosis_download.apply_class_selection([], None, 'A', 'T')
        with self.assertRaisesRegex(ValueError, 'non-empty'):
            kosis_download.apply_class_selection(
                [], kosis_download.ClassSelection(), 'A', 'T')

    def test_select_and_chunk_years(self) -> None:
        chunks = kosis_download.select_and_chunk_years(
            [2020, 2021, 2022, 2023, 2025, 2026, 2027],
            start_year=2021,
            chunk_size=4,
        )
        self.assertEqual(chunks, [[2021, 2022, 2023, 2025], [2026, 2027]])

        bounded = kosis_download.select_and_chunk_years(
            [2021, 2022, 2023, 2024],
            start_year=2021,
            end_year=2022,
            chunk_size=5,
        )
        self.assertEqual(bounded, [[2021, 2022]])

        with self.assertRaises(ValueError):
            kosis_download.select_and_chunk_years([2025], 2025, chunk_size=6)
        with self.assertRaises(ValueError):
            kosis_download.select_and_chunk_years([2025], 2025, chunk_size=0)
        with self.assertRaises(ValueError):
            kosis_download.select_and_chunk_years([2025], 2025, end_year=2024)
        with self.assertRaises(kosis_download.KosisDownloadError):
            kosis_download.select_and_chunk_years([2020, 2021], 2025)

    def test_validate_csv_bytes_accepts_bom_and_rejects_bad_payloads(
            self) -> None:
        spec = _edu_spec()
        rows, cols = kosis_download.validate_csv_bytes(
            _sample_csv_bytes([2025, 2026], bom=True),
            spec,
            [2025, 2026],
            content_type='application/octet-stream',
        )
        self.assertEqual((rows, cols), (5, 4))

        with self.assertRaisesRegex(kosis_download.KosisDownloadError, 'empty'):
            kosis_download.validate_csv_bytes(b'', spec, [2025])
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'Content-Type'):
            kosis_download.validate_csv_bytes(
                _sample_csv_bytes([2025]),
                spec,
                [2025],
                content_type='text/html; charset=utf-8',
            )
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'HTML error'):
            kosis_download.validate_csv_bytes(
                b'<!DOCTYPE html><html>err</html>', spec, [2025])
        with self.assertRaisesRegex(kosis_download.KosisDownloadError, 'UTF-8'):
            kosis_download.validate_csv_bytes(b'\xff\xfe\x00', spec, [2025])
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'header depth'):
            kosis_download.validate_csv_bytes(
                _sample_csv_bytes([2025], header_rows=4), spec, [2025])
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'missing requested years'):
            kosis_download.validate_csv_bytes(_sample_csv_bytes([2025]), spec,
                                              [2025, 2026])
        ragged = _sample_csv_bytes([2025]) + b'"Busan","Public"\r\n'
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'ragged'):
            kosis_download.validate_csv_bytes(ragged, spec, [2025])
        header_only = b'\r\n'.join(_sample_csv_bytes([2025]).splitlines()[:3])
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'more than 3 header rows'):
            kosis_download.validate_csv_bytes(header_only, spec, [2025])
        bad_quote = _sample_csv_bytes([2025]) + b'"Busan"x,"Public",1\r\n'
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'malformed CSV'):
            kosis_download.validate_csv_bytes(bad_quote, spec, [2025])

    def test_validate_csv_bytes_enforces_truncation_floors(self) -> None:
        col_spec = kosis_download.TableSpec(
            name='kindergarten',
            tbl_id='DT_1963003_001',
            org_id='334',
            view_code='MT_ETITLE',
            list_id='H1_2',
            start_year=2024,
            header_rows=3,
            expected_leading_headers=('By province(1)', 'Classification(1)'),
            min_cols_per_year=2,
            min_data_rows=2,
        )
        # 2025 has 3 columns (legitimate addition), 2024 has 2 columns.
        ok_csv = _sample_csv_bytes([2025, 2025, 2025, 2024, 2024])
        self.assertEqual(
            kosis_download.validate_csv_bytes(ok_csv, col_spec, [2024, 2025]),
            (5, 7),
        )
        # 2024 truncated mid-year to 1 column.
        short_col_csv = _sample_csv_bytes([2025, 2025, 2024])
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'fewer than 2 columns'):
            kosis_download.validate_csv_bytes(short_col_csv, col_spec,
                                              [2024, 2025])
        # Missing one data row (only 1 of 2 required).
        one_row_csv = b'\r\n'.join(ok_csv.splitlines()[:4]) + b'\r\n'
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'expected >= 2 data rows'):
            kosis_download.validate_csv_bytes(one_row_csv, col_spec,
                                              [2024, 2025])

        row_spec = kosis_download.TableSpec(
            name='population_census',
            tbl_id='DT_1IN1502',
            org_id='101',
            view_code='MT_ETITLE',
            list_id='A11_2015_1',
            start_year=2024,
            header_rows=1,
            expected_leading_headers=('A Div', 'TIME Period'),
            data_opt='cden',
            year_col_index=1,
            min_rows_per_year=2,
            min_data_cols=2,
        )
        truncated_rows = (b'"A Div","TIME Period","T100","T110"\r\n'
                          b'"00 Whole","Y2025 2025",10,5\r\n'
                          b'"00 Whole","Y2024 2024",9,4\r\n'
                          b'"11 Seoul","Y2025 2025",2,1\r\n')
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'fewer than 2 rows'):
            kosis_download.validate_csv_bytes(truncated_rows, row_spec,
                                              [2024, 2025])
        missing_data_col = (b'"A Div","TIME Period","T100"\r\n'
                            b'"00 Whole","Y2025 2025",10\r\n'
                            b'"11 Seoul","Y2025 2025",2\r\n')
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'expected >= 4 columns'):
            kosis_download.validate_csv_bytes(missing_data_col, row_spec,
                                              [2025])

    def test_validate_csv_bytes_supports_cden_and_row_axis_years(self) -> None:
        row_year_spec = kosis_download.TableSpec(
            name='population_census',
            tbl_id='DT_1IN1502',
            org_id='101',
            view_code='MT_ETITLE',
            list_id='A11_2015_1',
            start_year=2015,
            header_rows=1,
            expected_leading_headers=('A Div', 'TIME Period'),
            data_opt='cden',
            year_col_index=1,
        )
        payload = (
            '"A Div","TIME Period","T100 Pop"\r\n'
            '"00 Whole country","Y2025 2025",51817499\r\n'
            '"00 Whole country","Y2024 2024",51805547\r\n').encode('utf-8')
        self.assertEqual(
            kosis_download.validate_csv_bytes(payload, row_year_spec,
                                              [2024, 2025]),
            (3, 3),
        )
        mismatched = payload.replace(b'Y2025 2025', b'Y2025 2024')
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'missing requested years'):
            kosis_download.validate_csv_bytes(mismatched, row_year_spec,
                                              [2024, 2025])

    def test_request_with_retry_retries_transient_then_succeeds(self) -> None:
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            requests.exceptions.ChunkedEncodingError('reset'),
            _make_response(503, text='busy'),
            _make_response(429, text='slow down'),
            _make_response(200, text='ok'),
        ]
        with mock.patch.object(kosis_download.time, 'sleep',
                               autospec=True) as mock_sleep:
            resp = kosis_download.request_with_retry(
                session,
                'POST',
                kosis_download.DOWN_GRID_URL,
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
            kosis_download.request_with_retry(
                session,
                'GET',
                kosis_download.STAT_HTML_URL,
                max_retries=3,
                retry_delay=0,
            )
        self.assertEqual(session.request.call_count, 1)

    def test_request_with_retry_exhausts_retries(self) -> None:
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = requests.exceptions.Timeout(
            'timed out fetching https://kosis.kr/x?token=topsecret')
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'Exhausted 2 attempts') as ctx:
            kosis_download.request_with_retry(
                session,
                'GET',
                kosis_download.STAT_HTML_URL,
                max_retries=2,
                retry_delay=0,
            )
        self.assertNotIn('topsecret', str(ctx.exception))
        self.assertEqual(session.request.call_count, 2)

    def test_request_with_retry_honors_bounded_retry_after(self) -> None:
        future_dt = (datetime.datetime.now(datetime.timezone.utc) +
                     datetime.timedelta(seconds=20))
        http_date = email_utils.format_datetime(future_dt, usegmt=True)
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(429, headers={'Retry-After': '7'}),
            _make_response(503, headers={'Retry-After': '9999'}),
            _make_response(503, headers={'Retry-After': http_date}),
            _make_response(429, headers={'Retry-After': 'not-a-date'}),
            _make_response(200, text='ok'),
        ]
        with mock.patch.object(kosis_download.time, 'sleep',
                               autospec=True) as mock_sleep:
            resp = kosis_download.request_with_retry(
                session,
                'GET',
                kosis_download.STAT_HTML_URL,
                max_retries=5,
                retry_delay=1.0,
                retry_backoff=2.0,
            )
        self.assertEqual(resp.status_code, 200)
        sleeps = [c.args[0] for c in mock_sleep.call_args_list]
        self.assertEqual(sleeps[0], 7.0)
        self.assertEqual(sleeps[1], kosis_download.MAX_RETRY_AFTER_SECS)
        self.assertGreater(sleeps[2], 10.0)
        self.assertLessEqual(sleeps[2], 21.0)
        self.assertEqual(sleeps[3], 8.0)

    def test_request_with_retry_logs_redirects_and_non_http_error_status(
            self) -> None:
        hop = _make_response(302, url='https://kosis.kr/sso?token=hopsecret')
        err_resp = _make_response(
            502,
            url='https://kosis.kr/maint?api_key=finalsecret',
            history=[hop],
        )
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = requests.exceptions.TooManyRedirects(
            'loop', response=err_resp)
        with self.assertRaises(requests.exceptions.TooManyRedirects):
            kosis_download.request_with_retry(
                session,
                'GET',
                kosis_download.STAT_HTML_URL,
                max_retries=3,
                retry_delay=0,
            )
        self.assertEqual(session.request.call_count, 1)
        labels = self.mock_log.call_args.args[2]
        self.assertEqual(labels['status_code'], 502)
        self.assertIn('https://kosis.kr/maint', labels['final_url'])
        self.assertNotIn('finalsecret', labels['final_url'])
        self.assertEqual(len(labels['redirect_urls']), 1)
        self.assertNotIn('hopsecret', labels['redirect_urls'][0])

        session.request.side_effect = requests.exceptions.InvalidURL('bad')
        with self.assertRaises(requests.exceptions.InvalidURL):
            kosis_download.request_with_retry(
                session,
                'GET',
                kosis_download.STAT_HTML_URL,
                max_retries=2,
                retry_delay=0,
            )
        labels_no_resp = self.mock_log.call_args.args[2]
        self.assertIsNone(labels_no_resp['status_code'])
        self.assertIsNone(labels_no_resp['final_url'])
        self.assertEqual(labels_no_resp['redirect_urls'], [])

        # Transient error includes redacted redirect details in raised error.
        session.request.side_effect = [err_resp]
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'final_url=https://kosis.kr/maint') as ctx:
            kosis_download.request_with_retry(
                session,
                'GET',
                kosis_download.STAT_HTML_URL,
                max_retries=1,
                retry_delay=0,
            )
        self.assertNotIn('finalsecret', str(ctx.exception))
        self.assertNotIn('hopsecret', str(ctx.exception))
        self.assertEqual(str(ctx.exception).count('final_url='), 1)
        self.assertEqual(str(ctx.exception).count('redirects='), 1)

        # Retryable transport error still appends redacted redirect details once.
        session.request.side_effect = [
            requests.exceptions.ChunkedEncodingError('dropped',
                                                     response=err_resp)
        ]
        with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                    'final_url=https://kosis.kr/maint') as ctx:
            kosis_download.request_with_retry(
                session,
                'GET',
                kosis_download.STAT_HTML_URL,
                max_retries=1,
                retry_delay=0,
            )
        self.assertNotIn('finalsecret', str(ctx.exception))
        self.assertNotIn('hopsecret', str(ctx.exception))
        self.assertEqual(str(ctx.exception).count('final_url='), 1)
        self.assertEqual(str(ctx.exception).count('redirects='), 1)

    def test_download_table_expands_tree_preserves_bytes_and_prunes_stale(
            self) -> None:
        spec = _edu_spec(start_year=2024)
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
            other = os.path.join(tmpdir, 'kindergarten_extra_2024_2025.csv')
            with open(stale, 'wb') as f:
                f.write(b'old')
            with open(other, 'wb') as f:
                f.write(b'keep')

            written = kosis_download.download_table(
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
            self.assertFalse(os.path.exists(stale))
            self.assertTrue(os.path.exists(other))

        tree_call = session.request.call_args_list[2]
        self.assertEqual(tree_call.args[1], kosis_download.TREE_INFO_URL)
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
        session.close.assert_not_called()

    def test_download_table_skips_tree_when_selected_levels_complete(
            self) -> None:
        html = """
        <form id="ParamInfo"><input type="hidden" name="orgId" value="101"/></form>
        <select id="selectStrtTimeY"><option value="2025">2025</option></select>
        <script>
          var defaultClassId = "A";
          defaultTempClass.push("A^1#00");
          defaultTempClass.push("A^2#11010");
          classLvlObj.objVarId = "A"; classLvlObj.lvl = "1"; classLvlObj.lvlCnt = "1";
          classLvlObj.objVarId = "A"; classLvlObj.lvl = "2"; classLvlObj.lvlCnt = "1";
          classLvlObj.objVarId = "A"; classLvlObj.lvl = "3"; classLvlObj.lvlCnt = "999";
          obj.targetId = "ITM_ID"; obj.targetValue = "T100";
          defaultRowList.push("A");
          defaultColList.push("TIME");
        </script>
        """
        spec = kosis_download.TableSpec(
            name='population_census',
            tbl_id='DT_1IN1502',
            org_id='101',
            view_code='MT_ETITLE',
            list_id='A11_2015_1',
            start_year=2025,
            header_rows=1,
            expected_leading_headers=('A Div', 'TIME Period'),
            data_opt='cden',
            row_axis='A,TIME',
            col_axis='ITEM',
            year_col_index=1,
            class_selections=(('A',
                               kosis_download.ClassSelection(levels=(1, 2))),),
        )
        csv_bytes = (b'"A Div","TIME Period","T100 Pop"\r\n'
                     b'"00 Whole country","Y2025 2025",100\r\n')
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200, text=html),
            _make_response(200, text=json.dumps({'file': 'pop.csv'})),
            _make_response(200, content=csv_bytes),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            written = kosis_download.download_table(spec,
                                                    tmpdir,
                                                    session=session,
                                                    retry_delay=0)
            self.assertEqual([os.path.basename(p) for p in written],
                             ['population_census_2025_2025.csv'])
        urls = [call.args[1] for call in session.request.call_args_list]
        self.assertNotIn(kosis_download.TREE_INFO_URL, urls)
        grid_data = session.request.call_args_list[2].kwargs['data']
        self.assertEqual(grid_data['dataOpt'], 'cden')
        self.assertEqual(grid_data['rowAxis'], 'A,TIME')
        self.assertEqual(grid_data['colAxis'], 'ITEM')

    def test_download_table_batches_classes_and_prunes_stale_parts(
            self) -> None:
        html = """
        <form id="ParamInfo"><input type="hidden" name="orgId" value="101"/></form>
        <select id="selectStrtTimeY"><option value="2024">2024</option><option value="2025">2025</option></select>
        <script>
          var defaultClassId = "A";
          var defaultClassId = "C";
          defaultTempClass.push("A^1#00");
          defaultTempClass.push("C^1#0");
          defaultTempClass.push("C^1#1");
          classLvlObj.objVarId = "A"; classLvlObj.lvl = "1"; classLvlObj.lvlCnt = "1";
          classLvlObj.objVarId = "A"; classLvlObj.lvl = "2"; classLvlObj.lvlCnt = "1";
          classLvlObj.objVarId = "A"; classLvlObj.lvl = "3"; classLvlObj.lvlCnt = "2";
          classLvlObj.objVarId = "C"; classLvlObj.lvl = "1"; classLvlObj.lvlCnt = "2";
          obj.targetId = "ITM_ID"; obj.targetValue = "T10";
          defaultRowList.push("A"); defaultRowList.push("C");
          defaultColList.push("TIME");
        </script>
        """
        tree_html = ('var tempClassArr = new Array;'
                     'obj.lvlInfo = "1"; obj.value = "00"+"@"+"1";'
                     'obj.lvlInfo = "2"; obj.value = "11010"+"@"+"2";'
                     'obj.lvlInfo = "3"; obj.value = "11010510"+"@"+"3";'
                     'obj.lvlInfo = "3"; obj.value = "31010510"+"@"+"4";'
                     'var tempClassArr = new Array;'
                     'obj.lvlInfo = "1"; obj.value = "0"+"@"+"1";'
                     'obj.lvlInfo = "1"; obj.value = "1"+"@"+"2";')
        spec = kosis_download.TableSpec(
            name='health',
            tbl_id='DT_1B8000K',
            org_id='101',
            view_code='MT_ETITLE',
            list_id='A2_6',
            start_year=2024,
            header_rows=1,
            expected_leading_headers=('A Div', 'C Sex', 'Item'),
            data_opt='cden',
            row_axis='A,C,ITEM',
            col_axis='TIME',
            class_selections=(
                ('A',
                 kosis_download.ClassSelection(
                     levels=(1, 2),
                     extra_level_prefixes=((3, ('11',)),),
                 )),
                ('C', kosis_download.ClassSelection(codes=('0',))),
            ),
            batch_class_id='A',
            batch_size=2,
        )
        part_csv = (b'"A Div","C Sex","Item","Y2025 2025","Y2024 2024"\r\n'
                    b'"00 Whole country","0 Total","T10 Births",10,9\r\n')
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200, text=html),
            _make_response(200, text=tree_html),
            _make_response(200, text=json.dumps({'file': 'p1.csv'})),
            _make_response(200, content=part_csv),
            _make_response(200, text=json.dumps({'file': 'p2.csv'})),
            _make_response(200, content=part_csv),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            stale_part = os.path.join(tmpdir, 'health_2024_2025_p03.csv')
            with open(stale_part, 'wb') as f:
                f.write(b'stale')
            written = kosis_download.download_table(spec,
                                                    tmpdir,
                                                    session=session,
                                                    chunk_size=5,
                                                    retry_delay=0)
            self.assertEqual(
                sorted(os.path.basename(p) for p in written),
                ['health_2024_2025_p01.csv', 'health_2024_2025_p02.csv'],
            )
            self.assertFalse(os.path.exists(stale_part))

        fl1 = json.loads(
            session.request.call_args_list[3].kwargs['data']['fieldList'])
        fl2 = json.loads(
            session.request.call_args_list[5].kwargs['data']['fieldList'])
        self.assertEqual(
            [x['targetValue'] for x in fl1 if x['targetId'] == 'OV_L1_ID'],
            ['00', '11010'],
        )
        self.assertEqual(
            [x['targetValue'] for x in fl2 if x['targetId'] == 'OV_L1_ID'],
            ['11010510'],
        )
        self.assertEqual(
            [x['targetValue'] for x in fl1 if x['targetId'] == 'OV_L2_ID'],
            ['0'],
        )

    def test_download_table_korean_view_and_fixed_end_year(self) -> None:
        html = """
        <form id="ParamInfo"><input type="hidden" name="orgId" value="177"/></form>
        <select id="selectStrtTimeY">
          <option value="2018">2018</option>
          <option value="2019">2019</option>
          <option value="2020">2020</option>
        </select>
        <script>
          var defaultClassId = "A";
          defaultTempClass.push("A^1#01");
          classLvlObj.objVarId = "A"; classLvlObj.lvl = "1"; classLvlObj.lvlCnt = "1";
          obj.targetId = "ITM_ID"; obj.targetValue = "T001";
          defaultRowList.push("A");
          defaultColList.push("TIME");
        </script>
        """
        spec = kosis_download.TableSpec(
            name='diseasereport_kdca',
            tbl_id='DT_117052_A003',
            org_id='177',
            view_code='MT_ZTITLE',
            list_id='F_24',
            start_year=2018,
            fixed_end_year=2019,
            header_rows=1,
            expected_leading_headers=('급별(1)',),
            language='ko',
        )
        csv_bytes = '"급별(1)","2019","2018"\r\n"제1급",0,0\r\n'.encode('utf-8')
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200, text=html),
            _make_response(200, text=json.dumps({'file': 'ko.csv'})),
            _make_response(200, content=csv_bytes),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            written = kosis_download.download_table(spec,
                                                    tmpdir,
                                                    session=session,
                                                    end_year=2025,
                                                    retry_delay=0)
            self.assertEqual([os.path.basename(p) for p in written],
                             ['diseasereport_kdca_2018_2019.csv'])
        content_data = session.request.call_args_list[1].kwargs['data']
        self.assertEqual(content_data['serverType'], 'service')
        self.assertEqual(content_data['language'], 'ko')
        self.assertEqual(content_data['dataOpt'], 'ko')

    def test_download_table_leaves_existing_files_intact_on_failure(
            self) -> None:
        spec = _edu_spec(start_year=2024)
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
            with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                        'missing "file" token'):
                kosis_download.download_table(spec,
                                              tmpdir,
                                              session=session,
                                              chunk_size=2,
                                              retry_delay=0)
            self.assertEqual(os.listdir(tmpdir), ['kindergarten_2024_2024.csv'])

    def test_download_table_rejects_non_json_down_grid(self) -> None:
        spec = _edu_spec(start_year=2026)
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200, text=_sample_content_html([2026], acd_total=2)),
            _make_response(200, text='<html>session expired</html>'),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                        'non-JSON'):
                kosis_download.download_table(spec,
                                              tmpdir,
                                              session=session,
                                              retry_delay=0)

    def test_download_table_redacts_and_truncates_missing_file_payload(
            self) -> None:
        spec = _edu_spec(start_year=2026)
        dict_payload = {
            'api_key': 'supersecret123',
            'detail': 'https://kosis.kr/err?token=toksecret ' + ('x' * 1000),
        }
        for payload in (dict_payload, [dict_payload]):
            with self.subTest(payload_type=type(payload).__name__):
                session = mock.MagicMock(spec=requests.Session)
                session.request.side_effect = [
                    _make_response(200, text='landing'),
                    _make_response(200,
                                   text=_sample_content_html([2026],
                                                             acd_total=2)),
                    _make_response(200, text=json.dumps(payload)),
                ]
                with tempfile.TemporaryDirectory() as tmpdir:
                    with self.assertRaisesRegex(
                            kosis_download.KosisDownloadError,
                            'missing "file" token') as ctx:
                        kosis_download.download_table(spec,
                                                      tmpdir,
                                                      session=session,
                                                      retry_delay=0)
                msg = str(ctx.exception)
                self.assertNotIn('supersecret123', msg)
                self.assertNotIn('toksecret', msg)
                self.assertIn('...(truncated)', msg)
                self.assertLess(len(msg), 700)

    def test_download_table_rejects_missing_required_level_count(self) -> None:
        spec = kosis_download.TableSpec(
            name='kindergarten',
            tbl_id='DT_1963003_001',
            org_id='334',
            view_code='MT_ETITLE',
            list_id='H1_2',
            start_year=2026,
            header_rows=3,
            expected_leading_headers=('By province(1)', 'Classification(1)'),
            class_selections=(('STCODE_11',
                               kosis_download.ClassSelection(levels=(1, 2))),),
        )
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200, text=_sample_content_html([2026], acd_total=2)),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                        'missing classLvlObj count'):
                kosis_download.download_table(spec,
                                              tmpdir,
                                              session=session,
                                              retry_delay=0)

        # Still validates later levels and classifications when an earlier
        # level or classification already requires treeInfo.do.
        for label, selections, acd_total in (
            (
                'earlier_level_incomplete',
                (('ACD01', kosis_download.ClassSelection(levels=(1, 2, 3))),),
                5,
            ),
            (
                'earlier_class_needs_tree',
                (
                    ('STCODE_11',
                     kosis_download.ClassSelection(codes=('MISSING_CODE',))),
                    ('ACD01', kosis_download.ClassSelection(levels=(1, 3))),
                ),
                2,
            ),
        ):
            with self.subTest(case=label):
                case_spec = kosis_download.TableSpec(
                    name='kindergarten',
                    tbl_id='DT_1963003_001',
                    org_id='334',
                    view_code='MT_ETITLE',
                    list_id='H1_2',
                    start_year=2026,
                    header_rows=3,
                    expected_leading_headers=('By province(1)',
                                              'Classification(1)'),
                    class_selections=selections,
                )
                case_session = mock.MagicMock(spec=requests.Session)
                case_session.request.side_effect = [
                    _make_response(200, text='landing'),
                    _make_response(200,
                                   text=_sample_content_html(
                                       [2026], acd_total=acd_total)),
                ]
                with tempfile.TemporaryDirectory() as tmpdir:
                    with self.assertRaisesRegex(
                            kosis_download.KosisDownloadError,
                            r"missing classLvlObj count for \('ACD01', level 3\)"
                    ):
                        kosis_download.download_table(case_spec,
                                                      tmpdir,
                                                      session=case_session,
                                                      retry_delay=0)
                self.assertEqual(case_session.request.call_count, 2)

    def test_download_table_validates_options_before_http_and_closes_session(
            self) -> None:
        spec = _edu_spec(start_year=2024)
        session = mock.MagicMock(spec=requests.Session)
        with self.assertRaises(ValueError):
            kosis_download.download_table(spec,
                                          '/tmp/unused',
                                          session=session,
                                          end_year=2023)
        with self.assertRaises(ValueError):
            kosis_download.download_table(spec,
                                          '/tmp/unused',
                                          session=session,
                                          chunk_size=0)
        session.request.assert_not_called()

        owned = mock.MagicMock(spec=requests.Session)
        owned.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200, text=_sample_content_html([2024], acd_total=2)),
            _make_response(200, text=json.dumps({'file': 'k.csv'})),
            _make_response(200, content=_sample_csv_bytes([2024])),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(kosis_download,
                                   'create_session',
                                   autospec=True,
                                   return_value=owned):
                kosis_download.download_table(spec, tmpdir, retry_delay=0)
        owned.close.assert_called_once()

    def test_download_table_enforces_min_total_rows_per_year(self) -> None:
        html = """
        <form id="ParamInfo"><input type="hidden" name="orgId" value="101"/></form>
        <select id="selectStrtTimeY"><option value="2025">2025</option></select>
        <script>
          var defaultClassId = "A";
          defaultTempClass.push("A^1#00");
          defaultTempClass.push("A^1#11");
          classLvlObj.objVarId = "A"; classLvlObj.lvl = "1"; classLvlObj.lvlCnt = "2";
          obj.targetId = "ITM_ID"; obj.targetValue = "T10";
          defaultRowList.push("A");
          defaultColList.push("TIME");
        </script>
        """
        spec = kosis_download.TableSpec(
            name='health',
            tbl_id='DT_1B8000K',
            org_id='101',
            view_code='MT_ETITLE',
            list_id='A2_6',
            start_year=2025,
            header_rows=1,
            expected_leading_headers=('A Div', 'TIME Period'),
            data_opt='cden',
            row_axis='A,TIME',
            col_axis='ITEM',
            year_col_index=1,
            batch_class_id='A',
            batch_size=1,
            min_total_rows_per_year=3,
        )
        part_csv = (b'"A Div","TIME Period","T10"\r\n'
                    b'"00 Whole","Y2025 2025",10\r\n')
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _make_response(200, text='landing'),
            _make_response(200, text=html),
            _make_response(200, text=json.dumps({'file': 'p1.csv'})),
            _make_response(200, content=part_csv),
            _make_response(200, text=json.dumps({'file': 'p2.csv'})),
            _make_response(200, content=part_csv),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(kosis_download.KosisDownloadError,
                                        'combined CSV batches have fewer than'):
                kosis_download.download_table(spec,
                                              tmpdir,
                                              session=session,
                                              retry_delay=0)
            self.assertEqual(os.listdir(tmpdir), [])

    def test_publish_table_chunks_rejects_empty_and_cleans_temp_on_oserror(
            self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            prior = os.path.join(tmpdir, 'kindergarten_2024_2024.csv')
            with open(prior, 'wb') as f:
                f.write(b'keep')
            with self.assertRaisesRegex(ValueError, 'non-empty'):
                kosis_download._publish_table_chunks(tmpdir, 'kindergarten', [])
            self.assertEqual(os.listdir(tmpdir), ['kindergarten_2024_2024.csv'])

            with mock.patch.object(kosis_download.os,
                                   'replace',
                                   autospec=True,
                                   side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    kosis_download._publish_table_chunks(
                        tmpdir,
                        'kindergarten',
                        [('kindergarten_2025_2025.csv', b'new')],
                    )
            self.assertEqual(os.listdir(tmpdir), ['kindergarten_2024_2024.csv'])

    def test_download_all_validates_options_up_front_and_runs_all_tables(
            self) -> None:
        specs = (_edu_spec(2024), _edu_spec(2025))
        with mock.patch.object(kosis_download,
                               'download_table',
                               autospec=True,
                               side_effect=[['a.csv'], ['b.csv',
                                                        'c.csv']]) as mock_dl:
            with self.assertRaises(ValueError):
                kosis_download.download_all('/tmp/unused',
                                            tables=specs,
                                            import_label='test',
                                            chunk_size=10)
            with self.assertRaisesRegex(ValueError, 'end_year'):
                kosis_download.download_all('/tmp/unused',
                                            tables=specs,
                                            import_label='test',
                                            end_year=2024)
            mock_dl.assert_not_called()

            result = kosis_download.download_all('/tmp/out',
                                                 tables=specs,
                                                 import_label='test')
        self.assertEqual(result, ['a.csv', 'b.csv', 'c.csv'])
        self.assertEqual(mock_dl.call_count, 2)

    def test_define_common_flags_defaults_and_bounds(self) -> None:
        fv = flags.FlagValues()
        kosis_download.define_common_flags(default_chunk_years=5,
                                           flag_values=fv)
        fv(['download.py'])
        self.assertEqual(fv.output_dir, 'source_files')
        self.assertIsNone(fv.end_year)
        self.assertEqual(fv.chunk_years, 5)
        self.assertEqual(fv.timeout_secs, kosis_download.DEFAULT_TIMEOUT_SECS)
        self.assertEqual(fv.max_retries, kosis_download.DEFAULT_MAX_RETRIES)
        self.assertEqual(fv.retry_delay_secs,
                         kosis_download.DEFAULT_RETRY_DELAY_SECS)
        self.assertEqual(fv.retry_backoff, kosis_download.DEFAULT_RETRY_BACKOFF)
        self.assertTrue(fv.enable_cloud_logging)

        for bad_arg in (
                '--chunk_years=0',
                '--chunk_years=6',
                '--timeout_secs=0',
                '--max_retries=0',
                '--retry_delay_secs=-0.1',
                '--retry_backoff=0.5',
                '--end_year=1899',
        ):
            bad_fv = flags.FlagValues()
            kosis_download.define_common_flags(flag_values=bad_fv)
            with self.assertRaises(flags.IllegalFlagValueError, msg=bad_arg):
                bad_fv(['download.py', bad_arg])

    def test_resolve_output_dir(self) -> None:
        self.assertEqual(
            kosis_download.resolve_output_dir('/a/b', 'source_files'),
            '/a/b/source_files',
        )
        self.assertEqual(
            kosis_download.resolve_output_dir('/a/b', '/abs/out'),
            '/abs/out',
        )


if __name__ == '__main__':
    unittest.main()
