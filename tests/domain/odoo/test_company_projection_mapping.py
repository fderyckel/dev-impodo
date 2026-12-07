"""Verify the protected mapping between accepted and destination company views."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from impodo.domain.odoo.company import (
    OdooCompanySelection,
    odoo_company_context_hash,
)
from impodo.domain.odoo.company_mapping import (
    OdooCompanyMappingPair,
    OdooReviewedCompanyMapping,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_transfer import (
    OdooCompanyHierarchyEntry,
    OdooCompanyTransferAccess,
    OdooCompanyTransferScopeError,
    OdooVerifiedCompanyChoice,
)
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import ActorIdentity
from impodo.domain.shared.models import OdooReadIdentity, ProtectedOdooReadContext
from tests.domain.odoo import test_company_source_projection as projection_fixtures

_STAMP = datetime(2026, 10, 1, 10, tzinfo=UTC)
_PAIRS = {3: 4, 7: 8, 9: 10}


def _destination_choice(major, selected_ids):
    target = content_hash("fictional-destination")
    entries = (
        OdooCompanyHierarchyEntry(
            OdooCompanySelection(target, 4, "New North"), None, 4
        ),
        OdooCompanyHierarchyEntry(
            OdooCompanySelection(target, 8, "New South"), None, 8
        ),
        OdooCompanyHierarchyEntry(OdooCompanySelection(target, 10, "New Branch"), 4, 4),
    )

    def access(ids):
        return OdooCompanyTransferAccess(
            major,
            OdooReadIdentity(
                target,
                content_hash("destination-principal"),
                content_hash("destination-company-permissions"),
                odoo_company_context_hash(ids[0], ids),
                ("res.company",),
                _STAMP.isoformat(),
            ),
            ProtectedOdooReadContext(ids[0], ids),
            tuple(entry for entry in entries if entry.company.company_id in ids),
        )

    return OdooVerifiedCompanyChoice(
        content_hash("destination-database"),
        access((8, 4, 10)),
        access(selected_ids),
    )


def _fixture(major, selected_ids=(7, 3, 9)):
    scope = projection_fixtures._scope(major, selected_ids)
    model = projection_fixtures._binding(
        scope, "x_fictional.item", (("name", "char", "SHARED"),), (), None, ()
    )
    choice = _destination_choice(
        major, tuple(_PAIRS[source_id] for source_id in selected_ids)
    )
    binding = OdooDatabaseBinding(
        str(uuid4()),
        scope.project_id,
        "fictional_organization",
        OdooDatabaseBindingRole.DESTINATION,
        choice.database_scope_hash,
        content_hash("destination-generation"),
        ActorIdentity("local", "operator", "Operator"),
        _STAMP,
        str(uuid4()),
    )
    mapping = OdooReviewedCompanyMapping(
        scope,
        binding,
        choice,
        tuple(
            OdooCompanyMappingPair(source_id, _PAIRS[source_id])
            for source_id in reversed(selected_ids)
        ),
    )
    projected_mapping = CompanyProjectionMapping(
        scope,
        model.source_package_hash,
        model.acceptance_request_hash,
        mapping,
        binding,
        choice,
        source_scope_hash=scope.content_hash,
    )
    return model, projected_mapping


def _read_identity(context, models=("x_fictional.item",)):
    return OdooReadIdentity(
        context.destination_company.target_hash,
        context.destination_principal_hash,
        content_hash("destination-business-permissions"),
        context.destination_context_hash,
        models,
        _STAMP.isoformat(),
    )


class CompanyProjectionMappingTests(unittest.TestCase):
    def test_explicit_context_mapping_preserves_source_order_and_root_ancestry(self):
        for major in (19, 20):
            with self.subTest(major=major):
                model, mapping = _fixture(major)
                mapping.require_model(model)
                self.assertEqual(
                    tuple(
                        (
                            context.source.company_id,
                            context.source.root_company_id,
                            context.destination_company.company_id,
                            context.destination_root_company_id,
                        )
                        for context in mapping.contexts
                    ),
                    ((7, 7, 8, 8), (3, 3, 4, 4), (9, 3, 10, 4)),
                )
                for source_context, mapped in zip(
                    model.contexts, mapping.contexts, strict=True
                ):
                    self.assertIs(
                        mapping.context_for(source_context.context_hash), mapped
                    )
                    self.assertEqual(source_context, mapped.source)
                    self.assertEqual(mapped.odoo_major, major)
                    self.assertEqual(
                        mapped.destination_context_hash,
                        odoo_company_context_hash(
                            mapped.destination_company.company_id,
                            (mapped.destination_company.company_id,),
                        ),
                    )
                    self.assertNotIn("New ", repr(mapped))
                self.assertNotIn("New ", repr(mapping))

    def test_branch_only_mapping_never_widens_access_to_unselected_root(self):
        for major in (19, 20):
            with self.subTest(major=major):
                model, mapping = _fixture(major, (9,))
                mapping.require_model(model)
                context = mapping.context_for(model.contexts[0].context_hash)
                self.assertEqual(
                    context.destination_company.context, {"allowed_company_ids": [10]}
                )
                self.assertEqual(context.destination_root_company_id, 4)
                with self.assertRaisesRegex(
                    OdooCompanyTransferScopeError, "outside.*reviewed mapping"
                ):
                    mapping.context_for(odoo_company_context_hash(3, (3,)))
                identity = _read_identity(context)
                context.require_read_identity(identity, ("x_fictional.item",))
                for outside in (
                    odoo_company_context_hash(4, (4,)),
                    odoo_company_context_hash(10, (10, 4)),
                ):
                    with self.assertRaisesRegex(
                        OdooCompanyTransferScopeError, "reviewed company"
                    ):
                        context.require_read_identity(
                            replace(identity, context_hash=outside),
                            ("x_fictional.item",),
                        )

    def test_receipt_hash_scope_and_exact_binding_fence(self):
        for major in (19, 20):
            with self.subTest(major=major):
                model, mapping = _fixture(major)
                binding = mapping.destination_binding
                choice = mapping.destination_choice

                # Repeat company probes can differ only in observed time.
                def refreshed(access):
                    return replace(
                        access,
                        identity=replace(
                            access.identity,
                            observed_at=(_STAMP + timedelta(seconds=1)).isoformat(),
                        ),
                    )

                fresh_choice = replace(
                    choice,
                    discovery=refreshed(choice.discovery),
                    selected=refreshed(choice.selected),
                )
                mapping.require_current(binding, fresh_choice)
                self.assertEqual(
                    replace(mapping, destination_choice=fresh_choice).content_hash,
                    mapping.content_hash,
                )
                for bad_binding in (
                    replace(binding, generation_hash=content_hash("reset")),
                    replace(binding, workspace_id=str(uuid4())),
                    replace(binding, operation_id=str(uuid4())),
                ):
                    with self.assertRaises(OdooCompanyTransferScopeError):
                        mapping.require_current(bad_binding, choice)
                    with self.assertRaises(OdooCompanyTransferScopeError):
                        replace(mapping, destination_binding=bad_binding)

                with self.assertRaisesRegex(
                    OdooCompanyTransferScopeError, "exact accepted source scope"
                ):
                    replace(mapping, source_scope_hash=content_hash("other-scope"))

                for other_model in (
                    replace(model, source_package_hash=content_hash("other-package")),
                    replace(
                        model, acceptance_request_hash=content_hash("other-request")
                    ),
                ):
                    with self.assertRaisesRegex(
                        OdooCompanyTransferScopeError, "accepted company mapping"
                    ):
                        mapping.require_model(other_model)

                other_model, _ = _fixture(major)
                with self.assertRaisesRegex(
                    OdooCompanyTransferScopeError, "accepted company mapping"
                ):
                    mapping.require_model(other_model)

                changed = content_hash("destination-groups-changed")
                changed_choice = replace(
                    choice,
                    discovery=replace(
                        choice.discovery,
                        identity=replace(
                            choice.discovery.identity, permission_hash=changed
                        ),
                    ),
                    selected=replace(
                        choice.selected,
                        identity=replace(
                            choice.selected.identity, permission_hash=changed
                        ),
                    ),
                )
                with self.assertRaisesRegex(
                    OdooCompanyTransferScopeError, "mapping changed"
                ):
                    mapping.require_current(binding, changed_choice)

    def test_model_read_identity_checks_exact_set_principal_and_permission_change(self):
        for major in (19, 20):
            with self.subTest(major=major):
                _, mapping = _fixture(major)
                context = mapping.contexts[0]
                models = ("x_fictional.item", "x_fictional.parent")
                identity = _read_identity(context, models)
                self.assertNotEqual(
                    identity.permission_hash,
                    mapping.destination_choice.selected.identity.permission_hash,
                )
                context.require_read_identity(identity, tuple(reversed(models)))
                context.require_read_identity(
                    replace(
                        identity,
                        observed_at=(_STAMP + timedelta(seconds=1)).isoformat(),
                    ),
                    models,
                    previous=identity,
                )
                for invalid in (
                    replace(identity, target_hash=content_hash("other-target")),
                    replace(identity, principal_hash=content_hash("other-principal")),
                    replace(identity, readable_models=("x_fictional.parent",)),
                    replace(identity, readable_models=("res.company", *models)),
                    replace(
                        identity,
                        context_hash=mapping.contexts[1].destination_context_hash,
                    ),
                ):
                    with self.assertRaises(OdooCompanyTransferScopeError):
                        context.require_read_identity(invalid, models)
                with self.assertRaises(MigrationFoundationError):
                    context.require_read_identity(
                        replace(identity, permission_hash="not-a-hash"), models
                    )
                with self.assertRaisesRegex(
                    OdooCompanyTransferScopeError, "access changed"
                ):
                    context.require_read_identity(
                        replace(identity, permission_hash=content_hash("changed")),
                        models,
                        previous=identity,
                    )
                for invalid_models in ((), (models[0], models[0])):
                    with self.assertRaises(OdooCompanyTransferScopeError):
                        context.require_read_identity(identity, invalid_models)
