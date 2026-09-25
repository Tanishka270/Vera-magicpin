"""Build the challenge's 30-row submission.jsonl from the supplied canonical set."""

import json
from pathlib import Path

from bot import compose

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "dataset"


def records(folder: str, id_field: str) -> dict[str, dict]:
    output = {}
    for path in (DATA / folder).glob("*.json"):
        item = json.loads(path.read_text(encoding="utf-8"))
        output[item[id_field]] = item
    return output


def main() -> None:
    categories = records("categories", "slug")
    merchants = records("merchants", "merchant_id")
    customers = records("customers", "customer_id")
    triggers = records("triggers", "id")
    pairs = json.loads((DATA / "test_pairs.json").read_text(encoding="utf-8"))["pairs"]
    if len(pairs) != 30:
        raise SystemExit(f"Expected 30 canonical test pairs, found {len(pairs)}")

    output = []
    for pair in pairs:
        trigger = triggers[pair["trigger_id"]]
        merchant = merchants[pair["merchant_id"]]
        category = categories[merchant["category_slug"]]
        customer = customers.get(pair.get("customer_id"))
        result = compose(category, merchant, trigger, customer)
        output.append({"test_id": pair["test_id"], **result})

    target = ROOT / "submission.jsonl"
    target.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in output), encoding="utf-8")
    print(f"Wrote {len(output)} rows to {target}")


if __name__ == "__main__":
    main()
