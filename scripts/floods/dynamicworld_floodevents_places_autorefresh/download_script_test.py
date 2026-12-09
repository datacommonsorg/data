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
"""Unit and integration tests for DynamicWorld_FloodEvents_Places_AutoRefresh."""

import csv
import datetime
import json
import os
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

import requests

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_TEST_DIR)))
for _path in (_REPO_ROOT, os.path.join(_REPO_ROOT, 'util')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from scripts.floods.dynamicworld_floodevents_places_autorefresh import download_script  # pylint: disable=wrong-import-position


class _FakeEEChain:
    """Minimal chainable mock recording Google Earth Engine API calls."""

    def __init__(
        self,
        calls=None,
        url='https://earthengine.example/tile:getPixels',
        download_url_error=None,
    ):
        self.calls = calls if calls is not None else []
        self._url = url
        self._download_url_error = download_url_error

    def filterDate(self, start_date, end_date):
        self.calls.append(('filterDate', start_date, end_date))
        return self

    def filterBounds(self, geom):
        self.calls.append(('filterBounds', geom))
        return self

    def select(self, band):
        self.calls.append(('select', band))
        return self

    def map(self, fn):
        self.calls.append(('map', callable(fn)))
        fn(self)
        return self

    def gte(self, threshold):
        self.calls.append(('gte', threshold))
        return self

    def eq(self, value):
        self.calls.append(('eq', value))
        return self

    def rename(self, name):
        self.calls.append(('rename', name))
        return self

    def max(self):
        self.calls.append(('max',))
        return self

    def updateMask(self, mask):
        self.calls.append(('updateMask', mask))
        return self

    def unmask(self, value):
        self.calls.append(('unmask', value))
        return self

    def toFloat(self):
        self.calls.append(('toFloat',))
        return self

    def getDownloadURL(self, params):
        self.calls.append(('getDownloadURL', params))
        if self._download_url_error is not None:
            raise self._download_url_error
        return self._url


class DownloadScriptTest(unittest.TestCase):
    """Tests for DynamicWorld_FloodEvents_Places_AutoRefresh download & SVObs."""

    def test_default_month_date_range(self):
        start, end = download_script.default_month_date_range(
            datetime.date(2026, 11, 24))
        self.assertEqual((start, end), ('2026-10-01', '2026-11-01'))

        jan_start, jan_end = download_script.default_month_date_range(
            datetime.date(2026, 1, 5))
        self.assertEqual((jan_start, jan_end), ('2025-12-01', '2026-01-01'))

    def test_default_ytd_date_range(self):
        start, end = download_script.default_ytd_date_range(
            datetime.date(2026, 11, 24))
        self.assertEqual((start, end), ('2026-01-01', '2026-11-01'))

        jan_start, jan_end = download_script.default_ytd_date_range(
            datetime.date(2027, 1, 5))
        self.assertEqual((jan_start, jan_end), ('2026-01-01', '2027-01-01'))

        feb_start, feb_end = download_script.default_ytd_date_range(
            datetime.date(2027, 2, 1))
        self.assertEqual((feb_start, feb_end), ('2027-01-01', '2027-02-01'))

    def test_iter_month_ranges_splits_multi_month(self):
        self.assertEqual(
            download_script.iter_month_ranges('2026-08-01', '2026-11-01'),
            [
                ('2026-08-01', '2026-09-01'),
                ('2026-09-01', '2026-10-01'),
                ('2026-10-01', '2026-11-01'),
            ],
        )

    def test_parse_bounds_and_global_tiles(self):
        self.assertEqual(
            download_script.parse_bounds('-60,-180,75,180'),
            (-60.0, -180.0, 75.0, 180.0),
        )
        for bad_bounds in (
                '-91,-180,75,180',
                '-60,-180,91,180',
                '-60,-181,75,180',
                '-60,-180,75,181',
                '10,0,10,10',
                '0,10,10,10',
                '10,20,30',
        ):
            with self.assertRaises(ValueError):
                download_script.parse_bounds(bad_bounds)
        tiles = download_script.generate_tiles(-60.0, -180.0, 75.0, 180.0, 4.0)
        self.assertEqual(len(tiles), 34 * 90)
        self.assertEqual(tiles[0], (-60.0, -180.0, -56.0, -176.0))
        self.assertEqual(tiles[-1], (72.0, 176.0, 75.0, 180.0))
        with self.assertRaises(ValueError):
            download_script.generate_tiles(0.0, 0.0, 1.0, 1.0, 1e-7)

    def test_build_events_config_matches_flood_pipeline_config(self):
        cfg = download_script._build_events_config(
            place_cache_file=
            'gs://datcom-prod-imports/place_cache/place_properties_cache_with_s2_10.pkl'
        )
        self.assertEqual(cfg['event_type'], 'FloodEvent')
        self.assertEqual(cfg['data_columns'], ['area'])
        self.assertEqual(cfg['input_rename_columns'],
                         {'date': 'observationDate'})
        self.assertEqual(cfg['date_column'], 'observationDate')
        self.assertEqual(cfg['place_column'], 's2CellId')
        self.assertEqual(cfg['output_delimiter'], ',')
        self.assertEqual(cfg['s2_level'], 10)
        self.assertEqual(cfg['max_overlap_distance_km'], 0)
        self.assertEqual(cfg['max_overlap_place_hop'], 2)
        self.assertEqual(cfg['max_event_interval_days'], 45)
        self.assertNotIn('max_event_duration_days', cfg)
        self.assertNotIn('max_event_places', cfg)
        self.assertTrue(cfg['aggregate_by_contained_in_place'])
        self.assertTrue(cfg['output_place_svobs'])
        self.assertEqual(cfg['output_place_svobs_properties'],
                         ['area', 'count'])
        self.assertEqual(cfg['output_place_svobs_dates'],
                         ['YYYY-MM-DD', 'YYYY-MM', 'YYYY'])

    def test_build_dynamic_world_flood_image_uses_google_dynamicworld_v1(self):
        calls = []
        fake_ee = mock.MagicMock()
        chain = _FakeEEChain(calls=calls)
        fake_ee.ImageCollection.return_value = chain
        fake_ee.Image.return_value = chain

        result = download_script.build_dynamic_world_flood_image(
            ee_module=fake_ee,
            start_date='2026-10-01',
            end_date='2026-11-01',
            region_geometry='geom',
        )
        self.assertIs(result, chain)
        fake_ee.ImageCollection.assert_called_once_with(
            'GOOGLE/DYNAMICWORLD/V1')
        self.assertIn(('filterDate', '2026-10-01', '2026-11-01'), calls)
        self.assertIn(('gte', 0.7), calls)
        self.assertIn(('max',), calls)
        self.assertIn(('unmask', 0), calls)

    def test_download_earthengine_tiles_parallel_and_skips_empty(self):
        fake_ee = mock.MagicMock()
        fake_ee.Geometry.Rectangle.side_effect = lambda coords: coords
        chain = _FakeEEChain(url='https://earthengine.example/a:getPixels')
        fake_ee.ImageCollection.return_value = chain
        fake_ee.Image.return_value = chain

        sessions_seen = []

        def _fake_download_file(url, output_folder, session=None, **_kwargs):
            sessions_seen.append(session)
            out = os.path.join(output_folder, 'tile.tif')
            with open(out, 'wb') as fh:
                fh.write(b'FAKE_TIFF')
            return True

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(
                    download_script.download_util_script,
                    'download_file',
                    side_effect=_fake_download_file,
            ), mock.patch.object(
                    download_script,
                    '_tile_has_flood_pixels',
                    return_value=True,
            ):
                paths = download_script.download_earthengine_tiles(
                    output_dir=tmp_dir,
                    start_date='2026-10-01',
                    end_date='2026-11-01',
                    bounds_str='24.0,84.0,28.0,92.0',
                    tile_size_deg=4.0,
                    max_workers=2,
                    ee_module=fake_ee,
                )
            self.assertEqual(len(paths), 2)
            self.assertEqual(len(sessions_seen), 2)
            for sess in sessions_seen:
                self.assertIsInstance(sess, requests.Session)
            for p in paths:
                self.assertTrue(os.path.exists(p))

        empty_chain = _FakeEEChain(download_url_error=RuntimeError(
            'Image.clipToBoundsAndScale: Image has no bands.'))
        fake_ee.ImageCollection.return_value = empty_chain
        fake_ee.Image.return_value = empty_chain
        with tempfile.TemporaryDirectory() as tmp_dir:
            self.assertEqual(
                download_script.download_earthengine_tiles(
                    output_dir=tmp_dir,
                    start_date='2026-10-01',
                    end_date='2026-11-01',
                    bounds_str='24.0,84.0,26.0,86.0',
                    tile_size_deg=4.0,
                    max_workers=1,
                    ee_module=fake_ee,
                ),
                [],
            )

    def test_consolidate_place_svobs_csvs_supports_p1m_and_p1y(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            csv1 = os.path.join(tmp_dir, 'a.csv')
            out = os.path.join(tmp_dir, 'consolidated.csv')
            with open(csv1, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow([
                    'observationAbout', 'observationDate', 'observationPeriod',
                    'area', 'count'
                ])
                w.writerow(['country/IND', '2026-10', 'P1M', '10.5', '2'])
                w.writerow(['country/IND', '2026', 'P1Y', '10.5', '2'])
                w.writerow(['country/IND', '2026', 'P1Y', '10.5', '2'])

            count = download_script._consolidate_place_svobs_csvs([csv1], out)
            self.assertEqual(count, 2)
            with open(out, 'r', encoding='utf-8') as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]['observationPeriod'], 'P1Y')
            self.assertEqual(rows[1]['observationPeriod'], 'P1M')

    def test_consolidate_place_svobs_csvs_raises_on_conflicting_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            csv1 = os.path.join(tmp_dir, 'a.csv')
            out = os.path.join(tmp_dir, 'consolidated.csv')
            with open(csv1, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow([
                    'observationAbout', 'observationDate', 'observationPeriod',
                    'area', 'count'
                ])
                w.writerow(['country/IND', '2026-10', 'P1M', '10.5', '2'])
                w.writerow(['country/IND', '2026-10', 'P1M', '99.0', '3'])

            with self.assertRaises(ValueError):
                download_script._consolidate_place_svobs_csvs([csv1], out)

    def test_csv_has_data_rows_and_clean_local_intermediates(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            header_only = os.path.join(tmp_dir, 'header_only.csv')
            with open(header_only, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n')
            self.assertFalse(download_script._csv_has_data_rows(header_only))

            with_row = os.path.join(tmp_dir, 'with_row.csv')
            with open(with_row, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n1.0,2026-10,dcid:s2CellId/0x1\n')
            self.assertTrue(download_script._csv_has_data_rows(with_row))

            for sub in ('geotiff', 'raster_csv', 'events', 'cache'):
                os.makedirs(os.path.join(tmp_dir, sub), exist_ok=True)
            download_script._clean_local_intermediates(tmp_dir)
            for sub in ('geotiff', 'raster_csv', 'events'):
                self.assertFalse(os.path.exists(os.path.join(tmp_dir, sub)))
            self.assertTrue(os.path.isdir(os.path.join(tmp_dir, 'cache')))

    def test_resolve_place_cache_file_downloads_from_gcs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            mock_blob = mock.MagicMock()

            def _write_cache(dest_path):
                with open(dest_path, 'wb') as fh:
                    fh.write(b'PICKLE')

            mock_blob.download_to_filename.side_effect = _write_cache
            mock_client = mock.MagicMock()
            mock_client.bucket.return_value.blob.return_value = mock_blob
            with mock.patch('google.cloud.storage.Client',
                            return_value=mock_client):
                local_path = download_script._resolve_place_cache_file(
                    'gs://datcom-prod-imports/place_cache/test.pkl',
                    tmp_dir,
                )
            self.assertTrue(os.path.exists(local_path))
            mock_client.bucket.assert_called_once_with('datcom-prod-imports')
            mock_client.bucket.return_value.blob.assert_called_once_with(
                'place_cache/test.pkl')

    def test_generate_place_svobs_for_year_skips_header_only_and_sets_timeout(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            header_only = os.path.join(tmp_dir, 'dw_flood_2026-01.csv')
            with open(header_only, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n')
            with mock.patch.object(download_script.subprocess,
                                   'run') as mock_run:
                res = download_script.generate_place_svobs_for_year(
                    raster_csvs=[header_only],
                    output_dir=tmp_dir,
                    year='2026',
                    place_cache_file='',
                    subprocess_timeout=123,
                )
            self.assertEqual(res, [])
            mock_run.assert_not_called()

            valid_csv = os.path.join(tmp_dir, 'dw_flood_2026-02.csv')
            with open(valid_csv, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n1.0,2026-02,dcid:s2CellId/0x1\n')
            with mock.patch.object(download_script.subprocess,
                                   'run') as mock_run:
                download_script.generate_place_svobs_for_year(
                    raster_csvs=[header_only, valid_csv],
                    output_dir=tmp_dir,
                    year='2026',
                    place_cache_file='',
                    subprocess_timeout=123,
                )
            mock_run.assert_called_once()
            cmd_args = mock_run.call_args[0][0]
            self.assertIn(f'--input_csv={valid_csv}', cmd_args)
            self.assertFalse(
                any(a.startswith('--config=') for a in cmd_args),
                msg='Must not pass event_config.py (breaks prod parity)',
            )
            self.assertEqual(mock_run.call_args[1]['timeout'], 123)

    def test_tile_has_flood_pixels(self):
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        with tempfile.TemporaryDirectory() as tmp_dir:
            dry_tif = os.path.join(tmp_dir, 'dry.tif')
            wet_tif = os.path.join(tmp_dir, 'wet.tif')
            profile = {
                'driver': 'GTiff',
                'height': 4,
                'width': 4,
                'count': 1,
                'dtype': 'float32',
                'crs': 'EPSG:4326',
                'transform': from_origin(84.0, 26.0, 0.01, 0.01),
            }
            with rasterio.open(dry_tif, 'w', **profile) as dst:
                dry = np.zeros((4, 4), dtype='float32')
                dry[0, 0] = -np.inf
                dst.write(dry, 1)
            self.assertFalse(download_script._tile_has_flood_pixels(dry_tif))

            with rasterio.open(wet_tif, 'w', **profile) as dst:
                wet = np.zeros((4, 4), dtype='float32')
                wet[1, 2] = 1.0
                dst.write(wet, 1)
            self.assertTrue(download_script._tile_has_flood_pixels(wet_tif))

    def test_resolve_month_raster_csv_reuses_persistent_and_legacy_gcs_cache(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'gcs_cache')
            os.makedirs(os.path.join(cache_dir, 'raster_csv'), exist_ok=True)
            cached_jan = os.path.join(cache_dir, 'raster_csv',
                                      'dw_flood_2026-01.csv')
            with open(cached_jan, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n1.0,2026-01,dcid:s2CellId/0x1\n')

            with mock.patch.object(download_script,
                                   'init_earth_engine') as mock_init_ee:
                # 1. Persistent cache hit should not initialize Earth Engine.
                jan_path, ee_mod = (
                    download_script.resolve_or_download_month_raster_csv(
                        output_dir=out_dir,
                        start_date='2026-01-01',
                        end_date='2026-02-01',
                        cache_dir=cache_dir,
                    ))
                self.assertEqual(
                    jan_path,
                    os.path.join(out_dir, 'raster_csv', 'dw_flood_2026-01.csv'),
                )
                self.assertTrue(os.path.exists(jan_path))
                self.assertIsNone(ee_mod)
                mock_init_ee.assert_not_called()

                # 2. Legacy GCS bootstrap hit should copy into persistent cache.
                def _fake_download(gcs_uri, local_path):
                    self.assertTrue(
                        gcs_uri.endswith('from_2026-02-01-raster_csv.csv'))
                    os.makedirs(os.path.dirname(local_path), exist_ok=True)
                    with open(local_path, 'w', encoding='utf-8') as fh:
                        fh.write(
                            'area,date,s2CellId\n2.0,2026-02,dcid:s2CellId/0x2\n'
                        )
                    return True

                with mock.patch.object(
                        download_script,
                        '_try_download_gcs_object',
                        side_effect=_fake_download,
                ):
                    feb_path, ee_mod = (
                        download_script.resolve_or_download_month_raster_csv(
                            output_dir=out_dir,
                            start_date='2026-02-01',
                            end_date='2026-03-01',
                            cache_dir=cache_dir,
                        ))
                self.assertTrue(os.path.exists(feb_path))
                self.assertTrue(
                    os.path.exists(
                        os.path.join(cache_dir, 'raster_csv',
                                     'dw_flood_2026-02.csv')))
                self.assertIsNone(ee_mod)
                mock_init_ee.assert_not_called()

    def test_resolve_month_raster_csv_skips_global_cache_for_custom_bounds(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'gcs_cache')
            os.makedirs(os.path.join(cache_dir, 'raster_csv'), exist_ok=True)
            with open(
                    os.path.join(cache_dir, 'raster_csv',
                                 'dw_flood_2026-10.csv'),
                    'w',
                    encoding='utf-8',
            ) as fh:
                fh.write('GLOBAL_CACHE_DATA\n')

            fake_ee = mock.MagicMock()
            with mock.patch.object(
                    download_script,
                    'init_earth_engine',
                    return_value=fake_ee,
            ), mock.patch.object(
                    download_script,
                    'download_earthengine_tiles',
                    return_value=['/tmp/fake.tif'],
            ) as mock_dl, mock.patch.object(
                    download_script,
                    'convert_geotiffs_to_raster_csv',
                    return_value=os.path.join(out_dir, 'raster_csv',
                                              'dw_flood_2026-10.csv'),
            ):
                os.makedirs(os.path.join(out_dir, 'raster_csv'), exist_ok=True)
                path, ee_mod = (
                    download_script.resolve_or_download_month_raster_csv(
                        output_dir=out_dir,
                        start_date='2026-10-01',
                        end_date='2026-11-01',
                        bounds_str='24.0,84.0,26.0,88.0',
                        cache_dir=cache_dir,
                    ))
            mock_dl.assert_called_once()
            self.assertIs(ee_mod, fake_ee)
            self.assertTrue(path.endswith('dw_flood_2026-10.csv'))
            # Global cache file must not have been overwritten by regional run.
            with open(
                    os.path.join(cache_dir, 'raster_csv',
                                 'dw_flood_2026-10.csv'),
                    'r',
                    encoding='utf-8',
            ) as fh:
                self.assertEqual(fh.read(), 'GLOBAL_CACHE_DATA\n')

    def test_persist_and_prior_year_completeness_helpers(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_dir = os.path.join(tmp_dir, 'gcs_cache')
            csv_2026_partial = os.path.join(tmp_dir, '2026_partial.csv')
            with open(csv_2026_partial, 'w', encoding='utf-8',
                      newline='') as fh:
                w = csv.writer(fh)
                w.writerow(download_script._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2026-11', 'P1M', '100.0', '5'])
                w.writerow(['country/IND', '2026', 'P1Y', '100.0', '5'])

            persisted = download_script._persist_annual_place_svobs(
                '2026', [csv_2026_partial], cache_dir)
            self.assertTrue(os.path.exists(persisted))
            self.assertTrue(
                download_script._place_svobs_csv_has_date(persisted, '2026-11'))
            self.assertFalse(
                download_script._is_place_svobs_year_complete([persisted],
                                                              2026))
            with self.assertRaisesRegex(RuntimeError, '2026.*2026-12'):
                download_script._verify_prior_years_complete(
                    {2026: [persisted]}, 2026, 2027)

            # Quoted legacy 2025 CSV complete through 2025-10 passes; 2026
            # requires 2026-12.
            csv_2025 = os.path.join(tmp_dir, '2025.csv')
            with open(csv_2025, 'w', encoding='utf-8', newline='') as fh:
                fh.write(
                    '"observationAbout","observationDate","observationPeriod",'
                    '"area","count"\n'
                    '"country/IND","2025-10","P1M",10.0,1\n')
            self.assertTrue(
                download_script._is_place_svobs_year_complete([csv_2025], 2025))

            csv_2026_full = os.path.join(tmp_dir, '2026_full.csv')
            with open(csv_2026_full, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(download_script._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2026-12', 'P1M', '100.0', '5'])
                w.writerow(['country/IND', '2026', 'P1Y', '100.0', '5'])
            download_script._verify_prior_years_complete(
                {
                    2025: [csv_2025],
                    2026: [csv_2026_full],
                }, 2025, 2027)

    def test_download_earthengine_tiles_propagates_url_and_http_failures(self):
        fake_ee = mock.MagicMock()
        fake_ee.Geometry.Rectangle.side_effect = lambda coords: coords

        # Non-"no bands" getDownloadURL error must raise RuntimeError.
        quota_chain = _FakeEEChain(
            download_url_error=RuntimeError('EE quota exceeded'))
        fake_ee.ImageCollection.return_value = quota_chain
        fake_ee.Image.return_value = quota_chain
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError,
                                        'Failed to get Earth Engine'):
                download_script.download_earthengine_tiles(
                    output_dir=tmp_dir,
                    start_date='2026-10-01',
                    end_date='2026-11-01',
                    bounds_str='24.0,84.0,26.0,86.0',
                    tile_size_deg=4.0,
                    retry_tries=1,
                    retry_delay=0,
                    max_workers=1,
                    ee_module=fake_ee,
                )

        # HTTP download returning False must raise RuntimeError.
        ok_chain = _FakeEEChain(url='https://earthengine.example/a:getPixels')
        fake_ee.ImageCollection.return_value = ok_chain
        fake_ee.Image.return_value = ok_chain
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(
                    download_script,
                    '_download_with_util_atomic',
                    return_value=False,
            ):
                with self.assertRaisesRegex(RuntimeError, 'Download failed'):
                    download_script.download_earthengine_tiles(
                        output_dir=tmp_dir,
                        start_date='2026-10-01',
                        end_date='2026-11-01',
                        bounds_str='24.0,84.0,26.0,86.0',
                        tile_size_deg=4.0,
                        retry_tries=1,
                        retry_delay=0,
                        max_workers=1,
                        ee_module=fake_ee,
                    )

    def test_convert_geotiffs_isolates_explicit_files_from_stale_tifs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            geotiff_dir = os.path.join(tmp_dir, 'geotiff')
            os.makedirs(geotiff_dir, exist_ok=True)
            wanted = os.path.join(geotiff_dir,
                                  'dw_flood_2026-10-01_2026-11-01_a.tif')
            stale = os.path.join(geotiff_dir,
                                 'dw_flood_2026-10-01_2026-11-01_stale.tif')
            for path in (wanted, stale):
                with open(path, 'wb') as fh:
                    fh.write(b'TIF')

            seen_staged_targets = []

            def _fake_run(cmd, check, timeout):
                self.assertTrue(check)
                self.assertEqual(timeout, 321)
                glob_arg = [a for a in cmd if a.startswith('--input_geotiff=')]
                self.assertEqual(len(glob_arg), 1)
                pattern = glob_arg[0].split('=', 1)[1]
                stage_dir = os.path.dirname(pattern)
                self.assertNotEqual(stage_dir, geotiff_dir)
                staged = sorted(os.listdir(stage_dir))
                seen_staged_targets.extend(
                    os.path.realpath(os.path.join(stage_dir, f))
                    for f in staged)
                out_arg = [a for a in cmd if a.startswith('--output_csv=')][0]
                out_csv = out_arg.split('=', 1)[1]
                with open(out_csv, 'w', encoding='utf-8') as fh:
                    fh.write(
                        'area,date,s2CellId\n1.0,2026-10,dcid:s2CellId/0x1\n')

            with mock.patch.object(download_script.subprocess,
                                   'run',
                                   side_effect=_fake_run):
                raster_csv = download_script.convert_geotiffs_to_raster_csv(
                    geotiff_files=[wanted],
                    output_dir=tmp_dir,
                    start_date='2026-10-01',
                    subprocess_timeout=321,
                )
            self.assertTrue(raster_csv.endswith('dw_flood_2026-10.csv'))
            self.assertEqual(seen_staged_targets, [os.path.realpath(wanted)])

    def test_bootstrap_legacy_place_svobs_and_write_year_splits(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'gcs_cache')
            os.makedirs(os.path.join(cache_dir, 'place_svobs'), exist_ok=True)
            cached_2015 = os.path.join(
                cache_dir, 'place_svobs',
                'DynamicWorldFloods-events-2015-place_svobs.csv')
            with open(cached_2015, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(download_script._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2015-12', 'P1M', '10.0', '1'])

            # Incomplete cached 2016 (missing 2016-12) must be re-bootstrapped.
            cached_2016 = os.path.join(
                cache_dir, 'place_svobs',
                'DynamicWorldFloods-events-2016-place_svobs.csv')
            with open(cached_2016, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(download_script._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2016-11', 'P1M', '10.0', '1'])

            def _fake_download(gcs_uri, local_path):
                year = int(os.path.basename(gcs_uri).split('-')[2])
                terminal = download_script._expected_completed_month_for_year(
                    year)
                os.makedirs(os.path.dirname(local_path), exist_ok=True)
                with open(local_path, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(download_script._PLACE_SVOBS_HEADER)
                    w.writerow(['country/IND', terminal, 'P1M', '20.0', '2'])
                return True

            with mock.patch.object(download_script,
                                   '_try_download_gcs_object',
                                   side_effect=_fake_download) as mock_dl:
                resolved = download_script._bootstrap_legacy_place_svobs_csvs(
                    output_dir=out_dir,
                    cache_dir=cache_dir,
                    legacy_place_svobs_gcs_prefix='gs://bucket/place_svobs',
                    history_start_year=2015,
                    before_year=2026,
                )
            # 2015 was already cached; 2016..2025 (10 years) were bootstrapped.
            self.assertEqual(mock_dl.call_count, 10)
            self.assertEqual(sorted(resolved.keys()), list(range(2015, 2026)))
            for yr in range(2016, 2026):
                self.assertTrue(
                    os.path.exists(
                        os.path.join(
                            cache_dir, 'place_svobs',
                            f'DynamicWorldFloods-events-{yr}-place_svobs.csv')))

            csv_2026 = os.path.join(tmp_dir, '2026.csv')
            with open(csv_2026, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(download_script._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2026-10', 'P1M', '30.0', '3'])

            csvs_by_year = {yr: [p] for yr, p in resolved.items()}
            csvs_by_year[2026] = [csv_2026]
            counts = download_script._write_year_split_csvs(
                csvs_by_year, out_dir)
            self.assertEqual(
                counts,
                {
                    '2015_2017': 3,
                    '2018_2019': 2,
                    '2020_2021': 2,
                    '2022_2023': 2,
                    '2024_2025': 2,
                    '2026_onwards': 1,
                },
            )

            # Missing legacy year raises RuntimeError loudly.
            with mock.patch.object(download_script,
                                   '_try_download_gcs_object',
                                   return_value=False):
                with self.assertRaisesRegex(RuntimeError,
                                            'Missing or incomplete historical'):
                    download_script._bootstrap_legacy_place_svobs_csvs(
                        output_dir=out_dir,
                        cache_dir='',
                        legacy_place_svobs_gcs_prefix='gs://bucket/place_svobs',
                        history_start_year=2015,
                        before_year=2017,
                    )

    def _make_fake_flags(self, **overrides):
        defaults = {
            'start_date': '',
            'end_date': '',
            'bounds': download_script._DEFAULT_BOUNDS,
            'tile_size_deg': 4.0,
            'max_workers': 2,
            'scale': 1000,
            'water_threshold': 0.7,
            'land_mask_asset': download_script._DEFAULT_LAND_MASK_ASSET,
            'ee_project': '',
            'input_dir': '',
            'output_dir': '',
            'cache_dir': '',
            'legacy_raster_gcs_prefix': 'gs://bucket/raster_csv',
            'legacy_place_svobs_gcs_prefix': 'gs://bucket/place_svobs',
            'history_start_year': 2015,
            'carry_forward_prior_years': True,
            'write_year_splits': True,
            'consolidated_csv': download_script._CONSOLIDATED_FILENAME,
            'place_cache_file': '',
            'convert_to_csv': True,
            'use_gcs_cache': True,
            'skip_existing': False,
            'subprocess_timeout_secs': 100,
        }
        defaults.update(overrides)
        return types.SimpleNamespace(**defaults)

    def test_main_default_ytd_bootstraps_history_and_writes_splits(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'cache')
            os.makedirs(os.path.join(cache_dir, 'place_svobs'), exist_ok=True)
            for yr in range(2015, 2026):
                p = os.path.join(
                    cache_dir, 'place_svobs',
                    f'DynamicWorldFloods-events-{yr}-place_svobs.csv')
                terminal = download_script._expected_completed_month_for_year(
                    yr)
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(download_script._PLACE_SVOBS_HEADER)
                    w.writerow(['Earth', terminal, 'P1M', '10.0', '1'])
                    w.writerow(['Earth', str(yr), 'P1Y', '10.0', '1'])

            fake_flags = self._make_fake_flags(input_dir=in_dir,
                                               output_dir=out_dir,
                                               cache_dir=cache_dir)

            def _fake_resolve(output_dir, start_date, **_kwargs):
                m_csv = os.path.join(output_dir, 'raster_csv',
                                     f'dw_flood_{start_date[:7]}.csv')
                os.makedirs(os.path.dirname(m_csv), exist_ok=True)
                with open(m_csv, 'w', encoding='utf-8') as fh:
                    fh.write(
                        f'area,date,s2CellId\n1.0,{start_date[:7]},dcid:s2CellId/0x1\n'
                    )
                return m_csv, None

            def _fake_gen_events(output_dir, year, **_kwargs):
                p = os.path.join(
                    output_dir, 'events',
                    f'DynamicWorldFloods-events-{year}-place_svobs.csv')
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(download_script._PLACE_SVOBS_HEADER)
                    w.writerow(['Earth', f'{year}-01', 'P1M', '5.0', '1'])
                    w.writerow(['Earth', year, 'P1Y', '5.0', '1'])
                return [p]

            with mock.patch.object(download_script, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'default_ytd_date_range',
                                   return_value=('2026-01-01', '2026-02-01')), \
                 mock.patch.object(download_script,
                                   'resolve_or_download_month_raster_csv',
                                   side_effect=_fake_resolve), \
                 mock.patch.object(download_script,
                                   'generate_place_svobs_for_year',
                                   side_effect=_fake_gen_events):
                download_script.main([])

            for split_name, _, _ in download_script._YEAR_SPLITS:
                split_path = os.path.join(
                    out_dir,
                    download_script._SPLIT_FILENAME_TEMPLATE.format(
                        split_name=split_name))
                self.assertTrue(os.path.exists(split_path), msg=split_name)
            # Raw/intermediate files must stay in input_dir, separate from output_dir.
            self.assertTrue(os.path.isdir(os.path.join(in_dir, 'raster_csv')))
            self.assertFalse(os.path.exists(os.path.join(out_dir,
                                                         'raster_csv')))
            # 2026 annual cache must be persisted on default YTD run.
            self.assertTrue(
                os.path.exists(
                    os.path.join(
                        cache_dir, 'place_svobs',
                        'DynamicWorldFloods-events-2026-place_svobs.csv')))

    def test_main_custom_date_range_gates_carry_forward_and_raises_on_empty(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'cache')
            os.makedirs(os.path.join(cache_dir, 'place_svobs'), exist_ok=True)
            cached_2025 = os.path.join(
                cache_dir, 'place_svobs',
                'DynamicWorldFloods-events-2025-place_svobs.csv')
            with open(cached_2025, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(download_script._PLACE_SVOBS_HEADER)
                w.writerow(['Earth', '2025', 'P1Y', '99.0', '9'])

            fake_flags = self._make_fake_flags(
                start_date='2026-01-01',
                end_date='2026-02-01',
                output_dir=out_dir,
                cache_dir=cache_dir,
            )

            def _fake_resolve(output_dir, start_date, **_kwargs):
                m_csv = os.path.join(output_dir, 'raster_csv',
                                     f'dw_flood_{start_date[:7]}.csv')
                os.makedirs(os.path.dirname(m_csv), exist_ok=True)
                with open(m_csv, 'w', encoding='utf-8') as fh:
                    fh.write(
                        'area,date,s2CellId\n1.0,2026-01,dcid:s2CellId/0x1\n')
                return m_csv, None

            def _fake_gen_events(output_dir, year, **_kwargs):
                p = os.path.join(output_dir, 'events', f'{year}.csv')
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(download_script._PLACE_SVOBS_HEADER)
                    w.writerow(['Earth', '2026-01', 'P1M', '5.0', '1'])
                return [p]

            with mock.patch.object(download_script, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'resolve_or_download_month_raster_csv',
                                   side_effect=_fake_resolve), \
                 mock.patch.object(download_script,
                                   'generate_place_svobs_for_year',
                                   side_effect=_fake_gen_events):
                download_script.main([])

            # Custom date range must NOT carry forward 2025 or persist 2026 cache.
            self.assertFalse(
                os.path.exists(
                    os.path.join(
                        cache_dir, 'place_svobs',
                        'DynamicWorldFloods-events-2026-place_svobs.csv')))
            consolidated = os.path.join(out_dir,
                                        download_script._CONSOLIDATED_FILENAME)
            with open(consolidated, 'r', encoding='utf-8') as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual([r['observationDate'] for r in rows], ['2026-01'])

            # Empty output must raise RuntimeError.
            with mock.patch.object(download_script, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'resolve_or_download_month_raster_csv',
                                   return_value=(None, None)):
                with self.assertRaisesRegex(RuntimeError, 'has 0 rows'):
                    download_script.main([])

    def _seed_legacy_cache(self, cache_dir: str) -> None:
        place_dir = os.path.join(cache_dir, 'place_svobs')
        os.makedirs(place_dir, exist_ok=True)
        for yr in range(2015, 2026):
            p = os.path.join(place_dir,
                             f'DynamicWorldFloods-events-{yr}-place_svobs.csv')
            terminal = download_script._expected_completed_month_for_year(yr)
            with open(p, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(download_script._PLACE_SVOBS_HEADER)
                w.writerow(['Earth', terminal, 'P1M', '10.0', '1'])
                w.writerow(['Earth', str(yr), 'P1Y', '10.0', '1'])

    def test_main_2027_rollover_reuses_complete_cached_2026(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'cache')
            self._seed_legacy_cache(cache_dir)
            cached_2026 = os.path.join(
                cache_dir, 'place_svobs',
                'DynamicWorldFloods-events-2026-place_svobs.csv')
            with open(cached_2026, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(download_script._PLACE_SVOBS_HEADER)
                w.writerow(['Earth', '2026-12', 'P1M', '12.0', '2'])
                w.writerow(['Earth', '2026', 'P1Y', '12.0', '2'])

            fake_flags = self._make_fake_flags(output_dir=out_dir,
                                               cache_dir=cache_dir)
            resolved_months = []

            def _fake_resolve(output_dir, start_date, **_kwargs):
                resolved_months.append(start_date[:7])
                m_csv = os.path.join(output_dir, 'raster_csv',
                                     f'dw_flood_{start_date[:7]}.csv')
                os.makedirs(os.path.dirname(m_csv), exist_ok=True)
                with open(m_csv, 'w', encoding='utf-8') as fh:
                    fh.write(
                        f'area,date,s2CellId\n1.0,{start_date[:7]},dcid:s2CellId/0x1\n'
                    )
                return m_csv, None

            def _fake_gen_events(output_dir, year, **_kwargs):
                p = os.path.join(
                    output_dir, 'events',
                    f'DynamicWorldFloods-events-{year}-place_svobs.csv')
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(download_script._PLACE_SVOBS_HEADER)
                    w.writerow(['Earth', f'{year}-01', 'P1M', '5.0', '1'])
                    w.writerow(['Earth', year, 'P1Y', '5.0', '1'])
                return [p]

            with mock.patch.object(download_script, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'default_ytd_date_range',
                                   return_value=('2027-01-01', '2027-02-01')), \
                 mock.patch.object(download_script,
                                   'resolve_or_download_month_raster_csv',
                                   side_effect=_fake_resolve), \
                 mock.patch.object(download_script,
                                   'generate_place_svobs_for_year',
                                   side_effect=_fake_gen_events) as mock_gen:
                download_script.main([])

            # Complete cached 2026 is reused without recomputing 2026 months.
            self.assertEqual(resolved_months, ['2027-01'])
            self.assertEqual(mock_gen.call_count, 1)
            split_2026 = os.path.join(
                out_dir, 'dynamicworld_floodevents_places_2026_onwards.csv')
            with open(split_2026, 'r', encoding='utf-8') as fh:
                dates = {r['observationDate'] for r in csv.DictReader(fh)}
            self.assertIn('2026-12', dates)
            self.assertIn('2027-01', dates)

    def test_main_2027_rollover_recomputes_partial_or_missing_2026(self):
        for scenario in ('missing', 'partial'):
            with self.subTest(scenario=scenario):
                with tempfile.TemporaryDirectory() as tmp_dir:
                    out_dir = os.path.join(tmp_dir, 'out')
                    cache_dir = os.path.join(tmp_dir, 'cache')
                    self._seed_legacy_cache(cache_dir)
                    cached_2026 = os.path.join(
                        cache_dir, 'place_svobs',
                        'DynamicWorldFloods-events-2026-place_svobs.csv')
                    if scenario == 'partial':
                        # Missing 2026-12 must trigger full-year 2026 recompute.
                        with open(cached_2026,
                                  'w',
                                  encoding='utf-8',
                                  newline='') as fh:
                            w = csv.writer(fh)
                            w.writerow(download_script._PLACE_SVOBS_HEADER)
                            w.writerow(['Earth', '2026-11', 'P1M', '11.0', '1'])

                    fake_flags = self._make_fake_flags(output_dir=out_dir,
                                                       cache_dir=cache_dir)
                    resolved_months = []

                    def _fake_resolve(output_dir,
                                      start_date,
                                      resolved=resolved_months,
                                      **_kwargs):
                        resolved.append(start_date[:7])
                        m_csv = os.path.join(output_dir, 'raster_csv',
                                             f'dw_flood_{start_date[:7]}.csv')
                        os.makedirs(os.path.dirname(m_csv), exist_ok=True)
                        with open(m_csv, 'w', encoding='utf-8') as fh:
                            fh.write(
                                f'area,date,s2CellId\n1.0,{start_date[:7]},dcid:s2CellId/0x1\n'
                            )
                        return m_csv, None

                    def _fake_gen_events(output_dir, year, raster_csvs,
                                         **_kwargs):
                        p = os.path.join(
                            output_dir, 'events',
                            f'DynamicWorldFloods-events-{year}-place_svobs.csv')
                        os.makedirs(os.path.dirname(p), exist_ok=True)
                        with open(p, 'w', encoding='utf-8', newline='') as fh:
                            w = csv.writer(fh)
                            w.writerow(download_script._PLACE_SVOBS_HEADER)
                            for rc in raster_csvs:
                                month = os.path.basename(rc).replace(
                                    'dw_flood_', '').replace('.csv', '')
                                w.writerow(['Earth', month, 'P1M', '5.0', '1'])
                            w.writerow(['Earth', year, 'P1Y', '5.0', '1'])
                        return [p]

                    with mock.patch.object(download_script, '_FLAGS',
                                           fake_flags), \
                         mock.patch.object(
                             download_script,
                             'default_ytd_date_range',
                             return_value=('2027-01-01', '2027-02-01')), \
                         mock.patch.object(
                             download_script,
                             'resolve_or_download_month_raster_csv',
                             side_effect=_fake_resolve), \
                         mock.patch.object(
                             download_script,
                             'generate_place_svobs_for_year',
                             side_effect=_fake_gen_events):
                        download_script.main([])

                    # Active 2027-01 plus all 12 recomputed 2026 months.
                    self.assertEqual(
                        resolved_months,
                        ['2027-01'] + [f'2026-{m:02d}' for m in range(1, 13)],
                    )
                    self.assertTrue(
                        download_script._is_place_svobs_year_complete(
                            [cached_2026], 2026))
                    split_2026 = os.path.join(
                        out_dir,
                        'dynamicworld_floodevents_places_2026_onwards.csv')
                    with open(split_2026, 'r', encoding='utf-8') as fh:
                        dates = {
                            r['observationDate'] for r in csv.DictReader(fh)
                        }
                    self.assertIn('2026-01', dates)
                    self.assertIn('2026-12', dates)
                    self.assertIn('2027-01', dates)

    def test_main_2027_rollover_raises_when_recomputed_2026_still_incomplete(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'cache')
            self._seed_legacy_cache(cache_dir)
            fake_flags = self._make_fake_flags(output_dir=out_dir,
                                               cache_dir=cache_dir)

            def _fake_resolve(output_dir, start_date, **_kwargs):
                m_csv = os.path.join(output_dir, 'raster_csv',
                                     f'dw_flood_{start_date[:7]}.csv')
                os.makedirs(os.path.dirname(m_csv), exist_ok=True)
                with open(m_csv, 'w', encoding='utf-8') as fh:
                    fh.write(
                        f'area,date,s2CellId\n1.0,{start_date[:7]},dcid:s2CellId/0x1\n'
                    )
                return m_csv, None

            def _fake_gen_incomplete(output_dir, year, **_kwargs):
                p = os.path.join(
                    output_dir, 'events',
                    f'DynamicWorldFloods-events-{year}-place_svobs.csv')
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(download_script._PLACE_SVOBS_HEADER)
                    # Deliberately omit 2026-12 to simulate incomplete recompute.
                    w.writerow(['Earth', f'{year}-11', 'P1M', '5.0', '1'])
                return [p]

            with mock.patch.object(download_script, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'default_ytd_date_range',
                                   return_value=('2027-01-01', '2027-02-01')), \
                 mock.patch.object(download_script,
                                   'resolve_or_download_month_raster_csv',
                                   side_effect=_fake_resolve), \
                 mock.patch.object(download_script,
                                   'generate_place_svobs_for_year',
                                   side_effect=_fake_gen_incomplete):
                with self.assertRaisesRegex(RuntimeError, '2026.*2026-12'):
                    download_script.main([])

    def test_consolidate_place_svobs_cleans_tmp_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            src_csv = os.path.join(tmp_dir, 'in.csv')
            with open(src_csv, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(download_script._PLACE_SVOBS_HEADER)
                w.writerow(['Earth', '2026-10', 'P1M', '1.5', '1'])
            out_csv = os.path.join(tmp_dir, 'out.csv')
            with mock.patch.object(download_script.os,
                                   'replace',
                                   side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    download_script._consolidate_place_svobs_csvs([src_csv],
                                                                  out_csv)
            leftovers = [f for f in os.listdir(tmp_dir) if '.tmp' in f]
            self.assertEqual(leftovers, [])
            self.assertFalse(os.path.exists(out_csv))

    def test_resolve_place_cache_cleans_tmp_on_download_failure(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            mock_blob = mock.MagicMock()

            def _partial_download(dest):
                with open(dest, 'wb') as fh:
                    fh.write(b'partial')
                raise RuntimeError('network error')

            mock_blob.download_to_filename.side_effect = _partial_download
            mock_client = mock.MagicMock()
            mock_client.bucket.return_value.blob.return_value = mock_blob
            with mock.patch('google.cloud.storage.Client',
                            return_value=mock_client):
                with self.assertRaisesRegex(RuntimeError, 'network error'):
                    download_script._resolve_place_cache_file(
                        'gs://bucket/place_cache/cache.pkl',
                        tmp_dir,
                    )
            cache_dir = os.path.join(tmp_dir, 'cache')
            self.assertEqual(os.listdir(cache_dir), [])

    def test_consolidate_matches_expected_fixture_all_place_types(self):
        sample_csv = os.path.join(_TEST_DIR, 'test_data',
                                  'sample_place_svobs.csv')
        expected_csv = os.path.join(_TEST_DIR, 'test_data',
                                    'expected_place_svobs.csv')
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_csv = os.path.join(tmp_dir, 'consolidated.csv')
            row_count = download_script._consolidate_place_svobs_csvs(
                [sample_csv], out_csv)
            self.assertEqual(row_count, 13)
            with open(out_csv, 'r', encoding='utf-8') as got_fh, \
                 open(expected_csv, 'r', encoding='utf-8') as exp_fh:
                got_text = got_fh.read()
                exp_text = exp_fh.read()
            self.assertEqual(got_text, exp_text)

            with open(out_csv, 'r', encoding='utf-8', newline='') as fh:
                places = {r['observationAbout'] for r in csv.DictReader(fh)}
            for expected_place in (
                    'Earth',
                    'asia',
                    'country/IND',
                    's2CellId/0x39f1070000000000',
                    'wikidataId/Q1000437',
                    'nuts/AL0',
                    'usc/EastNorthCentralDivision',
                    'geoId/01',
                    'zip/00612',
            ):
                self.assertIn(expected_place, places)

    def test_static_tmcf_matches_header_and_canonical_statvars(self):
        tmcf_path = os.path.join(_TEST_DIR,
                                 'dynamicworld_floodevents_places.tmcf')
        with open(tmcf_path, 'r', encoding='utf-8') as fh:
            content = fh.read()
        referenced_cols = set(
            re.findall(r'C:EventPlaces->([A-Za-z0-9_]+)', content))
        self.assertEqual(referenced_cols,
                         set(download_script._PLACE_SVOBS_HEADER))
        self.assertIn('typeOf: dcs:StatVarObservation', content)
        self.assertIn('variableMeasured: dcs:Area_FloodEvent', content)
        self.assertIn('unit: dcs:SquareKilometer', content)
        self.assertIn('variableMeasured: dcs:Count_FloodEvent', content)

    def test_manifest_uses_static_tmcf_without_node_mcf(self):
        manifest_path = os.path.join(_TEST_DIR, 'manifest.json')
        with open(manifest_path, 'r', encoding='utf-8') as fh:
            manifest = json.load(fh)
        specs = manifest['import_specifications']
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(spec['import_name'],
                         'DynamicWorld_FloodEvents_Places_AutoRefresh')
        self.assertEqual(spec['scripts'], ['download_script.py'])
        self.assertEqual(spec['validation_config_file'],
                         'validation_config.json')
        self.assertEqual(len(spec['import_inputs']),
                         len(download_script._YEAR_SPLITS))
        for entry, (split_name, _, _) in zip(spec['import_inputs'],
                                             download_script._YEAR_SPLITS):
            self.assertEqual(entry['template_mcf'],
                             'dynamicworld_floodevents_places.tmcf')
            self.assertEqual(
                entry['cleaned_csv'],
                f'output/dynamicworld_floodevents_places_{split_name}.csv',
            )
            self.assertNotIn('node_mcf', entry)


if __name__ == '__main__':
    unittest.main()
