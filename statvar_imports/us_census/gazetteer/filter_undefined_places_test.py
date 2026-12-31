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
"""Hermetic unit tests for filter_undefined_places.py."""

import csv
import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import filter_undefined_places

_HEADER = ('observationAbout,observationDate,variableMeasured,'
           'value,unit,measurementMethod,#input\n')


def _write_sample_csv(path: str, rows: list[str]) -> None:
    with open(path, 'w', encoding='utf-8', newline='\n') as fp:
        fp.write(_HEADER)
        for row in rows:
            fp.write(f'{row}\n')


class FilterUndefinedPlacesTest(unittest.TestCase):
    """Tests for filtering observations referencing undefined places."""

    def test_drops_undefined_places_and_writes_audit_outputs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_csv = os.path.join(tmpdir, 'surface_area.csv')
            dropped_txt = os.path.join(tmpdir, 'dropped.txt')
            counters_csv = os.path.join(tmpdir, 'counters.csv')

            rows = [
                'dcid:geoId/01,2018,dcid:SurfaceArea,52420.2,SquareMile,DataCommonsAggregate,a:1',
                'dcid:geoId/01,2026,dcid:SurfaceArea,52420.0,SquareMile,DataCommonsAggregate,a:2',
                'dcid:geoId/9999999,2026,dcid:SurfaceArea,12.34,SquareMile,DataCommonsAggregate,a:3',
                'dcid:zip/00601,2026,dcid:SurfaceArea,64.6874,SquareMile,DataCommonsAggregate,a:4',
            ]
            _write_sample_csv(in_csv, rows)

            defined_map = {
                'geoId/01': True,
                'geoId/9999999': False,
                'zip/00601': True,
            }

            with mock.patch.object(
                    filter_undefined_places.dc_api_wrapper,
                    'dc_api_is_defined_dcid',
                    side_effect=lambda dcids, cfg=None:
                {d: defined_map[d] for d in dcids},
            ):
                counters = filter_undefined_places.filter_csv_by_defined_places(
                    input_csv=in_csv,
                    output_csv=in_csv,  # In-place atomic replacement
                    max_workers=2,
                    max_drop_fraction=0.5,
                    dropped_places_output=dropped_txt,
                    counters_output=counters_csv,
                )

            self.assertEqual(counters['input-rows'], 4)
            self.assertEqual(counters['output-rows'], 3)
            self.assertEqual(counters['dropped-rows'], 1)
            self.assertEqual(counters['unique-places-checked'], 3)
            self.assertEqual(counters['defined-places'], 2)
            self.assertEqual(counters['undefined-places-dropped'], 1)

            with open(in_csv, 'r', encoding='utf-8') as fp:
                lines = [line.rstrip('\n') for line in fp]
            self.assertEqual(len(lines), 4)
            self.assertFalse(any('9999999' in line for line in lines))
            self.assertEqual(lines[1], rows[0])
            self.assertEqual(lines[3], rows[3])

            with open(dropped_txt, 'r', encoding='utf-8') as fp:
                self.assertEqual(fp.read().splitlines(), ['geoId/9999999'])

            with open(counters_csv, 'r', encoding='utf-8', newline='') as fp:
                cnt_rows = {r['counter']: r['value'] for r in csv.DictReader(fp)}
            self.assertEqual(cnt_rows['undefined-places-dropped'], '1')
            self.assertEqual(cnt_rows['dropped-rows'], '1')

    def test_defined_places_mcf_skips_api_for_known_nodes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_csv = os.path.join(tmpdir, 'surface_area.csv')
            out_csv = os.path.join(tmpdir, 'filtered.csv')
            known_mcf = os.path.join(tmpdir, 'known.mcf')
            _write_sample_csv(in_csv, [
                'dcid:geoId/01,2026,dcid:SurfaceArea,52420.0,SquareMile,DataCommonsAggregate,a:1',
                'geoId/02,2026,dcid:SurfaceArea,665724.9,SquareMile,DataCommonsAggregate,a:2',
            ])
            with open(known_mcf, 'w', encoding='utf-8') as fp:
                fp.write('Node: dcid:geoId/01\ntypeOf: dcid:State\n')

            queried: list[str] = []

            def fake_is_defined(dcids, cfg=None):
                del cfg
                queried.extend(dcids)
                return {d: True for d in dcids}

            with mock.patch.object(
                    filter_undefined_places.dc_api_wrapper,
                    'dc_api_is_defined_dcid',
                    side_effect=fake_is_defined,
            ):
                counters = filter_undefined_places.filter_csv_by_defined_places(
                    input_csv=in_csv,
                    output_csv=out_csv,
                    defined_places_mcf=known_mcf,
                    max_workers=1,
                )

            self.assertEqual(queried, ['geoId/02'])
            self.assertEqual(counters['defined-places'], 2)
            self.assertEqual(counters['undefined-places-dropped'], 0)

    def test_fails_loud_and_preserves_output_when_drop_fraction_exceeded(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_csv = os.path.join(tmpdir, 'surface_area.csv')
            out_csv = os.path.join(tmpdir, 'out.csv')
            _write_sample_csv(in_csv, [
                'dcid:geoId/01,2026,dcid:SurfaceArea,52420.0,SquareMile,DataCommonsAggregate,a:1',
                'dcid:geoId/99,2026,dcid:SurfaceArea,10.0,SquareMile,DataCommonsAggregate,a:2',
            ])
            with open(out_csv, 'w', encoding='utf-8') as fp:
                fp.write('SENTINEL\n')

            with mock.patch.object(
                    filter_undefined_places.dc_api_wrapper,
                    'dc_api_is_defined_dcid',
                    return_value={
                        'geoId/01': True,
                        'geoId/99': False
                    },
            ):
                with self.assertRaises(RuntimeError):
                    filter_undefined_places.filter_csv_by_defined_places(
                        input_csv=in_csv,
                        output_csv=out_csv,
                        max_drop_fraction=0.05,
                        max_workers=1,
                    )

            with open(out_csv, 'r', encoding='utf-8') as fp:
                self.assertEqual(fp.read(), 'SENTINEL\n')

    def test_propagates_api_failure_loudly(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_csv = os.path.join(tmpdir, 'surface_area.csv')
            out_csv = os.path.join(tmpdir, 'out.csv')
            _write_sample_csv(in_csv, [
                'dcid:geoId/01,2026,dcid:SurfaceArea,52420.0,SquareMile,DataCommonsAggregate,a:1',
            ])

            with mock.patch.object(
                    filter_undefined_places.dc_api_wrapper,
                    'dc_api_is_defined_dcid',
                    side_effect=OSError('network unreachable'),
            ):
                with self.assertRaises(RuntimeError):
                    filter_undefined_places.filter_csv_by_defined_places(
                        input_csv=in_csv,
                        output_csv=out_csv,
                        max_workers=1,
                    )
            self.assertFalse(os.path.exists(out_csv))

    def test_cli_main_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            in_csv = os.path.join(tmpdir, 'surface_area.csv')
            out_csv = os.path.join(tmpdir, 'filtered.csv')
            _write_sample_csv(in_csv, [
                'dcid:geoId/01,2026,dcid:SurfaceArea,52420.0,SquareMile,DataCommonsAggregate,a:1',
            ])
            with mock.patch.object(
                    filter_undefined_places.dc_api_wrapper,
                    'dc_api_is_defined_dcid',
                    return_value={'geoId/01': True},
            ):
                rc = filter_undefined_places.main(
                    [f'--input_csv={in_csv}', f'--output_csv={out_csv}'])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(out_csv))


if __name__ == '__main__':
    unittest.main()
