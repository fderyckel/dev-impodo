from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from starlette.datastructures import FormData

from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_source_scope import RelatedDataHandling
from impodo.domain.shared.models import UniqueConstraintMetadata
from impodo.domain.workspace.contracts import (
    SchemaField,
    SchemaModel,
    SourceDataset,
    SourceDatasetColumn,
)
from impodo.web.presenters.user_help import DECISION_HELP_BY_ID
from impodo.web.routers.destination_matching import _matching_rows, _parse_choices
from tests.application.workspace.test_category_transfer_execution import (
    _CustomHierarchyFixture,
)
from tests.application.workspace.test_category_transfer_identity import (
    SharedCategoryTransferFixture,
)
from tests.application.workspace.test_composite_aliased_transfer import (
    CompositeAliasedTransferFixture,
)
from tests.application.workspace.test_destination_matching import (
    _binding,
    _selection,
    _source_schema,
    _workspace,
)
from tests.application.workspace.test_hierarchy_update_transfer import _HierarchyUpdates
from tests.application.workspace.test_hierarchy_upsert_transfer import _MixedHierarchy
from tests.application.workspace.test_transfer_order import _model
from tests.support.paths import REPOSITORY_ROOT


class DestinationMatchingPresenterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.templates = Environment(
            loader=ChoiceLoader(
                [
                    DictLoader(
                        {"base.html": "{% block content %}{% endblock %}"}
                    ),
                    FileSystemLoader(
                        REPOSITORY_ROOT / "src/impodo/web/templates"
                    ),
                ]
            ),
            autoescape=True,
        )
        self.templates.globals.update(
            app_icon=lambda _name: "",
            decision_help_by_id=DECISION_HELP_BY_ID,
            url_for=lambda *_args, **_kwargs: "",
        )

    def test_destination_setup_defaults_to_reference_only_per_record_type(self) -> None:
        now = datetime.now(UTC)
        workspace = _workspace(now)
        selection = _selection(now)
        schema = _source_schema(workspace, now)
        company = SourceDataset(
            dataset_id=str(uuid4()),
            name="Companies",
            source=_binding("res.company"),
            row_count=1,
            columns=(
                SourceDatasetColumn(1, "name", "company-name", "TEXT"),
            ),
        )
        company_relation = SchemaField(
            name="company_id",
            label="Company",
            type="many2one",
            required=False,
            readonly=False,
            relation="res.company",
            relation_field=None,
            selection=(),
            related=False,
            company_dependent=False,
            exportable=True,
        )
        company_name = SchemaField(
            name="name",
            label="Company Name",
            type="char",
            required=True,
            readonly=False,
            relation=None,
            relation_field=None,
            selection=(),
            stored=True,
            related=True,
            company_dependent=False,
            exportable=True,
        )
        selection = replace(
            selection,
            datasets=(selection.datasets[0], company),
        )
        schema = replace(
            schema,
            models=(
                replace(
                    schema.models[0],
                    fields=(*schema.models[0].fields, company_relation),
                ),
                SchemaModel("res.company", "Company", (company_name,)),
            ),
        )

        scope = OdooRelationshipScope.create(
            scope_id=str(uuid4()),
            version=1,
            decisions=(
                OdooRelationshipScopeDecision(
                    source_model="product.template",
                    field_name="company_id",
                    relation_model="res.company",
                    required=False,
                    handling=RelatedDataHandling.REUSE_DESTINATION,
                    action=OdooRelationshipCaptureAction.MATCH_EXISTING,
                    relationship_type="many2one",
                ),
            ),
            recorded_at=now,
            recorded_by="Data manager",
        )
        rows = {
            row["model"]: row
            for row in _matching_rows(
                workspace,
                selection,
                schema,
                scope,
            )
        }

        self.assertEqual(rows["product.template"]["destination_handling"], "transfer")
        self.assertEqual(
            rows["res.company"]["destination_handling"],
            "reference_only",
        )
        self.assertEqual(rows["res.company"]["selected_keys"], ("company-name",))
        self.assertTrue(rows["res.company"]["destination_handling_locked"])

    def test_preserve_linked_is_locked_to_reuse_or_create_and_rendered(self) -> None:
        now = datetime.now(UTC)
        workspace = _workspace(now)
        selection = _selection(now)
        schema = _source_schema(workspace, now)
        scope = OdooRelationshipScope.create(
            scope_id=str(uuid4()),
            version=1,
            decisions=(
                OdooRelationshipScopeDecision(
                    source_model="product.template",
                    field_name="uom_id",
                    relation_model="uom.uom",
                    required=False,
                    handling=RelatedDataHandling.INCLUDE_SUPPORTING,
                    action=OdooRelationshipCaptureAction.PRESERVE_LINKED,
                    relationship_type="many2one",
                ),
            ),
            root_models=("product.template",),
            recorded_at=now,
            recorded_by="Data manager",
        )
        rows = _matching_rows(workspace, selection, schema, scope)
        product = next(
            row for row in rows if row["model"] == "product.template"
        )
        uom = next(row for row in rows if row["model"] == "uom.uom")

        self.assertEqual(uom["destination_handling"], "reuse_or_create")
        self.assertTrue(uom["destination_handling_locked"])
        self.assertEqual(
            uom["destination_handling_locked_reason"],
            "preserve_linked",
        )

        html = self.templates.get_template(
            "workspace_destination_matching.html"
        ).render(
            migration_project=SimpleNamespace(display_name="Test project"),
            match_plan_create_defaults_pending=False,
            match_plan_ready=False,
            match_plan=None,
            match_plan_stale=False,
            matching_rows=(product, uom),
            destination_credential_status=SimpleNamespace(
                available=True,
                label="Available",
            ),
            workspace_id="workspace-1",
            workspace_state=replace(workspace, revision=7),
            csrf_token="csrf",
            matching_can_check=True,
        )

        handling_value = (
            f'{uom["dataset"].dataset_id}::reuse_or_create'
        )
        self.assertIn(
            f'name="destination_handling" value="{handling_value}"',
            html,
        )
        self.assertIn("Related-data outcome", html)
        self.assertIn("Missing-record policy", html)
        self.assertIn(
            '<p class="matching-fixed-outcome" role="status"><strong>Keep linked value</strong></p>',
            html,
        )
        self.assertNotIn(
            f'<select id="destination-handling-{2}" disabled',
            html,
        )
        self.assertNotIn(f'value="{handling_value}" selected', html)
        self.assertIn(
            "Reuse existing; create identity and required values only",
            html,
        )
        self.assertIn("Transfer missing records using selected fields", html)
        self.assertNotIn("Transfer full records", html)
        self.assertIn("Fixed by the Stage 2", html)
        self.assertIn(
            "A matching destination record is reused unchanged",
            html,
        )
        self.assertIn(
            "unsafe or incomplete required values remain a named decision",
            html,
        )
        self.assertIn("<h3>Product</h3>", html)
        self.assertIn("<h3>Unit of Measure</h3>", html)
        self.assertIn(
            f"Source dataset <code>{uom['dataset'].name}</code>. Odoo model <code>uom.uom</code>.",
            html,
        )

    def test_write_blocker_is_not_presented_as_checked(self) -> None:
        now = datetime.now(UTC)
        workspace = _workspace(now)
        selection = _selection(now)
        schema = _source_schema(workspace, now)
        rows = _matching_rows(workspace, selection, schema)
        product = next(
            row for row in rows if row["model"] == "product.template"
        )
        uom = next(row for row in rows if row["model"] == "uom.uom")
        blocked_result = replace(
            _model("uom.uom", "Unit of Measure", create=2),
            dataset_id=uom["dataset"].dataset_id,
            dataset_name=uom["dataset"].name,
            destination_handling="reuse_or_create",
            unresolved_create_fields=("company_id",),
        )
        self.assertTrue(blocked_result.ready)
        self.assertTrue(blocked_result.write_blocking_reasons)

        html = self.templates.get_template(
            "workspace_destination_matching.html"
        ).render(
            migration_project=SimpleNamespace(display_name="Test project"),
            match_plan_create_defaults_pending=False,
            match_plan_ready=False,
            match_plan=None,
            match_plan_stale=False,
            matching_rows=(product, {**uom, "result": blocked_result}),
            destination_credential_status=SimpleNamespace(
                available=True,
                label="Available",
            ),
            workspace_id="workspace-1",
            workspace_state=replace(workspace, revision=7),
            csrf_token="csrf",
            matching_can_check=True,
        )

        self.assertIn("Needs review", html)
        self.assertNotIn(">Checked<", html)

    def test_odoo20_category_problem_guides_operator_without_impossible_capture(self) -> None:
        now = datetime.now(UTC)
        workspace = _workspace(now)
        selection = _selection(now)
        schema = _source_schema(workspace, now)
        category = SourceDataset(
            dataset_id=str(uuid4()), name="Product Categories",
            source=_binding("product.category"), row_count=1,
            columns=(SourceDatasetColumn(1, "name", "category-name", "TEXT"),),
        )
        name = replace(schema.models[0].fields[1], stored=True)
        complete_name = replace(name, name="complete_name", readonly=True, stored=False)
        parent = SchemaField(
            name="parent_id", label="Parent Category", type="many2one", required=False,
            readonly=False, relation="product.category", relation_field=None, selection=(),
        )
        company = replace(parent, name="company_id", label="Company", relation="res.company")
        schema = replace(
            schema, odoo_version="20.0",
            models=(SchemaModel("product.category", "Product Category", (name, complete_name, parent, company)),),
        )
        rows = _matching_rows(workspace, replace(selection, datasets=(category,)), schema)
        self.assertTrue(rows[0]["governed_identity_required"])
        self.assertIsNone(rows[0]["governed_identity"])
        self.assertIsNotNone(rows[0]["governed_identity_problem"])

        html = self.templates.get_template("workspace_destination_matching.html").render(
            migration_project=SimpleNamespace(display_name="Test project"),
            match_plan_create_defaults_pending=False, match_plan_ready=False,
            match_plan=None, match_plan_stale=False,
            matching_rows=rows, destination_credential_status=SimpleNamespace(available=True, label="Available"),
            workspace_id="workspace-1", workspace_state=replace(workspace, revision=7),
            csrf_token="csrf", matching_can_check=False,
        )
        self.assertIn("Record identity needs review", html)
        self.assertIn("Odoo 20 Product Categories need verified Name, Parent Category and Company fields", html)
        self.assertNotIn("Return to the source data and capture Complete Name", html)
        self.assertIn("disabled>Check destination matches", html)

    def test_native_shared_category_hierarchy_defaults_to_reuse_and_offers_missing_creates(self) -> None:
        fixture = SharedCategoryTransferFixture()
        rows = _matching_rows(fixture.workspace, fixture.selection, fixture.schema)
        category = next(row for row in rows if row["model"] == "product.category")
        self.assertTrue(category["governed_identity"].hierarchical_identity)
        self.assertEqual(category["selected_keys"], ("category-name",))
        self.assertIn(category["destination_handling"], {"reuse_only", "reference_only"})
        html = self.templates.get_template("workspace_destination_matching.html").render(
            migration_project=SimpleNamespace(display_name="Test project"),
            match_plan_create_defaults_pending=False, match_plan_ready=False,
            match_plan=None, match_plan_stale=False,
            matching_rows=(category,), destination_credential_status=SimpleNamespace(available=True, label="Available"),
            workspace_id="workspace-1", workspace_state=replace(fixture.workspace, revision=7),
            csrf_token="csrf", matching_can_check=True,
        )
        self.assertIn("Category name within its shared hierarchy", html)
        self.assertIn("Additional blank scope", html)
        self.assertIn("Every captured record and its ancestors are included", html)
        self.assertIn("Every captured record must already exist in the same hierarchy", html)
        self.assertIn("Reuse existing; create missing hierarchy records", html)
        self.assertIn("Update existing hierarchy values only", html)
        self.assertIn("Update existing values; create missing hierarchy records", html)
        self.assertNotIn(f'value="{fixture.category.dataset_id}::update_or_create_hierarchy" selected', html)
        self.assertNotIn(f'value="{fixture.category.dataset_id}::update_existing_hierarchy" selected', html)
        self.assertNotIn("Transfer missing records using selected fields", html)
        self.assertNotIn("Use different destination values", html)

    def test_explicit_existing_hierarchy_update_choice_is_presented_after_check(self) -> None:
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = _HierarchyUpdates(major, optional_scope=False)
                node = fixture.category.dataset_id
                form = FormData([
                    ("match_key", f"{fixture.product.dataset_id}::document-code"),
                    ("destination_handling", f"{fixture.product.dataset_id}::transfer"),
                    ("match_key", f"{node}::node-label"),
                    ("match_key_extra", f"{node}::node-number"),
                    ("match_scope", f"{node}::x_parent"),
                    ("destination_handling", f"{node}::update_existing_hierarchy"),
                ])
                choices = _parse_choices(form, fixture.selection)
                plan = fixture.check(choices=choices)
                workspace = replace(fixture.workspace, destination_match_plan=plan)
                rows = _matching_rows(workspace, fixture.selection, fixture.schema)
                hierarchy = next(row for row in rows if row["model"] == "x.node")
                self.assertTrue(hierarchy["hierarchical_identity"])
                self.assertEqual(hierarchy["destination_handling"], "update_existing_hierarchy")
                html = self.templates.get_template("workspace_destination_matching.html").render(
                    migration_project=SimpleNamespace(display_name="Test project"),
                    match_plan_create_defaults_pending=False, match_plan_ready=False,
                    match_plan=None, match_plan_stale=False, matching_rows=(hierarchy,),
                    destination_credential_status=SimpleNamespace(available=True,label="Available"),
                    workspace_id="workspace-1", workspace_state=replace(workspace, revision=7),
                    csrf_token="csrf", matching_can_check=True,
                )
                self.assertIn(f'value="{node}::update_existing_hierarchy" selected', html)
                self.assertIn("Only non-identity scalar fields may change", html)
                self.assertNotIn("Transfer missing records using selected fields", html)

    def test_mixed_hierarchy_choice_is_explicit_and_preserved(self) -> None:
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = _MixedHierarchy(major, optional_scope=False)
                node = fixture.category.dataset_id
                form = FormData([
                    ("match_key", f"{fixture.product.dataset_id}::document-code"),
                    ("destination_handling", f"{fixture.product.dataset_id}::transfer"),
                    ("match_key", f"{node}::node-label"),
                    ("match_key_extra", f"{node}::node-number"),
                    ("match_scope", f"{node}::x_parent"),
                    ("destination_handling", f"{node}::update_or_create_hierarchy"),
                ])
                plan = fixture.check(choices=_parse_choices(form, fixture.selection))
                workspace = replace(fixture.workspace, destination_match_plan=plan)
                hierarchy = next(row for row in _matching_rows(workspace, fixture.selection, fixture.schema) if row["model"] == "x.node")
                html = self.templates.get_template("workspace_destination_matching.html").render(
                    migration_project=SimpleNamespace(display_name="Test project"),
                    match_plan_create_defaults_pending=False, match_plan_ready=True,
                    match_plan=plan, match_plan_stale=False, matching_rows=(hierarchy,),
                    destination_credential_status=SimpleNamespace(available=True, label="Available"),
                    workspace_id="workspace-1", workspace_state=replace(workspace, revision=7),
                    csrf_token="csrf", matching_can_check=True,
                )
                self.assertIn(f'value="{node}::update_or_create_hierarchy" selected', html)
                self.assertIn("Existing records keep their identity and links", html)

    def test_composite_reference_mappings_render_each_ordered_component(self) -> None:
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = CompositeAliasedTransferFixture(major)
                workspace = replace(fixture.workspace, destination_match_plan=fixture.match())
                rows = _matching_rows(
                    workspace, fixture.selection, fixture.schema,
                    identity_aliases_by_dataset={
                        fixture.parent.dataset_id: fixture.choices[1].identity_aliases,
                    },
                )
                row = next(row for row in rows if row["model"] == "x.scope_parent")
                self.assertEqual(row["identity_alias_key_fields"], ("uom-name", "region-key"))
                self.assertEqual(row["identity_alias_component_labels"], ("Name", "Region"))
                html = self.templates.get_template("workspace_destination_matching.html").render(
                    migration_project=SimpleNamespace(display_name="Test project"),
                    match_plan_create_defaults_pending=False, match_plan_ready=False,
                    match_plan=None, match_plan_stale=False, matching_rows=(row,),
                    destination_credential_status=SimpleNamespace(available=True,label="Available"),
                    workspace_id="workspace-1", workspace_state=workspace,
                    csrf_token="csrf", matching_can_check=True,
                )
                self.assertIn("Source Name", html)
                self.assertIn("Destination Region", html)
                self.assertIn('name="identity_alias_1_source_0_0" value="Shared name"', html)
                self.assertIn('name="identity_alias_1_source_0_1" value="Source A"', html)
                self.assertIn('name="identity_alias_1_target_0_1" value="Target A"', html)
                self.assertIn('name="identity_alias_1_key_fields"', html)
                self.assertNotIn("[&quot;Shared name&quot;,", html)

    def test_native_category_recheck_does_not_present_old_scalar_plan_as_checked(self) -> None:
        fixture = SharedCategoryTransferFixture()
        plan = fixture.check()
        stale = replace(plan, model_matches=tuple(
            replace(item, key_field="complete_name", key_fields=("complete_name",),
                    source_column_key="category-path", source_column_keys=("category-path",),
                    scope_fields=(), scope_dataset_ids=())
            if item.model == "product.category" else item
            for item in plan.model_matches
        ))
        workspace = replace(fixture.workspace, destination_match_plan=stale)
        rows = _matching_rows(workspace, fixture.selection, fixture.schema)
        category = next(row for row in rows if row["model"] == "product.category")
        self.assertEqual(category["selected_keys"], ("category-name",))
        self.assertIsNone(category["result"])
        self.assertTrue(all(row["result"] is None for row in rows))

    def test_custom_parent_and_blank_external_scope_form_reopens_exact_choices(self) -> None:
        fixture = _CustomHierarchyFixture(20, optional_scope=True)
        node = fixture.category.dataset_id
        form = FormData([
            ("match_key", f"{fixture.product.dataset_id}::document-code"),
            ("destination_handling", f"{fixture.product.dataset_id}::transfer"),
            ("match_key", f"{node}::node-label"),
            ("match_key_extra", f"{node}::node-number"),
            ("match_scope", f"{node}::x_parent"),
            ("match_scope_extra", f"{node}::x_boundary"),
            ("destination_handling", f"{node}::reuse_only"),
            ("match_key", f"{fixture.company.dataset_id}::region-title"),
            ("destination_handling", f"{fixture.company.dataset_id}::reference_only"),
        ])
        choices = _parse_choices(form, fixture.selection)
        chosen = next(item for item in choices if item.dataset_id == node)
        self.assertEqual(chosen.scope_fields, ("x_parent", "x_boundary"))
        plan = fixture.check(choices=choices)
        self.assertTrue(plan.ready)
        workspace = replace(fixture.workspace, destination_match_plan=plan)
        rows = _matching_rows(workspace, fixture.selection, fixture.schema)
        hierarchy = next(row for row in rows if row["model"] == "x.node")
        self.assertEqual(hierarchy["selected_scopes"], ("x_parent", "x_boundary"))
        self.assertTrue(hierarchy["hierarchical_identity"])
        html = self.templates.get_template("workspace_destination_matching.html").render(
            migration_project=SimpleNamespace(display_name="Test project"),
            match_plan_create_defaults_pending=False, match_plan_ready=False,
            match_plan=None, match_plan_stale=False,
            matching_rows=(hierarchy,), destination_credential_status=SimpleNamespace(available=True,label="Available"),
            workspace_id="workspace-1", workspace_state=replace(workspace, revision=7), csrf_token="csrf", matching_can_check=True,
        )
        self.assertIn('name="match_scope_extra"', html)
        self.assertIn("Populated scopes require an existing-only hierarchy policy", html)
        self.assertIn(f'value="{node}::x_parent" selected', html)
        self.assertIn(f'value="{node}::x_boundary" selected', html)
        self.assertIn("Every captured record and its ancestors are included", html)
        self.assertNotIn("Use different destination values", html)

    def test_custom_model_multiple_self_relations_require_reviewed_choice(self) -> None:
        fixture = _CustomHierarchyFixture(19, optional_scope=False)
        model = next(item for item in fixture.schema.models if item.name == "x.node")
        parent = next(field for field in model.fields if field.name == "x_parent")
        schema = replace(fixture.schema, models=tuple(replace(item, fields=(*item.fields, replace(parent, name="x_alternate", label="Alternate parent"))) if item.name == model.name else item for item in fixture.schema.models))
        rows = _matching_rows(fixture.workspace, fixture.selection, schema)
        hierarchy = next(row for row in rows if row["model"] == "x.node")
        self.assertIsNone(hierarchy["governed_identity"])
        self.assertEqual(hierarchy["selected_scopes"], ())
        self.assertEqual({item["field_name"] for item in hierarchy["scope_candidates"] if item["recursive"]}, {"x_parent", "x_alternate"})

    def test_custom_captured_constraint_recommends_hierarchy_without_model_profile(self) -> None:
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = _CustomHierarchyFixture(major, optional_scope=True)
                schema = replace(fixture.schema, models=tuple(
                    replace(item, unique_constraints=(UniqueConstraintMetadata(
                        "x_scoped_unique", "unique(x_label, x_number, x_parent, x_boundary)"
                    ),)) if item.name == "x.node" else item for item in fixture.schema.models
                ))
                scope = OdooRelationshipScope.create(
                    scope_id=str(uuid4()), version=1, recorded_at=fixture.now, recorded_by="Data manager",
                    decisions=(OdooRelationshipScopeDecision(
                        source_model="x.node", field_name="x_boundary", relation_model="x.region",
                        required=False, handling=RelatedDataHandling.REUSE_DESTINATION,
                        action=OdooRelationshipCaptureAction.MATCH_EXISTING, relationship_type="many2one",
                    ),),
                )
                rows = _matching_rows(fixture.workspace, fixture.selection, schema, scope)
                hierarchy = next(row for row in rows if row["model"] == "x.node")
                self.assertIsNone(hierarchy["governed_identity"])
                self.assertEqual(hierarchy["selected_keys"], ("node-label", "node-number"))
                self.assertEqual(hierarchy["selected_scopes"], ("x_parent", "x_boundary"))
                self.assertTrue(hierarchy["hierarchical_identity"])
                self.assertEqual(hierarchy["destination_handling"], "reuse_only")


if __name__ == "__main__":
    unittest.main()
