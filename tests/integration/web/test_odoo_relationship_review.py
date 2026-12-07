"""Browser evidence for reviewing Odoo relationship capture choices."""

from __future__ import annotations

from dataclasses import asdict, fields
from itertools import product

import duckdb
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.odoo_source_capture_service import OdooCaptureSetAssessment
from impodo.domain.guided_odoo_capture import (
    GuidedOdooCaptureIssueCode,
    GuidedOdooCapturePlanIssue,
    GuidedOdooCapturePlanProposal,
)
from impodo.domain.odoo.contracts import (
    ConnectorTransportError,
    MetadataSnapshot,
    RecordSnapshot,
)
from impodo.domain.odoo_capture import OdooDiscoveryLink, odoo_capture_selection_set_hash
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    relationship_scope_decisions,
)
from impodo.domain.odoo_source_scope import propose_related_odoo_data
from impodo.domain.odoo_source_policy import odoo_source_policy_hash
from impodo.domain.odoo_source_capture import (
    OdooCaptureAssessment,
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureLinkedRecordsUnavailable,
    plan_odoo_source_capture,
)
from impodo.domain.odoo_database_binding import OdooDatabaseBinding, OdooDatabaseBindingRole, database_scope_hash
from impodo.domain.shared.access import Capability
from impodo.domain.shared.models import FieldMetadata, ModelMetadata, TargetFingerprint, TargetRecord
from impodo.domain.workspace.contracts import (
    OdooModelCatalog,
    OdooModelSummary,
    SchemaField,
)
from impodo.domain.workspace.errors import OdooModelCatalogRefreshRequired
from impodo.domain.workspace.workbench import OdooConnectionMode
from impodo.web.target_credentials import (
    TargetCredentialRole,
    store_target_credential,
)
from tests.support.browser_scenarios import (
    ProjectSetupBrowserTestCase,
    datetime,
    replace,
    timezone,
    uuid4,
)
from tests.support.identity import resolve_local_actor
from tests.support.database_probe import count_duckdb_statements


class OdooRelationshipReviewBrowserTests(ProjectSetupBrowserTestCase):
    def _guided_relationship_capture_workspace(
        self,
        *,
        include_ambiguous_owner: bool = False,
        odoo_major: int = 19,
        connection_mode: OdooConnectionMode = OdooConnectionMode.REMOTE,
    ):
        workspace_state, schema = self._registered_odoo_schema_workspace(
            odoo_major=odoo_major, connection_mode=connection_mode,
        )
        context = self.app.state.context
        fields_by_name = {field.name: field for field in schema.models[0].fields}
        name_field = replace(
            fields_by_name["name"],
            required=True,
            readonly=False,
            relation=None,
            stored=True,
            computed=False,
            related=False,
            company_dependent=False,
            exportable=True,
        )
        root_fields = [
            name_field,
            SchemaField(
                name="company_id",
                label="Company",
                type="many2one",
                required=True,
                readonly=False,
                relation="res.company",
                relation_field=None,
                selection=(),
                stored=True,
                computed=False,
                related=False,
                company_dependent=False,
                exportable=True,
            ),
            fields_by_name["write_date"],
        ]
        models = [
            replace(
                schema.models[0],
                name="x.root",
                label="Main records",
                fields=(),
                unique_constraints=(),
            ),
            replace(
                schema.models[0],
                name="res.company",
                label="Companies",
                fields=(
                    replace(name_field, label="Company Name"),
                    replace(
                        name_field,
                        name="vat",
                        label="Tax ID",
                        required=False,
                    ),
                    fields_by_name["write_date"],
                ),
                unique_constraints=(),
            ),
        ]
        if include_ambiguous_owner:
            root_fields.append(
                SchemaField(
                    name="owner_id",
                    label="Owner",
                    type="many2one",
                    required=False,
                    readonly=False,
                    relation="x.owner",
                    relation_field=None,
                    selection=(),
                    stored=True,
                    computed=False,
                    related=False,
                    company_dependent=False,
                    exportable=True,
                )
            )
            models.append(
                replace(
                    schema.models[0],
                    name="x.owner",
                    label="Owners",
                    fields=(
                        replace(name_field, label="Owner Name"),
                        replace(
                            name_field,
                            name="reference",
                            label="Owner Reference",
                        ),
                        fields_by_name["write_date"],
                    ),
                    unique_constraints=(),
                )
            )
        models[0] = replace(models[0], fields=tuple(root_fields))
        selected_schema = replace(
            schema,
            models=tuple(models),
            content_hash="sha256:" + "6" * 64,
        )
        workspace_state = context.workspace_states.update_schema_scope(
            workspace_state.workspace_id,
            actor=resolve_local_actor(context),
            expected_revision=workspace_state.revision,
            permitted_models=("x.root",),
        )
        context.schema_workspace.schemas.save_odoo_schema_catalog(
            workspace_state.workspace_id,
            selected_schema,
            actor=resolve_local_actor(context),
        )
        model_catalog = OdooModelCatalog(
            workspace_id=workspace_state.workspace_id,
            connection_target_hash=selected_schema.connection_target_hash,
            policy_hash=selected_schema.policy_hash,
            captured_at=datetime.now(timezone.utc),
            captured_by=resolve_local_actor(context).identity.display_name,
            connection_mode=selected_schema.connection_mode,
            database=selected_schema.database,
            odoo_version=selected_schema.odoo_version,
            models=tuple(
                OdooModelSummary(
                    name=model.name,
                    label=model.label,
                    modules=(),
                    state="base",
                )
                for model in selected_schema.models
            ),
            content_hash="sha256:" + "7" * 64,
            read_credential_binding_hash=(selected_schema.read_credential_binding_hash),
            read_principal_hash=selected_schema.read_principal_hash,
            read_permission_hash=selected_schema.read_permission_hash,
            read_context_hash=selected_schema.read_context_hash,
        )
        context.schema_workspace.schemas.save_odoo_model_catalog(
            workspace_state.workspace_id,
            model_catalog,
            actor=resolve_local_actor(context),
        )
        return workspace_state, selected_schema, model_catalog

    def _save_company_relationship_scope(
        self,
        workspace_state,
        selected_schema,
    ):
        context = self.app.state.context
        decisions = relationship_scope_decisions(
            propose_related_odoo_data(
                selected_schema.models,
                include_selected=True,
            ),
            actions_by_model={
                "res.company": OdooRelationshipCaptureAction.MATCH_EXISTING,
            },
        )
        saved_state = context.workspace_states.update_schema_scope(
            workspace_state.workspace_id,
            actor=resolve_local_actor(context),
            expected_revision=workspace_state.revision,
            permitted_models=("x.root", "res.company"),
            relationship_decisions=decisions,
            relationship_root_models=("x.root",),
        )
        return saved_state, decisions

    def test_odoo_source_page_proposes_related_business_scope(self) -> None:
        workspace_state, schema = self._registered_remote_schema_workspace()
        product_schema = replace(
            schema,
            models=(
                replace(
                    schema.models[0],
                    name="product.template",
                    label="Product",
                    fields=(
                        SchemaField(
                            name="name",
                            label="Product Name",
                            type="char",
                            required=True,
                            readonly=False,
                            relation=None,
                            relation_field=None,
                            selection=(),
                            exportable=True,
                        ),
                        SchemaField(
                            name="categ_id",
                            label="Product Category",
                            type="many2one",
                            required=True,
                            readonly=False,
                            relation="product.category",
                            relation_field=None,
                            selection=(),
                            related=False,
                            company_dependent=False,
                            exportable=True,
                        ),
                        SchemaField(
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
                        ),
                        SchemaField(
                            name="activity_ids",
                            label="Activities",
                            type="one2many",
                            required=False,
                            readonly=True,
                            relation="mail.activity",
                            relation_field="res_id",
                            selection=(),
                            related=False,
                            company_dependent=False,
                            exportable=True,
                        ),
                        SchemaField(
                            name="x_owner_id",
                            label="Owner",
                            type="many2one",
                            required=False,
                            readonly=False,
                            relation="x.owner",
                            relation_field=None,
                            selection=(),
                            related=False,
                            company_dependent=False,
                            exportable=True,
                        ),
                    ),
                ),
            ),
        )
        context = self.app.state.context
        model_catalog = SimpleNamespace(
            content_hash=context.queries.get_odoo_model_catalog(
                workspace_state.workspace_id
            ).content_hash,
            models=(
                SimpleNamespace(
                    name="product.template",
                    label="Products",
                ),
                SimpleNamespace(
                    name="product.category",
                    label="Product Categories",
                ),
                SimpleNamespace(
                    name="res.company",
                    label="Companies",
                ),
                SimpleNamespace(
                    name="mail.activity",
                    label="Activities",
                ),
                SimpleNamespace(
                    name="x.owner",
                    label="Owners",
                ),
            ),
        )

        with (
            patch.object(
                context.queries,
                "get_odoo_schema_catalog",
                return_value=product_schema,
            ),
            patch.object(
                context.queries,
                "get_odoo_model_catalog",
                return_value=model_catalog,
            ),
        ):
            page = self.client.get(
                f"/workspaces/{workspace_state.workspace_id}/sources"
            )

        self.assertEqual(page.status_code, 200)
        self.assertIn("Choose the Odoo data to move", page.text)
        self.assertIn(
            "Impodo prepares safe, bounded capture plans automatically",
            page.text,
        )
        self.assertIn("Linked data needed for this migration", page.text)
        self.assertIn("Needed to keep the records meaningful", page.text)
        self.assertIn("Reuse destination setup", page.text)
        self.assertIn("Not part of the business-data move", page.text)
        self.assertIn("Safe default for an unclassified link", page.text)
        self.assertIn("Product Category", page.text)
        self.assertIn('name="related_actions"', page.text)
        self.assertIn('value="product.category::PRESERVE_LINKED"', page.text)
        self.assertIn('value="res.company::MATCH_EXISTING"', page.text)
        self.assertNotIn('value="res.company::PRESERVE_LINKED"', page.text)
        self.assertIn('value="x.owner::PRESERVE_LINKED"', page.text)
        self.assertIn("Impodo has prepared the safe relationship plan", page.text)
        self.assertIn("You do not need to confirm each record", page.text)
        self.assertIn("Keep linked value", page.text)
        self.assertIn(
            "Advanced: inspect or change relationship handling",
            page.text,
        )
        self.assertIn("Advanced: choose a different outcome", page.text)
        self.assertNotIn("load another selected record type", page.text)
        self.assertIn("Reading the source is safe and read-only", page.text)
        self.assertIn("<summary>Support details</summary>", page.text)
        self.assertIn(
            "Impodo recommends keeping the populated link without turning",
            page.text,
        )
        self.assertIn(
            "Impodo recommends reusing destination setup and blocking when",
            page.text,
        )
        self.assertIn("Transfer related records as migration data", page.text)
        self.assertIn("Use existing destination records only", page.text)
        self.assertIn("This link is required", page.text)
        self.assertIn(
            "Before transfer, Impodo must match them to existing destination settings",
            page.text,
        )
        self.assertIn("Not included", page.text)
        self.assertIn("data-linked-data-form", page.text)
        self.assertIn("data-linked-data-unsaved-notice", page.text)
        self.assertIn("Save linked-data choices", page.text)
        self.assertIn(
            'data-submitting-label="Saving linked-data choices and updating field choices..."',
            page.text,
        )
        self.assertNotIn("Review recommended supporting data", page.text)
        self.assertNotIn(
            "Related record types outside this source selection",
            page.text,
        )
        self.assertEqual(
            context.queries.get_current_odoo_capture_selections(
                workspace_state.workspace_id
            ),
            (),
        )

    def test_optional_discovery_omission_is_approved_once_saved_and_reused(self):
        for major, mode in product((19, 20), OdooConnectionMode):
            with self.subTest(major=major, mode=mode):
                workspace, schema, catalog = self._guided_relationship_capture_workspace(
                    odoo_major=major, connection_mode=mode,
                )
                ctx = self.app.state.context
                actor = resolve_local_actor(ctx)
                credential = store_target_credential(ctx.secret_store, workspace, TargetCredentialRole.READ,
                    "test-read-key", persistent=False)
                root = next(model for model in schema.models if model.name == "x.root")
                company = next(model for model in schema.models if model.name == "res.company")
                owner_field = next(field for field in root.fields if field.name == "company_id")
                child = replace(owner_field, name="child_ids", label="Linked children", type="one2many",
                    relation="x.member", relation_field="parent_id", required=False)
                root = replace(root, fields=tuple(replace(field, name="owner_id", label="Owner", relation="x.member", required=False)
                    if field.name == "company_id" else field for field in root.fields) + (child,))
                parent = replace(owner_field, name="parent_id", label="Parent", relation="x.root", required=False)
                member = replace(company, name="x.member", label="Linked member", fields=(*company.fields, parent))
                schema = replace(schema, models=(member, root), read_credential_binding_hash=credential.binding_hash)
                catalog = replace(catalog, models=tuple(replace(model, name="x.member", label="Linked member")
                    if model.name == "res.company" else model for model in catalog.models),
                    read_credential_binding_hash=credential.binding_hash)
                decisions = relationship_scope_decisions(
                    propose_related_odoo_data(schema.models, include_selected=True),
                    actions_by_model={"x.member": OdooRelationshipCaptureAction.CAPTURE_LINKED,
                                      "x.root": OdooRelationshipCaptureAction.CAPTURE_LINKED},
                )
                workspace = ctx.workspace_states.update_schema_scope(workspace.workspace_id, actor=actor,
                    expected_revision=workspace.revision, permitted_models=("x.member", "x.root"),
                    relationship_decisions=decisions, relationship_root_models=("x.root",),
                    relationship_explicit_actions=(("x.member", OdooRelationshipCaptureAction.CAPTURE_LINKED),))
                ctx.schema_workspace.schemas.save_odoo_model_catalog(workspace.workspace_id, catalog, actor=actor)
                ctx.schema_workspace.schemas.save_odoo_schema_catalog(workspace.workspace_id, schema, actor=actor)
                for model in ("x.member", "x.root"):
                    ctx.sources.define_odoo_capture_selection(workspace.workspace_id,
                        dataset_name=model.replace(".", "_"), model=model, field_names=("name",),
                        include_archived=False, page_size=100, actor=actor)
                plans = ctx.queries.get_current_odoo_capture_selections(workspace.workspace_id)
                root_plan = next(plan for plan in plans if plan.model == "x.root")
                link = OdooDiscoveryLink("x.root", 987654321, "child_ids", "x.member", 123456789)
                failure = OdooSourceCaptureLinkedRecordsUnavailable(model="x.member", missing_members=(123456789,),
                    references=(("x.root", "child_ids", 1),), links=(link,))
                path = f"/workspaces/{workspace.workspace_id}/sources"
                form = {"csrf_token": self.csrf, "selection_id": plans[0].selection_id,
                        "selection_hash": odoo_capture_selection_set_hash(plans), "confirm_linked_relationships": "1"}
                calls = []
                def assess(prepared, _gateway):
                    calls.append(prepared)
                    if len(calls) == 1:
                        raise failure
                    requests = {req.model: req for req, _, _ in prepared.contexts}
                    self.assertEqual(requests["x.root"].approved_discovery_omissions, (link,))
                    return OdooCaptureSetAssessment(selection_hash=odoo_capture_selection_set_hash(prepared.selections),
                        items=tuple((selection, OdooCaptureAssessment(selection_hash=selection.content_hash,
                            matching_rows=1, maximum_rows=selection.max_rows, page_size=selection.page_size,
                            observed_at=datetime.now(timezone.utc))) for selection in prepared.selections))
                with (patch.object(ctx, "source_capture_factory", return_value=object()),
                      patch.object(ctx.odoo_source_capture, "assess_prepared", side_effect=assess)):
                    rejected = self._post(path + "/odoo-assessment", form)
                    self.assertEqual(rejected.status_code, 422, getattr(rejected, "context", {}).get("support_error"))
                    self.assertIn("Omit unavailable optional link and count again", rejected.text)
                    self.assertNotIn("987654321", rejected.text)
                    token = rejected.context["omission_review_token"]
                    accepted = self._post(path + "/odoo-omit-unavailable", {"csrf_token": self.csrf, "omission_review_token": token})
                    self.assertEqual(accepted.status_code, 200, getattr(accepted, "context", {}).get("support_error"))
                    self.assertIn("data-odoo-capture-assessment-dialog", accepted.text)
                    replay = self._post(path + "/odoo-omit-unavailable", {"csrf_token": self.csrf, "omission_review_token": token})
                    self.assertEqual(replay.status_code, 422)
                saved = ctx.queries.get_current_odoo_capture_selections(workspace.workspace_id)
                saved_root = next(plan for plan in saved if plan.model == "x.root")
                self.assertEqual(saved_root.version, root_plan.version + 1)
                self.assertEqual(saved_root.discovery_omission_count, 1)
                self.assertEqual(next(plan for plan in saved if plan.model == "x.member"), next(plan for plan in plans if plan.model == "x.member"))
                reopened = self.client.get(path)
                self.assertIn("1 reviewed optional link exception saved", reopened.text)
                self.assertEqual(ctx.odoo_source_capture.prepare_assessment(workspace.workspace_id, actor=actor).contexts[-1][0].approved_discovery_omissions, (link,))

    def test_stale_capture_policy_resumes_submitted_selection_and_keeps_filter(self):
        old_policies = {
            19: "sha256:0d9b5c80888cc22f40f6089a28e9da446735e75960d9f4d4879e5cc54dda94b0",
            20: "sha256:5ced3bda9d45d3afe8d359b763f9156273788a85289a2d59a5c56b8ef7bc9ad9",
        }
        for major, mode in product((19, 20), OdooConnectionMode):
            with self.subTest(major=major, mode=mode):
                workspace, schema, catalog = self._guided_relationship_capture_workspace(
                    odoo_major=major, connection_mode=mode,
                )
                ctx = self.app.state.context
                actor = resolve_local_actor(ctx)
                credential = store_target_credential(
                    ctx.secret_store, workspace, TargetCredentialRole.READ,
                    "test-read-key", persistent=False,
                )
                workspace, _ = self._save_company_relationship_scope(workspace, schema)
                owner = ctx.migration_workspaces.get(workspace.workspace_id, actor=actor)
                scope_hash = database_scope_hash(workspace.odoo_base_url, workspace.odoo_database)
                bindings = ctx.odoo_database_bindings.repository
                generation = bindings.current("impodo-local", scope_hash)
                bindings.bind(OdooDatabaseBinding(
                    workspace_id=workspace.workspace_id, project_id=owner.project_id,
                    organization_id=generation.organization_id, role=OdooDatabaseBindingRole.SOURCE,
                    scope_hash=scope_hash, generation_hash=generation.generation_hash,
                    actor=actor.identity, bound_at=datetime.now(timezone.utc), operation_id=str(uuid4()),
                ), expected_generation_hash=generation.generation_hash)
                root = next(model for model in schema.models if model.name == "x.root")
                choice = replace(root.fields[0], name="x_choice", label="Choice", type="selection",
                                 required=False, selection=(("first", "First"), ("second", "Second")))
                schema = replace(schema, read_credential_binding_hash=credential.binding_hash,
                    models=tuple(replace(model, fields=(*model.fields, choice)) if model.name == root.name else model
                                 for model in schema.models))
                catalog = replace(catalog, read_credential_binding_hash=credential.binding_hash)
                ctx.schema_workspace.schemas.save_odoo_schema_catalog(workspace.workspace_id, schema, actor=actor)
                plan = ctx.sources.define_odoo_capture_selection(
                    workspace.workspace_id, dataset_name="main_records", model="x.root",
                    field_names=("name", "x_choice"), include_archived=False, page_size=100,
                    filter_field="name", filter_value="test-filter", actor=actor,
                )
                stale_schema = replace(schema, policy_hash=old_policies[major], content_hash="sha256:" + "a" * 64)
                stale_catalog = replace(catalog, policy_hash=old_policies[major], content_hash="sha256:" + "b" * 64)
                stale_plan = replace(plan, policy_hash=stale_schema.policy_hash,
                    schema_scope_hash=stale_schema.content_hash, content_hash="", _calculate_content_hash=True)
                database = ctx.workspace_states.repository.workspace_directory(workspace.workspace_id) / "workspace-engine.duckdb"
                with duckdb.connect(str(database)) as connection:
                    connection.execute("UPDATE odoo_schema_catalog SET catalog_json = ?", [stale_schema.to_json()])
                    connection.execute("UPDATE odoo_model_catalog SET catalog_json = ?", [stale_catalog.to_json()])
                    connection.execute("UPDATE odoo_capture_selection_revision SET selection_json = ?, content_hash = ?", [stale_plan.to_json(), stale_plan.content_hash])
                url = f"/workspaces/{workspace.workspace_id}/sources"
                page = self.client.get(url)
                self.assertEqual(page.status_code, 200)
                self.assertIn("Continue selecting data", page.text)
                self.assertNotIn("Review the remaining capture-plan exceptions", page.text)
                self.assertNotIn("Save fields and continue", page.text)

                fingerprint = TargetFingerprint(
                    target_hash=schema.connection_target_hash,
                    connection_mode=mode.value, database=schema.database,
                    odoo_version=schema.odoo_version,
                    snapshot_timestamp="2026-12-04T12:00:00Z", module_versions={},
                )
                metadata_names = {field.name for field in fields(FieldMetadata)}
                metadata = MetadataSnapshot(fingerprint=fingerprint, models={
                    model.name: ModelMetadata(model=model.name, description=model.label, fields={
                        field.name: FieldMetadata(**{name: value for name, value in asdict(replace(field, selection=tuple(reversed(field.selection)))).items()
                                                    if name in metadata_names})
                        for field in model.fields
                    }) for model in schema.models
                })
                discovery = RecordSnapshot(
                    fingerprint=fingerprint,
                    records={"ir.model": tuple(TargetRecord(
                        model="ir.model", odoo_id=index,
                        values={"model": model.name, "name": model.label},
                    ) for index, model in enumerate(catalog.models, start=1))},
                    requested_fields={"ir.model": ("model", "name")},
                )
                with (
                    patch.object(ctx, "model_catalog_reader", return_value=discovery) as refresh_catalog,
                    patch.object(ctx, "schema_reader", return_value=metadata) as capture_schema,
                ):
                    if mode is OdooConnectionMode.LOCAL:
                        continued = self._post(f"{url}/odoo-continue", {"csrf_token": self.csrf})
                        self.assertEqual(continued.status_code, 303, getattr(continued, "context", {}).get("support_error") or getattr(continued, "context", {}).get("error"))
                    response = self._post(f"{url}/odoo-selection", {
                        "csrf_token": self.csrf, "dataset_name": "renamed_main_records",
                        "model": "x.root", "field_names": ["name", "x_choice"], "page_size": "10",
                    })
                self.assertEqual(response.status_code, 303, getattr(response, "context", {}).get("support_error") or getattr(response, "context", {}).get("error"))
                refresh_catalog.assert_called_once()
                capture_schema.assert_called_once()
                refreshed_schema = ctx.queries.get_odoo_schema_catalog(workspace.workspace_id)
                self.assertEqual(refreshed_schema.policy_hash, odoo_source_policy_hash(major))
                plans = ctx.queries.get_current_odoo_capture_selections(workspace.workspace_id)
                self.assertEqual({item.model for item in plans}, {"res.company", "x.root"})
                root = next(item for item in plans if item.model == "x.root")
                self.assertEqual(root.dataset_name, "renamed_main_records")
                self.assertEqual(root.page_size, 10)
                self.assertEqual(root.field_names, ("name", "x_choice"))
                self.assertEqual(root.policy_hash, odoo_source_policy_hash(major))
                self.assertEqual(root.schema_scope_hash, refreshed_schema.content_hash)
                self.assertEqual(root.selection_id, plan.selection_id)
                self.assertEqual(root.version, plan.version + 2)
                project = ctx.workspace_access.resolve(workspace.workspace_id, actor=actor, capability=Capability.SOURCE_SELECT)
                self.assertEqual(ctx.sources.capture_filters.read(project.project_id, root)[0].values, ("test-filter",))
                reopened = self.client.get(response.headers["location"])
                self.assertEqual(reopened.status_code, 200)
                self.assertIn("Count selected source records and continue", reopened.text)
                self.assertNotIn("Review the remaining capture-plan exceptions", reopened.text)

    def test_linked_data_retries_once_after_model_catalog_becomes_stale(self):
        workspace, schema, catalog = self._guided_relationship_capture_workspace(odoo_major=20)
        ctx = self.app.state.context
        actor = resolve_local_actor(ctx)
        stale = replace(catalog, content_hash="sha256:" + "b" * 64)
        ctx.schema_workspace.schemas.save_odoo_model_catalog(workspace.workspace_id, stale, actor=actor)

        async def prepare(_context, staged, discovered, *, actor):
            if discovered == stale:
                raise OdooModelCatalogRefreshRequired("Saved discovery is out of date")
            return replace(schema, models=tuple(
                model for model in schema.models if model.name in staged.intended_models
            ))

        async def refresh(_context, _workspace, *, actor):
            ctx.schema_workspace.schemas.save_odoo_model_catalog(workspace.workspace_id, catalog, actor=actor)
            return catalog

        capture = AsyncMock(side_effect=prepare)
        refresh_catalog = AsyncMock(side_effect=refresh)
        with (
            patch("impodo.web.routers.sources._open_incremental_related_schema_session", return_value=None),
            patch("impodo.web.routers.sources._prepare_related_schema_candidate", capture),
            patch("impodo.web.routers.sources.refresh_model_catalog", refresh_catalog),
        ):
            response = self._post(
                f"/workspaces/{workspace.workspace_id}/sources/odoo-related-data",
                {"csrf_token": self.csrf, "revision": str(workspace.revision)},
            )
        self.assertEqual(response.status_code, 303, getattr(response, "context", {}).get("support_error"))
        refresh_catalog.assert_awaited_once()
        self.assertEqual(capture.await_args_list[0].args[2], stale)
        self.assertTrue(all(call.args[2] == catalog for call in capture.await_args_list[1:]))
        self.assertEqual(
            {item.model for item in ctx.queries.get_current_odoo_capture_selections(workspace.workspace_id)},
            {"x.root", "res.company"},
        )

    def test_related_data_remote_read_failure_keeps_current_workspace_evidence(
        self,
    ) -> None:
        workspace_state, selected_schema, model_catalog = (
            self._guided_relationship_capture_workspace()
        )
        context = self.app.state.context
        workspace_state, _decisions = self._save_company_relationship_scope(
            workspace_state,
            selected_schema,
        )
        context.schema_workspace.schemas.save_odoo_schema_catalog(
            workspace_state.workspace_id,
            selected_schema,
            actor=resolve_local_actor(context),
        )
        context.sources.define_odoo_capture_selection(
            workspace_state.workspace_id,
            dataset_name="main_records",
            model="x.root",
            field_names=("name",),
            include_archived=False,
            page_size=100,
            actor=resolve_local_actor(context),
        )
        context.sources.define_odoo_capture_selection(
            workspace_state.workspace_id,
            dataset_name="companies",
            model="res.company",
            field_names=("name",),
            include_archived=False,
            page_size=100,
            linked_only=True,
            actor=resolve_local_actor(context),
        )
        before_state = context.queries.get(workspace_state.workspace_id)
        before_scope = context.queries.get_current_odoo_relationship_scope(
            workspace_state.workspace_id
        )
        before_schema = context.queries.get_odoo_schema_catalog(
            workspace_state.workspace_id
        )
        before_selections = context.queries.get_current_odoo_capture_selections(
            workspace_state.workspace_id
        )
        remote_failure = AsyncMock(
            side_effect=ConnectorTransportError(
                "Odoo JSON-2 fields_get read for x.root timed out after 3 attempts"
            )
        )

        with (
            patch.object(
                context.queries,
                "get_odoo_model_catalog",
                return_value=model_catalog,
            ),
            patch(
                "impodo.web.routers.sources._open_incremental_related_schema_session",
                return_value=None,
            ),
            patch(
                "impodo.web.routers.sources._prepare_related_schema_candidate",
                remote_failure,
            ),
        ):
            failed = self._post(
                f"/workspaces/{workspace_state.workspace_id}/sources/odoo-related-data",
                {
                    "csrf_token": self.csrf,
                    "revision": str(before_state.revision),
                    "related_actions": "res.company::CAPTURE_LINKED",
                },
            )

        after_state = context.queries.get(workspace_state.workspace_id)
        self.assertEqual(failed.status_code, 422, failed.text)
        self.assertIn(
            "Odoo JSON-2 fields_get read for x.root timed out after 3 attempts",
            failed.text,
        )
        self.assertEqual(after_state.revision, before_state.revision)
        self.assertEqual(after_state.intended_models, before_state.intended_models)
        self.assertEqual(
            context.queries.get_current_odoo_relationship_scope(
                workspace_state.workspace_id
            ),
            before_scope,
        )
        self.assertEqual(
            context.queries.get_odoo_schema_catalog(workspace_state.workspace_id),
            before_schema,
        )
        self.assertEqual(
            context.queries.get_current_odoo_capture_selections(
                workspace_state.workspace_id
            ),
            before_selections,
        )
        remote_failure.assert_awaited_once()

    def test_missing_schema_with_retained_roots_offers_same_project_rebuild(
        self,
    ) -> None:
        workspace_state, selected_schema, model_catalog = (
            self._guided_relationship_capture_workspace()
        )
        context = self.app.state.context
        workspace_state, _decisions = self._save_company_relationship_scope(
            workspace_state,
            selected_schema,
        )
        self.assertIsNone(
            context.queries.get_odoo_schema_catalog(workspace_state.workspace_id)
        )
        retained_scope = context.queries.get_current_odoo_relationship_scope(
            workspace_state.workspace_id
        )
        self.assertIsNotNone(retained_scope)
        self.assertEqual(retained_scope.root_models, ("x.root",))

        with patch.object(
            context.queries,
            "get_odoo_model_catalog",
            return_value=model_catalog,
        ):
            page = self.client.get(
                f"/workspaces/{workspace_state.workspace_id}/sources"
            )

        rebuild_action = (
            f'action="/workspaces/{workspace_state.workspace_id}'
            '/sources/odoo-related-data"'
        )
        self.assertEqual(page.status_code, 200)
        self.assertIn(rebuild_action, page.text)
        self.assertIn(
            f'name="revision" value="{workspace_state.revision}"',
            page.text,
        )
        self.assertIn("Rebuild", page.text)

    def test_relationship_conflict_shows_one_blank_exception_choice(self) -> None:
        workspace_state, schema = self._registered_remote_schema_workspace()
        shared_model = "x.shared"
        product_schema = replace(
            schema,
            models=(
                replace(
                    schema.models[0],
                    name="product.template",
                    label="Product",
                    fields=(
                        SchemaField(
                            name="shared_id",
                            label="Primary shared record",
                            type="many2one",
                            required=False,
                            readonly=False,
                            relation=shared_model,
                            relation_field=None,
                            selection=(),
                            related=False,
                            company_dependent=False,
                            exportable=True,
                        ),
                        SchemaField(
                            name="shared_ids",
                            label="Shared records",
                            type="one2many",
                            required=False,
                            readonly=False,
                            relation=shared_model,
                            relation_field="product_id",
                            selection=(),
                            related=False,
                            company_dependent=False,
                            exportable=True,
                        ),
                    ),
                ),
            ),
        )
        context = self.app.state.context
        model_catalog = SimpleNamespace(
            content_hash=context.queries.get_odoo_model_catalog(
                workspace_state.workspace_id
            ).content_hash,
            models=(
                SimpleNamespace(name="product.template", label="Products"),
                SimpleNamespace(name=shared_model, label="Shared records"),
            ),
        )

        with (
            patch.object(
                context.queries,
                "get_odoo_schema_catalog",
                return_value=product_schema,
            ),
            patch.object(
                context.queries,
                "get_odoo_model_catalog",
                return_value=model_catalog,
            ),
        ):
            page = self.client.get(
                f"/workspaces/{workspace_state.workspace_id}/sources"
            )
            rejected = self._post(
                f"/workspaces/{workspace_state.workspace_id}/sources/odoo-related-data",
                {
                    "csrf_token": self.csrf,
                    "revision": str(workspace_state.revision),
                },
            )

        self.assertEqual(page.status_code, 200)
        self.assertIn("1 relationship exception needs a decision", page.text)
        self.assertIn('id="relationship-exceptions"', page.text)
        self.assertEqual(
            page.text.count('aria-label="Relationship exception for Shared records"'),
            1,
        )
        self.assertIn(
            '<option value="" selected disabled>Choose a deliberate outcome</option>',
            page.text,
        )
        self.assertIn("Why Impodo needs your decision", page.text)
        self.assertIn(
            "<strong>Primary shared record</strong> on Product",
            page.text,
        )
        self.assertIn("&mdash; Keep linked value", page.text)
        self.assertIn("<strong>Shared records</strong> on Product", page.text)
        self.assertIn("&mdash; Do not include", page.text)
        self.assertNotIn(
            'aria-label="Relationship handling for Shared records"',
            page.text,
        )
        self.assertIn(
            '<details class="technical-details">\n'
            "            <summary>Advanced: inspect or change relationship handling</summary>",
            page.text,
        )
        self.assertNotIn(
            '<details class="technical-details" open>\n'
            "            <summary>Advanced: inspect or change relationship handling</summary>",
            page.text,
        )
        self.assertIn("data-linked-data-form", page.text)
        self.assertIn("data-linked-data-unsaved-notice", page.text)
        self.assertIn(
            "Save linked-data choices",
            page.text,
        )
        self.assertEqual(rejected.status_code, 422)

    def test_complete_root_only_review_prepares_capture_plan_automatically(
        self,
    ) -> None:
        workspace_state, schema = self._registered_remote_schema_workspace()
        context = self.app.state.context
        fields_by_name = {field.name: field for field in schema.models[0].fields}
        root_schema = replace(
            schema,
            models=(
                replace(
                    schema.models[0],
                    name="x.root",
                    label="Main records",
                    fields=(
                        replace(
                            fields_by_name["name"],
                            required=True,
                            readonly=False,
                            relation=None,
                            stored=True,
                            computed=False,
                            related=False,
                            company_dependent=False,
                            exportable=True,
                        ),
                        fields_by_name["write_date"],
                    ),
                    unique_constraints=(),
                ),
            ),
            content_hash="sha256:" + "7" * 64,
        )
        workspace_state = context.workspace_states.update_schema_scope(
            workspace_state.workspace_id,
            actor=resolve_local_actor(context),
            expected_revision=workspace_state.revision,
            permitted_models=("x.root",),
        )
        context.schema_workspace.schemas.save_odoo_schema_catalog(
            workspace_state.workspace_id,
            root_schema,
            actor=resolve_local_actor(context),
        )
        model_catalog = SimpleNamespace(
            content_hash=context.queries.get_odoo_model_catalog(
                workspace_state.workspace_id
            ).content_hash,
            models=(SimpleNamespace(name="x.root", label="Main records"),),
        )
        capture_schema = AsyncMock(return_value=root_schema)

        with (
            patch.object(
                context.queries,
                "get_odoo_schema_catalog",
                return_value=root_schema,
            ),
            patch.object(
                context.queries,
                "get_odoo_model_catalog",
                return_value=model_catalog,
            ),
            patch(
                "impodo.web.routers.sources._open_incremental_related_schema_session",
                return_value=None,
            ),
            patch(
                "impodo.web.routers.sources._prepare_related_schema_candidate",
                capture_schema,
            ),
        ):
            page = self.client.get(
                f"/workspaces/{workspace_state.workspace_id}/sources"
            )
            prepared = self._post(
                f"/workspaces/{workspace_state.workspace_id}/sources/odoo-related-data",
                {
                    "csrf_token": self.csrf,
                    "revision": str(workspace_state.revision),
                },
            )
            result = self.client.get(prepared.headers["location"])

        self.assertIn("Let Impodo prepare the capture plans", page.text)
        self.assertEqual(prepared.status_code, 303)
        self.assertEqual(
            prepared.headers["location"],
            f"/workspaces/{workspace_state.workspace_id}/sources#capture-next-action",
        )
        selections = context.queries.get_current_odoo_capture_selections(
            workspace_state.workspace_id
        )
        self.assertEqual(len(selections), 1)
        self.assertEqual(selections[0].model, "x.root")
        self.assertEqual(selections[0].field_names, ("name",))
        self.assertEqual(selections[0].capture_role.value, "ROOT")
        self.assertIn("Capture-plan setup is complete", result.text)
        self.assertIn("1 main record type selected", result.text)
        self.assertIn("Impodo will read all matching main records", result.text)
        self.assertIn("Edit Main records", result.text)
        capture_schema.assert_awaited_once()

    def test_linked_identity_publication_ignores_unreviewed_leaf_relationships(self):
        for major, mode in product((19, 20), OdooConnectionMode):
            with self.subTest(major=major, mode=mode):
                workspace_state, schema, model_catalog = (
                    self._guided_relationship_capture_workspace(
                        odoo_major=major, connection_mode=mode,
                    )
                )
                context = self.app.state.context
                credential = store_target_credential(
                    self.secrets, workspace_state, TargetCredentialRole.READ,
                    "fixture-read-key", persistent=False,
                )
                company = next(model for model in schema.models if model.name == "res.company")
                relation = next(field for field in schema.models[0].fields if field.name == "company_id")
                company = replace(
                    company,
                    fields=company.fields + tuple(
                        replace(relation, name=f"unreviewed_{index}", relation="x.root", required=False)
                        for index in range(51)
                    ),
                )
                schema = replace(
                    schema,
                    models=tuple(company if model.name == company.name else model for model in schema.models),
                    odoo_version=f"{major}.0",
                    policy_hash=odoo_source_policy_hash(major),
                    content_hash="sha256:" + "9" * 64,
                    read_credential_binding_hash=credential.binding_hash,
                )
                model_catalog = replace(
                    model_catalog,
                    odoo_version=f"{major}.0",
                    policy_hash=schema.policy_hash,
                    read_credential_binding_hash=credential.binding_hash,
                )
                context.schema_workspace.schemas.save_odoo_model_catalog(
                    workspace_state.workspace_id, model_catalog,
                    actor=resolve_local_actor(context),
                )
                with (
                    patch.object(context.queries, "get_odoo_schema_catalog", return_value=schema),
                    patch.object(context.queries, "get_odoo_model_catalog", return_value=model_catalog),
                    patch("impodo.web.routers.sources._open_incremental_related_schema_session", return_value=None),
                    patch("impodo.web.routers.sources._prepare_related_schema_candidate", AsyncMock(return_value=schema)),
                ):
                    prepared = self._post(
                        f"/workspaces/{workspace_state.workspace_id}/sources/odoo-related-data",
                        {"csrf_token": self.csrf, "revision": str(workspace_state.revision)},
                    )
                self.assertEqual(prepared.status_code, 303, prepared.text[-4000:])
                selections = context.queries.get_current_odoo_capture_selections(workspace_state.workspace_id)
                self.assertEqual({selection.model for selection in selections}, {"x.root", "res.company"})
                linked = next(selection for selection in selections if selection.model == "res.company")
                self.assertEqual(linked.capture_role.value, "LINKED_ONLY")
                self.assertEqual(linked.field_names, ("name",))
                scope = context.queries.get_current_odoo_relationship_scope(workspace_state.workspace_id)
                self.assertEqual(scope.root_models, ("x.root",))
                self.assertEqual(scope.reference_models, frozenset({"res.company"}))
                actual = plan_odoo_source_capture(
                    linked, schema,
                    reference_models=scope.reference_models,
                    leaf_models=scope.leaf_models,
                )
                self.assertEqual(actual.relationship_projection, ())
                with self.assertRaisesRegex(OdooSourceCaptureConfigurationError, "relationship projection"):
                    plan_odoo_source_capture(linked, schema)
                root = next(selection for selection in selections if selection.model == "x.root")
                saved = self._post(
                    f"/workspaces/{workspace_state.workspace_id}/sources/odoo-selection",
                    {"csrf_token": self.csrf, "dataset_name": root.dataset_name,
                     "model": root.model, "field_names": "name", "page_size": "100"},
                )
                self.assertEqual(saved.status_code, 303, saved.text[-1000:])
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as statements,
                ):
                    reopened = self.client.get(saved.headers["location"])
                self.assertEqual(reopened.status_code, 200)
                self.assertIn("1 main record type selected", reopened.text)
                self.assertIn("1 automatic linked-value support record type", reopened.text)
                self.assertNotIn("This capture plan needs review", reopened.text)
                self.assertIn("Count selected source records and continue", reopened.text)
                self.assertEqual(reopened.context["capture_plan_errors"], {})
                self.assertLessEqual(timings.connection_count, 4)
                self.assertLessEqual(timings.schema_check_count, 4)
                self.assertLessEqual(len(statements), 120)
                invalid_schema = replace(schema, models=tuple(
                    replace(model, fields=tuple(
                        replace(field, exportable=False) if field.name == "name" else field
                        for field in model.fields
                    )) if model.name == company.name else model
                    for model in schema.models
                ))
                with patch.object(
                    context.queries, "get_odoo_schema_catalog", return_value=invalid_schema,
                ):
                    invalid_page = self.client.get(
                        f"/workspaces/{workspace_state.workspace_id}/sources",
                    )
                self.assertIn("Review the saved capture plan for Companies", invalid_page.text)
                self.assertIn("not eligible", invalid_page.text)
                self.assertNotIn("Count selected source records and continue", invalid_page.text)
                self._count_and_submit_scoped_capture(workspace_state.workspace_id)

    def _count_and_submit_scoped_capture(self, workspace_id: str) -> None:
        """Exercise the real local admission surrounding synthetic Odoo counting."""
        context = self.app.state.context
        selections = context.queries.get_current_odoo_capture_selections(workspace_id)
        selection_hash = odoo_capture_selection_set_hash(selections)
        path = f"/workspaces/{workspace_id}/sources"
        gateway = object()

        def assess(prepared, actual_gateway):
            from impodo.adapters.duckdb.unit_of_work import _read_databases

            self.assertIs(actual_gateway, gateway)
            self.assertIsNone(getattr(_read_databases, "connections", None))
            requests = {request.model: request for request, _, _ in prepared.contexts}
            self.assertEqual(requests["res.company"].relationship_projection, ())
            self.assertEqual(
                tuple(field.name for field in requests["x.root"].relationship_projection),
                ("company_id",),
            )
            return OdooCaptureSetAssessment(
                selection_hash=selection_hash,
                items=tuple(
                    (selection, OdooCaptureAssessment(
                        selection_hash=selection.content_hash,
                        matching_rows=1,
                        maximum_rows=selection.max_rows,
                        page_size=selection.page_size,
                        observed_at=datetime.now(timezone.utc),
                    ))
                    for selection in prepared.selections
                ),
            )

        def enqueue(*args, **kwargs):
            from impodo.adapters.duckdb.unit_of_work import _read_databases

            self.assertIsNone(getattr(_read_databases, "connections", None))
            return SimpleNamespace(job_id="scoped-capture-job")

        form = {
            "csrf_token": self.csrf,
            "selection_id": selections[0].selection_id,
            "selection_hash": selection_hash,
        }
        with (
            patch.object(context, "source_capture_factory", return_value=gateway),
            patch.object(context.odoo_source_capture, "assess_prepared", side_effect=assess),
            patch.object(context.odoo_capture_jobs, "enqueue", side_effect=enqueue) as queued,
        ):
            with patch.object(context.odoo_source_capture, "assess_prepared", side_effect=OdooSourceCaptureLinkedRecordsUnavailable(
                model="res.company", missing_members=(9876543,),
                references=(("x.root", "company_id", 1),),
            )):
                unavailable = self._post(f"{path}/odoo-assessment", {**form, "confirm_linked_relationships": "1"})
            self.assertEqual(unavailable.status_code, 422)
            self.assertIn("Impodo could not read 1 linked record from Companies", unavailable.text)
            self.assertIn("Main records — Company (1 source record)", unavailable.text)
            self.assertIn('href="#related-data-scope">Review linked-data choices', unavailable.text)
            self.assertNotIn("9876543", unavailable.text)
            self.assertNotIn("data-odoo-capture-assessment-dialog", unavailable.text)
            queued.assert_not_called()
            self.assertEqual(context.queries.get_current_odoo_capture_selections(workspace_id), selections)
            assessed = self._post(
                f"{path}/odoo-assessment", {**form, "confirm_linked_relationships": "1"},
            )
            self.assertEqual(assessed.status_code, 200, assessed.text[-2000:])
            self.assertIn("data-odoo-capture-assessment-dialog", assessed.text)
            with (
                collect_duckdb_request_timings() as timings,
                count_duckdb_statements() as statements,
            ):
                started = self._post(
                    f"{path}/odoo-capture", {**form, "confirm_capture": "1"},
                )
            self.assertEqual(started.status_code, 303, started.text[-2000:])
            self.assertEqual(
                started.headers["location"], f"{path}/odoo-capture/scoped-capture-job",
            )
            queued.assert_called_once()
            self.assertLessEqual(timings.connection_count, 8)
            self.assertLessEqual(timings.schema_check_count, 8)
            self.assertLessEqual(len(statements), 160)
        self.assertEqual(
            context.queries.get_current_odoo_capture_selections(workspace_id),
            selections,
        )

    def test_saved_main_fields_do_not_claim_the_pending_relationship_review_is_complete(self):
        workspace_state, schema, _catalog = self._guided_relationship_capture_workspace()
        context = self.app.state.context
        root_schema = replace(schema, models=(schema.models[0],), content_hash="sha256:" + "8" * 64)
        context.schema_workspace.schemas.save_odoo_schema_catalog(
            workspace_state.workspace_id, root_schema, actor=resolve_local_actor(context),
        )
        context.sources.define_odoo_capture_selection(
            workspace_state.workspace_id, dataset_name="main_records", model="x.root",
            field_names=("name",), include_archived=True, page_size=100,
            actor=resolve_local_actor(context),
        )
        page = self.client.get(f"/workspaces/{workspace_state.workspace_id}/sources")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Main record fields are saved", page.text)
        self.assertNotIn("Capture-plan setup is complete", page.text)
        self.assertIn("Complete the related-data review first", page.text)

    def test_saved_capture_summary_separates_main_records_from_linked_support(
        self,
    ) -> None:
        workspace_state, selected_schema, model_catalog = (
            self._guided_relationship_capture_workspace()
        )
        context = self.app.state.context

        async def persist_selected_schema(
            _context, saved_state, _model_catalog, *, actor
        ):
            self.assertEqual(actor, resolve_local_actor(context))
            context.schema_workspace.schemas.save_odoo_schema_catalog(
                saved_state.workspace_id,
                selected_schema,
                actor=resolve_local_actor(context),
            )
            return selected_schema

        capture_schema = AsyncMock(side_effect=persist_selected_schema)

        with (
            patch.object(
                context.queries,
                "get_odoo_schema_catalog",
                return_value=selected_schema,
            ),
            patch.object(
                context.queries,
                "get_odoo_model_catalog",
                return_value=model_catalog,
            ),
            patch(
                "impodo.web.routers.sources._open_incremental_related_schema_session",
                return_value=None,
            ),
            patch(
                "impodo.web.routers.sources._prepare_related_schema_candidate",
                capture_schema,
            ),
        ):
            prepared = self._post(
                f"/workspaces/{workspace_state.workspace_id}/sources/odoo-related-data",
                {
                    "csrf_token": self.csrf,
                    "revision": str(workspace_state.revision),
                },
            )
            self.assertEqual(prepared.status_code, 303, prepared.text)
            result = self.client.get(prepared.headers["location"])

        selections = context.queries.get_current_odoo_capture_selections(
            workspace_state.workspace_id
        )
        self.assertEqual(
            {(item.model, item.capture_role.value) for item in selections},
            {
                ("x.root", "ROOT"),
                ("res.company", "LINKED_ONLY"),
            },
        )
        company = next(item for item in selections if item.model == "res.company")
        self.assertEqual(company.field_names, ("name",))
        self.assertIn("1 main record type selected", result.text)
        self.assertIn(
            "Impodo also prepared 1 automatic linked-value support record type",
            result.text,
        )
        self.assertIn(
            "Advanced: 1 automatic linked-value support record type",
            result.text,
        )
        self.assertIn("Companies · linked-value support", result.text)
        self.assertIn("Edit Main records", result.text)
        advanced_edit = result.text.index(
            "Advanced: edit automatic linked-value support"
        )
        company_edit = result.text.index("Edit Companies")
        self.assertLess(advanced_edit, company_edit)
        self.assertNotIn("2 Odoo capture plans", result.text)

    def test_exception_editor_shows_only_named_models_and_keeps_explicit_edits(
        self,
    ) -> None:
        workspace_state, selected_schema, model_catalog = (
            self._guided_relationship_capture_workspace(include_ambiguous_owner=True)
        )
        context = self.app.state.context

        async def persist_selected_schema(
            _context, saved_state, _model_catalog, *, actor
        ):
            self.assertEqual(actor, resolve_local_actor(context))
            context.schema_workspace.schemas.save_odoo_schema_catalog(
                saved_state.workspace_id,
                selected_schema,
                actor=resolve_local_actor(context),
            )
            return selected_schema

        capture_schema = AsyncMock(side_effect=persist_selected_schema)
        sources_url = f"/workspaces/{workspace_state.workspace_id}/sources"

        with (
            patch.object(
                context.queries,
                "get_odoo_schema_catalog",
                return_value=selected_schema,
            ),
            patch.object(
                context.queries,
                "get_odoo_model_catalog",
                return_value=model_catalog,
            ),
            patch(
                "impodo.web.routers.sources._open_incremental_related_schema_session",
                return_value=None,
            ),
            patch(
                "impodo.web.routers.sources._prepare_related_schema_candidate",
                capture_schema,
            ),
        ):
            prepared = self._post(
                f"{sources_url}/odoo-related-data",
                {
                    "csrf_token": self.csrf,
                    "revision": str(workspace_state.revision),
                    "related_actions": "x.owner::MATCH_EXISTING",
                },
            )
            self.assertEqual(prepared.status_code, 303, prepared.text)
            exception_page = self.client.get(prepared.headers["location"])
            explicit_page = self.client.get(
                f"{sources_url}?model=res.company&edit=1#capture-plan"
            )

            set_issue = GuidedOdooCapturePlanProposal(
                drafts=(),
                issues=(
                    GuidedOdooCapturePlanIssue(
                        code=GuidedOdooCaptureIssueCode.DATASET_LIMIT,
                        model=None,
                        model_label="Capture plan set",
                        reason="The automatic capture set needs one set-level decision.",
                    ),
                ),
                skipped_models=(),
            )
            with patch(
                "impodo.web.routers.sources.propose_guided_odoo_capture_plans",
                return_value=set_issue,
            ):
                set_issue_page = self.client.get(sources_url)

        self.assertIn("model=x.owner", prepared.headers["location"])
        owner_edit_url = "?model=x.owner&amp;edit=1#capture-plan"
        company_edit_url = "?model=res.company&amp;edit=1#capture-plan"
        root_edit_url = "?model=x.root&amp;edit=1#capture-plan"
        self.assertIn("This record type needs one decision", exception_page.text)
        self.assertIn("Your saved linked-data choices", exception_page.text)
        self.assertIn(
            "<strong>Owners:</strong> Use existing destination records only",
            exception_page.text,
        )
        self.assertIn("Your saved choice", exception_page.text)
        self.assertIn("data-capture-plan-form", exception_page.text)
        self.assertIn(owner_edit_url, exception_page.text)
        self.assertNotIn(company_edit_url, exception_page.text)
        self.assertNotIn(root_edit_url, exception_page.text)
        self.assertIn(
            "Advanced: linked-value support requiring review",
            exception_page.text,
        )

        self.assertIn(owner_edit_url, explicit_page.text)
        self.assertIn(company_edit_url, explicit_page.text)
        self.assertNotIn(root_edit_url, explicit_page.text)
        self.assertIn(
            'name="model" value="res.company"',
            explicit_page.text,
        )

        self.assertIn("1 capture-plan exception remains", set_issue_page.text)
        self.assertIn(
            "The automatic capture set needs one set-level decision",
            set_issue_page.text,
        )
        self.assertNotIn(
            'aria-label="Main Odoo record types"',
            set_issue_page.text,
        )
        self.assertNotIn(
            'aria-label="Linked-value support record types"',
            set_issue_page.text,
        )
        self.assertNotIn(
            f'action="{sources_url}/odoo-selection"',
            set_issue_page.text,
        )

        completed = self._post(
            f"{sources_url}/odoo-selection",
            {
                "csrf_token": self.csrf,
                "dataset_name": "owners",
                "model": "x.owner",
                "field_names": "name",
                "include_archived": "",
                "page_size": "100",
                "linked_only": "1",
            },
        )

        self.assertEqual(completed.status_code, 303, completed.text)
        self.assertEqual(
            completed.headers["location"],
            f"{sources_url}#capture-next-action",
        )
        selections = context.queries.get_current_odoo_capture_selections(
            workspace_state.workspace_id
        )
        self.assertEqual(
            {(item.model, item.capture_role.value) for item in selections},
            {
                ("res.company", "LINKED_ONLY"),
                ("x.owner", "LINKED_ONLY"),
                ("x.root", "ROOT"),
            },
        )

        root_resaved = self._post(
            f"{sources_url}/odoo-selection",
            {
                "csrf_token": self.csrf,
                "dataset_name": "odoo_x_root",
                "model": "x.root",
                "field_names": "name",
                "include_archived": "",
                "page_size": "100",
                "linked_only": "1",
            },
        )

        self.assertEqual(root_resaved.status_code, 303, root_resaved.text)
        root_selection = next(
            item
            for item in context.queries.get_current_odoo_capture_selections(
                workspace_state.workspace_id
            )
            if item.model == "x.root"
        )
        self.assertEqual(root_selection.capture_role.value, "ROOT")

    def test_recommended_supporting_model_defaults_to_linked_only(self) -> None:
        workspace_state, schema = self._registered_remote_schema_workspace()
        context = self.app.state.context
        workspace_state = context.workspace_states.update_schema_scope(
            workspace_state.workspace_id,
            actor=resolve_local_actor(context),
            expected_revision=workspace_state.revision,
            permitted_models=("product.category", "product.template"),
        )
        product = replace(
            schema.models[0],
            name="product.template",
            label="Products",
            fields=(
                *schema.models[0].fields,
                SchemaField(
                    name="categ_id",
                    label="Product Category",
                    type="many2one",
                    required=True,
                    readonly=False,
                    relation="product.category",
                    relation_field=None,
                    selection=(),
                    related=False,
                    company_dependent=False,
                    exportable=True,
                ),
            ),
        )
        category = replace(
            schema.models[0],
            name="product.category",
            label="Product Categories",
        )
        product_schema = replace(schema, models=(product, category))
        model_catalog = SimpleNamespace(
            content_hash=context.queries.get_odoo_model_catalog(
                workspace_state.workspace_id
            ).content_hash,
            models=(
                SimpleNamespace(
                    name="product.category",
                    label="Product Categories",
                ),
                SimpleNamespace(
                    name="product.template",
                    label="Products",
                ),
            ),
        )
        decisions = relationship_scope_decisions(
            propose_related_odoo_data(
                product_schema.models,
                include_selected=True,
            ),
            included_models={"product.category"},
        )
        relationship_scope = OdooRelationshipScope.create(
            scope_id=str(uuid4()),
            version=1,
            decisions=decisions,
            root_models=("product.template",),
            recorded_at=datetime.now(timezone.utc),
            recorded_by=resolve_local_actor(context).identity.display_name,
        )

        with (
            patch.object(
                context.queries,
                "get_odoo_schema_catalog",
                return_value=product_schema,
            ),
            patch.object(
                context.queries,
                "get_odoo_model_catalog",
                return_value=model_catalog,
            ),
            patch.object(
                context.queries,
                "get_current_odoo_relationship_scope",
                return_value=relationship_scope,
            ),
        ):
            page = self.client.get(
                f"/workspaces/{workspace_state.workspace_id}/sources"
                "?model=product.category&edit=1"
            )

        self.assertEqual(page.status_code, 200)
        self.assertIn('type="hidden" name="linked_only" value="1"', page.text)
        self.assertNotRegex(
            page.text,
            r'type="checkbox" name="linked_only"',
        )
        self.assertIn("Linked-value support", page.text)
        self.assertIn("Archived linked records are included", page.text)

    def test_completed_capture_action_is_inside_current_evidence(self) -> None:
        workspace_state, schema = self._registered_remote_schema_workspace()
        context = self.app.state.context
        credential = store_target_credential(
            self.secrets,
            workspace_state,
            TargetCredentialRole.READ,
            "read-secret",
            persistent=False,
        )
        schema = replace(
            schema,
            read_credential_binding_hash=credential.binding_hash,
        )
        context.schema_workspace.schemas.save_odoo_schema_catalog(
            workspace_state.workspace_id,
            schema,
            actor=resolve_local_actor(context),
        )

        with collect_duckdb_request_timings() as selection_timings:
            selected = self._post(
                f"/workspaces/{workspace_state.workspace_id}/sources/odoo-selection",
                {
                    "csrf_token": self.csrf,
                    "dataset_name": "odoo_contacts",
                    "model": schema.models[0].name,
                    "field_names": "name",
                    "include_archived": "",
                    "page_size": "100",
                },
            )

        self.assertEqual(selected.status_code, 303)
        self.assertLessEqual(selection_timings.connection_count, 8)
        page = self.client.get(selected.headers["location"])
        current_evidence = page.text.index("Current protected evidence")
        next_action = page.text.index("Capture plans complete")
        section_end = page.text.index("</section>", current_evidence)
        self.assertLess(current_evidence, next_action)
        self.assertLess(next_action, section_end)
        self.assertIn(
            'data-submitting-label="Counting selected source records in Odoo..."',
            page.text,
        )

    def test_linked_relationship_review_is_inside_current_evidence(self) -> None:
        workspace_state, schema = self._registered_remote_schema_workspace()
        context = self.app.state.context
        workspace_state = context.workspace_states.update_schema_scope(
            workspace_state.workspace_id,
            actor=resolve_local_actor(context),
            expected_revision=workspace_state.revision,
            permitted_models=("product.template", "product.category"),
        )
        base_model = schema.models[0]
        product = replace(
            base_model,
            name="product.template",
            label="Products",
            fields=(
                SchemaField(
                    name="name",
                    label="Product Name",
                    type="char",
                    required=True,
                    readonly=False,
                    relation=None,
                    relation_field=None,
                    selection=(),
                    stored=True,
                    related=False,
                    company_dependent=False,
                    searchable=True,
                    exportable=True,
                ),
                SchemaField(
                    name="write_date",
                    label="Last Updated",
                    type="datetime",
                    required=False,
                    readonly=True,
                    relation=None,
                    relation_field=None,
                    selection=(),
                    stored=True,
                    related=False,
                    company_dependent=False,
                    searchable=True,
                    sortable=True,
                    exportable=True,
                ),
                SchemaField(
                    name="categ_id",
                    label="Product Category",
                    type="many2one",
                    required=True,
                    readonly=False,
                    relation="product.category",
                    relation_field=None,
                    selection=(),
                    stored=True,
                    related=False,
                    company_dependent=False,
                    searchable=True,
                    exportable=True,
                ),
            ),
        )
        category = replace(
            base_model,
            name="product.category",
            label="Product Categories",
            fields=(
                SchemaField(
                    name="name",
                    label="Category Name",
                    type="char",
                    required=True,
                    readonly=False,
                    relation=None,
                    relation_field=None,
                    selection=(),
                    stored=True,
                    related=False,
                    company_dependent=False,
                    searchable=True,
                    exportable=True,
                ),
                SchemaField(
                    name="write_date",
                    label="Last Updated",
                    type="datetime",
                    required=False,
                    readonly=True,
                    relation=None,
                    relation_field=None,
                    selection=(),
                    stored=True,
                    related=False,
                    company_dependent=False,
                    searchable=True,
                    sortable=True,
                    exportable=True,
                ),
            ),
        )
        credential = store_target_credential(
            self.secrets,
            workspace_state,
            TargetCredentialRole.READ,
            "read-secret",
            persistent=False,
        )
        schema = replace(
            schema,
            models=(product, category),
            read_credential_binding_hash=credential.binding_hash,
        )
        context.schema_workspace.schemas.save_odoo_schema_catalog(
            workspace_state.workspace_id,
            schema,
            actor=resolve_local_actor(context),
        )
        current_state = context.queries.get(workspace_state.workspace_id)
        context.workspace_states.update_schema_scope(
            workspace_state.workspace_id,
            actor=resolve_local_actor(context),
            expected_revision=current_state.revision,
            permitted_models=current_state.intended_models,
            relationship_decisions=relationship_scope_decisions(
                propose_related_odoo_data(
                    schema.models,
                    include_selected=True,
                ),
                included_models={"product.category"},
            ),
            relationship_root_models=("product.template",),
            relationship_explicit_actions=(
                (
                    "product.category",
                    OdooRelationshipCaptureAction.CAPTURE_LINKED,
                ),
            ),
        )

        root = self._post(
            f"/workspaces/{workspace_state.workspace_id}/sources/odoo-selection",
            {
                "csrf_token": self.csrf,
                "dataset_name": "products",
                "model": "product.template",
                "field_names": "name",
                "include_archived": "",
                "page_size": "100",
            },
        )
        self.assertEqual(root.status_code, 303, root.text)
        linked = self._post(
            f"/workspaces/{workspace_state.workspace_id}/sources/odoo-selection",
            {
                "csrf_token": self.csrf,
                "dataset_name": "product_categories",
                "model": "product.category",
                "field_names": "name",
                "include_archived": "",
                "page_size": "100",
                "linked_only": "1",
            },
        )
        self.assertEqual(linked.status_code, 303, linked.text)

        page = self.client.get(linked.headers["location"])
        current_evidence = page.text.index("Current protected evidence")
        relationship_review = page.text.index(
            "Relationship fields used to find linked records"
        )
        next_action = page.text.index("Capture plans complete")
        section_end = page.text.index("</section>", current_evidence)
        self.assertLess(current_evidence, relationship_review)
        self.assertLess(relationship_review, next_action)
        self.assertLess(next_action, section_end)
        self.assertIn(
            "Products.Product Category (product.template.categ_id) refers to "
            "product.category",
            page.text,
        )
