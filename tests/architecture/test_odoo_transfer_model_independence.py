"""Keep standard-model knowledge in policies, not the generic transfer engine."""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src" / "impodo"
TRANSFER_MODULES = (
    "application/destination_matching_service.py",
    "application/transfer_execution_service.py",
    "application/transfer_order_service.py",
    "application/transfer_preflight_service.py",
    "application/transfer_review_service.py",
    "domain/workspace/destination_matching.py",
    "domain/workspace/hierarchical_transfer_identity.py",
    "domain/workspace/odoo_relationship_compilation.py",
    "domain/workspace/transfer_order.py",
    "domain/workspace/transfer_review.py",
    "web/routers/destination_matching.py",
)
# Include arbitrary module namespaces, not just known Odoo standard models.
# These two literal filenames are presentation resources, not model dispatch.
MODEL_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)+")
PRESENTATION_RESOURCES = frozenset({
    "workspace_destination_matching.html", "workspace_transfer_row_review.html",
})


class OdooTransferModelIndependenceTests(unittest.TestCase):
    def test_shared_transfer_modules_do_not_dispatch_on_business_model_literals(self) -> None:
        violations = []
        for relative in TRANSFER_MODULES:
            tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and MODEL_IDENTIFIER.fullmatch(node.value)
                    and node.value not in PRESENTATION_RESOURCES
                ):
                    violations.append(f"{relative}:{node.lineno}: {node.value}")
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
