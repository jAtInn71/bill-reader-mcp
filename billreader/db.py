"""SQLite storage. Money is stored as whole paise/cents so sums are exact."""
import json
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from . import config
from .checks import check_bill
from .models import Bill

MONEY = ("subtotal", "discount", "tax", "other_charges", "total")
TEXT = ("vendor", "vendor_tax_id", "invoice_number", "bill_date", "due_date", "currency", "category")

SCHEMA = """
CREATE TABLE IF NOT EXISTS bills (
    id INTEGER PRIMARY KEY,
    vendor TEXT, vendor_tax_id TEXT, invoice_number TEXT,
    bill_date TEXT, due_date TEXT,
    currency TEXT NOT NULL, category TEXT NOT NULL,
    subtotal INTEGER, discount INTEGER, tax INTEGER, other_charges INTEGER, total INTEGER,
    items TEXT NOT NULL, unclear TEXT NOT NULL DEFAULT '[]',
    paid INTEGER NOT NULL DEFAULT 0, reviewed INTEGER NOT NULL DEFAULT 0,
    file_hash TEXT UNIQUE, file_type TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS bills_date ON bills(bill_date);
CREATE TABLE IF NOT EXISTS ai_reads (day TEXT PRIMARY KEY, count INTEGER NOT NULL);
"""


@contextmanager
def connect():
    connection = sqlite3.connect(config.data_dir() / "bills.db", timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.executescript(SCHEMA)
        with connection:
            yield connection
    finally:
        connection.close()


def _minor(value: float | None) -> int | None:
    if value is None:
        return None
    return int((Decimal(str(value)) * 100).to_integral_value(ROUND_HALF_UP))


def _major(value: int | None) -> float | None:
    return None if value is None else value / 100


def _columns(bill: Bill) -> dict:
    values = bill.model_dump(mode="json")
    row = {k: values[k] for k in TEXT} | {k: _minor(values[k]) for k in MONEY}
    row["items"] = json.dumps(values["items"], ensure_ascii=False)
    return row


def _plain(text: str | None) -> str:
    """'INV-001 ' and 'inv 001' are the same thing: ignore case, spaces and punctuation."""
    return "".join(c for c in (text or "").casefold() if unicodedata.category(c)[0] not in "PZSC")


def _same_bill(a, b) -> bool:
    if a["total"] != b["total"] or a["currency"] != b["currency"] or _plain(a["vendor"]) != _plain(b["vendor"]):
        return False
    if a["invoice_number"] and b["invoice_number"]:
        return _plain(a["invoice_number"]) == _plain(b["invoice_number"])
    return a["bill_date"] is not None and a["bill_date"] == b["bill_date"]


def _duplicates(connection, row) -> list[int]:
    """Same vendor and total, plus the same invoice number or (when a number is missing) the same date."""
    if not row["vendor"] or row["total"] is None:
        return []
    same_total = connection.execute("SELECT * FROM bills WHERE total = ? AND id IS NOT ?", (row["total"], row["id"]))
    return [r["id"] for r in same_total if _same_bill(row, r)]


def find_duplicate(bill: Bill) -> dict | None:
    """A saved bill that looks like this one."""
    with connect() as c:
        found = _duplicates(c, _columns(bill) | {"id": None})
    return get_bill(found[0]) if found else None


def _to_dict(connection, row) -> dict:
    bill = Bill(**{k: row[k] for k in TEXT}, **{k: _major(row[k]) for k in MONEY}, items=json.loads(row["items"]))
    warnings = check_bill(bill, [] if row["reviewed"] else json.loads(row["unclear"]))
    if duplicates := _duplicates(connection, row):
        warnings.append("Possible duplicate of bill " + ", ".join(f"#{i}" for i in duplicates))
    return {
        "id": row["id"], **bill.model_dump(mode="json"), "paid": bool(row["paid"]),
        "reviewed": bool(row["reviewed"]), "has_file": bool(row["file_hash"]), "warnings": warnings,
    }


def add_bill(bill: Bill, *, unclear=(), reviewed=False, paid=False, file_hash=None, file_type=None) -> dict:
    row = _columns(bill) | {
        "unclear": json.dumps(list(unclear)), "reviewed": int(reviewed), "paid": int(paid),
        "file_hash": file_hash, "file_type": file_type,
    }
    names = ", ".join(row)
    with connect() as c:
        new = c.execute(f"INSERT INTO bills ({names}) VALUES ({', '.join(':' + k for k in row)})", row)
        return _to_dict(c, c.execute("SELECT * FROM bills WHERE id = ?", (new.lastrowid,)).fetchone())


def get_bill(bill_id: int) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM bills WHERE id = ?", (bill_id,)).fetchone()
        return _to_dict(c, row) if row else None


def update_bill(bill_id: int, bill: Bill, *, paid: bool, reviewed=True, unclear=()) -> dict | None:
    """Saving from the review screen also marks the bill as reviewed."""
    row = _columns(bill) | {"paid": int(paid), "reviewed": int(reviewed), "unclear": json.dumps(list(unclear))}
    with connect() as c:
        c.execute(f"UPDATE bills SET {', '.join(f'{k} = :{k}' for k in row)} WHERE id = :id", row | {"id": bill_id})
    return get_bill(bill_id)


def set_paid(bill_id: int, paid: bool) -> dict | None:
    with connect() as c:
        c.execute("UPDATE bills SET paid = ? WHERE id = ?", (int(paid), bill_id))
    return get_bill(bill_id)


def unclear_fields(bill_id: int) -> list[str]:
    with connect() as c:
        row = c.execute("SELECT unclear FROM bills WHERE id = ?", (bill_id,)).fetchone()
    return json.loads(row["unclear"]) if row else []


def delete_bill(bill_id: int) -> bool:
    with connect() as c:
        return c.execute("DELETE FROM bills WHERE id = ?", (bill_id,)).rowcount > 0


def file_info(bill_id: int) -> tuple[str, str] | None:
    with connect() as c:
        row = c.execute("SELECT file_hash, file_type FROM bills WHERE id = ?", (bill_id,)).fetchone()
    return (row["file_hash"], row["file_type"]) if row and row["file_hash"] else None


def find_by_hash(file_hash: str) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM bills WHERE file_hash = ?", (file_hash,)).fetchone()
        return _to_dict(c, row) if row else None


def _filters(start=None, end=None, category=None, text=None, paid=None, min_total=None, max_total=None):
    where, args = ["1 = 1"], []
    if start:
        where.append("bill_date >= ?"); args.append(str(start))
    if end:
        where.append("bill_date <= ?"); args.append(str(end))
    if category:
        where.append("category = ?"); args.append(category)
    if paid is not None:
        where.append("paid = ?"); args.append(int(paid))
    if min_total is not None:
        where.append("total >= ?"); args.append(_minor(min_total))
    if max_total is not None:
        where.append("total <= ?"); args.append(_minor(max_total))
    for word in (text or "").split():  # every word must appear somewhere, in any order
        safe = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("""(vendor LIKE ? ESCAPE '\\' OR invoice_number LIKE ? ESCAPE '\\' OR vendor_tax_id LIKE ? ESCAPE '\\'
            OR EXISTS (SELECT 1 FROM json_each(bills.items)
                       WHERE json_extract(value, '$.description') LIKE ? ESCAPE '\\'))""")
        args += [f"%{safe}%"] * 4
    return " AND ".join(where), args


def search_bills(*, limit: int | None = 50, **filters) -> list[dict]:
    where, args = _filters(**filters)
    with connect() as c:
        rows = c.execute(
            f"SELECT * FROM bills WHERE {where} ORDER BY bill_date DESC, id DESC LIMIT ?",
            [*args, -1 if limit is None else limit],
        ).fetchall()
        return [_to_dict(c, r) for r in rows]


def count_bills(**filters) -> int:
    where, args = _filters(**filters)
    with connect() as c:
        return c.execute(f"SELECT count(*) FROM bills WHERE {where}", args).fetchone()[0]


def item_spending(text: str, *, limit: int = 50, **filters) -> dict:
    """What was spent on matching items only, not on the whole bills that contain them."""
    words = text.casefold().split()
    totals, lines, no_amount = {}, [], 0
    for bill in search_bills(text=text, limit=None, **filters) if words else []:
        for item in bill["items"]:
            if not all(w in item["description"].casefold() for w in words):
                continue
            if item["amount"] is None:
                no_amount += 1
                continue
            total = totals.setdefault(bill["currency"], {"currency": bill["currency"], "total": 0, "lines": 0})
            total["total"] += _minor(item["amount"])
            total["lines"] += 1
            lines.append({"bill_id": bill["id"], "vendor": bill["vendor"], "bill_date": bill["bill_date"],
                          "currency": bill["currency"], **item})
    return {
        "totals": [t | {"total": _major(t["total"])} for t in totals.values()],
        "lines": lines[:limit], "lines_not_shown": max(0, len(lines) - limit), "lines_left_out_no_amount": no_amount,
        "note": "Line totals as printed. Bill-level tax and discount are not included.",
    }


def spending_summary(group_by: str = "category", **filters) -> dict:
    """Totals per currency. Different currencies are never added together."""
    column = {"category": "category", "vendor": "coalesce(vendor, 'Unknown')",
              "month": "coalesce(substr(bill_date, 1, 7), 'No date')"}[group_by]
    where, args = _filters(**filters)
    undated, undated_args = _filters(**filters | {"start": None, "end": None})
    has_period = bool(filters.get("start") or filters.get("end"))
    with connect() as c:
        groups = c.execute(
            f"""SELECT currency, {column} AS name, sum(total) AS total, count(*) AS bills FROM bills
                WHERE {where} AND total IS NOT NULL GROUP BY currency, name ORDER BY currency, total DESC""", args
        ).fetchall()
        totals = c.execute(
            f"""SELECT currency, sum(total) AS total, sum(tax) AS tax, count(*) AS bills FROM bills
                WHERE {where} AND total IS NOT NULL GROUP BY currency ORDER BY bills DESC""", args
        ).fetchall()
        quality = c.execute(
            f"SELECT coalesce(sum(reviewed = 0), 0) AS a, coalesce(sum(total IS NULL), 0) AS b FROM bills WHERE {where}",
            args,
        ).fetchone()
        no_date = c.execute(f"SELECT count(*) FROM bills WHERE {undated} AND bill_date IS NULL", undated_args).fetchone()[0]
        rows = c.execute(f"SELECT * FROM bills WHERE {where} AND total IS NOT NULL AND vendor IS NOT NULL ORDER BY id", args)
        by_total, repeated = {}, []
        for row in rows:
            earlier = by_total.setdefault((row["total"], row["currency"]), [])
            if any(_same_bill(row, e) for e in earlier):
                repeated.append(row["id"])
            earlier.append(row)
    merged = {}  # "FRESH MART" and "Fresh Mart" are one shop
    for g in groups:
        key = (g["currency"], _plain(g["name"]) if group_by == "vendor" else g["name"])
        if key in merged:
            merged[key]["total"] += g["total"]
            merged[key]["bills"] += g["bills"]
        else:
            merged[key] = dict(g)
    groups = sorted(merged.values(), key=lambda g: (g["currency"], -g["total"]))
    return {
        "totals": [dict(r) | {"total": _major(r["total"]), "tax": _major(r["tax"] or 0)} for r in totals],
        "group_by": group_by,
        "groups": [g | {"total": _major(g["total"])} for g in groups],
        "bills_not_reviewed": quality["a"],
        "bills_left_out_no_total": quality["b"],
        "bills_left_out_no_date": no_date if has_period else 0,
        "possible_duplicates_counted": repeated,
    }


def upcoming_dues(days: int = 7, today: date | None = None) -> list[dict]:
    """Unpaid bills due within `days`, including overdue ones."""
    today = today or date.today()
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM bills WHERE paid = 0 AND due_date IS NOT NULL AND due_date <= ? ORDER BY due_date",
            (str(today + timedelta(days=days)),),
        ).fetchall()
        return [_to_dict(c, r) | {"overdue": r["due_date"] < str(today)} for r in rows]


def dues_summary(days: int = 7, today: date | None = None) -> dict:
    bills = upcoming_dues(days, today)
    totals = {}
    for bill in bills:
        if bill["total"] is not None:
            totals[bill["currency"]] = totals.get(bill["currency"], 0) + _minor(bill["total"])
    return {"totals": [{"currency": k, "total": _major(v)} for k, v in totals.items()],
            "overdue": sum(b["overdue"] for b in bills), "bills": bills}


def claim_ai_read(limit: int) -> bool:
    """Count one paid AI read for today. False if the daily limit is used up."""
    with connect() as c:
        return c.execute(
            """INSERT INTO ai_reads SELECT ?, 1 WHERE ? > 0
               ON CONFLICT(day) DO UPDATE SET count = count + 1 WHERE count < ?""",
            (str(date.today()), limit, limit),
        ).rowcount > 0
