"""Create made-up bill images with known correct answers, for the accuracy test.

python scripts/make_samples.py            40 images in evals/samples
python scripts/make_samples.py --demo     also fill the app with 12 of them
"""
import argparse
import hashlib
import io
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "evals" / "samples"

SHOPS = {
    "groceries": (["Sample Fresh Mart", "Example Kirana Store"], ["Basmati rice 5kg", "Toor dal 1kg", "Sunflower oil 1L", "Milk 500ml", "Atta 10kg"]),
    "food_and_dining": (["Demo Dosa House", "Sample Spice Kitchen"], ["Masala dosa", "Paneer thali", "Filter coffee", "Veg biryani"]),
    "office_supplies": (["Example Stationers", "Demo Paper Co"], ["A4 paper ream", "Gel pens (box)", "Stapler", "File folders"]),
    "medical": (["Sample Care Pharmacy"], ["Bandage roll", "Vitamin C tablets", "Hand sanitiser"]),
    "repairs": (["Demo Fixit Services"], ["AC servicing", "Tap replacement", "Wiring labour"]),
}


def make_bill(rng: random.Random, today: date) -> dict:
    category = rng.choice(list(SHOPS))
    vendors, products = SHOPS[category]
    items = []
    for name in rng.sample(products, rng.randint(1, len(products))):
        quantity = rng.randint(1, 5)
        items.append({"description": name, "quantity": quantity, "amount": round(quantity * rng.randint(2000, 90000) / 100, 2)})
    subtotal = round(sum(i["amount"] for i in items), 2)
    discount = round(subtotal * 0.1, 2) if rng.random() < 0.3 else None
    half_tax = round((subtotal - (discount or 0)) * rng.choice([0.025, 0.06, 0.09]), 2)
    tax = round(half_tax * 2, 2)
    day = today - timedelta(days=rng.randint(1, 150))
    return {
        "vendor": rng.choice(vendors), "vendor_tax_id": f"00ABCDE{rng.randint(1000, 9999)}F1Z{rng.randint(0, 9)}",
        "invoice_number": f"{rng.choice(['INV', 'B', 'SL'])}-{rng.randint(1000, 99999)}",
        "bill_date": str(day), "due_date": str(day + timedelta(days=rng.choice([15, 30]))) if rng.random() < 0.5 else None,
        "currency": "INR", "category": category, "items": items, "subtotal": subtotal, "discount": discount,
        "tax": tax, "other_charges": None, "total": round(subtotal - (discount or 0) + tax, 2),
    }


def draw(bill: dict, rng: random.Random) -> tuple[Image.Image, str]:
    """Return the image and how difficult it was made: clean, tilted or poor."""
    date_format = rng.choice(["%d/%m/%Y", "%d-%b-%Y", "%d.%m.%y"])
    show = lambda s: date.fromisoformat(s).strftime(date_format)
    big, normal = ImageFont.load_default(38), ImageFont.load_default(24)
    page = Image.new("RGB", (800, 620 + 40 * len(bill["items"])), "white")
    pen, y = ImageDraw.Draw(page), 40

    def line(left, right="", font=normal, gap=38):
        nonlocal y
        pen.text((50, y), left, "black", font)
        pen.text((750, y), right, "black", font, anchor="ra")
        y += gap

    line(bill["vendor"], font=big, gap=56)
    line(f"GSTIN: {bill['vendor_tax_id']}")
    line(f"Bill No: {bill['invoice_number']}", f"Date: {show(bill['bill_date'])}")
    if bill["due_date"]:
        line(f"Payment due: {show(bill['due_date'])}")
    pen.line((50, y, 750, y), "black", 2); y += 14
    for item in bill["items"]:
        line(f"{item['description']}  x {item['quantity']}", f"{item['amount']:,.2f}")
    pen.line((50, y, 750, y), "black", 2); y += 14
    line("Subtotal", f"{bill['subtotal']:,.2f}")
    if bill["discount"]:
        line("Discount", f"-{bill['discount']:,.2f}")
    line("CGST", f"{bill['tax'] / 2:,.2f}")
    line("SGST", f"{bill['tax'] / 2:,.2f}")
    line("TOTAL Rs.", f"{bill['total']:,.2f}", font=big, gap=60)
    line("SAMPLE - NOT A REAL BILL")

    level = rng.choice(["clean", "tilted", "poor"])
    if level != "clean":
        page = page.rotate(rng.uniform(-6, 6), expand=True, fillcolor=(120, 110, 100), resample=Image.Resampling.BICUBIC)
    if level == "poor":
        width, height = page.size
        page = page.resize((int(width * 0.6), int(height * 0.6))).filter(ImageFilter.GaussianBlur(0.9))
        page = page.point(lambda v: int(v * 0.65 + 25))
    return page, level


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=40)
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    rng = random.Random(7)
    today = date.today()
    for number in range(1, args.count + 1):
        bill = make_bill(rng, today)
        image, level = draw(bill, rng)
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=45 if level == "poor" else 88)
        (OUT / f"bill_{number:02}.jpg").write_bytes(buffer.getvalue())
        (OUT / f"bill_{number:02}.json").write_text(json.dumps(bill | {"level": level}, indent=2))
        if args.demo and number <= 12:
            from billreader import db, service
            from billreader.models import Bill
            file_hash = hashlib.sha256(buffer.getvalue()).hexdigest()
            if not db.find_by_hash(file_hash):
                service.file_path(file_hash).write_bytes(buffer.getvalue())
                db.add_bill(Bill(**bill), reviewed=number > 3, paid=number % 3 == 0, file_hash=file_hash, file_type="image/jpeg")
    print(f"Created {args.count} sample bills in {OUT}" + (" and added 12 to the app" if args.demo else ""))


if __name__ == "__main__":
    main()
