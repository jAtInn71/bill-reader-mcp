"""The web app and the MCP server, used the way a browser and an AI app use them."""
import asyncio
import importlib
import io
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp import Client, StdioServerParameters
from openpyxl import load_workbook

from billreader import web
from billreader.mcp_server import build_server

ROOT = Path(__file__).resolve().parent.parent
BILL = {"vendor": "=1+1", "bill_date": "2026-12-01", "total": 50, "currency": "INR",
        "items": [{"description": "Tea", "quantity": 1, "amount": 50}]}


@pytest.fixture
def browser(monkeypatch):
    def make(**settings):
        for key, value in settings.items():
            monkeypatch.setenv(key, value)
        return TestClient(importlib.reload(web).app)
    return make


def test_upload_review_export_delete(browser, photo):
    c = browser()
    uploaded = c.post("/api/bills", files={"file": ("a.jpg", photo())}).json()
    number = uploaded["bill"]["id"]
    assert "yourself" in uploaded["message"]
    saved = c.put(f"/api/bills/{number}", json={"bill": BILL, "paid": True}).json()
    assert saved["reviewed"] and saved["paid"] and saved["warnings"] == []
    assert c.get(f"/api/bills/{number}/file").headers["content-type"] == "image/jpeg"
    assert c.get("/api/summary").json()["totals"][0]["total"] == 50
    book = load_workbook(io.BytesIO(c.get("/api/export.xlsx").content))
    assert book["Bills"]["B2"].value == "=1+1" and book["Bills"]["B2"].data_type == "s"
    assert book["Items"]["C2"].value == "Tea"
    assert c.delete(f"/api/bills/{number}").status_code == 200
    assert c.get(f"/api/bills/{number}").status_code == 404


def test_bad_input(browser):
    c = browser()
    assert c.post("/api/bills", files={"file": ("a.jpg", b"not an image")}).status_code == 400
    assert c.put("/api/bills/1", json={"bill": BILL | {"currency": "rupees"}}).status_code == 422
    assert c.put("/api/bills/99", json={"bill": BILL}).status_code == 404


def test_password(browser):
    c = browser(APP_PASSWORD="a-long-test-password")
    assert c.get("/").status_code == 200
    for path in ("/api/bills", "/api/summary", "/api/export.xlsx", "/api/bills/1/file"):
        assert c.get(path).status_code == 401
    c.cookies.set("session", "9999999999.forged")
    assert c.get("/api/bills").status_code == 401
    c.cookies.clear()
    assert c.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert c.post("/api/login", json={"password": "a-long-test-password"}).status_code == 200
    assert c.get("/api/bills").status_code == 200
    c.cookies.clear()
    codes = [c.post("/api/login", json={"password": "wrong"}).status_code for _ in range(11)]
    assert codes[-1] == 429


def test_other_websites_are_refused(browser):
    c = browser()
    assert c.post("/api/logout", headers={"origin": "https://evil.example"}).status_code == 403
    assert c.get("/api/bills", headers={"host": "evil.example"}).status_code == 403


def test_online_needs_a_password(browser):
    with pytest.raises(SystemExit):
        browser(ONLINE="1")


def test_online_mcp_needs_its_token(browser):
    token = "t" * 32
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {"accept": "application/json, text/event-stream"}
    assert browser().post("/mcp", json=call, headers=headers).status_code == 401
    with browser(MCP_TOKEN=token) as c:
        assert c.post("/mcp", json=call, headers=headers).status_code == 401
        reply = c.post("/mcp", json=call, headers=headers | {"authorization": f"Bearer {token}"})
        names = {t["name"] for t in reply.json()["result"]["tools"]}
        assert "spending_summary" in names and "read_bill_file" not in names


def test_mcp_tools():
    async def run():
        async with Client(build_server(local=True)) as c:
            saved = (await c.call_tool("add_bill", {"bill": BILL | {"due_date": "2026-12-02"}})).structured_content
            number = saved["id"]
            summary = (await c.call_tool("spending_summary", {"group_by": "month"})).structured_content
            assert summary["groups"][0]["name"] == "2026-12"
            assert "Tea" in str((await c.call_tool("search_bills", {"text": "tea"})).structured_content)
            assert "=1+1" in str((await c.call_tool("upcoming_dues", {"days": 3650})).structured_content)
            assert (await c.call_tool("mark_bill_paid", {"bill_id": number})).structured_content["paid"]
            missing = await c.call_tool("get_bill", {"bill_id": 999})
            assert missing.is_error and "no bill #999" in missing.content[0].text
            outside = await c.call_tool("read_bill_file", {"file_name": "../bills.db"})
            assert outside.is_error and "No such file" in outside.content[0].text
    asyncio.run(run())


def test_mcp_starts_as_a_program():
    """Starts it exactly as Claude does."""
    async def run():
        server = StdioServerParameters(command=sys.executable, args=["-m", "billreader.mcp_server"], cwd=str(ROOT),
                                       env=dict(os.environ))
        async with Client(server) as c:
            assert len((await c.list_tools()).tools) == 7
    asyncio.run(run())
