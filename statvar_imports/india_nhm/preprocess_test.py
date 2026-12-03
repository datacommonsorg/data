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
"""Hermetic unit tests for statvar_imports/india_nhm/preprocess.py."""

import csv
import os
import tempfile
import unittest
from unittest import mock

import openpyxl

from statvar_imports.india_nhm import preprocess

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_PV_MAP_PATH = os.path.join(_MODULE_DIR, 'india_nhm_pvmap.csv')
_LGD_CSV_PATH = os.path.join(_MODULE_DIR, 'india_nhm_lgd_districts.csv')


def _write_html_state_xls(path: str, fy_cur: str, fy_prev: str) -> None:
    """Writes a minimal SAS-style 3-level HTML table .xls fixture."""
    html = f"""<html><body>
    <table>
      <thead>
        <tr>
          <th>Indicators</th><th>Indicators</th>
          <th colspan="2">1</th>
          <th colspan="2">2</th>
          <th colspan="2">3</th>
          <th colspan="2">4</th>
        </tr>
        <tr>
          <th>Indicators</th><th>Indicators</th>
          <th colspan="2">Estimated Number of Annual Pregnancies #</th>
          <th colspan="2">% Live Births to Total Deliveries</th>
          <th colspan="2">Total cases of deaths following Sterlisation ( Male + Female)</th>
          <th colspan="2">OPD (Allopathic)</th>
        </tr>
        <tr>
          <th>Indicators</th><th>Indicators.1</th>
          <th>{fy_cur}</th><th>{fy_prev}</th>
          <th>{fy_cur}</th><th>{fy_prev}</th>
          <th>{fy_cur}</th><th>{fy_prev}</th>
          <th>{fy_cur}</th><th>{fy_prev}</th>
        </tr>
      </thead>
      <tbody>
        <tr><td></td><td>All India</td><td>30,000,000</td><td>29,000,000</td><td>99.2</td><td>98.5</td><td>120</td><td>110</td><td>1500000</td><td>1400000</td></tr>
        <tr><td>1</td><td>Andhra Pradesh Old</td><td>950,000</td><td>940,000</td><td>100.3</td><td>99.1</td><td></td><td>2</td><td>70000</td><td>65000</td></tr>
        <tr><td>2</td><td>Dadra and Nagar Haveli and Daman and Diu</td><td>12,000</td><td>11,500</td><td>98.0</td><td>97.0</td><td>-</td><td>0</td><td>4500</td><td>4000</td></tr>
        <tr><td>3</td><td>Ladakh</td><td>4,200</td><td>4,100</td><td>99.5</td><td>99.0</td><td>0</td><td>0</td><td>1200</td><td>1100</td></tr>
      </tbody>
    </table>
    </body></html>"""
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)


def _write_district_xlsx(
    path: str,
    rows: list,
    fy_cur: str = '2019-20',
    fy_prev: str = '2018-19',
    include_state_col: bool = False,
) -> None:
    """Writes a minimal District-level .xlsx fixture."""
    wb = openpyxl.Workbook()
    ws = wb.active
    if include_state_col:
        ws.append([
            'S.No.',
            'State',
            'District',
            'Total reported deliveries',
            '',
            '% Live Births to Total Deliveries',
            '',
            'Ayush OPD (Number)',
            '',
        ])
        ws.append([
            None, 'State', 'District', fy_cur, fy_prev, fy_cur, fy_prev, fy_cur,
            fy_prev
        ])
    else:
        ws.append([
            None,
            'Indicators',
            None,
            'Total reported deliveries',
            None,
            '% Live Births to Total Deliveries',
            None,
            'Ayush OPD (Number)',
            None,
        ])
        ws.append([
            None, 'Indicators', 'Indicators.1', fy_cur, fy_prev, fy_cur,
            fy_prev, fy_cur, fy_prev
        ])
        ws.append([None, None, None, None, None, None, None, None, None])
    for r in rows:
        ws.append(r)
    wb.save(path)


class PreprocessTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.target_keys = set(
            preprocess.load_target_indicator_keys(_PV_MAP_PATH))
        self.resolver = preprocess.LgdDistrictResolver(_LGD_CSV_PATH)

    def test_parse_fiscal_year_metadata_valid(self):
        self.assertEqual(
            preprocess.parse_fiscal_year_metadata('2008-09.xls'),
            ('2008-09', '2009-03'),
        )
        self.assertEqual(
            preprocess.parse_fiscal_year_metadata('2019-2020.xlsx'),
            ('2019-20', '2020-03'),
        )
        self.assertEqual(
            preprocess.parse_fiscal_year_metadata('HMIS_State_2025-26.xlsx'),
            ('2025-26', '2026-03'),
        )
        self.assertEqual(
            preprocess.parse_fiscal_year_metadata('1999-00.xls'),
            ('1999-00', '2000-03'),
        )

    def test_parse_fiscal_year_metadata_invalid(self):
        with self.assertRaises(ValueError):
            preprocess.parse_fiscal_year_metadata('hmis_latest.xlsx')
        with self.assertRaises(ValueError):
            preprocess.parse_fiscal_year_metadata('2018-20.xlsx')

    def test_normalize_indicator_key(self):
        self.assertEqual(
            preprocess.normalize_indicator_key(
                '% Safe deliveries to Total Reported Deliveries'),
            'percent safe deliveries to total reported deliveries',
        )
        self.assertEqual(
            preprocess.normalize_indicator_key(
                'Institutional deliveries (Public Insts.+Pvt. Insts.)'),
            'institutional deliveries public insts pvt insts',
        )
        self.assertEqual(
            preprocess.normalize_indicator_key(
                'Estimated Number of Annual Pregnancies #'),
            'estimated number of annual pregnancies',
        )

    def test_load_target_indicator_keys(self):
        keys = preprocess.load_target_indicator_keys(_PV_MAP_PATH)
        self.assertGreaterEqual(len(keys), 40)
        self.assertNotIn('PlaceKey', keys)
        self.assertNotIn('Date', keys)
        self.assertIn('percent live births to total deliveries', keys)
        self.assertIn('ayush opd number', keys)

    def test_parse_state_html_xls_preserves_nan_and_selects_target_fy(self):
        xls_path = os.path.join(self.tmpdir.name, '2019-20.xls')
        _write_html_state_xls(xls_path, '2019-20', '2018-19')

        rows = preprocess._parse_state_workbook(xls_path, self.target_keys)
        by_key = {r['PlaceKey']: r for r in rows}
        self.assertEqual(set(by_key.keys()), {
            'isoCode:IN', 'isoCode:IN-AP', 'isoCode:IN-DN_DD', 'isoCode:IN-LA'
        })

        # Must pick 2019-20 value (30000000), not 2018-19 (29000000).
        self.assertEqual(by_key['isoCode:IN']['Date'], '2020-03')
        self.assertEqual(by_key['isoCode:IN']['Level'], 'Level:State')
        self.assertEqual(
            by_key['isoCode:IN']['estimated number of annual pregnancies'],
            '30000000')
        self.assertEqual(
            by_key['isoCode:IN']['percent live births to total deliveries'],
            '99.2')
        self.assertEqual(by_key['isoCode:IN']['opd allopathic'], '1500000')

        # Blank and '-' cells must remain empty strings (never converted to 0).
        self.assertEqual(
            by_key['isoCode:IN-AP']
            ['total cases of deaths following sterlisation male female'],
            '',
        )
        self.assertEqual(
            by_key['isoCode:IN-DN_DD']
            ['total cases of deaths following sterlisation male female'],
            '',
        )
        # Explicit '0' stays '0'.
        self.assertEqual(
            by_key['isoCode:IN-LA']
            ['total cases of deaths following sterlisation male female'],
            '0',
        )

    def test_parse_state_binary_xlsx(self):
        xlsx_path = os.path.join(self.tmpdir.name, '2024-25.xlsx')
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append([
            'S.No.',
            'State',
            'Estimated Number of Annual Pregnancies #',
            None,
            '% Live Births to Total Deliveries',
            None,
        ])
        ws.append([None, 'State', '2024-25', '2023-24', '2024-25', '2023-24'])
        ws.append([None, 'All India', 31000000, 30500000, 99.4, 99.1])
        ws.append([1, 'Goa', 22000, 21500, '-', 98.9])
        wb.save(xlsx_path)

        rows = preprocess._parse_state_workbook(xlsx_path, self.target_keys)
        by_key = {r['PlaceKey']: r for r in rows}
        self.assertEqual(by_key['isoCode:IN']['Date'], '2025-03')
        self.assertEqual(
            by_key['isoCode:IN']['estimated number of annual pregnancies'],
            '31000000')
        self.assertEqual(
            by_key['isoCode:IN-GA']['percent live births to total deliveries'],
            '')

    def test_parse_state_unmapped_raises(self):
        xlsx_path = os.path.join(self.tmpdir.name, '2024-25.xlsx')
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(
            ['S.No.', 'State', 'Estimated Number of Annual Pregnancies #'])
        ws.append([1, 'Unknown Imaginary State', 100])
        wb.save(xlsx_path)

        with self.assertRaisesRegex(ValueError, 'Unmapped State/UT'):
            preprocess._parse_state_workbook(xlsx_path, self.target_keys)

    def test_district_disambiguation_twins_renames_sikkim_and_aizawl_exclusion(
            self):
        xlsx_path = os.path.join(self.tmpdir.name, '2019-2020.xlsx')
        sample_rows = [
            # Bihar block (Aurangabad -> 189)
            [1, 1, 'Araria', 1000, 900, 99.1, 98.0, 500, 450],
            [2, 2, 'Aurangabad', 2000, 1900, 99.2, 98.1, 600, 550],
            # Delhi block (East/North/South/West -> 078/080/083/085)
            [1, 1, 'Central', 3000, 2900, 99.3, 98.2, 700, 650],
            [2, 2, 'East', 3100, 3000, 99.4, 98.3, 710, 660],
            [3, 3, 'New Delhi', 3200, 3100, 99.5, 98.4, 720, 670],
            # Haryana -> Himachal Pradesh WITHOUT serial reset (Yamunanagar -> Bilaspur -> 015)
            [1, 1, 'Ambala', 4000, 3900, 99.0, 98.0, 800, 750],
            [2, 2, 'Yamunanagar', 4100, 4000, 99.1, 98.1, 810, 760],
            [3, 3, 'Bilaspur', 4200, 4100, 99.2, 98.2, 820, 770],
            [4, 4, 'Hamirpur', 4300, 4200, 99.3, 98.3, 830, 780],
            # Maharashtra block (Aurangabad -> 469, Raigarh -> 491)
            [1, 1, 'Ahmadnagar', 5000, 4900, 99.0, 98.0, 900, 850],
            [2, 2, 'Aurangabad', 5100, 5000, 99.1, 98.1, 910, 860],
            [3, 3, 'Raigarh', 5200, 5100, 99.2, 98.2, 920, 870],
            # Mizoram block (Aizawl East/West excluded, Lunglei kept)
            [1, 1, 'Aizawl East', 100, 90, 99.0, 98.0, 10, 9],
            [2, 2, 'Aizawl West', 200, 190, 99.0, 98.0, 20, 19],
            [3, 3, 'Lunglei', 300, 290, 99.0, 98.0, 30, 29],
            # Sikkim block (East/North/South/West -> 225..228)
            [1, 1, 'East', 600, 590, 99.0, 98.0, 60, 55],
            [2, 2, 'North', 610, 600, 99.1, 98.1, 61, 56],
            [3, 3, 'South', 620, 610, 99.2, 98.2, 62, 57],
            [4, 4, 'West', 630, 620, 99.3, 98.3, 63, 58],
            # Uttar Pradesh block (Faizabad -> 140, Firozabad -> 143, Sant Kabir Nagar -> 178, Sant Ravidas Nagar -> 179)
            [1, 1, 'Agra', 7000, 6900, 99.0, 98.0, 1000, 950],
            [2, 2, 'Faizabad', 7100, 7000, 99.1, 98.1, 1010, 960],
            [3, 3, 'Firozabad', 7200, 7100, 99.2, 98.2, 1020, 970],
            [4, 4, 'Sant Kabir Nagar', 7300, 7200, 99.3, 98.3, 1030, 980],
            [5, 5, 'Sant Ravidas Nagar', 7400, 7300, 99.4, 98.4, 1040, 990],
            # West Bengal block (Haora -> 313, not Harda 408)
            [1, 1, 'Bankura', 8000, 7900, 99.0, 98.0, 1100, 1050],
            [2, 2, 'Haora', 8100, 8000, 99.1, 98.1, 1110, 1060],
        ]
        _write_district_xlsx(xlsx_path, sample_rows)

        rows, excluded = preprocess._parse_district_workbook(
            xlsx_path, self.target_keys, self.resolver)
        self.assertEqual(excluded, 2)
        by_key = {r['PlaceKey']: r for r in rows}

        # Verify Bihar vs Maharashtra Aurangabad both preserved with distinct LGD codes!
        self.assertEqual(by_key['lgdCode:189']['total reported deliveries'],
                         '2000')
        self.assertEqual(by_key['lgdCode:469']['total reported deliveries'],
                         '5100')
        # Verify Delhi East (078) vs Sikkim East (225) both preserved!
        self.assertEqual(by_key['lgdCode:078']['total reported deliveries'],
                         '3100')
        self.assertEqual(by_key['lgdCode:225']['total reported deliveries'],
                         '600')
        # Verify Himachal Pradesh Bilaspur (015) & Hamirpur (017) split cleanly from Haryana!
        self.assertEqual(by_key['lgdCode:015']['total reported deliveries'],
                         '4200')
        self.assertEqual(by_key['lgdCode:017']['total reported deliveries'],
                         '4300')
        # Verify Maharashtra Raigarh -> Raigad (491), UP Faizabad -> Ayodhya (140) vs Firozabad (143),
        # Sant Kabir Nagar (178) vs Sant Ravidas Nagar -> Bhadohi (179), Haora -> Howrah (313).
        self.assertEqual(by_key['lgdCode:491']['total reported deliveries'],
                         '5200')
        self.assertEqual(by_key['lgdCode:140']['total reported deliveries'],
                         '7100')
        self.assertEqual(by_key['lgdCode:143']['total reported deliveries'],
                         '7200')
        self.assertEqual(by_key['lgdCode:178']['total reported deliveries'],
                         '7300')
        self.assertEqual(by_key['lgdCode:179']['total reported deliveries'],
                         '7400')
        self.assertEqual(by_key['lgdCode:313']['total reported deliveries'],
                         '8100')
        # Verify Aizawl (261) excluded while Lunglei (265) kept.
        self.assertNotIn('lgdCode:261', by_key)
        self.assertEqual(by_key['lgdCode:265']['total reported deliveries'],
                         '300')
        # Verify target FY (2019-20 -> 2020-03) and Level:District.
        self.assertEqual(by_key['lgdCode:189']['Date'], '2020-03')
        self.assertEqual(by_key['lgdCode:189']['Level'], 'Level:District')

    def test_district_explicit_state_column(self):
        xlsx_path = os.path.join(self.tmpdir.name, '2023-24.xlsx')
        rows_in = [
            [1, 'Bihar', 'Aurangabad', 1111, 1000, 99.0, 98.0, 111, 100],
            [2, 'Maharashtra', 'Aurangabad', 2222, 2000, 99.5, 98.5, 222, 200],
        ]
        _write_district_xlsx(xlsx_path,
                             rows_in,
                             fy_cur='2023-24',
                             fy_prev='2022-23',
                             include_state_col=True)
        rows, excluded = preprocess._parse_district_workbook(
            xlsx_path, self.target_keys, self.resolver)
        self.assertEqual(excluded, 0)
        by_key = {r['PlaceKey']: r for r in rows}
        self.assertEqual(by_key['lgdCode:189']['Date'], '2024-03')
        self.assertEqual(by_key['lgdCode:189']['total reported deliveries'],
                         '1111')
        self.assertEqual(by_key['lgdCode:469']['total reported deliveries'],
                         '2222')

    def test_district_duplicate_raises(self):
        xlsx_path = os.path.join(self.tmpdir.name, '2019-2020.xlsx')
        rows_in = [
            [1, 1, 'Agra', 1000, 900, 99.0, 98.0, 100, 90],
            [2, 2, 'Agra', 2000, 1900, 99.1, 98.1, 200, 190],
        ]
        _write_district_xlsx(xlsx_path, rows_in)
        with self.assertRaisesRegex(ValueError, 'Duplicate district key'):
            preprocess._parse_district_workbook(xlsx_path, self.target_keys,
                                                self.resolver)

    def test_district_unresolved_raises(self):
        xlsx_path = os.path.join(self.tmpdir.name, '2019-2020.xlsx')
        rows_in = [
            [1, 1, 'Agra', 1000, 900, 99.0, 98.0, 100, 90],
            [
                2, 2, 'Nonexistent Fake District', 2000, 1900, 99.1, 98.1, 200,
                190
            ],
        ]
        _write_district_xlsx(xlsx_path, rows_in)
        with self.assertRaisesRegex(ValueError, 'Unresolved districts'):
            preprocess._parse_district_workbook(xlsx_path, self.target_keys,
                                                self.resolver)

    def test_sync_raw_files_from_gcs_success_and_missing(self):
        raw_dir = os.path.join(self.tmpdir.name, 'raw_sync')

        def fake_matching(pattern):
            if pattern.endswith('/states/*.xls'):
                return ['gs://bucket/raw/states/2019-20.xls']
            if pattern.endswith('/districts/*.xlsx'):
                return ['gs://bucket/raw/districts/2019-2020.xlsx']
            return []

        with mock.patch.object(preprocess.file_util,
                               'file_get_matching',
                               side_effect=fake_matching), mock.patch.object(
                                   preprocess.file_util,
                                   'file_copy') as mock_copy:
            counts = preprocess.sync_raw_files_from_gcs('gs://bucket/raw',
                                                        raw_dir)
            self.assertEqual(counts, {'states': 1, 'districts': 1})
            self.assertEqual(mock_copy.call_count, 2)

        with mock.patch.object(preprocess.file_util,
                               'file_get_matching',
                               return_value=[]):
            with self.assertRaises(FileNotFoundError):
                preprocess.sync_raw_files_from_gcs('gs://bucket/raw', raw_dir)

    def test_process_all_workbooks_end_to_end(self):
        raw_dir = os.path.join(self.tmpdir.name, 'raw_e2e')
        out_dir = os.path.join(self.tmpdir.name, 'out_e2e')
        os.makedirs(os.path.join(raw_dir, 'states'))
        os.makedirs(os.path.join(raw_dir, 'districts'))
        _write_html_state_xls(os.path.join(raw_dir, 'states', '2019-20.xls'),
                              '2019-20', '2018-19')
        _write_district_xlsx(
            os.path.join(raw_dir, 'districts', '2019-2020.xlsx'),
            [[1, 1, 'Anantapur', 5000, 4800, 99.5, 99.1, 400, 380]],
        )

        stats = preprocess.process_all_workbooks(
            raw_dir=raw_dir,
            output_dir=out_dir,
            pv_map_path=_PV_MAP_PATH,
            lgd_csv_path=_LGD_CSV_PATH,
        )
        self.assertEqual(stats['state_files'], 1)
        self.assertEqual(stats['state_rows'], 4)
        self.assertEqual(stats['district_files'], 1)
        self.assertEqual(stats['district_rows'], 1)

        with open(os.path.join(out_dir, 'india_nhm_states.csv'),
                  encoding='utf-8') as f:
            st_rows = list(csv.DictReader(f))
        self.assertEqual(len(st_rows), 4)
        with open(os.path.join(out_dir, 'india_nhm_districts.csv'),
                  encoding='utf-8') as f:
            dt_rows = list(csv.DictReader(f))
        self.assertEqual(len(dt_rows), 1)
        self.assertEqual(dt_rows[0]['PlaceKey'], 'lgdCode:502')

    def test_places_resolved_covers_all_iso_and_lgd_codes(self):
        places_path = os.path.join(_MODULE_DIR, 'india_nhm_places_resolved.csv')
        with open(places_path, encoding='utf-8') as f:
            resolved_map = {
                row['place_name']: row['dcid'] for row in csv.DictReader(f)
            }

        expected_iso_keys = {
            f'isoCode:{iso}'
            for iso in preprocess.INDIA_STATE_ISO_CODES.values()
        }
        self.assertIn('isoCode:IN-LA', expected_iso_keys)
        self.assertEqual(resolved_map.get('isoCode:IN-LA'),
                         'wikidataId/Q200667')
        self.assertEqual(expected_iso_keys - set(resolved_map), set())

        with open(_LGD_CSV_PATH, encoding='utf-8') as f:
            for row in csv.DictReader(f):
                key = f"lgdCode:{row['DistrictCode'].strip().zfill(3)}"
                self.assertIn(key, resolved_map)
                self.assertEqual(resolved_map[key], row['dcid'].strip())

    def test_parse_district_html_multiindex_two_and_three_level(self):
        html_3lvl = """<html><body><table>
          <thead>
            <tr>
              <th>S.No.</th><th>State</th><th>District</th>
              <th colspan="2">1</th>
              <th colspan="2">2</th>
            </tr>
            <tr>
              <th>S.No.</th><th>State</th><th>District</th>
              <th colspan="2">Total number of reported live births</th>
              <th colspan="2">% Live Births to Total Deliveries</th>
            </tr>
            <tr>
              <th>S.No.</th><th>State</th><th>District</th>
              <th>2019-20</th><th>2018-19</th>
              <th>2019-20</th><th>2018-19</th>
            </tr>
          </thead>
          <tbody>
            <tr><td>1</td><td>Andhra Pradesh</td><td>Anantapur</td><td>5123</td><td>4900</td><td>99.4</td><td>98.9</td></tr>
          </tbody>
        </table></body></html>"""
        p3 = os.path.join(self.tmpdir.name, '2019-2020.xls')
        with open(p3, 'w', encoding='utf-8') as f:
            f.write(html_3lvl)
        rows3, _ = preprocess._parse_district_workbook(p3, self.target_keys,
                                                       self.resolver)
        self.assertEqual(len(rows3), 1)
        self.assertEqual(rows3[0]['PlaceKey'], 'lgdCode:502')
        self.assertEqual(rows3[0]['total number of reported live births'],
                         '5123')
        self.assertEqual(rows3[0]['percent live births to total deliveries'],
                         '99.4')

        html_2lvl = """<html><body><table>
          <thead>
            <tr>
              <th>S.No.</th><th>State</th><th>District</th>
              <th colspan="2">Total number of reported live births</th>
            </tr>
            <tr>
              <th>S.No.</th><th>State</th><th>District</th>
              <th>2018-19</th><th>2019-20</th>
            </tr>
          </thead>
          <tbody>
            <tr><td>1</td><td>Andhra Pradesh</td><td>Anantapur</td><td>4900</td><td>5456</td></tr>
          </tbody>
        </table></body></html>"""
        p2 = os.path.join(self.tmpdir.name, '2019-20.xls')
        with open(p2, 'w', encoding='utf-8') as f:
            f.write(html_2lvl)
        rows2, _ = preprocess._parse_district_workbook(p2, self.target_keys,
                                                       self.resolver)
        self.assertEqual(len(rows2), 1)
        self.assertEqual(rows2[0]['PlaceKey'], 'lgdCode:502')
        self.assertEqual(rows2[0]['total number of reported live births'],
                         '5456')

    def test_parse_state_html_duplicate_multiindex_columns(self):
        html_dup = """<html><body><table>
          <thead>
            <tr>
              <th>Indicators</th><th>Indicators</th>
              <th colspan="2">Total number of reported live births</th>
            </tr>
            <tr>
              <th>Indicators</th><th>Indicators.1</th>
              <th>2019-20</th><th>2019-20</th>
            </tr>
          </thead>
          <tbody>
            <tr><td>1</td><td>All India</td><td>100000</td><td>999999</td></tr>
            <tr><td>2</td><td>Ladakh</td><td>2500</td><td>8888</td></tr>
          </tbody>
        </table></body></html>"""
        p = os.path.join(self.tmpdir.name, '2019-20.xls')
        with open(p, 'w', encoding='utf-8') as f:
            f.write(html_dup)
        rows = preprocess._parse_state_workbook(p, self.target_keys)
        by_place = {r['PlaceKey']: r for r in rows}
        self.assertEqual(
            by_place['isoCode:IN']['total number of reported live births'],
            '100000')
        self.assertEqual(
            by_place['isoCode:IN-LA']['total number of reported live births'],
            '2500')


if __name__ == '__main__':
    unittest.main()
