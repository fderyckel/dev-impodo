"""Closed Odoo JSON-2 reader for reviewed post-write verification."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from functools import partial
from http.client import HTTPException
from typing import Any
from urllib.parse import quote

from impodo.adapters.odoo.connectors import (
    Json2Config,
    Transport,
    _urllib_transport,
    target_record_read_context,
)
from impodo.adapters.odoo.external_identity import external_lookup_values
from impodo.adapters.odoo.lookup_values import (
    CategoryPathLookupLimitError,
    bounded_lookup_query,
    lookup_values_equal,
)
from impodo.domain.execution.odoo_scope import OdooApiScope
from impodo.domain.mapping.source_record_identity import SOURCE_EXTERNAL_IDS_FIELD
from impodo.domain.odoo.contracts import ConnectorError
from impodo.domain.shared.models import canonical_json_bytes, target_identity_hash

from .request_pacing import (
    REQUEST_WAIT_BUDGET_SECONDS,
    SHARED_JSON2_REQUEST_PACER,
    Json2RequestPacer,
    retry_after_seconds,
)

MAX_READBACK_BODY_BYTES = 1024 * 1024
_EXTERNAL_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z0-9_.-]+")


from impodo.domain.execution.odoo_readback import (
    MAX_READBACK_EXTERNAL_IDS,
    MAX_READBACK_LOOKUPS,
    MAX_READBACK_RECORD_IDS,
    ExternalIdBinding,
    OdooReadbackError,
    ReadbackLookup,
    ReadbackRecord,
)


@dataclass(slots=True)
class Json2ReadbackReader:
    """Read only exact IDs, XML IDs, or service-generated business keys."""

    config: Json2Config
    scope: OdooApiScope
    transport: Transport = _urllib_transport
    request_pacer: Json2RequestPacer = dataclass_field(default_factory=lambda: SHARED_JSON2_REQUEST_PACER)
    _retry_after: float | None = dataclass_field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        """Use the same target cooldown as checking and loading."""
        if self.transport is _urllib_transport:
            self.transport = partial(_urllib_transport, observe_retry_after=self._observe_retry_after)

    def _observe_retry_after(self, value: str | None) -> None:
        self._retry_after = retry_after_seconds(value, now=datetime.now(UTC))

    @property
    def target_hash(self) -> str:
        return target_identity_hash(
            connection_mode=self.config.connection_mode,
            base_url=self.config.base_url,
            database=self.config.database,
        )

    @property
    def scope_hash(self) -> str:
        return self.scope.semantic_hash

    @property
    def imports_external_ids(self) -> bool:
        return self.config.connection_mode == "REMOTE" or any(SOURCE_EXTERNAL_IDS_FIELD in item.lookup_fields for item in self.scope.models)

    def read_ids(
        self,
        model: str,
        identifiers: Sequence[int],
        fields: Sequence[str],
    ) -> tuple[ReadbackRecord, ...]:
        ids = tuple(dict.fromkeys(identifiers))
        if (
            not ids
            or len(ids) > MAX_READBACK_RECORD_IDS
            or any(type(item) is not int or item <= 0 for item in ids)
        ):
            raise OdooReadbackError("Odoo read-back IDs are outside the safe bound")
        clean_fields = self._fields(model, fields)
        return self._search(
            model,
            [["id", "in", list(ids)]],
            clean_fields,
            limit=len(ids),
            permitted_ids=frozenset(ids),
        )

    def find_records(
        self,
        model: str,
        domain: Sequence[tuple[str, str, Any]],
        fields: Sequence[str],
    ) -> tuple[ReadbackRecord, ...]:
        return self.find_records_many(
            model,
            (
                ReadbackLookup(
                    domain=tuple(domain),
                    fields=tuple(fields),
                ),
            ),
        )[0]

    def find_records_many(
        self,
        model: str,
        lookups: Sequence[ReadbackLookup],
    ) -> tuple[tuple[ReadbackRecord, ...], ...]:
        """Resolve up to twenty exact keys with one bounded Odoo request."""

        requested = tuple(lookups)
        if not requested or len(requested) > MAX_READBACK_LOOKUPS:
            raise OdooReadbackError(
                "Odoo read-back keys are outside the safe batch bound"
            )
        permitted_lookup_fields = self.scope.lookup_fields(model)
        if not permitted_lookup_fields:
            raise OdooReadbackError("An exact Odoo read-back key is required")

        if any(field == SOURCE_EXTERNAL_IDS_FIELD for lookup in requested for field, _, _ in lookup.domain):
            if SOURCE_EXTERNAL_IDS_FIELD not in permitted_lookup_fields:
                raise OdooReadbackError("Source record identity is outside the reviewed preview")
            try:
                keys = external_lookup_values(tuple(lookup.domain for lookup in requested), SOURCE_EXTERNAL_IDS_FIELD)
            except ConnectorError as error:
                raise OdooReadbackError(str(error)) from error
            bindings = self.read_external_ids(tuple(sorted(set(keys))))
            if any(binding.model != model for binding in bindings):
                raise OdooReadbackError("A source record External ID belongs to another record type")
            by_key = {binding.external_id: binding.odoo_id for binding in bindings}
            identifiers = frozenset(by_key.values())
            selected_fields = tuple(self._fields(model, lookup.fields) for lookup in requested)
            fields = tuple(sorted({name for group in selected_fields for name in group if name != SOURCE_EXTERNAL_IDS_FIELD}))
            records = self._search(model, [["id", "in", sorted(identifiers)]], fields, limit=len(identifiers) + 1, permitted_ids=identifiers) if identifiers else ()
            by_id = {record.odoo_id: record for record in records}
            if set(by_id) != identifiers:
                raise OdooReadbackError("A source record External ID points to a missing or inaccessible record")
            return tuple(
                (ReadbackRecord(by_key[key], {name: key if name == SOURCE_EXTERNAL_IDS_FIELD else by_id[by_key[key]].values[name] for name in names}),)
                if key in by_key else ()
                for key, names in zip(keys, selected_fields, strict=True)
            )

        normalized_domains = []
        requested_fields = []
        query_fields: set[str] = set()
        for lookup in requested:
            if not lookup.domain:
                raise OdooReadbackError("An exact Odoo read-back key is required")
            normalized = []
            for field, operator, value in lookup.domain:
                if field not in permitted_lookup_fields or operator != "=":
                    raise OdooReadbackError(
                        "Odoo read-back key is outside the reviewed load preview"
                    )
                if (
                    model == "product.category" and field == "complete_name"
                    and (not isinstance(value, str) or not value)
                ):
                    raise OdooReadbackError("An exact Odoo category path is required")
                normalized.append((field, operator, value))
                query_fields.add(field)
            clean_fields = self._fields(model, lookup.fields)
            query_fields.update(clean_fields)
            normalized_domains.append(tuple(normalized))
            requested_fields.append(clean_fields)

        permitted_result_fields = (
            self.scope.read_fields(model) | permitted_lookup_fields
        )
        if not query_fields.issubset(permitted_result_fields):
            raise OdooReadbackError(
                "Odoo read-back fields are outside the reviewed load preview"
            )
        try:
            query_domain, candidate_limit = bounded_lookup_query(model, normalized_domains, maximum_bytes=MAX_READBACK_BODY_BYTES)
        except CategoryPathLookupLimitError as error:
            raise OdooReadbackError(str(error)) from error
        records = self._search(
            model,
            query_domain,
            tuple(sorted(query_fields)),
            limit=candidate_limit + 1,
            permitted_ids=None,
        )
        if len(records) > candidate_limit:
            raise OdooReadbackError(
                "Odoo read-back keys matched too many records safely"
            )
        if model == "product.category" and "complete_name" in query_fields and any(
            not isinstance(record.values["complete_name"], str)
            or not record.values["complete_name"]
            for record in records
        ):
            raise OdooReadbackError("Odoo returned incomplete category path evidence")

        grouped = []
        for domain, fields in zip(
            normalized_domains,
            requested_fields,
            strict=True,
        ):
            matches = tuple(
                ReadbackRecord(
                    odoo_id=record.odoo_id,
                    values={field: record.values[field] for field in fields},
                )
                for record in records
                if _record_matches_lookup(record, domain)
            )
            grouped.append(matches[:2])
        return tuple(grouped)

    def read_external_ids(
        self,
        external_ids: Sequence[str],
    ) -> tuple[ExternalIdBinding, ...]:
        """Resolve only the exact XML IDs committed by one import batch."""

        requested = tuple(external_ids)
        if (
            not requested
            or len(requested) > MAX_READBACK_EXTERNAL_IDS
            or len(set(requested)) != len(requested)
            or any(
                not isinstance(item, str)
                or len(item) > 255
                or _EXTERNAL_ID.fullmatch(item) is None
                for item in requested
            )
        ):
            raise OdooReadbackError(
                "Odoo External-ID read-back is outside the safe bound"
            )

        names_by_module: dict[str, list[str]] = {}
        for external_id in requested:
            module, _separator, name = external_id.partition(".")
            names_by_module.setdefault(module, []).append(name)

        permitted = frozenset(requested)
        found: dict[str, ExternalIdBinding] = {}
        for module, names in names_by_module.items():
            records = self._search(
                "ir.model.data",
                [["module", "=", module], ["name", "in", names]],
                ("module", "name", "model", "res_id"),
                limit=len(names),
                permitted_ids=None,
            )
            for record in records:
                values = record.values
                returned_module = values["module"]
                returned_name = values["name"]
                model = values["model"]
                odoo_id = values["res_id"]
                if (
                    not isinstance(returned_module, str)
                    or not isinstance(returned_name, str)
                    or not isinstance(model, str)
                    or not model
                    or type(odoo_id) is not int
                    or odoo_id <= 0
                ):
                    raise OdooReadbackError(
                        "Odoo verification returned an invalid External ID"
                    )
                external_id = f"{returned_module}.{returned_name}"
                if external_id not in permitted or external_id in found:
                    raise OdooReadbackError(
                        "Odoo verification returned inconsistent External IDs"
                    )
                found[external_id] = ExternalIdBinding(
                    external_id=external_id,
                    model=model,
                    odoo_id=odoo_id,
                )
        return tuple(found[item] for item in requested if item in found)

    def _fields(self, model: str, fields: Sequence[str]) -> tuple[str, ...]:
        permitted = self.scope.read_fields(model)
        clean = tuple(dict.fromkeys(fields))
        if not set(clean).issubset(permitted):
            raise OdooReadbackError(
                "Odoo read-back fields are outside the reviewed load preview"
            )
        return clean

    def _search(
        self,
        model: str,
        domain: Sequence[Any],
        fields: tuple[str, ...],
        *,
        limit: int,
        permitted_ids: frozenset[int] | None,
    ) -> tuple[ReadbackRecord, ...]:
        payload = {
            "domain": list(domain),
            "fields": ["id", *fields],
            "limit": limit,
            "order": "id asc",
            "context": target_record_read_context(self.config.context),
        }
        body = canonical_json_bytes(payload)
        if len(body) > MAX_READBACK_BODY_BYTES:
            raise OdooReadbackError("Odoo read-back request is outside the safe bound")
        url = f"{self.config.base_url}/json/2/{quote(model, safe='.')}/search_read"
        headers = {
            "Authorization": f"bearer {self.config.api_key}",
            "Content-Type": "application/json; charset=utf-8",
            "X-Odoo-Database": self.config.database,
            "User-Agent": "impodo",
        }
        transient_statuses = {500, 502, 503, 504}
        status = 0
        response: object = None
        deadline = self.request_pacer.clock() + REQUEST_WAIT_BUDGET_SECONDS
        for attempt in range(self.config.retries + 1):
            if not self.request_pacer.wait(
                self.target_hash, deadline=deadline,
                minimum_interval=self.config.minimum_request_interval_seconds,
            ):
                raise OdooReadbackError(
                    "Odoo's request cooldown exceeds this waiting window. "
                    "Verification is incomplete; try verification after the cooldown."
                )
            try:
                self._retry_after = None
                status, response = self.transport(
                    url,
                    headers,
                    body,
                    self.config.timeout_seconds,
                    "POST",
                )
            except (HTTPException, OSError, ValueError) as error:
                if attempt >= self.config.retries:
                    raise OdooReadbackError(
                        "Odoo could not be reached for verification"
                    ) from error
            else:
                if status == 429:
                    self.request_pacer.defer(
                        self.target_hash, attempt=attempt, retry_after=self._retry_after,
                    )
                    if attempt < self.config.retries:
                        continue
                    raise OdooReadbackError(
                        "Odoo is limiting verification requests. "
                        "Try verification after the cooldown."
                    )
                if status not in transient_statuses or attempt >= self.config.retries:
                    break
            time.sleep(min(0.25 * (2**attempt), 1.0))
        if status in {401, 403}:
            raise OdooReadbackError("Odoo did not authorize verification")
        if status != 200 or not isinstance(response, list):
            raise OdooReadbackError("Odoo verification returned an invalid result")
        records = []
        seen: set[int] = set()
        for item in response:
            if not isinstance(item, dict) or type(item.get("id")) is not int:
                raise OdooReadbackError("Odoo verification returned an invalid record")
            identifier = int(item["id"])
            if (
                identifier <= 0
                or identifier in seen
                or (permitted_ids is not None and identifier not in permitted_ids)
                or any(field not in item for field in fields)
            ):
                raise OdooReadbackError(
                    "Odoo verification returned inconsistent records"
                )
            seen.add(identifier)
            records.append(
                ReadbackRecord(
                    odoo_id=identifier,
                    values={field: item[field] for field in fields},
                )
            )
        return tuple(records)


def _record_matches_lookup(
    record: ReadbackRecord,
    domain: tuple[tuple[str, str, Any], ...],
) -> bool:
    for field, _operator, expected in domain:
        actual = record.values.get(field)
        if not lookup_values_equal(actual, expected):
            return False
    return True
