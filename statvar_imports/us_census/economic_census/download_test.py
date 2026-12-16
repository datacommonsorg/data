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
"""Hermetic unit tests for download.py."""

import csv
import os
import tempfile
import unittest
from unittest import mock
import zipfile

import requests

from statvar_imports.us_census.economic_census import download


class _FakeResponse:
    """Minimal HTTP response stub for HEAD probe tests."""

    def __init__(self, status_code: int, content_type: str = 'application/zip'):
        self.status_code = status_code
        self.headers = {'Content-Type': content_type}


class DownloadHelperTest(unittest.TestCase):
    """Tests URL construction, encoding selection, and allowlist loading."""

    def test_build_ewks_url(self):
        self.assertTrue(download.build_ewks_url(2002).endswith('ec0200a1.zip'))
        self.assertTrue(download.build_ewks_url(2007).endswith('ec0700a1.zip'))
        self.assertTrue(download.build_ewks_url(2012).endswith('ec1200a1.zip'))
        self.assertTrue(
            download.build_ewks_url(2017).endswith('EC1700BASIC.zip'))
        self.assertEqual(
            download.build_ewks_url(2022),
            'https://www2.census.gov/programs-surveys/economic-census/data/'
            '2022/sector00/EC2200BASIC.zip',
        )
        self.assertEqual(
            download.build_ewks_url(2027),
            'https://www2.census.gov/programs-surveys/economic-census/data/'
            '2027/sector00/EC2700BASIC.zip',
        )
        with self.assertRaises(ValueError):
            download.build_ewks_url(2023)

    def test_get_file_encoding(self):
        self.assertEqual(download.get_file_encoding(2007), 'latin-1')
        for year in (2002, 2012, 2017, 2022, 2027):
            self.assertEqual(download.get_file_encoding(year), 'utf-8')

    def test_load_allowed_places(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = os.path.join(tmp_dir, 'places.txt')
            with open(path, 'w', encoding='utf-8') as fp:
                fp.write('# comment\n0100100\ngeoId/3445900\n\n')
            allowed = download.load_allowed_places(path)
            self.assertEqual(allowed, frozenset({'0100100', '3445900'}))

            empty_path = os.path.join(tmp_dir, 'empty.txt')
            with open(empty_path, 'w', encoding='utf-8') as fp:
                fp.write('# only comments\n')
            with self.assertRaises(ValueError):
                download.load_allowed_places(empty_path)

            with self.assertRaises(FileNotFoundError):
                download.load_allowed_places(
                    os.path.join(tmp_dir, 'missing.txt'))


class ResolveTargetYearsTest(unittest.TestCase):
    """Tests historical and auto_refresh year discovery and error handling."""

    def test_historical_mode_default_and_custom_end(self):
        default_hist = download.resolve_target_years(mode='historical')
        self.assertEqual([y for y, _ in default_hist], [2002, 2007, 2012, 2017])

        with_2022 = download.resolve_target_years(mode='historical',
                                                  end_year=2022)
        self.assertEqual([y for y, _ in with_2022],
                         [2002, 2007, 2012, 2017, 2022])

    def test_explicit_years_override(self):
        res = download.resolve_target_years(mode='auto_refresh',
                                            explicit_years=[2022, 2007])
        self.assertEqual([y for y, _ in res], [2007, 2022])

    def test_auto_refresh_discovers_published_and_skips_unreleased(self):
        session = mock.MagicMock(spec=requests.Session)
        session.head.side_effect = [
            _FakeResponse(200, 'application/zip'),
            _FakeResponse(404, 'text/html'),
            _FakeResponse(200, 'text/html; charset=utf-8'),  # soft-404
        ]
        res = download.resolve_target_years(
            mode='auto_refresh',
            start_year=2022,
            current_year=2032,
            session=session,
            retry_tries=1,
            retry_delay=0,
        )
        self.assertEqual([y for y, _ in res], [2022])
        self.assertEqual(session.head.call_count, 3)

    def test_auto_refresh_fails_if_baseline_missing(self):
        session = mock.MagicMock(spec=requests.Session)
        session.head.return_value = _FakeResponse(404)
        with self.assertRaises(RuntimeError):
            download.resolve_target_years(
                mode='auto_refresh',
                start_year=2022,
                current_year=2026,
                session=session,
                retry_tries=1,
                retry_delay=0,
            )

    @mock.patch('time.sleep')
    def test_auto_refresh_retries_and_raises_on_server_error(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.head.return_value = _FakeResponse(503)
        with self.assertRaises(RuntimeError):
            download.resolve_target_years(
                mode='auto_refresh',
                start_year=2022,
                current_year=2022,
                session=session,
                retry_tries=2,
                retry_delay=1,
                retry_backoff=2,
            )
        self.assertEqual(session.head.call_count, 2)
        mock_sleep.assert_called_once_with(1)


class RowNormalizationRulesTest(unittest.TestCase):
    """Tests legacy geography, OPTAX/TYPOP/TAXSTAT, and metric flag rules."""

    def setUp(self):
        super().setUp()
        self.allowed_places = frozenset({'3445900', '0224230'})

    def test_location_filters(self):
        # Country valid vs offshore 'R'
        self.assertEqual(
            download.get_location_dcid({
                '#GEOTYPE': '01',
                'GEOCOMP': '00'
            }, self.allowed_places),
            ('dcid:country/USA', 'US'),
        )
        self.assertEqual(
            download.get_location_dcid({
                'GEOTYPE': '01',
                'GEOCOMP': 'R0'
            }, self.allowed_places),
            (None, None),
        )
        # State valid vs non-metro G0, offshore R0, ST>=80, CSA!=0
        self.assertEqual(
            download.get_location_dcid(
                {
                    'GEOTYPE': '02',
                    'GEOCOMP': '00',
                    'ST': '06',
                    'CSA': '000'
                },
                self.allowed_places,
            ),
            ('dcid:geoId/06', '06'),
        )
        for bad_state in (
            {
                'GEOTYPE': '02',
                'GEOCOMP': 'G0',
                'ST': '06',
                'CSA': '000'
            },
            {
                'GEOTYPE': '02',
                'GEO_COMP': 'R0',
                'ST': '06',
                'CSA': '000'
            },
            {
                'GEOTYPE': '02',
                'GEOCOMP': '00',
                'ST': '98',
                'CSA': '000'
            },
            {
                'GEOTYPE': '02',
                'GEOCOMP': '00',
                'ST': '72',
                'CSA': '490'
            },
        ):
            self.assertEqual(
                download.get_location_dcid(bad_state, self.allowed_places),
                (None, None),
            )
        # County valid vs S0 statewide / COUNTY=100
        self.assertEqual(
            download.get_location_dcid(
                {
                    'GEOTYPE': '03',
                    'GEOCOMP': '00',
                    'ST': '17',
                    'COUNTY': '031'
                },
                self.allowed_places,
            ),
            ('dcid:geoId/17031', '17'),
        )
        self.assertEqual(
            download.get_location_dcid(
                {
                    'GEOTYPE': '03',
                    'GEOCOMP': 'S0',
                    'ST': '17',
                    'COUNTY': '031'
                },
                self.allowed_places,
            ),
            (None, None),
        )
        self.assertEqual(
            download.get_location_dcid(
                {
                    'GEOTYPE': '03',
                    'GEOCOMP': '00',
                    'ST': '17',
                    'COUNTY': '100'
                },
                self.allowed_places,
            ),
            (None, None),
        )
        # Place in allowlist vs unallowlisted vs 99999 balance-of-county
        self.assertEqual(
            download.get_location_dcid(
                {
                    'GEOTYPE': '05',
                    'ST': '34',
                    'PLACE': '45900'
                }, self.allowed_places),
            ('dcid:geoId/3445900', '34'),
        )
        self.assertEqual(
            download.get_location_dcid(
                {
                    'GEOTYPE': '05',
                    'ST': '34',
                    'PLACE': '12345'
                }, self.allowed_places),
            (None, None),
        )
        self.assertEqual(
            download.get_location_dcid(
                {
                    'GEOTYPE': '05',
                    'ST': '34',
                    'PLACE': '99999'
                }, self.allowed_places),
            (None, None),
        )
        # Unsupported geotype 06 and malformed non-numeric CSA/COUNTY/PLACE dropped
        for malformed in (
            {
                'GEOTYPE': '06',
                'ST': '53',
                'PLACE': '07380'
            },
            {
                'GEOTYPE': '02',
                'GEOCOMP': '00',
                'ST': '06',
                'CSA': 'M1'
            },
            {
                'GEOTYPE': '03',
                'GEOCOMP': '00',
                'ST': '17',
                'COUNTY': 'ABC'
            },
            {
                'GEOTYPE': '05',
                'ST': '34',
                'PLACE': 'XYZ'
            },
        ):
            self.assertEqual(
                download.get_location_dcid(malformed, self.allowed_places),
                (None, None),
            )

    def test_typop_taxstat(self):
        self.assertEqual(download.get_typop_taxstat({'OPTAX': 'A'}, '2002'),
                         ('TYPOP_0', 'TAXSTAT_00'))
        self.assertEqual(download.get_typop_taxstat({'OPTAX': 'T'}, '2012'),
                         ('TYPOP_0', 'TAXSTAT_T'))
        self.assertEqual(download.get_typop_taxstat({'OPTAX': 'Y'}, '2007'),
                         ('TYPOP_0', 'TAXSTAT_N'))
        self.assertEqual(download.get_typop_taxstat({'OPTAX': '10'}, '2002'),
                         ('TYPOP_10', 'TAXSTAT_00'))
        self.assertEqual(download.get_typop_taxstat({'OPTAX': '20'}, '2002'),
                         ('TYPOP_20', 'TAXSTAT_00'))
        self.assertEqual(
            download.get_typop_taxstat({
                'TYPOP': '10',
                'TAXSTAT': 'T'
            }, '2022'),
            ('TYPOP_10', 'TAXSTAT_T'),
        )
        with self.assertRaises(ValueError):
            download.get_typop_taxstat({'OPTAX': 'ZZ'}, '2002')
        with self.assertRaises(ValueError):
            download.get_typop_taxstat({'TYPOP': '99', 'TAXSTAT': '00'}, '2022')
        with self.assertRaisesRegex(ValueError,
                                    "Unknown TYPOP value 'ABC' in year 2022"):
            download.get_typop_taxstat({
                'TYPOP': 'ABC',
                'TAXSTAT': '00'
            }, '2022')

    def test_extract_metric(self):
        out = {}
        download.extract_metric({
            'ESTAB': '12',
            'ESTAB_F': ''
        }, 'ESTAB', out, 'ESTAB')
        download.extract_metric({
            'RCPTOT': '0',
            'RCPTOT_F': 'D'
        }, 'RCPTOT', out, 'RCPTOT_SALES')
        download.extract_metric({
            'FIRM': '0',
            'FIRM_F': 'S'
        }, 'FIRM', out, 'FIRM')
        download.extract_metric({'EMP': '0', 'EMP_F': 'b'}, 'EMP', out, 'EMP')
        download.extract_metric({
            'PAYANN': '0',
            'PAYANN_F': 'N'
        }, 'PAYANN', out, 'PAYANN')
        self.assertEqual(out, {'ESTAB': '12'})
        with self.assertRaises(ValueError):
            download.extract_metric({
                'ESTAB': '0',
                'ESTAB_F': 'Z'
            }, 'ESTAB', {}, 'ESTAB')


class EndToEndNormalizationTest(unittest.TestCase):
    """Tests .dat normalization, latin-1 handling, nested zip, and sharding."""

    def test_normalize_2002_trailing_space_and_2007_latin1(self):
        allowed = frozenset({'3445900'})
        with tempfile.TemporaryDirectory() as tmp_dir:
            # 2002 .dat with trailing space on EMP_F header, PAYANT column, and
            # an all-suppressed second row that should be dropped.
            dat_2002 = os.path.join(tmp_dir, 'EC0200A1.dat')
            with open(dat_2002, 'w', encoding='utf-8') as fp:
                fp.write('GEOTYPE|ST|COUNTY|PLACE|CSA|SECTOR|NAICS2002|OPTAX|'
                         'YEAR|ESTAB|ESTAB_F|RCPTOT|RCPTOT_F|PAYANT|PAYANT_F|'
                         'EMP|EMP_F \n')
                fp.write('05|34|023|45900|408|81|81211|T|2002|6||0|D|0|D|0|b\n')
                fp.write(
                    '05|34|023|45900|408|81|81219|T|2002|0|D|0|S|0|D|0|a\n')

            staging = os.path.join(tmp_dir, 'staging')
            os.makedirs(staging)
            counts = download.normalize_dat_file_to_shards(
                dat_2002, 2002, allowed, staging)
            self.assertEqual(counts['rows_written'], 1)
            self.assertEqual(counts['rows_skipped_no_metrics'], 1)
            with open(os.path.join(staging, 'div2_mid_atlantic__34.csv'),
                      'r',
                      encoding='utf-8') as fp:
                rows = list(csv.DictReader(fp))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['ESTAB'], '6')
            # Flags D, S, and b (after stripping trailing space on EMP_F) are
            # skipped rather than emitting non-numeric observations.
            self.assertEqual(rows[0]['PAYANN'], '')
            self.assertEqual(rows[0]['RCPTOT_RECEIPTS_OR_REVENUE'], '')
            self.assertEqual(rows[0]['EMP'], '')

            # 2007 .dat with latin-1 non-UTF-8 byte in GEOGRAPHY.
            dat_2007 = os.path.join(tmp_dir, 'EC0700A1.dat')
            with open(dat_2007, 'wb') as fp:
                fp.write(
                    ('GEOTYPE|ST|COUNTY|PLACE|CSA|GEOGRAPHY|SECTOR|NAICS2007|'
                     'OPTAX|YEAR|ESTAB|ESTAB_F|RCPTOT|RCPTOT_F|PAYANN|PAYANN_F|'
                     'EMP|EMP_F\n'
                     '01|00|000|00000|000|Hagåtña District, GU|31|327124|99|'
                     '2007|137||1089656||189170||4332|\n').encode('latin-1'))
            counts_2007 = download.normalize_dat_file_to_shards(
                dat_2007, 2007, allowed, staging)
            self.assertEqual(counts_2007['rows_written'], 1)
            with open(os.path.join(staging, 'div9_pacific_and_us__US.csv'),
                      'r',
                      encoding='utf-8') as fp:
                rows_2007 = list(csv.DictReader(fp))
            self.assertEqual(rows_2007[0]['RCPTOT_SHIPMENTS_OR_RECEIPTS'],
                             '1089656')
            self.assertEqual(rows_2007[0]['PAYANN'], '189170')
            self.assertEqual(rows_2007[0]['EMP'], '4332')

    def test_census_division_mapping_and_multi_year_co_location(self):
        self.assertEqual(len(download.CENSUS_DIVISIONS), 9)
        self.assertEqual(set(download.GEO_TO_DIVISION.values()),
                         set(download.CENSUS_DIVISIONS))
        # All 50 states + DC + US + 5 territories (AS, GU, MP, PR, VI) = 57.
        self.assertEqual(len(download.GEO_TO_DIVISION), 57)
        self.assertEqual(download.get_division_for_geo('06'),
                         'div9_pacific_and_us')
        self.assertEqual(download.get_division_for_geo('US'),
                         'div9_pacific_and_us')
        self.assertEqual(download.get_division_for_geo('72'),
                         'div9_pacific_and_us')
        self.assertEqual(download.get_division_for_geo('36'),
                         'div2_mid_atlantic')
        self.assertEqual(download.get_division_for_geo('74'),
                         'div9_pacific_and_us')
        with self.assertRaises(ValueError):
            download.get_division_for_geo('99_bad')

        # Multi-year rows for the same state append into one geographic shard.
        allowed = frozenset({'0600001'})
        with tempfile.TemporaryDirectory() as tmp_dir:
            staging = os.path.join(tmp_dir, 'staging')
            os.makedirs(staging)
            for yr, estab in ((2022, '10'), (2027, '15')):
                dat_path = os.path.join(tmp_dir, f'EC{yr % 100:02d}00BASIC.dat')
                with open(dat_path, 'w', encoding='utf-8') as fp:
                    fp.write(
                        f'GEOTYPE|ST|COUNTY|PLACE|CSA|GEOCOMP|NAICS{yr}|TYPOP|'
                        'TAXSTAT|YEAR|FIRM|FIRM_F|ESTAB|ESTAB_F|RCPTOT|'
                        'RCPTOT_F|PAYANN|PAYANN_F|EMP|EMP_F\n'
                        f'02|06|000|00000|000|00|23|00|00|{yr}|8||{estab}||'
                        '500||90||45|\n')
                download.normalize_dat_file_to_shards(dat_path, yr, allowed,
                                                      staging)
            shard_path = os.path.join(staging, 'div9_pacific_and_us__06.csv')
            self.assertEqual(os.listdir(staging),
                             ['div9_pacific_and_us__06.csv'])
            with open(shard_path, 'r', encoding='utf-8') as fp:
                rows = list(csv.DictReader(fp))
            self.assertEqual([(r['YEAR'], r['ESTAB']) for r in rows],
                             [('2022', '10'), ('2027', '15')])

    @mock.patch.object(download, 'download_file')
    def test_download_and_normalize_nested_zip_and_stale_cleanup(
            self, mock_download_file):
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            shards_dir = os.path.join(tmp_dir, 'shards')
            os.makedirs(shards_dir)
            stale_path = os.path.join(shards_dir, '2017_99.csv')
            with open(stale_path, 'w', encoding='utf-8') as fp:
                fp.write('stale\n')

            places_file = os.path.join(tmp_dir, 'places.txt')
            with open(places_file, 'w', encoding='utf-8') as fp:
                fp.write('0100100\n')

            def _fake_download(url, output_folder, unzip, **_kwargs):
                self.assertTrue(unzip)
                # Build an archive at runtime with nested .dat layout.
                zip_path = os.path.join(output_folder, 'EC2200BASIC.zip')
                with zipfile.ZipFile(zip_path, 'w') as zf:
                    zf.writestr(
                        'nested/EC2200BASIC.dat',
                        'GEOTYPE|ST|COUNTY|PLACE|CSA|GEOCOMP|NAICS2022|TYPOP|'
                        'TAXSTAT|YEAR|FIRM|FIRM_F|ESTAB|ESTAB_F|RCPTOT|'
                        'RCPTOT_F|PAYANN|PAYANN_F|EMP|EMP_F\n'
                        '02|06|000|00000|000|00|23|00|00|2022|100||120||'
                        '50000||9000||450|\n'
                        '02|06|000|00000|000|G0|23|00|00|2022|999||999||'
                        '99999||9999||999|\n',
                    )
                with zipfile.ZipFile(zip_path, 'r') as zf:
                    zf.extractall(output_folder)
                return True

            mock_download_file.side_effect = _fake_download
            published = download.download_and_normalize(
                mode='auto_refresh',
                raw_dir=raw_dir,
                shards_dir=shards_dir,
                places_file=places_file,
                explicit_years=[2022],
            )
            self.assertEqual(len(published), 1)
            self.assertTrue(
                published[0].endswith('div9_pacific_and_us__06.csv'))
            self.assertFalse(os.path.exists(stale_path))
            with open(published[0], 'r', encoding='utf-8') as fp:
                rows = list(csv.DictReader(fp))
            # G0 non-metro state row was filtered out; only 1 row remains.
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['FIRM'], '100')
            self.assertEqual(rows[0]['RCPTOT_RECEIPTS_BILLINGS_OR_SALES'],
                             '50000')

    @mock.patch.object(download, 'download_file', return_value=False)
    def test_download_failure_raises(self, _mock_download_file):
        with tempfile.TemporaryDirectory() as tmp_dir:
            places_file = os.path.join(tmp_dir, 'places.txt')
            with open(places_file, 'w', encoding='utf-8') as fp:
                fp.write('0100100\n')
            with self.assertRaises(RuntimeError):
                download.download_and_normalize(
                    mode='auto_refresh',
                    raw_dir=os.path.join(tmp_dir, 'raw'),
                    shards_dir=os.path.join(tmp_dir, 'shards'),
                    places_file=places_file,
                    explicit_years=[2022],
                )


if __name__ == '__main__':
    unittest.main()
