# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for USA_DOL_Wages preprocess.py."""

import csv
from pathlib import Path
import tempfile
import unittest

from statvar_imports.usa_dol.minimum_wage import preprocess

_TEST_DATA_DIR = Path(__file__).resolve().parent / 'test_data'


class PreprocessTest(unittest.TestCase):

    def test_clean_wage_value_strips_dollar_and_footnotes(self):
        self.assertEqual(preprocess.clean_wage_value('$17.50'), '17.50')
        self.assertEqual(preprocess.clean_wage_value('$5.15'), '5.15')
        self.assertEqual(preprocess.clean_wage_value('10.85(g)'), '10.85')
        self.assertEqual(preprocess.clean_wage_value('14.00[c]'), '14.00')
        self.assertEqual(preprocess.clean_wage_value('5.15(d)'), '5.15')
        self.assertEqual(preprocess.clean_wage_value('10.50(j)'), '10.50')
        self.assertEqual(preprocess.clean_wage_value('4.65(g, j)'), '4.65')
        self.assertEqual(preprocess.clean_wage_value('16.00'), '16.00')

    def test_clean_wage_value_preserves_ranges_and_placeholders(self):
        self.assertEqual(preprocess.clean_wage_value('...'), '...')
        self.assertEqual(preprocess.clean_wage_value('NA'), 'NA')
        self.assertEqual(preprocess.clean_wage_value('$1.15 & $1.60'),
                         '$1.15 & $1.60')
        self.assertEqual(preprocess.clean_wage_value('2.00-7.25(g)'),
                         '2.00-7.25(g)')
        self.assertEqual(preprocess.clean_wage_value('4..65(g,,j)'),
                         '4..65(g,,j)')
        self.assertEqual(preprocess.clean_wage_value('1.25`'), '1.25`')
        self.assertEqual(preprocess.clean_wage_value(''), '')
        self.assertEqual(preprocess.clean_wage_value(None), '')
        self.assertEqual(preprocess.clean_wage_value(float('nan')), '')

    def test_parse_history_html_cleans_and_transposes(self):
        html = (_TEST_DATA_DIR /
                'history_fixture.html').read_text(encoding='utf-8')
        df = preprocess.parse_history_html(html)

        self.assertEqual(list(df.index), ['1968 (a)', '1972', '2023', '2024'])
        self.assertEqual(df.columns[0], 'Federal (FLSA)')
        self.assertEqual(df.loc['1972', 'Federal (FLSA)'], '1.60')
        self.assertEqual(df.loc['1968 (a)', 'Federal (FLSA)'], '$1.15 & $1.60')
        self.assertEqual(df.loc['1968 (a)', 'California'], '1.65')
        self.assertEqual(df.loc['2024', 'District of Columbia'], '17.50')
        self.assertEqual(df.loc['2024', 'Georgia'], '5.15')
        self.assertEqual(df.loc['2024', 'Minnesota'], '10.85')
        self.assertEqual(df.loc['2024', 'U.S. Virgin Islands'], '10.50')
        self.assertEqual(df.loc['2024', 'Alabama'], '...')

    def test_parse_history_html_outer_join_preserves_partial_jurisdictions(
            self):
        html = """
        <html><body>
        <table>
          <tr><th>State or other<br/>jurisdiction</th><th>2023</th></tr>
          <tr><td>Federal (FLSA)</td><td>7.25</td></tr>
          <tr><td>Washington</td><td>15.74</td></tr>
          <tr><td>California</td><td>15.50</td></tr>
          <tr><td>Guam</td><td>9.25</td></tr>
        </table>
        <table>
          <tr><th>State or other<br/>jurisdiction</th><th>2024</th></tr>
          <tr><td>Federal (FLSA)</td><td>7.25</td></tr>
          <tr><td>California</td><td>16.00</td></tr>
          <tr><td>Alabama</td><td>...</td></tr>
          <tr><td>MP</td><td>7.25</td></tr>
        </table>
        </body></html>
        """
        df = preprocess.parse_history_html(html)

        # Explicitly non-alphabetical order: verifies outer merge preserves
        # first-seen DOL jurisdiction order rather than sorting lexicographically.
        self.assertEqual(
            list(df.columns),
            [
                'Federal (FLSA)',
                'Washington',
                'California',
                'Guam',
                'Alabama',
                'MP',
            ],
        )
        self.assertEqual(df.loc['2023', 'Federal (FLSA)'], '7.25')
        self.assertEqual(df.loc['2024', 'Federal (FLSA)'], '7.25')
        self.assertEqual(df.loc['2023', 'Washington'], '15.74')
        self.assertEqual(df.loc['2024', 'Washington'], '...')
        self.assertEqual(df.loc['2023', 'California'], '15.50')
        self.assertEqual(df.loc['2024', 'California'], '16.00')
        self.assertEqual(df.loc['2023', 'Guam'], '9.25')
        self.assertEqual(df.loc['2024', 'Guam'], '...')
        self.assertEqual(df.loc['2023', 'Alabama'], '...')
        self.assertEqual(df.loc['2024', 'Alabama'], '...')
        self.assertEqual(df.loc['2023', 'MP'], '...')
        self.assertEqual(df.loc['2024', 'MP'], '7.25')

    def test_parse_state_minimum_wage_html_handles_all_rate_rules(self):
        html = (_TEST_DATA_DIR /
                'state_minimum_wage_fixture.html').read_text(encoding='utf-8')
        year, rates = preprocess.parse_state_minimum_wage_html(
            html, min_expected_rates=10)

        self.assertEqual(year, 2026)
        self.assertEqual(rates['Federal (FLSA)'], '7.25')
        self.assertEqual(rates['Alabama'], '...')
        self.assertEqual(rates['AS'], '...')
        self.assertEqual(rates['California'], '16.90')
        self.assertEqual(rates['District of Columbia'], '18.40')
        self.assertEqual(rates['Georgia'], '5.15')
        self.assertEqual(rates['Guam'], '9.25')
        self.assertEqual(rates['Minnesota'], '11.41')
        self.assertEqual(rates['New Jersey'], '15.92')
        self.assertEqual(rates['New York'], '16.00')
        self.assertEqual(rates['MP'], '7.25')
        self.assertEqual(rates['Ohio'], '11.00')
        self.assertEqual(rates['Oregon'], '15.55')
        self.assertEqual(rates['Puerto Rico'], '10.50')
        self.assertEqual(rates['U.S. Virgin Islands'], '10.50')
        self.assertEqual(rates['Washington'], '17.13')
        self.assertEqual(rates['Wyoming'], '5.15')

    def test_parse_state_minimum_wage_html_fails_when_too_few_rates(self):
        html = (_TEST_DATA_DIR /
                'state_minimum_wage_fixture.html').read_text(encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Parsed only'):
            preprocess.parse_state_minimum_wage_html(html,
                                                     min_expected_rates=40)

    def test_merge_preserves_2026_snapshot_on_2027_rollover(self):
        hist_html = (_TEST_DATA_DIR /
                     'history_fixture.html').read_text(encoding='utf-8')
        history_df = preprocess.parse_history_html(hist_html)
        snapshots = {
            2026: {
                'Federal (FLSA)': '7.25',
                'California': '16.90',
                'Washington': '17.13',
                'MP': '7.25',
            }
        }
        live_2027 = {
            'Federal (FLSA)': '7.25',
            'California': '17.50',
            'Washington': '17.60',
            'MP': '7.25',
        }
        merged = preprocess.merge_datasets(
            history_df=history_df,
            live_year=2027,
            live_rates=live_2027,
            snapshot_rows=snapshots,
        )

        self.assertEqual(list(merged.index),
                         ['1968 (a)', '1972', '2023', '2024', '2026', '2027'])
        self.assertEqual(merged.loc['2026', 'California'], '16.90')
        self.assertEqual(merged.loc['2027', 'California'], '17.50')
        self.assertEqual(merged.loc['2024', 'MP'], '...')
        self.assertEqual(merged.loc['2026', 'MP'], '7.25')

    def test_merge_prefers_history_over_live_and_snapshot(self):
        hist_html = (_TEST_DATA_DIR /
                     'history_fixture.html').read_text(encoding='utf-8')
        history_df = preprocess.parse_history_html(hist_html)
        merged = preprocess.merge_datasets(
            history_df=history_df,
            live_year=2024,
            live_rates={'California': '99.99'},
            snapshot_rows={2024: {
                'California': '88.88'
            }},
        )

        self.assertEqual(list(merged.index),
                         ['1968 (a)', '1972', '2023', '2024'])
        self.assertEqual(merged.loc['2024', 'California'], '16.00')

    def test_end_to_end_preprocess_writes_final_csv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_csv = Path(tmpdir) / 'input_files' / 'final_data.csv'
            df = preprocess.preprocess(
                history_html_path=_TEST_DATA_DIR / 'history_fixture.html',
                state_html_path=_TEST_DATA_DIR /
                'state_minimum_wage_fixture.html',
                output_csv_path=out_csv,
                snapshot_csv_path=None,
                min_expected_rates=10,
            )

            self.assertTrue(out_csv.is_file())
            self.assertEqual(list(df.index),
                             ['1968 (a)', '1972', '2023', '2024', '2026'])
            with out_csv.open('r', encoding='utf-8', newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 5)
            row_2026 = rows[-1]
            self.assertEqual(row_2026[preprocess.KEY_COLUMN], '2026')
            self.assertEqual(row_2026['California'], '16.90')
            self.assertEqual(row_2026['New York'], '16.00')
            self.assertEqual(row_2026['Oregon'], '15.55')
            self.assertEqual(row_2026['District of Columbia'], '18.40')
            self.assertEqual(row_2026['MP'], '7.25')

    def test_end_to_end_preprocess_carries_forward_prior_gcs_year_on_2028_rollover(
            self):
        state_2028_html = (_TEST_DATA_DIR /
                           'state_minimum_wage_fixture.html').read_text(
                               encoding='utf-8').replace(
                                   'Updated November 5, 2026',
                                   'Updated January 1, 2028').replace(
                                       'Basic Minimum Rate (per hour): $16.90',
                                       'Basic Minimum Rate (per hour): $18.00')
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            state_path = tmp / 'state_2028.html'
            state_path.write_text(state_2028_html, encoding='utf-8')

            seed_csv = tmp / 'post_2024_snapshots.csv'
            seed_csv.write_text(
                'State or otherjurisdiction,Federal (FLSA),California,MP\n'
                '2026,7.25,16.50,7.25\n',
                encoding='utf-8',
            )

            prior_csv = tmp / 'previous_final_data.csv'
            prior_csv.write_text(
                'State or otherjurisdiction,Federal (FLSA),California,MP\n'
                '2024,7.25,99.99,...\n'
                '2026,7.25,16.90,7.25\n'
                '2027,7.25,17.40,7.25\n',
                encoding='utf-8',
            )

            out_csv = tmp / 'input_files' / 'final_data.csv'
            df = preprocess.preprocess(
                history_html_path=_TEST_DATA_DIR / 'history_fixture.html',
                state_html_path=state_path,
                output_csv_path=out_csv,
                snapshot_csv_path=seed_csv,
                prior_final_csv_path=prior_csv,
                min_expected_rates=10,
            )

            self.assertEqual(
                list(df.index),
                ['1968 (a)', '1972', '2023', '2024', '2026', '2027', '2028'],
            )
            self.assertEqual(df.columns[0], 'Federal (FLSA)')
            # /history wins for <= 2024 even if prior_csv had a different value.
            self.assertEqual(df.loc['2024', 'California'], '16.00')
            # Prior accepted GCS CSV overrides static seed for 2026 and carries
            # forward 2027 automatically on 2028 rollover.
            self.assertEqual(df.loc['2026', 'California'], '16.90')
            self.assertEqual(df.loc['2027', 'California'], '17.40')
            self.assertEqual(df.loc['2028', 'California'], '18.00')
            self.assertEqual(df.loc['2027', 'MP'], '7.25')


if __name__ == '__main__':
    unittest.main()
