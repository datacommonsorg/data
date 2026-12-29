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
"""Unit tests for Singapore Census SingStat JSON-to-CSV preprocessor."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from absl import app
from absl import flags

from statvar_imports.singapore_census import preprocess

_TEST_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              'test_data')


class PreprocessTest(unittest.TestCase):

    def test_series_no_sort_key_orders_numerically(self):
        series = ['10', '2', '1.10', '1.2', '1.1', '1', '2.10', '2.2']
        self.assertEqual(
            sorted(series, key=preprocess.series_no_sort_key),
            ['1', '1.1', '1.2', '1.10', '2', '2.2', '2.10', '10'],
        )

    def test_preprocess_table_merges_split_series_and_preserves_duplicates(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            os.makedirs(raw_dir)
            shutil.copy(
                os.path.join(_TEST_DATA_DIR, 'M810011_sample_metadata.json'),
                os.path.join(raw_dir, 'M810011_metadata.json'),
            )
            shutil.copy(
                os.path.join(_TEST_DATA_DIR, 'M810011_sample_page_000.json'),
                os.path.join(raw_dir, 'M810011_page_000.json'),
            )
            shutil.copy(
                os.path.join(_TEST_DATA_DIR, 'M810011_sample_page_001.json'),
                os.path.join(raw_dir, 'M810011_page_001.json'),
            )
            out_csv = os.path.join(tmp_dir, 'Population_Resident.csv')

            summary = preprocess.preprocess_table('M810011', raw_dir, out_csv)

            self.assertEqual(summary['pages_merged'], 2)
            self.assertEqual(summary['output_rows'], 6)
            self.assertEqual(summary['expected_rows'], 6)
            self.assertEqual(summary['merged_cells'], 18)
            self.assertEqual(summary['expected_cells'], 18)
            self.assertEqual(summary['output_columns'], 4)

            with open(out_csv, 'r', encoding='utf-8') as actual_f, open(
                    os.path.join(_TEST_DATA_DIR, 'M810011_sample_expected.csv'),
                    'r',
                    encoding='utf-8',
            ) as expected_f:
                self.assertEqual(actual_f.read(), expected_f.read())

    def test_monthly_columns_sorted_descending_and_duplicate_labels_kept(self):
        page0 = {
            'Data': {
                'row': [
                    {
                        'seriesNo':
                            '1',
                        'rowText':
                            'Total Deaths By Ethnic Group',
                        'uoM':
                            'Number',
                        'columns': [
                            {
                                'key': '2025 Dec',
                                'value': '2300'
                            },
                            {
                                'key': '2026 Aug',
                                'value': '2409'
                            },
                            {
                                'key': '2026 Sep',
                                'value': '2367'
                            },
                        ],
                    },
                    {
                        'seriesNo':
                            '1.2',
                        'rowText':
                            'Chinese',
                        'uoM':
                            'Number',
                        'columns': [
                            {
                                'key': '2025 Dec',
                                'value': '1700'
                            },
                            {
                                'key': '2026 Sep',
                                'value': '1792'
                            },
                        ],
                    },
                ]
            }
        }
        page1 = {
            'Data': {
                'row': [
                    {
                        'seriesNo': '1.2',
                        'rowText': 'Chinese',
                        'uoM': 'Number',
                        'columns': [{
                            'key': '2026 Aug',
                            'value': '1845'
                        },],
                    },
                    {
                        'seriesNo':
                            '2',
                        'rowText':
                            'Total Male Deaths By Ethnic Group',
                        'uoM':
                            'Number',
                        'columns': [
                            {
                                'key': '2025 Dec',
                                'value': '1200'
                            },
                            {
                                'key': '2026 Aug',
                                'value': '1308'
                            },
                            {
                                'key': '2026 Sep',
                                'value': '1282'
                            },
                        ],
                    },
                    {
                        'seriesNo':
                            '2.2',
                        'rowText':
                            'Chinese',
                        'uoM':
                            'Number',
                        'columns': [
                            {
                                'key': '2025 Dec',
                                'value': '900'
                            },
                            {
                                'key': '2026 Aug',
                                'value': '998'
                            },
                            {
                                'key': '2026 Sep',
                                'value': '957'
                            },
                        ],
                    },
                ]
            }
        }

        merged = preprocess.merge_paginated_singstat_json([page0, page1])
        df = preprocess.build_wide_dataframe(merged)

        self.assertEqual(
            list(df.columns),
            ['Data Series', '2026 Sep', '2026 Aug', '2025 Dec'],
        )
        self.assertEqual(
            list(df['Data Series']),
            [
                'Total Deaths By Ethnic Group (Number)',
                'Chinese (Number)',
                'Total Male Deaths By Ethnic Group (Number)',
                'Chinese (Number)',
            ],
        )
        # First Chinese row (Total) vs second Chinese row (Male).
        self.assertEqual(df.iloc[1]['2026 Sep'], '1792')
        self.assertEqual(df.iloc[1]['2026 Aug'], '1845')
        self.assertEqual(df.iloc[3]['2026 Sep'], '957')

    def test_format_data_series_preserves_uom_verbatim(self):
        # M810481 includes a trailing space in uoM matched by
        # death_deathrates_pvmap.csv.
        self.assertEqual(
            preprocess._format_data_series('Crude Death Rate',
                                           'Per Thousand Residents '),
            'Crude Death Rate (Per Thousand Residents )',
        )
        self.assertEqual(preprocess._format_data_series('Plain Label', ''),
                         'Plain Label')
        self.assertEqual(preprocess._format_data_series('Plain Label', None),
                         'Plain Label')

    def test_preprocess_table_raises_on_metadata_row_count_mismatch(self):
        meta_payload = {
            'Data': {
                'records': {
                    'total':
                        4,
                    'row': [
                        {
                            'seriesNo': '1',
                            'rowText': 'A',
                            'uoM': 'Number'
                        },
                        {
                            'seriesNo': '2',
                            'rowText': 'B',
                            'uoM': 'Number'
                        },
                    ],
                }
            }
        }
        page0_payload = {
            'Data': {
                'row': [{
                    'seriesNo': '1',
                    'rowText': 'A',
                    'uoM': 'Number',
                    'columns': [{
                        'key': '2026',
                        'value': '100'
                    }],
                }]
            }
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            with open(os.path.join(tmp_dir, 'M810001_metadata.json'),
                      'w',
                      encoding='utf-8') as f:
                json.dump(meta_payload, f)
            with open(os.path.join(tmp_dir, 'M810001_page_000.json'),
                      'w',
                      encoding='utf-8') as f:
                json.dump(page0_payload, f)

            with self.assertRaisesRegex(RuntimeError, 'Row count mismatch'):
                preprocess.preprocess_table('M810001', tmp_dir,
                                            os.path.join(tmp_dir, 'out.csv'))

    def test_preprocess_table_raises_when_pages_missing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(FileNotFoundError):
                preprocess.preprocess_table('M810001', tmp_dir,
                                            os.path.join(tmp_dir, 'out.csv'))

    def test_merge_raises_on_missing_series_no(self):
        bad_payload = {
            'Data': {
                'row': [{
                    'rowText': 'Total',
                    'uoM': 'Number',
                    'columns': [{
                        'key': '2026',
                        'value': '1'
                    }],
                }]
            }
        }
        with self.assertRaisesRegex(ValueError, 'Missing seriesNo'):
            preprocess.merge_paginated_singstat_json([bad_payload])

    def test_merge_raises_on_null_data_or_non_dict_row(self):
        with self.assertRaisesRegex(ValueError, 'missing Data.row list'):
            preprocess.merge_paginated_singstat_json([{'Data': None}])
        with self.assertRaisesRegex(ValueError, 'expected dict'):
            preprocess.merge_paginated_singstat_json([{
                'Data': {
                    'row': [None]
                }
            }])

    def test_merge_raises_on_malformed_columns_or_col_items(self):
        non_list_cols = {
            'Data': {
                'row': [{
                    'seriesNo': '1',
                    'rowText': 'Total',
                    'uoM': 'Number',
                    'columns': None,
                }]
            }
        }
        with self.assertRaisesRegex(ValueError, 'Invalid SingStat columns'):
            preprocess.merge_paginated_singstat_json([non_list_cols])

        non_dict_col_item = {
            'Data': {
                'row': [{
                    'seriesNo': '1',
                    'rowText': 'Total',
                    'uoM': 'Number',
                    'columns': [None],
                }]
            }
        }
        with self.assertRaisesRegex(ValueError, 'Invalid SingStat column item'):
            preprocess.merge_paginated_singstat_json([non_dict_col_item])

        for bad_col in ({'value': '42'}, {'key': '  ', 'value': '42'}):
            missing_key = {
                'Data': {
                    'row': [{
                        'seriesNo': '1',
                        'rowText': 'Total',
                        'uoM': 'Number',
                        'columns': [bad_col],
                    }]
                }
            }
            with self.assertRaisesRegex(ValueError, 'Missing column key'):
                preprocess.merge_paginated_singstat_json([missing_key])

    def test_preprocess_table_raises_on_metadata_cell_count_mismatch(self):
        meta_payload = {
            'Data': {
                'records': {
                    'total':
                        2,
                    'row': [{
                        'seriesNo': '1',
                        'rowText': 'A',
                        'uoM': 'Number',
                    }],
                }
            }
        }
        page0_payload = {
            'Data': {
                'row': [{
                    'seriesNo': '1',
                    'rowText': 'A',
                    'uoM': 'Number',
                    'columns': [{
                        'key': '2026',
                        'value': '100',
                    }],
                }]
            }
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            with open(os.path.join(tmp_dir, 'M810001_metadata.json'),
                      'w',
                      encoding='utf-8') as f:
                json.dump(meta_payload, f)
            with open(os.path.join(tmp_dir, 'M810001_page_000.json'),
                      'w',
                      encoding='utf-8') as f:
                json.dump(page0_payload, f)
            with self.assertRaisesRegex(RuntimeError, 'Cell count mismatch'):
                preprocess.preprocess_table('M810001', tmp_dir,
                                            os.path.join(tmp_dir, 'out.csv'))

    def test_preprocess_table_requires_metadata_by_default_and_allows_opt_out(
            self):
        page0_payload = {
            'Data': {
                'row': [{
                    'seriesNo': '1',
                    'rowText': 'Total',
                    'uoM': 'Number',
                    'columns': [{
                        'key': '2026',
                        'value': '100',
                    }],
                }]
            }
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            with open(os.path.join(tmp_dir, 'M810001_page_000.json'),
                      'w',
                      encoding='utf-8') as f:
                json.dump(page0_payload, f)
            out_csv = os.path.join(tmp_dir, 'out.csv')

            with self.assertRaisesRegex(FileNotFoundError,
                                        'Missing SingStat metadata JSON'):
                preprocess.preprocess_table('M810001', tmp_dir, out_csv)

            summary = preprocess.preprocess_table('M810001',
                                                  tmp_dir,
                                                  out_csv,
                                                  require_metadata=False)
            self.assertEqual(summary['output_rows'], 1)
            self.assertIsNone(summary['expected_rows'])
            self.assertEqual(summary['merged_cells'], 1)
            self.assertIsNone(summary['expected_cells'])
            self.assertTrue(os.path.exists(out_csv))

    def test_preprocess_table_raises_on_invalid_metadata_payloads(self):
        page0_payload = {
            'Data': {
                'row': [{
                    'seriesNo': '1',
                    'rowText': 'Total',
                    'uoM': 'Number',
                    'columns': [{
                        'key': '2026',
                        'value': '100'
                    }],
                }]
            }
        }
        bad_cases = [
            ({
                'Data': None
            }, 'non-empty Data.records.row'),
            ({
                'Data': {
                    'records': {
                        'row': []
                    }
                }
            }, 'non-empty Data.records.row'),
            ({
                'Data': {
                    'records': {
                        'row': [{
                            'seriesNo': '1'
                        }]
                    }
                }
            }, 'missing Data.records.total'),
            ({
                'Data': {
                    'records': {
                        'total': 'abc',
                        'row': [{
                            'seriesNo': '1'
                        }]
                    }
                }
            }, 'Invalid SingStat metadata total'),
            ({
                'Data': {
                    'records': {
                        'total': 0,
                        'row': [{
                            'seriesNo': '1'
                        }]
                    }
                }
            }, 'expected positive integer'),
        ]
        for bad_meta, expected_msg in bad_cases:
            with tempfile.TemporaryDirectory() as tmp_dir:
                with open(os.path.join(tmp_dir, 'M810001_metadata.json'),
                          'w',
                          encoding='utf-8') as f:
                    json.dump(bad_meta, f)
                with open(os.path.join(tmp_dir, 'M810001_page_000.json'),
                          'w',
                          encoding='utf-8') as f:
                    json.dump(page0_payload, f)
                out_csv = os.path.join(tmp_dir, 'out.csv')
                with self.assertRaisesRegex(ValueError, expected_msg):
                    preprocess.preprocess_table('M810001', tmp_dir, out_csv)

    def test_main_uses_absl_flags(self):
        flag_values = flags.FlagValues()
        preprocess._define_flags(flag_values)
        flag_values([
            'preprocess.py',
            '--raw_dir=/tmp/custom_raw',
            '--output_dir=/tmp/custom_out',
            '--tables=M810001,M810121',
            '--norequire_metadata',
        ])
        with mock.patch.object(preprocess, 'FLAGS', flag_values), \
             mock.patch.object(preprocess.log_util, 'configure_logging'), \
             mock.patch.object(preprocess,
                               'preprocess_all_tables') as mock_preprocess:
            preprocess.main(['preprocess.py'])

        mock_preprocess.assert_called_once_with(
            raw_dir='/tmp/custom_raw',
            output_dir='/tmp/custom_out',
            table_ids=['M810001', 'M810121'],
            require_metadata=False,
        )

    def test_main_rejects_extra_positional_args(self):
        with self.assertRaises(app.UsageError):
            preprocess.main(['preprocess.py', 'unexpected'])


if __name__ == '__main__':
    unittest.main()
