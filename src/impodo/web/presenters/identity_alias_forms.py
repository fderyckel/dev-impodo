"""Project bounded reference-mapping drafts without persisting business values."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Protocol

from impodo.domain.mapping.contracts import MAX_VALUE_MAPPINGS, ValueMapping
from impodo.domain.serialization import canonical_json
from impodo.domain.workspace.transfer_identity_aliases import (
    identity_alias_components,
    identity_alias_token,
    normalize_transfer_identity_aliases,
)


class IdentityAliasForm(Protocol):
    """Read exact repeated form values without retaining the request."""

    def getlist(self, key: str) -> Sequence[object]: ...


def identity_alias_slot_count(aliases: Sequence[ValueMapping]) -> int:
    """Offer existing mappings and one additional pair within the shared limit."""

    return min(len(aliases) + 1, MAX_VALUE_MAPPINGS)


def _component_count(key_fields: Sequence[str]) -> int:
    if key_fields and (
        not 2 <= len(key_fields) <= 3 or len(set(key_fields)) != len(key_fields)
    ):
        raise ValueError("Choose two or three distinct composite reference key fields")
    return len(key_fields) or 1


def _input_name(prefix: str, kind: str, row: int, component: int, count: int) -> str:
    return (
        f"{prefix}_{kind}_{row}" if count == 1 else f"{prefix}_{kind}_{row}_{component}"
    )


def identity_alias_form_fields(
    prefix: str,
    slots: int,
    *,
    key_fields: Sequence[str] = (),
) -> set[str]:
    """Admit only the bounded inputs rendered for the retained ordered key fields."""

    if not 1 <= slots <= MAX_VALUE_MAPPINGS:
        raise ValueError("The reference mapping form exceeds its supported size")
    count = _component_count(key_fields)
    fields = {
        _input_name(prefix, kind, index, component, count)
        for index in range(slots)
        for kind in ("source", "target")
        for component in range(count)
    }
    if key_fields:
        fields.add(f"{prefix}_key_fields")
    return fields


def _value(form: IdentityAliasForm, name: str) -> str:
    submitted = form.getlist(name)
    if len(submitted) > 1 or any(not isinstance(value, str) for value in submitted):
        raise ValueError("Enter one source and destination value for each mapping")
    return str(submitted[0]) if submitted else ""


def _draft_parts(token: str, count: int) -> tuple[str, ...]:
    """Decode draft arrays including incomplete components; never accept them as rules."""

    if count == 1:
        return (token,)
    if not token:
        return ("",) * count
    try:
        parts = json.loads(token)
    except (TypeError, ValueError) as error:
        raise ValueError("The composite reference mapping draft changed") from error
    if (
        not isinstance(parts, list)
        or len(parts) != count
        or any(not isinstance(item, str) for item in parts)
    ):
        raise ValueError("The composite reference mapping draft changed")
    return tuple(parts)


def identity_alias_drafts_present(
    drafts: Sequence[tuple[str, str]],
    *,
    key_fields: Sequence[str] = (),
) -> bool:
    """Distinguish empty form slots from preserved partial or complete choices."""

    count = _component_count(key_fields)
    return any(
        part.strip()
        for pair in drafts
        for token in pair
        for part in _draft_parts(token, count)
    )


def identity_alias_form_drafts(
    form: IdentityAliasForm,
    *,
    prefix: str,
    slots: int,
    key_fields: Sequence[str] = (),
) -> tuple[tuple[str, str], ...]:
    """Retain entered components and bind composite fields to their rendered order."""

    allowed = identity_alias_form_fields(prefix, slots, key_fields=key_fields)
    count = _component_count(key_fields)
    if (
        key_fields and any(form.getlist(name) for name in allowed)
        and _value(form, f"{prefix}_key_fields") != canonical_json(tuple(key_fields))
    ):
        raise ValueError(
            "The composite reference key fields changed. Reload before reviewing mappings."
        )
    rows = []
    for index in range(slots):
        values = []
        for kind in ("source", "target"):
            parts = tuple(
                _value(form, _input_name(prefix, kind, index, component, count))
                for component in range(count)
            )
            values.append(parts[0] if count == 1 else canonical_json(parts))
        rows.append((values[0], values[1]))
    return tuple(rows)


def parse_identity_alias_drafts(
    drafts: Sequence[tuple[str, str]],
    *,
    key_fields: Sequence[str] = (),
) -> tuple[ValueMapping, ...]:
    """Require every ordered key component on both sides; blank slots are unused."""

    count = _component_count(key_fields)
    aliases = []
    for source, target in drafts:
        left = _draft_parts(source, count)
        right = _draft_parts(target, count)
        if not any(part.strip() for part in (*left, *right)):
            continue
        if not all(part.strip() for part in (*left, *right)):
            if count == 1:
                raise ValueError(
                    "Enter both the source value and its destination value"
                )
            raise ValueError(
                "Enter both source and destination values for every reference key component"
            )
        aliases.append(
            ValueMapping(identity_alias_token(left), identity_alias_token(right))
        )
    return normalize_transfer_identity_aliases(aliases, key_count=count)


def identity_alias_form_rows(
    aliases: Sequence[ValueMapping] = (),
    *,
    drafts: Sequence[tuple[str, str]] | None = None,
    key_fields: Sequence[str] = (),
) -> tuple[dict[str, object], ...]:
    """Render each exact protected component separately, followed by one blank pair."""

    count = _component_count(key_fields)
    pairs = (
        tuple(
            (_draft_parts(source, count), _draft_parts(target, count))
            for source, target in drafts
        )
        if drafts is not None
        else tuple(
            (
                identity_alias_components(item.source_value, key_count=count),
                identity_alias_components(item.target_value, key_count=count),
            )
            for item in aliases
        )
    )
    if not pairs or drafts is None:
        pairs = (*pairs, (("",) * count, ("",) * count))
    return tuple(
        {
            "index": index,
            "source_value": source[0] if count == 1 else "",
            "target_value": target[0] if count == 1 else "",
            "components": tuple(
                {"index": component, "source_value": left, "target_value": right}
                for component, (left, right) in enumerate(
                    zip(source, target, strict=True)
                )
            ),
        }
        for index, (source, target) in enumerate(pairs[:MAX_VALUE_MAPPINGS])
    )
