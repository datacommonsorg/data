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
"""Unit tests for DynamicWorld_FloodEvents_Places_AutoRefresh download_script."""

import csv
import datetime
import json
import os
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
from scripts.floods.dynamicworld_floodevents_places_autorefresh import preprocess  # pylint: disable=wrong-import-position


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
    """Tests for DynamicWorld_FloodEvents_Places_AutoRefresh source downloads."""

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
            expected_dir = os.path.join(tmp_dir, 'geotiff', '2026-10')
            for p in paths:
                self.assertTrue(os.path.exists(p))
                self.assertEqual(os.path.dirname(p), expected_dir)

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

    def test_csv_has_data_rows_and_clean_local_downloads(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            header_only = os.path.join(tmp_dir, 'header_only.csv')
            with open(header_only, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n')
            self.assertFalse(download_script._csv_has_data_rows(header_only))

            with_row = os.path.join(tmp_dir, 'with_row.csv')
            with open(with_row, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n1.0,2026-10,dcid:s2CellId/0x1\n')
            self.assertTrue(download_script._csv_has_data_rows(with_row))

            for sub in ('geotiff', 'raster_csv', 'place_svobs', 'cache'):
                os.makedirs(os.path.join(tmp_dir, sub), exist_ok=True)
            download_script._clean_local_downloads(tmp_dir)
            for sub in ('geotiff', 'raster_csv', 'place_svobs'):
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

    def test_fetch_month_source_data_reuses_persistent_and_legacy_gcs_cache(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            cache_dir = os.path.join(tmp_dir, 'gcs_cache')
            os.makedirs(os.path.join(cache_dir, 'raster_csv'), exist_ok=True)
            cached_jan = os.path.join(cache_dir, 'raster_csv',
                                      'dw_flood_2026-01.csv')
            with open(cached_jan, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n1.0,2026-01,dcid:s2CellId/0x1\n')

            with mock.patch.object(download_script,
                                   'init_earth_engine') as mock_init_ee:
                # 1. Persistent cache hit copies locally without EE init.
                jan_path, jan_tifs, ee_mod = (
                    download_script.fetch_month_source_data(
                        input_dir=in_dir,
                        start_date='2026-01-01',
                        end_date='2026-02-01',
                        cache_dir=cache_dir,
                    ))
                self.assertEqual(
                    jan_path,
                    os.path.join(in_dir, 'raster_csv', 'dw_flood_2026-01.csv'),
                )
                self.assertEqual(jan_tifs, [])
                self.assertTrue(os.path.exists(jan_path))
                self.assertIsNone(ee_mod)
                mock_init_ee.assert_not_called()

                # 2. Legacy GCS bootstrap hit writes through to persistent cache.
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
                    feb_path, feb_tifs, ee_mod = (
                        download_script.fetch_month_source_data(
                            input_dir=in_dir,
                            start_date='2026-02-01',
                            end_date='2026-03-01',
                            cache_dir=cache_dir,
                        ))
                self.assertTrue(os.path.exists(feb_path))
                self.assertEqual(feb_tifs, [])
                self.assertTrue(
                    os.path.exists(
                        os.path.join(cache_dir, 'raster_csv',
                                     'dw_flood_2026-02.csv')))
                self.assertIsNone(ee_mod)
                mock_init_ee.assert_not_called()

    def test_fetch_month_source_data_skips_global_cache_for_custom_bounds(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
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
            fake_tif = os.path.join(in_dir, 'geotiff', '2026-10', 'fake.tif')
            with mock.patch.object(
                    download_script,
                    'init_earth_engine',
                    return_value=fake_ee,
            ), mock.patch.object(
                    download_script,
                    'download_earthengine_tiles',
                    return_value=[fake_tif],
            ) as mock_dl:
                raster_csv, tifs, ee_mod = (
                    download_script.fetch_month_source_data(
                        input_dir=in_dir,
                        start_date='2026-10-01',
                        end_date='2026-11-01',
                        bounds_str='24.0,84.0,26.0,88.0',
                        cache_dir=cache_dir,
                    ))
            mock_dl.assert_called_once()
            self.assertIsNone(raster_csv)
            self.assertEqual(tifs, [fake_tif])
            self.assertIs(ee_mod, fake_ee)
            # Global cache file must not have been touched by regional download.
            with open(
                    os.path.join(cache_dir, 'raster_csv',
                                 'dw_flood_2026-10.csv'),
                    'r',
                    encoding='utf-8',
            ) as fh:
                self.assertEqual(fh.read(), 'GLOBAL_CACHE_DATA\n')

    def test_bootstrap_legacy_place_svobs_csvs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            cache_dir = os.path.join(tmp_dir, 'gcs_cache')
            os.makedirs(os.path.join(cache_dir, 'place_svobs'), exist_ok=True)
            cached_2015 = os.path.join(
                cache_dir, 'place_svobs',
                'DynamicWorldFloods-events-2015-place_svobs.csv')
            with open(cached_2015, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2015-12', 'P1M', '10.0', '1'])

            # Incomplete cached 2016 (missing 2016-12) must be re-bootstrapped.
            cached_2016 = os.path.join(
                cache_dir, 'place_svobs',
                'DynamicWorldFloods-events-2016-place_svobs.csv')
            with open(cached_2016, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2016-11', 'P1M', '10.0', '1'])

            def _fake_download(gcs_uri, local_path):
                year = int(os.path.basename(gcs_uri).split('-')[2])
                terminal = download_script._expected_completed_month_for_year(
                    year)
                os.makedirs(os.path.dirname(local_path), exist_ok=True)
                with open(local_path, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(preprocess._PLACE_SVOBS_HEADER)
                    w.writerow(['country/IND', terminal, 'P1M', '20.0', '2'])
                return True

            with mock.patch.object(download_script,
                                   '_try_download_gcs_object',
                                   side_effect=_fake_download) as mock_dl:
                resolved = download_script._bootstrap_legacy_place_svobs_csvs(
                    input_dir=in_dir,
                    cache_dir=cache_dir,
                    legacy_place_svobs_gcs_prefix='gs://bucket/place_svobs',
                    history_start_year=2015,
                    before_year=2026,
                )
            # 2015 copied from cache; 2016..2025 (10 years) bootstrapped from GCS.
            self.assertEqual(mock_dl.call_count, 10)
            self.assertEqual(sorted(resolved.keys()), list(range(2015, 2026)))
            for yr in range(2015, 2026):
                local_file = os.path.join(
                    in_dir, 'place_svobs',
                    f'DynamicWorldFloods-events-{yr}-place_svobs.csv')
                self.assertEqual(resolved[yr], local_file)
                self.assertTrue(os.path.exists(local_file))
                self.assertTrue(
                    os.path.exists(
                        os.path.join(
                            cache_dir, 'place_svobs',
                            f'DynamicWorldFloods-events-{yr}-place_svobs.csv')))

            # Missing legacy year raises RuntimeError loudly.
            with mock.patch.object(download_script,
                                   '_try_download_gcs_object',
                                   return_value=False):
                with self.assertRaisesRegex(RuntimeError,
                                            'Missing or incomplete historical'):
                    download_script._bootstrap_legacy_place_svobs_csvs(
                        input_dir=os.path.join(tmp_dir, 'empty_in'),
                        cache_dir='',
                        legacy_place_svobs_gcs_prefix='gs://bucket/place_svobs',
                        history_start_year=2015,
                        before_year=2017,
                    )

    def test_prepare_post_legacy_prior_years_for_download(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            cache_dir = os.path.join(tmp_dir, 'cache')
            os.makedirs(os.path.join(cache_dir, 'place_svobs'), exist_ok=True)
            cached_2026 = os.path.join(
                cache_dir, 'place_svobs',
                'DynamicWorldFloods-events-2026-place_svobs.csv')

            # Complete cached 2026 copies locally and queues 0 extra months.
            with open(cached_2026, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['Earth', '2026-12', 'P1M', '12.0', '2'])
            extra = download_script._prepare_post_legacy_prior_years_for_download(
                input_dir=in_dir,
                cache_dir=cache_dir,
                start_year=2026,
                min_active_year=2027,
                use_gcs_cache=True,
            )
            self.assertEqual(extra, [])
            self.assertTrue(
                os.path.exists(
                    os.path.join(
                        in_dir, 'place_svobs',
                        'DynamicWorldFloods-events-2026-place_svobs.csv')))

            # Partial cached 2026 (missing 2026-12) queues all 12 months.
            in_dir_partial = os.path.join(tmp_dir, 'in_partial')
            with open(cached_2026, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['Earth', '2026-11', 'P1M', '11.0', '1'])
            extra_partial = (
                download_script._prepare_post_legacy_prior_years_for_download(
                    input_dir=in_dir_partial,
                    cache_dir=cache_dir,
                    start_year=2026,
                    min_active_year=2027,
                    use_gcs_cache=True,
                ))
            self.assertEqual(len(extra_partial), 12)
            self.assertEqual(extra_partial[0], ('2026-01-01', '2026-02-01'))
            self.assertEqual(extra_partial[-1], ('2026-12-01', '2027-01-01'))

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
            'cache_dir': '',
            'legacy_raster_gcs_prefix': 'gs://bucket/raster_csv',
            'legacy_place_svobs_gcs_prefix': 'gs://bucket/place_svobs',
            'history_start_year': 2015,
            'carry_forward_prior_years': True,
            'place_cache_file': '',
            'use_gcs_cache': True,
            'skip_existing': False,
        }
        defaults.update(overrides)
        return types.SimpleNamespace(**defaults)

    def _seed_legacy_cache(self, cache_dir: str) -> None:
        place_dir = os.path.join(cache_dir, 'place_svobs')
        os.makedirs(place_dir, exist_ok=True)
        for yr in range(2015, 2026):
            p = os.path.join(place_dir,
                             f'DynamicWorldFloods-events-{yr}-place_svobs.csv')
            terminal = download_script._expected_completed_month_for_year(yr)
            with open(p, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['Earth', terminal, 'P1M', '10.0', '1'])
                w.writerow(['Earth', str(yr), 'P1Y', '10.0', '1'])

    def test_main_default_ytd_bootstraps_history_and_fetches_months(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            cache_dir = os.path.join(tmp_dir, 'cache')
            self._seed_legacy_cache(cache_dir)
            fake_flags = self._make_fake_flags(input_dir=in_dir,
                                               cache_dir=cache_dir)
            fetched_months = []

            def _fake_fetch(input_dir, start_date, **_kwargs):
                fetched_months.append(start_date[:7])
                m_csv = os.path.join(input_dir, 'raster_csv',
                                     f'dw_flood_{start_date[:7]}.csv')
                os.makedirs(os.path.dirname(m_csv), exist_ok=True)
                with open(m_csv, 'w', encoding='utf-8') as fh:
                    fh.write(
                        f'area,date,s2CellId\n1.0,{start_date[:7]},dcid:s2CellId/0x1\n'
                    )
                return m_csv, [], None

            with mock.patch.object(download_script, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'default_ytd_date_range',
                                   return_value=('2026-01-01', '2026-03-01')), \
                 mock.patch.object(download_script,
                                   'fetch_month_source_data',
                                   side_effect=_fake_fetch):
                download_script.main([])

            self.assertEqual(fetched_months, ['2026-01', '2026-02'])
            for yr in range(2015, 2026):
                self.assertTrue(
                    os.path.exists(
                        os.path.join(
                            in_dir, 'place_svobs',
                            f'DynamicWorldFloods-events-{yr}-place_svobs.csv')))

    def test_main_custom_date_range_skips_historical_bootstrap(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            cache_dir = os.path.join(tmp_dir, 'cache')
            fake_flags = self._make_fake_flags(
                start_date='2026-10-01',
                end_date='2026-11-01',
                input_dir=in_dir,
                cache_dir=cache_dir,
            )
            with mock.patch.object(download_script, '_FLAGS', fake_flags), \
                 mock.patch.object(
                     download_script,
                     '_bootstrap_legacy_place_svobs_csvs',
                 ) as mock_bootstrap, \
                 mock.patch.object(
                     download_script,
                     'fetch_month_source_data',
                     return_value=(None, ['/tmp/tile.tif'], None),
                 ) as mock_fetch:
                download_script.main([])
            mock_bootstrap.assert_not_called()
            mock_fetch.assert_called_once()

    def test_main_2027_rollover_queues_missing_2026_months(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            cache_dir = os.path.join(tmp_dir, 'cache')
            self._seed_legacy_cache(cache_dir)
            fake_flags = self._make_fake_flags(input_dir=in_dir,
                                               cache_dir=cache_dir)
            fetched_months = []

            def _fake_fetch(input_dir, start_date, **_kwargs):
                del input_dir
                fetched_months.append(start_date[:7])
                return None, [], None

            with mock.patch.object(download_script, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'default_ytd_date_range',
                                   return_value=('2027-01-01', '2027-02-01')), \
                 mock.patch.object(download_script,
                                   'fetch_month_source_data',
                                   side_effect=_fake_fetch):
                download_script.main([])

            self.assertEqual(
                fetched_months,
                ['2027-01'] + [f'2026-{m:02d}' for m in range(1, 13)],
            )

    def test_manifest_separates_download_and_preprocess_with_static_tmcf(self):
        manifest_path = os.path.join(_TEST_DIR, 'manifest.json')
        with open(manifest_path, 'r', encoding='utf-8') as fh:
            manifest = json.load(fh)
        specs = manifest['import_specifications']
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(spec['import_name'],
                         'DynamicWorld_FloodEvents_Places_AutoRefresh')
        self.assertEqual(spec['scripts'],
                         ['download_script.py', 'preprocess.py'])
        self.assertNotIn('user_script_timeout', spec)
        self.assertEqual(spec['validation_config_file'],
                         'validation_config.json')
        self.assertEqual(
            spec['source_files'],
            [
                'input_files/geotiff/**/*.tif',
                'input_files/raster_csv/dw_flood_*.csv',
                'validation_config.json',
            ],
        )
        self.assertEqual(len(spec['import_inputs']),
                         len(preprocess._YEAR_SPLITS))
        for idx, (entry, (split_name, _, _)) in enumerate(
                zip(spec['import_inputs'], preprocess._YEAR_SPLITS)):
            self.assertEqual(entry['template_mcf'],
                             'dynamicworld_floodevents_places.tmcf')
            self.assertEqual(
                entry['cleaned_csv'],
                f'output/dynamicworld_floodevents_places_{split_name}.csv',
            )
            if idx == 0:
                self.assertEqual(entry['node_mcf'], 'provenance.mcf')
            else:
                self.assertNotIn('node_mcf', entry)


if __name__ == '__main__':
    unittest.main()
