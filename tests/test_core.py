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
    monkeypatch.setattr(service, "read_bill", lambda data, **_: result)
    first = service.import_file(photo())
    assert "Hard to read: tax" in first["bill"]["warnings"] and not first["bill"]["reviewed"]
    assert service.import_file(photo())["bill"]["id"] == first["bill"]["id"]

    def fail(data, **_):
        raise extract.ReadError("No key.")
    monkeypatch.setattr(service, "read_bill", fail)
    with pytest.raises(extract.ReadError):
        service.import_file(photo("red"))
    assert "No key" in service.import_file(photo("red"), allow_blank=True)["message"]
    assert service.delete_bill(first["bill"]["id"])
    assert len(list(service.file_path("x").parent.iterdir())) == 1


# --- accuracy ---

def read_as(**changes):
    return ReadBill(**bill(**changes).model_dump(), is_bill=True, unclear_fields=[])


def answers(*replies):
    """A client that gives each reply in turn."""
    client = fake_client()
    replies = iter(replies)

    def parse(**kwargs):
        client.calls.append(kwargs)
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(stop_reason="end_turn", parsed_output=reply)
    client.beta.messages.parse = parse
    return client


def test_good_reading_is_not_repeated(photo):
    client = answers(read_as())
    assert extract.read_bill(photo(), client).unclear_fields == [] and len(client.calls) == 1


def test_wrong_reading_gets_a_second_look(photo):
    client = answers(read_as(total=181), read_as())
    result = extract.read_bill(photo(), client)
    assert result.total == 118 and result.unclear_fields == ["total"]
    assert "does not match" in client.calls[1]["messages"][0]["content"][1]["text"]


def test_second_look_never_makes_it_worse(photo):
    worse = read_as(total=None, vendor=None, bill_date=None)
    assert extract.read_bill(photo(), answers(read_as(total=181), worse)).vendor == "Demo"
    assert extract.read_bill(photo(), answers(read_as(total=181), ValueError("bad"))).total == 181
    client = answers(read_as(total=181))
    assert extract.read_bill(photo(), client, may_look_again=lambda: False).total == 181


def test_second_look_counts_towards_the_daily_limit(photo, monkeypatch):
    monkeypatch.setenv("MAX_AI_READS_PER_DAY", "1")
    client = answers(read_as(total=181), read_as())
    monkeypatch.setattr(extract.anthropic, "Anthropic", lambda: client)
    assert service.import_file(photo())["bill"]["total"] == 181 and len(client.calls) == 1


@pytest.mark.parametrize("number,wrong", [
    ("27AAPFU0939F1ZV", False), ("27AAPFU0939F1ZX", True), ("27AAPFU0989F1ZV", True), ("GB123456789", False),
    ("00ABCDE1234F1Z5", False), (None, False),
])
def test_gstin_check_digit(number, wrong):
    assert any("GSTIN" in w for w in check_bill(bill(vendor_tax_id=number), today=TODAY)) == wrong


def test_more_checks():
    assert check_bill(bill(subtotal=None), today=TODAY) == []  # items + tax = total
    assert check_bill(bill(discount=-10, total=108), today=TODAY) == []
    assert "Tax is more than the total" in check_bill(bill(tax=500), today=TODAY)
    assert "3 years ago" in check_bill(bill(bill_date="2016-12-01"), today=TODAY)[0]


def test_search_words_and_amounts():
    db.add_bill(bill(vendor="Fresh Mart", items=[{"description": 'Nails 2" steel', "amount": 100}]))
    assert db.search_bills(text="amount") == [] and db.search_bills(text="description") == []
    assert len(db.search_bills(text="steel mart")) == len(db.search_bills(text='2"')) == 1
    assert db.search_bills(min_total=118.01) == [] and len(db.search_bills(min_total=118, max_total=118)) == 1


def test_item_spending_counts_only_the_item():
    db.add_bill(bill(items=[{"description": "Milk 500ml", "amount": 40.1}, {"description": "Rice", "amount": 59.9}]))
    db.add_bill(bill(invoice_number="2", items=[{"description": "MILK", "amount": 0.2}, {"description": "Milk"}]))
    result = db.item_spending("milk")
    assert result["totals"] == [{"currency": "INR", "total": 40.3, "lines": 2}]
    assert result["lines_left_out_no_amount"] == 1 and db.item_spending(" ")["totals"] == []


def test_summary_reports_what_it_left_out_and_joins_shop_names():
    db.add_bill(bill(vendor="FRESH MART"))
    db.add_bill(bill(vendor="Fresh Mart", invoice_number="2"))
    db.add_bill(bill(bill_date=None, invoice_number="3"))
    result = db.spending_summary("vendor", start=date(2026, 1, 1))
    assert [(g["total"], g["bills"]) for g in result["groups"]] == [(236, 2)]
    assert result["bills_left_out_no_date"] == 1 and result["possible_duplicates_counted"] == []
    assert db.spending_summary()["bills_left_out_no_date"] == 0


def test_dues_have_a_total():
    db.add_bill(bill(due_date="2026-12-20"))
    db.add_bill(bill(due_date="2026-12-30", invoice_number="2"))
    result = db.dues_summary(7, TODAY)
    assert result["totals"] == [{"currency": "INR", "total": 236}] and result["overdue"] == 1
