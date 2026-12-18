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
import gzip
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
from statvar_imports.us_ita.economic_activity import preprocess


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


def _mock_landing_download(html_by_url: dict[str, str]):
    """Returns a side_effect for download_util.download_file_from_url."""

    def fake_download_file(url, **kwargs):
        output_file = kwargs['output_file']
        os.makedirs(os.path.dirname(output_file), exist_ok=True)
        with open(output_file, 'w', encoding='utf-8') as fp:
            fp.write(html_by_url[url])
        return output_file

    return fake_download_file


class DownloadTest(unittest.TestCase):

    def test_discover_tableau_vizql_base_success(self):
        html_body = (
            '<html><head><title>TradeStats Express</title></head><body>'
            '<iframe src="https://www.googletagmanager.com/ns.html?id=GTM"></iframe>'
            '<iframe src="https://tsereports.trade.gov/views/'
            'NationalAnnualDashboardLive_16421803529230/U_S_TradebyPartners'
            '?%3Atoolbar=yes&amp;%3Aembed=true"></iframe>'
            '</body></html>')
        with tempfile.TemporaryDirectory() as tmp_dir:
            landing_path = os.path.join(tmp_dir, 'landing_country.html')
            with mock.patch.object(
                    download.download_util,
                    'download_file_from_url',
                    side_effect=_mock_landing_download(
                        {download.PARTNERS_LANDING_URL: html_body}),
            ) as mock_dl:
                vizql_base = download.discover_tableau_vizql_base(
                    download.PARTNERS_LANDING_URL,
                    landing_path,
                )
            self.assertEqual(
                vizql_base,
                'https://tsereports.trade.gov/vizql/w/'
                'NationalAnnualDashboardLive_16421803529230/v/U_S_TradebyPartners',
            )
            mock_dl.assert_called_once()
            self.assertTrue(os.path.exists(landing_path))
            with open(landing_path, 'r', encoding='utf-8') as fp:
                self.assertEqual(fp.read(), html_body)

    def test_discover_tableau_vizql_base_errors_preserve_saved_html(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            soft_404_path = os.path.join(tmp_dir, 'soft_404.html')
            soft_404_html = (
                '<html><head><title>Page Not Found | trade.gov</title></head>'
                '<body>Sorry, page not found.</body></html>')
            with mock.patch.object(
                    download.download_util,
                    'download_file_from_url',
                    side_effect=_mock_landing_download(
                        {download.PARTNERS_LANDING_URL: soft_404_html}),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    download.discover_tableau_vizql_base(
                        download.PARTNERS_LANDING_URL,
                        soft_404_path,
                    )
            self.assertIn('Soft 404', str(ctx.exception))
            self.assertTrue(os.path.exists(soft_404_path))

            missing_path = os.path.join(tmp_dir, 'missing_iframe.html')
            no_iframe_html = (
                '<html><head><title>OK</title></head>'
                '<body><iframe src="https://example.com/other"></iframe>'
                '</body></html>')
            with mock.patch.object(
                    download.download_util,
                    'download_file_from_url',
                    side_effect=_mock_landing_download(
                        {download.PRODUCTS_LANDING_URL: no_iframe_html}),
            ):
                with self.assertRaises(RuntimeError) as ctx2:
                    download.discover_tableau_vizql_base(
                        download.PRODUCTS_LANDING_URL,
                        missing_path,
                    )
            self.assertIn('No Tableau /views/ iframe found',
                          str(ctx2.exception))

            with mock.patch.object(
                    download.download_util,
                    'download_file_from_url',
                    return_value=None,
            ):
                with self.assertRaises(RuntimeError) as ctx3:
                    download.discover_tableau_vizql_base(
                        download.PARTNERS_LANDING_URL,
                        os.path.join(tmp_dir, 'failed.html'),
                    )
            self.assertIn('download_util', str(ctx3.exception))

    @mock.patch('time.sleep')
    def test_request_with_retry_backoff_4xx_fail_fast_and_saves_error_body(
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
        with tempfile.TemporaryDirectory() as tmp_dir:
            err_file = os.path.join(tmp_dir, 'err.txt')
            resp = download.request_with_retry(
                session,
                'GET',
                'https://example.org/data',
                retries=4,
                retry_delay=1.5,
                error_save_path=err_file,
            )
            self.assertEqual(resp.text, 'ok')
            self.assertEqual(session.request.call_count, 4)
            self.assertEqual(
                [call.args[0] for call in mock_sleep.call_args_list],
                [1.5, 3.0, 6.0],
            )
            self.assertTrue(os.path.exists(err_file))
            with open(err_file, 'r', encoding='utf-8') as fp:
                self.assertIn('status_code=429', fp.read())

            # Permanent 404 fails fast with zero retries and saves error body.
            mock_sleep.reset_mock()
            session.request.reset_mock()
            err_404 = os.path.join(tmp_dir, 'err_404.txt')
            session.request.side_effect = [_make_response(404, text='missing')]
            with self.assertRaises(RuntimeError) as ctx:
                download.request_with_retry(
                    session,
                    'POST',
                    'https://example.org/missing',
                    retries=3,
                    retry_delay=1.5,
                    error_save_path=err_404,
                )
            self.assertEqual(session.request.call_count, 1)
            mock_sleep.assert_not_called()
            self.assertIsNotNone(ctx.exception.__cause__)
            with open(err_404, 'r', encoding='utf-8') as fp:
                body = fp.read()
                self.assertIn('status_code=404', body)
                self.assertIn('missing', body)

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
            sheet_id = 'U.S. Trade by Partners'
            qf_ws = 'Table-Trade by Product'
            table_ws = 'Table-Trade by Product'
            qf_fn = '[ds].[Product]'
            init_sel = '0--All Merchandise'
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
            sheet_id = 'U.S. Trade by Products'
            qf_ws = 'Bar Chart-Trade by Country Top Products'
            table_ws = 'Table-Trade by Country'
            qf_fn = '[ds].[Country]'
            init_sel = 'World'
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

    def test_download_all_and_slice_raw_end_to_end(self):
        landing_html_by_url = {
            download.PARTNERS_LANDING_URL:
                ('<iframe src="https://tsereports.trade.gov/views/Wb1/'
                 'U_S_TradebyPartners?:embed=true"></iframe>'),
            download.PRODUCTS_LANDING_URL:
                ('<iframe src="https://tsereports.trade.gov/views/Wb1/'
                 'U_S_TradebyProducts?:embed=true"></iframe>'),
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            csv_dir = os.path.join(tmp_dir, 'csv')

            with mock.patch.object(
                    download.download_util,
                    'download_file_from_url',
                    side_effect=_mock_landing_download(landing_html_by_url),
            ):
                country_raw = download.download_slice_raw(
                    partner_type='country',
                    flow='Trade Balance',
                    raw_dir=raw_dir,
                    session_factory=lambda: self._build_mock_session(
                        partner_type='country'),
                )
                geo_raw = download.download_slice_raw(
                    partner_type='geo_region',
                    flow='Exports',
                    raw_dir=raw_dir,
                    session_factory=lambda: self._build_mock_session(
                        partner_type='geo_region'),
                )

            self.assertTrue(
                os.path.exists(os.path.join(raw_dir, 'landing_country.html')))
            self.assertTrue(
                os.path.exists(os.path.join(raw_dir,
                                            'landing_geo_region.html')))
            self.assertEqual(os.path.basename(country_raw),
                             'us_ita_country_trade_balance_raw.jsonl.gz')
            self.assertEqual(os.path.basename(geo_raw),
                             'us_ita_geo_region_exports_raw.jsonl.gz')

            with gzip.open(country_raw, 'rt', encoding='utf-8') as fp:
                events = [json.loads(line)['event'] for line in fp]
            self.assertEqual(events[:4], [
                'metadata',
                'start_session',
                'bootstrap_session',
                'set_parameter',
            ])
            self.assertIn('select_filter_index', events)

            out_country = preprocess.preprocess_slice_table(
                partner_type='country',
                flow='Trade Balance',
                raw_dir=raw_dir,
                output_dir=csv_dir,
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
                raw_dir=raw_dir,
                output_dir=csv_dir,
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

            # Verify download_all discovers landing page once per partner_type.
            all_raw_dir = os.path.join(tmp_dir, 'all_raw')
            with mock.patch.object(
                    download.download_util,
                    'download_file_from_url',
                    side_effect=_mock_landing_download(landing_html_by_url),
            ) as mock_dl:
                written = download.download_all(
                    raw_dir=all_raw_dir,
                    partner_types=['country'],
                    flows=['Exports', 'Imports'],
                    session_factory=lambda: self._build_mock_session(
                        partner_type='country'),
                )
            self.assertEqual(mock_dl.call_count, 1)
            self.assertEqual(len(written), 2)

    def test_download_flow_raises_on_empty_result(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(RuntimeError) as ctx:
                download.download_slice_raw(
                    partner_type='country',
                    flow='Exports',
                    raw_dir=tmp_dir,
                    vizql_base=
                    'https://tsereports.trade.gov/vizql/w/Wb1/v/U_S_TradebyPartners',
                    session_factory=lambda: self._build_mock_session(
                        partner_type='country', empty_slice=True),
                )
            self.assertIn('No slices downloaded', str(ctx.exception))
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

    def test_select_filter_index_and_empty_slice_skipped_in_preprocess(self):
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
        self.assertEqual(client.select_filter_index(0),
                         ('0--All Merchandise', True))
        self.assertEqual(client.select_filter_index(1),
                         ('511--Newspapers & Other Published Matter', False))
        self.assertEqual(client.select_filter_index(2), (None, False))

        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            csv_dir = os.path.join(tmp_dir, 'csv')
            download.download_slice_raw(
                partner_type='country',
                flow='Exports',
                raw_dir=raw_dir,
                vizql_base=
                'https://tsereports.trade.gov/vizql/w/Wb1/v/U_S_TradebyPartners',
                session_factory=lambda: self._build_multi_slice_country_session(
                    num_slices=3, missing_viz_slice_idx=1),
            )
            out_path = preprocess.preprocess_slice_table(
                partner_type='country',
                flow='Exports',
                raw_dir=raw_dir,
                output_dir=csv_dir,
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
        vizql_base = 'https://tsereports.trade.gov/vizql/w/Wb1/v/U_S_TradebyPartners'
        with mock.patch.object(download, 'MAX_FILTER_SLICES', 2):
            with tempfile.TemporaryDirectory() as tmp_dir:
                over_limit_session = self._build_multi_slice_country_session(
                    num_slices=3)
                with self.assertRaises(RuntimeError) as ctx:
                    download.download_slice_raw(
                        partner_type='country',
                        flow='Exports',
                        raw_dir=tmp_dir,
                        max_slices=0,
                        vizql_base=vizql_base,
                        session_factory=lambda: over_limit_session,
                    )
                self.assertIn('MAX_FILTER_SLICES', str(ctx.exception))
                self.assertEqual(os.listdir(tmp_dir), [])

            with tempfile.TemporaryDirectory() as tmp_dir:
                raw_dir = os.path.join(tmp_dir, 'raw')
                csv_dir = os.path.join(tmp_dir, 'csv')
                capped_session = self._build_multi_slice_country_session(
                    num_slices=3)
                download.download_slice_raw(
                    partner_type='country',
                    flow='Exports',
                    raw_dir=raw_dir,
                    max_slices=1,
                    vizql_base=vizql_base,
                    session_factory=lambda: capped_session,
                )
                out_path = preprocess.preprocess_slice_table(
                    partner_type='country',
                    flow='Exports',
                    raw_dir=raw_dir,
                    output_dir=csv_dir,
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

            with tempfile.TemporaryDirectory() as tmp_dir:
                raw_dir = os.path.join(tmp_dir, 'raw')
                csv_dir = os.path.join(tmp_dir, 'csv')
                exact_session = self._build_multi_slice_country_session(
                    num_slices=2)
                download.download_slice_raw(
                    partner_type='country',
                    flow='Exports',
                    raw_dir=raw_dir,
                    max_slices=0,
                    vizql_base=vizql_base,
                    session_factory=lambda: exact_session,
                )
                out_path = preprocess.preprocess_slice_table(
                    partner_type='country',
                    flow='Exports',
                    raw_dir=raw_dir,
                    output_dir=csv_dir,
                )
                with open(out_path, encoding='utf-8', newline='') as fp:
                    rows = list(csv.reader(fp))
                self.assertEqual(len(rows), 3)


if __name__ == '__main__':
    unittest.main()
