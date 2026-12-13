"""Shared data structures for every extractor (rules, LLM, spreadsheet, hybrid)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from .normalize import money_str

FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)
MONEY_FIELDS = ("subtotal", "tax", "total")
REQUIRED_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "total")


@dataclass
class FieldValue:
    value: Any = None  # str | date | Decimal | None  - None means "not found", never a guess
    confidence: float = 0.0  # 0..1
    evidence: str | None = None  # verbatim snippet from the source that supports the value

    @property
    def present(self) -> bool:
        return self.value is not None


@dataclass
class LineItemData:
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None


@dataclass
class ExtractionResult:
    fields: dict[str, FieldValue] = field(default_factory=lambda: {f: FieldValue() for f in FIELDS})
    line_items: list[LineItemData] = field(default_factory=list)
    extra: dict[str, FieldValue] = field(default_factory=dict)  # optional + custom fields
    extractor: str = "rules"
    notes: list[str] = field(default_factory=list)  # review reasons raised during extraction
    source_ref: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def get(self, name: str) -> Any:
        return self.fields[name].value

    def set(self, name: str, value: Any, confidence: float, evidence: str | None = None) -> None:
        self.fields[name] = FieldValue(value, confidence if value is not None else 0.0, evidence)

    def to_json(self) -> dict[str, Any]:
        def ser(v: Any) -> Any:
            if isinstance(v, Decimal):
                return money_str(v)
            if isinstance(v, date):
                return v.isoformat()
            return v

        return {
            **{k: ser(fv.value) for k, fv in self.fields.items()},
            "line_items": [
                {
                    "description": li.description,
                    "quantity": ser(li.quantity),
                    "unit_price": ser(li.unit_price),
                    "amount": ser(li.amount),
                }
                for li in self.line_items
            ],
            "extra_fields": {
                k: {"value": ser(fv.value), "confidence": round(fv.confidence, 3), "evidence": fv.evidence}
                for k, fv in self.extra.items()
            },
            "confidence": {k: round(fv.confidence, 3) for k, fv in self.fields.items()},
            "extractor": self.extractor,
            "notes": self.notes,
        }
