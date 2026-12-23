# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for CRDC download_script.py."""

import os
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_THIS_DIR, '../..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.crdc_import import download_script


class DownloadScriptTest(unittest.TestCase):
    """Tests CRDC survey year coverage, ZIP filtering, probes, and year column."""

    def test_get_survey_start_years_includes_odd_and_future_years(self):
        self.assertEqual(
            download_script.get_survey_start_years(current_year=2026),
            [2009, 2011, 2013, 2017, 2020, 2021, 2023, 2024, 2025, 2026],
        )
        self.assertEqual(
            download_script.get_survey_start_years(current_year=2027),
            [2009, 2011, 2013, 2017, 2020, 2021, 2023, 2024, 2025, 2026, 2027],
        )
        for skipped in (2015, 2018, 2019, 2022):
            self.assertNotIn(
                skipped,
                download_script.get_survey_start_years(current_year=2026),
            )

    def test_discover_category_files_filters_decoys_and_matches_2021_2023(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sch_dir = os.path.join(tmpdir, '2023-24', 'SCH')
            os.makedirs(sch_dir, exist_ok=True)
            offenses_path = os.path.join(sch_dir, 'Offenses.csv')
            restraints_2024 = os.path.join(sch_dir,
                                           'Restraints and Seclusion.csv')
            restraint_2022 = os.path.join(sch_dir,
                                          'Restraint and Seclusion.csv')
            chronic_path = os.path.join(sch_dir, 'Chronic Absenteeism.xlsx')
            for path in (
                    offenses_path,
                    restraints_2024,
                    restraint_2022,
                    chronic_path,
            ):
                with open(path, 'w', encoding='utf-8') as f:
                    f.write('COMBOKEY\n010000500870\n')

            # Decoys that must be ignored
            macosx_dir = os.path.join(tmpdir, '__MACOSX', 'SCH')
            os.makedirs(macosx_dir, exist_ok=True)
            with open(os.path.join(macosx_dir, '._Offenses.csv'), 'w') as f:
                f.write('ignored')

            with open(os.path.join(sch_dir, '~$Restraint.xlsx'), 'w') as f:
                f.write('ignored')

            lea_dir = os.path.join(tmpdir, '2023-24', 'LEA')
            os.makedirs(lea_dir, exist_ok=True)
            with open(os.path.join(lea_dir, 'Offenses.csv'), 'w') as f:
                f.write('LEAID\n0100005\n')

            with open(os.path.join(sch_dir, 'Offenses_Layout.csv'), 'w') as f:
                f.write('col\n')
            with open(os.path.join(sch_dir, 'Codebook_Restraint.xlsx'),
                      'w') as f:
                f.write('col\n')

            matched = download_script.discover_category_files(tmpdir)
            self.assertEqual(
                matched,
                [
                    ('chronic_absenteeism', chronic_path),
                    ('offenses', offenses_path),
                    ('restraint_and_seclusion', restraint_2022),
                    ('restraint_and_seclusion', restraints_2024),
                ],
            )

    def test_add_year_column_handles_latin1_leading_zeros_and_blanks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, 'offenses.csv')
            raw = ('COMBOKEY,SCH_NAME,SCH_OFFENSE_ATTWOW\n'
                   '010000500870,"Café School",30\n'
                   '010000500871,"Oak High",\n')
            with open(csv_path, 'wb') as f:
                f.write(raw.encode('latin-1'))

            download_script.add_year_column(csv_path, 2024)

            df = pd.read_csv(csv_path, dtype=str, keep_default_na=False)
            self.assertEqual(df['COMBOKEY'].tolist(),
                             ['010000500870', '010000500871'])
            self.assertEqual(df['SCH_NAME'].tolist(),
                             ['Café School', 'Oak High'])
            self.assertEqual(df['SCH_OFFENSE_ATTWOW'].tolist(), ['30', ''])
            self.assertEqual(df['year'].tolist(), ['2024', '2024'])

    def test_add_year_column_handles_xlsx(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = os.path.join(tmpdir, 'chronic.xlsx')
            pd.DataFrame({
                'NCESSCH': ['010000500870'],
                'SCH_ABSENT_WH_M': ['5'],
            }).to_excel(xlsx_path, index=False, engine='openpyxl')

            download_script.add_year_column(xlsx_path, 2014)

            df = pd.read_excel(xlsx_path,
                               dtype=str,
                               keep_default_na=False,
                               engine='openpyxl')
            self.assertEqual(df['year'].tolist(), ['2014'])
            self.assertEqual(df['NCESSCH'].tolist(), ['010000500870'])

    def test_add_year_column_raises_on_empty_or_missing_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            empty_csv = os.path.join(tmpdir, 'empty.csv')
            with open(empty_csv, 'w', encoding='utf-8') as f:
                f.write('COMBOKEY,SCH_NAME\n')

            with self.assertRaisesRegex(ValueError, 'empty'):
                download_script.add_year_column(empty_csv, 2024)

            with self.assertRaises(FileNotFoundError):
                download_script.add_year_column(
                    os.path.join(tmpdir, 'missing.csv'), 2024)

    @mock.patch.object(download_script, 'download_file')
    def test_download_year_archive_skips_optional_soft_404_and_404(
            self, mock_dl):
        session = mock.MagicMock()
        for status_code, headers in (
            (200, {
                'Content-Type': 'text/html; charset=utf-8'
            }),
            (404, {
                'Content-Type': 'text/html'
            }),
            (410, {
                'Content-Type': 'text/html'
            }),
        ):
            head_resp = mock.MagicMock()
            head_resp.status_code = status_code
            head_resp.headers = headers
            session.head.return_value = head_resp

            with tempfile.TemporaryDirectory() as tmpdir:
                ok = download_script.download_year_archive(
                    year_range='2025-26',
                    url=
                    'https://civilrightsdata.ed.gov/assets/ocr/docs/2025-26-crdc-data.zip',
                    temp_output_dir=os.path.join(tmpdir, 'temp_2025-26'),
                    is_required=False,
                    session=session,
                    sleep_fn=lambda _: None,
                )
            self.assertFalse(ok)
        mock_dl.assert_not_called()

    @mock.patch.object(download_script, 'download_file')
    def test_download_year_archive_retries_and_raises_when_required_or_confirmed(
            self, mock_dl):
        mock_dl.return_value = False
        session = mock.MagicMock()
        session.head.return_value = mock.MagicMock(status_code=503, headers={})
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                download_script.download_year_archive(
                    year_range='2023-24',
                    url=
                    'https://civilrightsdata.ed.gov/assets/ocr/docs/2023-24-crdc-data.zip',
                    temp_output_dir=os.path.join(tmpdir, 'temp_2023-24'),
                    is_required=True,
                    session=session,
                    sleep_fn=lambda _: None,
                )
        self.assertEqual(mock_dl.call_count, 3)
        for call in mock_dl.call_args_list:
            self.assertEqual(call.kwargs.get('tries'), 1)

        mock_dl.reset_mock()
        head_resp = mock.MagicMock()
        head_resp.status_code = 200
        head_resp.headers = {'Content-Type': 'application/x-zip-compressed'}
        session.head.return_value = head_resp
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                download_script.download_year_archive(
                    year_range='2025-26',
                    url=
                    'https://civilrightsdata.ed.gov/assets/ocr/docs/2025-26-crdc-data.zip',
                    temp_output_dir=os.path.join(tmpdir, 'temp_2025-26'),
                    is_required=False,
                    session=session,
                    sleep_fn=lambda _: None,
                )
        self.assertEqual(mock_dl.call_count, 3)

    @mock.patch.object(download_script, 'download_file')
    def test_download_year_archive_fails_fast_on_permanent_http_status(
            self, mock_dl):
        mock_dl.return_value = False
        session = mock.MagicMock()
        sleep_calls = []
        for status_code in (403, 404):
            mock_dl.reset_mock()
            sleep_calls.clear()
            session.head.return_value = mock.MagicMock(status_code=status_code,
                                                       headers={})
            with tempfile.TemporaryDirectory() as tmpdir:
                with self.assertRaisesRegex(RuntimeError,
                                            f'Permanent HTTP {status_code}'):
                    download_script.download_year_archive(
                        year_range='2023-24',
                        url=
                        'https://civilrightsdata.ed.gov/assets/ocr/docs/2023-24-crdc-data.zip',
                        temp_output_dir=os.path.join(tmpdir, 'temp_2023-24'),
                        is_required=True,
                        session=session,
                        sleep_fn=sleep_calls.append,
                    )
            self.assertEqual(mock_dl.call_count, 1)
            self.assertEqual(mock_dl.call_args.kwargs.get('tries'), 1)
            self.assertEqual(sleep_calls, [])

    @mock.patch.object(download_script, 'create_http_session')
    @mock.patch.object(download_script, 'download_file')
    def test_run_download_processes_2021_22_and_2023_24_and_cleans_temp(
            self, mock_dl, mock_session_cls):
        session = mock.MagicMock()
        head_404 = mock.MagicMock(status_code=200,
                                  headers={'Content-Type': 'text/html'})
        session.head.return_value = head_404
        mock_session_cls.return_value.__enter__.return_value = session

        def fake_download(url, output_folder, unzip, **kwargs):
            del unzip, kwargs
            sch_dir = os.path.join(output_folder, 'SCH')
            os.makedirs(sch_dir, exist_ok=True)
            if '2023-24' in url:
                pd.DataFrame({
                    'COMBOKEY': ['010000500870'],
                    'SCH_JUST': ['No'],
                    'SCH_OFFENSE_ATTWOW': ['30'],
                }).to_csv(os.path.join(sch_dir, 'Offenses.csv'), index=False)
                pd.DataFrame({
                    'COMBOKEY': ['010000500870'],
                    'SCH_JUST': ['No'],
                    'SCH_RS_NONIDEA_MECH_EL_M': ['2'],
                }).to_csv(
                    os.path.join(sch_dir, 'Restraints and Seclusion.csv'),
                    index=False,
                )
            elif '2021-22' in url:
                pd.DataFrame({
                    'COMBOKEY': ['010000500870'],
                    'JJ': ['No'],
                    'SCH_OFFENSE_ATTWOW': ['12'],
                }).to_csv(os.path.join(sch_dir, 'Offenses.csv'), index=False)
                pd.DataFrame({
                    'COMBOKEY': ['010000500870'],
                    'JJ': ['No'],
                    'SCH_RS_NONIDEA_MECH_EL_M': ['1'],
                }).to_csv(
                    os.path.join(sch_dir, 'Restraint and Seclusion.csv'),
                    index=False,
                )
            else:
                pd.DataFrame({
                    'COMBOKEY': ['010000500870'],
                    'JJ': ['No'],
                    'SCH_OFFENSE_ATTWOW': ['9'],
                }).to_csv(os.path.join(sch_dir, 'Offenses.csv'), index=False)
            return True

        mock_dl.side_effect = fake_download

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = os.path.join(tmpdir, 'input_files')
            written = download_script.run_download(output_directory=out_dir,
                                                   current_year=2025)
            rel_written = sorted(os.path.relpath(p, out_dir) for p in written)
            self.assertIn('offenses/crdc_2021-22_offenses.csv', rel_written)
            self.assertIn('offenses/crdc_2023-24_offenses.csv', rel_written)
            self.assertIn(
                'restraint_and_seclusion/crdc_2021-22_restraint_and_seclusion.csv',
                rel_written,
            )
            self.assertIn(
                'restraint_and_seclusion/crdc_2023-24_restraints_and_seclusion.csv',
                rel_written,
            )

            df_2024 = pd.read_csv(
                os.path.join(out_dir, 'offenses/crdc_2023-24_offenses.csv'),
                dtype=str,
            )
            self.assertEqual(df_2024['year'].tolist(), ['2024'])
            self.assertFalse(
                any(d.startswith('temp_') for d in os.listdir(out_dir)))
            self.assertFalse(
                any('.staging_' in name for name in os.listdir(tmpdir)))

    def test_add_year_column_handles_utf8_sig_and_cleans_temp_on_unsupported_ext(
            self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bom_csv = os.path.join(tmpdir, 'bom_offenses.csv')
            with open(bom_csv, 'w', encoding='utf-8-sig') as f:
                f.write('COMBOKEY,SCH_OFFENSE_RAPE\n010000500870,0\n')

            download_script.add_year_column(bom_csv, 2022)
            df = pd.read_csv(bom_csv, dtype=str, keep_default_na=False)
            self.assertIn('COMBOKEY', df.columns)
            self.assertEqual(df['year'].tolist(), ['2022'])

            bad_path = os.path.join(tmpdir, 'notes.txt')
            with open(bad_path, 'w', encoding='utf-8') as f:
                f.write('hello\n')
            with self.assertRaisesRegex(ValueError,
                                        'Unsupported file extension'):
                download_script.add_year_column(bad_path, 2022)
            self.assertFalse(any(
                '.tmp.' in name for name in os.listdir(tmpdir)))

    @mock.patch.object(download_script, 'download_file')
    def test_download_year_archive_retries_then_succeeds_and_skips_xml_soft_404(
            self, mock_dl):
        session = mock.MagicMock()
        session.head.return_value = mock.MagicMock(status_code=503, headers={})
        sleep_calls = []

        mock_dl.side_effect = [False, True]
        with tempfile.TemporaryDirectory() as tmpdir:
            ok = download_script.download_year_archive(
                year_range='2021-22',
                url=
                'https://civilrightsdata.ed.gov/assets/ocr/docs/2021-22-crdc-data.zip',
                temp_output_dir=os.path.join(tmpdir, 'temp_2021-22'),
                is_required=True,
                session=session,
                sleep_fn=sleep_calls.append,
            )
        self.assertTrue(ok)
        self.assertEqual(mock_dl.call_count, 2)
        self.assertEqual(sleep_calls,
                         [download_script._RETRY_INITIAL_DELAY_SECS])

        mock_dl.reset_mock()
        mock_dl.side_effect = None
        xml_resp = mock.MagicMock(status_code=200,
                                  headers={'Content-Type': 'application/xml'})
        session.head.return_value = xml_resp
        with tempfile.TemporaryDirectory() as tmpdir:
            ok = download_script.download_year_archive(
                year_range='2025-26',
                url=
                'https://civilrightsdata.ed.gov/assets/ocr/docs/2025-26-crdc-data.zip',
                temp_output_dir=os.path.join(tmpdir, 'temp_2025-26'),
                is_required=False,
                session=session,
                sleep_fn=lambda _: None,
            )
        self.assertFalse(ok)
        mock_dl.assert_not_called()

    @mock.patch.object(download_script, 'create_http_session')
    @mock.patch.object(download_script, 'download_file')
    def test_run_download_raises_when_required_or_future_release_has_no_matching_files(
            self, mock_dl, mock_session_cls):
        session = mock.MagicMock()
        session.head.return_value = mock.MagicMock(
            status_code=200,
            headers={'Content-Type': 'application/x-zip-compressed'},
        )
        mock_session_cls.return_value.__enter__.return_value = session

        def fake_download(url, output_folder, unzip, **kwargs):
            del url, unzip, kwargs
            lea_dir = os.path.join(output_folder, 'LEA')
            os.makedirs(lea_dir, exist_ok=True)
            with open(os.path.join(lea_dir, 'Offenses.csv'), 'w') as f:
                f.write('LEAID\n0100005\n')
            return True

        mock_dl.side_effect = fake_download

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = os.path.join(tmpdir, 'input_files')
            with self.assertRaisesRegex(RuntimeError,
                                        'Zero CRDC category files matched'):
                download_script.run_download(output_directory=out_dir,
                                             current_year=2024)
            self.assertFalse(os.path.exists(out_dir))
            self.assertFalse(
                any('.staging_' in name for name in os.listdir(tmpdir)))

        # Also fail when a confirmed future archive (2025-26) extracts zero matched files.
        def fake_future_empty(url, output_folder, unzip, **kwargs):
            del unzip, kwargs
            if '2025-26' in url:
                renamed = os.path.join(output_folder, 'SCH')
                os.makedirs(renamed, exist_ok=True)
                with open(os.path.join(renamed, 'Renamed_Table.csv'), 'w') as f:
                    f.write('COMBOKEY\n010000500870\n')
                return True
            sch_dir = os.path.join(output_folder, 'SCH')
            os.makedirs(sch_dir, exist_ok=True)
            pd.DataFrame({
                'COMBOKEY': ['010000500870'],
                'JJ': ['No'],
                'SCH_OFFENSE_ATTWOW': ['9'],
            }).to_csv(os.path.join(sch_dir, 'Offenses.csv'), index=False)
            return True

        mock_dl.side_effect = fake_future_empty
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = os.path.join(tmpdir, 'input_files')
            with self.assertRaisesRegex(RuntimeError, '2025-26'):
                download_script.run_download(output_directory=out_dir,
                                             current_year=2026)
            self.assertFalse(os.path.exists(out_dir))
            self.assertFalse(
                any('.staging_' in name for name in os.listdir(tmpdir)))

    @mock.patch.object(download_script, 'create_http_session')
    @mock.patch.object(download_script, 'download_file')
    def test_run_download_disambiguates_collisions_and_preserves_existing_on_failure(
            self, mock_dl, mock_session_cls):
        session = mock.MagicMock()
        session.head.return_value = mock.MagicMock(
            status_code=200, headers={'Content-Type': 'text/html'})
        mock_session_cls.return_value.__enter__.return_value = session

        def fake_collision_download(url, output_folder, unzip, **kwargs):
            del unzip, kwargs
            if '2023-24' in url:
                for sub in ('PartA', 'PartB'):
                    d = os.path.join(output_folder, sub)
                    os.makedirs(d, exist_ok=True)
                    pd.DataFrame({
                        'COMBOKEY': ['010000500870'],
                        'SCH_JUST': ['No'],
                        'SCH_OFFENSE_ATTWOW': ['30'],
                    }).to_csv(os.path.join(d, 'Offenses.csv'), index=False)
            else:
                d = os.path.join(output_folder, 'SCH')
                os.makedirs(d, exist_ok=True)
                pd.DataFrame({
                    'COMBOKEY': ['010000500870'],
                    'JJ': ['No'],
                    'SCH_OFFENSE_ATTWOW': ['9'],
                }).to_csv(os.path.join(d, 'Offenses.csv'), index=False)
            return True

        mock_dl.side_effect = fake_collision_download

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = os.path.join(tmpdir, 'input_files')
            written = download_script.run_download(output_directory=out_dir,
                                                   current_year=2024)
            offenses_2024 = sorted(
                os.path.basename(p) for p in written if '2023-24' in p)
            self.assertEqual(
                offenses_2024,
                [
                    'crdc_2023-24_offenses.csv',
                    'crdc_2023-24_partb_offenses.csv',
                ],
            )

            # A subsequent failed run must leave the existing output_directory intact.
            sentinel = os.path.join(out_dir, 'sentinel.txt')
            with open(sentinel, 'w', encoding='utf-8') as f:
                f.write('keep-me')

            def fake_bad_csv(url, output_folder, unzip, **kwargs):
                del url, unzip, kwargs
                d = os.path.join(output_folder, 'SCH')
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, 'Offenses.csv'), 'w') as f:
                    f.write(
                        'COMBOKEY,SCH_OFFENSE_RAPE\n')  # empty -> ValueError
                return True

            mock_dl.side_effect = fake_bad_csv
            with self.assertRaisesRegex(ValueError, 'empty'):
                download_script.run_download(output_directory=out_dir,
                                             current_year=2024)
            self.assertTrue(os.path.exists(sentinel))
            self.assertFalse(
                any('.staging_' in name for name in os.listdir(tmpdir)))


if __name__ == '__main__':
    unittest.main()
