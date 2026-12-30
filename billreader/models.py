"""The shape of a bill. The AI, the database, the web page and MCP all share it."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Category = Literal[
    "groceries", "food_and_dining", "utilities", "rent", "travel", "office_supplies",
    "inventory", "medical", "software", "repairs", "other",
]


class Item(BaseModel):
    description: str
    quantity: float | None = None
    amount: float | None = Field(None, description="Line total, not the unit price")


class Bill(BaseModel):
    vendor: str | None = Field(None, description="Business that issued the bill")
    vendor_tax_id: str | None = Field(None, description="GSTIN, VAT or other tax number of the vendor")
    invoice_number: str | None = None
    bill_date: date | None = Field(None, description="YYYY-MM-DD")
    due_date: date | None = Field(None, description="YYYY-MM-DD, only if printed on the bill")
    currency: str = Field("INR", description="Three-letter code such as INR or USD")
    category: Category = "other"
    items: list[Item] = Field(default_factory=list)
    subtotal: float | None = Field(None, description="Amount before tax, discount and other charges")
    discount: float | None = Field(None, description="Positive number")
    tax: float | None = Field(None, description="All taxes added together, e.g. CGST + SGST")
    other_charges: float | None = Field(None, description="Delivery, service charge, round-off (may be negative)")
    total: float | None = Field(None, description="Final amount payable")

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        value = value.strip().upper()
        if len(value) != 3 or not value.isascii() or not value.isalpha():
            raise ValueError("currency must be a three-letter code such as INR")
        return value

    @field_validator("vendor", "vendor_tax_id", "invoice_number")
    @classmethod
    def _blank_is_missing(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class ReadBill(Bill):
    """What the AI returns: a bill plus its own doubts."""

    is_bill: bool = Field(description="False if this is not a bill, invoice or receipt")
    unclear_fields: list[str] = Field(
        description="Names of fields that were hard to read, cut off or guessed. Empty if all are clear."
    )
