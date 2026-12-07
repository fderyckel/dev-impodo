"""Keep business-model exceptions out of the shared multi-company capture engine."""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src" / "impodo"
SHARED_MODULES = (
    "domain/odoo/company_scoped_capture.py",
    "adapters/odoo/company_scoped_capture.py",
    "application/data_version/company_scoped_capture.py",
    "application/data_version/company_capture_publication.py",
    "domain/odoo/company_capture_manifest.py",
    "adapters/protected_odoo_company_capture.py",
)
MODEL_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)+")


class CompanyCaptureModelIndependenceTests(unittest.TestCase):
    def test_capture_core_has_no_business_model_dispatch_or_account_fields(self):
        violations = []
        for relative in SHARED_MODULES:
            tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Constant) or not isinstance(
                    node.value, str
                ):
                    continue
                value = node.value
                # res.company is the company-scope infrastructure itself.
                if (
                    MODEL_IDENTIFIER.fullmatch(value) and value != "res.company"
                ) or value in {
                    "account_type",
                    "code_store",
                    "code_mapping_ids",
                }:
                    violations.append(f"{relative}:{node.lineno}: {value}")
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
