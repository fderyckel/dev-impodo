"""Resolve reviewed ancestor keys in batches before native flat-field lookups.

Odoo accepts dotted domains but does not return dotted search_read fields.
Resolve each distinct ancestor from the deepest key outward, then send exact
numeric parent domains only inside the current target operation. Portable
snapshots and journals retain their business references and binding hashes.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from impodo.domain.execution.odoo_readback import (
    MAX_READBACK_LOOKUPS,
    OdooReadbackReader,
    ReadbackLookup,
)
from impodo.domain.execution_snapshot import ExecutionDataset, ExecutionRow
from impodo.domain.shared.models import BusinessReference
from impodo.domain.workspace.errors import WorkspaceError

Domain = tuple[tuple[str, str, Any], ...]
Lookup = Callable[[str, Sequence[Domain]], tuple[tuple[int, ...], ...]]
ReviewedCreateKeys = frozenset[tuple[str, Domain]]


class NestedIdentityLookup:
    """Keep exact related-model paths and ancestor results within one operation."""

    def __init__(
        self,
        rows: Iterable[ExecutionRow],
        metadata: Mapping[str, ExecutionDataset],
        lookup: Lookup,
        *,
        page_size: int,
    ) -> None:
        self.lookup = lookup
        self.page_size = page_size
        self.relations: dict[tuple[str, str], str] = {}
        self.cache: dict[tuple[str, Domain], tuple[int, ...]] = {}
        for row in rows:
            dataset = metadata[row.dataset]
            self._register(
                row.target_model,
                (*dataset.identity_fields, *dataset.scope_fields),
                (*row.business_identity, *row.business_scope),
            )
            for intent in row.fields:
                if intent.kind != "relation":
                    continue
                values = (
                    intent.value if isinstance(intent.value, tuple) else (intent.value,)
                )
                for value in values:
                    if isinstance(value, BusinessReference):
                        self._register(
                            value.model,
                            (
                                *intent.related_identity_fields,
                                *intent.related_scope_fields,
                            ),
                            (*value.key, *value.scope),
                        )

    def _register(
        self, model: str, fields: tuple[str, ...], values: tuple[Any, ...]
    ) -> None:
        for name, value in zip(fields, values, strict=True):
            if not isinstance(value, BusinessReference):
                continue
            previous = self.relations.setdefault((model, name), value.model)
            if previous != value.model:
                raise WorkspaceError(
                    "Reviewed parent identity models conflict",
                    load_failure_code="LOAD_REVIEWED_PARENT_IDENTITY_MODELS_CONFLICT",
                )
            if value.target_fields:
                self._register(
                    value.model,
                    (*value.target_fields, *value.target_scope_fields),
                    (*value.key, *value.scope),
                )

    def translate(self, model: str, domains: Sequence[Domain]) -> tuple[Domain, ...]:
        """Replace only reviewed ancestor paths with exact, uniquely resolved IDs."""

        translated = self._translate(model, domains, frozenset())
        if any(domain is None for domain in translated):
            raise AssertionError("Strict ancestor translation cannot contain an absent branch")
        return tuple(domain for domain in translated if domain is not None)

    def find_existing_matches(
        self, model: str, domains: Sequence[Domain],
    ) -> tuple[tuple[int, ...], ...]:
        """Reuse exact parent and direct reads; no absent ancestor is admitted."""
        return self.find_create_matches(model, domains, reviewed_creates=frozenset())

    def find_create_matches(
        self, model: str, domains: Sequence[Domain], *, reviewed_creates: ReviewedCreateKeys,
    ) -> tuple[tuple[int, ...], ...]:
        """Prove absence without querying children of an absent incoming parent.

        The caller qualifies the incoming dependency before authorizing any
        missing ancestor. A missing branch is not a numeric Odoo predicate.
        This cache is confined to the read-only create verification operation.
        """
        pending = tuple(dict.fromkeys(
            domain for domain in domains if (model, domain) not in self.cache
        ))
        translated = self._translate(model, pending, reviewed_creates)
        matches = self._lookup_pending(model, pending, translated)
        if len(matches) != len(pending):
            raise WorkspaceError(
                "Odoo returned an incomplete create-key check",
                load_failure_code="LOAD_ODOO_RETURNED_AN_INCOMPLETE_CREATE_KEY_CHECK",
            )
        self.cache.update({(model, domain): result for domain, result in zip(pending, matches, strict=True)})
        return tuple(self.cache[(model, domain)] for domain in domains)

    def _lookup_pending(
        self, model: str, originals: Sequence[Domain], domains: Sequence[Domain | None],
    ) -> tuple[tuple[int, ...], ...]:
        # Recursive translation may itself have resolved an original in this
        # batch. Reuse those exact results rather than reading common roots twice.
        pending = tuple(
            (original, domain) for original, domain in zip(originals, domains, strict=True)
            if (model, original) not in self.cache
        )
        present = tuple(domain for _, domain in pending if domain is not None)
        matches = self.lookup(model, present) if present else ()
        if len(matches) != len(present):
            # The owning check translates an incomplete result into its
            # existing actionable failure reason; never align partial rows.
            return ()
        results = iter(matches)
        found = {
            original: () if domain is None else next(results)
            for original, domain in pending
        }
        return tuple(
            self.cache[(model, original)] if (model, original) in self.cache else found[original]
            for original in originals
        )

    def _translate(
        self, model: str, domains: Sequence[Domain], reviewed_creates: ReviewedCreateKeys,
    ) -> tuple[Domain | None, ...]:
        split: list[
            tuple[list[tuple[str, str, Any]], dict[str, list[tuple[str, str, Any]]]]
        ] = []
        wanted: dict[str, set[Domain]] = {}
        for domain in domains:
            direct: list[tuple[str, str, Any]] = []
            parents: dict[str, list[tuple[str, str, Any]]] = {}
            for field, operator, value in domain:
                head, separator, remaining = field.partition(".")
                if not separator:
                    direct.append((head, operator, value))
                    continue
                related_model = self.relations.get((model, head))
                if related_model is None:
                    raise WorkspaceError(
                        "An ancestor lookup is outside the reviewed identity",
                        load_failure_code="LOAD_AN_ANCESTOR_LOOKUP_IS_OUTSIDE_THE_REVIEWED_IDENTITY",
                    )
                parents.setdefault(head, []).append((remaining, operator, value))
            for head, conditions in parents.items():
                wanted.setdefault(self.relations[(model, head)], set()).add(
                    tuple(conditions)
                )
            split.append((direct, parents))
        for related_model, required in sorted(wanted.items()):
            pending = tuple(
                sorted(
                    (
                        domain
                        for domain in required
                        if (related_model, domain) not in self.cache
                    ),
                    key=repr,
                )
            )
            if not pending:
                continue
            translated = self._translate(related_model, pending, reviewed_creates)
            for start in range(0, len(pending), self.page_size):
                originals = pending[start : start + self.page_size]
                results = self._lookup_pending(
                    related_model, originals, translated[start : start + self.page_size]
                )
                if len(results) != len(originals):
                    raise WorkspaceError(
                        "Odoo returned incomplete ancestor identities",
                        load_failure_code="LOAD_ODOO_RETURNED_INCOMPLETE_ANCESTOR_IDENTITIES",
                    )
                for original, identifiers in zip(originals, results, strict=True):
                    self._require_ancestor_match(related_model, original, identifiers, reviewed_creates)
                    self.cache[(related_model, original)] = identifiers
        result: list[Domain | None] = []
        for direct, parents in split:
            missing = False
            for head, conditions in parents.items():
                related_model = self.relations[(model, head)]
                original = tuple(conditions)
                identifiers = self.cache[(related_model, original)]
                self._require_ancestor_match(related_model, original, identifiers, reviewed_creates)
                if identifiers:
                    direct.append((head, "=", identifiers[0]))
                else:
                    missing = True
            result.append(None if missing else tuple(direct))
        return tuple(result)

    @staticmethod
    def _require_ancestor_match(
        model: str, original: Domain, identifiers: tuple[int, ...], reviewed_creates: ReviewedCreateKeys,
    ) -> None:
        if len(identifiers) != 1 and (identifiers or (model, original) not in reviewed_creates):
            raise WorkspaceError(
                "An ancestor business key is missing or ambiguous; compare again",
                load_failure_code="LOAD_AN_ANCESTOR_BUSINESS_KEY_IS_MISSING_OR_AMBIGUOUS_COMPARE_AGAIN",
            )


def readback_identity_lookup(
    rows: Iterable[ExecutionRow],
    metadata: Mapping[str, ExecutionDataset],
    reader: OdooReadbackReader,
) -> NestedIdentityLookup:
    """Use the bounded read-back port for temporary ancestor ID resolution."""

    def lookup(model: str, domains: Sequence[Domain]) -> tuple[tuple[int, ...], ...]:
        return tuple(
            tuple(record.odoo_id for record in records)
            for records in reader.find_records_many(
                model, tuple(ReadbackLookup(domain=domain) for domain in domains)
            )
        )

    return NestedIdentityLookup(rows, metadata, lookup, page_size=MAX_READBACK_LOOKUPS)
