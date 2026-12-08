"""Qualify one fictional single-variant Product transfer on Odoo 19 or 20.

Use two distinct disposable databases of the same final major version. With
explicit write authorization, the runner seeds a uniquely named Product using
a separate source fixture credential. The application captures it through
its source-read connection and transfers it to the destination. Categories
and units of measure must already match uniquely and receive no writes.
Cleanup resolves the runner-owned Product on each database by its exact
synthetic reference and name, including after a lost create reply.

Credentials, source values, target numeric identifiers, and protected
relationship evidence are never written to the portable result or printed.
This first Product slice does not qualify multi-variant Products, creation of
missing supporting records, or relational destination identities in general.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, deque
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from shutil import rmtree
from tempfile import gettempdir, mkdtemp
from typing import Any
from urllib.parse import quote
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from impodo.adapters.odoo.connectors import (
    Json2Config,
    Json2ReadConnector,
    Json2ReadFailureDiagnostic,
    observe_json2_read_failures,
)
from impodo.adapters.odoo.writer import Json2WriteExecutor
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.application.destination_matching_service import (
    DestinationMatchingService,
    DestinationMatchKeyChoice,
)
from impodo.application.shared.build_contract import PROCESS_BUILD_CONTRACT
from impodo.domain.execution.models import (
    ExecutionRowStatus,
    ExecutionRun,
    ExecutionRunStatus,
)
from impodo.domain.execution.odoo_scope import OdooApiScope, OdooModelScope
from impodo.domain.execution_snapshot import ExecutionSnapshot
from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.odoo.compatibility import (
    OdooOperation,
    OdooReleaseStage,
    assess_odoo_operation,
)
from impodo.domain.odoo.contracts import ConnectorError, MetadataRequest, RecordRequest
from impodo.domain.odoo.field_capabilities import is_editable_scalar_field
from impodo.domain.odoo_capture import odoo_capture_selection_set_hash
from impodo.domain.odoo_database_binding import database_scope_hash
from impodo.domain.odoo_source_scope import (
    propose_related_odoo_data,
    related_model_can_be_selected,
)
from impodo.domain.reconciliation import (
    ReconciliationRowStatus,
    ReconciliationRun,
    ReconciliationRunStatus,
)
from impodo.domain.shared.access import Capability
from impodo.domain.shared.models import (
    TargetRecord,
    canonical_json_bytes,
    target_identity_hash,
)
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SchemaOrigin,
    SourceDataset,
    SourceSelection,
)
from impodo.domain.workspace.destination_matching import (
    DestinationMatchPlan,
    carry_destination_create_field_reviews,
)
from impodo.domain.workspace.hierarchical_transfer_identity import (
    HierarchyIdentitySpec,
    hierarchy_record_references,
)
from impodo.domain.workspace.workbench import (
    transfer_destination_workspace,
)
from impodo.web.app import create_local_app
from impodo.web.composition.odoo_company import read_company_access
from impodo.web.composition.page_reads import run_local_operation_sync
from impodo.web.target_credentials import TargetCredentialRole, get_target_credential
from scripts.qualify_row_inclusion_transfer import (
    SourceConnectionQualificationError,
    SourceMatchingQualificationError,
    check_source_connection,
    read_qualification_repeat_source_evidence,
    stop_context,
)
from scripts.qualify_saved_odoo_product import (
    SavedProductQualificationError,
    qualify_saved_product,
    require_disposable_source_control,
    saved_failure_diagnostics,
)
from tests.support.browser_scenarios import (
    POST_HEADERS,
    ProjectWorkspaceBuilder,
    _csrf,
    _wait_for_load,
    _wait_for_odoo_capture,
)
from tests.support.identity import resolve_local_actor

PRODUCT_MODEL = "product.template"
SUPPORT_MODELS = ("product.category", "uom.uom")
PRODUCT_FIELDS = (
    "attribute_line_ids", "categ_id", "company_id", "default_code", "name",
    "product_variant_ids", "uom_id",
)
ROOT_UOM_FIELDS = ("name", "active", "relative_uom_id", "relative_factor", "factor")
FIXTURE_PREFIX = "impodo-product-transfer-"
PRODUCT_SCOPE = OdooApiScope(
    preview_hash="sha256:" + "6" * 64,
    models=(
        OdooModelScope(
            PRODUCT_MODEL,
            write_fields=(
                "categ_id",
                "company_id",
                "default_code",
                "name",
                "uom_id",
            ),
            read_fields=(
                "categ_id",
                "company_id",
                "default_code",
                "name",
                "uom_id",
            ),
            lookup_fields=("default_code",),
        ),
    ),
)


class QualificationError(RuntimeError):
    """A safe, operator-readable qualification failure."""


def _post(
    client: TestClient,
    csrf_token: str,
    path: str,
    data: Mapping[str, Any],
    *,
    expected: Iterable[int] = (303,),
):
    response = client.post(
        path,
        data={"csrf_token": csrf_token, **data},
        headers=POST_HEADERS,
        follow_redirects=False,
    )
    if response.status_code not in set(expected):
        raise QualificationError(
            f"Impodo action {path.rsplit('/', 1)[-1]} returned HTTP {response.status_code}"
        )
    return response


def _fresh_match(context, workspace, selection, schema, credential):
    actor = resolve_local_actor(context)
    approved = workspace.destination_match_plan
    if approved is None:
        raise QualificationError("The repeat preview lost its approved matching plan")
    choices = tuple(
        DestinationMatchKeyChoice(
            dataset_id=item.dataset_id,
            source_column_key=item.source_column_key,
            additional_source_column_keys=item.source_column_keys[1:],
            destination_handling=item.destination_handling,
            scope_fields=item.scope_fields,
        )
        for item in approved.model_matches
    )
    destination = replace(
        transfer_destination_workspace(workspace),
        intended_models=tuple(
            sorted({item.source.model for item in selection.datasets})
        ),
    )
    def read_matching_evidence():
        source_origins, relationship_scope = read_qualification_repeat_source_evidence(
            context,
            workspace.workspace_id,
            selection,
            actor=actor,
        )
        protected = None
        if approved.create_field_evidence_id is not None:
            access = context.workspace_access.resolve(
                workspace.workspace_id,
                actor=actor,
                capability=Capability.PROTECTED_EVIDENCE_READ,
            )
            protected = context.destination_create_fields.read(
                access.project_id,
                approved,
            )
        return source_origins, relationship_scope, protected

    source_origins, relationship_scope, protected = run_local_operation_sync(
        read_matching_evidence,
    )
    identity = context.read_identity_probe(
        destination,
        credential.secret,
        destination.intended_models,
    )
    plan = DestinationMatchingService(context.categorical_coverage).check(
        workspace,
        selection,
        schema,
        choices,
        api_key=credential.secret,
        credential_binding_hash=credential.binding_hash,
        read_identity=identity,
        reader=context.destination_match_reader,
        recorded_by=actor.identity.display_name,
        source_origins=source_origins,
        relationship_scope=relationship_scope,
    )
    return carry_destination_create_field_reviews(plan, approved, protected)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--odoo-major", required=True, type=int, choices=(19, 20))
    for label in ("source", "destination"):
        parser.add_argument(f"--{label}-base-url", required=True)
        parser.add_argument(f"--{label}-database", required=True)
        parser.add_argument(f"--{label}-mode", required=True, choices=("LOCAL", "REMOTE"))
        parser.add_argument(f"--{label}-api-key-file", required=True, type=Path)
    parser.add_argument("--source-seed-api-key-file", type=Path, required=True)
    parser.add_argument(
        "--allow-write", action="store_true", required=True,
        help="Authorize the synthetic Product seed, transfer and cleanup in both disposable databases.",
    )
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument(
        "--saved-roundtrip-source-control", type=Path,
        help="Also qualify saved archive/import/restore with a supervisor-owned offline disposable source.",
    )
    return parser.parse_args()


@dataclass(frozen=True)
class QualificationTargets:
    source: Json2Config
    source_seed: Json2Config
    destination: Json2Config
    source_version: str
    destination_version: str
    source_company_id: int
    destination_company_id: int


def _read_key(path: Path) -> str:
    key = path.read_text(encoding="utf-8").strip()
    if not key or any(char.isspace() for char in key):
        raise QualificationError("A private API key file is invalid")
    return key


def _require_major(version: str, major: int) -> None:
    decision = assess_odoo_operation(version, OdooOperation.WRITE)
    observed = decision.version
    if (
        not decision.allowed
        or major not in (19, 20)
        or observed.major != major
        or observed.series != f"{major}.0"
        or observed.release_stage is not OdooReleaseStage.FINAL
    ):
        raise QualificationError("Both databases must run the requested final Odoo major")


def _single_company(reader: Json2ReadConnector) -> int:
    access = reader.get_company_access()
    if len(access.choices) != 1 or access.choices[0].name != access.default_company_name:
        raise QualificationError("This bounded Product trial requires one available active company per credential")
    return access.choices[0].company_id


def _qualification_targets(args: argparse.Namespace) -> QualificationTargets:
    """Verify distinct disposable targets and versions before any fixture write."""
    if not args.allow_write:
        raise QualificationError("Use --allow-write before reading credentials")
    configs = {}
    for label in ("source", "destination"):
        configs[label] = Json2Config(
            base_url=getattr(args, f"{label}_base_url").rstrip("/"),
            database=getattr(args, f"{label}_database"),
            api_key=_read_key(getattr(args, f"{label}_api_key_file")),
            connection_mode=getattr(args, f"{label}_mode"),
            retries=0,
            context={
                "active_test": False, "lang": "en_US", "tz": "UTC",
                "mail_create_nosubscribe": True, "mail_notrack": True,
                "tracking_disable": True,
            },
        )
    source, destination = configs["source"], configs["destination"]
    if database_scope_hash(source.base_url, source.database) == database_scope_hash(
        destination.base_url, destination.database,
    ):
        raise QualificationError("Choose two distinct Odoo databases")
    source_seed = replace(source, api_key=_read_key(args.source_seed_api_key_file))
    if source_seed.api_key == source.api_key:
        raise QualificationError("Use a separate source fixture credential")
    source_reader, seed_reader, destination_reader = (
        Json2ReadConnector(config) for config in (source, source_seed, destination)
    )
    source_version, seed_version, destination_version = (
        reader.get_target_fingerprint().odoo_version
        for reader in (source_reader, seed_reader, destination_reader)
    )
    for version in (source_version, seed_version, destination_version):
        _require_major(version, args.odoo_major)
    if source_version != seed_version:
        raise QualificationError("The source version changed between credential checks")
    source_company_id = _single_company(source_reader)
    if _single_company(seed_reader) != source_company_id:
        raise QualificationError("Source read and fixture credentials must use the same company")
    destination_company_id = _single_company(destination_reader)
    return QualificationTargets(
        source=replace(source, context={**source.context, "allowed_company_ids": [source_company_id]}),
        source_seed=replace(source_seed, context={**source_seed.context, "allowed_company_ids": [source_company_id]}),
        destination=replace(destination, context={**destination.context, "allowed_company_ids": [destination_company_id]}),
        source_version=source_version, destination_version=destination_version,
        source_company_id=source_company_id, destination_company_id=destination_company_id,
    )


def _require_source_scope(
    schema: OdooSchemaCatalog | None, targets: QualificationTargets,
) -> OdooSchemaCatalog:
    """Verify the live ordinary-capture scope, not a saved-data company choice."""
    target_hash = target_identity_hash(
        connection_mode=targets.source.connection_mode,
        base_url=targets.source.base_url,
        database=targets.source.database,
    )
    singleton_context = OdooCompanySelection(
        target_hash, targets.source_company_id, "Qualification company",
    ).context_hash
    if (
        schema is None
        or schema.origin is not SchemaOrigin.LIVE_API
        or schema.connection_target_hash != target_hash
        or schema.read_context_hash != singleton_context
        or schema.odoo_version != targets.source_version
    ):
        raise QualificationError("The Product source scope or schema differs from the qualified target")
    return schema


def _product_metadata(reader: Json2ReadConnector, expected_version: str) -> None:
    snapshot = reader.get_model_metadata(
        (MetadataRequest(PRODUCT_MODEL, PRODUCT_FIELDS),), include_create_defaults=False,
    )
    fields = snapshot.models[PRODUCT_MODEL].fields
    expected_types = {
        "attribute_line_ids": "one2many", "categ_id": "many2one",
        "company_id": "many2one",
        "default_code": "char", "name": "char", "product_variant_ids": "one2many",
        "uom_id": "many2one",
    }
    if (
        not snapshot.complete
        or snapshot.fingerprint.odoo_version != expected_version
        or not set(PRODUCT_FIELDS).issubset(fields)
        or any(fields[name].type != field_type for name, field_type in expected_types.items())
        or not all(is_editable_scalar_field(fields[name]) for name in ("name", "default_code"))
        or any(fields[name].readonly or fields[name].relation != model or fields[name].stored is not True
               for name, model in (("categ_id", "product.category"), ("company_id", "res.company"), ("uom_id", "uom.uom")))
        or fields["company_id"].required
    ):
        raise QualificationError("The actual Product field capabilities do not qualify this fixture")


def _read_records(
    reader: Json2ReadConnector, model: str, fields: tuple[str, ...],
    *, domain: tuple = (), limit: int = 2,
) -> tuple[TargetRecord, ...]:
    snapshot = reader.get_records((RecordRequest(model, fields, domain=domain, limit=limit),))
    if not snapshot.complete:
        raise QualificationError("The bounded supporting identity read is incomplete")
    return snapshot.records.get(model, ())


def _shared_support(
    source: Json2ReadConnector, destination: Json2ReadConnector, model: str, field: str,
) -> tuple[int, int]:
    """Choose a bounded, uniquely matching reference pair, never write to support records."""
    candidates = _read_records(source, model, (field,), limit=20)
    for candidate in candidates:
        key = candidate.values.get(field)
        if not isinstance(key, str) or not key.strip():
            continue
        domain = ((field, "=", key),)
        exact_source = _read_records(source, model, (field,), domain=domain)
        exact_destination = _read_records(destination, model, (field,), domain=domain)
        if (
            len(exact_source) == len(exact_destination) == 1
            and exact_source[0].odoo_id == candidate.odoo_id
            and exact_source[0].values.get(field) == exact_destination[0].values.get(field) == key
        ):
            return candidate.odoo_id, exact_destination[0].odoo_id
    raise QualificationError("No unique reusable Product supporting identity was found")


def _shared_root_category(
    source: Json2ReadConnector, destination: Json2ReadConnector,
) -> tuple[int, int]:
    """Choose a native shared root with exact parent and company evidence."""

    model = "product.category"
    fields = ("name", "parent_id", "company_id")
    spec = HierarchyIdentitySpec(model, ("name",), ("parent_id", "company_id"), (model, "res.company"))
    root_scope = (("parent_id", "=", False), ("company_id", "=", False))
    for candidate in _read_records(source, model, fields, domain=root_scope, limit=20):
        reference = hierarchy_record_references(spec, (candidate,))[candidate.odoo_id]
        domain = (("name", "=", reference.key[0]), *root_scope)
        origin = _read_records(source, model, fields, domain=domain)
        target = _read_records(destination, model, fields, domain=domain)
        if len(origin) != 1 or len(target) != 1 or origin[0].odoo_id != candidate.odoo_id:
            continue
        source_reference = hierarchy_record_references(spec, origin)[origin[0].odoo_id]
        destination_reference = hierarchy_record_references(spec, target)[target[0].odoo_id]
        if source_reference == destination_reference == reference:
            return origin[0].odoo_id, target[0].odoo_id
    raise QualificationError("No unique shared root Category matches in both disposable databases")


def _native_root_uom(record: TargetRecord) -> bool:
    values = record.values
    name = values.get("name")
    return (
        record.model == "uom.uom"
        and set(ROOT_UOM_FIELDS).issubset(values)
        and isinstance(name, str) and bool(name) and name == name.strip()
        and values["active"] is True
        and (values["relative_uom_id"] is False or values["relative_uom_id"] is None)
        and all(type(values[field]) in (int, float) and values[field] == 1
                for field in ("relative_factor", "factor"))
    )


def _shared_root_uom(
    source: Json2ReadConnector, destination: Json2ReadConnector,
) -> tuple[int, int]:
    """Select one unique active native reference unit, not a name-only conversion match."""
    model = "uom.uom"
    roots = (("active", "=", True), ("relative_uom_id", "=", False))
    for candidate in _read_records(source, model, ROOT_UOM_FIELDS, domain=roots, limit=20):
        if not _native_root_uom(candidate):
            continue
        name = candidate.values["name"]
        domain = (("name", "=", name),)
        origin = _read_records(source, model, ROOT_UOM_FIELDS, domain=domain)
        target = _read_records(destination, model, ROOT_UOM_FIELDS, domain=domain)
        if (
            len(origin) == len(target) == 1
            and origin[0].odoo_id == candidate.odoo_id
            and _native_root_uom(origin[0]) and _native_root_uom(target[0])
            and origin[0].values["name"] == target[0].values["name"] == name
        ):
            return origin[0].odoo_id, target[0].odoo_id
    raise QualificationError("No unique active native root Unit of Measure matches in both disposable databases")


@dataclass(frozen=True)
class ProductFixture:
    reference: str
    name: str
    source_category_id: int
    destination_category_id: int
    source_uom_id: int
    destination_uom_id: int

    def __post_init__(self) -> None:
        if (
            not self.reference.startswith(FIXTURE_PREFIX)
            or len(self.reference) != len(FIXTURE_PREFIX) + 32
            or any(char not in "0123456789abcdef" for char in self.reference[len(FIXTURE_PREFIX):])
            or self.name != f"Fictional Product {self.reference}"
            or any(type(item) is not int or item <= 0 for item in (
                self.source_category_id, self.destination_category_id,
                self.source_uom_id, self.destination_uom_id,
            ))
        ):
            raise QualificationError("The qualification namespace is invalid")

    def seed_values(self) -> dict[str, object]:
        return {
            "default_code": self.reference, "name": self.name,
            "categ_id": self.source_category_id, "uom_id": self.source_uom_id,
            "company_id": False,
        }


def _new_fixture(targets: QualificationTargets) -> ProductFixture:
    source, seed, destination = (
        Json2ReadConnector(config) for config in (targets.source, targets.source_seed, targets.destination)
    )
    for reader, version in ((source, targets.source_version), (seed, targets.source_version),
                            (destination, targets.destination_version)):
        _product_metadata(reader, version)
    category = (
        _shared_root_category(source, destination)
        if assess_odoo_operation(targets.source_version, OdooOperation.WRITE).version.major == 20
        else _shared_support(source, destination, "product.category", "complete_name")
    )
    uom = _shared_root_uom(source, destination)
    reference = FIXTURE_PREFIX + uuid4().hex
    fixture = ProductFixture(reference, f"Fictional Product {reference}", *category, *uom)
    for reader in (source, seed, destination):
        if _fixture_records(reader, fixture):
            raise QualificationError("The synthetic Product namespace is already occupied")
    return fixture


def _fixture_records(reader: Json2ReadConnector, fixture: ProductFixture) -> tuple[TargetRecord, ...]:
    rows = _read_records(
        reader, PRODUCT_MODEL, PRODUCT_FIELDS,
        domain=("|", ("default_code", "=", fixture.reference), ("name", "=", fixture.name)),
    )
    if len(rows) > 1 or any(
        row.model != PRODUCT_MODEL
        or type(row.odoo_id) is not int or row.odoo_id <= 0
        or row.values.get("default_code") != fixture.reference
        or row.values.get("name") != fixture.name
        for row in rows
    ):
        raise QualificationError("The exact synthetic Product namespace is inconsistent")
    return rows


def _relation_id(value: object) -> int:
    if not isinstance(value, (list, tuple)) or len(value) != 2 or type(value[0]) is not int:
        raise QualificationError("A Product relation is incomplete")
    return value[0]


def _require_fixture_shape(
    reader: Json2ReadConnector, fixture: ProductFixture, expected_id: int,
    category_id: int, uom_id: int,
) -> None:
    rows = _fixture_records(reader, fixture)
    if len(rows) != 1 or rows[0].odoo_id != expected_id:
        raise QualificationError("The synthetic Product identity did not resolve exactly")
    values = rows[0].values
    variants, attributes = values.get("product_variant_ids"), values.get("attribute_line_ids")
    if (
        not isinstance(variants, (tuple, list)) or len(variants) != 1
        or not isinstance(attributes, (tuple, list)) or attributes
        or "company_id" not in values
        or (values["company_id"] is not False and values["company_id"] is not None)
        or _relation_id(values.get("categ_id")) != category_id
        or _relation_id(values.get("uom_id")) != uom_id
    ):
        raise QualificationError("The Product fixture or generated variant differs from the intended shape")


def _cleanup(config: Json2Config, fixture: ProductFixture, expected_id: int | None = None) -> None:
    """Resolve an exact synthetic marker before unlink; retry only after fresh read."""
    for attempt in range(3):
        try:
            reader = Json2ReadConnector(config)
            rows = _fixture_records(reader, fixture)
            if not rows:
                return
            if expected_id is not None and rows[0].odoo_id != expected_id:
                raise QualificationError("The synthetic Product record identity changed before cleanup")
            writer = Json2WriteExecutor(config, PRODUCT_SCOPE)
            status, result = writer.transport(
                f"{config.base_url.rstrip('/')}/json/2/{quote(PRODUCT_MODEL, safe='.')}/unlink",
                {
                    "Authorization": f"bearer {config.api_key}",
                    "Content-Type": "application/json",
                    "X-Odoo-Database": config.database,
                },
                canonical_json_bytes({"ids": [rows[0].odoo_id], "context": dict(config.context)}),
                config.timeout_seconds, "POST",
            )
            if status != 200 or result is not True or _fixture_records(reader, fixture):
                raise QualificationError("Synthetic Product cleanup was not verified")
            return
        except (ConnectorError, OSError):
            if attempt == 2:
                raise


def _require_exact_create(snapshot: ExecutionSnapshot | None, fixture: ProductFixture, target_hash: str) -> None:
    if snapshot is None or snapshot.target_hash != target_hash or snapshot.write_count != 1:
        raise QualificationError("The final preview does not bind one exact destination write")
    writing = tuple(row for row in snapshot.rows if row.disposition in {"CREATE", "UPDATE"})
    if len(writing) != 1:
        raise QualificationError("The final preview includes unexpected writes")
    row = writing[0]
    values = {intent.field: intent.value for intent in row.fields if intent.action == "SET_VALUE"}
    if (
        row.target_model != PRODUCT_MODEL or row.disposition != "CREATE"
        or row.business_identity != (fixture.reference,) or row.business_scope
        or values.get("default_code") != fixture.reference or values.get("name") != fixture.name
    ):
        raise QualificationError("The final preview is outside the synthetic Product namespace")


def _require_supporting_reuse(
    snapshot: ExecutionSnapshot, expected_by_model: Mapping[str, int],
) -> int:
    """Require the reviewed supporting rows to stay unchanged, never written."""
    unchanged = Counter(
        row.target_model for row in snapshot.rows if row.disposition == "UNCHANGED"
    )
    expected = sum(expected_by_model.values())
    if (
        unchanged != Counter(expected_by_model)
        or snapshot.counts.get("UNCHANGED", 0) != expected
        or len(snapshot.rows) != snapshot.write_count + expected
    ):
        raise QualificationError("The final preview changed the reviewed supporting reuse")
    return expected


def _require_verified_product_load(
    snapshot: ExecutionSnapshot,
    run: ExecutionRun | None,
    reconciliation: ReconciliationRun | None,
    load: Mapping[str, object],
    expected_unchanged_by_model: Mapping[str, int],
) -> int:
    """Bind one verified create to its exact preview, journal, and read-back."""
    expected_unchanged = _require_supporting_reuse(
        snapshot, expected_unchanged_by_model,
    )
    writing = tuple(
        row for row in snapshot.rows if row.disposition in {"CREATE", "UPDATE"}
    )
    if (
        snapshot.write_count != 1 or len(writing) != 1
        or writing[0].disposition != "CREATE" or writing[0].target_model != PRODUCT_MODEL
        or run is None or reconciliation is None
        or load.get("status") != "SUCCEEDED"
        or load.get("verification_complete") is not True
        or load.get("failure_message")
        or run.status is not ExecutionRunStatus.COMPLETED
        or run.committed_count != snapshot.write_count
        or len(run.rows) != 1
        or run.workspace_id != snapshot.workspace_id
        or run.preflight_run_id != snapshot.preflight_run_id
        or run.snapshot_hash != snapshot.semantic_hash
        or run.snapshot_root_hash != snapshot.root_hash
        or run.target_hash != snapshot.target_hash
        or run.target_database != snapshot.target_database
        or reconciliation.workspace_id != run.workspace_id
        or reconciliation.execution_run_id != run.run_id
        or reconciliation.snapshot_hash != run.snapshot_hash
        or reconciliation.target_hash != run.target_hash
        or reconciliation.target_database != run.target_database
        or reconciliation.readback_scope != "FULL"
        or reconciliation.status is not ReconciliationRunStatus.VERIFIED
        or reconciliation.verified_write_count != snapshot.write_count
        or reconciliation.unchanged_count != expected_unchanged
        or reconciliation.total_count != len(snapshot.rows)
        or reconciliation.verified_count != reconciliation.total_count
        or reconciliation.fallout_count or reconciliation.unknown_count
        or len(reconciliation.rows) != 1
    ):
        raise QualificationError("The Product load did not finish verified")
    preview, journal, verified = writing[0], run.rows[0], reconciliation.rows[0]
    if (
        journal.status is not ExecutionRowStatus.COMMITTED
        or verified.status is not ReconciliationRowStatus.VERIFIED
        or verified.execution_status != journal.status.value
        or journal.operation != preview.disposition
        or verified.operation != journal.operation
        or journal.row_id != preview.row_id or verified.row_id != journal.row_id
        or journal.dataset != preview.dataset or verified.dataset != journal.dataset
        or journal.source_row != preview.source_row or verified.source_row != journal.source_row
        or journal.target_model != preview.target_model
        or verified.target_model != journal.target_model
        or journal.odoo_id is None or type(journal.odoo_id) is not int
        or journal.odoo_id <= 0 or verified.odoo_id != journal.odoo_id
        or verified.differing_fields
    ):
        raise QualificationError("The Product load did not verify the exact created row")
    return journal.odoo_id


def _dataset_by_model(
    selection: SourceSelection, selected_models: tuple[str, ...]
) -> dict[str, SourceDataset]:
    result: dict[str, SourceDataset] = {}
    for dataset in selection.datasets:
        if not isinstance(dataset.source, OdooSourceBinding):
            raise QualificationError("The frozen source contains a non-Odoo table")
        result[dataset.source.model] = dataset
    if set(result) != set(selected_models):
        raise QualificationError("The frozen Product source scope is incomplete")
    return result


def _column_key(dataset: SourceDataset, source_name: str) -> str:
    column = next(
        (item for item in dataset.columns if item.source_name == source_name),
        None,
    )
    if column is None:
        raise QualificationError(
            f"The frozen source is missing the matching field for {source_name}"
        )
    return column.stable_key


def _matching_diagnostics(plan: DestinationMatchPlan) -> dict[str, object]:
    """Retain bounded status codes, counts and technical names, never values."""
    return {
        "ready": plan.ready,
        "row_inclusion_confirmed": plan.row_inclusion_confirmed,
        "create_field_defaults_complete": plan.create_field_defaults_complete,
        "model_count": len(plan.model_matches),
        "models": [
            {
                "model": match.model,
                "handling": match.destination_handling,
                "source_rows": match.source_row_count,
                "source_blank_keys": match.source_blank_row_count,
                "source_duplicate_keys": match.source_duplicate_key_count,
                "destination_existing": match.destination_existing_key_count,
                "destination_create": match.destination_create_key_count,
                "destination_duplicate_keys": match.destination_duplicate_key_count,
                "blocking_reasons": list(match.blocking_reasons),
                "write_blocking_reasons": list(match.write_blocking_reasons),
            }
            for match in plan.model_matches[:8]
        ],
        "relationship_count": len(plan.relationship_matches),
        "relationships": [
            {
                "model": match.model,
                "field": match.field_name,
                "related_model": match.related_model,
                "required": match.required,
                "source_evidence_available": match.source_evidence_available,
                "source_owners": match.source_owner_count,
                "source_links": match.source_link_count,
                "source_blank_owners": match.source_blank_owner_count,
                "destination_reused_links": match.destination_reused_link_count,
                "incoming_links": match.incoming_link_count,
                "missing_related_records": match.missing_related_record_count,
                "ambiguous_destination_links": match.ambiguous_destination_link_count,
                "blocking_reasons": list(match.blocking_reasons),
            }
            for match in plan.relationship_matches[:128]
        ],
        "create_field_decision_count": len(plan.create_field_decisions),
        "pending_create_field_decision_count": len(plan.pending_create_field_decisions),
        "create_field_decisions": [
            {
                "model": decision.model,
                "field": decision.field_name,
                "provider": decision.provider_kind,
                "decision": decision.decision_kind,
                "reviewed": decision.reviewed,
            }
            for decision in plan.create_field_decisions[:128]
        ],
    }


def _require_matching_ready(plan: DestinationMatchPlan) -> None:
    by_model = {item.model: item for item in plan.model_matches}
    blocking = sorted(
        {reason for item in plan.model_matches for reason in item.blocking_reasons}
        | {reason for item in plan.relationship_matches for reason in item.blocking_reasons}
        | set(by_model[PRODUCT_MODEL].write_blocking_reasons)
    )
    if not plan.ready or blocking:
        raise QualificationError(
            "Destination Product matching remained blocked"
            + (f": {','.join(blocking)}" if blocking else "")
        )


def _require_repeat_matching_ready(plan: DestinationMatchPlan) -> None:
    by_model = {item.model: item for item in plan.model_matches}
    if by_model[PRODUCT_MODEL].destination_create_key_count != 0:
        raise QualificationError("The repeat preview proposed a duplicate Product")
    if by_model[PRODUCT_MODEL].destination_existing_key_count != 1:
        raise QualificationError("The repeat preview did not find the Product")
    _require_matching_ready(plan)


def qualify(args: argparse.Namespace) -> dict[str, object]:
    """Keep bounded, value-free native read diagnostics when a trial fails."""
    failures: deque[Json2ReadFailureDiagnostic] = deque(maxlen=20)
    with observe_json2_read_failures(failures.append):
        result = _qualify(args)
    if result.get("status") != "PASSED":
        result["json2_read_failures"] = [asdict(failure) for failure in failures]
    return result


def _qualify(args: argparse.Namespace) -> dict[str, object]:
    targets = _qualification_targets(args)
    saved_control = getattr(args, "saved_roundtrip_source_control", None)
    if saved_control is not None:
        require_disposable_source_control(targets, saved_control)
    support_models = (*SUPPORT_MODELS, "res.company") if args.odoo_major == 20 else SUPPORT_MODELS
    selected_models = (PRODUCT_MODEL, *support_models)
    fixture = _new_fixture(targets)
    source, destination = targets.source, targets.destination
    source_reader = Json2ReadConnector(source)
    destination_reader = Json2ReadConnector(destination)
    destination_hash = destination_reader.get_target_fingerprint().target_hash
    trial_root = Path(gettempdir()) / "impodo-trials"
    trial_root.mkdir(parents=True, exist_ok=True)
    trial = Path(mkdtemp(prefix="trial.", dir=trial_root))
    manifest = trial / "cleanup.json"
    with manifest.open("x", encoding="utf-8") as stream:
        json.dump({
            "reference": fixture.reference,
            "name": fixture.name,
            "targets": [{"url": config.base_url, "database": config.database,
                         "mode": config.connection_mode}
                        for config in (targets.source_seed, destination)],
        }, stream)
    manifest.chmod(0o600)
    client: TestClient | None = None
    context = None
    evidence: dict[str, object] = {
        "contract": "impodo-odoo-to-odoo-product-acceptance-v2",
        "application_build_id": PROCESS_BUILD_CONTRACT.application_build_id,
        "started_at": datetime.now(UTC).isoformat(),
        "odoo_major": args.odoo_major,
        "source_version": targets.source_version,
        "destination_version": targets.destination_version,
        "source_mode": source.connection_mode,
        "destination_mode": destination.connection_mode,
        "source_capture_read_only": True,
        "synthetic_product_seed": True,
        "source_product_shape": "single_variant",
        "product_company_scope": "shared",
    }
    source_write_started = destination_write_started = False
    source_id = destination_id = None
    phase = "source_seed"
    try:
        source_write_started = True
        source_id = Json2WriteExecutor(targets.source_seed, PRODUCT_SCOPE).create_rows(
            PRODUCT_MODEL, (fixture.seed_values(),),
        )[0]
        _require_fixture_shape(source_reader, fixture, source_id, fixture.source_category_id, fixture.source_uom_id)
        phase = "workspace_setup"
        token = uuid4().hex
        app = create_local_app(
            str(trial / "app"), launch_token=token, session_secret=token,
            secret_store=MemorySecretStore(),
        )
        context = app.state.context
        actor = resolve_local_actor(context)
        created = ProjectWorkspaceBuilder(context).create(
            name="Fictional Product transfer qualification",
            source_system=f"Synthetic Odoo {args.odoo_major} Product source",
            source_mode="ODOO",
        )
        configured = context.workspace_states.update_target(
            created.workspace_id,
            actor=actor,
            expected_revision=created.revision,
            odoo_connection_mode=source.connection_mode,
            odoo_base_url=source.base_url,
            odoo_database=source.database,
            intended_applications=(),
            intended_models=(PRODUCT_MODEL,),
        )
        registered = context.workspace_states.register(
            configured.workspace_id,
            actor=actor,
            expected_revision=configured.revision,
        )
        workspace_id = registered.workspace_id
        client = TestClient(app)
        launched = client.get(
            f"/launch?token={token}",
            follow_redirects=False,
        )
        if launched.status_code != 303:
            raise QualificationError("Impodo launch authentication failed")
        csrf_token = _csrf(client.get("/projects").text)

        phase = "source_connection"
        check_source_connection(client, csrf_token, context, workspace_id, source)
        evidence["source_connection_reviewed"] = True

        phase = "source_schema"
        _post(client, csrf_token, f"/workspaces/{workspace_id}/schema/models/refresh", {})
        _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/schema/capture",
            {"return_to_sources": "1"},
        )

        phase = "relationship_review"
        source_schema = _require_source_scope(
            context.queries.get_odoo_schema_catalog(workspace_id), targets,
        )
        suggestions = propose_related_odoo_data(source_schema.models, include_selected=True)
        related_models = {item.relation_model for item in suggestions if related_model_can_be_selected(item.handling)}
        if not set(support_models).issubset(related_models):
            raise QualificationError("The required Product supporting relationships are unavailable")
        current = context.queries.get(workspace_id)
        _post(client, csrf_token, f"/workspaces/{workspace_id}/sources/odoo-related-data", {
            "revision": str(current.revision),
            "related_actions": [
                f"{model}::{'MATCH_EXISTING' if model in support_models else 'DO_NOT_CAPTURE'}"
                for model in sorted(related_models)
            ],
        })
        source_schema = _require_source_scope(
            context.queries.get_odoo_schema_catalog(workspace_id), targets,
        )
        if {item.name for item in source_schema.models} != set(selected_models):
            raise QualificationError("The reviewed Product source relationships are outside the bounded fixture")

        phase = "source_plan"
        selections = [
            (
                "qualification_product",
                PRODUCT_MODEL,
                ("default_code", "name"),
                False,
                "default_code",
                fixture.reference,
            ),
            (
                "qualification_categories",
                "product.category",
                ("name",) if args.odoo_major == 20 else ("complete_name", "name"),
                True,
                "",
                "",
            ),
            (
                "qualification_uoms",
                "uom.uom",
                ("name",),
                True,
                "",
                "",
            ),
        ]
        if args.odoo_major == 20:
            selections.append(("qualification_companies", "res.company", ("name",), True, "", ""))
        for dataset_name, model, field_names, linked_only, filter_field, filter_value in selections:
            _post(
                client,
                csrf_token,
                f"/workspaces/{workspace_id}/sources/odoo-selection",
                {
                    "dataset_name": dataset_name,
                    "model": model,
                    "field_names": list(field_names),
                    "page_size": "10",
                    "filter_field": filter_field,
                    "filter_value": filter_value,
                    "include_archived": "1",
                    "linked_only": "1" if linked_only else "",
                },
            )
        plans = context.queries.get_current_odoo_capture_selections(workspace_id)
        if len(plans) != len(selected_models):
            raise QualificationError("The complete Product capture plan was not saved")
        selection_hash = odoo_capture_selection_set_hash(plans)

        phase = "source_assessment"
        _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/sources/odoo-assessment",
            {
                "selection_id": plans[0].selection_id,
                "selection_hash": selection_hash,
                "confirm_linked_relationships": "1",
            },
            expected=(200,),
        )
        phase = "source_capture"
        started = _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/sources/odoo-capture",
            {
                "selection_id": plans[0].selection_id,
                "selection_hash": selection_hash,
                "confirm_capture": "1",
            },
        )
        capture = _wait_for_odoo_capture(
            client, started.headers["location"], timeout=300.0
        )
        if capture.get("status") != "SUCCEEDED":
            raise QualificationError("The bounded Product source capture did not succeed")
        selection = context.queries.get_source_selection(workspace_id)
        schema = _require_source_scope(
            context.queries.get_odoo_schema_catalog(workspace_id), targets,
        )
        if selection is None:
            raise QualificationError("The frozen Product source evidence is incomplete")
        datasets = _dataset_by_model(selection, selected_models)
        product_dataset = datasets[PRODUCT_MODEL]
        if product_dataset.row_count != 1:
            raise QualificationError("The Product filter did not freeze exactly one Product")
        evidence["frozen_rows_by_model"] = {
            model: datasets[model].row_count for model in sorted(datasets)
        }

        phase = "destination_connection"
        def connect_destination():
            current = context.queries.get(workspace_id)
            _post(client, csrf_token, f"/workspaces/{workspace_id}/transfer-destination", {
                "revision": str(current.revision),
                "odoo_connection_mode": destination.connection_mode,
                "odoo_base_url": destination.base_url,
                "odoo_database": destination.database,
                "read_api_key": destination.api_key,
                "read_api_key_storage": "session",
            })

        connect_destination()
        current = context.queries.get(workspace_id)
        access = read_company_access(transfer_destination_workspace(current), destination.api_key)
        if len(access.choices) != 1 or access.choices[0].company_id != targets.destination_company_id:
            raise QualificationError("The destination company changed during qualification")
        _post(client, csrf_token, f"/workspaces/{workspace_id}/transfer-destination/company", {
            "revision": str(current.revision), "company_id": str(targets.destination_company_id),
        })
        connect_destination()

        phase = "destination_matching"
        match_keys = []
        identity_fields = [
            (PRODUCT_MODEL, "default_code"),
            ("product.category", "name" if args.odoo_major == 20 else "complete_name"),
            ("uom.uom", "name"),
        ]
        if args.odoo_major == 20:
            identity_fields.append(("res.company", "name"))
        for model, field_name in identity_fields:
            dataset = datasets[model]
            match_keys.append(
                f"{dataset.dataset_id}::{_column_key(dataset, field_name)}"
            )
        current = context.queries.get(workspace_id)
        _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/destination-matching",
            {
                "revision": str(current.revision), "match_key": match_keys,
                "destination_handling": [
                    f"{dataset.dataset_id}::{'transfer' if model == PRODUCT_MODEL else 'reference_only'}"
                    for model, dataset in datasets.items()
                ],
            },
        )
        current = context.queries.get(workspace_id)
        plan = current.destination_match_plan
        if plan is None:
            raise QualificationError("The destination matching plan was not saved")
        pending = plan.pending_create_field_decisions
        if pending:
            evidence["destination_matching_before_defaults"] = _matching_diagnostics(plan)
            _post(
                client,
                csrf_token,
                f"/workspaces/{workspace_id}/destination-matching/defaults",
                {
                    "revision": str(current.revision),
                    "match_plan_hash": plan.content_hash,
                    "default_field": [
                        f"{item.model}::{item.field_name}" for item in pending
                    ],
                },
            )
            current = context.queries.get(workspace_id)
        plan = current.destination_match_plan
        if plan is None:
            raise QualificationError("The reviewed destination matching plan was not saved")
        evidence["destination_matching"] = _matching_diagnostics(plan)
        by_model = {item.model: item for item in plan.model_matches}
        if any(by_model[model].destination_duplicate_key_count for model in selected_models):
            raise QualificationError("A destination supporting identity is ambiguous")
        if by_model[PRODUCT_MODEL].destination_create_key_count != 1:
            raise QualificationError("The destination did not propose one Product create")
        if any(by_model[model].destination_create_key_count for model in support_models):
            raise QualificationError("A required supporting record is missing in the destination")
        _require_matching_ready(plan)
        if any(
            not item.source_evidence_available
            or item.missing_related_record_count
            or item.ambiguous_destination_link_count
            for item in plan.relationship_matches
        ):
            raise QualificationError("A Product relationship could not be resolved uniquely")
        evidence["matching"] = {
            "product_create": 1,
            "supporting_reused": sum(
                by_model[model].destination_existing_key_count
                for model in support_models
            ),
            "relationship_fields": len(plan.relationship_matches),
            "reviewed_defaults": len(pending),
            "uom_identity": "unique_native_root_unit_for_bounded_trial",
        }

        phase = "transfer_order"
        _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/transfer-order",
            {"revision": str(current.revision)},
        )
        phase = "transfer_review"
        current = context.queries.get(workspace_id)
        policies: dict[str, Any] = {"revision": str(current.revision)}
        for model, dataset in datasets.items():
            policies[f"policy_{dataset.dataset_id}"] = (
                "create_if_missing" if model == PRODUCT_MODEL else "reuse_only"
            )
        _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/transfer-review/build",
            policies,
        )
        current = context.queries.get(workspace_id)
        _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/transfer-review/approve",
            {
                "revision": str(current.revision),
                "confirmation": "approve",
                "reason": "Disposable fictional Product qualification",
            },
        )

        phase = "preflight"
        current = context.queries.get(workspace_id)
        _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/transfer-preflight",
            {"revision": str(current.revision)},
        )
        current = context.queries.get(workspace_id)
        if not current.transfer_preflight_report.ready:
            raise QualificationError("Destination Product preflight was not ready")

        phase = "execute_load"
        _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/transfer-load/prepare",
            {
                "revision": str(current.revision),
                "preflight_hash": current.transfer_preflight_report.content_hash,
            },
        )
        current = context.queries.get(workspace_id)
        snapshot = context.transfer_execution.current_snapshot(
            current, selection, schema
        )
        _require_exact_create(snapshot, fixture, destination_hash)
        expected_unchanged_by_model = {
            model: by_model[model].destination_existing_key_count
            for model in support_models
        }
        _require_supporting_reuse(snapshot, expected_unchanged_by_model)
        if snapshot.target_odoo_version != targets.destination_version:
            raise QualificationError("The reviewed destination version changed during qualification")
        if _fixture_records(destination_reader, fixture):
            raise QualificationError("The synthetic destination namespace changed before loading")
        destination_write_started = True
        started_load = _post(
            client,
            csrf_token,
            f"/workspaces/{workspace_id}/transfer-load",
            {
                "revision": str(current.revision),
                "snapshot_hash": snapshot.semantic_hash,
                "preflight_hash": current.transfer_preflight_report.content_hash,
                "batch_rows": "50",
            },
        )
        load = _wait_for_load(
            client, started_load.headers["location"], timeout=120.0
        )
        run = context.execution.current_transfer_run(workspace_id)
        journal_ids = tuple(
            row.odoo_id
            for row in (run.rows if run is not None else ())
            if row.target_model == PRODUCT_MODEL
            and row.operation == "CREATE"
            and row.odoo_id is not None
        )
        reconciliation = context.reconciliation.current(workspace_id)
        evidence["load"] = {
            "status": load.get("status"),
            "writes": run.committed_count if run is not None else None,
            "journaled_product_ids": len(journal_ids),
            "verification_complete": bool(load.get("verification_complete")),
            "failure_reported": bool(load.get("failure_message")),
            "execution_status": run.status.value if run is not None else "missing",
            "reconciliation": {
                "status": reconciliation.status.value,
                "verified": reconciliation.verified_count,
                "verified_writes": reconciliation.verified_write_count,
                "unchanged": reconciliation.unchanged_count,
                "total": reconciliation.total_count,
                "fallout": reconciliation.fallout_count,
                "unknown": reconciliation.unknown_count,
            } if reconciliation is not None else None,
        }
        destination_id = _require_verified_product_load(
            snapshot, run, reconciliation, load, expected_unchanged_by_model,
        )
        _require_fixture_shape(destination_reader, fixture, destination_id,
                               fixture.destination_category_id, fixture.destination_uom_id)

        phase = "repeat_preview"
        current = context.queries.get(workspace_id)
        credential = get_target_credential(
            context.secret_store,
            current,
            TargetCredentialRole.DESTINATION_TRANSFER,
        )
        if credential is None:
            raise QualificationError("The destination credential disappeared")
        repeat = _fresh_match(context, current, selection, schema, credential)
        evidence["repeat_destination_matching"] = _matching_diagnostics(repeat)
        _require_repeat_matching_ready(repeat)
        evidence["repeat_match"] = {
            "product_existing": 1,
            "product_create": 0,
        }
        _require_fixture_shape(source_reader, fixture, source_id,
                               fixture.source_category_id, fixture.source_uom_id)
        evidence["source_fixture_unchanged"] = True
        evidence["ordinary_transfer_verified"] = True
        if saved_control is not None:
            phase = "saved_roundtrip"
            previous_destination_id = destination_id
            destination_id = None

            def verify_restored_product() -> int:
                rows = _fixture_records(destination_reader, fixture)
                if len(rows) != 1:
                    raise QualificationError("The saved restore did not retain one synthetic Product")
                restored_id = rows[0].odoo_id
                _require_fixture_shape(
                    destination_reader, fixture, restored_id,
                    fixture.destination_category_id, fixture.destination_uom_id,
                )
                return restored_id

            saved_evidence: dict[str, object] = {}
            evidence["saved_roundtrip"] = saved_evidence
            destination_id = qualify_saved_product(
                context, workspace_id=workspace_id, targets=targets,
                fixture=fixture, expected_rows={model: dataset.row_count for model, dataset in datasets.items()},
                root=trial, control=saved_control,
                remove_previous_product=lambda: _cleanup(destination, fixture, previous_destination_id),
                verify_destination=verify_restored_product, evidence=saved_evidence,
            )
            _require_fixture_shape(
                source_reader, fixture, source_id,
                fixture.source_category_id, fixture.source_uom_id,
            )
            saved_evidence["source_fixture_unchanged"] = True
        evidence["status"] = "PASSED"
    except Exception as error:  # noqa: BLE001 - Private runner failures must enter exact cleanup without printing arbitrary exception text.
        evidence["status"] = "FAILED"
        evidence["phase"] = phase
        evidence["error_type"] = type(error).__name__
        if phase == "saved_roundtrip":
            evidence["saved_failure"] = saved_failure_diagnostics(error)
        if isinstance(error, (QualificationError, SourceConnectionQualificationError, SourceMatchingQualificationError, SavedProductQualificationError)):
            evidence["error_detail"] = str(error)
    finally:
        workers_stopped = False
        try:
            if client is not None:
                client.close()
            if context is not None:
                stop_context(context)
            workers_stopped = True
        except Exception:  # noqa: BLE001 - Any failed worker shutdown makes concurrent cleanup unsafe.
            evidence["status"] = "CLEANUP_FAILED"
        for label, config, started, record_id in (
            ("destination", destination, destination_write_started, destination_id),
            ("source", targets.source_seed, source_write_started, source_id),
        ):
            try:
                if not workers_stopped:
                    raise QualificationError("Application workers did not stop")
                if started:
                    _cleanup(config, fixture, record_id)
                elif _fixture_records(Json2ReadConnector(config), fixture):
                    raise QualificationError("Unexpected record appeared before qualification write")
                evidence[f"{label}_cleanup_verified"] = True
            except Exception:  # noqa: BLE001 - Preserve the private cleanup manifest for every unresolved outcome.
                evidence[f"{label}_cleanup_verified"] = False
                evidence["status"] = "CLEANUP_FAILED"
        if evidence.get("source_cleanup_verified") and evidence.get("destination_cleanup_verified"):
            rmtree(trial)
        else:
            print("Private cleanup evidence retained at " + str(manifest), file=sys.stderr)
        evidence["completed_at"] = datetime.now(UTC).isoformat()
    return evidence


def main() -> int:
    args = _arguments()
    args.output_directory.mkdir(parents=True, exist_ok=True)
    result_path = args.output_directory / "result.json"
    try:
        result = qualify(args)
    except Exception as error:  # noqa: BLE001 - The CLI reports only error types because native errors can contain credentials or private values.
        result = {
            "contract": "impodo-odoo-to-odoo-product-acceptance-v2",
            "status": "FAILED",
            "error_type": type(error).__name__,
            "completed_at": datetime.now(UTC).isoformat(),
        }
        if isinstance(error, (QualificationError, SavedProductQualificationError)):
            result["error_detail"] = str(error)
    result_path.write_text(
        json.dumps(result, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get("status") == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
