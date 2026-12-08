"""Authorize, check, and protect exact reference mappings through matching POST."""

import asyncio
import unittest
from dataclasses import replace
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.responses import HTMLResponse
from starlette.datastructures import FormData

from impodo.adapters.protected_destination_create_fields import (
    ProtectedDestinationCreateFieldStore,
)
from impodo.adapters.protected_destination_identity_aliases import (
    ProtectedDestinationIdentityAliasStore,
)
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import (
    AuthorizationError,
    Capability,
    CapabilityAuthorizationPolicy,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import WorkspaceStateService
from impodo.web.presenters.identity_alias_forms import (
    identity_alias_drafts_present,
    identity_alias_form_drafts,
    identity_alias_form_rows,
    parse_identity_alias_drafts,
)
from impodo.web.routers.destination_matching import build_destination_matching_router
from tests.application.workspace.test_aliased_odoo_transfer import (
    AliasedTransferFixture,
)
from tests.application.workspace.test_composite_aliased_transfer import (
    SOURCE_KEYS,
    TARGET_KEYS,
    CompositeAliasedTransferFixture,
)
from tests.application.workspace.test_destination_matching import BINDING_HASH
from tests.application.workspace.test_transfer_review import _WorkspaceRepository
from tests.integration.protected_evidence.test_destination_create_fields import _Secrets
from tests.integration.web.test_transfer_load_routes import (
    _endpoint,
    _Queries,
    _request,
)
from tests.support.identity import MutableLocalRequestIdentityResolver

PROJECT = "00000000-0000-0000-0000-000000000091"


class _Access:
    def __init__(self):
        self.denied = set()
        self.calls = []

    def resolve(self, workspace_id, *, actor, capability):
        self.calls.append(capability)
        if capability in self.denied:
            raise AuthorizationError("Denied protected mapping access")
        return SimpleNamespace(project_id=PROJECT)


class DestinationIdentityAliasRouteTests(unittest.TestCase):
    def _context(self, fixture, directory):
        repository = _WorkspaceRepository(fixture.workspace)
        queries = _Queries(repository, fixture.selection, fixture.schema)
        queries.get_current_odoo_relationship_scope = lambda _: None
        protected = ProtectedProjectEvidenceStore(directory, _Secrets())
        source = Mock(wraps=fixture)
        context = SimpleNamespace(
            identity_resolver=MutableLocalRequestIdentityResolver(),
            queries=queries,
            workspace_states=WorkspaceStateService(
                repository, CapabilityAuthorizationPolicy()
            ),
            categorical_coverage=source,
            secret_store=None,
            workspace_access=_Access(),
            destination_identity_aliases=ProtectedDestinationIdentityAliasStore(
                protected
            ),
            destination_create_fields=ProtectedDestinationCreateFieldStore(protected),
            read_identity_probe=lambda *_: fixture.identity,
            destination_match_reader=fixture.reader,
            odoo_provenance=SimpleNamespace(
                read_current_origins=lambda _, *, dataset_id, **__: (
                    None,
                    fixture.origins[dataset_id],
                ),
                read_current_origins_by_dataset=lambda _, *, dataset_ids, **__: {
                    dataset_id: fixture.origins[dataset_id] for dataset_id in dataset_ids
                },
            ),
        )
        return context, repository, source

    @staticmethod
    def _entries(fixture, revision=1):
        return [
            ("csrf_token", "csrf"),
            ("revision", str(revision)),
            ("match_key", f"{fixture.child.dataset_id}::product-code"),
            ("match_key", f"{fixture.parent.dataset_id}::uom-name"),
            ("destination_handling", f"{fixture.child.dataset_id}::transfer"),
            ("destination_handling", f"{fixture.parent.dataset_id}::reuse_only"),
            ("identity_alias_1_source_0", "Parent A"),
            ("identity_alias_1_target_0", "Reviewed parent A"),
        ]

    def _post(self, context, fixture, entries):
        credential = SimpleNamespace(secret="fixture-key", binding_hash=BINDING_HASH)
        with patch(
            "impodo.web.routers.destination_matching.get_target_credential",
            return_value=credential,
        ):
            return asyncio.run(
                _endpoint(
                    build_destination_matching_router(context),
                    "check_destination_matching",
                )(
                    _request("/destination-matching", entries),
                    fixture.workspace.workspace_id,
                )
            )

    def test_composite_mapping_forms_preserve_key_order_and_protected_drafts(self):
        for major in (19, 20):
            with self.subTest(major=major), TemporaryDirectory() as directory:
                fixture = CompositeAliasedTransferFixture(major, aliases=False)
                context, repository, _ = self._context(fixture, directory)
                entries = [
                    pair for pair in self._entries(fixture, fixture.workspace.revision)
                    if not pair[0].startswith("identity_alias_")
                ] + [("match_key_extra", f"{fixture.parent.dataset_id}::region-key")]
                response = self._post(context, fixture, entries)
                self.assertEqual(response.status_code, 303)
                previous = repository.workspace.destination_match_plan
                self.assertTrue(previous.ready)
                fixture.targets["x.scope_parent"] = tuple(
                    replace(record, values={"name": key[0], "x_region": key[1]})
                    for record, key in zip(
                        fixture.targets["x.scope_parent"], TARGET_KEYS, strict=True,
                    )
                )
                entries = [
                    (name, str(repository.workspace.revision) if name == "revision" else value)
                    for name, value in entries
                ] + [
                    ("identity_alias_1_key_fields", canonical_json(("uom-name", "region-key"))),
                    ("identity_alias_1_source_0_0", SOURCE_KEYS[0][0]),
                    ("identity_alias_1_source_0_1", SOURCE_KEYS[0][1]),
                    ("identity_alias_1_target_0_0", TARGET_KEYS[0][0]),
                    ("identity_alias_1_target_0_1", TARGET_KEYS[0][1]),
                ]
                # The unmapped source row still requires an exact existing match.
                fixture.targets["x.scope_parent"] = (
                    fixture.targets["x.scope_parent"][0],
                    replace(
                        fixture.targets["x.scope_parent"][1],
                        values={"name": SOURCE_KEYS[1][0], "x_region": SOURCE_KEYS[1][1]},
                    ),
                )
                response = self._post(context, fixture, entries)
                self.assertEqual(response.status_code, 303)
                saved = repository.workspace.destination_match_plan
                self.assertTrue(saved.ready)
                self.assertIsNone(saved.identity_alias_evidence)
                self.assertNotIn(SOURCE_KEYS[0][1], saved.to_json())
                self.assertNotIn(TARGET_KEYS[0][1], saved.to_json())
                evidence = context.destination_identity_aliases.read(PROJECT, saved)
                self.assertEqual(evidence.values[0].binding.key_fields, ("name", "x_region"))
                post = [
                    (name, str(repository.workspace.revision))
                    if name == "revision" else
                    (name, f"{fixture.parent.dataset_id}::region-key")
                    if name == "match_key" and value.startswith(fixture.parent.dataset_id + "::") else
                    (name, f"{fixture.parent.dataset_id}::uom-name")
                    if name == "match_key_extra" else (name, value)
                    for name, value in entries
                ] + [
                    (f"identity_alias_1_{side}_1_{component}", "")
                    for side in ("source", "target") for component in (0, 1)
                ]
                calls_before = len(fixture.calls)
                with patch(
                    "impodo.web.routers.destination_matching._render_matching",
                    side_effect=lambda *args, **kwargs: HTMLResponse(str(kwargs["error"]), status_code=422),
                ):
                    rejected = self._post(context, fixture, post)
                self.assertEqual(rejected.status_code, 422)
                self.assertIn("restore their reviewed field order", rejected.body.decode())
                self.assertEqual(len(fixture.calls), calls_before)
                self.assertEqual(repository.workspace.destination_match_plan, saved)

    def test_incomplete_composite_draft_preserves_components_without_rule_authority(self):
        keys = ("uom-name", "region-key")
        form = FormData([
            ("alias_key_fields", canonical_json(keys)),
            ("alias_source_0_0", "Shared name"),
            ("alias_source_0_1", "Source A"),
            ("alias_target_0_0", "Different name"),
            ("alias_target_0_1", ""),
        ])
        drafts = identity_alias_form_drafts(
            form, prefix="alias", slots=2, key_fields=keys,
        )
        self.assertTrue(identity_alias_drafts_present(drafts, key_fields=keys))
        rows = identity_alias_form_rows(drafts=drafts, key_fields=keys)
        self.assertEqual(rows[0]["components"], (
            {"index": 0, "source_value": "Shared name", "target_value": "Different name"},
            {"index": 1, "source_value": "Source A", "target_value": ""},
        ))
        self.assertFalse(identity_alias_drafts_present(drafts[1:], key_fields=keys))
        with self.assertRaisesRegex(ValueError, "every reference key component"):
            parse_identity_alias_drafts(drafts, key_fields=keys)

    def test_new_mapping_is_checked_and_encrypted_for_both_majors_and_modes(self):
        for major in (19, 20):
            for mode in ("LOCAL", "REMOTE"):
                with (
                    self.subTest(major=major, mode=mode),
                    TemporaryDirectory() as directory,
                ):
                    fixture = AliasedTransferFixture(major, mode)
                    fixture.targets["x.scope_parent"] = (
                        fixture.targets["x.scope_parent"][0],
                        replace(
                            fixture.targets["x.scope_parent"][1],
                            values={"name": "Parent B"},
                        ),
                    )
                    context, repository, _ = self._context(fixture, directory)
                    response = self._post(
                        context,
                        fixture,
                        self._entries(fixture, fixture.workspace.revision),
                    )
                    self.assertEqual(response.status_code, 303)
                    plan = repository.workspace.destination_match_plan
                    self.assertTrue(plan.ready)
                    self.assertIsNone(plan.identity_alias_evidence)
                    self.assertNotIn("Parent A", plan.to_json())
                    self.assertNotIn("Reviewed parent A", plan.to_json())
                    evidence = context.destination_identity_aliases.read(PROJECT, plan)
                    self.assertEqual(
                        evidence.values[0].aliases[0].target_value, "Reviewed parent A"
                    )
                    self.assertIn(
                        Capability.PROTECTED_EVIDENCE_READ,
                        context.workspace_access.calls,
                    )
                    self.assertIn(
                        Capability.PROTECTED_EVIDENCE_MANAGE,
                        context.workspace_access.calls,
                    )
                    saved_hash = plan.content_hash
                    checked_reads = len(fixture.calls)
                    entries = self._entries(fixture, repository.workspace.revision)[:-2]
                    with patch(
                        "impodo.web.routers.destination_matching._render_matching",
                        return_value=HTMLResponse("incomplete form", status_code=422),
                    ) as render:
                        incomplete = self._post(context, fixture, entries)
                    self.assertEqual(incomplete.status_code, 422)
                    self.assertIn("Reload this page", render.call_args.kwargs["error"])
                    self.assertEqual(
                        repository.workspace.destination_match_plan.content_hash,
                        saved_hash,
                    )
                    self.assertEqual(len(fixture.calls), checked_reads)
                    current_form = [
                        *self._entries(fixture, repository.workspace.revision),
                        ("identity_alias_1_source_1", ""),
                        ("identity_alias_1_target_1", ""),
                    ]
                    repeated = self._post(context, fixture, current_form)
                    self.assertEqual(repeated.status_code, 303)
                    self.assertEqual(
                        repository.workspace.destination_match_plan.identity_alias_bindings[
                            0
                        ].binding.alias_count,
                        1,
                    )

    def test_denied_new_mapping_reads_no_source_keys_target_or_protected_artifact(self):
        for denied in (
            Capability.PROTECTED_EVIDENCE_READ,
            Capability.PROTECTED_EVIDENCE_MANAGE,
        ):
            with self.subTest(denied=denied), TemporaryDirectory() as directory:
                fixture = AliasedTransferFixture()
                context, repository, source = self._context(fixture, directory)
                context.workspace_access.denied.add(denied)
                context.destination_identity_aliases.read = Mock(
                    side_effect=AssertionError("No protected read")
                )
                context.destination_identity_aliases.put = Mock(
                    side_effect=AssertionError("No protected write")
                )
                with self.assertRaises(HTTPException) as rejected:
                    self._post(
                        context,
                        fixture,
                        self._entries(fixture, fixture.workspace.revision),
                    )
                self.assertEqual(rejected.exception.status_code, 403)
                source.source_identity_counts.assert_not_called()
                source.source_key_tuples.assert_not_called()
                self.assertEqual(fixture.calls, [])
                self.assertIsNone(repository.workspace.destination_match_plan)

    def test_failed_target_check_preserves_draft_without_replacing_saved_plan(self):
        with TemporaryDirectory() as directory:
            fixture = AliasedTransferFixture()
            fixture.targets["x.scope_parent"] = (
                fixture.targets["x.scope_parent"][0],
                replace(
                    fixture.targets["x.scope_parent"][1], values={"name": "Parent B"}
                ),
            )
            context, repository, _ = self._context(fixture, directory)
            entries = self._entries(fixture, fixture.workspace.revision)
            entries[-1] = ("identity_alias_1_target_0", "Missing destination")
            with patch(
                "impodo.web.routers.destination_matching._render_matching",
                return_value=HTMLResponse("draft", status_code=422),
            ) as render:
                response = self._post(context, fixture, entries)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(
                render.call_args.kwargs["identity_alias_drafts"][
                    fixture.parent.dataset_id
                ][0],
                ("Parent A", "Missing destination"),
            )
            self.assertIsNone(repository.workspace.destination_match_plan)
            drafts = render.call_args.kwargs["identity_alias_drafts"][
                fixture.parent.dataset_id
            ]
            self.assertEqual(len(identity_alias_form_rows(drafts=drafts)), 1)
            # The failed form retains the same bounded input names for retry.
            retried = self._post(
                context, fixture, self._entries(fixture, fixture.workspace.revision)
            )
            self.assertEqual(retried.status_code, 303)

    def test_missing_artifact_can_be_explicitly_replaced_without_old_decryption(self):
        with TemporaryDirectory() as directory:
            fixture = AliasedTransferFixture()
            fixture.targets["x.scope_parent"] = (
                fixture.targets["x.scope_parent"][0],
                replace(
                    fixture.targets["x.scope_parent"][1], values={"name": "Parent B"}
                ),
            )
            context, repository, _ = self._context(fixture, directory)
            first = self._post(
                context, fixture, self._entries(fixture, fixture.workspace.revision)
            )
            self.assertEqual(first.status_code, 303)
            old_hash = repository.workspace.destination_match_plan.content_hash
            entries = self._entries(fixture, repository.workspace.revision)
            with (
                patch.object(
                    context.destination_identity_aliases,
                    "read",
                    side_effect=WorkspaceError("Missing protected artifact"),
                ) as read,
                patch(
                    "impodo.web.routers.destination_matching._render_matching",
                    return_value=HTMLResponse("repair", status_code=422),
                ),
            ):
                rejected = self._post(context, fixture, entries)
                self.assertEqual(rejected.status_code, 422)
                self.assertEqual(
                    repository.workspace.destination_match_plan.content_hash, old_hash
                )
                read.reset_mock()
                repaired = self._post(
                    context, fixture, [*entries, ("replace_identity_aliases", "yes")]
                )
                self.assertEqual(repaired.status_code, 303)
                read.assert_not_called()
            self.assertTrue(repository.workspace.destination_match_plan.ready)

    def test_half_filled_pair_fails_before_source_or_target_checks(self):
        with TemporaryDirectory() as directory:
            fixture = AliasedTransferFixture()
            context, repository, source = self._context(fixture, directory)
            entries = self._entries(fixture, fixture.workspace.revision)
            entries[-1] = ("identity_alias_1_target_0", "")
            with patch(
                "impodo.web.routers.destination_matching._render_matching",
                return_value=HTMLResponse("draft", status_code=422),
            ) as render:
                response = self._post(context, fixture, entries)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(
                render.call_args.kwargs["identity_alias_drafts"][
                    fixture.parent.dataset_id
                ][0],
                ("Parent A", ""),
            )
            source.source_identity_counts.assert_not_called()
            self.assertEqual(fixture.calls, [])
            self.assertIsNone(repository.workspace.destination_match_plan)


if __name__ == "__main__":
    unittest.main()
