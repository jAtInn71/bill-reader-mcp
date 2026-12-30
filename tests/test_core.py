from datetime import date
from types import SimpleNamespace

import httpx2
import anthropic
import pytest

from billreader import db, extract, service
from billreader.checks import check_bill
from billreader.models import Bill, ReadBill

TODAY = date(2026, 12, 28)


def bill(**changes):
    return Bill(**{"vendor": "Demo", "invoice_number": "1", "bill_date": "2026-12-01", "subtotal": 100, "tax": 18,
                   "total": 118, "items": [{"description": "Pen", "quantity": 2, "amount": 100}]} | changes)


def test_correct_bill_has_no_warnings():
    assert check_bill(bill(), today=TODAY) == []


@pytest.mark.parametrize("changes,text", [
    ({"total": 181}, "does not match"),
    ({"items": [{"description": "Pen", "amount": 50}]}, "Items add up"),
    ({"bill_date": "2027-05-01"}, "future"),
    ({"due_date": "2026-11-01"}, "before"),
    ({"total": None}, "Total is missing"),
])
def test_problems_are_flagged(changes, text):
    assert any(text in w for w in check_bill(bill(**changes), today=TODAY))


@pytest.mark.parametrize("changes", [
    {"total": 118.4}, {"subtotal": 118, "items": []}, {"discount": 10, "total": 108},
])
def test_rounding_inclusive_tax_and_discount_are_fine(changes):
    assert check_bill(bill(**changes), today=TODAY) == []


def test_sums_are_exact_and_currencies_stay_apart():
    for n in range(10):
        db.add_bill(bill(invoice_number=str(n), total=0.1, subtotal=None, tax=None, items=[]))
    db.add_bill(bill(total=5, currency="usd"))
    totals = {t["currency"]: t["total"] for t in db.spending_summary()["totals"]}
    assert totals == {"INR": 1.0, "USD": 5.0}


def test_search_and_filters():
    db.add_bill(bill(vendor="100% Cotton", category="inventory"), paid=True)
    db.add_bill(bill(vendor="Other", bill_date="2026-10-01"))
    assert [b["vendor"] for b in db.search_bills(text="0%")] == ["100% Cotton"]
    assert len(db.search_bills(text="pen")) == 2
    assert [b["vendor"] for b in db.search_bills(end="2026-10-31")] == ["Other"]
    assert [b["vendor"] for b in db.search_bills(paid=False)] == ["Other"]
    assert db.search_bills(text="'; DROP TABLE bills; --") == []


def test_duplicates():
    first = db.add_bill(bill())
    assert f"#{first['id']}" in db.add_bill(bill(vendor="DEMO"))["warnings"][0]
    assert db.add_bill(bill(invoice_number="2"))["warnings"] == []


def test_dues():
    db.add_bill(bill(due_date="2026-12-20"))
    db.add_bill(bill(due_date="2026-12-30"))
    db.add_bill(bill(due_date="2027-02-01"))
    db.add_bill(bill(due_date="2026-12-21"), paid=True)
    assert [(b["due_date"], b["overdue"]) for b in db.upcoming_dues(7, TODAY)] == [("2026-12-20", True), ("2026-12-30", False)]


def test_daily_limit():
    assert [db.claim_ai_read(2) for _ in range(3)] == [True, True, False]
    assert not db.claim_ai_read(0)


def fake_client(parsed=None, stop="end_turn", error=None):
    calls = []

    def parse(**kwargs):
        calls.append(kwargs)
        if error:
            raise error
        return SimpleNamespace(stop_reason=stop, parsed_output=parsed)
    return SimpleNamespace(calls=calls, beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))


def test_reading_sends_image_and_returns_bill(photo):
    client = fake_client(ReadBill(**bill().model_dump(), is_bill=True, unclear_fields=["tax"]))
    assert extract.read_bill(photo(), client).total == 118
    assert client.calls[0]["messages"][0]["content"][0]["source"]["media_type"] == "image/jpeg"


def test_real_sdk_request_and_response(photo):
    """Runs the real SDK against a fake server, so a wrong parameter or schema fails here."""
    import json
    seen = {}

    def reply(request):
        seen.update(json.loads(request.content))
        text = ReadBill(**bill().model_dump(), is_bill=True, unclear_fields=[]).model_dump_json()
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "stop_reason": "end_turn",
            "stop_sequence": None, "content": [{"type": "text", "text": text}], "usage": {"input_tokens": 1, "output_tokens": 1}})
    client = anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(reply)))
    assert extract.read_bill(photo(), client).vendor == "Demo"
    assert seen["output_config"]["effort"] == "medium"
    assert seen["output_config"]["format"]["type"] == "json_schema"
    assert seen["fallbacks"] == "default"


@pytest.mark.parametrize("client", [
    fake_client(stop="refusal"), fake_client(stop="max_tokens"), fake_client(error=ValueError("bad json")),
    fake_client(ReadBill(is_bill=False, unclear_fields=[])),
])
def test_failed_reads_give_a_clear_error(client, photo):
    with pytest.raises(extract.ReadError):
        extract.read_bill(photo(), client)


@pytest.mark.parametrize("data", [b"", b"hello", b"<svg onload=alert(1)>", b"GIF89a"])
def test_other_files_are_refused(data):
    with pytest.raises(extract.ReadError):
        extract.file_type(data)


def test_import_saves_once_and_failed_read_can_be_blank(photo, monkeypatch):
    result = ReadBill(**bill().model_dump(), is_bill=True, unclear_fields=["tax"])
    monkeypatch.setattr(service, "read_bill", lambda data: result)
    first = service.import_file(photo())
    assert "Hard to read: tax" in first["bill"]["warnings"] and not first["bill"]["reviewed"]
    assert service.import_file(photo())["bill"]["id"] == first["bill"]["id"]

    def fail(data):
        raise extract.ReadError("No key.")
    monkeypatch.setattr(service, "read_bill", fail)
    with pytest.raises(extract.ReadError):
        service.import_file(photo("red"))
    assert "No key" in service.import_file(photo("red"), allow_blank=True)["message"]
    assert service.delete_bill(first["bill"]["id"])
    assert len(list(service.file_path("x").parent.iterdir())) == 1
