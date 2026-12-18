# Copyright 2026 Google LLC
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

import contextlib
import io
import json
import os
import tempfile
import textwrap
import unittest

from tools.lint import provenance_mcf_lint

_VALID_MCF = textwrap.dedent("""\
    Node: dcid:dc/base/ExampleImport
    typeOf: dcid:Provenance
    source: dcid:dc/s/ExampleOrg
    isPartOf: dcid:dc/d/ExampleOrg_ExampleDataset
    provenanceCategory: dcid:StatisticsProvenance
    url: "https://example.org/dataset"
    sourceDataUrl: "https://example.org/data.csv"
    cachedSourceDataUrl: "https://console.cloud.google.com/storage/browser/datacommons_public/unresolved_mcf/example/latest/input_files"
    license: "https://example.org/license"
    licenseType: dcid:PublicDomain
    processingMethod: dcid:StatVarProcessor
    dataTransformationLogic: "https://github.com/datacommonsorg/data/tree/master/statvar_imports/example"
    entityResolutionType: dcid:IdBasedKgResolution
    automaticRefreshType: dcid:GCPCloudRunAutomaticRefresh
    automaticRefreshSchedule: "0 5 * * 1"
    sourceReleaseFrequency: "P1Y"
    earliestObservationDate: "2010-01-01"
""")


def _lint(source, **kwargs):
    return provenance_mcf_lint.lint_mcf_source(
        textwrap.dedent(source).lstrip('\n'), **kwargs)


class LintMcfSourceTest(unittest.TestCase):

    def test_valid_mcf_passes(self):
        self.assertEqual(_lint(_VALID_MCF, filename='provenance.mcf'), [])

    def test_valid_named_provenance_mcf_passes(self):
        violations = _lint(
            _VALID_MCF,
            filename='ExampleImport_provenance.mcf',
            expected_import_names=['ExampleImport'],
            has_sibling_manifest=True,
            is_referenced_by_manifest=True,
        )
        self.assertEqual(violations, [])

    def test_filename_mismatch_fails(self):
        violations = _lint(_VALID_MCF, filename='Wrong_provenance.mcf')
        self.assertEqual(len(violations), 1)
        self.assertIn('Filename `Wrong_provenance.mcf`', violations[0].message)

    def test_invalid_node_dcid_fails(self):
        bad = _VALID_MCF.replace('dcid:dc/base/ExampleImport', 'dcid:Example')
        violations = _lint(bad, filename='provenance.mcf')
        self.assertTrue(
            any('dcid:dc/base/<ImportName>' in v.message for v in violations))

    def test_wrong_typeof_fails(self):
        bad = _VALID_MCF.replace('typeOf: dcid:Provenance',
                                 'typeOf: dcid:Dataset')
        violations = _lint(bad, filename='provenance.mcf')
        self.assertTrue(any('typeOf' in v.message for v in violations))

    def test_quoted_enum_and_unknown_enum_fail(self):
        quoted = _VALID_MCF.replace('dcid:PublicDomain', '"dcid:PublicDomain"')
        self.assertTrue(
            any('unquoted `dcid:`' in v.message
                for v in _lint(quoted, filename='provenance.mcf')))
        unknown = _VALID_MCF.replace('dcid:PublicDomain', 'dcid:MadeUpLicense')
        self.assertTrue(
            any('Unknown `licenseType`' in v.message
                for v in _lint(unknown, filename='provenance.mcf')))

    def test_bad_source_and_dataset_prefix_fail(self):
        bad = _VALID_MCF.replace('dcid:dc/s/ExampleOrg',
                                 'dcid:dc/d/WrongPrefix')
        self.assertTrue(
            any('`source` must match' in v.message
                for v in _lint(bad, filename='provenance.mcf')))
        bad2 = _VALID_MCF.replace('dcid:dc/d/ExampleOrg_ExampleDataset',
                                  'dcid:dc/s/WrongPrefix')
        self.assertTrue(
            any('`isPartOf` must match' in v.message
                for v in _lint(bad2, filename='provenance.mcf')))

    def test_missing_source_fails_with_category(self):
        bad = '\n'.join(line for line in _VALID_MCF.splitlines()
                        if not line.startswith('source:'))
        violations = _lint(bad, filename='provenance.mcf')
        self.assertEqual([v.category for v in violations], ['missing_source'])

    def test_http_and_internal_paths_fail(self):
        http_url = _VALID_MCF.replace('https://example.org/dataset',
                                      'http://example.org/dataset')
        self.assertTrue(
            any('must start with `https://`' in v.message
                for v in _lint(http_url, filename='provenance.mcf')))
        cns_url = _VALID_MCF.replace('https://example.org/data.csv',
                                     '/cns/jv-d/home/datcom/data.csv')
        self.assertTrue(
            any('internal path' in v.message
                for v in _lint(cns_url, filename='provenance.mcf')))
        priv = _VALID_MCF.replace(
            'datacommons_public/unresolved_mcf',
            'datcom-prod-imports/statvar_imports',
        )
        self.assertEqual(
            [v.category for v in _lint(priv, filename='provenance.mcf')],
            ['private_cache'])
        blob = _VALID_MCF.replace(
            '/tree/master/statvar_imports/example',
            '/blob/master/statvar_imports/example/README.md')
        self.assertEqual(
            [v.category for v in _lint(blob, filename='provenance.mcf')],
            ['blob_logic'])

    def test_forbidden_props_fail(self):
        with_date = _VALID_MCF + 'lastDataRefreshDate: "2026-01-01"\n'
        self.assertTrue(
            any('lastDataRefreshDate' in v.message
                for v in _lint(with_date, filename='provenance.mcf')))
        with_group = _VALID_MCF + 'dataBuildGroup: "auto1w"\n'
        violations = _lint(with_group, filename='provenance.mcf')
        self.assertEqual([v.category for v in violations], ['data_build_group'])

    def test_bad_frequency_date_and_cron_fail(self):
        bad_freq = _VALID_MCF.replace('"P1Y"', '"Never"')
        self.assertTrue(
            any('sourceReleaseFrequency' in v.message
                for v in _lint(bad_freq, filename='provenance.mcf')))
        bad_date = _VALID_MCF.replace('"2010-01-01"', '"2010/01/01"')
        self.assertTrue(
            any('earliestObservationDate' in v.message
                for v in _lint(bad_date, filename='provenance.mcf')))
        bad_cron = _VALID_MCF.replace('"0 5 * * 1"', '"0 5 *"')
        self.assertTrue(
            any('automaticRefreshSchedule' in v.message
                for v in _lint(bad_cron, filename='provenance.mcf')))


class RunIntegrationTest(unittest.TestCase):

    def _run(self, root, **kwargs):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = provenance_mcf_lint.run([root], repo_root=root, **kwargs)
        return code, buf.getvalue()

    def test_manifest_and_mcf_parity_passes_string_and_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            imp_dir = os.path.join(tmp, 'statvar_imports', 'example')
            os.makedirs(imp_dir)
            with open(os.path.join(imp_dir, 'provenance.mcf'), 'w') as f:
                f.write(_VALID_MCF)
            manifest = {
                'import_specifications': [{
                    'import_name':
                        'ExampleImport',
                    'import_inputs': [{
                        'template_mcf': 'out.tmcf',
                        'cleaned_csv': 'out.csv',
                        'node_mcf': ['output/*.mcf', 'provenance.mcf'],
                    }],
                }]
            }
            with open(os.path.join(imp_dir, 'manifest.json'), 'w') as f:
                json.dump(manifest, f)
            code, out = self._run(
                tmp,
                excluded_missing_source=frozenset(),
                excluded_private_cache=frozenset(),
                excluded_blob_logic=frozenset(),
                excluded_databuildgroup=frozenset(),
            )
            self.assertEqual(code, 0, out)

    def test_missing_node_mcf_and_mismatch_and_unreferenced_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            imp_dir = os.path.join(tmp, 'statvar_imports', 'bad')
            os.makedirs(imp_dir)
            with open(os.path.join(imp_dir, 'Other_provenance.mcf'), 'w') as f:
                f.write(_VALID_MCF.replace('ExampleImport', 'Other'))
            manifest = {
                'import_specifications': [{
                    'import_name': 'WrongName',
                    'import_inputs': [{
                        'node_mcf': 'Missing_provenance.mcf',
                    }],
                }]
            }
            with open(os.path.join(imp_dir, 'manifest.json'), 'w') as f:
                json.dump(manifest, f)
            code, out = self._run(
                tmp,
                excluded_missing_source=frozenset(),
                excluded_private_cache=frozenset(),
                excluded_blob_logic=frozenset(),
                excluded_databuildgroup=frozenset(),
            )
            self.assertEqual(code, 1)
            self.assertIn('does not exist', out)
            self.assertIn('not referenced', out)

    def test_stale_ratchet_entry_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            imp_dir = os.path.join(tmp, 'statvar_imports', 'clean')
            os.makedirs(imp_dir)
            with open(os.path.join(imp_dir, 'provenance.mcf'), 'w') as f:
                f.write(_VALID_MCF)
            code, out = self._run(
                tmp,
                excluded_missing_source=frozenset({
                    'statvar_imports/clean/provenance.mcf',
                    'statvar_imports/deleted/provenance.mcf',
                }),
                excluded_private_cache=frozenset(),
                excluded_blob_logic=frozenset(),
                excluded_databuildgroup=frozenset(),
            )
            self.assertEqual(code, 1)
            self.assertIn('no longer has this violation', out)
            self.assertIn("file wasn't found", out)


if __name__ == '__main__':
    unittest.main()
