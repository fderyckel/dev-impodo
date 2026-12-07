"""Verify typed browser filters through protected selections and JSON-2 domains."""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import product

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.odoo.connectors import Json2Config
from impodo.adapters.odoo_source_capture import Json2OdooSourceCapture
from impodo.domain.odoo_capture import (
    OdooCaptureFilterClause,
    OdooCaptureFilterOperator,
)
from impodo.domain.odoo_source_capture import plan_odoo_source_capture
from impodo.domain.shared.models import ProtectedOdooReadContext
from impodo.domain.workspace.workbench import OdooConnectionMode
from tests.support.browser_scenarios import ProjectSetupBrowserTestCase
from tests.support.database_probe import count_duckdb_statements
from tests.support.identity import resolve_local_actor


class OdooCaptureFilterChoicesTests(ProjectSetupBrowserTestCase):
    def _capture_scope(self, major, mode):
        state, schema = self._registered_odoo_schema_workspace(
            odoo_major=major, connection_mode=mode
        )
        context = self.app.state.context
        actor = resolve_local_actor(context)
        base_model = schema.models[0]
        name = next(field for field in base_model.fields if field.name == "name")
        # Exercise the same browser authoring, metadata and protected-store
        # path for a different model on both Odoo majors.
        if mode is OdooConnectionMode.LOCAL:
            base_model = replace(
                base_model,
                name="x.unrelated.custom.record",
                label="Custom record",
                fields=tuple(
                    field
                    for field in base_model.fields
                    if field.name in {"name", "write_date"}
                ),
            )
        model = replace(
            base_model,
            fields=(
                *base_model.fields,
                replace(name, name="x_due_date", type="date"),
                replace(name, name="x_at_time", type="datetime"),
                replace(name, name="x_number", type="integer"),
                replace(name, name="x_flag", type="boolean"),
                replace(
                    name,
                    name="x_stage",
                    type="selection",
                    selection=(("draft", "Draft"), ("ready", "Ready")),
                ),
                replace(name, name="x_decimal", type="float"),
            ),
        )
        schema = replace(schema, models=(model,))
        if mode is OdooConnectionMode.LOCAL:
            catalog = context.queries.get_odoo_model_catalog(state.workspace_id)
            assert catalog is not None
            context.schema_workspace.schemas.save_odoo_model_catalog(
                state.workspace_id,
                replace(
                    catalog,
                    models=(
                        replace(catalog.models[0], name=model.name, label=model.label),
                    ),
                ),
                actor=actor,
            )
            current_catalog = context.queries.get_odoo_model_catalog(state.workspace_id)
            assert current_catalog is not None
            state = context.workspace_states.update_schema_scope(
                state.workspace_id,
                actor=actor,
                expected_revision=state.revision,
                permitted_models=(model.name,),
                schema_catalog=schema,
                expected_model_catalog_content_hash=current_catalog.content_hash,
            )
        else:
            context.schema_workspace.schemas.save_odoo_schema_catalog(
                state.workspace_id, schema, actor=actor
            )
        owner = context.migration_workspaces.get(state.workspace_id, actor=actor)
        form = {
            "csrf_token": self.csrf,
            "dataset_name": "odoo_contacts",
            "model": model.name,
            "field_names": "name",
            "page_size": "100",
        }
        return state, schema, owner.project_id, form

    def _assert_saved_filter(self, state, schema, project_id, expected):
        context = self.app.state.context
        (selection,) = context.queries.get_current_odoo_capture_selections(
            state.workspace_id
        )
        self.assertEqual(selection.filter_clauses, ())
        self.assertIsNotNone(selection.protected_filter_artifact_hash)
        clauses = context.sources.capture_filters.read(project_id, selection)
        self.assertEqual(
            clauses, expected if isinstance(expected, tuple) else (expected,)
        )
        request = plan_odoo_source_capture(
            selection, schema, protected_filter_clauses=clauses
        )
        return selection, request

    def _assert_json2_domain(self, state, request, expected_domain):
        calls = []

        def transport(url, headers, body, timeout, method, maximum_bytes):
            calls.append((url, json.loads(body)))
            return 200, b"1"

        adapter = Json2OdooSourceCapture(
            Json2Config(
                base_url=state.odoo_base_url,
                database=state.odoo_database,
                api_key="fixture-only",
                connection_mode=state.odoo_connection_mode.value,
                retries=0,
            ),
            transport=transport,
        )
        self.assertEqual(
            adapter.count_matching(
                request,
                ProtectedOdooReadContext(
                    primary_company_id=1, allowed_company_ids=(1,)
                ),
                limit=10,
            ),
            1,
        )
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][0].endswith(f"/{request.model}/search_count"))
        self.assertEqual(calls[0][1]["domain"], expected_domain)
        self.assertEqual(calls[0][1]["limit"], 10)

    def test_typed_operators_preserve_exact_members_and_bound_remote_predicate(self):
        cases = (
            ("name", "EQUALS", "Fictional, exact", ("Fictional, exact",), "="),
            ("x_number", "IN_SET", "0\r\n-7\r\n23", (0, -7, 23), "in"),
            ("x_flag", "IN_SET", "false\ntrue", (False, True), "in"),
            ("x_stage", "IN_SET", "draft\nready", ("draft", "ready"), "in"),
            ("x_due_date", "ON_OR_AFTER", "2026-12-01", ("2026-12-01",), ">="),
            (
                "x_at_time",
                "AFTER",
                "2026-12-01 13:00:00",
                ("2026-12-01 13:00:00",),
                ">",
            ),
            ("x_due_date", "ON_OR_BEFORE", "2026-12-31", ("2026-12-31",), "<="),
            ("x_due_date", "BEFORE", "2027-01-01", ("2027-01-01",), "<"),
        )
        for major, mode in product((19, 20), OdooConnectionMode):
            with self.subTest(major=major, mode=mode):
                state, schema, project_id, form = self._capture_scope(major, mode)
                path = f"/workspaces/{state.workspace_id}/sources"
                for field, operator, raw, values, domain_operator in cases:
                    with self.subTest(operator=operator, field=field):
                        response = self._post(
                            f"{path}/odoo-selection",
                            {
                                **form,
                                "filter_field": field,
                                "filter_operator": operator,
                                "filter_value": raw,
                            },
                        )
                        self.assertEqual(response.status_code, 303, response.text)
                        _selection, request = self._assert_saved_filter(
                            state,
                            schema,
                            project_id,
                            OdooCaptureFilterClause(
                                field, OdooCaptureFilterOperator(operator), values
                            ),
                        )
                        self._assert_json2_domain(
                            state,
                            request,
                            [
                                [
                                    field,
                                    domain_operator,
                                    list(values) if operator == "IN_SET" else values[0],
                                ]
                            ],
                        )
                reopened = self.client.get(f"{path}?model={form['model']}&edit=1")
                self.assertEqual(reopened.status_code, 200)
                self.assertIn('name="filter_operator"', reopened.text)
                self.assertIn("Keep saved root filter", reopened.text)
                self.assertNotIn("2027-01-01", reopened.text)
                self.assertNotIn('option value="x_decimal"', reopened.text)

                # The three submitted predicates are deliberately out of order.
                # All of them, not a union, must reach the single Odoo count.
                several = {
                    **form,
                    "filter_field": "x_number",
                    "filter_operator": "IN_SET",
                    "filter_value": "0\n-7",
                    "additional_filter_field": ["x_due_date", "name"],
                    "additional_filter_operator": ["ON_OR_AFTER", "EQUALS"],
                    "additional_filter_value": ["2026-12-01", "Fictional and exact"],
                }
                with (
                    collect_duckdb_request_timings() as timing,
                    count_duckdb_statements() as statements,
                ):
                    response = self._post(f"{path}/odoo-selection", several)
                self.assertEqual(response.status_code, 303, response.text)
                expected = (
                    OdooCaptureFilterClause(
                        "name",
                        OdooCaptureFilterOperator.EQUALS,
                        ("Fictional and exact",),
                    ),
                    OdooCaptureFilterClause(
                        "x_due_date",
                        OdooCaptureFilterOperator.ON_OR_AFTER,
                        ("2026-12-01",),
                    ),
                    OdooCaptureFilterClause(
                        "x_number", OdooCaptureFilterOperator.IN_SET, (0, -7)
                    ),
                )
                saved, request = self._assert_saved_filter(
                    state, schema, project_id, expected
                )
                self._assert_json2_domain(
                    state,
                    request,
                    [
                        ["name", "=", "Fictional and exact"],
                        ["x_due_date", ">=", "2026-12-01"],
                        ["x_number", "in", [0, -7]],
                    ],
                )
                self.assertLessEqual(timing.connection_count, 6)
                self.assertLessEqual(timing.schema_check_count, 5)
                self.assertLessEqual(len(statements), 90)
                duplicate = self._post(
                    f"{path}/odoo-selection",
                    {
                        **several,
                        "additional_filter_field": ["x_due_date", "x_number"],
                        "additional_filter_operator": ["ON_OR_AFTER", "EQUALS"],
                    },
                )
                self.assertEqual(duplicate.status_code, 422, duplicate.text)
                self.assertIn("different field", duplicate.text)
                self.assertIn("Add another filter", duplicate.text)
                self.assertEqual(
                    duplicate.context["submitted_capture_choices"][
                        "additional_filter_rows"
                    ],
                    (
                        {
                            "filter_field": "x_due_date",
                            "filter_operator": "ON_OR_AFTER",
                            "filter_value": "2026-12-01",
                        },
                        {
                            "filter_field": "x_number",
                            "filter_operator": "EQUALS",
                            "filter_value": "Fictional and exact",
                        },
                    ),
                )
                unchanged, _ = self._assert_saved_filter(
                    state, schema, project_id, expected
                )
                self.assertEqual(unchanged, saved)
                self.assertEqual(
                    self._post(f"{path}/odoo-selection", form).status_code, 303
                )
                self._assert_saved_filter(state, schema, project_id, expected)
                self.assertEqual(
                    self._post(
                        f"{path}/odoo-selection", {**form, "remove_filter": "1"}
                    ).status_code,
                    303,
                )
                (removed,) = (
                    self.app.state.context.queries.get_current_odoo_capture_selections(
                        state.workspace_id
                    )
                )
                self.assertIsNone(removed.protected_filter_artifact_hash)
                self.assertEqual(removed.filter_clauses, ())

    def test_keep_replace_remove_and_rejected_replacement_reopens_editor(self):
        state, schema, project_id, form = self._capture_scope(
            20, OdooConnectionMode.REMOTE
        )
        path = f"/workspaces/{state.workspace_id}/sources/odoo-selection"
        expected = OdooCaptureFilterClause(
            "name", OdooCaptureFilterOperator.IN_SET, ("Fictional A", "Fictional B")
        )
        original_inputs = {
            **form,
            "filter_field": "name",
            "filter_operator": "IN_SET",
            "filter_value": "Fictional A\nFictional B",
        }
        response = self._post(path, original_inputs)
        self.assertEqual(response.status_code, 303, response.text)
        original, _ = self._assert_saved_filter(state, schema, project_id, expected)
        with (
            collect_duckdb_request_timings() as keep_timing,
            count_duckdb_statements() as keep_sql,
        ):
            response = self._post(path, {**form, "page_size": "10"})
        self.assertEqual(response.status_code, 303, response.text)
        kept, _ = self._assert_saved_filter(state, schema, project_id, expected)
        self.assertEqual(kept.page_size, 10)
        self.assertGreater(kept.version, original.version)
        self.assertNotEqual(
            kept.protected_filter_artifact_hash, original.protected_filter_artifact_hash
        )
        invalid = (
            ("name", "AFTER", "Private Example", "range filters require"),
            ("x_due_date", "ON_OR_AFTER", "2026-02-30", "does not match"),
            ("x_flag", "IN_SET", "true\nmaybe", "true or false"),
            ("x_number", "IN_SET", "0\n1.5", "whole number"),
            ("x_stage", "EQUALS", "unknown", "selection filter value is invalid"),
            ("name", "IN_SET", "\n".join(str(i) for i in range(101)), "at most 100"),
            ("name", "unsupported", "Fictional", "supported source filter operator"),
        )
        for field, operator, value, message in invalid:
            with self.subTest(operator=operator, field=field):
                with (
                    collect_duckdb_request_timings() as reject_timing,
                    count_duckdb_statements() as reject_sql,
                ):
                    rejected = self._post(
                        path,
                        {
                            **form,
                            "filter_field": field,
                            "filter_operator": operator,
                            "filter_value": value,
                        },
                    )
                self.assertEqual(rejected.status_code, 422, rejected.text)
                self.assertIn(message, rejected.text)
                self.assertIn('name="filter_operator"', rejected.text)
                self.assertEqual(
                    rejected.context["submitted_capture_choices"]["filter_value"], value
                )
                unchanged, _ = self._assert_saved_filter(
                    state, schema, project_id, expected
                )
                self.assertEqual(unchanged, kept)
                # Admission, one bounded save phase and a separate rejection
                # render. No database scope is retained across the response.
                self.assertLessEqual(reject_timing.connection_count, 10)
                self.assertLessEqual(reject_timing.schema_check_count, 9)
                self.assertLessEqual(len(reject_sql), 120)
        # Admission plus one synchronous local save scope: keeping or parsing
        # several clauses never introduces a physical owner per filter value.
        self.assertLessEqual(keep_timing.connection_count, 6)
        self.assertLessEqual(keep_timing.schema_check_count, 5)
        self.assertLessEqual(len(keep_sql), 90)
        extra_invalid = (
            (
                {
                    "additional_filter_field": ["name"],
                    "additional_filter_operator": [],
                    "additional_filter_value": ["x"],
                },
                "rows are incomplete",
            ),
            (
                {
                    "additional_filter_field": ["name"] * 8,
                    "additional_filter_operator": ["EQUALS"] * 8,
                    "additional_filter_value": ["a"] * 8,
                },
                "at most 8",
            ),
            (
                {
                    "additional_filter_field": ["x_stage"],
                    "additional_filter_operator": ["EQUALS"],
                    "additional_filter_value": ["z" * 12000],
                    "filter_value": "x" * 12000,
                },
                "exceed the supported size",
            ),
            ({"remove_filter": "1"}, "either a replacement root filter or remove"),
            ({"linked_only": "1"}, "Linked-only records use"),
        )
        for fields, message in extra_invalid:
            rejected = self._post(path, {**original_inputs, **fields})
            self.assertEqual(rejected.status_code, 422, rejected.text)
            self.assertIn(message, rejected.text)
            unchanged, _ = self._assert_saved_filter(
                state, schema, project_id, expected
            )
            self.assertEqual(unchanged, kept)
        response = self._post(path, {**form, "remove_filter": "1"})
        self.assertEqual(response.status_code, 303, response.text)
        (selection,) = (
            self.app.state.context.queries.get_current_odoo_capture_selections(
                state.workspace_id
            )
        )
        self.assertIsNone(selection.protected_filter_artifact_hash)
        self.assertEqual(selection.filter_clauses, ())
