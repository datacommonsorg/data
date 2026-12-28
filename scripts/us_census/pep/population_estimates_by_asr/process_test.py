# Copyright 2022 Google LLC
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
"""
Script to automate the testing for USA Population by Race preprocess script.
"""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd
import requests

# module_dir_ is the path to where this test is running from.
module_dir_ = os.path.dirname(os.path.abspath(__file__))
_SCRIPTS_DIR = os.path.abspath(os.path.join(module_dir_, '../../../'))
if _SCRIPTS_DIR not in sys.path:
    sys.path.append(_SCRIPTS_DIR)

from us_census.pep.population_estimates_by_asr.county_1970_1979 import county1970
from us_census.pep.population_estimates_by_asr.county_1980_1989 import county1980
from us_census.pep.population_estimates_by_asr.county_2020_2029 import county2029
from us_census.pep.population_estimates_by_asr.national_2000_2010 import national2000
from us_census.pep.population_estimates_by_asr.national_2010_2019 import national2010
from us_census.pep.population_estimates_by_asr.national_2020_2029 import national2029
import us_census.pep.population_estimates_by_asr.process as process_module
from us_census.pep.population_estimates_by_asr.process import _BASELINE_YEAR
from us_census.pep.population_estimates_by_asr.process import USCensusPEPByASR
from us_census.pep.population_estimates_by_asr.process import _create_retry_session
from us_census.pep.population_estimates_by_asr.process import _is_html_response
from us_census.pep.population_estimates_by_asr.process import add_future_year_urls
from us_census.pep.population_estimates_by_asr.state_1990_2000 import state1990
from us_census.pep.population_estimates_by_asr.state_2010_2020 import state2010

test_data_folder = os.path.join(module_dir_, "test_data")
op_data_folder = os.path.join(module_dir_, "test_output_data")
input_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "test_temp_files")
raw_data_folder = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "raw_data")


class TestPreprocess(unittest.TestCase):
    """
    TestPreprocess is inherting unittest class
    properties which further requried for unit testing
    """
    cleaned_csv_file_path = os.path.join(op_data_folder, "data.csv")
    mcf_file_path = os.path.join(op_data_folder, "test_census.mcf")
    tmcf_file_path = os.path.join(op_data_folder, "test_census.tmcf")

    @classmethod
    def setUpClass(cls):
        os.makedirs(input_path, exist_ok=True)
        national_url_file = "test_data/test_input_data/national_test.json"
        state_url_file = "test_data/test_input_data/state_test.json"
        county_url_file = "test_data/test_input_data/county_test.json"
        output_folder = "test_temp_files"
        national2029(national_url_file, output_folder)
        national2010(national_url_file, output_folder)
        national2000(national_url_file, output_folder)
        state2010(state_url_file, output_folder)
        state1990(state_url_file, output_folder)
        county1980(county_url_file, output_folder)
        county1970(county_url_file, output_folder)

        ip_data = [
            os.path.join(input_path, 'county_1970_1979.csv'),
            os.path.join(input_path, 'county_1980_1989.csv'),
            os.path.join(input_path, 'state_1980_1989.csv'),
            os.path.join(input_path, 'state_1990_2000.csv'),
            os.path.join(input_path, 'state_2010_2019.csv'),
            os.path.join(input_path, 'national_1990_2000.csv'),
            os.path.join(input_path, 'national_2000_2010.csv'),
            os.path.join(input_path, 'national_2010_2019.csv'),
            os.path.join(input_path, 'national_2020_2029.csv')
        ]

        base = USCensusPEPByASR(ip_data, cls.cleaned_csv_file_path,
                                cls.mcf_file_path, cls.tmcf_file_path)
        base.process()

    @classmethod
    def tearDownClass(cls):
        for folder in (input_path, op_data_folder, raw_data_folder):
            if os.path.exists(folder):
                shutil.rmtree(folder)

    def test_mcf_tmcf_files(self):
        """
        This method is required to test between output generated
        preprocess script and excepted output files like MCF File
        """
        expected_mcf_file_path = os.path.join(
            test_data_folder, "Expected_Population_Estimates_By_ASR.mcf")

        expected_tmcf_file_path = os.path.join(
            test_data_folder, "Expected_Population_Estimates_By_ASR.tmcf")

        with open(expected_mcf_file_path,
                  encoding="UTF-8") as expected_mcf_file:
            expected_mcf_data = expected_mcf_file.read()

        with open(expected_tmcf_file_path,
                  encoding="UTF-8") as expected_tmcf_file:
            expected_tmcf_data = expected_tmcf_file.read()

        with open(self.mcf_file_path, encoding="UTF-8") as mcf_file:
            mcf_data = mcf_file.read()

        with open(self.tmcf_file_path, encoding="UTF-8") as tmcf_file:
            tmcf_data = tmcf_file.read()
        self.assertEqual(expected_mcf_data.strip(), mcf_data.strip())
        self.assertEqual(expected_tmcf_data.strip(), tmcf_data.strip())

    def test_create_csv(self):
        """
        This method is required to test between output generated
        preprocess script and excepted output files like CSV
        """
        expected_csv_file_path = os.path.join(
            test_data_folder, "Expected_Population_Estimates_By_ASR.csv")

        expected_csv_data = ""
        with open(expected_csv_file_path,
                  encoding="utf-8-sig") as expected_csv_file:
            expected_csv_data = expected_csv_file.read()

        with open(self.cleaned_csv_file_path, encoding="utf-8-sig") as csv_file:
            csv_data = csv_file.read()

        self.assertEqual(expected_csv_data.strip(), csv_data.strip())

    def test_create_retry_session(self):
        session = _create_retry_session()
        self.assertIn('DataCommonsImport',
                      session.headers.get('User-Agent', ''))
        self.assertNotIn('Mozilla', session.headers.get('User-Agent', ''))
        adapter = session.get_adapter('https://www2.census.gov')
        self.assertEqual(adapter.max_retries.total, 0)
        self.assertEqual(adapter._pool_maxsize, 1)
        session.close()

    def test_is_html_response_detects_waf_rejection(self):
        waf_body = (
            b'<html><head><title>Request Rejected</title></head>'
            b'<body>The requested URL was rejected. Please consult with your administrator.</body></html>'
        )
        self.assertTrue(_is_html_response('application/octet-stream', waf_body))
        self.assertTrue(_is_html_response('text/html; charset=utf-8', b''))
        self.assertFalse(_is_html_response('text/csv',
                                           b'SUMLEV,STATE,COUNTY\n'))

    @mock.patch.object(process_module, '_head_with_html_retry')
    def test_add_future_year_urls_fallback_to_baseline(self, mock_head):
        orig_files = list(process_module._FILES_TO_DOWNLOAD
                         ) if process_module._FILES_TO_DOWNLOAD else []
        self.addCleanup(setattr, process_module, '_FILES_TO_DOWNLOAD',
                        orig_files)
        mock_head.side_effect = requests.exceptions.ConnectionError(
            'Connection reset')
        add_future_year_urls()
        downloaded_urls = [
            item['download_path'] for item in process_module._FILES_TO_DOWNLOAD
        ]
        self.assertEqual(len(downloaded_urls), 3)
        self.assertTrue(
            all(f'2020-{_BASELINE_YEAR}' in url for url in downloaded_urls))

    def test_measurement_method_preserves_partial_aggregate_with_historic_before(
            self):
        """Regression test: country/USA 85+ Race rows keep PartialAggregate when pre-2010 is skipped."""
        import pandas as pd
        df = pd.DataFrame({
            'Year': [2010, 2015, 2010],
            'geo_ID': ['country/USA', 'country/USA', 'geoId/06'],
            'SVs': [
                'Count_Person_85OrMoreYears_WhiteAlone',
                'Count_Person_85OrMoreYears_AsianAlone',
                'Count_Person_85OrMoreYears_WhiteAlone',
            ],
            'Measurement_Method': [
                'CensusPEPSurvey',
                'CensusPEPSurvey',
                'CensusPEPSurvey',
            ],
            'observation': [100, 200, 300],
        })
        result = process_module._measurement_method(df.copy(),
                                                    historic_before=2010)
        self.assertEqual(
            result.loc[0, 'Measurement_Method'],
            'dcAggregate/CensusPEPSurvey_PartialAggregate_Race2000Onwards')
        self.assertEqual(
            result.loc[1, 'Measurement_Method'],
            'dcAggregate/CensusPEPSurvey_PartialAggregate_Race2000Onwards')
        self.assertEqual(result.loc[2, 'Measurement_Method'],
                         'CensusPEPSurvey_Race2000Onwards')

    def test_county_2020_2029_all_summed_races_have_dc_aggregate(self):
        """Verifies all 6 Male+Female summed race totals emit dcAggregate/CensusPEPSurvey."""
        cols = [
            'SUMLEV',
            'STATE',
            'COUNTY',
            'STNAME',
            'CTYNAME',
            'YEAR',
            'AGEGRP',
            'TOT_POP',
            'TOT_MALE',
            'TOT_FEMALE',
            'WA_MALE',
            'WA_FEMALE',
            'BA_MALE',
            'BA_FEMALE',
            'IA_MALE',
            'IA_FEMALE',
            'AA_MALE',
            'AA_FEMALE',
            'NA_MALE',
            'NA_FEMALE',
            'TOM_MALE',
            'TOM_FEMALE',
            'WAC_MALE',
            'WAC_FEMALE',
            'BAC_MALE',
            'BAC_FEMALE',
            'IAC_MALE',
            'IAC_FEMALE',
            'AAC_MALE',
            'AAC_FEMALE',
            'NAC_MALE',
            'NAC_FEMALE',
            'NH_MALE',
            'NH_FEMALE',
            'NHWA_MALE',
            'NHWA_FEMALE',
            'NHBA_MALE',
            'NHBA_FEMALE',
            'NHIA_MALE',
            'NHIA_FEMALE',
            'NHAA_MALE',
            'NHAA_FEMALE',
            'NHNA_MALE',
            'NHNA_FEMALE',
            'NHTOM_MALE',
            'NHTOM_FEMALE',
            'NHWAC_MALE',
            'NHWAC_FEMALE',
            'NHBAC_MALE',
            'NHBAC_FEMALE',
            'NHIAC_MALE',
            'NHIAC_FEMALE',
            'NHAAC_MALE',
            'NHAAC_FEMALE',
            'NHNAC_MALE',
            'NHNAC_FEMALE',
            'H_MALE',
            'H_FEMALE',
            'HWA_MALE',
            'HWA_FEMALE',
            'HBA_MALE',
            'HBA_FEMALE',
            'HIA_MALE',
            'HIA_FEMALE',
            'HAA_MALE',
            'HAA_FEMALE',
            'HNA_MALE',
            'HNA_FEMALE',
            'HTOM_MALE',
            'HTOM_FEMALE',
            'HWAC_MALE',
            'HWAC_FEMALE',
            'HBAC_MALE',
            'HBAC_FEMALE',
            'HIAC_MALE',
            'HIAC_FEMALE',
            'HAAC_MALE',
            'HAAC_FEMALE',
            'HNAC_MALE',
            'HNAC_FEMALE',
        ]
        row = {c: 10 for c in cols}
        row.update({
            'SUMLEV': 50,
            'STATE': 1,
            'COUNTY': 1,
            'STNAME': 'Alabama',
            'CTYNAME': 'Autauga',
            'YEAR': 3,
            'AGEGRP': 1,
        })
        with tempfile.TemporaryDirectory() as tmp_dir:
            csv_path = os.path.join(tmp_dir, 'cc_test.csv')
            pd.DataFrame([row]).to_csv(csv_path, index=False)
            county2029(csv_path, tmp_dir)
            out = pd.read_csv(os.path.join(tmp_dir, 'county_2020_2029.csv'))

        for race in [
                'WhiteAlone',
                'BlackOrAfricanAmericanAlone',
                'AmericanIndianAndAlaskaNativeAlone',
                'AsianAlone',
                'NativeHawaiianAndOtherPacificIslanderAlone',
                'TwoOrMoreRaces',
        ]:
            summed = out[out['SVs'].str.endswith('_' + race) &
                         ~out['SVs'].str.contains('Male|Female')]
            self.assertFalse(summed.empty, f'Missing summed SV for {race}')
            self.assertEqual(summed['Measurement_Method'].unique().tolist(),
                             ['dcAggregate/CensusPEPSurvey'])

        raw_sub = out[out['SVs'].str.contains(
            'Male_BlackOrAfricanAmericanAlone')]
        self.assertEqual(raw_sub['Measurement_Method'].unique().tolist(),
                         ['CensusPEPSurvey'])


if __name__ == '__main__':
    unittest.main()
