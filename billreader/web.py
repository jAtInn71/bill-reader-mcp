"""Web app: upload bills, check what the AI read, search and export.

Run locally with:  uvicorn billreader.web:app
"""
import hashlib
import hmac
import io
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from mcp.server.transport_security import TransportSecuritySettings
from openpyxl import Workbook
from openpyxl.styles import Font
from pydantic import BaseModel

from . import config, db, service
from .extract import MAX_FILE_BYTES, ReadError
from .mcp_server import build_server
from .models import Bill, Category

STATIC = Path(__file__).parent / "static"
COOKIE = "session"
SESSION_SECONDS = 7 * 24 * 3600
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "testserver"}
PUBLIC_PATHS = {"/", "/health", "/api/login", "/api/session"}

if config.online() and len(config.app_password()) < 10:
    raise SystemExit("Set APP_PASSWORD (10 or more characters) before running online.")
if config.mcp_token() and len(config.mcp_token()) < 24:
    raise SystemExit("MCP_TOKEN must have at least 24 characters.")

mcp_app = None
if config.mcp_token():
    mcp_app = build_server(local=False).streamable_http_app(
        stateless_http=True, json_response=True,
        # Every request needs the secret token, which a hostile web page cannot send.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


@asynccontextmanager
async def lifespan(_app):
    if mcp_app:
        async with mcp_app.router.lifespan_context(mcp_app):
            yield
    else:
        yield


app = FastAPI(title="Bill Reader", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
if mcp_app:
    app.router.routes.extend(mcp_app.routes)

login_attempts: dict[str, deque] = defaultdict(deque)


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def _sign(expires: str) -> str:
    # The key comes from the password, so changing the password signs everyone out.
    key = hashlib.scrypt(config.app_password().encode(), salt=b"bill-reader-session", n=2**14, r=8, p=1)
    return hmac.new(key, expires.encode(), "sha256").hexdigest()


def _signed_in(request: Request) -> bool:
    if not config.app_password():
        return True
    expires, _, signature = request.cookies.get(COOKIE, "").partition(".")
    return expires.isdigit() and int(expires) > time.time() and _same(signature, _sign(expires))


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path

    def refuse(status, message):
        return JSONResponse({"detail": message}, status)

    if path == "/mcp":
        if not _same(request.headers.get("authorization", ""), f"Bearer {config.mcp_token()}"):
            return refuse(401, "Missing or wrong token")
        return await call_next(request)

    # Without a password only this computer may connect (also stops DNS rebinding).
    if not config.app_password() and request.url.hostname not in LOCAL_HOSTS:
        return refuse(403, "Set APP_PASSWORD to use this from another address")
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and urlsplit(origin).netloc != request.headers.get("host"):
        return refuse(403, "Request came from another website")
    if path not in PUBLIC_PATHS and not _signed_in(request):
        return refuse(401, "Please sign in")
    if int(request.headers.get("content-length") or 0) > MAX_FILE_BYTES + 100_000:
        return refuse(413, "File is too large. The limit is 15 MB.")

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


class Login(BaseModel):
    password: str


class BillUpdate(BaseModel):
    bill: Bill
    paid: bool = False


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/session")
def session(request: Request):
    return {"signed_in": _signed_in(request), "password_needed": bool(config.app_password())}


@app.post("/api/login")
def login(body: Login, request: Request, response: Response):
    attempts = login_attempts[request.client.host if request.client else "?"]
    now = time.time()
    while attempts and attempts[0] < now - 300:
        attempts.popleft()
    if len(attempts) >= 10:
        raise HTTPException(429, "Too many attempts. Try again in 5 minutes.")
    if not config.app_password() or not _same(body.password, config.app_password()):
        attempts.append(now)
        raise HTTPException(401, "Wrong password")
    attempts.clear()
    expires = str(int(now + SESSION_SECONDS))
    response.set_cookie(COOKIE, f"{expires}.{_sign(expires)}", max_age=SESSION_SECONDS,
                        httponly=True, samesite="strict", secure=config.online())
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.post("/api/bills")
def upload(file: UploadFile):
    data = file.file.read(MAX_FILE_BYTES + 1)
    try:
        return service.import_file(data, allow_blank=True)
    except ReadError as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/bills")
def list_bills(text: str | None = None, start: date | None = None, end: date | None = None,
               category: Category | None = None, paid: bool | None = None):
    return db.search_bills(text=text, start=start, end=end, category=category, paid=paid, limit=500)


@app.get("/api/summary")
def summary(text: str | None = None, start: date | None = None, end: date | None = None,
            category: Category | None = None, paid: bool | None = None,
            group_by: Literal["category", "vendor", "month"] = "category"):
    return db.spending_summary(group_by, text=text, start=start, end=end, category=category, paid=paid) | {
        "due_soon": len(db.upcoming_dues(7))
    }


def _found(value):
    if not value:
        raise HTTPException(404, "Bill not found")
    return value


@app.get("/api/bills/{bill_id}")
def one_bill(bill_id: int):
    return _found(db.get_bill(bill_id))


@app.put("/api/bills/{bill_id}")
def save_bill(bill_id: int, body: BillUpdate):
    return _found(db.update_bill(bill_id, body.bill, paid=body.paid))


@app.delete("/api/bills/{bill_id}")
def remove_bill(bill_id: int):
    return {"ok": _found(service.delete_bill(bill_id))}


@app.get("/api/bills/{bill_id}/file")
def bill_file(bill_id: int):
    file_hash, kind = _found(db.file_info(bill_id))
    path = service.file_path(file_hash)
    _found(path.is_file())
    return FileResponse(path, media_type=kind, content_disposition_type="inline")


@app.get("/api/export.xlsx")
def export(text: str | None = None, start: date | None = None, end: date | None = None,
           category: Category | None = None, paid: bool | None = None):
    bills = db.search_bills(text=text, start=start, end=end, category=category, paid=paid, limit=None)
    book = Workbook()
    bill_columns = ["id", "vendor", "vendor_tax_id", "invoice_number", "bill_date", "due_date", "category", "currency",
                    "subtotal", "discount", "tax", "other_charges", "total", "paid", "reviewed", "warnings"]
    item_columns = ["bill_id", "vendor", "description", "quantity", "amount"]
    sheets = [
        ("Bills", bill_columns, [b | {"warnings": "; ".join(b["warnings"])} for b in bills]),
        ("Items", item_columns, [i | {"bill_id": b["id"], "vendor": b["vendor"]} for b in bills for i in b["items"]]),
    ]
    for index, (title, columns, rows) in enumerate(sheets):
        sheet = book.active if index == 0 else book.create_sheet()
        sheet.title = title
        sheet.append([c.replace("_", " ").capitalize() for c in columns])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = "A2"
        for r, row in enumerate(rows, start=2):
            for c, column in enumerate(columns, start=1):
                value = row[column]
                if column in ("bill_date", "due_date") and value:
                    value = date.fromisoformat(value)
                cell = sheet.cell(r, c)
                cell.value = value
                if isinstance(value, str):
                    cell.data_type = "s"  # text from a bill must never run as a formula
        for column in sheet.columns:
            width = max(len(str(cell.value or "")) for cell in column)
            sheet.column_dimensions[column[0].column_letter].width = min(max(width + 2, 10), 50)
    buffer = io.BytesIO()
    book.save(buffer)
    return Response(buffer.getvalue(), headers={"Content-Disposition": 'attachment; filename="bills.xlsx"'},
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
