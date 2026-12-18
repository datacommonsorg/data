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
"""Node-level validation for Import Validation (prototype). See README.md."""

import os

from .config import ConfigError
from .config import RuleConfig
from .config import Severity
from .config import load_rules
from .config import parse_rules
from .engine import NodeEngine
from .model import Node
from .model import SourceLocation
from .model import Value
from .model import ValueKind
from .results import BatchResult
from .results import RuleResult
from .results import Sample
from .results import Status
from .results import ValidationReport
from .results import merge_results
from .rules import ReferenceResolver

# Default rules for Data Commons nodes, in the JSON rule language.
DEFAULT_RULES_PATH = os.path.join(os.path.dirname(__file__),
                                  "default_rules.json")

__all__ = [
    "BatchResult",
    "ConfigError",
    "DEFAULT_RULES_PATH",
    "Node",
    "NodeEngine",
    "ReferenceResolver",
    "RuleConfig",
    "RuleResult",
    "Sample",
    "Severity",
    "SourceLocation",
    "Status",
    "ValidationReport",
    "Value",
    "ValueKind",
    "load_rules",
    "merge_results",
    "parse_rules",
]
