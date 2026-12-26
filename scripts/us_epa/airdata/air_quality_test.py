# Copyright 2021 Google LLC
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
'''
Unit tests for air_quality.py

Usage: python3 -m unittest discover -v -s . -p "*_test.py"
'''
import csv
from datetime import datetime
import io
import os
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

import requests

module_dir_ = os.path.dirname(__file__)

sys.path.append(module_dir_)

import air_quality
from air_quality import _sanitize_dcid_component
from air_quality import create_csv
from air_quality import create_sites_mcf
from air_quality import get_camel_case
from air_quality import write_csv
from air_quality import write_sites_mcf
from air_quality import write_tmcf


class TestCriteriaGasesTest(unittest.TestCase):

    def test_write_csv(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with open(
                    os.path.join(module_dir_, 'test_data/test_import_data.csv'),
                    'r') as f:
                test_csv = os.path.join(tmp_dir, 'test_csv.csv')
                test_sites_mcf = os.path.join(tmp_dir,
                                              'EPA_AirQuality_sites.mcf')
                create_csv(test_csv)
                create_sites_mcf(test_sites_mcf)

                reader = csv.DictReader(f)
                seen_sites = set()
                write_csv(test_csv,
                          reader,
                          sites_mcf_file_path=test_sites_mcf,
                          seen_sites=seen_sites)

                expected_csv = os.path.join(module_dir_,
                                            'test_data/test_import.csv')
                with open(test_csv, 'r') as test:
                    test_str: str = test.read()
                    with open(expected_csv, 'r') as expected:
                        expected_str: str = expected.read()
                        self.assertEqual(test_str, expected_str)

                expected_sand_mountain = (
                    'Node: dcid:epa/010499991\n'
                    'typeOf: dcs:AirQualitySite\n'
                    'name: "Sand Mountain"\n'
                    'location: [latLong 34.289001 -85.970065]\n'
                    'containedInPlace: dcid:geoId/01049\n')
                expected_birmingham = ('Node: dcid:epa/010730023\n'
                                       'typeOf: dcs:AirQualitySite\n'
                                       'name: "North Birmingham"\n'
                                       'location: [latLong 33.553056 -86.815]\n'
                                       'containedInPlace: dcid:geoId/01073\n')
                with open(test_sites_mcf, 'r') as test_mcf:
                    test_mcf_str = test_mcf.read()
                    self.assertIn(expected_sand_mountain, test_mcf_str)
                    self.assertIn(expected_birmingham, test_mcf_str)
                    # Verify each site appears exactly once (uniqueness)
                    self.assertEqual(
                        test_mcf_str.count('Node: dcid:epa/010499991'), 1)
                    self.assertEqual(
                        test_mcf_str.count('Node: dcid:epa/010730023'), 1)

    def test_write_tmcf(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_tmcf = os.path.join(tmp_dir, 'test_tmcf.tmcf')
            write_tmcf(test_tmcf)

            expected_tmcf = os.path.join(module_dir_, 'EPA_AirQuality.tmcf')
            with open(test_tmcf, 'r') as test:
                test_str: str = test.read()
                with open(expected_tmcf, 'r') as expected:
                    expected_str: str = expected.read()
                    self.assertEqual(test_str, expected_str)

    def test_filter_cross_border_monitors(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            create_sites_mcf(test_sites_mcf)
            observations = [
                {
                    'State Code': '80',
                    'County Code': '001',
                    'Site Num': '0001',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '32.5',
                    'Longitude': '-117.0',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Mexico Monitor',
                },
                {
                    'State Code': 'CC',
                    'County Code': '004',
                    'Site Num': '0002',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '44.8',
                    'Longitude': '-66.9',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Canada Monitor',
                },
            ]
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_csv, 'r') as f:
                reader = list(csv.DictReader(f))
                self.assertEqual(len(reader), 0)
            with open(test_sites_mcf, 'r') as f_sites:
                self.assertEqual(f_sites.read().strip(), '')

    def test_unit_mapping(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            create_sites_mcf(test_sites_mcf)
            observations = [
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '0023',
                    'Parameter Code': '88101',
                    'POC': '1',
                    'Latitude': '33.55',
                    'Longitude': '-86.81',
                    'Pollutant Standard': 'PM25 24-hour 2012',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Micrograms/cubic meter (LC)',
                    'Arithmetic Mean': '3.8',
                    '1st Max Value': '3.8',
                    'AQI': '16',
                    'Local Site Name': 'North Birmingham',
                },
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '0023',
                    'Parameter Code': '81102',
                    'POC': '4',
                    'Latitude': '33.55',
                    'Longitude': '-86.81',
                    'Pollutant Standard': 'PM10 24-hour 2006',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Micrograms/cubic meter (25 C)',
                    'Arithmetic Mean': '11',
                    '1st Max Value': '11',
                    'AQI': '10',
                    'Local Site Name': 'North Birmingham',
                },
            ]
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_csv, 'r') as f:
                rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0]['Units'], 'MicrogramsPerCubicMeter_lc')
                self.assertEqual(rows[1]['Units'],
                                 'MicrogramsPerCubicMeter_25C')
            with open(test_sites_mcf, 'r') as f_sites:
                test_sites_str = f_sites.read()
                self.assertEqual(
                    test_sites_str.count('Node: dcid:epa/010730023'), 1)

    def test_filter_cross_border_monitors_defensive(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            create_sites_mcf(test_sites_mcf)
            observations = [
                {
                    'State Code': ' 80 ',
                    'County Code': '001',
                    'Site Num': '0001',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '32.5',
                    'Longitude': '-117.0',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Mexico Monitor Padded',
                },
                {
                    'State Code': 'cc',
                    'County Code': '004',
                    'Site Num': '0002',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '44.8',
                    'Longitude': '-66.9',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Canada Monitor Lowercase',
                },
            ]
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_csv, 'r') as f:
                reader = list(csv.DictReader(f))
                self.assertEqual(len(reader), 0)
            with open(test_sites_mcf, 'r') as f_sites:
                self.assertEqual(f_sites.read().strip(), '')

    def test_missing_coordinates(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            create_sites_mcf(test_sites_mcf)
            observations = [
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '9999',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '   ',
                    'Longitude': '',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.02',
                    '1st Max Value': '0.03',
                    'AQI': '20',
                    'Local Site Name': 'No Coords Site',
                },
            ]
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_csv, 'r') as f:
                rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['Site_Location'], '')
            with open(test_sites_mcf, 'r') as f_sites:
                mcf_content = f_sites.read()
                self.assertIn('Node: dcid:epa/010739999\n', mcf_content)
                self.assertIn('typeOf: dcs:AirQualitySite\n', mcf_content)
                self.assertIn('name: "No Coords Site"\n', mcf_content)
                self.assertIn('containedInPlace: dcid:geoId/01073\n',
                              mcf_content)
                self.assertNotIn('location:', mcf_content)

    def test_site_name_newline_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            create_sites_mcf(test_sites_mcf)
            observations = [
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '8888',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '33.5',
                    'Longitude': '-86.8',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.02',
                    '1st Max Value': '0.03',
                    'AQI': '20',
                    'Local Site Name': 'Multi-line\nSite "Name" \n ',
                },
            ]
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_sites_mcf, 'r') as f_sites:
                mcf_content = f_sites.read()
                self.assertIn('name: "Multi-line Site \\"Name\\""\n',
                              mcf_content)
            with open(test_csv, 'r') as f_csv:
                raw_csv = f_csv.read()
                self.assertIn('"Multi-line Site ""Name"""', raw_csv)
                self.assertNotIn('\\"', raw_csv)
                f_csv.seek(0)
                rows = list(csv.DictReader(f_csv))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['Site_Name'], 'Multi-line Site "Name"')

    def test_seen_sites_whitespace_reloading(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            with open(test_sites_mcf, 'w') as f:
                f.write('   Node: dcid: epa/010730023  \n'
                        'typeOf: dcs:AirQualitySite\n\n')

            observations = [
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '0023',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '33.55',
                    'Longitude': '-86.81',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'North Birmingham',
                },
            ]
            # When seen_sites is not passed, it should reload from test_sites_mcf
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_sites_mcf, 'r') as f_sites:
                mcf_content = f_sites.read()
                # Should not have appended another node
                self.assertEqual(mcf_content.count('epa/010730023'), 1)

    def test_site_coordinate_enrichment_from_later_record(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            create_sites_mcf(test_sites_mcf)
            observations = [
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '7777',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '',
                    'Longitude': '',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.02',
                    '1st Max Value': '0.03',
                    'AQI': '20',
                    'Local Site Name': '',
                },
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '7777',
                    'Parameter Code': '42401',
                    'POC': '1',
                    'Latitude': '33.55',
                    'Longitude': '-86.81',
                    'Pollutant Standard': 'SO2 1-hour 2010',
                    'Date Local': '2021-01-02',
                    'Units of Measure': 'Parts per billion',
                    'Arithmetic Mean': '0.5',
                    '1st Max Value': '1.0',
                    'AQI': '5',
                    'Local Site Name': 'Enriched Site Name',
                },
            ]
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_sites_mcf, 'r') as f_sites:
                mcf_content = f_sites.read()
                self.assertIn('Node: dcid:epa/010737777\n', mcf_content)
                self.assertIn('name: "Enriched Site Name"\n', mcf_content)
                self.assertIn('location: [latLong 33.55 -86.81]\n', mcf_content)
                self.assertEqual(mcf_content.count('epa/010737777'), 1)

    def test_defensive_county_and_site_padding(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            create_sites_mcf(test_sites_mcf)
            observations = [
                {
                    'State Code': ' 1 ',
                    'County Code': ' 73 ',
                    'Site Num': ' 23 ',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '33.5',
                    'Longitude': '-86.8',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Padded IDs Site',
                },
            ]
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_csv, 'r') as f:
                rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['Site_Number'], 'epa/010730023')
                self.assertEqual(rows[0]['County'], 'dcid:geoId/01073')
            with open(test_sites_mcf, 'r') as f_sites:
                mcf_content = f_sites.read()
                self.assertIn('Node: dcid:epa/010730023\n', mcf_content)
                self.assertIn('containedInPlace: dcid:geoId/01073\n',
                              mcf_content)

    def test_get_camel_case_punctuation_stripping(self):
        self.assertEqual(get_camel_case('Micrograms/cubic meter (25 C)'),
                         'MicrogramsCubicMeter25C')
        self.assertEqual(get_camel_case('parts-per-million'), 'PartsPerMillion')
        self.assertEqual(get_camel_case(' - '), '')

    def test_write_sites_mcf(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_mcf = os.path.join(tmp_dir, 'sites.mcf')
            sites_dict = {
                'epa/020200018': {
                    'name': 'Anchorage Monitor',
                    'lat': '61.21',
                    'lon': '-149.88',
                    'county': 'dcid:geoId/02020',
                },
                'epa/010730023': {
                    'name': 'North Birmingham',
                    'lat': '33.55',
                    'lon': '-86.81',
                    'county': 'dcid:geoId/01073',
                },
            }
            write_sites_mcf(test_mcf, sites_dict)
            with open(test_mcf, 'r') as f:
                content = f.read()
                # Sorted order: 010730023 must appear before 020200018
                idx_bham = content.find('Node: dcid:epa/010730023')
                idx_anch = content.find('Node: dcid:epa/020200018')
                self.assertTrue(idx_bham < idx_anch)

    def test_sanitize_dcid_component(self):
        self.assertEqual(_sanitize_dcid_component(None, 2), '')
        self.assertEqual(_sanitize_dcid_component('', 2), '')
        self.assertEqual(_sanitize_dcid_component('   ', 2), '')
        self.assertEqual(_sanitize_dcid_component('None', 2), '')
        self.assertEqual(_sanitize_dcid_component('null', 2), '')
        self.assertEqual(_sanitize_dcid_component('nan', 2), '')
        self.assertEqual(_sanitize_dcid_component('1.0', 2), '01')
        self.assertEqual(_sanitize_dcid_component('80.0', 2), '80')
        self.assertEqual(_sanitize_dcid_component(' 73 ', 3), '073')
        self.assertEqual(_sanitize_dcid_component(' 23 ', 4), '0023')
        self.assertEqual(_sanitize_dcid_component('cc', 2), 'CC')
        self.assertEqual(_sanitize_dcid_component('bad!code', 2), '')

    def test_filter_cross_border_float_codes(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            create_sites_mcf(test_sites_mcf)
            observations = [
                {
                    'State Code': '80.0',
                    'County Code': '001',
                    'Site Num': '0001',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '32.5',
                    'Longitude': '-117.0',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Mexico Float Monitor',
                },
                {
                    'State Code': 'CC.0',
                    'County Code': '004',
                    'Site Num': '0002',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '44.8',
                    'Longitude': '-66.9',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Canada Float Monitor',
                },
            ]
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_csv, 'r') as f:
                reader = list(csv.DictReader(f))
                self.assertEqual(len(reader), 0)
            with open(test_sites_mcf, 'r') as f_sites:
                self.assertEqual(f_sites.read().strip(), '')

    def test_skip_missing_dcid_components(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            test_sites_mcf = os.path.join(tmp_dir, 'test_sites.mcf')
            create_csv(test_csv)
            create_sites_mcf(test_sites_mcf)
            observations = [
                {
                    'State Code': None,
                    'County Code': '073',
                    'Site Num': '0023',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '33.5',
                    'Longitude': '-86.8',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Missing State Code',
                },
                {
                    'State Code': '01',
                    'County Code': '',
                    'Site Num': '0023',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '33.5',
                    'Longitude': '-86.8',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Empty County Code',
                },
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': None,
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '33.5',
                    'Longitude': '-86.8',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Missing Site Num',
                },
            ]
            write_csv(test_csv,
                      iter(observations),
                      sites_mcf_file_path=test_sites_mcf)
            with open(test_csv, 'r') as f:
                rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), 0)
            with open(test_sites_mcf, 'r') as f_sites:
                mcf_content = f_sites.read()
                self.assertNotIn('None', mcf_content)
                self.assertNotIn('epa/000000000', mcf_content)

    def test_empty_site_name_omits_mcf_property(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_mcf = os.path.join(tmp_dir, 'sites.mcf')
            sites_dict = {
                'epa/010730023': {
                    'name': '',
                    'lat': '33.55',
                    'lon': '-86.81',
                    'county': 'dcid:geoId/01073',
                },
            }
            write_sites_mcf(test_mcf, sites_dict)
            with open(test_mcf, 'r') as f:
                content = f.read()
                self.assertIn('Node: dcid:epa/010730023\n', content)
                self.assertNotIn('name:', content)

    def test_site_name_backslash_escaping(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_mcf = os.path.join(tmp_dir, 'sites.mcf')
            sites_dict = {
                'epa/010730023': {
                    'name': r'Station \ Test "Alpha"',
                    'lat': '33.55',
                    'lon': '-86.81',
                    'county': 'dcid:geoId/01073',
                },
                'epa/010730024': {
                    'name': 'Trailing Backslash\\',
                    'lat': '33.55',
                    'lon': '-86.81',
                    'county': 'dcid:geoId/01073',
                },
            }
            write_sites_mcf(test_mcf, sites_dict)
            with open(test_mcf, 'r') as f:
                content = f.read()
                self.assertIn(r'name: "Station \\ Test \"Alpha\""', content)
                self.assertIn(r'name: "Trailing Backslash\\"', content)

    def test_missing_county_omits_contained_in_place(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_mcf = os.path.join(tmp_dir, 'sites.mcf')
            sites_dict = {
                'epa/010730023': {
                    'name': 'Test Monitor',
                    'lat': '33.55',
                    'lon': '-86.81',
                    'county': '',
                },
            }
            write_sites_mcf(test_mcf, sites_dict)
            with open(test_mcf, 'r') as f:
                content = f.read()
                self.assertIn('Node: dcid:epa/010730023\n', content)
                self.assertNotIn('containedInPlace:', content)

    def test_csv_location_enrichment_from_earlier_record(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            create_csv(test_csv)
            observations = [
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '5555',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '33.55',
                    'Longitude': '-86.81',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Initial Site Name',
                },
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '5555',
                    'Parameter Code': '42401',
                    'POC': '1',
                    'Latitude': '',
                    'Longitude': '',
                    'Pollutant Standard': 'SO2 1-hour 2010',
                    'Date Local': '2021-01-02',
                    'Units of Measure': 'Parts per billion',
                    'Arithmetic Mean': '0.5',
                    '1st Max Value': '1.0',
                    'AQI': '5',
                    'Local Site Name': '',
                },
            ]
            sites_dict = {}
            write_csv(test_csv, iter(observations), sites_dict=sites_dict)
            with open(test_csv, 'r') as f:
                rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), 2)
                # Second row should inherit enriched coordinates and site name from first row
                self.assertEqual(rows[1]['Site_Location'],
                                 '[latLong 33.55 -86.81]')
                self.assertEqual(rows[1]['Site_Name'], 'Initial Site Name')

    def test_atomic_write_does_not_append_during_chunk(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_csv = os.path.join(tmp_dir, 'test_csv.csv')
            prod_sites_mcf = os.path.join(tmp_dir, 'EPA_AirQuality_sites.mcf')
            create_csv(test_csv)
            # Create an existing production sites MCF
            with open(prod_sites_mcf, 'w') as f:
                f.write('EXISTING_PRODUCTION_CONTENT\n')

            observations = [
                {
                    'State Code': '01',
                    'County Code': '073',
                    'Site Num': '1234',
                    'Parameter Code': '44201',
                    'POC': '1',
                    'Latitude': '33.55',
                    'Longitude': '-86.81',
                    'Pollutant Standard': 'Ozone 8-hour 2015',
                    'Date Local': '2021-01-01',
                    'Units of Measure': 'Parts per million',
                    'Arithmetic Mean': '0.03',
                    '1st Max Value': '0.04',
                    'AQI': '30',
                    'Local Site Name': 'Test Monitor',
                },
            ]
            sites_dict = {}
            # Call write_csv as main() does: without passing sites_mcf_file_path
            write_csv(test_csv, iter(observations), sites_dict=sites_dict)
            # Verify sites_dict was populated
            self.assertIn('epa/010731234', sites_dict)
            # Verify production file was NOT touched or appended to
            with open(prod_sites_mcf, 'r') as f:
                self.assertEqual(f.read(), 'EXISTING_PRODUCTION_CONTENT\n')


class TestMainDownloadLoop(unittest.TestCase):

    @staticmethod
    def _build_zip_bytes(filename: str, pollutant_code: str,
                         year: int) -> bytes:
        """Builds an in-memory EPA daily CSV zip for one pollutant and year."""
        buf = io.BytesIO()
        header = [
            'State Code', 'County Code', 'Site Num', 'Parameter Code', 'POC',
            'Latitude', 'Longitude', 'Pollutant Standard', 'Date Local',
            'Units of Measure', 'Arithmetic Mean', '1st Max Value', 'AQI',
            'Local Site Name'
        ]
        row = [
            '11', '001', '0043', pollutant_code, '1', '38.921847', '-77.013178',
            'Test Standard', f'{year}-05-31', 'Parts per billion', '0.6', '1.0',
            '1', 'MCMILLAN NCore-PAMS'
        ]
        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf, lineterminator='\n')
        writer.writerow(header)
        writer.writerow(row)
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f'{filename}.csv', csv_buf.getvalue())
        return buf.getvalue()

    @staticmethod
    def _make_response(status_code: int, content: bytes = b'') -> mock.Mock:
        resp = mock.Mock()
        resp.status_code = status_code
        resp.content = content
        if status_code >= 400:
            err = requests.exceptions.HTTPError(f'HTTP {status_code}',
                                                response=resp)
            resp.raise_for_status.side_effect = err
        else:
            resp.raise_for_status.return_value = None
        return resp

    def test_main_defaults_end_year_to_current_year(self):
        fake_now = mock.Mock()
        fake_now.now.return_value = datetime(2026, 12, 26)
        fake_flags = mock.Mock(data_start_year=2025, data_end_year=0)
        requested_urls = []

        def fake_get(url, timeout=120):
            del timeout
            requested_urls.append(url)
            stem = url.rsplit('/', 1)[-1].removesuffix('.zip')
            _, code, yr = stem.split('_')
            return self._make_response(
                200, self._build_zip_bytes(stem, code, int(yr)))

        mock_session = mock.Mock()
        mock_session.get.side_effect = fake_get

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(air_quality, '_SCRIPT_DIR', tmp_dir), \
                 mock.patch.object(air_quality, '_FLAGS', fake_flags), \
                 mock.patch.object(air_quality, 'datetime', fake_now), \
                 mock.patch.object(air_quality.requests, 'Session',
                                   return_value=mock_session):
                air_quality.main(['air_quality.py'])

            self.assertEqual(len(requested_urls),
                             len(air_quality.POLLUTANTS) * 2)
            self.assertTrue(
                any(u.endswith('daily_42401_2026.zip') for u in requested_urls))
            with open(os.path.join(tmp_dir, 'EPA_AirQuality.csv'), 'r') as f:
                rows = list(csv.DictReader(f))
            dates = {r['Date'] for r in rows}
            self.assertEqual(dates, {'2025-05-31', '2026-05-31'})
            mock_session.close.assert_called_once()

    def test_main_respects_explicit_data_end_year(self):
        fake_now = mock.Mock()
        fake_now.now.return_value = datetime(2026, 12, 26)
        fake_flags = mock.Mock(data_start_year=2025, data_end_year=2025)
        requested_urls = []

        def fake_get(url, timeout=120):
            del timeout
            requested_urls.append(url)
            stem = url.rsplit('/', 1)[-1].removesuffix('.zip')
            _, code, yr = stem.split('_')
            return self._make_response(
                200, self._build_zip_bytes(stem, code, int(yr)))

        mock_session = mock.Mock()
        mock_session.get.side_effect = fake_get

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(air_quality, '_SCRIPT_DIR', tmp_dir), \
                 mock.patch.object(air_quality, '_FLAGS', fake_flags), \
                 mock.patch.object(air_quality, 'datetime', fake_now), \
                 mock.patch.object(air_quality.requests, 'Session',
                                   return_value=mock_session):
                air_quality.main(['air_quality.py'])

            self.assertEqual(len(requested_urls), len(air_quality.POLLUTANTS))
            self.assertFalse(any('_2026.zip' in u for u in requested_urls))

    def test_main_skips_404_for_unreleased_current_year(self):
        fake_now = mock.Mock()
        fake_now.now.return_value = datetime(2027, 2, 1)
        fake_flags = mock.Mock(data_start_year=2026, data_end_year=0)

        def fake_get(url, timeout=120):
            del timeout
            stem = url.rsplit('/', 1)[-1].removesuffix('.zip')
            _, code, yr = stem.split('_')
            if yr == '2027':
                return self._make_response(404)
            return self._make_response(
                200, self._build_zip_bytes(stem, code, int(yr)))

        mock_session = mock.Mock()
        mock_session.get.side_effect = fake_get

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(air_quality, '_SCRIPT_DIR', tmp_dir), \
                 mock.patch.object(air_quality, '_FLAGS', fake_flags), \
                 mock.patch.object(air_quality, 'datetime', fake_now), \
                 mock.patch.object(air_quality.requests, 'Session',
                                   return_value=mock_session):
                air_quality.main(['air_quality.py'])

            with open(os.path.join(tmp_dir, 'EPA_AirQuality.csv'), 'r') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), len(air_quality.POLLUTANTS))
            self.assertEqual({r['Date'] for r in rows}, {'2026-05-31'})
            self.assertFalse(
                os.path.exists(os.path.join(tmp_dir, 'EPA_AirQuality.csv.tmp')))

    def test_main_propagates_non_404_http_error_and_cleans_tmp(self):
        fake_now = mock.Mock()
        fake_now.now.return_value = datetime(2026, 12, 26)
        fake_flags = mock.Mock(data_start_year=2026, data_end_year=2026)

        mock_session = mock.Mock()
        mock_session.get.return_value = self._make_response(500)

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(air_quality, '_SCRIPT_DIR', tmp_dir), \
                 mock.patch.object(air_quality, '_FLAGS', fake_flags), \
                 mock.patch.object(air_quality, 'datetime', fake_now), \
                 mock.patch.object(air_quality.requests, 'Session',
                                   return_value=mock_session):
                with self.assertRaises(requests.exceptions.HTTPError):
                    air_quality.main(['air_quality.py'])

            self.assertFalse(
                os.path.exists(os.path.join(tmp_dir, 'EPA_AirQuality.csv.tmp')))
            self.assertFalse(
                os.path.exists(
                    os.path.join(tmp_dir, 'EPA_AirQuality_sites.mcf.tmp')))
            mock_session.close.assert_called_once()

    def test_main_propagates_404_for_historical_year(self):
        fake_now = mock.Mock()
        fake_now.now.return_value = datetime(2026, 12, 26)
        fake_flags = mock.Mock(data_start_year=2020, data_end_year=2026)

        mock_session = mock.Mock()
        mock_session.get.return_value = self._make_response(404)

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(air_quality, '_SCRIPT_DIR', tmp_dir), \
                 mock.patch.object(air_quality, '_FLAGS', fake_flags), \
                 mock.patch.object(air_quality, 'datetime', fake_now), \
                 mock.patch.object(air_quality.requests, 'Session',
                                   return_value=mock_session):
                with self.assertRaises(requests.exceptions.HTTPError):
                    air_quality.main(['air_quality.py'])

            self.assertFalse(
                os.path.exists(os.path.join(tmp_dir, 'EPA_AirQuality.csv.tmp')))
            self.assertFalse(
                os.path.exists(
                    os.path.join(tmp_dir, 'EPA_AirQuality_sites.mcf.tmp')))
            mock_session.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
