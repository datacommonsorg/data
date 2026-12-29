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
"""Unit tests for extract_import_urls.py."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

_MODULE_PATH = Path(__file__).with_name('extract_import_urls.py')
_SPEC = importlib.util.spec_from_file_location('extract_import_urls',
                                               _MODULE_PATH)
extract_import_urls = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(extract_import_urls)


class ExtractImportUrlsTest(unittest.TestCase):

    def test_extracts_flags_urls_gcs_and_metadata_end_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            imp_dir = root / 'statvar_imports' / 'sample'
            imp_dir.mkdir(parents=True)
            (imp_dir / 'manifest.json').write_text(
                json.dumps({
                    'import_specifications': [{
                        'import_name': 'SampleImport',
                        'cron_schedule': '0 4 * * 1',
                        'provenance_url': 'https://example.org/data',
                        'config_override': {
                            'skip_prod_ingestion': True
                        },
                        'scripts': ['download.py'],
                    }]
                }),
                encoding='utf-8',
            )
            (imp_dir / 'download.py').write_text(
                'URL = "https://data.agency.gov/2023/report_2023.xlsx"\n'
                'CFG = "gs://unresolved_mcf/sample/config.json"\n',
                encoding='utf-8',
            )
            (imp_dir / 'download_test.py').write_text(
                'MOCK_URL = "https://mock.agency.gov/2019/fake.csv"\n',
                encoding='utf-8',
            )
            (imp_dir / 'sample_metadata.csv').write_text(
                'parameter,value\nend_date,2024\n',
                encoding='utf-8',
            )
            (imp_dir / 'provenance.mcf').write_text(
                'Node: dcid:dc/base/SampleImport\n'
                'typeOf: dcid:Provenance\n'
                'url: "https://data.agency.gov/portal"\n'
                'sourceDataUrl: "https://data.agency.gov/2023/report_2023.xlsx"\n'
                'descriptionUrl: "https://data.agency.gov/metadata"\n'
                'license: "https://data.agency.gov/license"\n'
                'licenseType: dcid:PublicDomain\n'
                'sourceReleaseFrequency: "P1Y"\n'
                'nextSourceReleaseDate: "2027-03-01"\n'
                'lastDataRefreshDate: "2025-04-01"\n',
                encoding='utf-8',
            )

            records = extract_import_urls.extract_imports(
                root, import_name='SampleImport')
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual(rec['import_name'], 'SampleImport')
            self.assertEqual(rec['code_http_urls_total'],
                             len(rec['code_http_urls']))
            self.assertTrue(rec['skip_prod_ingestion'])
            self.assertFalse(rec['disable_import_workflow'])
            self.assertIn('https://data.agency.gov/2023/report_2023.xlsx',
                          rec['hardcoded_year_urls'])
            self.assertNotIn('https://mock.agency.gov/2019/fake.csv',
                             rec['code_http_urls'])
            self.assertIn('gs://unresolved_mcf/sample/config.json',
                          rec['code_gcs_urls'])
            self.assertEqual(rec['metadata_end_dates'], ['2024'])
            self.assertEqual(
                rec['provenance_mcf_fields'], {
                    'descriptionUrl':
                        'https://data.agency.gov/metadata',
                    'lastDataRefreshDate':
                        '2025-04-01',
                    'license':
                        'https://data.agency.gov/license',
                    'licenseType':
                        'dcid:PublicDomain',
                    'nextSourceReleaseDate':
                        '2027-03-01',
                    'sourceDataUrl':
                        'https://data.agency.gov/2023/report_2023.xlsx',
                    'sourceReleaseFrequency':
                        'P1Y',
                    'url':
                        'https://data.agency.gov/portal',
                })

    def test_splits_several_values_on_one_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'provenance.mcf').write_text(
                'sourceDataUrl: "https://a.gov/1.csv","https://a.gov/2.csv"\n'
                'licenseType: dcid:PublicDomain\n',
                encoding='utf-8',
            )
            self.assertEqual(
                extract_import_urls.parse_provenance_mcf(Path(tmp), 'X'), {
                    'licenseType':
                        'dcid:PublicDomain',
                    'sourceDataUrl':
                        ['https://a.gov/1.csv', 'https://a.gov/2.csv'],
                })

    def test_reads_each_imports_own_provenance_in_shared_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            imp_dir = root / 'scripts' / 'shared'
            imp_dir.mkdir(parents=True)
            (imp_dir / 'manifest.json').write_text(
                json.dumps({
                    'import_specifications': [{
                        'import_name': 'ImportA'
                    }, {
                        'import_name': 'ImportB'
                    }, {
                        'import_name': 'ImportC'
                    }]
                }),
                encoding='utf-8',
            )
            for prefix in ('ImportA_', 'ImportB_', ''):
                (imp_dir / f'{prefix}provenance.mcf').write_text(
                    f'sourceDataUrl: "https://data.agency.gov/{prefix}file"\n',
                    encoding='utf-8',
                )

            records = extract_import_urls.extract_imports(root)
            urls = {
                r['import_name']: r['provenance_mcf_fields']['sourceDataUrl']
                for r in records
            }
            self.assertEqual(
                urls, {
                    'ImportA': 'https://data.agency.gov/ImportA_file',
                    'ImportB': 'https://data.agency.gov/ImportB_file',
                    'ImportC': 'https://data.agency.gov/file',
                })


if __name__ == '__main__':
    unittest.main()
