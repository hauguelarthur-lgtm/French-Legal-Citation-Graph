"""Compare the stored citation graph with the hand-labelled references.

    uv run python scripts/check_references.py

Run it after `legal-graph graph`. Correct citations must still be found and wrong ones must stay
out. A change in the law between reference dates can also explain a difference.
"""

import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).parents[1]


def main() -> None:
    dbs = sorted((ROOT / "data/processed").glob("legi_*.sqlite"))
    if not dbs:
        sys.exit("No corpus: run `legal-graph build` then `legal-graph graph`")
    db = sqlite3.connect(f"file:{dbs[-1]}?mode=ro", uri=True)
    failed = False
    for labels in sorted((ROOT / "eval").glob("references_*.jsonl")):
        rows = [json.loads(x) for x in labels.read_text(encoding="utf-8").splitlines()]
        wrong = 0
        for r in rows:
            targets = defaultdict(set)
            for src in articles(db, r["src"]):
                for dst, alinea in db.execute(
                    "SELECT dst, dst_alinea FROM edge WHERE src_article = ? AND src_alinea = ?",
                    (src, f"{src}#{r['src']['alinea']}"),
                ):
                    targets[dst].add(alinea and int(alinea.split("#")[1]))
            t = r["target"]
            wanted = [t["id"]] if "id" in t else articles(db, t)
            hit = any(w in targets and t.get("alinea", None) in {None, *targets[w]} for w in wanted)
            if hit != r["correct"]:
                wrong += 1
                state = "MISSING" if r["correct"] else "WRONG"
                print(state, r["src"], "->", r["label"], "|", r["evidence"])
        print(f"{labels.name}: {len(rows) - wrong}/{len(rows)} as expected")
        failed |= bool(wrong)
    sys.exit(failed)


def articles(db: sqlite3.Connection, ref: dict) -> list[str]:
    rows = db.execute(
        "SELECT id_legi FROM article WHERE text_id = ? AND num = ?", (ref["code"], ref["num"])
    )
    return [i for (i,) in rows]


if __name__ == "__main__":
    main()
