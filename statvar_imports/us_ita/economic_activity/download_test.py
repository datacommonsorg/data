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
"""Unit tests for US ITA TradeStats Express download.py."""

import csv
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

_CODEDIR = os.path.dirname(os.path.abspath(__file__))
_REPODIR = os.path.abspath(os.path.join(_CODEDIR, '../../..'))
if _REPODIR not in sys.path:
    sys.path.insert(0, _REPODIR)

from statvar_imports.us_ita.economic_activity import download


def _make_response(
    status_code: int,
    *,
    text: str = '',
    json_data: dict | None = None,
) -> mock.MagicMock:
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    if json_data is not None:
        resp.json.return_value = json_data
        resp.text = text or json.dumps(json_data)
    else:
        resp.text = text
        resp.json.side_effect = ValueError('Not JSON')
    return resp


def _encode_bootstrap(chunk0: dict, chunk1: dict) -> str:
    s0 = json.dumps(chunk0)
    s1 = json.dumps(chunk1)
    return f'{len(s0)};{s0}{len(s1)};{s1}'


def _make_viz_data(
    columns: list[tuple[str | None, str | None]],
    col_indices: list[tuple[list[int], list[int]]],
) -> dict:
    viz_cols = []
    viz_pane_cols = []
    for idx, (caption, data_type) in enumerate(columns):
        viz_cols.append({
            'fieldCaption': caption,
            'dataType': data_type,
            'paneIndices': [0],
            'columnIndices': [idx],
        })
        alias_idx, val_idx = col_indices[idx]
        viz_pane_cols.append({
            'aliasIndices': alias_idx,
            'valueIndices': val_idx,
        })
    return {
        'paneColumnsData': {
            'vizDataColumns': viz_cols,
            'paneColumnsList': [{
                'vizPaneColumns': viz_pane_cols
            }],
        }
    }


class DownloadTest(unittest.TestCase):

    def test_discover_tableau_vizql_base_success(self):
        html_body = (
            '<html><head><title>TradeStats Express</title></head><body>'
            '<iframe src="https://www.googletagmanager.com/ns.html?id=GTM"></iframe>'
            '<iframe src="https://tsereports.trade.gov/views/'
            'NationalAnnualDashboardLive_16421803529230/U_S_TradebyPartners'
            '?%3Atoolbar=yes&amp;%3Aembed=true"></iframe>'
            '</body></html>')
        session = mock.MagicMock(spec=requests.Session)
        session.request.return_value = _make_response(200, text=html_body)

        vizql_base = download.discover_tableau_vizql_base(
            session,
            download.PARTNERS_LANDING_URL,
        )
        self.assertEqual(
            vizql_base,
            'https://tsereports.trade.gov/vizql/w/'
            'NationalAnnualDashboardLive_16421803529230/v/U_S_TradebyPartners',
        )

    def test_discover_tableau_vizql_base_soft_404_and_missing_iframe(self):
        session = mock.MagicMock(spec=requests.Session)
        session.request.return_value = _make_response(
            200,
            text='<html><head><title>Page Not Found | trade.gov</title></head>'
            '<body>Sorry, page not found.</body></html>',
        )
        with self.assertRaises(RuntimeError) as ctx:
            download.discover_tableau_vizql_base(
                session,
                download.PARTNERS_LANDING_URL,
            )
        self.assertIn('Soft 404', str(ctx.exception))

        session.request.return_value = _make_response(
            200,
            text='<html><head><title>OK</title></head>'
            '<body><iframe src="https://example.com/other"></iframe></body></html>',
        )
        with self.assertRaises(RuntimeError) as ctx2:
            download.discover_tableau_vizql_base(
                session,
                download.PRODUCTS_LANDING_URL,
            )
        self.assertIn('No Tableau /views/ iframe found', str(ctx2.exception))

    def test_parse_bootstrap_chunks_valid_and_malformed(self):
        raw = _encode_bootstrap({'a': 1}, {'b': [2, 3]})
        chunks = download.parse_bootstrap_chunks(raw)
        self.assertEqual(chunks, [{'a': 1}, {'b': [2, 3]}])

        for bad_input in ['', '5;{}', 'abc;{}', '5;{"a":1}']:
            with self.assertRaises(ValueError):
                download.parse_bootstrap_chunks(bad_input)

    def test_update_data_segments_insert_replace_and_delete(self):
        seg_store: dict = {}
        download.update_data_segments(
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

        # None deletes segment '1', non-None replaces segment '0'.
        download.update_data_segments(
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
        viz_data = _make_viz_data(
            [
                (None, None),
                ('Product ', 'cstring'),
                ('Unit', 'cstring'),
                ('Country', 'cstring'),
                ('Flow', 'cstring'),
                ('SUM(Trade Value )', 'real'),
                ('YEAR(Year)', 'integer'),
            ],
            [
                ([], []),
                ([0, 0], []),
                ([2, 2], []),
                ([3, 3], []),
                ([1, 1], []),
                ([0, 1], []),
                # Negative indices point into concatenated cstring: -6 -> '2024',
                # -5 -> '2025'; valueIndices point into integer: 0 -> 2024, 1 -> 2025.
                ([-6, -5], [0, 1]),
            ],
        )
        rows = download.decode_viz_table(seg_store, viz_data)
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

    @mock.patch('time.sleep')
    def test_request_with_retry_transient_backoff_and_4xx_fail_fast(
        self,
        mock_sleep,
    ):
        session = mock.MagicMock(spec=requests.Session)
        session.request.side_effect = [
            requests.ConnectionError('reset'),
            _make_response(503, text='busy'),
            _make_response(429, text='slow down'),
            _make_response(200, text='ok'),
        ]
        resp = download.request_with_retry(
            session,
            'GET',
            'https://example.org/data',
            retries=4,
            retry_delay=1.5,
        )
        self.assertEqual(resp.text, 'ok')
        self.assertEqual(session.request.call_count, 4)
        self.assertEqual(
            [call.args[0] for call in mock_sleep.call_args_list],
            [1.5, 3.0, 6.0],
        )

        # Permanent 404 fails fast with zero retries and zero sleep.
        mock_sleep.reset_mock()
        session.request.reset_mock()
        session.request.side_effect = [_make_response(404, text='missing')]
        with self.assertRaises(RuntimeError) as ctx:
            download.request_with_retry(
                session,
                'GET',
                'https://example.org/missing',
                retries=3,
                retry_delay=1.5,
            )
        self.assertEqual(session.request.call_count, 1)
        mock_sleep.assert_not_called()
        self.assertIsNotNone(ctx.exception.__cause__)

    def _build_mock_session(
        self,
        *,
        partner_type: str,
        empty_slice: bool = False,
    ) -> mock.MagicMock:
        session = mock.MagicMock(spec=requests.Session)
        session.__enter__.return_value = session
        session.__exit__.return_value = False

        if partner_type == 'country':
            view_name = 'U_S_TradebyPartners'
            sheet_id = 'U.S. Trade by Partners'
            qf_ws = 'Table-Trade by Product'
            table_ws = 'Table-Trade by Product'
            qf_fn = '[ds].[Product]'
            init_sel = '0--All Merchandise'
            landing_html = (
                '<iframe src="https://tsereports.trade.gov/views/Wb1/'
                f'{view_name}?:embed=true"></iframe>')
            cols = [
                (None, None),
                ('Product ', 'cstring'),
                ('Unit', 'cstring'),
                ('Country', 'cstring'),
                ('Flow', 'cstring'),
                ('SUM(Trade Value )', 'real'),
                ('YEAR(Year)', 'integer'),
            ]
            boot_viz = _make_viz_data(
                cols,
                [
                    ([], []),
                    ([0, 0], []),
                    ([2, 2], []),
                    ([3, 4], []),
                    ([1, 1], []),
                    ([0, 1], []),
                    ([0, 1], [0, 1]),
                ],
            )
            boot_segs = {
                '0': {
                    'dataColumns': [
                        {
                            'dataType':
                                'cstring',
                            'dataValues': [
                                '0--All Merchandise',
                                'Trade Balance',
                                'Millions of USD',
                                'World',
                                'China',
                            ],
                        },
                        {
                            'dataType': 'integer',
                            'dataValues': [2009, 2025],
                        },
                        {
                            'dataType': 'real',
                            'dataValues': [-500.25, 10.0],
                        },
                    ]
                }
            }
            idx1_viz = _make_viz_data(
                cols,
                [
                    ([], []),
                    ([0], []),
                    ([2], []),
                    ([3], []),
                    ([1], []),
                    ([0], []),
                    ([0], [0]),
                ],
            )
            idx1_segs = {
                '0': {
                    'dataColumns': [
                        {
                            'dataType':
                                'cstring',
                            'dataValues': [
                                '111--Agricultural Products',
                                'Trade Balance',
                                'Millions of USD',
                                'World',
                            ],
                        },
                        {
                            'dataType': 'integer',
                            'dataValues': [2025],
                        },
                        {
                            'dataType': 'real',
                            'dataValues': [123.5],
                        },
                    ]
                }
            }
            idx1_sel = '111--Agricultural Products'
        else:
            view_name = 'U_S_TradebyProducts'
            sheet_id = 'U.S. Trade by Products'
            qf_ws = 'Bar Chart-Trade by Country Top Products'
            table_ws = 'Table-Trade by Country'
            qf_fn = '[ds].[Country]'
            init_sel = 'World'
            landing_html = (
                '<iframe src="https://tsereports.trade.gov/views/Wb1/'
                f'{view_name}?:embed=true"></iframe>')
            cols = [
                (None, None),
                ('Product ', 'cstring'),
                ('Unit', 'cstring'),
                ('Country', 'cstring'),
                ('Flow', 'cstring'),
                ('Product Classification', 'cstring'),
                ('SUM(Trade Value )', 'real'),
                ('YEAR(Year)', 'integer'),
            ]
            boot_viz = _make_viz_data(
                cols,
                [
                    ([], []),
                    ([0], []),
                    ([2], []),
                    ([4], []),
                    ([1], []),
                    ([3], []),
                    ([0], []),
                    ([0], [0]),
                ],
            )
            boot_segs = {
                '0': {
                    'dataColumns': [
                        {
                            'dataType':
                                'cstring',
                            'dataValues': [
                                '0--All Merchandise',
                                'Exports',
                                'Millions of USD',
                                'NAICS - 3',
                                'World',
                            ],
                        },
                        {
                            'dataType': 'integer',
                            'dataValues': [2025],
                        },
                        {
                            'dataType': 'real',
                            'dataValues': [999.0],
                        },
                    ]
                }
            }
            idx0_viz = _make_viz_data(
                cols,
                [
                    ([], []),
                    ([0, 5], []),
                    ([2, 2], []),
                    ([4, 4], []),
                    ([1, 1], []),
                    ([3, 3], []),
                    ([0, 1], []),
                    ([0, 1], [0, 1]),
                ],
            )
            idx0_segs = {
                '0': {
                    'dataColumns': [
                        {
                            'dataType':
                                'cstring',
                            'dataValues': [
                                '0--All Merchandise',
                                'Exports',
                                'Millions of USD',
                                'NAICS - 3',
                                'Africa',
                            ],
                        },
                        {
                            'dataType': 'integer',
                            'dataValues': [2009, 2025],
                        },
                        {
                            'dataType': 'real',
                            'dataValues': [10.25, 20.5],
                        },
                    ]
                },
                '1': {
                    'dataColumns': [{
                        'dataType': 'cstring',
                        'dataValues': ['111--Agricultural Products'],
                    }]
                },
            }
            idx0_sel = 'Africa'

        chunk0 = {
            'worldUpdate': {
                'applicationPresModel': {
                    'workbookPresModel': {
                        'dashboardPresModel': {
                            'zones': {
                                '10': {
                                    'presModelHolder': {
                                        'parameterControl': {
                                            'fieldCaption':
                                                'Start Year Parameter',
                                            'parameterName':
                                                '[Parameters].[yr]',
                                        }
                                    }
                                },
                                '11': {
                                    'presModelHolder': {
                                        'parameterControl': {
                                            'fieldCaption':
                                                'Classification',
                                            'parameterName':
                                                '[Parameters].[cls]',
                                        }
                                    }
                                },
                                '12': {
                                    'presModelHolder': {
                                        'parameterControl': {
                                            'fieldCaption':
                                                'Region Type',
                                            'parameterName':
                                                '[Parameters].[reg]',
                                        }
                                    }
                                },
                                '13': {
                                    'presModelHolder': {
                                        'parameterControl': {
                                            'fieldCaption':
                                                'Trade Flow Parameter',
                                            'parameterName':
                                                '[Parameters].[flow]',
                                        }
                                    }
                                },
                                '20': {
                                    'worksheet': qf_ws,
                                    'presModelHolder': {
                                        'quickFilterDisplay': {
                                            'quickFilter': {
                                                'fn': qf_fn,
                                                'selectionSummary': init_sel,
                                            }
                                        }
                                    },
                                },
                                '30': {
                                    'worksheet': table_ws,
                                    'presModelHolder': {
                                        'visual': {}
                                    },
                                },
                            }
                        }
                    }
                }
            }
        }
        chunk1 = {
            'secondaryInfo': {
                'presModelMap': {
                    'dataDictionary': {
                        'presModelHolder': {
                            'genDataDictionaryPresModel': {
                                'dataSegments': boot_segs,
                            }
                        }
                    },
                    'vizData': {
                        'presModelHolder': {
                            'genPresModelMapPresModel': {
                                'presModelMap': {
                                    table_ws: {
                                        'presModelHolder': {
                                            'genVizDataPresModel': boot_viz,
                                        }
                                    }
                                }
                            }
                        }
                    },
                }
            }
        }

        def fake_request(method, url, **kwargs):
            data = kwargs.get('data') or {}
            if method == 'GET':
                return _make_response(200, text=landing_html)
            if 'startSession/viewing' in url:
                return _make_response(
                    200,
                    json_data={
                        'sessionid': 'SESS-1',
                        'sheetId': sheet_id,
                    },
                )
            if 'bootstrapSession' in url:
                return _make_response(200,
                                      text=_encode_bootstrap(chunk0, chunk1))
            if 'set-parameter-value' in url:
                return _make_response(
                    200,
                    json_data={
                        'vqlCmdResponse': {
                            'layoutStatus': {
                                'applicationPresModel': {}
                            }
                        }
                    },
                )
            if 'categorical-filter-by-index' in url:
                filter_idx = json.loads(data['filterIndices'])[0]
                if empty_slice:
                    return _make_response(
                        200,
                        json_data={
                            'vqlCmdResponse': {
                                'layoutStatus': {
                                    'applicationPresModel': {
                                        'workbookPresModel': {
                                            'dashboardPresModel': {
                                                'zones': {
                                                    '20': {
                                                        'presModelHolder': {
                                                            'quickFilterDisplay': {
                                                                'quickFilter': {
                                                                    'selectionSummary':
                                                                        '(None)',
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        },
                    )
                if partner_type == 'country':
                    if filter_idx == 0:
                        # Live Tableau omits workbookPresModel when idx=0 is
                        # already selected at bootstrap (no-op delta).
                        return _make_response(
                            200,
                            json_data={
                                'vqlCmdResponse': {
                                    'layoutStatus': {
                                        'applicationPresModel': {
                                            'renderMode': 'render-mode-client'
                                        }
                                    }
                                }
                            },
                        )
                    if filter_idx == 1:
                        return _make_response(
                            200,
                            json_data={
                                'vqlCmdResponse': {
                                    'layoutStatus': {
                                        'applicationPresModel': {
                                            'dataDictionary': {
                                                'dataSegments': idx1_segs
                                            },
                                            'workbookPresModel': {
                                                'dashboardPresModel': {
                                                    'zones': {
                                                        '20': {
                                                            'presModelHolder': {
                                                                'quickFilterDisplay': {
                                                                    'quickFilter': {
                                                                        'selectionSummary':
                                                                            idx1_sel
                                                                    }
                                                                }
                                                            }
                                                        },
                                                        '30': {
                                                            'presModelHolder': {
                                                                'visual': {
                                                                    'vizData':
                                                                        idx1_viz
                                                                }
                                                            }
                                                        },
                                                    }
                                                }
                                            },
                                        }
                                    }
                                }
                            },
                        )
                else:
                    if filter_idx == 0:
                        return _make_response(
                            200,
                            json_data={
                                'vqlCmdResponse': {
                                    'layoutStatus': {
                                        'applicationPresModel': {
                                            'dataDictionary': {
                                                'dataSegments': idx0_segs
                                            },
                                            'workbookPresModel': {
                                                'dashboardPresModel': {
                                                    'zones': {
                                                        '20': {
                                                            'presModelHolder': {
                                                                'quickFilterDisplay': {
                                                                    'quickFilter': {
                                                                        'selectionSummary':
                                                                            idx0_sel
                                                                    }
                                                                }
                                                            }
                                                        },
                                                        '30': {
                                                            'presModelHolder': {
                                                                'visual': {
                                                                    'vizData':
                                                                        idx0_viz
                                                                }
                                                            }
                                                        },
                                                    }
                                                }
                                            },
                                        }
                                    }
                                }
                            },
                        )
                return _make_response(
                    200,
                    json_data={
                        'vqlCmdResponse': {
                            'layoutStatus': {
                                'applicationPresModel': {
                                    'workbookPresModel': {
                                        'dashboardPresModel': {
                                            'zones': {
                                                '20': {
                                                    'presModelHolder': {
                                                        'quickFilterDisplay': {
                                                            'quickFilter': {
                                                                'selectionSummary':
                                                                    '(None)',
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    },
                )
            raise AssertionError(f'Unexpected request: {method} {url}')

        session.request.side_effect = fake_request
        return session

    def test_download_flow_country_and_geo_region_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            country_session = self._build_mock_session(partner_type='country')
            out_country = download.download_slice_table(
                partner_type='country',
                flow='Trade Balance',
                output_dir=tmp_dir,
                session_factory=lambda: country_session,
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

            geo_session = self._build_mock_session(partner_type='geo_region')
            out_geo = download.download_slice_table(
                partner_type='geo_region',
                flow='Exports',
                output_dir=tmp_dir,
                session_factory=lambda: geo_session,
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

    def test_download_flow_raises_on_empty_result(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            empty_session = self._build_mock_session(
                partner_type='country',
                empty_slice=True,
            )
            with self.assertRaises(RuntimeError) as ctx:
                download.download_slice_table(
                    partner_type='country',
                    flow='Exports',
                    output_dir=tmp_dir,
                    session_factory=lambda: empty_session,
                )
            self.assertIn('No observations downloaded', str(ctx.exception))
            self.assertEqual(os.listdir(tmp_dir), [])

    def _build_multi_slice_country_session(
        self,
        *,
        num_slices: int,
        missing_viz_slice_idx: int | None = None,
        no_change_slice_idx: int | None = None,
    ) -> mock.MagicMock:
        session = mock.MagicMock(spec=requests.Session)
        session.__enter__.return_value = session
        session.__exit__.return_value = False

        landing_html = ('<iframe src="https://tsereports.trade.gov/views/Wb1/'
                        'U_S_TradebyPartners?:embed=true"></iframe>')
        cols = [
            (None, None),
            ('Product ', 'cstring'),
            ('Unit', 'cstring'),
            ('Country', 'cstring'),
            ('Flow', 'cstring'),
            ('SUM(Trade Value )', 'real'),
            ('YEAR(Year)', 'integer'),
        ]
        boot_viz = _make_viz_data(
            cols,
            [
                ([], []),
                ([0], []),
                ([2], []),
                ([3], []),
                ([1], []),
                ([0], []),
                ([0], [0]),
            ],
        )
        boot_segs = {
            '0': {
                'dataColumns': [
                    {
                        'dataType':
                            'cstring',
                        'dataValues': [
                            '0--All Merchandise',
                            'Exports',
                            'Millions of USD',
                            'World',
                        ],
                    },
                    {
                        'dataType': 'integer',
                        'dataValues': [2024],
                    },
                    {
                        'dataType': 'real',
                        'dataValues': [100.0],
                    },
                ]
            }
        }
        chunk0 = {
            'worldUpdate': {
                'applicationPresModel': {
                    'workbookPresModel': {
                        'dashboardPresModel': {
                            'zones': {
                                '10': {
                                    'presModelHolder': {
                                        'parameterControl': {
                                            'fieldCaption':
                                                'Start Year Parameter',
                                            'parameterName':
                                                '[Parameters].[yr]',
                                        }
                                    }
                                },
                                '11': {
                                    'presModelHolder': {
                                        'parameterControl': {
                                            'fieldCaption':
                                                'Classification',
                                            'parameterName':
                                                '[Parameters].[cls]',
                                        }
                                    }
                                },
                                '12': {
                                    'presModelHolder': {
                                        'parameterControl': {
                                            'fieldCaption':
                                                'Region Type',
                                            'parameterName':
                                                '[Parameters].[reg]',
                                        }
                                    }
                                },
                                '13': {
                                    'presModelHolder': {
                                        'parameterControl': {
                                            'fieldCaption':
                                                'Trade Flow Parameter',
                                            'parameterName':
                                                '[Parameters].[flow]',
                                        }
                                    }
                                },
                                '20': {
                                    'worksheet': 'Table-Trade by Product',
                                    'presModelHolder': {
                                        'quickFilterDisplay': {
                                            'quickFilter': {
                                                'fn':
                                                    '[ds].[Product]',
                                                'selectionSummary':
                                                    '0--All Merchandise',
                                            }
                                        }
                                    },
                                },
                                '30': {
                                    'worksheet': 'Table-Trade by Product',
                                    'presModelHolder': {
                                        'visual': {}
                                    },
                                },
                            }
                        }
                    }
                }
            }
        }
        chunk1 = {
            'secondaryInfo': {
                'presModelMap': {
                    'dataDictionary': {
                        'presModelHolder': {
                            'genDataDictionaryPresModel': {
                                'dataSegments': boot_segs,
                            }
                        }
                    },
                    'vizData': {
                        'presModelHolder': {
                            'genPresModelMapPresModel': {
                                'presModelMap': {
                                    'Table-Trade by Product': {
                                        'presModelHolder': {
                                            'genVizDataPresModel': boot_viz,
                                        }
                                    }
                                }
                            }
                        }
                    },
                }
            }
        }

        def fake_request(method, url, **kwargs):
            data = kwargs.get('data') or {}
            if method == 'GET':
                return _make_response(200, text=landing_html)
            if 'startSession/viewing' in url:
                return _make_response(
                    200,
                    json_data={
                        'sessionid': 'SESS-MULTI',
                        'sheetId': 'U.S. Trade by Partners',
                    },
                )
            if 'bootstrapSession' in url:
                return _make_response(200,
                                      text=_encode_bootstrap(chunk0, chunk1))
            if 'set-parameter-value' in url:
                return _make_response(
                    200,
                    json_data={
                        'vqlCmdResponse': {
                            'layoutStatus': {
                                'applicationPresModel': {}
                            }
                        }
                    },
                )
            if 'categorical-filter-by-index' in url:
                filter_idx = json.loads(data['filterIndices'])[0]
                if filter_idx == 0:
                    return _make_response(
                        200,
                        json_data={
                            'vqlCmdResponse': {
                                'layoutStatus': {
                                    'applicationPresModel': {
                                        'renderMode': 'render-mode-client'
                                    }
                                }
                            }
                        },
                    )
                if filter_idx >= num_slices:
                    return _make_response(
                        200,
                        json_data={
                            'vqlCmdResponse': {
                                'layoutStatus': {
                                    'applicationPresModel': {
                                        'workbookPresModel': {
                                            'dashboardPresModel': {
                                                'zones': {
                                                    '20': {
                                                        'presModelHolder': {
                                                            'quickFilterDisplay': {
                                                                'quickFilter': {
                                                                    'selectionSummary':
                                                                        '(None)',
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        },
                    )
                if filter_idx == no_change_slice_idx:
                    return _make_response(
                        200,
                        json_data={
                            'vqlCmdResponse': {
                                'layoutStatus': {
                                    'applicationPresModel': {
                                        'workbookPresModel': {
                                            'dashboardPresModel': {
                                                'zones': {}
                                            }
                                        }
                                    }
                                }
                            }
                        },
                    )
                if filter_idx == missing_viz_slice_idx:
                    return _make_response(
                        200,
                        json_data={
                            'vqlCmdResponse': {
                                'layoutStatus': {
                                    'applicationPresModel': {
                                        'workbookPresModel': {
                                            'dashboardPresModel': {
                                                'zones': {
                                                    '20': {
                                                        'presModelHolder': {
                                                            'quickFilterDisplay': {
                                                                'quickFilter': {
                                                                    'selectionSummary':
                                                                        '511--Newspapers & Other Published Matter',
                                                                }
                                                            }
                                                        }
                                                    },
                                                    '30': {
                                                        'presModelHolder': {
                                                            'visual': {}
                                                        }
                                                    },
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        },
                    )
                product_name = f'{100 + filter_idx}--Product {filter_idx}'
                slice_segs = {
                    '0': {
                        'dataColumns': [
                            {
                                'dataType':
                                    'cstring',
                                'dataValues': [
                                    product_name,
                                    'Exports',
                                    'Millions of USD',
                                    'World',
                                ],
                            },
                            {
                                'dataType': 'integer',
                                'dataValues': [2024],
                            },
                            {
                                'dataType': 'real',
                                'dataValues': [100.0 + filter_idx],
                            },
                        ]
                    }
                }
                slice_viz = _make_viz_data(
                    cols,
                    [
                        ([], []),
                        ([0], []),
                        ([2], []),
                        ([3], []),
                        ([1], []),
                        ([0], []),
                        ([0], [0]),
                    ],
                )
                return _make_response(
                    200,
                    json_data={
                        'vqlCmdResponse': {
                            'layoutStatus': {
                                'applicationPresModel': {
                                    'dataDictionary': {
                                        'dataSegments': slice_segs
                                    },
                                    'workbookPresModel': {
                                        'dashboardPresModel': {
                                            'zones': {
                                                '20': {
                                                    'presModelHolder': {
                                                        'quickFilterDisplay': {
                                                            'quickFilter': {
                                                                'selectionSummary':
                                                                    product_name,
                                                            }
                                                        }
                                                    }
                                                },
                                                '30': {
                                                    'presModelHolder': {
                                                        'visual': {
                                                            'vizData': slice_viz
                                                        }
                                                    }
                                                },
                                            }
                                        }
                                    },
                                }
                            }
                        }
                    },
                )
            raise AssertionError(f'Unexpected request: {method} {url}')

        session.request.side_effect = fake_request
        return session

    def test_select_filter_index_does_not_reuse_stale_table_for_nonzero_slice(
        self,):
        session = self._build_multi_slice_country_session(
            num_slices=3,
            missing_viz_slice_idx=1,
            no_change_slice_idx=2,
        )
        client = download.TableauVizQLClient(
            session,
            'https://tsereports.trade.gov/vizql/w/Wb1/v/U_S_TradebyPartners',
        )
        client.start_session()
        sel0, viz0 = client.select_filter_index(0)
        self.assertEqual(sel0, '0--All Merchandise')
        self.assertIsNotNone(viz0)

        sel1, viz1 = client.select_filter_index(1)
        self.assertEqual(sel1, '511--Newspapers & Other Published Matter')
        self.assertIsNone(viz1)

        sel2, viz2 = client.select_filter_index(2)
        self.assertEqual((sel2, viz2), (None, None))

        # End-to-end: an empty slice at idx=1 skips cleanly without duplicating
        # idx=0's rows and continues downloading idx=2.
        with tempfile.TemporaryDirectory() as tmp_dir:
            e2e_session = self._build_multi_slice_country_session(
                num_slices=3,
                missing_viz_slice_idx=1,
            )
            out_path = download.download_slice_table(
                partner_type='country',
                flow='Exports',
                output_dir=tmp_dir,
                session_factory=lambda: e2e_session,
            )
            with open(out_path, encoding='utf-8', newline='') as fp:
                rows = list(csv.reader(fp))
            self.assertEqual(
                rows,
                [
                    ['Country', 'Flow', 'Unit', 'Product', 'Year', 'Value'],
                    [
                        'World',
                        'Exports',
                        'Millions of USD',
                        '0--All Merchandise',
                        '2024',
                        '100',
                    ],
                    [
                        'World',
                        'Exports',
                        'Millions of USD',
                        '102--Product 2',
                        '2024',
                        '102',
                    ],
                ],
            )

    def test_download_raises_when_exceeding_max_filter_slices(self):
        with mock.patch.object(download, 'MAX_FILTER_SLICES', 2):
            with tempfile.TemporaryDirectory() as tmp_dir:
                over_limit_session = self._build_multi_slice_country_session(
                    num_slices=3)
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_slice_table(
                        partner_type='country',
                        flow='Exports',
                        output_dir=tmp_dir,
                        max_slices=0,
                        session_factory=lambda: over_limit_session,
                    )
                self.assertIn('MAX_FILTER_SLICES', str(ctx.exception))
                self.assertEqual(os.listdir(tmp_dir), [])

            # Explicit max_slices > 0 intentionally caps without raising.
            with tempfile.TemporaryDirectory() as tmp_dir:
                capped_session = self._build_multi_slice_country_session(
                    num_slices=3)
                out_path = download.download_slice_table(
                    partner_type='country',
                    flow='Exports',
                    output_dir=tmp_dir,
                    max_slices=1,
                    session_factory=lambda: capped_session,
                )
                with open(out_path, encoding='utf-8', newline='') as fp:
                    rows = list(csv.reader(fp))
                self.assertEqual(
                    rows,
                    [
                        ['Country', 'Flow', 'Unit', 'Product', 'Year', 'Value'],
                        [
                            'World',
                            'Exports',
                            'Millions of USD',
                            '0--All Merchandise',
                            '2024',
                            '100',
                        ],
                    ],
                )

            # Exactly MAX_FILTER_SLICES slices succeeds when max_slices == 0.
            with tempfile.TemporaryDirectory() as tmp_dir:
                exact_session = self._build_multi_slice_country_session(
                    num_slices=2)
                out_path = download.download_slice_table(
                    partner_type='country',
                    flow='Exports',
                    output_dir=tmp_dir,
                    max_slices=0,
                    session_factory=lambda: exact_session,
                )
                with open(out_path, encoding='utf-8', newline='') as fp:
                    rows = list(csv.reader(fp))
                self.assertEqual(len(rows), 3)


if __name__ == '__main__':
    unittest.main()
