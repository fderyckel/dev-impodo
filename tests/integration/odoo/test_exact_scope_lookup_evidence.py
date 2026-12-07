"""Require explicit blank relationship evidence during exact Odoo lookups."""

import json
import unittest
from itertools import product

from impodo.adapters.odoo.connectors import Json2Config
from impodo.adapters.odoo.readback import Json2ReadbackReader
from impodo.adapters.odoo.writer import Json2WriteExecutor
from impodo.domain.execution.odoo_readback import OdooReadbackError, ReadbackLookup
from impodo.domain.execution.odoo_scope import OdooApiScope, OdooModelScope
from impodo.domain.execution.odoo_write import OdooWriteRejected


class ExactScopeLookupEvidenceTests(unittest.TestCase):
    def test_blank_scope_is_explicit_and_complete_on_both_native_transports(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            for model in ("product.category", "res.partner"):
                with self.subTest(major=major, mode=mode, model=model):
                    self._check_scope(major, mode, model)

    def _check_scope(self, major, mode, model):
        scope_fields = ("parent_id",) if major == 19 and model == "product.category" else (
            "parent_id", "company_id",
        )
        domain = (("name", "=", "Root"), *(
            (field, "=", None) for field in scope_fields
        ))
        requested_fields = tuple(sorted(("name", *scope_fields)))
        scope = OdooApiScope("sha256:" + "1" * 64, (
            OdooModelScope(model, lookup_fields=requested_fields),
        ))
        config = Json2Config(
            base_url="http://127.0.0.1:8069" if mode == "LOCAL" else "https://odoo.example.test",
            database="fictional",
            api_key="fixture",
            connection_mode=mode,
            retries=0,
        )
        complete = {"id": 41, "name": "Root", **dict.fromkeys(scope_fields, False)}
        response = [complete]

        def transport(url, _headers, body, _timeout, method):
            self.assertTrue(url.endswith(f"/{model}/search_read"))
            self.assertEqual(method, "POST")
            payload = json.loads(body)
            self.assertEqual(payload["fields"], ["id", *requested_fields])
            self.assertEqual(payload["context"]["active_test"], False)
            return 200, response

        writer = Json2WriteExecutor(config, scope, transport=transport)
        reader = Json2ReadbackReader(config, scope, transport=transport)
        lookup = (ReadbackLookup(domain),)
        self.assertEqual(writer.find_ids_many(model, (domain,)), ((41,),))
        self.assertEqual(reader.find_records_many(model, lookup)[0][0].odoo_id, 41)

        missing = dict(complete)
        del missing[scope_fields[-1]]
        for invalid in ([missing], [complete, complete]):
            response = invalid
            with self.assertRaises(OdooWriteRejected):
                writer.find_ids_many(model, (domain,))
            with self.assertRaises(OdooReadbackError):
                reader.find_records_many(model, lookup)

        response = [complete, dict(complete, id=42)]
        self.assertEqual(writer.find_ids_many(model, (domain,)), ((41, 42),))
        self.assertEqual(
            tuple(record.odoo_id for record in reader.find_records_many(model, lookup)[0]),
            (41, 42),
        )
