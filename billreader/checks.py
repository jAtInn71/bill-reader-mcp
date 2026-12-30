"""Plain-code checks on a bill. AI can misread a digit; arithmetic catches many of those."""
from datetime import date, timedelta
from decimal import Decimal

from .models import Bill

TOLERANCE = Decimal("1.00")  # shops often round to the nearest rupee


def _d(value: float | None) -> Decimal:
    return Decimal(str(value or 0))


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
        if targets and min(abs(items_sum - t) for t in targets) > TOLERANCE:
            warnings.append(f"Items add up to {items_sum:.2f}, which matches neither the subtotal nor the total")

    if bill.bill_date and bill.bill_date > today + timedelta(days=1):
        warnings.append("Bill date is in the future")
    if bill.bill_date and bill.due_date and bill.due_date < bill.bill_date:
        warnings.append("Due date is before the bill date")
    if unclear_fields:
        warnings.append("Hard to read: " + ", ".join(f.replace("_", " ") for f in unclear_fields))
    return warnings
