"""Reuse governed direct relationship write capability in transfer review and recovery."""

from impodo.domain.odoo_source_scope import is_writable_related_many2one
from impodo.domain.workspace.contracts import SchemaField


def is_transferable_relationship_field(
    field: SchemaField,
    selected_model_names: set[str],
) -> bool:
    """Return whether captured relationship provenance may become a write.

    Odoo-source capture deliberately retains read-only and computed links as
    provenance. Destination matching must not reinterpret those Odoo-managed
    links as fields that a generic transfer should write.
    """

    writable_related_many2one = is_writable_related_many2one(field)
    return bool(
        field.type in {"many2one", "many2many"}
        and field.relation in selected_model_names
        and field.stored is not False
        and (field.related is not True or writable_related_many2one)
        and field.company_dependent is False
        and field.exportable is True
        and not (
            field.computed is True
            and field.has_inverse is not True
            and not writable_related_many2one
        )
        and not (field.readonly and field.has_inverse is not True)
    )
