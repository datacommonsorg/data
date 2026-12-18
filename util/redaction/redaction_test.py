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
"""Public API, dual-import, and shadowed-util smoke tests for util.redaction."""

import importlib
import os
import subprocess
import sys
import tempfile
import unittest

_UTIL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_ROOT = os.path.dirname(_UTIL_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from util import redaction
from util.redaction import cli
from util.redaction import containers
from util.redaction import keys
from util.redaction import logging_filter
from util.redaction import registry
from util.redaction import text


class RedactionPackageTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        redaction.clear_registered_secrets()

    def tearDown(self):
        redaction.clear_registered_secrets()
        super().tearDown()

    def test_exports_full_public_api(self):
        self.assertEqual(redaction.REDACTED, keys.REDACTED)
        self.assertIs(redaction.SecretRedactingFilter,
                      logging_filter.SecretRedactingFilter)
        self.assertIs(redaction.clear_registered_secrets,
                      registry.clear_registered_secrets)
        self.assertIs(redaction.is_sensitive_key, keys.is_sensitive_key)
        self.assertIs(redaction.redact_cli_args, cli.redact_cli_args)
        self.assertIs(redaction.redact_config_string, cli.redact_config_string)
        self.assertIs(redaction.redact_dict, containers.redact_dict)
        self.assertIs(redaction.redact_headers, containers.redact_headers)
        self.assertIs(redaction.redact_http_params,
                      containers.redact_http_params)
        self.assertIs(redaction.redact_text, text.redact_text)
        self.assertIs(redaction.redact_url, text.redact_url)
        self.assertIs(redaction.register_secrets, registry.register_secrets)
        self.assertIs(redaction.register_secrets_from_cli_args,
                      cli.register_secrets_from_cli_args)
        self.assertIs(redaction.register_secrets_from_mapping,
                      containers.register_secrets_from_mapping)

        redaction.register_secrets('package-smoke-secret-1')
        self.assertEqual(
            redaction.redact_text('val=package-smoke-secret-1'),
            'val=[REDACTED]',
        )
        self.assertEqual(
            redaction.redact_dict({'dc_api_key': 'secret'}),
            {'dc_api_key': redaction.REDACTED},
        )
        self.assertEqual(
            redaction.redact_url('https://api.example.com?key=secret'),
            'https://api.example.com?key=[REDACTED]',
        )

    def test_dual_import_shares_canonical_module_and_registry(self):
        bare_module = importlib.import_module('redaction')

        self.assertIs(bare_module, redaction)
        self.assertIs(bare_module.SecretRedactingFilter,
                      redaction.SecretRedactingFilter)
        self.assertIs(sys.modules['redaction'], sys.modules['util.redaction'])
        self.assertIs(sys.modules['redaction.registry'],
                      sys.modules['util.redaction.registry'])

        bare_module.register_secrets('dual-import-secret-99')
        self.assertEqual(
            redaction.redact_text('tok=dual-import-secret-99'),
            'tok=[REDACTED]',
        )

    def test_standalone_import_works_when_cwd_shadows_util_package(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            shadow_util = os.path.join(tmp_dir, 'util')
            os.makedirs(shadow_util)
            with open(os.path.join(shadow_util, '__init__.py'), 'w') as f:
                f.write(
                    "raise RuntimeError('shadowed util must not be imported')\n"
                )

            env = dict(os.environ)
            env['PYTHONPATH'] = _UTIL_DIR
            proc = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    '-S',
                    '-c',
                    ("import sys, redaction; "
                     "assert 'util' not in sys.modules; "
                     "assert 'util.redaction' not in sys.modules; "
                     "assert redaction.redact_url("
                     "'https://api.example.com?key=abc') == "
                     "'https://api.example.com?key=[REDACTED]'"),
                ],
                cwd=tmp_dir,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_delayed_repo_root_import_shares_canonical_module_and_registry(
            self):
        env = dict(os.environ)
        env['PYTHONPATH'] = _UTIL_DIR
        script = (
            "import sys, redaction; "
            "assert 'util.redaction' not in sys.modules; "
            "redaction.register_secrets('delayed-root-val-42'); "
            f"sys.path.append({_REPO_ROOT!r}); "
            "import util.redaction; "
            "from util import redaction as pkg_redaction; "
            "assert util.redaction is redaction; "
            "assert pkg_redaction is redaction; "
            "assert sys.modules['util.redaction.registry'] is "
            "sys.modules['redaction.registry']; "
            "assert util.redaction.redact_text('v=delayed-root-val-42') == "
            "'v=[REDACTED]'")
        proc = subprocess.run(
            [sys.executable, '-B', '-S', '-c', script],
            cwd=_UTIL_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(proc.returncode, 0, msg=proc.stderr)


if __name__ == '__main__':
    unittest.main()
