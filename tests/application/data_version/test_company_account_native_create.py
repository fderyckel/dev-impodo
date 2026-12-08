"""Verify the non-executable native shared-account continuation capability."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product

from impodo.application.data_version.company_account_native_create import (
    prepare_company_account_create,
)
from impodo.application.data_version.company_group_operation_evidence import (
    CompanyOperationLogicalRow,
)
from impodo.application.data_version.company_group_operation_ownership import (
    CompanyGroupOperationOwnershipCandidate,
    _logical_owner,
)
from impodo.application.data_version.company_group_order_review import (
    CompanyGroupOrderCandidate,
)
from impodo.domain.odoo.company import odoo_company_context_hash
from impodo.domain.odoo.company_destination_impact_review import (
    CompanyDestinationImpactReviewer,
)
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityDecision,
    CompanyContextIdentityStatus,
    CompanyLogicalIdentityDecision,
)
from impodo.domain.odoo.company_group_membership_review import (
    review_company_source_membership,
)
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewStatus,
    CompanyReviewEffectAction,
    review_company_logical_decision,
)
from impodo.domain.odoo.company_group_source_review import review_company_source_values
from impodo.domain.odoo.company_group_value_review import (
    CompanyScalarComparisonStatus,
    compare_company_logical_values,
)
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyObservation,
)
from impodo.domain.odoo.company_source_projection import CompanyLogicalRecord
from impodo.domain.odoo.company_transfer import OdooCompanyTransferScopeError
from impodo.domain.odoo.contracts import MetadataSnapshot
from impodo.domain.serialization import content_hash
from impodo.domain.shared.models import FieldMetadata, ModelMetadata, TargetFingerprint
from tests.domain.odoo import test_company_projection_mapping as mapping_fixtures
from tests.domain.odoo import test_company_source_projection as source_fixtures

_EXTERNAL = "impodo_1234567890ab.account_account_0123456789abcdef01234567"
_OWNER_HASH = content_hash("checked ownership")
_PROJECTION_HASH = content_hash("checked projection")
_MODEL = "account.account"
_MAPPING = "account.code.mapping"


def _field(name, kind, **overrides):
    return FieldMetadata(
        name,
        kind,
        **{"stored": True, "company_dependent": False, "exportable": True, **overrides},
    )


def _metadata(mapping, major, mode):
    account = ModelMetadata(
        _MODEL,
        "Account",
        {
            "name": _field("name", "char", translated=True, required=True),
            "account_type": _field(
                "account_type",
                "selection",
                required=True,
                selection=(("expense", "Expenses"), ("asset_cash", "Bank")),
            ),
            "code": _field("code", "char", stored=False, searchable=True),
            "code_store": _field("code_store", "char", company_dependent=True),
            "company_ids": _field("company_ids", "many2many", relation="res.company"),
            "code_mapping_ids": _field(
                "code_mapping_ids",
                "one2many",
                relation=_MAPPING,
                relation_field="account_id",
            ),
        },
    )
    virtual = ModelMetadata(
        _MAPPING,
        "Virtual account mapping",
        {
            "account_id": _field(
                "account_id", "many2one", relation=_MODEL, stored=False, readonly=True
            ),
            "company_id": _field(
                "company_id", "many2one", relation="res.company", stored=False
            ),
            "code": _field(
                "code", "char", stored=False, has_inverse=True, computed=True
            ),
        },
    )
    choice = mapping.destination_choice.selected
    identity = replace(
        choice.identity,
        context_hash=odoo_company_context_hash(8, (8, 4)),
        readable_models=tuple(sorted((_MODEL, _MAPPING, "res.company"))),
    )
    snapshot = MetadataSnapshot(
        TargetFingerprint(
            choice.identity.target_hash,
            mode,
            "fictional",
            f"{major}.0",
            identity.observed_at,
        ),
        {_MODEL: account, _MAPPING: virtual},
    )
    return snapshot, identity


def _logical_account(
    mapping,
    *,
    kind="expense",
    north="400100",
    branch="400100",
    south="600100",
    membership=(3, 7),
    extra=False,
    observed=(3, 7, 9),
):
    record = OdooCapturedCompanyRecord(
        987654321,
        source_fixtures._STAMP,
        (("account_type", kind), ("active", True), ("name", "Private account name"))
        if extra
        else (("account_type", kind), ("name", "Private account name")),
        (("company_ids", membership),),
        tuple(
            OdooCompanyObservation(
                company,
                (("code", code),),
                (("company_ids", (company,) if company in membership else ()),),
            )
            for company, code in ((7, south), (3, north), (9, branch))
            if company in observed
            and company
            in mapping.source_scope.choice.selected.context.allowed_company_ids
        ),
    )
    scalars = (
        ("account_type", "selection", "SHARED"),
        *((("active", "boolean", "SHARED"),) if extra else ()),
        ("code", "char", "ROOT_COMPANY"),
        ("name", "char", "SHARED"),
    )
    model = source_fixtures._binding(
        mapping.source_scope,
        _MODEL,
        scalars,
        (("company_ids", "many2many", "res.company", None),),
        "company_ids",
        (record,),
    )
    return CompanyLogicalRecord(model, 1, record)


def _owner(logical, mapping):
    identity = CompanyLogicalIdentityDecision(
        logical.origin,
        tuple(
            CompanyContextIdentityDecision(key, CompanyContextIdentityStatus.MISSING)
            for key in logical.visible_contexts
        ),
    )
    review = compare_company_logical_values(
        identity,
        review_company_source_values(logical, mapping),
        review_company_source_membership(logical, mapping),
        {},
        CompanyDestinationImpactReviewer(mapping),
    )
    decision = review_company_logical_decision(review, "transfer")
    key = content_hash(
        (
            1,
            _PROJECTION_HASH,
            mapping.content_hash,
            logical.model.manifest.dataset_id,
            1,
        )
    )
    return _logical_owner(CompanyOperationLogicalRow(key, identity, decision))


class CompanyAccountNativeCreateTests(unittest.TestCase):
    def _fixture(self, major, mode):
        _, mapping = mapping_fixtures._fixture(major)
        owner = _owner(_logical_account(mapping), mapping)
        self.assertIsNotNone(owner)
        assert owner is not None
        metadata, identity = _metadata(mapping, major, mode)
        return owner, mapping, metadata, identity

    def _ownership(self, owner, mapping):
        return CompanyGroupOperationOwnershipCandidate(
            _PROJECTION_HASH,
            mapping.content_hash,
            content_hash("review"),
            (),
            CompanyGroupOrderCandidate(_PROJECTION_HASH, mapping.content_hash, ()),
            ((owner.origin.model.manifest.dataset_id, (owner,)),),
            (),
            (),
            _OWNER_HASH,
        )

    def _prepare(self, owner, mapping, metadata, identity, **changes):
        return prepare_company_account_create(
            owner,
            mapping,
            **{
                "metadata": metadata,
                "read_identity": identity,
                "ownership": self._ownership(owner, mapping),
                "proposed_external_id": _EXTERNAL,
                **changes,
            },
        )

    def test_exact_native_continuation_preparation_both_majors_and_modes(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                owner, mapping, metadata, identity = self._fixture(major, mode)
                prepared = self._prepare(owner, mapping, metadata, identity)
                self.assertEqual(prepared.model, _MODEL)
                self.assertEqual(prepared.method, "load")
                self.assertEqual(
                    prepared.native_payload(),
                    {
                        "fields": [
                            "id",
                            "name",
                            "account_type",
                            "company_ids/.id",
                            "code_mapping_ids/company_id/.id",
                            "code_mapping_ids/code",
                        ],
                        "data": [
                            [
                                _EXTERNAL,
                                "Private account name",
                                "expense",
                                "8,4",
                                "8",
                                "600100",
                            ],
                            ["", "", "", "", "4", "400100"],
                        ],
                        "context": {
                            "allowed_company_ids": [8, 4],
                            "active_test": False,
                            "import_file": True,
                        },
                    },
                )
                self.assertEqual(prepared.candidate.logical_record_count, 1)
                self.assertEqual(prepared.candidate.membership_count, 2)
                self.assertEqual(prepared.candidate.odoo_major, major)
                self.assertEqual(
                    prepared.candidate.operation_ownership_hash, _OWNER_HASH
                )
                self.assertEqual(prepared.candidate.owner_key, owner.owner_key)
                self.assertEqual(
                    prepared.candidate.native_intent_hash,
                    content_hash(prepared.native_payload()),
                )
                self.assertEqual(
                    prepared, self._prepare(owner, mapping, metadata, identity)
                )
                for value in ("Private account name", "600100", _EXTERNAL):
                    self.assertNotIn(value, repr(prepared))
                    self.assertNotIn(value, repr(prepared.candidate))
                changed = replace(prepared, _company_ids=(4, 8))
                with self.assertRaises(OdooCompanyTransferScopeError):
                    changed.native_payload()

    def test_metadata_and_context_drift_abort_before_request_intent(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            owner, mapping, metadata, identity = self._fixture(major, mode)
            model = metadata.models[_MODEL]
            virtual = metadata.models[_MAPPING]
            for changed_metadata in (
                replace(metadata, complete=False),
                replace(metadata, content_hash=content_hash("unrelated metadata")),
                replace(
                    metadata,
                    fingerprint=replace(
                        metadata.fingerprint, target_hash=content_hash("other")
                    ),
                ),
                replace(
                    metadata,
                    fingerprint=replace(
                        metadata.fingerprint, odoo_version=f"{39 - major}.0"
                    ),
                ),
                replace(metadata, models={_MODEL: model}),
                replace(
                    metadata,
                    models={
                        **metadata.models,
                        _MODEL: replace(
                            model,
                            fields={
                                **model.fields,
                                "code_store": replace(
                                    model.fields["code_store"],
                                    company_dependent=False,
                                ),
                            },
                        ),
                    },
                ),
                replace(
                    metadata,
                    models={
                        **metadata.models,
                        _MODEL: replace(
                            model,
                            fields={
                                **model.fields,
                                "code_mapping_ids": replace(
                                    model.fields["code_mapping_ids"],
                                    relation_field="other_id",
                                ),
                            },
                        ),
                    },
                ),
                replace(
                    metadata,
                    models={
                        **metadata.models,
                        _MAPPING: replace(
                            virtual,
                            fields={
                                **virtual.fields,
                                "company_id": replace(
                                    virtual.fields["company_id"],
                                    relation="res.partner",
                                ),
                            },
                        ),
                    },
                ),
                replace(
                    metadata,
                    models={
                        **metadata.models,
                        _MAPPING: replace(
                            virtual,
                            fields={
                                **virtual.fields,
                                "code": replace(
                                    virtual.fields["code"],
                                    has_inverse=False,
                                ),
                            },
                        ),
                    },
                ),
            ):
                with (
                    self.subTest(major=major, mode=mode),
                    self.assertRaises(OdooCompanyTransferScopeError),
                ):
                    self._prepare(owner, mapping, changed_metadata, identity)
            for changed_identity in (
                replace(
                    identity, context_hash=odoo_company_context_hash(8, (8, 4, 10))
                ),
                replace(identity, context_hash=odoo_company_context_hash(4, (4, 8))),
                replace(identity, principal_hash=content_hash("different principal")),
                replace(identity, readable_models=(_MODEL,)),
            ):
                with (
                    self.subTest(major=major, mode=mode),
                    self.assertRaises(OdooCompanyTransferScopeError),
                ):
                    self._prepare(owner, mapping, metadata, changed_identity)

    def test_only_complete_explicit_root_memberships_and_effects_are_prepared(self):
        for major in (19, 20):
            owner, mapping, metadata, identity = self._fixture(major, "LOCAL")
            for changed in (
                replace(owner, status=CompanyLogicalReviewStatus.UPDATE_CANDIDATE),
                replace(owner, destination_record_id=7),
                replace(owner, create_membership_ids=None),
                replace(owner, create_membership_ids=(4, 8, 10)),
                replace(owner, create_membership_ids=(4, 8, 99)),
                replace(owner, effects=owner.effects[:-1]),
                replace(owner, effects=(*owner.effects, owner.effects[0])),
                replace(owner, source_context_hashes=owner.source_context_hashes[1:]),
                replace(
                    owner,
                    effects=(
                        replace(
                            owner.effects[0],
                            action=CompanyReviewEffectAction.KEEP_DESTINATION,
                        ),
                        *owner.effects[1:],
                    ),
                ),
                replace(
                    owner,
                    effects=(
                        replace(
                            owner.effects[0],
                            comparison=replace(
                                owner.effects[0].comparison,
                                comparisons=(
                                    replace(
                                        owner.effects[0].comparison.comparisons[0],
                                        status=CompanyScalarComparisonStatus.DIFFERENT,
                                    ),
                                ),
                            ),
                        ),
                        *owner.effects[1:],
                    ),
                ),
            ):
                with (
                    self.subTest(major=major),
                    self.assertRaises(OdooCompanyTransferScopeError),
                ):
                    self._prepare(changed, mapping, metadata, identity)
            for scenario in (
                _logical_account(mapping, south=""),
                _logical_account(mapping, branch="600999"),
                _logical_account(mapping, membership=(3, 7, 99)),
            ):
                with self.subTest(major=major):
                    self.assertIsNone(_owner(scenario, mapping))
            for scenario in (
                _logical_account(mapping, membership=(3, 7, 9)),
                _logical_account(mapping, kind="asset_cash"),
                _logical_account(mapping, extra=True),
                _logical_account(mapping, south="*invalid code"),
            ):
                with self.subTest(major=major, scenario=scenario):
                    other = _owner(scenario, mapping)
                    assert other is not None
                    with self.assertRaises(OdooCompanyTransferScopeError):
                        self._prepare(other, mapping, metadata, identity)
            with self.assertRaises(OdooCompanyTransferScopeError):
                self._prepare(
                    owner,
                    mapping,
                    metadata,
                    identity,
                    proposed_external_id="base.existing_account",
                )

    def test_unselected_visible_branch_blocks_root_impact_candidate(self):
        _, mapping = mapping_fixtures._fixture(20, (7, 3))
        owner = _owner(_logical_account(mapping), mapping)
        assert owner is not None
        metadata, identity = _metadata(mapping, 20, "REMOTE")
        with self.assertRaisesRegex(OdooCompanyTransferScopeError, "root impact"):
            self._prepare(owner, mapping, metadata, identity)
        _, mapping = mapping_fixtures._fixture(20)
        owner = _owner(_logical_account(mapping, observed=(3, 7)), mapping)
        assert owner is not None
        metadata, identity = _metadata(mapping, 20, "REMOTE")
        with self.assertRaisesRegex(OdooCompanyTransferScopeError, "root impact"):
            self._prepare(owner, mapping, metadata, identity)

    def test_native_candidate_requires_the_exact_protected_owner_and_read_authority(
        self,
    ):
        owner, mapping, metadata, identity = self._fixture(19, "LOCAL")
        ownership = self._ownership(owner, mapping)
        for changed in (
            replace(ownership, models=()),
            replace(ownership, projection_hash=content_hash("other projection")),
            replace(ownership, mapping_hash=content_hash("other mapping")),
            replace(
                ownership,
                models=(
                    (
                        owner.origin.model.manifest.dataset_id,
                        (replace(owner, decision_hash=content_hash("other decision")),),
                    ),
                ),
            ),
        ):
            with self.assertRaises(OdooCompanyTransferScopeError):
                self._prepare(owner, mapping, metadata, identity, ownership=changed)
        first = self._prepare(owner, mapping, metadata, identity).candidate
        refreshed = replace(
            identity, permission_hash=content_hash("other read permissions")
        )
        second = self._prepare(owner, mapping, metadata, refreshed).candidate
        self.assertNotEqual(first, second)
        self.assertEqual(
            second.destination_read_permission_hash, refreshed.permission_hash
        )

    def test_unrelated_shared_owner_remains_generic_not_native_account(self):
        for major in (19, 20):
            model, mapping = mapping_fixtures._fixture(major)
            record = OdooCapturedCompanyRecord(
                77,
                source_fixtures._STAMP,
                (("name", "Other model"),),
                (),
                tuple(OdooCompanyObservation(company, (), ()) for company in (7, 3, 9)),
            )
            model = source_fixtures._binding(
                mapping.source_scope,
                model.manifest.model,
                model.manifest.scalar_rules,
                (),
                None,
                (record,),
            )
            logical = CompanyLogicalRecord(model, 1, record)
            owner = _owner(logical, mapping)
            assert owner is not None
            self.assertEqual(owner.status, CompanyLogicalReviewStatus.CREATE_CANDIDATE)
            self.assertIsNone(owner.create_membership_ids)
            metadata, identity = _metadata(mapping, major, "LOCAL")
            with self.assertRaises(OdooCompanyTransferScopeError):
                self._prepare(owner, mapping, metadata, identity)


if __name__ == "__main__":
    unittest.main()
