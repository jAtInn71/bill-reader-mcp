"""The shape of a bill. The AI, the database, the web page and MCP all share it."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Category = Literal[
    "groceries", "food_and_dining", "utilities", "rent", "travel", "office_supplies",
    "inventory", "medical", "software", "repairs", "other",
]


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(description="Item name as printed")
    quantity: float | None = None
    amount: float | None = Field(None, description="Line total, not the unit price")


class Bill(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not silently lost

    vendor: str | None = Field(None, description="Business that issued the bill, not the customer")
    vendor_tax_id: str | None = Field(None, description="GSTIN, VAT or other tax number of the vendor")
    invoice_number: str | None = None
    bill_date: date | None = Field(None, description="YYYY-MM-DD")
    due_date: date | None = Field(None, description="YYYY-MM-DD, only if printed on the bill")
    currency: str = Field("INR", description="Three-letter code such as INR or USD")
    category: Category = "other"
    items: list[Item] = Field(default_factory=list)
    subtotal: float | None = Field(None, description="Amount before tax, discount and other charges")
    discount: float | None = Field(None, description="Positive number, e.g. 50 for a printed -50")
    tax: float | None = Field(None, description="All taxes added together, e.g. CGST + SGST")
    other_charges: float | None = Field(None, description="Delivery, service charge, round-off (may be negative)")
    total: float | None = Field(None, description="Final amount of this bill; not cash given, change or an old balance")

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        value = value.strip().upper()
        if len(value) != 3 or not value.isascii() or not value.isalpha():
            raise ValueError("currency must be a three-letter code such as INR")
        return value

    @field_validator("discount")
    @classmethod
    def _positive(cls, value: float | None) -> float | None:
        return None if value is None else abs(value)

    @field_validator("vendor", "vendor_tax_id", "invoice_number")
    @classmethod
    def _blank_is_missing(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class BillChanges(Bill):
    """Corrections to a saved bill. Fields left out stay as they are; null clears a field."""

    currency: str | None = None
    category: Category | None = None
    items: list[Item] | None = Field(None, description="The full corrected list; it replaces the old one")

    @field_validator("currency", mode="wrap")
    @classmethod
    def _optional_currency(cls, value, handler):
        return None if value is None else handler(value)


class ReadBill(Bill):
    """What the AI returns: a bill plus its own doubts."""

    is_bill: bool = Field(description="False if this is not a bill, invoice or receipt")
    unclear_fields: list[str] = Field(
        description="Names of fields that were hard to read, cut off or guessed. Empty if all are clear."
    )
