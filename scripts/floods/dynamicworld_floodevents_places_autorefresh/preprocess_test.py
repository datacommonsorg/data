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
"""Unit tests for DynamicWorld_FloodEvents_Places_AutoRefresh preprocess."""

import csv
import os
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_TEST_DIR)))
for _path in (_REPO_ROOT, os.path.join(_REPO_ROOT, 'util')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from scripts.floods.dynamicworld_floodevents_places_autorefresh import download_script  # pylint: disable=wrong-import-position
from scripts.floods.dynamicworld_floodevents_places_autorefresh import preprocess  # pylint: disable=wrong-import-position


class PreprocessTest(unittest.TestCase):
    """Tests for DynamicWorld_FloodEvents_Places_AutoRefresh preprocessing."""

    def test_build_events_config_matches_flood_pipeline_config(self):
        cfg = preprocess._build_events_config(
            place_cache_file='/tmp/place_properties_cache_with_s2_10.pkl')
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

    def test_consolidate_place_svobs_csvs_supports_p1m_and_p1y(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            csv1 = os.path.join(tmp_dir, 'a.csv')
            out = os.path.join(tmp_dir, 'consolidated.csv')
            with open(csv1, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2026-10', 'P1M', '10.5', '2'])
                w.writerow(['country/IND', '2026', 'P1Y', '10.5', '2'])
                w.writerow(['country/IND', '2026', 'P1Y', '10.5', '2'])

            count = preprocess._consolidate_place_svobs_csvs([csv1], out)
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
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2026-10', 'P1M', '10.5', '2'])
                w.writerow(['country/IND', '2026-10', 'P1M', '99.0', '3'])

            with self.assertRaises(ValueError):
                preprocess._consolidate_place_svobs_csvs([csv1], out)

    def test_consolidate_place_svobs_cleans_tmp_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            src_csv = os.path.join(tmp_dir, 'in.csv')
            with open(src_csv, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['Earth', '2026-10', 'P1M', '1.5', '1'])
            out_csv = os.path.join(tmp_dir, 'out.csv')
            with mock.patch.object(preprocess.os,
                                   'replace',
                                   side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    preprocess._consolidate_place_svobs_csvs([src_csv], out_csv)
            leftovers = [f for f in os.listdir(tmp_dir) if '.tmp' in f]
            self.assertEqual(leftovers, [])
            self.assertFalse(os.path.exists(out_csv))

    def test_consolidate_matches_expected_fixture_all_place_types(self):
        sample_csv = os.path.join(_TEST_DIR, 'test_data',
                                  'sample_place_svobs.csv')
        expected_csv = os.path.join(_TEST_DIR, 'test_data',
                                    'expected_place_svobs.csv')
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_csv = os.path.join(tmp_dir, 'consolidated.csv')
            row_count = preprocess._consolidate_place_svobs_csvs([sample_csv],
                                                                 out_csv)
            self.assertEqual(row_count, 13)
            with open(out_csv, 'r', encoding='utf-8') as got_fh, \
                 open(expected_csv, 'r', encoding='utf-8') as exp_fh:
                self.assertEqual(got_fh.read(), exp_fh.read())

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
        self.assertEqual(referenced_cols, set(preprocess._PLACE_SVOBS_HEADER))
        self.assertIn('typeOf: dcs:StatVarObservation', content)
        self.assertIn('variableMeasured: dcs:Area_FloodEvent', content)
        self.assertIn('unit: dcs:SquareKilometer', content)
        self.assertIn('variableMeasured: dcs:Count_FloodEvent', content)

    def test_clean_local_preprocessing_outputs_preserves_downloads(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            out_dir = os.path.join(tmp_dir, 'out')
            for sub in ('geotiff', 'raster_csv', 'place_svobs', 'cache',
                        'events'):
                os.makedirs(os.path.join(in_dir, sub), exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)
            stale_split = os.path.join(
                out_dir, 'dynamicworld_floodevents_places_2015_2017.csv')
            with open(stale_split, 'w', encoding='utf-8') as fh:
                fh.write('stale\n')

            preprocess._clean_local_preprocessing_outputs(in_dir, out_dir)
            self.assertFalse(os.path.exists(os.path.join(in_dir, 'events')))
            self.assertFalse(os.path.exists(stale_split))
            for preserved in ('geotiff', 'raster_csv', 'place_svobs', 'cache'):
                self.assertTrue(os.path.isdir(os.path.join(in_dir, preserved)))

    def test_resolve_local_place_cache(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            self.assertEqual(preprocess._resolve_local_place_cache('', tmp_dir),
                             '')
            cache_file = os.path.join(tmp_dir, 'cache',
                                      preprocess._DEFAULT_PLACE_CACHE_FILENAME)
            os.makedirs(os.path.dirname(cache_file), exist_ok=True)
            with open(cache_file, 'wb') as fh:
                fh.write(b'PICKLE')
            self.assertEqual(preprocess._resolve_local_place_cache('', tmp_dir),
                             cache_file)
            self.assertEqual(
                preprocess._resolve_local_place_cache(cache_file, tmp_dir),
                cache_file)
            with self.assertRaises(FileNotFoundError):
                preprocess._resolve_local_place_cache(
                    os.path.join(tmp_dir, 'missing.pkl'), tmp_dir)

    def test_convert_geotiffs_isolates_explicit_files_from_stale_tifs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            geotiff_dir = os.path.join(tmp_dir, 'geotiff', '2026-10')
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

            with mock.patch.object(preprocess.subprocess,
                                   'run',
                                   side_effect=_fake_run):
                raster_csv = preprocess.convert_geotiffs_to_raster_csv(
                    geotiff_files=[wanted],
                    input_dir=tmp_dir,
                    obs_month='2026-10',
                    subprocess_timeout=321,
                )
            self.assertTrue(raster_csv.endswith('dw_flood_2026-10.csv'))
            self.assertEqual(seen_staged_targets, [os.path.realpath(wanted)])

    def test_ensure_month_raster_csv_reuses_or_converts_and_gates_cache(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            cache_dir = os.path.join(tmp_dir, 'cache')

            # 1. Existing downloaded raster CSV is returned directly.
            existing = os.path.join(in_dir, 'raster_csv',
                                    'dw_flood_2026-01.csv')
            os.makedirs(os.path.dirname(existing), exist_ok=True)
            with open(existing, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n1.0,2026-01,dcid:s2CellId/0x1\n')
            with mock.patch.object(
                    preprocess,
                    'convert_geotiffs_to_raster_csv',
            ) as mock_conv:
                got = preprocess._ensure_month_raster_csv(
                    input_dir=in_dir,
                    obs_month='2026-01',
                    cache_dir=cache_dir,
                    use_global_cache=True,
                )
            self.assertEqual(got, existing)
            mock_conv.assert_not_called()

            # 2. Downloaded GeoTIFFs are converted and persisted only on global runs.
            tif_dir = os.path.join(in_dir, 'geotiff', '2026-10')
            os.makedirs(tif_dir, exist_ok=True)
            tif_path = os.path.join(tif_dir, 'tile.tif')
            with open(tif_path, 'wb') as fh:
                fh.write(b'TIF')
            converted_csv = os.path.join(in_dir, 'raster_csv',
                                         'dw_flood_2026-10.csv')

            def _fake_convert(**_kwargs):
                with open(converted_csv, 'w', encoding='utf-8') as fh:
                    fh.write(
                        'area,date,s2CellId\n2.0,2026-10,dcid:s2CellId/0x2\n')
                return converted_csv

            # Non-global run must not write to cache_dir.
            with mock.patch.object(preprocess,
                                   'convert_geotiffs_to_raster_csv',
                                   side_effect=_fake_convert):
                got_regional = preprocess._ensure_month_raster_csv(
                    input_dir=in_dir,
                    obs_month='2026-10',
                    cache_dir=cache_dir,
                    use_global_cache=False,
                )
            self.assertEqual(got_regional, converted_csv)
            self.assertFalse(
                os.path.exists(
                    os.path.join(cache_dir, 'raster_csv',
                                 'dw_flood_2026-10.csv')))

            # Global run writes converted raster CSV through to cache_dir.
            os.remove(converted_csv)
            with mock.patch.object(preprocess,
                                   'convert_geotiffs_to_raster_csv',
                                   side_effect=_fake_convert):
                got_global = preprocess._ensure_month_raster_csv(
                    input_dir=in_dir,
                    obs_month='2026-10',
                    cache_dir=cache_dir,
                    use_global_cache=True,
                )
            self.assertEqual(got_global, converted_csv)
            self.assertTrue(
                os.path.exists(
                    os.path.join(cache_dir, 'raster_csv',
                                 'dw_flood_2026-10.csv')))

    def test_generate_place_svobs_for_year_skips_header_only_and_sets_timeout(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            header_only = os.path.join(tmp_dir, 'dw_flood_2026-01.csv')
            with open(header_only, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n')
            with mock.patch.object(preprocess.subprocess, 'run') as mock_run:
                res = preprocess.generate_place_svobs_for_year(
                    raster_csvs=[header_only],
                    input_dir=tmp_dir,
                    year='2026',
                    place_cache_file='',
                    subprocess_timeout=123,
                )
            self.assertEqual(res, [])
            mock_run.assert_not_called()

            valid_csv = os.path.join(tmp_dir, 'dw_flood_2026-02.csv')
            with open(valid_csv, 'w', encoding='utf-8') as fh:
                fh.write('area,date,s2CellId\n1.0,2026-02,dcid:s2CellId/0x1\n')
            with mock.patch.object(preprocess.subprocess, 'run') as mock_run:
                preprocess.generate_place_svobs_for_year(
                    raster_csvs=[header_only, valid_csv],
                    input_dir=tmp_dir,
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

    def test_persist_and_prior_year_completeness_helpers(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_dir = os.path.join(tmp_dir, 'gcs_cache')
            csv_2026_partial = os.path.join(tmp_dir, '2026_partial.csv')
            with open(csv_2026_partial, 'w', encoding='utf-8',
                      newline='') as fh:
                w = csv.writer(fh)
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2026-11', 'P1M', '100.0', '5'])
                w.writerow(['country/IND', '2026', 'P1Y', '100.0', '5'])

            persisted = preprocess._persist_annual_place_svobs(
                '2026', [csv_2026_partial], cache_dir)
            self.assertTrue(os.path.exists(persisted))
            self.assertTrue(
                download_script._place_svobs_csv_has_date(persisted, '2026-11'))
            self.assertFalse(
                download_script._is_place_svobs_year_complete([persisted],
                                                              2026))
            with self.assertRaisesRegex(RuntimeError, '2026.*2026-12'):
                preprocess._verify_prior_years_complete({2026: [persisted]},
                                                        2026, 2027)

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
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['country/IND', '2026-12', 'P1M', '100.0', '5'])
                w.writerow(['country/IND', '2026', 'P1Y', '100.0', '5'])
            preprocess._verify_prior_years_complete(
                {
                    2025: [csv_2025],
                    2026: [csv_2026_full],
                }, 2025, 2027)

    def test_write_year_split_csvs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'out')
            csvs_by_year = {}
            for yr in range(2015, 2027):
                p = os.path.join(tmp_dir, f'{yr}.csv')
                terminal = (
                    download_script._expected_completed_month_for_year(yr)
                    if yr < 2026 else '2026-10')
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(preprocess._PLACE_SVOBS_HEADER)
                    w.writerow(['country/IND', terminal, 'P1M', '20.0', '2'])
                csvs_by_year[yr] = [p]

            counts = preprocess._write_year_split_csvs(csvs_by_year, out_dir)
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

    def _make_fake_flags(self, **overrides):
        defaults = {
            'start_date': '',
            'end_date': '',
            'bounds': download_script._DEFAULT_BOUNDS,
            'input_dir': '',
            'output_dir': '',
            'cache_dir': '',
            'history_start_year': 2015,
            'carry_forward_prior_years': True,
            'write_year_splits': True,
            'consolidated_csv': preprocess._CONSOLIDATED_FILENAME,
            'place_cache_file': '',
            'use_gcs_cache': True,
            'skip_existing': False,
            'subprocess_timeout_secs': 100,
        }
        defaults.update(overrides)
        return types.SimpleNamespace(**defaults)

    def _seed_local_history(self, input_dir: str) -> None:
        place_dir = os.path.join(input_dir, 'place_svobs')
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

    def _write_raster_csv(self, input_dir: str, obs_month: str) -> str:
        m_csv = os.path.join(input_dir, 'raster_csv',
                             f'dw_flood_{obs_month}.csv')
        os.makedirs(os.path.dirname(m_csv), exist_ok=True)
        with open(m_csv, 'w', encoding='utf-8') as fh:
            fh.write(f'area,date,s2CellId\n1.0,{obs_month},dcid:s2CellId/0x1\n')
        return m_csv

    def test_main_default_ytd_writes_splits_and_separates_in_out(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'cache')
            self._seed_local_history(in_dir)
            self._write_raster_csv(in_dir, '2026-01')

            fake_flags = self._make_fake_flags(input_dir=in_dir,
                                               output_dir=out_dir,
                                               cache_dir=cache_dir)

            def _fake_gen_events(input_dir, year, **_kwargs):
                p = os.path.join(
                    input_dir, 'events',
                    f'DynamicWorldFloods-events-{year}-place_svobs.csv')
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(preprocess._PLACE_SVOBS_HEADER)
                    w.writerow(['Earth', f'{year}-01', 'P1M', '5.0', '1'])
                    w.writerow(['Earth', year, 'P1Y', '5.0', '1'])
                return [p]

            with mock.patch.object(preprocess, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'default_ytd_date_range',
                                   return_value=('2026-01-01', '2026-02-01')), \
                 mock.patch.object(preprocess,
                                   'generate_place_svobs_for_year',
                                   side_effect=_fake_gen_events):
                preprocess.main([])

            for split_name, _, _ in preprocess._YEAR_SPLITS:
                split_path = os.path.join(
                    out_dir,
                    preprocess._SPLIT_FILENAME_TEMPLATE.format(
                        split_name=split_name))
                self.assertTrue(os.path.exists(split_path), msg=split_name)
            # Raw/intermediate files stay in input_dir, separate from output_dir.
            self.assertTrue(os.path.isdir(os.path.join(in_dir, 'raster_csv')))
            self.assertFalse(os.path.exists(os.path.join(out_dir,
                                                         'raster_csv')))
            # 2026 annual cache persisted on default YTD run.
            self.assertTrue(
                os.path.exists(
                    os.path.join(
                        cache_dir, 'place_svobs',
                        'DynamicWorldFloods-events-2026-place_svobs.csv')))

    def test_main_custom_date_range_gates_carry_forward_and_raises_on_empty(
            self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'cache')
            self._seed_local_history(in_dir)
            self._write_raster_csv(in_dir, '2026-01')

            fake_flags = self._make_fake_flags(
                start_date='2026-01-01',
                end_date='2026-02-01',
                input_dir=in_dir,
                output_dir=out_dir,
                cache_dir=cache_dir,
            )

            def _fake_gen_events(input_dir, year, **_kwargs):
                p = os.path.join(input_dir, 'events', f'{year}.csv')
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(preprocess._PLACE_SVOBS_HEADER)
                    w.writerow(['Earth', '2026-01', 'P1M', '5.0', '1'])
                return [p]

            with mock.patch.object(preprocess, '_FLAGS', fake_flags), \
                 mock.patch.object(preprocess,
                                   'generate_place_svobs_for_year',
                                   side_effect=_fake_gen_events):
                preprocess.main([])

            # Custom date range must NOT carry forward 2025 or persist 2026 cache.
            self.assertFalse(
                os.path.exists(
                    os.path.join(
                        cache_dir, 'place_svobs',
                        'DynamicWorldFloods-events-2026-place_svobs.csv')))
            consolidated = os.path.join(out_dir,
                                        preprocess._CONSOLIDATED_FILENAME)
            with open(consolidated, 'r', encoding='utf-8') as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual([r['observationDate'] for r in rows], ['2026-01'])

            # Empty output must raise RuntimeError.
            empty_flags = self._make_fake_flags(
                start_date='2026-01-01',
                end_date='2026-02-01',
                input_dir=os.path.join(tmp_dir, 'empty_in'),
                output_dir=out_dir,
                cache_dir=cache_dir,
            )
            with mock.patch.object(preprocess, '_FLAGS', empty_flags):
                with self.assertRaisesRegex(RuntimeError, 'has 0 rows'):
                    preprocess.main([])

    def test_main_2027_rollover_reuses_complete_2026(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'in')
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'cache')
            self._seed_local_history(in_dir)
            self._write_raster_csv(in_dir, '2027-01')
            local_2026 = os.path.join(
                in_dir, 'place_svobs',
                'DynamicWorldFloods-events-2026-place_svobs.csv')
            with open(local_2026, 'w', encoding='utf-8', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(preprocess._PLACE_SVOBS_HEADER)
                w.writerow(['Earth', '2026-12', 'P1M', '12.0', '2'])
                w.writerow(['Earth', '2026', 'P1Y', '12.0', '2'])

            fake_flags = self._make_fake_flags(input_dir=in_dir,
                                               output_dir=out_dir,
                                               cache_dir=cache_dir)

            def _fake_gen_events(input_dir, year, **_kwargs):
                p = os.path.join(
                    input_dir, 'events',
                    f'DynamicWorldFloods-events-{year}-place_svobs.csv')
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(preprocess._PLACE_SVOBS_HEADER)
                    w.writerow(['Earth', f'{year}-01', 'P1M', '5.0', '1'])
                    w.writerow(['Earth', year, 'P1Y', '5.0', '1'])
                return [p]

            with mock.patch.object(preprocess, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'default_ytd_date_range',
                                   return_value=('2027-01-01', '2027-02-01')), \
                 mock.patch.object(preprocess,
                                   'generate_place_svobs_for_year',
                                   side_effect=_fake_gen_events) as mock_gen:
                preprocess.main([])

            # Only 2027 is computed; complete 2026 is reused without recomputing.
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
                    in_dir = os.path.join(tmp_dir, 'in')
                    out_dir = os.path.join(tmp_dir, 'out')
                    cache_dir = os.path.join(tmp_dir, 'cache')
                    self._seed_local_history(in_dir)
                    self._write_raster_csv(in_dir, '2027-01')
                    for m in range(1, 13):
                        self._write_raster_csv(in_dir, f'2026-{m:02d}')
                    cached_2026 = os.path.join(
                        cache_dir, 'place_svobs',
                        'DynamicWorldFloods-events-2026-place_svobs.csv')
                    if scenario == 'partial':
                        os.makedirs(os.path.dirname(cached_2026), exist_ok=True)
                        with open(cached_2026,
                                  'w',
                                  encoding='utf-8',
                                  newline='') as fh:
                            w = csv.writer(fh)
                            w.writerow(preprocess._PLACE_SVOBS_HEADER)
                            w.writerow(['Earth', '2026-11', 'P1M', '11.0', '1'])

                    fake_flags = self._make_fake_flags(input_dir=in_dir,
                                                       output_dir=out_dir,
                                                       cache_dir=cache_dir)

                    def _fake_gen_events(input_dir, year, raster_csvs,
                                         **_kwargs):
                        p = os.path.join(
                            input_dir, 'events',
                            f'DynamicWorldFloods-events-{year}-place_svobs.csv')
                        os.makedirs(os.path.dirname(p), exist_ok=True)
                        with open(p, 'w', encoding='utf-8', newline='') as fh:
                            w = csv.writer(fh)
                            w.writerow(preprocess._PLACE_SVOBS_HEADER)
                            for rc in raster_csvs:
                                month = os.path.basename(rc).replace(
                                    'dw_flood_', '').replace('.csv', '')
                                w.writerow(['Earth', month, 'P1M', '5.0', '1'])
                            w.writerow(['Earth', year, 'P1Y', '5.0', '1'])
                        return [p]

                    with mock.patch.object(preprocess, '_FLAGS', fake_flags), \
                         mock.patch.object(
                             download_script,
                             'default_ytd_date_range',
                             return_value=('2027-01-01', '2027-02-01')), \
                         mock.patch.object(
                             preprocess,
                             'generate_place_svobs_for_year',
                             side_effect=_fake_gen_events) as mock_gen:
                        preprocess.main([])

                    self.assertEqual(mock_gen.call_count, 2)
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
            in_dir = os.path.join(tmp_dir, 'in')
            out_dir = os.path.join(tmp_dir, 'out')
            cache_dir = os.path.join(tmp_dir, 'cache')
            self._seed_local_history(in_dir)
            self._write_raster_csv(in_dir, '2027-01')
            for m in range(1, 13):
                self._write_raster_csv(in_dir, f'2026-{m:02d}')
            fake_flags = self._make_fake_flags(input_dir=in_dir,
                                               output_dir=out_dir,
                                               cache_dir=cache_dir)

            def _fake_gen_incomplete(input_dir, year, **_kwargs):
                p = os.path.join(
                    input_dir, 'events',
                    f'DynamicWorldFloods-events-{year}-place_svobs.csv')
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(preprocess._PLACE_SVOBS_HEADER)
                    # Deliberately omit 2026-12 to simulate incomplete recompute.
                    w.writerow(['Earth', f'{year}-11', 'P1M', '5.0', '1'])
                return [p]

            with mock.patch.object(preprocess, '_FLAGS', fake_flags), \
                 mock.patch.object(download_script,
                                   'default_ytd_date_range',
                                   return_value=('2027-01-01', '2027-02-01')), \
                 mock.patch.object(preprocess,
                                   'generate_place_svobs_for_year',
                                   side_effect=_fake_gen_incomplete):
                with self.assertRaisesRegex(RuntimeError, '2026.*2026-12'):
                    preprocess.main([])


if __name__ == '__main__':
    unittest.main()
