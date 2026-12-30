"""Steps shared by the web page and the MCP server."""
import hashlib
import sqlite3
from pathlib import Path

from . import config, db
from .extract import MAX_FILE_BYTES, ReadError, file_type, read_bill
from .models import Bill, BillChanges


def file_path(file_hash: str) -> Path:
    folder = config.data_dir() / "files"
    folder.mkdir(exist_ok=True)
    return folder / file_hash


def change_bill(bill_id: int, changes: BillChanges, *, confirmed: bool) -> dict | None:
    """Change only the given fields. Unless the user confirmed the bill, it goes back to 'not reviewed'."""
    old = db.get_bill(bill_id)
    if not old:
        return None
    new = changes.model_dump(exclude_unset=True)
    new = {k: v for k, v in new.items() if v is not None or k not in ("currency", "category", "items")}
    bill = Bill(**{k: old[k] for k in Bill.model_fields} | new)
    unclear = [] if confirmed else [f for f in db.unclear_fields(bill_id) if f not in new]
    return db.update_bill(bill_id, bill, paid=old["paid"], reviewed=confirmed, unclear=unclear)


def inbox_files() -> list[dict]:
    files = sorted(p for p in config.inbox_dir().iterdir() if p.is_file() and not p.name.startswith("."))
    found = []
    for path in files:
        small = path.stat().st_size <= MAX_FILE_BYTES
        bill = db.find_by_hash(hashlib.sha256(path.read_bytes()).hexdigest()) if small else None
        found.append({"name": path.name, "saved_as_bill": bill["id"] if bill else None})
    return found


def import_file(data: bytes, *, allow_blank: bool = False) -> dict:
    """Store a file, read it with AI and save the bill as 'not reviewed'.

    With allow_blank, a failed read still saves an empty bill to fill in by hand.
    """
    kind = file_type(data)
    file_hash = hashlib.sha256(data).hexdigest()
    if existing := db.find_by_hash(file_hash):
        return {"bill": existing, "message": f"This file was already added as bill #{existing['id']}."}

    message, unclear = "", []
    try:
        if not db.claim_ai_read(config.max_reads_per_day()):
            raise ReadError("Today's limit for automatic reading has been reached.")
        result = read_bill(data, may_look_again=lambda: db.claim_ai_read(config.max_reads_per_day()))
        bill, unclear = Bill(**result.model_dump(exclude={"is_bill", "unclear_fields"})), result.unclear_fields
    except ReadError as error:
        if not allow_blank:
            raise
        bill, message = Bill(), f"{error} You can fill in the details yourself."

    file_path(file_hash).write_bytes(data)
    try:
        saved = db.add_bill(bill, unclear=unclear, file_hash=file_hash, file_type=kind)
    except sqlite3.IntegrityError:  # the same file was uploaded twice at once
        saved = db.find_by_hash(file_hash)
    return {"bill": saved, "message": message}


def delete_bill(bill_id: int) -> bool:
    info = db.file_info(bill_id)
    deleted = db.delete_bill(bill_id)
    if deleted and info:
        file_path(info[0]).unlink(missing_ok=True)
    return deleted
