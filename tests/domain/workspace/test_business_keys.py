from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from impodo.domain.odoo_capture import (
    OdooCaptureFilterPolicy,
    OdooCaptureRole,
    OdooCaptureSelection,
)
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    relationship_expansion_suggestions_for_decisions,
    relationship_scope_decisions,
)
from impodo.domain.odoo_source_capture import plan_odoo_source_capture
from impodo.domain.odoo_source_policy import odoo_source_policy_hash
from impodo.domain.odoo_source_scope import (
    RelatedDataDefaultAction,
    propose_related_odoo_data,
    recommended_related_data_action,
)
from impodo.domain.schema.governance import (
    BusinessKeyDefinition,
    BusinessKeyStatus,
    SchemaGovernance,
)
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    UniqueConstraintMetadata,
)
from impodo.domain.workspace.business_keys import (
    BusinessKeyRecommendationBasis,
    BusinessKeyRecommendationOutcome,
    assess_business_key_recommendation,
    governed_transfer_identity,
    governed_transfer_identity_shape_problem,
    recommend_business_key,
)
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SchemaField,
    SchemaModel,
    SchemaOrigin,
)
from impodo.domain.workspace.reference_keys import standard_reference_key


class BusinessKeyRecommendationTests(unittest.TestCase):
    def test_only_reviewed_standard_reference_keys_are_available_without_capture(
        self,
    ) -> None:
        country = standard_reference_key("res.country")

        self.assertIsNotNone(country)
        self.assertEqual(country.key_fields, ("code",))
        self.assertEqual(country.display_field, "name")
        self.assertEqual(country.field_contract("code").field_type, "char")
        self.assertTrue(country.field_contract("code").required)
        self.assertFalse(country.field_contract("code").readonly)
        language = standard_reference_key("res.lang")
        currency = standard_reference_key("res.currency")
        self.assertIsNotNone(language)
        self.assertIsNotNone(currency)
        self.assertEqual(language.key_fields, ("code",))
        self.assertEqual(currency.key_fields, ("name",))
        self.assertIsNone(standard_reference_key("product.product"))

    def test_custom_unique_constraint_becomes_simple_labelled_recommendation(self) -> None:
        model = _model(
            "x.asset",
            (
                _field("code", "Asset Code", required=True),
                _field(
                    "company_id",
                    "Company",
                    field_type="many2one",
                    relation="res.company",
                    required=True,
                ),
            ),
            constraints=(
                UniqueConstraintMetadata(
                    name="x_asset_code_company_uniq",
                    definition="UNIQUE(code, company_id)",
                ),
            ),
        )

        recommendation = recommend_business_key(model)

        self.assertIsNotNone(recommendation)
        self.assertEqual(recommendation.key_fields, ("code",))
        self.assertEqual(recommendation.scope_fields, ("company_id",))
        self.assertEqual(
            recommendation.technical_summary,
            "Asset Code (code), within Company (company_id)",
        )
        self.assertEqual(recommendation.evidence, "Enforced by Odoo")

    def test_ambiguous_constraints_do_not_guess_for_custom_model(self) -> None:
        model = _model(
            "x.asset",
            (
                _field("code", "Asset Code", required=True),
                _field("serial", "Serial Number", required=True),
            ),
            constraints=(
                UniqueConstraintMetadata("code_uniq", "unique(code)"),
                UniqueConstraintMetadata("serial_uniq", "unique(serial)"),
            ),
        )

        self.assertIsNone(recommend_business_key(model))
        assessment = assess_business_key_recommendation(model)
        self.assertEqual(
            assessment.outcome,
            BusinessKeyRecommendationOutcome.MULTIPLE_CANDIDATES,
        )
        self.assertEqual(
            tuple(item.key_fields for item in assessment.alternatives),
            (("code",), ("serial",)),
        )

    def test_nullable_unique_constraint_carries_plain_warning(self) -> None:
        model = _model(
            "x.asset",
            (_field("serial", "Serial Number", required=False),),
            constraints=(
                UniqueConstraintMetadata("serial_uniq", "unique(serial)"),
            ),
        )

        recommendation = recommend_business_key(model)

        self.assertEqual(
            recommendation.evidence,
            "Enforced by Odoo when populated",
        )
        self.assertIn("blank values", recommendation.warning)

    def test_expression_constraint_is_not_treated_as_a_field_rule(self) -> None:
        model = _model(
            "x.asset",
            (_field("code", "Asset Code", required=True),),
            constraints=(
                UniqueConstraintMetadata("lower_code_uniq", "unique(lower(code))"),
            ),
        )

        self.assertIsNone(recommend_business_key(model))

    def test_product_convention_is_explicitly_not_uniqueness_proof(self) -> None:
        model = _model(
            "product.template",
            (_field("default_code", "Internal Reference"),),
        )

        recommendation = recommend_business_key(model)

        self.assertEqual(recommendation.evidence, "Common Odoo convention")
        self.assertIn("duplicate", recommendation.warning)
        self.assertIn("multi-variant", recommendation.warning)

    def test_partner_uses_reviewed_reference_instead_of_name_guess(self) -> None:
        model = _model(
            "res.partner",
            (
                _field("ref", "Reference"),
                _field("name", "Name", required=True),
            ),
        )

        recommendation = recommend_business_key(model)

        self.assertEqual(recommendation.key_fields, ("ref",))
        self.assertEqual(recommendation.scope_fields, ())
        self.assertEqual(
            recommendation.basis,
            BusinessKeyRecommendationBasis.CURATED_CONVENTION,
        )
        self.assertIn("duplicate", recommendation.warning)

    def test_bom_line_is_suggested_within_its_parent_bom(self) -> None:
        model = _model(
            "mrp.bom.line",
            (
                _field("sequence", "Sequence", field_type="integer"),
                _field(
                    "bom_id",
                    "Parent BoM",
                    field_type="many2one",
                    relation="mrp.bom",
                ),
                _field(
                    "product_id",
                    "Component",
                    field_type="many2one",
                    relation="product.product",
                ),
            ),
        )

        recommendation = recommend_business_key(model)

        self.assertEqual(recommendation.key_fields, ("sequence",))
        self.assertEqual(recommendation.scope_fields, ("bom_id",))
        self.assertIn("parent bill of materials", recommendation.reason)

    def test_work_center_usage_is_suggested_within_its_parent_bom(self) -> None:
        model = _model(
            "mrp.routing.workcenter",
            (
                _field("name", "Operation"),
                _field(
                    "bom_id",
                    "Bill of Material",
                    field_type="many2one",
                    relation="mrp.bom",
                ),
            ),
        )

        recommendation = recommend_business_key(model)

        self.assertEqual(recommendation.key_fields, ("name",))
        self.assertEqual(recommendation.scope_fields, ("bom_id",))
        self.assertEqual(
            recommendation.technical_summary,
            "Operation (name), within Bill of Material (bom_id)",
        )

    def test_parent_scoped_suggestion_requires_the_expected_relation(self) -> None:
        model = _model(
            "mrp.routing.workcenter",
            (
                _field("name", "Operation"),
                _field(
                    "bom_id",
                    "Wrong parent",
                    field_type="many2one",
                    relation="x.other",
                ),
            ),
        )

        self.assertIsNone(recommend_business_key(model))

    def test_representative_odoo_models_have_reviewed_compatible_rules(self) -> None:
        cases = (
            ("res.country", (_field("code", "Code"),), ("code",), ()),
            ("res.lang", (_field("code", "Code"),), ("code",), ()),
            ("res.currency", (_field("name", "Code"),), ("name",), ()),
            ("res.partner", (_field("ref", "Reference"),), ("ref",), ()),
            ("res.company", (_field("name", "Name"),), ("name",), ()),
            (
                "product.template",
                (_field("default_code", "Internal Reference"),),
                ("default_code",),
                (),
            ),
            (
                "product.product",
                (_field("default_code", "Internal Reference"),),
                ("default_code",),
                (),
            ),
            (
                "product.category",
                (
                    _field("name", "Name"),
                    _field(
                        "parent_id",
                        "Parent Category",
                        field_type="many2one",
                        relation="product.category",
                    ),
                ),
                ("name",),
                ("parent_id",),
            ),
            (
                "uom.uom",
                (
                    _field("name", "Name"),
                    _field(
                        "category_id",
                        "Category",
                        field_type="many2one",
                        relation="uom.category",
                    ),
                ),
                ("name",),
                ("category_id",),
            ),
            ("mrp.bom", (_field("code", "Reference"),), ("code",), ()),
            (
                "mrp.bom.line",
                (
                    _field("sequence", "Sequence", field_type="integer"),
                    _field(
                        "bom_id",
                        "Parent BoM",
                        field_type="many2one",
                        relation="mrp.bom",
                    ),
                ),
                ("sequence",),
                ("bom_id",),
            ),
            (
                "mrp.routing.workcenter",
                (
                    _field("name", "Operation"),
                    _field(
                        "bom_id",
                        "Bill of Material",
                        field_type="many2one",
                        relation="mrp.bom",
                    ),
                ),
                ("name",),
                ("bom_id",),
            ),
        )

        for model_name, fields, key_fields, scope_fields in cases:
            with self.subTest(model=model_name):
                recommendation = recommend_business_key(
                    _model(model_name, fields)
                )
                self.assertIsNotNone(recommendation)
                self.assertEqual(recommendation.key_fields, key_fields)
                self.assertEqual(recommendation.scope_fields, scope_fields)

    def test_native_product_category_recommendation_uses_verified_company_metadata(self) -> None:
        for major in (19, 20):
            with self.subTest(major=major):
                category = _native_category_model(major)
                recommendation = recommend_business_key(category)
                self.assertIsNotNone(recommendation)
                self.assertEqual(recommendation.key_fields, ("name",))
                self.assertEqual(
                    recommendation.scope_fields,
                    ("parent_id",) if major == 19 else ("parent_id", "company_id"),
                )
                self.assertIn("complete category path", recommendation.warning)
                related = propose_related_odoo_data((category,), include_selected=True)
                company = tuple(item for item in related if item.field_name == "company_id")
                if major == 20:
                    self.assertEqual(len(company), 1)
                    self.assertTrue(company[0].identity_scope)
                    self.assertEqual(company[0].relation_model, "res.company")
                else:
                    self.assertEqual(company, ())

    def test_mandatory_transfer_profiles_contain_only_qualified_native_compatibility_rules(self) -> None:
        for major in (19, 20):
            category = _native_category_model(major)
            target = ModelMetadata(category.name, category.label, {
                field.name: FieldMetadata(
                    field.name, field.type, field.label, field.required, field.readonly,
                    relation=field.relation, stored=field.stored, searchable=field.searchable,
                    exportable=field.exportable, company_dependent=field.company_dependent,
                ) for field in category.fields
            })
            expected_key = ("complete_name",) if major == 19 else ("name",)
            expected_scope = () if major == 19 else ("parent_id", "company_id")
            for actual_model in (category, target):
                with self.subTest(major=major, model=type(actual_model).__name__):
                    policy = governed_transfer_identity(actual_model, odoo_version=f"{major}.0")
                    self.assertIsNotNone(policy)
                    self.assertIsNone(policy.problem)
                    self.assertEqual(policy.required_reference_only, major == 20)
                    if major == 19:
                        self.assertEqual(policy.comparison_field, "complete_name")
                        self.assertIsNone(policy.hierarchy_spec)
                    else:
                        self.assertEqual(policy.hierarchy_spec.scope_fields, expected_scope)
                        self.assertIsNone(policy.comparison_field)
                    self.assertIsNone(governed_transfer_identity_shape_problem(
                        model=category.name, odoo_version=f"{major}.0", key_fields=expected_key, scope_fields=expected_scope,
                    ))
                    self.assertIsNotNone(governed_transfer_identity_shape_problem(
                        model=category.name, odoo_version=f"{major}.0", key_fields=("name",), scope_fields=(),
                    ))
        invalid = replace(_native_category_model(20), fields=tuple(
            field for field in _native_category_model(20).fields if field.name != "company_id"
        ))
        self.assertIsNotNone(governed_transfer_identity(invalid, odoo_version="20.0").problem)

    def test_custom_hierarchy_recommendation_can_derive_from_captured_constraint_without_mandatory_profile(self) -> None:
        fields = (
            _field("x_title", "Title", required=True),
            _field("x_order", "Order", field_type="integer", required=True),
            _field("x_ancestor_id", "Ancestor", field_type="many2one", relation="x.node"),
            _field("x_region_id", "Region", field_type="many2one", relation="x.region"),
        )
        model = _model("x.node", fields, constraints=(UniqueConstraintMetadata(
            "x_node_identity", "unique(x_title, x_order, x_ancestor_id, x_region_id)",
        ),))
        recommendation = recommend_business_key(model)
        self.assertEqual(recommendation.key_fields, ("x_title", "x_order"))
        self.assertEqual(recommendation.scope_fields, ("x_ancestor_id", "x_region_id"))
        for major in (19, 20):
            with self.subTest(major=major):
                self.assertIsNone(governed_transfer_identity(model, odoo_version=f"{major}.0"))
                self.assertIsNone(governed_transfer_identity_shape_problem(
                    model=model.name, odoo_version=f"{major}.0",
                    key_fields=recommendation.key_fields, scope_fields=recommendation.scope_fields,
                ))
        self.assertIsNone(recommend_business_key(replace(model, unique_constraints=())))

    def test_company_category_without_positive_identity_scope_metadata_has_no_safe_recommendation(self) -> None:
        category = _native_category_model(20)
        fields = {field.name: field for field in category.fields}
        company = fields["company_id"]
        for invalid in (
            None,
            replace(company, company_dependent=True),
            replace(company, stored=None),
            replace(company, exportable=False),
            replace(company, searchable=False),
            replace(company, relation="res.partner"),
            replace(company, required=True),
        ):
            revised = tuple(field for field in category.fields if field.name != "company_id")
            if invalid is not None:
                revised = (*revised, invalid)
            with self.subTest(company=invalid):
                self.assertIsNone(recommend_business_key(replace(category, fields=revised)))

    def test_native_company_category_identity_keeps_company_in_both_leaf_frontiers(self) -> None:
        category = _native_category_model(20)
        product = SchemaModel("product.template", "Product", (
            replace(_field("categ_id", "Category", field_type="many2one", relation=category.name),
                    stored=True, company_dependent=False, exportable=True),
        ))
        suggestions = propose_related_odoo_data((product, category), include_selected=True)
        incoming = tuple(item for item in suggestions if item.source_model == product.name)
        for action in (OdooRelationshipCaptureAction.MATCH_EXISTING, OdooRelationshipCaptureAction.PRESERVE_LINKED):
            with self.subTest(action=action):
                decisions = relationship_scope_decisions(incoming, actions_by_model={category.name: action})
                frontier = relationship_expansion_suggestions_for_decisions(
                    suggestions, decisions, root_models=(product.name,),
                )
                company = next(item for item in frontier if item.identity == (category.name, "company_id"))
                self.assertFalse(company.required)
                self.assertTrue(company.identity_scope)
                self.assertEqual(recommended_related_data_action(company), RelatedDataDefaultAction.MATCH_EXISTING)

    def test_native_linked_category_keeps_only_its_identity_relationships(self) -> None:
        for major in (19, 20):
            with self.subTest(major=major):
                category = _native_category_model(major)
                company = SchemaModel("res.company", "Company", (_field("name", "Name"),))
                now = datetime.now(UTC)
                binding = "sha256:" + "c" * 64
                policy = odoo_source_policy_hash(major)
                schema = OdooSchemaCatalog(
                    workspace_id=str(uuid4()), policy_hash=policy, captured_at=now,
                    captured_by="fixture", connection_mode="LOCAL", database="fictional",
                    odoo_version=f"{major}.0", models=(category, company),
                    content_hash=binding, origin=SchemaOrigin.LIVE_API,
                    read_credential_binding_hash=binding, read_principal_hash=binding,
                    read_permission_hash=binding, read_context_hash=binding,
                    connection_target_hash=binding,
                )
                selection = OdooCaptureSelection.create(
                    selection_id=str(uuid4()), version=1, data_version_id=str(uuid4()),
                    dataset_name="categories", model=category.name, field_names=("name",),
                    capture_role=OdooCaptureRole.LINKED_ONLY,
                    filter_policy=OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
                    max_rows=10_000, policy_hash=policy, connection_target_hash=binding,
                    schema_scope_hash=binding, read_principal_hash=binding,
                    read_permission_hash=binding, context_hash=binding,
                    created_at=now, created_by="fixture",
                )
                for reference_only in (True, False):
                    with self.subTest(major=major, reference_only=reference_only):
                        leaf_models = frozenset((category.name, company.name))
                        plan = plan_odoo_source_capture(
                            selection, schema,
                            reference_models=leaf_models if reference_only else frozenset((company.name,)),
                            create_if_missing_models=frozenset() if reference_only else frozenset((category.name,)),
                            leaf_models=leaf_models,
                            linked_models=leaf_models,
                            allowed_relationships=frozenset(),
                        )
                        self.assertEqual(
                            tuple(item.name for item in plan.relationship_projection),
                            ("parent_id",) if major == 19 else ("company_id", "parent_id"),
                        )
                        self.assertEqual(plan.discovery_relationship_projection, ())

    def test_native_relative_unit_shapes_need_a_reviewed_identity(self) -> None:
        fields = (
            _field("name", "Unit Name", required=True),
            _field("relative_factor", "Contains", field_type="float", required=True),
            _field(
                "relative_uom_id",
                "Reference Unit",
                field_type="many2one",
                relation="uom.uom",
            ),
            _field("factor", "Absolute Quantity", field_type="float"),
        )
        for major, compatibility_fields in (
            (19, (_field("rounding", "Rounding Precision", field_type="float"),)),
            (20, ()),
        ):
            with self.subTest(major=major):
                assessment = assess_business_key_recommendation(
                    _model("uom.uom", fields + compatibility_fields)
                )
                self.assertIs(
                    assessment.outcome,
                    BusinessKeyRecommendationOutcome.NO_SAFE_CANDIDATE,
                )
                self.assertIsNone(assessment.preferred)

    def test_governance_round_trip_retains_suggestion_provenance(self) -> None:
        governance = SchemaGovernance(
            governance_id="governance",
            version=1,
            workspace_id="workspace",
            catalog_hash="sha256:" + "a" * 64,
            permitted_models=("mrp.routing.workcenter",),
            business_keys=(
                BusinessKeyDefinition(
                    key_id="operation-within-bom",
                    model="mrp.routing.workcenter",
                    key_fields=("name",),
                    scope_fields=("bom_id",),
                    status=BusinessKeyStatus.CONFIRMED,
                    recommendation_basis="CURATED_CONVENTION",
                    recommendation_policy_version=1,
                ),
            ),
            recorded_at=datetime(2026, 9, 22, tzinfo=UTC),
            recorded_by="Data Manager",
        )

        restored = SchemaGovernance.from_json(governance.to_json())

        self.assertEqual(restored, governance)

    def test_governance_without_provenance_keeps_legacy_payload_shape(self) -> None:
        governance = SchemaGovernance(
            governance_id="governance",
            version=1,
            workspace_id="workspace",
            catalog_hash="sha256:" + "a" * 64,
            permitted_models=("res.partner",),
            business_keys=(
                BusinessKeyDefinition(
                    key_id="partner-ref",
                    model="res.partner",
                    key_fields=("ref",),
                    status=BusinessKeyStatus.CONFIRMED,
                ),
            ),
            recorded_at=datetime(2026, 9, 22, tzinfo=UTC),
            recorded_by="Data Manager",
        )

        key_payload = governance.to_dict()["business_keys"][0]

        self.assertNotIn("recommendation_basis", key_payload)
        self.assertNotIn("recommendation_policy_version", key_payload)
        self.assertEqual(SchemaGovernance.from_json(governance.to_json()), governance)


def _model(
    name: str,
    fields: tuple[SchemaField, ...],
    *,
    constraints: tuple[UniqueConstraintMetadata, ...] = (),
) -> SchemaModel:
    return SchemaModel(
        name=name,
        label=name,
        fields=fields,
        unique_constraints=constraints,
    )


def _field(
    name: str,
    label: str,
    *,
    field_type: str = "char",
    relation: str | None = None,
    required: bool = False,
) -> SchemaField:
    return SchemaField(
        name=name,
        label=label,
        type=field_type,
        required=required,
        readonly=False,
        relation=relation,
        relation_field=None,
        selection=(),
    )


def _native_category_model(major: int) -> SchemaModel:
    def eligible(field: SchemaField) -> SchemaField:
        return replace(field, stored=True, company_dependent=False, exportable=True, searchable=True, related=False)

    name = eligible(_field("name", "Name", required=True))
    parent = eligible(_field("parent_id", "Parent Category", field_type="many2one", relation="product.category"))
    children = eligible(replace(_field("child_id", "Children", field_type="one2many", relation="product.category"), relation_field="parent_id"))
    complete_name = replace(
        eligible(_field("complete_name", "Complete Name")),
        stored=major == 19, readonly=True, computed=True,
    )
    timestamp = eligible(_field("write_date", "Changed", field_type="datetime"))
    fields = (name, parent, children, complete_name, timestamp)
    if major == 20:
        fields = (*fields, eligible(_field("company_id", "Company", field_type="many2one", relation="res.company")))
    return SchemaModel("product.category", "Product Category", fields)


if __name__ == "__main__":
    unittest.main()
