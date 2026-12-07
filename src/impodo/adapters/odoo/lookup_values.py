"""Exact comparisons for Odoo JSON-2 search_read business keys."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

_CATEGORY_PATH_SEPARATOR = " / "
_MAX_NESTED_CATEGORY_CANDIDATES = 500


class CategoryPathLookupLimitError(ValueError):
    """The candidate names cannot fit inside a bounded Odoo lookup request."""


def bounded_lookup_query(
    model: str,
    domains: Sequence[tuple[tuple[str, str, Any], ...]],
    *,
    maximum_bytes: int,
) -> tuple[list[Any], int]:
    """Build a bounded candidate search for already authorized exact keys."""

    combined: list[Any] = ["|"] * (len(domains) - 1)
    nested_categories = False
    remaining_candidate_bytes = maximum_bytes
    for domain in domains:
        combined.extend(["&"] * (len(domain) - 1))
        category_key = model == "product.category" and any(
            field == "name" and operator == "=" and isinstance(value, str) and value
            for field, operator, value in domain
        )
        for field, operator, value in domain:
            condition = [field, operator, value]
            if (
                model == "product.category" and field == "complete_name"
                and operator == "=" and isinstance(value, str) and value
            ):
                # Odoo 20 searches complete_name as a category name and its
                # descendants. Search the possible literal leaf names instead;
                # both callers compare the returned complete path exactly.
                names, size = _category_path_suffixes(value, remaining_candidate_bytes)
                remaining_candidate_bytes -= size
                combined.append(["name", "in", names])
                nested_categories = True
            elif (
                category_key and field == "parent_id" and operator == "="
                and isinstance(value, str) and _CATEGORY_PATH_SEPARATOR in value
            ):
                # Odoo 20 may search a many2one label by its bare name.
                # Any suffix could be the actual name, including a literal
                # separator. Callers still compare the full returned label.
                names, size = _category_path_suffixes(value, remaining_candidate_bytes)
                remaining_candidate_bytes -= size
                combined.extend(("|", condition, ["parent_id.name", "in", names]))
                nested_categories = True
            else:
                combined.append(condition)
    limit = 2 * len(domains)
    if nested_categories:
        limit = max(limit, _MAX_NESTED_CATEGORY_CANDIDATES)
    return combined, limit


def _category_path_suffixes(value: str, maximum_bytes: int) -> tuple[list[str], int]:
    """Include names containing literal path separators as well as leaf names."""
    suffix_bytes = len(value.encode("utf-8"))
    if suffix_bytes > maximum_bytes:
        raise CategoryPathLookupLimitError("The Odoo category path exceeds the safe lookup request size")
    parts = value.split(_CATEGORY_PATH_SEPARATOR)
    total_bytes = 0
    # Sum the UTF-8 lengths before allocating each successively shorter
    # suffix. This also prevents quadratic allocation on separator-dense paths.
    for part in parts:
        total_bytes += suffix_bytes
        if total_bytes > maximum_bytes:
            raise CategoryPathLookupLimitError("The Odoo category path exceeds the safe lookup request size")
        suffix_bytes -= len(part.encode("utf-8")) + len(_CATEGORY_PATH_SEPARATOR)
    return [_CATEGORY_PATH_SEPARATOR.join(parts[index:]) for index in range(len(parts))], total_bytes


def lookup_values_equal(actual: object, expected: object) -> bool:
    """Compare a reviewed scalar with Odoo's scalar or many2one pair."""

    if expected is None and actual is False:
        return True
    if (
        isinstance(actual, (list, tuple))
        and len(actual) == 2
        and type(actual[0]) is int
    ):
        # JSON-2 represents many2one values as [id, display_name].
        if type(expected) is str:
            return actual[1] == expected
        if type(expected) is int:
            return actual[0] == expected
    return actual == expected
