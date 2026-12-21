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
"""Unit tests for US ITA TradeStats Express preprocess.py."""

import csv
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_CODEDIR = os.path.dirname(os.path.abspath(__file__))
_REPODIR = os.path.abspath(os.path.join(_CODEDIR, '../../..'))
if _REPODIR not in sys.path:
    sys.path.insert(0, _REPODIR)

from statvar_imports.us_ita.economic_activity import preprocess

_TEST_DATA_DIR = os.path.join(_CODEDIR, 'test_data')


class PreprocessTest(unittest.TestCase):

    def test_preprocess_committed_raw_fixtures(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_country = preprocess.preprocess_slice_table(
                partner_type='country',
                flow='Trade Balance',
                raw_dir=_TEST_DATA_DIR,
                output_dir=tmp_dir,
            )
            self.assertEqual(
                os.path.basename(out_country),
                'us_ita_country_trade_balance.csv',
            )
            with open(out_country, encoding='utf-8', newline='') as fp:
                country_rows = list(csv.reader(fp))
            self.assertEqual(
                country_rows,
                [
                    ['Country', 'Flow', 'Unit', 'Product', 'Year', 'Value'],
                    [
                        'China',
                        'Trade Balance',
                        'Millions of USD',
                        '0--All Merchandise',
                        '2025',
                        '10',
                    ],
                    [
                        'World',
                        'Trade Balance',
                        'Millions of USD',
                        '0--All Merchandise',
                        '2009',
                        '-500.25',
                    ],
                    [
                        'World',
                        'Trade Balance',
                        'Millions of USD',
                        '111--Agricultural Products',
                        '2025',
                        '123.5',
                    ],
                ],
            )

            out_geo = preprocess.preprocess_slice_table(
                partner_type='geo_region',
                flow='Exports',
                raw_dir=_TEST_DATA_DIR,
                output_dir=tmp_dir,
            )
            self.assertEqual(
                os.path.basename(out_geo),
                'us_ita_geo_region_exports.csv',
            )
            with open(out_geo, encoding='utf-8', newline='') as fp:
                geo_rows = list(csv.reader(fp))
            self.assertEqual(
                geo_rows,
                [
                    [
                        'Product',
                        'Flow',
                        'Country',
                        'Product Classification',
                        'Unit',
                        'Year',
                        'Value',
                    ],
                    [
                        '0--All Merchandise',
                        'Exports',
                        'Africa',
                        'NAICS - 3',
                        'Millions of USD',
                        '2009',
                        '10.25',
                    ],
                    [
                        '111--Agricultural Products',
                        'Exports',
                        'Africa',
                        'NAICS - 3',
                        'Millions of USD',
                        '2025',
                        '20.5',
                    ],
                ],
            )

    def test_parse_bootstrap_chunks_valid_and_malformed(self):
        c0 = json.dumps({'a': 1})
        c1 = json.dumps({'b': [2, 3]})
        raw = f'{len(c0)};{c0}{len(c1)};{c1}'
        self.assertEqual(preprocess.parse_bootstrap_chunks(raw), [{
            'a': 1
        }, {
            'b': [2, 3]
        }])

        for bad_input in ['', '5;{}', 'abc;{}', '5;{"a":1}', '2;[]2;{}']:
            with self.assertRaises(ValueError):
                preprocess.parse_bootstrap_chunks(bad_input)

    def test_update_data_segments_insert_replace_and_delete(self):
        seg_store: dict = {}
        preprocess.update_data_segments(
            seg_store,
            {
                'dataSegments': {
                    '0': {
                        'dataColumns': [{
                            'dataType': 'cstring',
                            'dataValues': ['A'],
                        }]
                    },
                    '1': {
                        'dataColumns': [{
                            'dataType': 'integer',
                            'dataValues': [2020],
                        }]
                    },
                }
            },
        )
        self.assertEqual(seg_store['0']['cstring'], ['A'])
        self.assertEqual(seg_store['1']['integer'], [2020])

        preprocess.update_data_segments(
            seg_store,
            {
                'dataSegments': {
                    '0': {
                        'dataColumns': [{
                            'dataType': 'cstring',
                            'dataValues': ['B'],
                        }]
                    },
                    '1': None,
                }
            },
        )
        self.assertEqual(sorted(seg_store.keys()), ['0'])
        self.assertEqual(seg_store['0']['cstring'], ['B'])

    def test_decode_viz_table_multi_segment_and_negative_indices(self):
        seg_store = {
            '0': {
                'cstring': ['0--All Merchandise', 'Exports', 'Millions of USD'],
                'integer': [2024],
                'real': [100.5],
            },
            '1': {
                'cstring': ['China', '2025', '2024'],
                'integer': [2025],
                'real': [120.25],
            },
        }
        viz_data = {
            'paneColumnsData': {
                'vizDataColumns': [
                    {
                        'fieldCaption': None,
                        'dataType': None,
                        'paneIndices': [0],
                        'columnIndices': [0],
                    },
                    {
                        'fieldCaption': 'Product ',
                        'dataType': 'cstring',
                        'paneIndices': [0],
                        'columnIndices': [1],
                    },
                    {
                        'fieldCaption': 'Unit',
                        'dataType': 'cstring',
                        'paneIndices': [0],
                        'columnIndices': [2],
                    },
                    {
                        'fieldCaption': 'Country',
                        'dataType': 'cstring',
                        'paneIndices': [0],
                        'columnIndices': [3],
                    },
                    {
                        'fieldCaption': 'Flow',
                        'dataType': 'cstring',
                        'paneIndices': [0],
                        'columnIndices': [4],
                    },
                    {
                        'fieldCaption': 'SUM(Trade Value )',
                        'dataType': 'real',
                        'paneIndices': [0],
                        'columnIndices': [5],
                    },
                    {
                        'fieldCaption': 'YEAR(Year)',
                        'dataType': 'integer',
                        'paneIndices': [0],
                        'columnIndices': [6],
                    },
                ],
                'paneColumnsList': [{
                    'vizPaneColumns': [
                        {
                            'aliasIndices': [],
                            'valueIndices': [],
                        },
                        {
                            'aliasIndices': [0, 0],
                            'valueIndices': [],
                        },
                        {
                            'aliasIndices': [2, 2],
                            'valueIndices': [],
                        },
                        {
                            'aliasIndices': [3, 3],
                            'valueIndices': [],
                        },
                        {
                            'aliasIndices': [1, 1],
                            'valueIndices': [],
                        },
                        {
                            'aliasIndices': [0, 1],
                            'valueIndices': [],
                        },
                        {
                            'aliasIndices': [-6, -5],
                            'valueIndices': [0, 1],
                        },
                    ]
                }],
            }
        }
        rows = preprocess.decode_viz_table(seg_store, viz_data)
        self.assertEqual(
            rows,
            [
                {
                    'Product': '0--All Merchandise',
                    'Unit': 'Millions of USD',
                    'Country': 'China',
                    'Flow': 'Exports',
                    'SUM(Trade Value )': 100.5,
                    'YEAR(Year)': 2024,
                },
                {
                    'Product': '0--All Merchandise',
                    'Unit': 'Millions of USD',
                    'Country': 'China',
                    'Flow': 'Exports',
                    'SUM(Trade Value )': 120.25,
                    'YEAR(Year)': 2025,
                },
            ],
        )

    def test_preprocess_skips_nonzero_slice_without_viz_data(self):
        fixture_path = os.path.join(_TEST_DATA_DIR,
                                    'us_ita_country_trade_balance_raw.jsonl')
        with open(fixture_path, 'r', encoding='utf-8') as fp:
            records = [json.loads(line) for line in fp if line.strip()]

        # Remove vizData from idx=1 slice while keeping selectionSummary.
        for rec in records:
            if rec.get('event') == 'select_filter_index' and rec.get(
                    'idx') == 1:
                body = json.loads(rec['body'])
                zones = body['vqlCmdResponse']['layoutStatus'][
                    'applicationPresModel']['workbookPresModel'][
                        'dashboardPresModel']['zones']
                zones['30']['presModelHolder']['visual'] = {}
                rec['body'] = json.dumps(body)

        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_path = os.path.join(tmp_dir, 'modified.jsonl')
            with open(raw_path, 'w', encoding='utf-8') as fp:
                for rec in records:
                    fp.write(json.dumps(rec) + '\n')
            csv_dir = os.path.join(tmp_dir, 'csv')
            out_path = preprocess.preprocess_slice_table(
                partner_type='country',
                flow='Trade Balance',
                raw_dir=tmp_dir,
                output_dir=csv_dir,
                raw_path=raw_path,
            )
            with open(out_path, encoding='utf-8', newline='') as fp:
                rows = list(csv.reader(fp))
            # Only idx=0 rows remain; idx=0's rows are NOT duplicated for idx=1.
            self.assertEqual(len(rows), 3)
            self.assertEqual(
                [row[3] for row in rows[1:]],
                ['0--All Merchandise', '0--All Merchandise'],
            )

    def test_preprocess_enforces_max_filter_slices(self):
        fixture_path = os.path.join(_TEST_DATA_DIR,
                                    'us_ita_country_trade_balance_raw.jsonl')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(preprocess, 'MAX_FILTER_SLICES', 1):
                with self.assertRaises(RuntimeError) as ctx:
                    preprocess.preprocess_slice_table(
                        partner_type='country',
                        flow='Trade Balance',
                        raw_dir=_TEST_DATA_DIR,
                        output_dir=tmp_dir,
                        raw_path=fixture_path,
                        max_slices=0,
                    )
                self.assertIn('MAX_FILTER_SLICES', str(ctx.exception))

            out_path = preprocess.preprocess_slice_table(
                partner_type='country',
                flow='Trade Balance',
                raw_dir=_TEST_DATA_DIR,
                output_dir=tmp_dir,
                raw_path=fixture_path,
                max_slices=1,
            )
            with open(out_path, encoding='utf-8', newline='') as fp:
                rows = list(csv.reader(fp))
            self.assertEqual(len(rows), 3)

    def test_format_trade_value_and_write_csv_atomic(self):
        self.assertEqual(preprocess.format_trade_value(-0.0), '0')
        self.assertEqual(preprocess.format_trade_value(12.340000), '12.34')
        self.assertEqual(preprocess.format_trade_value('%null%'), '%null%')
        self.assertEqual(preprocess.format_trade_value(None), '')
        self.assertEqual(preprocess.format_trade_value(''), '')

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = os.path.join(tmp_dir, 'out.csv')
            preprocess.write_csv_atomic(out_path, ['A', 'B'], [['1', '2']])
            preprocess.write_csv_atomic(out_path, ['A', 'B'], [['3', '4']])
            with open(out_path, encoding='utf-8', newline='') as fp:
                self.assertEqual(list(csv.reader(fp)), [['A', 'B'], ['3', '4']])

    def test_preprocess_raises_on_empty_raw_capture(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            empty_raw = os.path.join(tmp_dir, 'empty.jsonl')
            with open(empty_raw, 'w', encoding='utf-8') as fp:
                fp.write(json.dumps({'event': 'metadata'}) + '\n')
            csv_dir = os.path.join(tmp_dir, 'csv')
            with self.assertRaises(RuntimeError) as ctx:
                preprocess.preprocess_slice_table(
                    partner_type='country',
                    flow='Exports',
                    raw_dir=tmp_dir,
                    output_dir=csv_dir,
                    raw_path=empty_raw,
                )
            self.assertIn('No observations decoded', str(ctx.exception))
            self.assertFalse(os.path.exists(csv_dir))


if __name__ == '__main__':
    unittest.main()
