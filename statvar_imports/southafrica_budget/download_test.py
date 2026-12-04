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
"""Unit tests for statvar_imports/southafrica_budget/download.py."""

import csv
import io
import os
import tempfile
import unittest
from unittest import mock
import zipfile

from statvar_imports.southafrica_budget import download


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    """Builds an in-memory ZIP archive from ``{member_path: content}``."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


class DownloadTest(unittest.TestCase):

    def test_is_exchange_revenue_layout_classic(self):
        rows = [
            ['description', 'JHB', 'Finance', 'Total'],
            ['rthousand', '2023', "r'000", "r'000"],
            ['revenuebysource', '', '', ''],
            ['', 'PropertyRates', '100', '100'],
            ['', 'ServiceChargesElectricityRevenue', '200', '200'],
            ['expenditurebytype', '', '', ''],
            ['', 'EmployeeRelatedCosts', '50', '50'],
        ]
        self.assertFalse(download.is_exchange_revenue_layout(rows))

    def test_is_exchange_revenue_layout_by_expenditure_header(self):
        rows = [
            ['description', 'Cape Town', 'Finance', 'Total'],
            ['revenuebysource', '', '', ''],
            ['', 'ServiceChargesElectricityRevenue', '200', '200'],
            ['', 'PropertyRates', '100', '100'],
            ['expenditure', '', '', ''],
            ['', 'EmployeeRelatedCosts', '50', '50'],
        ]
        self.assertTrue(download.is_exchange_revenue_layout(rows))

    def test_is_exchange_revenue_layout_by_marker_row(self):
        rows = [
            ['description', 'Buffalo', 'Finance', 'Total'],
            ['revenuebysource', '', '', ''],
            ['', 'ExchangeInterest', '10', '10'],
            ['', 'PropertyRates', '100', '100'],
        ]
        self.assertTrue(download.is_exchange_revenue_layout(rows))

    def test_is_exchange_revenue_layout_by_property_rates_offset(self):
        rows = [
            ['description', 'Buffalo', 'Finance', 'Total'],
            ['revenuebysource', '', '', ''],
            ['', 'ServiceChargesElectricityRevenue', '200', '200'],
            ['', 'PropertyRates', '100', '100'],
        ]
        self.assertTrue(download.is_exchange_revenue_layout(rows))

    def test_transform_classic_layout_and_stray_banner_zeros(self):
        rows = [
            ['description', 'Cape Town', 'Finance', 'Total'],
            ['rthousand', '2021', "r'000", "r'000"],
            ['', '', '', ''],  # Blank line must be skipped.
            ['revenuebysource', '', '', ''],
            ['', 'PropertyRates', '100'],  # Short row padded with ''.
            ['', 'DividendsReceived', '', '#value!'],
            ['', 'TransfersAndSubsidies', '30', '30'],
            # Stray Excel zeros on section banner row must be dropped so they
            # never collide with TotalExpenditureTest.
            ['expenditurebytype', '', '0', '0'],
            ['', 'EmployeeRelatedCosts', '40', '40'],
            ['', 'TransfersAndSubsidies', '15', '15'],
            ['', 'TotalExpenditureTest', '55', '55'],
            ['', 'TransfersAndSubsidiesCapitalNatProvDist', '5', '5'],
        ]
        transformed = download.transform_csv_rows(rows,
                                                  '2021',
                                                  source_label='Cape Town/2021')
        self.assertEqual(
            transformed,
            [
                ['description', 'Cape Town', 'Finance', 'Total', 'Year'],
                ['', 'PropertyRates', '100', '', '2021'],
                ['', 'DividendsReceived', '', '#value!', '2021'],
                [
                    '', 'revenuebysource_TransfersAndSubsidies', '30', '30',
                    '2021'
                ],
                ['', 'EmployeeRelatedCosts', '40', '40', '2021'],
                [
                    '', 'expenditurebytype_TransfersAndSubsidies', '15', '15',
                    '2021'
                ],
                ['', 'TotalExpenditureTest', '55', '55', '2021'],
                [
                    '', 'TransfersAndSubsidiesCapitalNatProvDist', '5', '5',
                    '2021'
                ],
            ],
        )

    def test_transform_johannesburg_2023_keeps_classic_layout(self):
        rows = [
            ['description', 'JHB', 'Finance', 'Total'],
            ['rthousand', '2023', "r'000", "r'000"],
            ['revenuebysource', '', '', ''],
            ['', 'PropertyRates', '500', '500'],
            ['', 'TransfersAndSubsidies', '60', '60'],
            ['expenditurebytype', '', '', ''],
            ['', 'TransfersAndSubsidies', '20', '20'],
        ]
        transformed = download.transform_csv_rows(
            rows, '2023', source_label='Johannesburg/2023')
        self.assertEqual(transformed[1][1], 'PropertyRates')
        self.assertEqual(transformed[2][1],
                         'revenuebysource_TransfersAndSubsidies')
        self.assertEqual(transformed[3][1],
                         'expenditurebytype_TransfersAndSubsidies')

    def test_transform_exchange_layout_prefixes_and_duplicates(self):
        rows = [
            ['description', 'Mangaung', 'Finance', 'Total'],
            ['rthousand', '2023', "r'000", "r'000"],
            ['revenuebysource', '', '', ''],
            ['', 'ServiceChargesElectricityRevenue', '10', '10'],
            ['', 'ServiceChargesOther', '2', '2'],
            ['', 'ExchangeInterest', '3', '3'],
            ['', 'OperationalRevenue', '4', '4'],
            ['', 'PropertyRates', '100', '100'],
            ['', 'TransfersAndSubsidies', '20', '20'],
            # Mangaung 2023 repeats ExchangeInterest and OperationalRevenue in
            # the non-exchange block after PropertyRates.
            ['', 'ExchangeInterest', '5', '5'],
            ['', 'OperationalRevenue', '6', '6'],
            [
                '', 'TotalRevenueExcludingCapitalTransfersAndContributions',
                '150', '150'
            ],
            ['expenditure', '', '', ''],
            ['', 'ExchangeInterest', '7', '7'],
            ['', 'TransfersAndSubsidies', '8', '8'],
            ['', 'OperationalCosts', '9', '9'],
        ]
        transformed = download.transform_csv_rows(rows,
                                                  '2023',
                                                  source_label='Mangaung/2023')
        keys = [r[1] for r in transformed[1:]]
        self.assertEqual(
            keys,
            [
                'exchangerevenue_ServiceChargesElectricityRevenue',
                'exchangerevenue_ServiceChargesOther',
                'exchangerevenue_ExchangeInterest',
                'exchangerevenue_OperationalRevenue',
                'nonexchangerevenue_PropertyRates',
                'nonexchangerevenue_TransfersAndSubsidies',
                'nonexchangerevenue_ExchangeInterest',
                'nonexchangerevenue_OperationalRevenue',
                'nonexchangerevenue_TotalRevenueExcludingCapitalTransfersAndContributions',
                'ExchangeInterest',
                'expenditurebytype_TransfersAndSubsidies',
                'OperationalCosts',
            ],
        )

    def test_transform_exchange_layout_missing_property_rates_errors(self):
        missing_at_expenditure = [
            ['description', 'Cape Town', 'Finance', 'Total'],
            ['revenuebysource', '', '', ''],
            ['', 'ServiceChargesElectricityRevenue', '10', '10'],
            ['expenditure', '', '', ''],
            ['', 'EmployeeRelatedCosts', '5', '5'],
        ]
        with self.assertRaisesRegex(ValueError,
                                    'without finding PropertyRates'):
            download.transform_csv_rows(missing_at_expenditure, '2023')

        non_exchange_before_rates = [
            ['description', 'Cape Town', 'Finance', 'Total'],
            ['revenuebysource', '', '', ''],
            ['', 'FuelLevy', '10', '10'],
            ['', 'PropertyRates', '20', '20'],
        ]
        with self.assertRaisesRegex(ValueError,
                                    'appeared before PropertyRates'):
            download.transform_csv_rows(non_exchange_before_rates, '2023')

    def test_transform_tshwane_2023_col0_totalexpenditure(self):
        rows = [
            ['description', 'Tshwane', 'Finance', 'Total'],
            ['rthousand', '2023', "r'000", "r'000"],
            ['revenuebysource', '', '', ''],
            ['', 'ServiceChargesElectricityRevenue', '10', '10'],
            ['', 'PropertyRates', '20', '20'],
            ['expenditure', '', '', ''],
            ['', 'EmployeeRelatedCosts', '30', '30'],
            ['totalexpenditure', '', '30', '30'],
            ['', 'TransfersAndSubsidiesCapital', '5', '5'],
            ['', 'TransfersAndSubsidiesCapitalInKindAll', '0', '0'],
            [
                '', 'SurplusOrDeficitAfterCapitalTransfersAndContributions',
                '5', '5'
            ],
        ]
        transformed = download.transform_csv_rows(rows,
                                                  '2023',
                                                  source_label='Tshwane/2023')
        self.assertEqual(transformed[4],
                         ['', 'totalexpenditure', '30', '30', '2023'])
        self.assertEqual(transformed[5][1], 'TransfersAndSubsidiesCapital')
        self.assertEqual(transformed[6][1],
                         'TransfersAndSubsidiesCapitalInKindAll')
        self.assertEqual(
            transformed[7][1],
            'SurplusOrDeficitAfterCapitalTransfersAndContributions')

        # Preserves col1 when both col0='totalexpenditure' and col1 are set.
        both_set = [
            ['description', 'Tshwane', 'Finance', 'Total'],
            ['expenditurebytype', '', '', ''],
            ['totalexpenditure', 'TotalExpenditureTest', '30', '30'],
        ]
        transformed_both = download.transform_csv_rows(both_set, '2023')
        self.assertEqual(transformed_both[1],
                         ['', 'TotalExpenditureTest', '30', '30', '2023'])

    def test_transform_buffalo_2018_legacy_licence_and_permit(self):
        buffalo_rows = [
            ['description', 'Buffalo', 'Finance', 'Total'],
            ['revenuebysource', '', '', ''],
            ['', 'LicencesAndPermits', '10', '10'],
        ]
        # Buffalo 2018 retains its legacy singular LicenceAndPermit key.
        b2018 = download.transform_csv_rows(buffalo_rows,
                                            '2018',
                                            source_label='Buffalo City/2018')
        self.assertEqual(
            b2018[1],
            ['', 'legacy_buffalo2018_LicenceAndPermit', '10', '10', '2018'])

        # Buffalo 2019 keeps standard plural LicencesAndPermits.
        b2019 = download.transform_csv_rows(buffalo_rows,
                                            '2019',
                                            source_label='Buffalo City/2019')
        self.assertEqual(b2019[1],
                         ['', 'LicencesAndPermits', '10', '10', '2019'])

        # Other metros in 2018 keep standard plural LicencesAndPermits.
        ct_rows = [
            ['description', 'Cape Town', 'Finance', 'Total'],
            ['revenuebysource', '', '', ''],
            ['', 'LicencesAndPermits', '10', '10'],
        ]
        ct2018 = download.transform_csv_rows(ct_rows,
                                             '2018',
                                             source_label='Cape Town/2018')
        self.assertEqual(ct2018[1],
                         ['', 'LicencesAndPermits', '10', '10', '2018'])

    def test_transform_has_year_col_normalizes_and_validates(self):
        rows = [
            ['description', 'Buffalo', 'Total', 'year'],
            ['revenuebysource', '', '', ''],
            ['', 'PropertyRates', '42', ''],
            ['', 'AgencyServices', '10', '2024'],
        ]
        transformed = download.transform_csv_rows(rows, '2024')
        self.assertEqual(transformed[0],
                         ['description', 'Buffalo', 'Total', 'Year'])
        self.assertEqual(transformed[1], ['', 'PropertyRates', '42', '2024'])
        self.assertEqual(transformed[2], ['', 'AgencyServices', '10', '2024'])

        with self.assertRaisesRegex(ValueError, 'at least 4 columns'):
            download.transform_csv_rows([['description', 'Buffalo', 'year']],
                                        '2024')

        bad_cell = [
            ['description', 'Buffalo', 'Total', 'Year'],
            ['', 'PropertyRates', '42', 'not-a-year'],
        ]
        with self.assertRaisesRegex(ValueError, 'Invalid year value'):
            download.transform_csv_rows(bad_cell, '2024')

    def test_transform_banner_and_scale_guards(self):
        bad_scale = [
            ['description', 'Buffalo', 'Total'],
            ['rthousand', '2023', "r'000000"],
        ]
        with self.assertRaisesRegex(ValueError, 'Unexpected scale marker'):
            download.transform_csv_rows(bad_scale, '2023')

        unknown_col0 = [
            ['description', 'Buffalo', 'Total'],
            ['rmillion', '2023', '10'],
        ]
        with self.assertRaisesRegex(ValueError, 'Unrecognized section'):
            download.transform_csv_rows(unknown_col0, '2023')

        banner_with_col1 = [
            ['description', 'Buffalo', 'Total'],
            ['revenuebysource', 'PropertyRates', '10'],
        ]
        with self.assertRaisesRegex(ValueError, 'Unexpected row key'):
            download.transform_csv_rows(banner_with_col1, '2023')

        banner_nonzero = [
            ['description', 'Buffalo', 'Total'],
            ['expenditurebytype', '', '999'],
        ]
        with self.assertRaisesRegex(ValueError, 'Unexpected non-zero values'):
            download.transform_csv_rows(banner_nonzero, '2023')

    def test_transform_future_year_supported(self):
        rows = [
            ['description', 'Buffalo', 'Finance', 'Total'],
            ['revenuebysource', '', '', ''],
            ['', 'PropertyRates', '42', '42'],
        ]
        transformed = download.transform_csv_rows(rows, '2027')
        self.assertEqual(transformed[1],
                         ['', 'PropertyRates', '42', '42', '2027'])

    def test_transform_validation_errors(self):
        for bad_year in ('23', '2023\n', '\u0662\u0660\u0662\u0663'):
            with self.assertRaisesRegex(ValueError, 'Invalid 4-digit year'):
                download.transform_csv_rows([['a', 'b', 'c']], bad_year)
        with self.assertRaisesRegex(ValueError, 'Empty CSV'):
            download.transform_csv_rows([], '2023')
        with self.assertRaisesRegex(ValueError, 'at least 3 columns'):
            download.transform_csv_rows([['description', 'Buffalo']], '2023')
        with self.assertRaisesRegex(ValueError, 'Missing metro name'):
            download.transform_csv_rows([['description', '', 'Total']], '2023')
        with self.assertRaisesRegex(ValueError, 'exceeding header width'):
            download.transform_csv_rows(
                [['description', 'Buffalo', 'Total'],
                 ['', 'PropertyRates', '1', 'extra']],
                '2023',
            )

    def test_extract_budget_csvs_skips_xlsx_nested_and_backup_paths(self):
        archive = _make_zip_bytes({
            'repo-master/README.md':
                b'# readme',
            'repo-master/backup/data/budget data/csv/Cape Town/2018.csv':
                b'description,Cape Town,Total\n',
            'repo-master/data/budget data/csv/Buffalo City/2019.xlsx':
                b'binary-xlsx',
            'repo-master/data/budget data/csv/Buffalo City/sub/2019.csv':
                b'description,Buffalo,Total\n',
            'repo-master/data/budget data/csv/Buffalo City/2019.csv':
                b'description,Buffalo,Total\n',
            'repo-master/data/budget data/csv/Cape Town/2027.csv':
                b'description,Cape Town,Total\n',
        })
        entries = download.extract_budget_csvs(archive)
        self.assertEqual([(c, y) for c, y, _ in entries],
                         [('Buffalo City', '2019'), ('Cape Town', '2027')])

    def test_extract_budget_csvs_rejects_unsafe_paths_and_duplicates(self):
        empty_archive = _make_zip_bytes({'repo-master/README.md': b'x'})
        with self.assertRaisesRegex(ValueError, 'No CSV files found'):
            download.extract_budget_csvs(empty_archive)

        bad_name = _make_zip_bytes({
            'repo-master/data/budget data/csv/Buffalo City/summary.csv':
                b'description,Buffalo,Total\n',
        })
        with self.assertRaisesRegex(ValueError, 'non-year CSV filename'):
            download.extract_budget_csvs(bad_name)

        newline_year = _make_zip_bytes({
            'repo-master/data/budget data/csv/Buffalo City/2023\n.csv':
                b'description,Buffalo,Total\n',
        })
        with self.assertRaisesRegex(ValueError, 'non-year CSV filename'):
            download.extract_budget_csvs(newline_year)

        backslash = _make_zip_bytes({
            'repo-master/data/budget data/csv/..\\evil/2023.csv':
                b'description,Buffalo,Total\n',
        })
        with self.assertRaisesRegex(ValueError, 'Backslash path separator'):
            download.extract_budget_csvs(backslash)

        hidden_dir = _make_zip_bytes({
            'repo-master/data/budget data/csv/.hidden/2023.csv':
                b'description,Buffalo,Total\n',
        })
        with self.assertRaisesRegex(ValueError, 'Unsafe or hidden city'):
            download.extract_budget_csvs(hidden_dir)

        dup_case = _make_zip_bytes({
            'repo-master/data/budget data/csv/Buffalo City/2023.csv':
                b'description,Buffalo,Total\n',
            'repo-master/data/budget data/csv/Buffalo City/2023.CSV':
                b'description,Buffalo,Total\n',
        })
        with self.assertRaisesRegex(ValueError, 'Duplicate CSV entry'):
            download.extract_budget_csvs(dup_case)

    def test_redact_url_for_logging(self):
        base, params = download._redact_url_for_logging(
            'https://user:secret@example.com:8443/path/a.zip?token=abc&ref=main#frag'
        )
        self.assertEqual(base, 'https://example.com:8443/path/a.zip')
        self.assertEqual(params, {'token': '<redacted>', 'ref': '<redacted>'})

    @mock.patch.object(download.download_util, 'request_url')
    def test_download_archive_bytes_success_and_error_paths(self, mock_req):
        valid_zip = _make_zip_bytes({'a.txt': b'hello'})
        mock_req.return_value = valid_zip
        result = download.download_archive_bytes('https://example.com/a.zip',
                                                 timeout=10,
                                                 retries=2,
                                                 retry_secs=1)
        self.assertEqual(result, valid_zip)
        mock_req.assert_called_once_with(
            url='https://example.com/a.zip',
            method='GET',
            output='bytes',
            timeout=10,
            retries=2,
            retry_secs=1,
            use_cache=False,
        )

        for bad_response in (None, b'', 'not-bytes'):
            mock_req.return_value = bad_response
            with self.assertRaisesRegex(RuntimeError, 'Failed to download ZIP'):
                download.download_archive_bytes('https://example.com/a.zip')

        # Soft-404 HTML response -> must raise RuntimeError.
        mock_req.return_value = b'<html><body>404 Not Found</body></html>'
        with self.assertRaisesRegex(RuntimeError, 'not a valid ZIP archive'):
            download.download_archive_bytes('https://example.com/a.zip')

    @mock.patch.object(download, 'download_archive_bytes')
    def test_download_and_process_writes_raw_bom_and_prunes_stale(
            self, mock_dl):
        raw_csv = ('\ufeffdescription,Buffalo,Finance,Total\r'
                   "rthousand,2018,r'000,r'000\r"
                   'revenuebysource,,,\r'
                   ',PropertyRates,10,10\r').encode('utf-8')
        mock_dl.return_value = _make_zip_bytes({
            'data-commons-data-master/data/budget data/csv/Buffalo City/2018.csv':
                raw_csv,
            'data-commons-data-master/data/budget data/csv/Buffalo City/2019.xlsx':
                b'ignored',
        })
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = os.path.join(tmpdir, 'raw_files')
            out_dir = os.path.join(tmpdir, 'input_files')
            # Seed stale files in both raw_dir and out_dir to verify cleanup.
            stale_raw_dir = os.path.join(raw_dir, 'OldCity')
            stale_out_dir = os.path.join(out_dir, 'OldCity')
            os.makedirs(stale_raw_dir)
            os.makedirs(stale_out_dir)
            for stale_file in (os.path.join(stale_raw_dir, '2017.csv'),
                               os.path.join(stale_out_dir, '2017.csv')):
                with open(stale_file, 'w', encoding='utf-8') as fp:
                    fp.write('stale\n')

            count = download.download_and_process(
                archive_url='https://example.com/archive.zip',
                raw_dir=raw_dir,
                output_dir=out_dir,
            )
            self.assertEqual(count, 1)
            self.assertFalse(os.path.exists(stale_raw_dir))
            self.assertFalse(os.path.exists(stale_out_dir))

            # Raw CSV preserved byte-for-byte (including UTF-8 BOM & CR).
            raw_out = os.path.join(raw_dir, 'Buffalo City', '2018.csv')
            with open(raw_out, 'rb') as fp:
                self.assertEqual(fp.read(), raw_csv)

            # Preprocessed CSV has Year column and omits banner rows.
            proc_out = os.path.join(out_dir, 'Buffalo City', '2018.csv')
            with open(proc_out, newline='', encoding='utf-8') as fp:
                parsed = list(csv.reader(fp))
            self.assertEqual(
                parsed,
                [
                    ['description', 'Buffalo', 'Finance', 'Total', 'Year'],
                    ['', 'PropertyRates', '10', '10', '2018'],
                ],
            )

    def test_prune_stale_csvs_preserves_root_with_trailing_slash(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            nested = os.path.join(tmpdir, 'OldCity')
            os.makedirs(nested)
            stale_file = os.path.join(nested, '2017.csv')
            with open(stale_file, 'w', encoding='utf-8') as fp:
                fp.write('x\n')
            removed = download._prune_stale_csvs(tmpdir + os.sep, set())
            self.assertEqual(removed, 1)
            self.assertTrue(os.path.isdir(tmpdir))
            self.assertFalse(os.path.exists(nested))

    @mock.patch.object(download, 'download_archive_bytes')
    def test_download_and_process_errors_include_context_and_stay_atomic(
            self, mock_dl):
        mock_dl.return_value = _make_zip_bytes({
            'data-commons-data-master/data/budget data/csv/Buffalo City/2018.csv':
                b'description,Buffalo,Total\n,PropertyRates,10\n',
            'data-commons-data-master/data/budget data/csv/Cape Town/2018.csv':
                b'\xff\xfeinvalid-utf8',
        })
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = os.path.join(tmpdir, 'raw_files')
            out_dir = os.path.join(tmpdir, 'input_files')
            with self.assertRaisesRegex(ValueError,
                                        'Failed decoding Cape Town/2018.csv'):
                download.download_and_process(
                    archive_url='https://example.com/archive.zip',
                    raw_dir=raw_dir,
                    output_dir=out_dir,
                )
            self.assertFalse(os.path.exists(raw_dir))
            self.assertFalse(os.path.exists(out_dir))

    def test_checked_in_raw_fixtures_match_preprocessed_inputs(self):
        test_data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     'test_data')
        cases = [
            ('raw_buffalo_2018.csv', '2018', 'classic_input.csv'),
            ('raw_capetown_2023.csv', '2023', 'exchange_2023_input.csv'),
            ('raw_tshwane_2023.csv', '2023', 'tshwane_2023_input.csv'),
        ]
        for raw_name, year, expected_name in cases:
            with self.subTest(raw=raw_name, expected=expected_name):
                with open(os.path.join(test_data_dir, raw_name),
                          newline='',
                          encoding='utf-8-sig') as fp:
                    raw_rows = list(csv.reader(fp))
                with open(os.path.join(test_data_dir, expected_name),
                          newline='',
                          encoding='utf-8') as fp:
                    expected_rows = list(csv.reader(fp))
                actual_rows = download.transform_csv_rows(raw_rows,
                                                          year,
                                                          source_label=raw_name)
                self.assertEqual(actual_rows, expected_rows)


if __name__ == '__main__':
    unittest.main()
