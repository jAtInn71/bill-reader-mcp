"""Measure how accurately the AI reads bills. Each bill is one paid AI call, or two if the checks fail.

python evals/run_eval.py --limit 5        quick, cheap check
python evals/run_eval.py                  all sample bills
python evals/run_eval.py --folder evals/real

A folder holds pairs: bill_01.jpg (or .png/.pdf) and bill_01.json with the correct answers.
"""
import argparse
import json
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from billreader import config  # noqa: E402
from billreader.checks import check_bill  # noqa: E402
from billreader.extract import ReadError, read_bill  # noqa: E402
from billreader.models import Bill  # noqa: E402

FIELDS = ["vendor", "vendor_tax_id", "invoice_number", "bill_date", "due_date", "currency", "category",
          "subtotal", "discount", "tax", "total", "items"]


def same(field, expected, actual) -> bool:
    if field == "items":
        key = lambda i: (i["amount"] or 0, i["quantity"] or 0)
        a, b = sorted(expected, key=key), sorted(actual, key=key)
        return len(a) == len(b) and all(same("amount", x[k], y[k]) for x, y in zip(a, b) for k in ("amount", "quantity"))
    if isinstance(expected, (int, float)) or isinstance(actual, (int, float)):
        return abs((expected or 0) - (actual or 0)) < 0.005
    return "".join(str(expected or "").lower().split()) == "".join(str(actual or "").lower().split())


def run_one(answer_file: Path) -> dict:
    expected = json.loads(answer_file.read_text())
    level = expected.pop("level", "real")
    expected = Bill(**expected).model_dump(mode="json")
    source = next(p for p in answer_file.parent.glob(answer_file.stem + ".*") if p.suffix != ".json")
    try:
        read = read_bill(source.read_bytes())
    except ReadError as error:
        return {"file": source.name, "level": level, "error": str(error), "correct": dict.fromkeys(FIELDS, False)}
    actual = Bill(**read.model_dump(exclude={"is_bill", "unclear_fields"}))
    values = actual.model_dump(mode="json")
    correct = {f: same(f, expected[f], values[f]) for f in FIELDS}
    return {"file": source.name, "level": level, "correct": correct,
            "flagged": bool(check_bill(actual, read.unclear_fields)),
            "mistakes": {f: {"expected": expected[f], "got": values[f]} for f in FIELDS if not correct[f]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", type=Path, default=ROOT / "evals" / "samples")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    files = sorted(args.folder.glob("*.json"))[: args.limit]
    if not files:
        sys.exit("No bills found. Run: python scripts/make_samples.py")
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(run_one, files))

    errors = [r for r in results if "error" in r]
    if len(errors) == len(results):
        sys.exit(f"Every read failed, so there is no accuracy to report. First error: {errors[0]['error']}")
    print(f"Model: {config.model()}   Bills: {len(results)}   Failed reads (counted as wrong): {len(errors)}\n")
    for field in FIELDS:
        print(f"  {field:16}{sum(r['correct'][field] for r in results) / len(results):7.1%}")
    checks = [ok for r in results for ok in r["correct"].values()]
    print(f"\n  All fields      {sum(checks) / len(checks):7.1%}")
    print(f"  Perfect bills   {sum(all(r['correct'].values()) for r in results) / len(results):7.1%}")
    by_level = defaultdict(list)
    for r in results:
        by_level[r["level"]] += r["correct"].values()
    print("\n" + "\n".join(f"  {k:16}{sum(v) / len(v):7.1%}" for k, v in sorted(by_level.items())))
    wrong = [r for r in results if r.get("mistakes")]
    print(f"\n  Bills with a mistake: {len(wrong)}, of which the app warned about {sum(r['flagged'] for r in wrong)}")
    output = ROOT / "evals" / "results.json"
    output.write_text(json.dumps({"model": config.model(), "results": results}, indent=2, ensure_ascii=False))
    print(f"\nDetails: {output}")


if __name__ == "__main__":
    main()
