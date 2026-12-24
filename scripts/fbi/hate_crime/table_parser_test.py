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
"""Unit tests for dynamic FBI Hate Crime publication table discovery & parsing."""

import csv
import json
import os
import tempfile
import unittest

import pandas as pd

if __package__:
    from . import table_parser
    from . import utils
    from .table2 import preprocess as table2_preprocess
    from .table3 import preprocess as table3_preprocess
    from .table4 import preprocess as table4_preprocess
    from .table7 import preprocess as table7_preprocess
    from .table11 import preprocess as table11_preprocess
    from .table12 import preprocess as table12_preprocess
    from .table13 import preprocess as table13_preprocess
    from .table14 import preprocess as table14_preprocess
else:
    from table2 import preprocess as table2_preprocess
    from table3 import preprocess as table3_preprocess
    from table4 import preprocess as table4_preprocess
    from table7 import preprocess as table7_preprocess
    from table11 import preprocess as table11_preprocess
    from table12 import preprocess as table12_preprocess
    from table13 import preprocess as table13_preprocess
    from table14 import preprocess as table14_preprocess
    import table_parser
    import utils

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))


def _write_xlsx(path: str, rows: list) -> None:
    """Writes raw cell rows (without headers/index) to an .xlsx workbook."""
    width = max((len(r) for r in rows), default=0)
    padded = [list(r) + [None] * (width - len(r)) for r in rows]
    pd.DataFrame(padded).to_excel(path, index=False, header=False)


class TableParserDiscoveryTest(unittest.TestCase):

    def test_discover_handles_legacy_and_hate_crime_prefix_and_skips_state_cuts(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            d2023 = os.path.join(tmp_dir, 'hate_crime_publication_2023_data')
            d2024 = os.path.join(tmp_dir, 'hate_crime_publication_2024_data')
            d2025 = os.path.join(tmp_dir, 'hate_crime_publication_2025_data')
            for d in (d2023, d2024, d2025):
                os.makedirs(d)

            f2023 = os.path.join(
                d2023,
                'Table_13_Hate_Crime_Incidents_per_Bias_Motivation_and_Quarter_by_State_Federal_and_Agency_2023.xlsx',
            )
            state_cut = os.path.join(
                d2023,
                'Table_13_Alabama_Hate_Crime_Incidents_per_Bias_Motivation_and_Quarter_by_Agency_2023.xlsx',
            )
            f2024 = os.path.join(
                d2024,
                'Hate_Crime_Table_13_Incidents_per_Bias_Motivation_and_Quarter_by_State_Federal_and_Agency_2024.xlsx',
            )
            f2025 = os.path.join(
                d2025,
                'Hate_Crime_Table_13_Incidents_per_Bias_Motivation_and_Quarter_by_State_Federal_and_Agency_2025.xlsx',
            )
            for p in (f2023, state_cut, f2024, f2025):
                open(p, 'w', encoding='utf-8').close()

            discovered = table_parser.discover_table_files(tmp_dir, '13')
            self.assertEqual(discovered, [('2023', f2023), ('2024', f2024),
                                          ('2025', f2025)])

    def test_discover_raises_on_missing_or_ambiguous_files(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(FileNotFoundError):
                table_parser.discover_table_files(
                    os.path.join(tmp_dir, 'nonexistent'), '1')
            with self.assertRaises(FileNotFoundError):
                table_parser.discover_table_files(tmp_dir, '1')

            d2024 = os.path.join(tmp_dir, 'hate_crime_publication_2024_data')
            d2025 = os.path.join(tmp_dir, 'hate_crime_publication_2025_data')
            os.makedirs(d2024)
            os.makedirs(d2025)
            open(os.path.join(d2024, 'Hate_Crime_Table_1_Bias_2024.xlsx'),
                 'w',
                 encoding='utf-8').close()
            # 2025 folder exists but is missing Table 1 -> fail fast.
            with self.assertRaises(FileNotFoundError):
                table_parser.discover_table_files(tmp_dir, '1')

            for name in ('Table_1_A_2025.xlsx',
                         'Hate_Crime_Table_1_B_2025.xlsx'):
                open(os.path.join(d2025, name), 'w', encoding='utf-8').close()
            with self.assertRaises(ValueError):
                table_parser.discover_table_files(tmp_dir, '1')


class TableParserDynamicSchemaTest(unittest.TestCase):

    def test_table4_2025_split_trafficking_and_footnotes(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            xlsx_path = os.path.join(tmp_dir, 'table4_2025.xlsx')
            rows = [
                ['Table 4'],
                ['Offenses'],
                ['Offense Type'],
                ['by Bias Motivation, 2025'],
                [
                    'Bias motivation', 'Total\noffenses',
                    'Crimes against persons', None, None, None, None, None,
                    None, None, 'Crimes against property', None, None, None,
                    None, None, None, 'Crimes\nagainst\nsociety3'
                ],
                [
                    None, None, 'Murder and\nnonnegligent\nmanslaughter',
                    'Rape1', 'Aggravated\nassault', 'Simple\nassault',
                    'Intimidation',
                    'Human \ntrafficking,\nCommercial\nsex acts',
                    'Human\ntrafficking,\nInvoluntary\nservitude2', 'Other3',
                    'Robbery', 'Burglary', 'Larceny-\ntheft',
                    'Motor\nvehicle\ntheft', 'Arson',
                    'Destruction/\ndamage/\nvandalism', 'Other3', None
                ],
                [
                    'Total', 100, 1, 2, 10, 20, 30, 1, 2, 3, 4, 5, 6, 1, 2, 10,
                    1, 2
                ],
                [
                    'Anti-Hispanic or Latino', 5, 0, 0, 1, 1, 1, 0, 2, 0, 0, 0,
                    0, 0, 0, 0, 0, 0
                ],
                ['1 Footnote one'],
                ['2 Footnote two'],
            ]
            _write_xlsx(xlsx_path, rows)

            df = table_parser.read_publication_table(xlsx_path, '4')
            self.assertEqual(len(df), 2)
            self.assertIn('trafficking', df.columns)
            self.assertIn('trafficking involuntary servitude', df.columns)
            self.assertIn('other crimes against person', df.columns)
            self.assertIn('other crimes against property', df.columns)

            cleaned = table4_preprocess._clean_dataframe(df, '2025', '4')
            cleaned.insert(0, 'Year', '2025')
            tmp_csv = os.path.join(tmp_dir, '2025.csv')
            cleaned.to_csv(tmp_csv, index=False)

            with open(os.path.join(_SCRIPT_PATH, 'table4', 'config.json'),
                      'r',
                      encoding='utf-8') as f:
                cfg = json.load(f)
            out_csv = os.path.join(tmp_dir, 'out.csv')
            utils.create_csv_mcf([tmp_csv], out_csv, cfg,
                                 ('Year', 'StatVar', 'Quantity'),
                                 table4_preprocess._write_output_csv)

            with open(out_csv, 'r', encoding='utf-8') as f:
                obs = {
                    (r['Year'], r['StatVar']): r['Quantity']
                    for r in csv.DictReader(f)
                }
            self.assertEqual(
                obs[(
                    '2025',
                    'Offense_Count_CriminalIncidents_HumanTraffickingInvoluntaryServitude_IsHateCrime'
                )],
                '2',
            )
            self.assertEqual(
                obs[(
                    '2025',
                    'Offense_Count_CriminalIncidents_BiasMotivationEthnicity_HumanTraffickingInvoluntaryServitude_IsHateCrime_HispanicOrLatino'
                )],
                '2',
            )

    def test_table2_table3_table7_2025_involuntary_servitude(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            # Table 2
            t2_path = os.path.join(tmp_dir, 'table2_2025.xlsx')
            _write_xlsx(t2_path, [
                ['Table 2'],
                ['Incidents, Offenses, Victims, and Known Offenders'],
                ['by Offense Type, 2025'],
                [
                    'Offense type', 'Incidents1', 'Offenses', 'Victims2',
                    'Known\noffenders3'
                ],
                ['Total', 10, 12, 13, 9],
                ['Human trafficking, Commercial sex acts', 1, 1, 1, 1],
                ['Human trafficking, Involuntary servitude5', 2, 2, 2, 1],
                ['Other6', 3, 3, 3, 2],
                ['Other6', 4, 4, 4, 3],
                ['1 Footnote'],
            ])
            df2 = table_parser.read_publication_table(t2_path, '2')
            df2 = table2_preprocess._clean_dataframe(df2, '2025')
            df2.insert(0, 'Year', '2025')
            csv2 = os.path.join(tmp_dir, 't2.csv')
            df2.to_csv(csv2, header=True)
            with open(os.path.join(_SCRIPT_PATH, 'table2', 'config.json'),
                      'r',
                      encoding='utf-8') as f:
                cfg2 = json.load(f)
            out2 = os.path.join(tmp_dir, 'out2.csv')
            utils.create_csv_mcf([csv2], out2, cfg2,
                                 ('Year', 'StatVar', 'Quantity'),
                                 table2_preprocess._write_output_csv)
            with open(out2, 'r', encoding='utf-8') as f:
                obs2 = {r['StatVar']: r['Quantity'] for r in csv.DictReader(f)}
            self.assertEqual(
                obs2[
                    'Count_CriminalIncidents_HumanTraffickingInvoluntaryServitude_IsHateCrime'],
                '2',
            )
            self.assertEqual(
                obs2[
                    'Offender_Count_CriminalIncidents_HumanTraffickingInvoluntaryServitude_IsHateCrime_KnownOffender'],
                '1',
            )

            # Table 3
            t3_path = os.path.join(tmp_dir, 'table3_2025.xlsx')
            _write_xlsx(t3_path, [
                ['Table 3'],
                ['Offenses'],
                ["Known Offender's Race and Ethnicity"],
                ['by Offense Type, 2025'],
                [
                    'Offense type', 'Total\noffenses', "Known offender's race",
                    None, None, None, None, None, None,
                    "Known offender's ethnicity1", None, None, None,
                    'Unknown\noffender'
                ],
                [
                    None, None, 'White', 'Black or\nAfrican\nAmerican',
                    'American\nIndian or\nAlaska\nNative', 'Asian',
                    'Native\nHawaiian\nor Other\nPacific\nIslander',
                    'Group\nof\nmultiple\nraces', 'Unknown\nrace',
                    'Hispanic\nor\nLatino', 'Not\nHispanic\nor\nLatino',
                    'Group of\nmultiple\nethnicities', 'Unknown\nethnicity',
                    None
                ],
                ['Total', 3, 1, 1, 0, 0, 0, 0, 0, 1, 1, 0, 0, 1],
                [
                    'Human trafficking, Involuntary servitude3', 2, 1, 0, 0, 0,
                    0, 0, 0, 0, 1, 0, 0, 1
                ],
                ['1 Footnote'],
            ])
            df3 = table_parser.read_publication_table(t3_path, '3')
            df3 = table3_preprocess._clean_dataframe(df3, '2025', '3')
            df3.insert(0, 'Year', '2025')
            csv3 = os.path.join(tmp_dir, 't3.csv')
            df3.to_csv(csv3, header=True)
            with open(os.path.join(_SCRIPT_PATH, 'table3', 'config.json'),
                      'r',
                      encoding='utf-8') as f:
                cfg3 = json.load(f)
            out3 = os.path.join(tmp_dir, 'out3.csv')
            utils.create_csv_mcf([csv3], out3, cfg3,
                                 ('Year', 'StatVar', 'Quantity'),
                                 table3_preprocess._write_output_csv)
            with open(out3, 'r', encoding='utf-8') as f:
                obs3 = {r['StatVar']: r['Quantity'] for r in csv.DictReader(f)}
            self.assertEqual(
                obs3[
                    'Offense_Count_CriminalIncidents_HumanTraffickingInvoluntaryServitude_IsHateCrime_UnknownOffender'],
                '1',
            )

            # Table 7
            t7_path = os.path.join(tmp_dir, 'table7_2025.xlsx')
            _write_xlsx(t7_path, [
                ['Table 7'],
                ['Victims'],
                ['Offense Type'],
                ['by Bias Motivation, 2025'],
                [
                    'Bias motivation', 'Total\nvictims1',
                    'Total\nnumber\nof\nadult\nvictims2',
                    'Total\nnumber\nof\njuvenile\nvictims2',
                    'Crimes against persons', None, None, None, None, None,
                    None, None, 'Crimes against property', None, None, None,
                    None, None, None, 'Crimes\nagainst\nsociety5'
                ],
                [
                    None, None, None, None,
                    'Murder and\nnonnegligent\nmanslaughter', 'Rape3',
                    'Aggravated\nassault', 'Simple\nassault', 'Intimidation',
                    'Human \ntrafficking,\nCommercial\nsex acts',
                    'Human\ntrafficking,\nInvoluntary\nservitude4', 'Other5',
                    'Robbery', 'Burglary', 'Larceny-\ntheft',
                    'Motor\nvehicle\ntheft', 'Arson',
                    'Destruction/\ndamage/\nvandalism', 'Other5', None
                ],
                [
                    'Total', 20, 15, 5, 0, 0, 1, 2, 3, 1, 2, 0, 1, 1, 1, 1, 1,
                    4, 1, 1
                ],
                ['Note: some note'],
            ])
            df7 = table_parser.read_publication_table(t7_path, '7')
            df7 = table7_preprocess._clean_dataframe(df7, '2025', '7')
            df7.insert(0, 'Year', '2025')
            csv7 = os.path.join(tmp_dir, 't7.csv')
            df7.to_csv(csv7, index=False)
            with open(os.path.join(_SCRIPT_PATH, 'table7', 'config.json'),
                      'r',
                      encoding='utf-8') as f:
                cfg7 = json.load(f)
            out7 = os.path.join(tmp_dir, 'out7.csv')
            utils.create_csv_mcf([csv7], out7, cfg7,
                                 ('Year', 'StatVar', 'Quantity'),
                                 table7_preprocess._write_output_csv)
            with open(out7, 'r', encoding='utf-8') as f:
                obs7 = {r['StatVar']: r['Quantity'] for r in csv.DictReader(f)}
            self.assertEqual(
                obs7[
                    'Victim_Count_CriminalIncidents_HumanTraffickingInvoluntaryServitude_IsHateCrime'],
                '2',
            )

    def test_table11_table12_guam_and_federal_filtering(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            t11_path = os.path.join(tmp_dir, 'table11_2025.xlsx')
            _write_xlsx(t11_path, [
                ['Table 11'],
                ['Offenses'],
                ['Offense Type'],
                ['by Participating State and Federal, 2025'],
                [
                    'Participating State/Federal', 'Total\noffenses',
                    'Crimes against persons', None, None, None, None, None,
                    None, None, 'Crimes against property', None, None, None,
                    None, None, None, 'Crimes\nagainst\nsociety3'
                ],
                [
                    None, None, 'Murder and\nnonnegligent\nmanslaughter',
                    'Rape1', 'Aggravated\nassault', 'Simple\nassault',
                    'Intimidation',
                    'Human \ntrafficking,\nCommercial\nsex acts',
                    'Human\ntrafficking,\nInvoluntary\nservitude2', 'Other3',
                    'Robbery', 'Burglary', 'Larceny-\ntheft',
                    'Motor\nvehicle\ntheft', 'Arson',
                    'Destruction/\ndamage/\nvandalism', 'Other3', None
                ],
                ['Total', 10, 0, 0, 1, 2, 3, 1, 2, 0, 0, 0, 0, 0, 0, 1, 0, 0],
                ['Wyoming', 5, 0, 0, 1, 1, 2, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0],
                ['Territories'],
                ['Guam', 5, 0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0],
                ['Federal'],
                [
                    'United States Army', 2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0,
                    0, 0, 0, 0
                ],
                ['1 Footnote'],
            ])
            df11 = table_parser.read_publication_table(t11_path, '11')
            df11 = table11_preprocess._clean_dataframe(df11, '2025', '11')
            self.assertEqual(df11['state'].tolist(),
                             ['Total', 'Wyoming', 'Guam'])

            t12_path = os.path.join(tmp_dir, 'table12_2025.xlsx')
            _write_xlsx(t12_path, [
                ['Table 12'],
                ['Agency Hate Crime Reporting by State and Federal, 2025'],
                [
                    'Participating State/Federal',
                    'Number of\nparticipating\nagencies', 'Population\ncovered',
                    'Agencies\nsubmitting\nincident\nreports',
                    'Total\nnumber of\nincidents\nreported'
                ],
                ['Total', 100, 100000, 10, 50],
                ['Wyoming', 50, 50000, 5, 25],
                ['Territories'],
                ['Guam1', 1, 150000, 1, 5],
                ['Federal2'],
                ['Federal Bureau of Investigation', 1, None, 1, 20],
                ['1 Guam note'],
                ['2 Federal note'],
            ])
            df12 = table_parser.read_publication_table(t12_path, '12')
            df12 = table12_preprocess._clean_dataframe(df12, '2025', '12')
            self.assertEqual(df12['state'].tolist(),
                             ['Total', 'Wyoming', 'Guam'])
            df12.insert(0, 'Year', '2025')
            csv12 = os.path.join(tmp_dir, 't12.csv')
            df12.to_csv(csv12, index=False)
            with open(os.path.join(_SCRIPT_PATH, 'table12', 'config.json'),
                      'r',
                      encoding='utf-8') as f:
                cfg12 = json.load(f)
            out12 = os.path.join(tmp_dir, 'out12.csv')
            utils.create_csv_mcf([csv12], out12, cfg12,
                                 ('Year', 'Geo', 'StatVar', 'Quantity'),
                                 table12_preprocess._write_output_csv)
            with open(out12, 'r', encoding='utf-8') as f:
                geos = {
                    r['Geo']: int(float(r['Quantity']))
                    for r in csv.DictReader(f)
                }
            self.assertEqual(geos, {
                'country/USA': 50,
                'geoId/56': 25,
                'geoId/66': 5,
            })

    def test_table13_table14_2024_city_and_2025_campus_unit_office(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            # Table 13 2025 (15 cols with Campus/Unit/Office, singular 'City', no Total rows)
            t13_path = os.path.join(tmp_dir, 'table13_2025.xlsx')
            _write_xlsx(t13_path, [
                ['Table 13'],
                ['Hate Crime Incidents'],
                ['per Bias Motivation and Quarter'],
                ['by State, Federal, Territory, and Agency, 2025'],
                [
                    'State', 'Agency type', 'Agency name', None,
                    'Number of incidents per bias motivation', None, None, None,
                    None, None, 'Number of incidents per quarter1', None, None,
                    None, 'Population2'
                ],
                [
                    None, None, None, 'Campus/Unit/Office',
                    'Race/\nEthnicity/\nAncestry', 'Religion',
                    'Sexual\norientation', 'Disability', 'Gender',
                    'Gender\nidentity', '1st\nquarter', '2nd\nquarter',
                    '3rd\nquarter', '4th\nquarter', None
                ],
                [
                    'Wyoming', 'City', 'Casper1', None, 2, 1, 0, 0, 0, 0, 1, 0,
                    1, 1, 58000
                ],
                [
                    'Wyoming', 'University or College', 'Univ of Wyoming',
                    'Main', 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 12000
                ],
                ['1 Blanks note'],
            ])
            df13 = table_parser.read_publication_table(t13_path, '13')
            df13 = table13_preprocess._clean_dataframe(df13, '2025', '13')
            self.assertEqual(len(df13), 1)
            self.assertEqual(df13.iloc[0]['geo_dcid'], 'geoId/5613150')

            # Table 14 2025 (9 cols with Campus/Unit/Office, singular 'City' and trailing space)
            t14_path = os.path.join(tmp_dir, 'table14_2025.xlsx')
            _write_xlsx(t14_path, [
                ['Table 14'],
                ['Hate Crime Zero Data Submitted'],
                ['per Quarter'],
                ['by State, Federal, and Agency, 2025'],
                [
                    'State', 'Agency type', 'Agency name', 'Campus/Unit/Office',
                    'Zero data per quarter1', None, None, None, 'Population2'
                ],
                [
                    None, None, None, None, '1st\nquarter', '2nd\nquarter',
                    '3rd\nquarter', '4th\nquarter', None
                ],
                ['Wyoming', 'City', 'Casper', None, 0, 0, 0, 0, 58000],
                ['Wyoming', 'Cities ', 'Cheyenne', None, 0, 0, 0, 0, 65000],
                [
                    'Wyoming', 'University or College', 'Univ of Wyoming',
                    'Main', 0, 0, 0, 0, 12000
                ],
                ['1 Zero data note'],
            ])
            df14 = table_parser.read_publication_table(t14_path, '14')
            df14 = table14_preprocess._clean_dataframe(df14, '2025', '14')
            self.assertEqual(df14['geo_dcid'].tolist(),
                             ['geoId/5613150', 'geoId/5613900'])

    def test_unrecognized_column_header_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            bad_path = os.path.join(tmp_dir, 'bad_table1.xlsx')
            _write_xlsx(bad_path, [
                ['Table 1'],
                ['Bias motivation', 'Incidents', 'Unexpected Column'],
                ['Total', 10, 5],
            ])
            with self.assertRaises(ValueError):
                table_parser.read_publication_table(bad_path, '1')

    def test_get_excel_engine_selects_xlrd_openpyxl_or_raises(self):
        self.assertEqual(table_parser._get_excel_engine('Table_1_2020.xls'),
                         'xlrd')
        self.assertEqual(table_parser._get_excel_engine('Table_1_2020.XLS'),
                         'xlrd')
        self.assertEqual(
            table_parser._get_excel_engine('Hate_Crime_Table_1_2025.xlsx'),
            'openpyxl')
        self.assertEqual(
            table_parser._get_excel_engine('Hate_Crime_Table_1_2025.XLSX'),
            'openpyxl')
        with self.assertRaises(ValueError):
            table_parser._get_excel_engine('Table_1_2025.csv')
        with self.assertRaises(ValueError):
            table_parser.read_publication_table('Table_1_2025.csv', '1')


if __name__ == '__main__':
    unittest.main()
