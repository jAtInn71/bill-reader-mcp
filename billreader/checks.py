"""Plain-code checks on a bill. AI can misread a digit; arithmetic catches many of those."""
import re
from datetime import date, timedelta
from decimal import Decimal

from .models import Bill

TOLERANCE = Decimal("1.00")  # shops often round to the nearest rupee


def _d(value: float | None) -> Decimal:
    return Decimal(str(value or 0))


GSTIN = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]")
DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_check_digit(first_14: str) -> str:
    """The last character of an Indian GSTIN is calculated from the first 14."""
    total = 0
    for position, character in enumerate(first_14):
        product = DIGITS.index(character) * (1 + position % 2)
        total += product // 36 + product % 36
    return DIGITS[-total % 36]


def _gstin_is_wrong(tax_id: str | None) -> bool:
    value = re.sub(r"[\s-]", "", tax_id or "").upper()
    # State code 00 does not exist; the made-up sample bills use it.
    return bool(GSTIN.fullmatch(value)) and value[:2] != "00" and gstin_check_digit(value[:14]) != value[14]


def check_bill(bill: Bill, unclear_fields: list[str] | None = None, today: date | None = None) -> list[str]:
    today = today or date.today()
    warnings = []
    for field, label in (("vendor", "Vendor"), ("bill_date", "Bill date"), ("total", "Total")):
        if getattr(bill, field) is None:
            warnings.append(f"{label} is missing")

    charges = _d(bill.tax) + _d(bill.other_charges) - _d(bill.discount)
    if bill.subtotal is not None and bill.total is not None:
        expected = _d(bill.subtotal) + charges
        # Some bills print prices with tax already inside the subtotal.
        inclusive = expected - _d(bill.tax)
        if min(abs(expected - _d(bill.total)), abs(inclusive - _d(bill.total))) > TOLERANCE:
            warnings.append(f"Total {bill.total:.2f} does not match the parts, which add up to {expected:.2f}")

    if bill.items and all(i.amount is not None for i in bill.items):
        items_sum = sum((_d(i.amount) for i in bill.items), Decimal(0))
        targets = [_d(v) for v in (bill.subtotal, bill.total) if v is not None]
        if bill.subtotal is None and bill.total is not None:
            targets.append(_d(bill.total) - charges)
        if targets and min(abs(items_sum - t) for t in targets) > TOLERANCE:
            warnings.append(f"Items add up to {items_sum:.2f}, which matches neither the subtotal nor the total")

    if bill.tax and bill.total and bill.tax > bill.total > 0:
        warnings.append("Tax is more than the total")
    if _gstin_is_wrong(bill.vendor_tax_id):
        warnings.append("Tax number (GSTIN) has a wrong character")
    if bill.bill_date and bill.bill_date < today - timedelta(days=3 * 365):
        warnings.append("Bill date is more than 3 years ago")
    if bill.bill_date and bill.bill_date > today + timedelta(days=1):
        warnings.append("Bill date is in the future")
    if bill.bill_date and bill.due_date and bill.due_date < bill.bill_date:
        warnings.append("Due date is before the bill date")
    if unclear_fields:
        warnings.append("Hard to read: " + ", ".join(f.replace("_", " ") for f in unclear_fields))
    return warnings
