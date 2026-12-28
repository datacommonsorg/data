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
"""Unit tests for merge_places_csv.py."""

import csv
import os
import sys
import tempfile
import unittest

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import merge_places_csv


class MergePlacesCsvTest(unittest.TestCase):
    """Tests for normalizing and merging StatVarProcessor Place CSV outputs."""

    def test_merges_and_normalizes_svp_csv_rows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cbsa_csv = os.path.join(tmpdir, 'places_cbsa.csv')
            place_csv = os.path.join(tmpdir, 'places_place.csv')
            out_csv = os.path.join(tmpdir, 'gazetteer_places.csv')
            cnt_csv = os.path.join(tmpdir, 'counters.csv')

            # StatVarProcessor writes CSVs with doublequote=False, escapechar='\\'
            # and outer quotes around bracketed/comma-containing values; PV maps
            # encode literal name commas as '&#44;' and multi-value references as ';'.
            with open(cbsa_csv, 'w', encoding='utf-8', newline='') as fp:
                fp.write(
                    'dcid,typeOf,name,geoId,usCensusGeoId,containedInPlace,'
                    'overlapsWith,landArea,waterArea,latitude,longitude,'
                    'location,combinedStatisticalAreaCode,statisticalAreaType\n'
                )
                fp.write('geoId/C17140,dcs:CensusCoreBasedStatisticalArea,'
                         '\\"Cincinnati&#44; OH-KY-IN Metro Area\\",'
                         '\\"C17140\\",\\"310M700US17140\\",dcid:country/USA,'
                         'dcid:geoId/18;dcid:geoId/21;dcid:geoId/39,'
                         '\\"[SquareMeter 11357659903]\\",'
                         '\\"[SquareMeter 208687734]\\",'
                         '\\"39.078597\\",\\"-84.463538\\",'
                         '\\"[LatLong 39.078597 -84.463538]\\",'
                         '\\"178\\",\\"1\\"\n')

            with open(place_csv, 'w', encoding='utf-8', newline='') as fp:
                fp.write(
                    'dcid,typeOf,name,geoId,usCensusGeoId,ansiCode,'
                    'censusAreaDescriptionCode,censusFunctionalStatusCode,'
                    'containedInPlace,landArea,waterArea,latitude,longitude,'
                    'location\n')
                fp.write('geoId/0100484,schema:City;dcs:Town,'
                         '\\"Addison\\",\\"0100484\\",\\"1600000US0100484\\",'
                         '\\"02405123\\",\\"43\\",\\"A\\",dcid:geoId/01,'
                         '\\"[SquareMeter 9765510]\\",'
                         '\\"[SquareMeter 82835]\\",'
                         '\\"34.202681\\",\\"-87.178004\\",'
                         '\\"[LatLong 34.202681 -87.178004]\\"\n')

            counters = merge_places_csv.merge_places_csv(
                input_csvs=os.path.join(tmpdir, 'places_*.csv'),
                output_csv=out_csv,
                counters_output=cnt_csv,
            )

            self.assertEqual(counters['input-files'], 2)
            self.assertEqual(counters['input-rows'], 2)
            self.assertEqual(counters['output-rows'], 2)

            with open(out_csv, 'r', encoding='utf-8', newline='') as fp:
                rows = list(csv.DictReader(fp))
            self.assertEqual(len(rows), 2)

            by_dcid = {r['dcid']: r for r in rows}
            cbsa = by_dcid['geoId/C17140']
            self.assertEqual(cbsa['typeOf'],
                             'dcs:CensusCoreBasedStatisticalArea')
            self.assertEqual(cbsa['name'], '"Cincinnati, OH-KY-IN Metro Area"')
            self.assertEqual(cbsa['geoId'], '"C17140"')
            self.assertEqual(cbsa['overlapsWith'],
                             'dcid:geoId/18,dcid:geoId/21,dcid:geoId/39')
            self.assertEqual(cbsa['landArea'], '[SquareMeter 11357659903]')
            self.assertEqual(cbsa['location'], '[LatLong 39.078597 -84.463538]')
            self.assertEqual(cbsa['combinedStatisticalAreaCode'], '"178"')

            place = by_dcid['geoId/0100484']
            self.assertEqual(place['typeOf'], 'schema:City,dcs:Town')
            self.assertEqual(place['ansiCode'], '"02405123"')
            self.assertEqual(place['geoId'], '"0100484"')
            self.assertEqual(place['waterArea'], '[SquareMeter 82835]')

            self.assertTrue(os.path.exists(cnt_csv))

    def test_duplicate_dcid_merges_subset_and_rejects_conflict(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv1 = os.path.join(tmpdir, 'p1.csv')
            csv2 = os.path.join(tmpdir, 'p2.csv')
            out_csv = os.path.join(tmpdir, 'out.csv')

            with open(csv1, 'w', encoding='utf-8', newline='') as fp:
                fp.write('dcid,typeOf,name\n')
                fp.write('geoId/01,dcs:State,\\"Alabama\\"\n')
            with open(csv2, 'w', encoding='utf-8', newline='') as fp:
                fp.write('dcid,typeOf,geoId\n')
                fp.write('geoId/01,dcs:State,\\"01\\"\n')

            counters = merge_places_csv.merge_places_csv(
                input_csvs=f'{csv1},{csv2}',
                output_csv=out_csv,
            )
            self.assertEqual(counters['duplicate-dcids-merged'], 1)
            self.assertEqual(counters['output-rows'], 1)
            with open(out_csv, 'r', encoding='utf-8', newline='') as fp:
                row = next(csv.DictReader(fp))
            self.assertEqual(row['name'], '"Alabama"')
            self.assertEqual(row['geoId'], '"01"')

            # Conflicting value must raise ValueError.
            with open(csv2, 'w', encoding='utf-8', newline='') as fp:
                fp.write('dcid,typeOf,name\n')
                fp.write('geoId/01,dcs:State,\\"Alaska\\"\n')
            with self.assertRaises(ValueError):
                merge_places_csv.merge_places_csv(
                    input_csvs=f'{csv1},{csv2}',
                    output_csv=out_csv,
                )

    def test_cli_main_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv1 = os.path.join(tmpdir, 'places_state.csv')
            out_csv = os.path.join(tmpdir, 'merged.csv')
            with open(csv1, 'w', encoding='utf-8', newline='') as fp:
                fp.write('dcid,typeOf,name,geoId\n')
                fp.write('geoId/01,dcs:State,\\"Alabama\\",\\"01\\"\n')
            rc = merge_places_csv.main(
                [f'--input_csvs={csv1}', f'--output_csv={out_csv}'])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(out_csv))


if __name__ == '__main__':
    unittest.main()
