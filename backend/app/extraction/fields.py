"""Field catalog for configurable extraction ("Extraction Profiles").

The eight core fields required by the assignment are always extracted. Users can add
optional catalog fields (due date, PO number, tax IDs, bank account...) or any custom
label they type ("Container No", "LC Number"). Custom fields are located by their
label in the document; if the label is not there, the value stays null."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    kind: str  # id | date | money | text | name
    labels: tuple[str, ...] = ()  # regex fragments that introduce the value
    exclude: tuple[str, ...] = ()  # skip a line containing any of these
    core: bool = False
    description: str = ""
    group: str = "Invoice"


CORE_FIELDS: dict[str, FieldSpec] = {
    f.key: f
    for f in [
        FieldSpec("invoice_number", "Invoice Number", "id", core=True, description="Unique invoice identifier"),
        FieldSpec("invoice_date", "Invoice Date", "date", core=True, description="Date the invoice was issued"),
        FieldSpec("supplier_name", "Supplier Name", "name", core=True, group="Parties"),
        FieldSpec("customer_name", "Customer Name", "name", core=True, group="Parties"),
        FieldSpec("subtotal", "Subtotal", "money", core=True, group="Amounts"),
        FieldSpec("tax", "Tax / VAT", "money", core=True, group="Amounts"),
        FieldSpec("total", "Total", "money", core=True, group="Amounts"),
        FieldSpec("currency", "Currency", "text", core=True, group="Amounts"),
    ]
}

OPTIONAL_FIELDS: dict[str, FieldSpec] = {
    f.key: f
    for f in [
        FieldSpec(
            "due_date", "Due Date", "date",
            labels=(r"due\s*date", r"payment\s*due(?:\s*date)?", r"due\s*on", r"pay\s*by"),
            description="Payment deadline",
        ),
        FieldSpec(
            "po_number", "PO Number", "id",
            labels=(r"p\.?\s?o\.?\s*(?:no|number|#)\.?", r"purchase\s*order(?:\s*(?:no|number|#))?\.?", r"order\s*(?:no|number|#)\.?"),
            description="Purchase-order reference for 3-way matching",
        ),
        FieldSpec(
            "payment_terms", "Payment Terms", "text",
            labels=(r"payment\s*terms", r"terms(?:\s*of\s*payment)?"),
            description="e.g. Net 30",
        ),
        FieldSpec(
            "supplier_tax_id", "Supplier VAT / BIN / Tax ID", "id",
            labels=(r"vat\s*(?:reg(?:istration)?\.?\s*)?(?:no|number|id|#)\.?", r"\bbin\b(?:\s*no\.?)?", r"tax\s*id", r"\btin\b", r"gstin", r"\btrn\b"),
            group="Parties", description="Seller registration number",
        ),
        FieldSpec(
            "customer_tax_id", "Customer VAT / BIN / Tax ID", "id",
            labels=(r"customer\s*(?:vat|bin|tax\s*id|tin)", r"buyer\s*(?:vat|bin|tax\s*id|tin)"),
            group="Parties", description="Buyer registration number",
        ),
        FieldSpec("supplier_address", "Supplier Address", "text", group="Parties", description="Address block under the supplier name"),
        FieldSpec(
            "bank_account", "Bank Account / IBAN", "id",
            labels=(r"iban", r"a/?c\s*(?:no|number)\.?", r"account\s*(?:no|number)\.?", r"bank\s*account"),
            group="Payment",
        ),
        FieldSpec("swift_code", "SWIFT / BIC", "id", labels=(r"swift(?:\s*code)?", r"\bbic\b"), group="Payment"),
        FieldSpec("discount", "Discount", "money", labels=(r"discount",), group="Amounts"),
        FieldSpec(
            "shipping", "Shipping / Freight", "money",
            labels=(r"shipping(?:\s*(?:charges?|cost|fee))?", r"freight", r"delivery\s*charges?", r"carriage"),
            group="Amounts",
        ),
    ]
}  # fmt: skip

CUSTOM_PREFIX = "custom:"


@dataclass
class FieldRequest:
    """What the user asked to extract for one upload."""

    optional: list[str] = field(default_factory=list)  # keys from OPTIONAL_FIELDS
    custom: list[str] = field(default_factory=list)  # free-text labels

    @property
    def specs(self) -> list[FieldSpec]:
        out = [OPTIONAL_FIELDS[k] for k in self.optional if k in OPTIONAL_FIELDS]
        for label in self.custom:
            out.append(custom_spec(label))
        return out

    def to_json(self) -> dict:
        return {"optional": self.optional, "custom": self.custom}

    @classmethod
    def from_json(cls, data: dict | None) -> FieldRequest:
        data = data or {}
        return cls(
            optional=[k for k in data.get("optional", []) if k in OPTIONAL_FIELDS],
            custom=[c for c in data.get("custom", []) if isinstance(c, str) and c.strip()],
        )


def custom_key(label: str) -> str:
    return CUSTOM_PREFIX + re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")


def custom_spec(label: str) -> FieldSpec:
    label = re.sub(r"\s+", " ", label.strip())[:80]
    words = [re.escape(w) for w in re.split(r"[\s._/-]+", label) if w]
    pattern = r"[\s._/-]*".join(words) + r"\.?"
    return FieldSpec(custom_key(label), label, "text", labels=(pattern,), group="Custom")


def catalog() -> list[dict]:
    rows = []
    for spec in list(CORE_FIELDS.values()) + list(OPTIONAL_FIELDS.values()):
        rows.append(
            {
                "key": spec.key,
                "label": spec.label,
                "type": spec.kind,
                "core": spec.core,
                "group": spec.group,
                "description": spec.description,
            }
        )
    return rows
