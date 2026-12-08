"""Exercise retained hierarchy identifiers through complete offline restoration.

The native-shaped Product fixture reproduces the four-model save/export
failure, including the empty company reference. An unrelated custom
hierarchy uses the same path on both Odoo majors and connection modes.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.odoo_saved_source_company import (
    OdooSavedSourceCompanyRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.odoo.lookup_values import lookup_values_equal
from impodo.adapters.odoo_saved_data_package import (
    read_saved_odoo_package,
    write_saved_odoo_package,
)
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.application.odoo_saved_data_jobs import SavedOdooActionError
from impodo.domain.execution.odoo_readback import ReadbackRecord
from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.odoo.contracts import RecordSnapshot
from impodo.domain.odoo_database_binding import OdooDatabaseBindingRole
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    relationship_scope_decisions,
)
from impodo.domain.odoo_saved_data import SavedOdooRestoreProfile
from impodo.domain.odoo_source_capture import (
    OdooCaptureAccounting,
    OdooCapturePage,
    OdooCaptureRelationshipColumn,
    OdooCaptureValueColumn,
)
from impodo.domain.odoo_source_scope import propose_related_odoo_data
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import (
    OdooReadIdentity,
    OdooWriteIdentity,
    TargetRecord,
    target_identity_hash,
)
from impodo.domain.workspace.contracts import OdooModelSummary, SchemaModel
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import OdooConnectionMode
from impodo.web.app import create_local_app
from impodo.web.composition.database_bindings import review_database_binding
from impodo.web.composition.saved_odoo_data import saved_capture_access
from impodo.web.composition.target_readers import _read_schema
from impodo.web.target_credentials import TargetCredentialRole, store_target_credential
from tests.integration.web import test_saved_odoo_restore_flow as restore_fixture
from tests.integration.web.test_aliased_saved_restore_flow import _metadata
from tests.support.browser_scenarios import (
    ProjectSetupBrowserTestCase,
    ProjectWorkspaceBuilder,
    _browser_model_catalog,
    _BrowserOdooCaptureGateway,
)
from tests.support.database_probe import count_duckdb_statements
from tests.support.identity import resolve_local_actor


class _CapturePage:
    def __init__(self, request, now, records, *, discovery=False):
        rows = {
            identifier: values for identifier, values in records[request.model].items()
            if not request.member_ids or identifier in request.member_ids
        }
        ids = tuple(rows)
        relationship_fields = tuple(sorted((
            *request.relationship_projection,
            *(request.discovery_relationship_projection if discovery else ()),
        ), key=lambda item: item.name))
        self._page = OdooCapturePage(
            first_row_ordinal=1, odoo_ids=ids, write_dates=(now,) * len(ids),
            columns=tuple(
                OdooCaptureValueColumn(field.name, field.field_type, tuple(row[field.name] for row in rows.values()))
                for field in request.projection
            ),
            relationships=tuple(
                OdooCaptureRelationshipColumn(
                    field.name, field.kind, field.relation_model,
                    tuple(row.get(field.name, ()) for row in rows.values()),
                ) for field in relationship_fields
            ),
            response_bytes=100, normalized_bytes=50,
        ) if ids else None
        self.matching_rows = len(ids)
        self.accounting = OdooCaptureAccounting(
            high_water_id=max(ids, default=0), row_count=len(ids), page_count=int(bool(ids)),
            record_request_count=2 if ids else 0, response_bytes=100 if ids else 0,
            normalized_bytes=50 if ids else 0, capture_started_at=now,
            capture_finished_at=now + timedelta(seconds=1), consistency=request.consistency,
            target_instance_assurance=request.target_instance_assurance,
            consistency_limitation="Controlled exact fixture capture.", read_segment_count=int(bool(ids)),
        )

    def pages(self):
        return iter((self._page,)) if self._page is not None else iter(())


class _Gateway(_BrowserOdooCaptureGateway):
    def __init__(self, context, state, schema, metadata, records):
        super().__init__(state, schema)
        self.application_context = context
        self.metadata = metadata
        self.records = records

    def probe_identity(self, request, *, cancellation=None):
        schema = self.application_context.queries.get_odoo_schema_catalog(self.workspace_state.workspace_id)
        if schema is not None:
            self.schema = schema
            self.identity_context_hash = schema.read_context_hash
        return super().probe_identity(request, cancellation=cancellation)

    def probe_schema(self, request, context, *, cancellation=None):
        return self.metadata

    def open_capture(self, request, context, *, cancellation=None):
        return _CapturePage(request, self.now, self.records)

    def count_matching(self, request, context, *, limit, cancellation=None):
        return len(self.records[request.model])

    def scan_origins(self, request, context, *, cancellation=None, observe_page=None):
        page = _CapturePage(request, self.now, self.records, discovery=True)._page
        if page is None:
            return ()
        if observe_page:
            observe_page(page.row_count, page.response_bytes)
        return (page.origin_batch,)


class _Writer(restore_fixture._RestoreOdoo):
    def __init__(self, snapshot, scope, *, imports_external_ids, root):
        super().__init__(snapshot, scope, imports_external_ids=imports_external_ids)
        self.root = root

    def create_rows(self, model, values):
        if model != self.root:
            raise AssertionError("Restoration must never create hierarchy or other reference records")
        ids = tuple(range(1000, 1000 + len(values)))
        self.write_batches.append((model, tuple(dict(row) for row in values)))
        for identifier, row in zip(ids, values, strict=True):
            self.records[model, identifier] = {
                **({"type": "consu"} if self.root == "product.template" else {}),
                **self._odoo_values(row),
            }
        return ids

    @staticmethod
    def _odoo_values(values):
        result = {}
        for raw_field, value in values.items():
            field = raw_field.removesuffix("/.id")
            if field == "uom_ids":
                if raw_field.endswith("/.id"):
                    value = [int(identifier) for identifier in value.split(",") if identifier]
                elif isinstance(value, list):
                    if len(value) != 1 or value[0][:2] != [6, 0]:
                        raise AssertionError("Expected a reviewed many-to-many replacement")
                    value = list(value[0][2])
                elif value is None or value == "":
                    value = []
            elif raw_field.endswith("/.id"):
                value = int(value) if value else False
            elif field == "company_id" and value in (None, ""):
                value = False
            elif field in {"sequence", "x_number"}:
                value = int(value)
            elif field in {"product_qty", "x_quantity"}:
                value = float(value)
            result[field] = value
        return result

    def update_row(self, model, record_id, values):
        if model != self.root:
            raise AssertionError("Restoration must never update hierarchy or other reference records")
        super().update_row(model, record_id, self._odoo_values(values))

    def find_ids(self, model, domain):
        return tuple(
            identifier for (record_model, identifier), row in self.records.items()
            if record_model == model and all(
                lookup_values_equal(row.get(field, False), value)
                for field, operator, value in domain if operator == "="
            )
        )

    def read_ids(self, model, identifiers, fields):
        return tuple(
            ReadbackRecord(identifier, {field: self.records[model, identifier].get(field, False) for field in fields})
            for identifier in identifiers if (model, identifier) in self.records
        )


class SavedHierarchyArchiveFlowTests(ProjectSetupBrowserTestCase):
    def _fixture_schema(self, original, major, *, native, populated=False, direct=False):
        root, hierarchy, support, external = (
            ("product.template", "product.category", "uom.uom", "res.company")
            if native else ("x.scope_item", "x.scope_node", "x.scope_unit", "x.scope_zone")
        )
        parent, scope, related, unit = (
            ("parent_id", "company_id", "categ_id", "uom_id")
            if native else ("x_parent_id", "x_zone_id", "x_node_id", "x_unit_id")
        )
        fields = tuple(
            replace(field, stored=True, searchable=True, company_dependent=False, related=False, exportable=True)
            if field.name == "name" else field for field in original.fields
            if field.name in {"name", "write_date"}
        )
        name = next(field for field in fields if field.name == "name")
        base_rel = next(field for field in original.fields if field.name == "company_id")

        def rel(field, model, *, kind="many2one", required=False):
            return replace(
                base_rel, name=field, label=field, type=kind, relation=model, required=required,
                stored=True, computed=False, has_inverse=False, related=False, translated=False,
                company_dependent=False, searchable=True, exportable=True,
            )

        if direct:
            root, hierarchy, support, external = (
                ("mrp.bom.line", "mrp.bom", "product.product", "uom.uom")
                if native else ("x.item_line", "x.document", "x.material", "x.unit")
            )
            key, quantity, related, unit, material = (
                ("sequence", "product_qty", "bom_id", "product_uom_id", "product_id")
                if native else ("x_number", "x_quantity", "x_document_id", "x_unit_id", "x_material_id")
            )
            parent_key = "code" if native else "name"
            material_key = "default_code" if native else "name"
            audit = tuple(field for field in fields if field.name != "name")
            models = (
                SchemaModel(root, "Line", (
                    *audit,
                    replace(name, name=key, type="integer", label="Number", required=True),
                    replace(name, name=quantity, type="float", label="Quantity", required=True),
                    rel(related, hierarchy, required=True), rel(unit, external, required=True),
                    rel(material, support, required=True),
                )),
                SchemaModel(hierarchy, "Parent", (*audit, replace(name, name=parent_key))),
                SchemaModel(support, "Material", (*audit, replace(name, name=material_key))),
                SchemaModel(external, "Unit", (*audit, name)),
            )
            rows = {
                root: {
                    11: {key: 0, quantity: 3.5, related: (7,), material: (9,), unit: (30,)},
                    12: {key: 0, quantity: 4.5, related: (8,), material: (9,), unit: (30,)},
                },
                hierarchy: {7: {parent_key: "Parent A"}, 8: {parent_key: "Parent B"}},
                support: {9: {material_key: "Material M"}},
                external: {30: {"name": "Unit U"}},
            }
            return models, rows, key, (related,), (related, unit, material)

        key = "default_code" if native else "x_reference"
        category_path = native and major == 19
        models = (
            SchemaModel(root, "Item", (
                *fields, replace(name, name=key, label="Reference"), rel(related, hierarchy),
                rel(unit, support, required=True),
                *((
                    rel("company_id", external), rel("uom_ids", support, kind="many2many"),
                    replace(name, name="type", label="Product Type", type="selection", required=True,
                            selection=(("consu", "Goods"), ("service", "Service"))),
                ) if native else ()),
            )),
            SchemaModel(hierarchy, "Hierarchy", (
                *fields, rel(parent, hierarchy),
                *((replace(name, name="complete_name", label="Full path"),) if category_path else (rel(scope, external),)),
            )),
            SchemaModel(support, "Unit", (*fields, *((rel("relative_uom_id", support),) if native else ()))),
            SchemaModel(external, "External scope", fields),
        )
        rows = {
            root: {11: {key: "P001", "name": "Fictional item", related: (8 if not native else 7,), unit: (9,)}},
            hierarchy: {7: {"name": "Root"}},
            support: {9: {"name": "Fictional unit"}},
            external: {},
        }
        if not native:
            rows[hierarchy][8] = {"name": "Leaf", parent: (7,)}
        if populated:
            assert not native
            # Identical names and paths in two external providers; the
            # portable ancestry plus provider key must identify the South
            # leaf without carrying the original numeric Odoo ids.
            rows[hierarchy][7][scope] = (30,)
            rows[hierarchy][8][scope] = (30,)
            rows[hierarchy][17] = {"name": "Root", scope: (31,)}
            rows[hierarchy][18] = {"name": "Leaf", parent: (17,), scope: (31,)}
            rows[external] = {30: {"name": "North"}, 31: {"name": "South"}}
            rows[root][11][related] = (18,)
        if category_path:
            rows[hierarchy][7]["complete_name"] = "Root"
        return models, rows, key, (parent, scope), (related, unit)

    def _capture(self, major, mode, *, native, populated=False, direct=False):
        context = self.app.state.context
        actor = resolve_local_actor(context)
        ident = context.identity_resolver.resolve({"authenticated": True})
        state, schema = self._registered_odoo_schema_workspace(odoo_major=major, connection_mode=mode)
        catalog = context.schema_workspace.schemas.get_odoo_model_catalog(state.workspace_id)
        models, rows, key, scopes, links = self._fixture_schema(schema.models[0], major, native=native, populated=populated, direct=direct)
        root = models[0].name
        names = tuple(model.name for model in models)
        roots = (root,) if native or direct else tuple(sorted((root, names[1])))
        state = context.workspace_states.update_target(
            state.workspace_id, actor=actor, expected_revision=context.queries.get(state.workspace_id).revision,
            odoo_connection_mode=mode.value,
            odoo_base_url="http://127.0.0.1:9876" if mode is OdooConnectionMode.LOCAL else "https://fictional-source.example.test",
            odoo_database="impodo_src_fictional", intended_applications=(), intended_models=roots,
        )
        target_hash = target_identity_hash(
            connection_mode=mode.value, base_url=state.odoo_base_url, database=state.odoo_database,
        )
        company = OdooCompanySelection(target_hash, 1, "Fictional company")
        OdooSavedSourceCompanyRepository(context.sources.sources._database).set_source_company(
            state.workspace_id, company, actor=actor, expected_revision=context.queries.get(state.workspace_id).revision,
        )
        state = context.queries.get(state.workspace_id)
        schema = replace(
            schema, connection_mode=mode.value, database=state.odoo_database,
            connection_target_hash=target_hash, read_context_hash=company.context_hash, models=models,
        )
        decisions = relationship_scope_decisions(
            propose_related_odoo_data(schema.models, include_selected=True),
            actions_by_model={name: OdooRelationshipCaptureAction.MATCH_EXISTING for name in names[1:]},
        )
        catalog = replace(
            catalog, connection_mode=mode.value, database=state.odoo_database,
            connection_target_hash=target_hash, odoo_version=schema.odoo_version, policy_hash=schema.policy_hash,
            read_context_hash=company.context_hash,
            models=tuple(OdooModelSummary(name, name, ("base",), "base") for name in names),
        )
        context.schema_workspace.schemas.save_odoo_model_catalog(state.workspace_id, catalog, actor=actor)
        state = context.workspace_states.update_schema_scope(
            state.workspace_id, actor=actor, expected_revision=state.revision, permitted_models=names,
            relationship_decisions=decisions,
            relationship_explicit_actions=tuple((name, OdooRelationshipCaptureAction.MATCH_EXISTING) for name in names[1:]),
            relationship_root_models=roots, schema_catalog=schema,
            expected_model_catalog_content_hash=catalog.content_hash,
        )
        for name in names:
            response = self._post(
                f"/workspaces/{state.workspace_id}/sources/odoo-selection",
                {
                    "csrf_token": self.csrf, "dataset_name": name.replace(".", "_"), "model": name,
                    "field_names": (
                        [field.name for field in models[names.index(name)].fields if field.type in {"char", "integer", "float"}]
                        if direct else [key, "name"] if name == root
                        else ["name", "complete_name"] if native and major == 19 and name == names[1]
                        else "name"
                    ),
                    "include_archived": "1", "page_size": "10", "filter_field": key if name == root else "",
                    "filter_value": ("0" if direct else "P001") if name == root else "",
                    "linked_only": "" if name in roots else "1",
                },
            )
            self.assertEqual(response.status_code, 303, (name, response.context.get("error") if hasattr(response, "context") else response.text[:300]))
        review_database_binding(
            context, state, OdooDatabaseBindingRole.SOURCE, actor=actor,
            scope=ident.organization_scope, authorization_receipt=ident.authorization,
        )
        store_target_credential(context.secret_store, state, TargetCredentialRole.READ, "synthetic-key", persistent=False)
        metadata = _metadata(state, schema)
        schema = context.queries.get_odoo_schema_catalog(state.workspace_id)
        publication = context.odoo_capture_publication.publish(
            state.workspace_id, _Gateway(context, state, schema, metadata, rows), actor=actor,
        )
        context.data_version_source_projection.accept_odoo_capture(
            state.workspace_id, publication.source_selection, publication.source_snapshots, publication.manifests, actor=actor,
        )

        def factory(fresh, credential_owner):
            meta = _metadata(fresh, schema)
            model_catalog = replace(
                _browser_model_catalog(fresh), fingerprint=meta.fingerprint,
                records={"ir.model": tuple(
                    TargetRecord("ir.model", index + 1, {
                        "name": name, "model": name, "abstract": False, "transient": False,
                        "modules": "base", "state": "base",
                    }) for index, name in enumerate(names)
                )},
            )
            identity = OdooReadIdentity(
                target_hash=meta.fingerprint.target_hash, principal_hash=schema.read_principal_hash,
                permission_hash=schema.read_permission_hash, context_hash=company.context_hash,
                readable_models=tuple(sorted(names)), observed_at=datetime.now(UTC).isoformat(),
            )
            with (
                patch.object(context, "read_identity_probe", side_effect=lambda target, key, models: replace(identity, readable_models=models)),
                patch.object(context, "schema_reader", return_value=meta),
                patch.object(context, "model_catalog_reader", return_value=model_catalog),
                patch.object(context, "source_capture_factory", return_value=_Gateway(context, fresh, schema, meta, rows)),
            ):
                return saved_capture_access(
                    context, fresh, credential_owner, actor=actor,
                    scope=ident.organization_scope, authorization_receipt=ident.authorization,
                )

        saved = context.saved_odoo_data
        definition = saved.configure(
            state.workspace_id, actor=actor, label="Fictional saved hierarchy", source_company=company,
            all_fields=False, operation_id=str(uuid4()), access_factory=factory,
        )
        version = saved.refresh(
            definition.project_id, definition.saved_data_id, actor=actor,
            expected_revision=definition.revision, operation_id=str(uuid4()), access_factory=factory,
        )
        self.assertEqual(dict(version.row_counts), {name: len(values) for name, values in rows.items()})
        now = datetime.now(UTC)
        profile = SavedOdooRestoreProfile(
            str(uuid4()), definition.project_id, definition.saved_data_id, "Fictional destination", 1,
            mode.value, "http://127.0.0.1:9877" if mode is OdooConnectionMode.LOCAL else "https://fictional-target.example.test",
            "impodo_dst_fictional", "Fictional target", None,
            canonical_json({
                "keys": {
                    name: [
                        key if name == root
                        else "code" if native and direct and name == names[1]
                        else "default_code" if native and direct and name == names[2]
                        else "complete_name" if native and not direct and major == 19 and name == names[1]
                        else "name"
                    ] for name in names
                },
                "scopes": {root: list(scopes)} if direct else {} if native and major == 19 else {names[1]: list(scopes)},
                "rules": {},
                "defaults": {root: {"type": {"provider": "odoo_default", "value": None}}} if native and not direct else {},
            }),
            now, now,
        )
        profile = saved.repository.save_restore_profile(profile, expected_revision=None)
        return definition, version, schema, profile, names, rows, key, scopes, links

    def _destination(self, mode, schema, names, rows, key, scopes, links):
        context = self.app.state.context
        root, hierarchy, support, external = names
        if len(scopes) == 1:
            related, unit, material = links
            parent_key = "code" if root == "mrp.bom.line" else "name"
            material_key = "default_code" if root == "mrp.bom.line" else "name"
            quantity = "product_qty" if root == "mrp.bom.line" else "x_quantity"
            target = {
                (hierarchy, 701): {parent_key: "Parent A"},
                (hierarchy, 702): {parent_key: "Parent B"},
                (support, 901): {material_key: "Material M"},
                (external, 801): {"name": "Unit U"},
                (root, 600): {key: 0, quantity: 9.0, related: 701, unit: 801, material: 901},
            }
            expected_hierarchy = 702
        else:
            parent, scope = scopes
            target = {(hierarchy, 701): {"name": "Root", parent: False, scope: False}, (support, 901): {"name": "Fictional unit"}}
            if root == "product.template" and schema.odoo_version.startswith("19."):
                target[hierarchy, 701]["complete_name"] = "Root"
            expected_hierarchy = 701
            if len(rows[hierarchy]) > 1:
                target[hierarchy, 702] = {"name": "Leaf", parent: 701, scope: False}
                expected_hierarchy = 702
            if rows[external]:
                target[external, 801] = {"name": "North"}
                target[external, 802] = {"name": "South"}
                target[hierarchy, 701][scope] = 801
                target[hierarchy, 702][scope] = 801
                target[hierarchy, 711] = {"name": "Root", parent: False, scope: 802}
                target[hierarchy, 712] = {"name": "Leaf", parent: 711, scope: 802}
                expected_hierarchy = 712
        state = {"adapter": None, "writer_count": 0, "schema_reads": 0}
        expected_models = tuple(sorted(names))

        def metadata(workspace, _key):
            self.assertIsNotNone(workspace.saved_restore_generation_id, "No original source access")
            return replace(_metadata(workspace, schema), create_defaults={root: {"type": "consu"}}) if root == "product.template" else _metadata(workspace, schema)

        def read_schema(workspace, api_key):
            # Exercise the production metadata-reader admission, which
            # rejects an empty model selection. Only its live connector is
            # controlled. Include all saved support models, even empty ones.
            def read_models(models):
                self.assertEqual(models, expected_models)
                state["schema_reads"] += 1
                return metadata(workspace, api_key)

            with patch(
                "impodo.web.composition.target_readers._open_schema_read_session",
                return_value=SimpleNamespace(read_models=read_models),
            ):
                return _read_schema(workspace, api_key)

        def identity(workspace, api_key, models):
            self.assertIsNotNone(workspace.saved_restore_generation_id, "No original source access")
            self.assertEqual(tuple(models), expected_models)
            self.assertEqual(workspace.intended_models, expected_models)
            return OdooReadIdentity(
                target_hash=target_identity_hash(
                    connection_mode=mode.value, base_url=workspace.odoo_base_url, database=workspace.odoo_database,
                ),
                principal_hash="sha256:" + "1" * 64,
                permission_hash=content_hash("fictional hierarchy permission"),
                context_hash=workspace.odoo_company.context_hash,
                readable_models=tuple(sorted(models)), observed_at=datetime.now(UTC).isoformat(),
            )

        def match(workspace, api_key, _metadata_requests, record_requests):
            meta = metadata(workspace, api_key)
            requested = {}
            for request in record_requests:
                requested.setdefault(request.model, set()).update(request.fields)
            requested = {model: tuple(sorted(fields)) for model, fields in requested.items()}
            current = state["adapter"].records if state["adapter"] else target
            found = {
                model: tuple(TargetRecord(model, identifier, {
                    field: identifier if field == "id" else row.get(field, False) for field in fields
                }) for (record_model, identifier), row in current.items() if record_model == model)
                for model, fields in requested.items()
            }
            return meta, RecordSnapshot(meta.fingerprint, found, requested)

        def writer(workspace, _key, scope):
            current = context.queries.get(workspace.workspace_id)
            snapshot = context.transfer_execution.current_snapshot(
                current, context.queries.get_source_selection(current.workspace_id),
                context.queries.get_odoo_schema_catalog(current.workspace_id),
            )
            adapter = _Writer(snapshot, scope, imports_external_ids=mode is OdooConnectionMode.REMOTE, root=root)
            adapter.records.update({record: dict(values) for record, values in target.items()})
            state.update(adapter=adapter, writer_count=state["writer_count"] + 1)
            return adapter

        def write_identity(workspace, _key, scope):
            return OdooWriteIdentity(
                target_hash=target_identity_hash(
                    connection_mode=mode.value, base_url=workspace.odoo_base_url, database=workspace.odoo_database,
                ),
                principal_hash="sha256:" + "1" * 64, permission_hash=content_hash("fictional hierarchy permission"),
                context_hash=workspace.odoo_company.context_hash,
                readable_models=tuple(item.model for item in scope.models),
                writable_models=tuple(item.model for item in scope.models if item.write_fields),
                observed_at=datetime.now(UTC).isoformat(),
            )

        return state, target, expected_hierarchy, {
            "schema_reader": read_schema, "read_identity_probe": identity, "destination_match_reader": match,
            "write_executor_factory": writer, "write_identity_probe": write_identity,
            "readback_reader_factory": lambda *_args: state["adapter"],
        }

    def _roundtrip(self, major, mode, *, native, root, populated=False, direct=False):
        definition, version, schema, profile, names, rows, key, scopes, links = self._capture(major, mode, native=native, populated=populated, direct=direct)
        original = self.app
        context = original.state.context
        password = "fictional-portable-password"
        package = context.saved_odoo_archive.export_version(
            definition.project_id, definition.saved_data_id, version.version_number,
            destination=root / "hierarchy.impodo", password=password, actor=resolve_local_actor(context),
        )
        if native and not direct and major == 20 and mode is OdooConnectionMode.LOCAL:
            provenance = context.saved_odoo_archive.backend.provenance
            with (
                patch.object(provenance, "get_currents", wraps=provenance.get_currents) as manifests,
                collect_duckdb_request_timings() as timings,
                count_duckdb_statements() as statements,
            ):
                source_only = context.saved_odoo_archive.export_version(
                    definition.project_id, definition.saved_data_id, version.version_number,
                    destination=root / "source-only.impodo", password=password,
                    actor=resolve_local_actor(context), include_profiles=False,
                )
            self.assertLessEqual(manifests.call_count, 2)
            self.assertLessEqual(timings.connection_count, 6)
            self.assertLessEqual(timings.schema_check_count, 6)
            # Source-only streaming now retains exactly one local holder
            # proof; the remaining export work keeps its original ceiling.
            holder_inserts = sum(
                "INSERT INTO saved_odoo_read_holder" in statement
                for statement in statements
            )
            self.assertEqual(holder_inserts, 1)
            self.assertLessEqual(len(statements) - holder_inserts, 112)
            self.assertEqual(timings.lock_retry_count, 0)
            decoded = read_saved_odoo_package(source_only, root / "source-only", password=password)
            self.assertEqual(len(decoded.member_paths), 9)
            source = json.loads(decoded.path("metadata/source.json").read_bytes())
            self.assertEqual(source["restore_profiles"], [])
        independent = create_local_app(root / "independent", secret_store=MemorySecretStore())
        target_context = independent.state.context
        target_actor = resolve_local_actor(target_context)
        workspace = ProjectWorkspaceBuilder(target_context).create(
            name="Imported hierarchy", source_system="Odoo", source_mode="ODOO",
        )
        project_id = target_context.migration_workspaces.get(workspace.workspace_id, actor=target_actor).project_id
        archive, saved = target_context.saved_odoo_archive, target_context.saved_odoo_data
        with (
            patch.object(target_context, "read_identity_probe", side_effect=AssertionError("No source access")),
            patch.object(target_context, "schema_reader", side_effect=AssertionError("No source schema access")),
            patch.object(target_context, "source_capture_factory", side_effect=AssertionError("No source capture")),
        ):
            if native and not direct and major == 20 and mode is OdooConnectionMode.LOCAL:
                decoded = read_saved_odoo_package(package, root / "decoded", password=password)
                members = {name: member.read_bytes() for name, member in decoded.member_paths}
                meta = json.loads(members["metadata/source.json"])
                meta["restore_profiles"][0]["settings"]["scopes"][names[1]] = list(reversed(scopes))
                members["metadata/source.json"] = json.dumps(meta).encode()
                malformed = root / "reversed-scope.impodo"
                write_saved_odoo_package(malformed, members, password=password)
                before = target_context.data_versions.repository.list_data_versions(project_id)
                with self.assertRaisesRegex(WorkspaceError, "hierarchy scope is invalid"):
                    archive.import_version(project_id, malformed, password=password, actor=target_actor)
                self.assertEqual(target_context.data_versions.repository.list_data_versions(project_id), before)
            imported = archive.import_version(project_id, package, password=password, actor=target_actor)
        imported_version = saved.repository.get_version(project_id, imported.saved_data_id, 1)
        (imported_profile,) = saved.repository.list_restore_profiles(project_id, imported.saved_data_id)
        self.assertEqual(json.loads(imported_profile.settings_json), json.loads(profile.settings_json))
        self.assertIsNone(imported_profile.credential_workspace_id)
        self.app = independent
        try:
            state, target, expected_hierarchy, adapters = self._destination(mode, schema, names, rows, key, scopes, links)
            with patch.object(target_context, "source_capture_factory", side_effect=AssertionError("No original source")):
                if populated and major == 20 and mode is OdooConnectionMode.LOCAL:
                    # A duplicate external key invalidates scoped matching,
                    # even when a single matching child path is visible.
                    duplicate = (names[3], 803)
                    target[duplicate] = {"name": "South"}
                    try:
                        with self.assertRaisesRegex(WorkspaceError, "exactly one existing"):
                            restore_fixture.SavedOdooRestoreFlowTests._run(
                                self, imported, imported_version, imported_profile, adapters, check_only=True,
                            )
                        self.assertEqual(state["writer_count"], 0)
                    finally:
                        target.pop(duplicate)
                    # A failed destination check still remembers the reviewed
                    # profile/credential binding under the normal revision
                    # contract. Reopen that receipt before the corrected check.
                    imported_profile = saved.repository.get_restore_profile(
                        project_id, imported.saved_data_id, imported_profile.profile_id,
                    )
                checked = restore_fixture.SavedOdooRestoreFlowTests._run(
                    self, imported, imported_version, imported_profile, adapters, check_only=True,
                )
                self.assertFalse(checked.verified)
                self.assertEqual(checked.issues, ())
                self.assertEqual(state["writer_count"], 0)
                self.assertEqual(state["schema_reads"], 2 if populated and major == 20 and mode is OdooConnectionMode.LOCAL else 1)
                profile = saved.repository.get_restore_profile(project_id, imported.saved_data_id, checked.profile_id)
                try:
                    result = restore_fixture.SavedOdooRestoreFlowTests._run(self, imported, imported_version, profile, adapters)
                except SavedOdooActionError as error:
                    workspace_id = error.redirect_url.split("/")[2]
                    verification = target_context.reconciliation.current(workspace_id)
                    detail = target_context.reconciliation.current_detail(workspace_id, actor=target_actor)
                    self.fail(f"{error}: {verification!r}; detail={detail!r}; records={state['adapter'].records!r}")
                self.assertTrue(result.verified, result.issues)
                current = state["adapter"].records
                self.assertEqual(len(current), len(target) + 1)
                if direct:
                    self.assertEqual({record: current[record] for record in target if record[0] != names[0]}, {record: values for record, values in target.items() if record[0] != names[0]})
                    items = sorted((row for (model, _), row in current.items() if model == names[0]), key=lambda row: row[links[0]])
                    self.assertEqual(tuple(row[key] for row in items), (0, 0))
                    self.assertTrue(all(type(row[key]) is int for row in items))
                    self.assertEqual(tuple(row[links[0]] for row in items), (701, expected_hierarchy))
                    self.assertEqual(tuple(row[links[1]] for row in items), (801, 801))
                    self.assertEqual(tuple(row[links[2]] for row in items), (901, 901))
                    quantity = "product_qty" if native else "x_quantity"
                    self.assertEqual(tuple(row[quantity] for row in items), (3.5, 4.5))
                else:
                    self.assertEqual({record: current[record] for record in target}, target)
                    item, = (row for (model, _), row in current.items() if model == names[0])
                    self.assertEqual(item[key], "P001")
                    self.assertEqual(item[links[0]], expected_hierarchy)
                    self.assertEqual(item[links[1]], 901)
                    if native:
                        self.assertEqual(item["type"], "consu")
                target.clear()
                target.update({record: dict(values) for record, values in current.items()})
                profile = saved.repository.get_restore_profile(project_id, imported.saved_data_id, result.profile_id)
                repeat = restore_fixture.SavedOdooRestoreFlowTests._run(self, imported, imported_version, profile, adapters)
                self.assertTrue(repeat.verified, repeat.issues)
                self.assertEqual(state["adapter"].records, target)
        finally:
            self.app = original

    def test_native_four_model_product_archive_restore_and_repeat(self):
        for major in (19, 20):
            for mode in (OdooConnectionMode.LOCAL, OdooConnectionMode.REMOTE):
                with self.subTest(major=major, mode=mode), TemporaryDirectory() as directory:
                    self._roundtrip(major, mode, native=True, root=Path(directory))

    def test_custom_recursive_hierarchy_archive_restore_and_repeat(self):
        for major in (19, 20):
            for mode in (OdooConnectionMode.LOCAL, OdooConnectionMode.REMOTE):
                with self.subTest(major=major, mode=mode), TemporaryDirectory() as directory:
                    self._roundtrip(major, mode, native=False, root=Path(directory))

    def test_custom_populated_external_scope_reference_archive_restore_and_repeat(self):
        for major in (19, 20):
            for mode in (OdooConnectionMode.LOCAL, OdooConnectionMode.REMOTE):
                with self.subTest(major=major, mode=mode), TemporaryDirectory() as directory:
                    self._roundtrip(major, mode, native=False, populated=True, root=Path(directory))

    def test_native_bom_line_and_custom_integer_archive_restore_and_repeat(self):
        # The broader controlled compiler fixture covers every major/mode for
        # both model shapes. These independently imported, persisted Parquet
        # cases exercise each major, mode and native/custom shape once.
        for major, mode, native in ((20, OdooConnectionMode.LOCAL, True), (19, OdooConnectionMode.REMOTE, False)):
            with self.subTest(major=major, mode=mode, native=native), TemporaryDirectory() as directory:
                self._roundtrip(major, mode, native=native, root=Path(directory), direct=True)
