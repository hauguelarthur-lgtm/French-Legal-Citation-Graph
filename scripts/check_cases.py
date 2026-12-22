"""Compare the links between decisions and articles with the ones checked by hand.

Precision comes from the random samples only. The links "found while tuning" are known mistakes
that must not come back.
"""

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]


def main() -> None:
    db = sqlite3.connect(f"file:{ROOT}/data/processed/cases_2026-11-08.sqlite?mode=ro", uri=True)
    lines = (ROOT / "eval" / "case_links.jsonl").read_text(encoding="utf-8").splitlines()
    score: dict[str, list[int]] = {}
    lost, back = [], []
    for c in map(json.loads, lines):
        query = "SELECT 1 FROM article_case WHERE decision_id = ? AND article_id = ?"
        linked = db.execute(query, (c["decision"], c["article"])).fetchone() is not None
        name = f"{c['decision']} {c['cited']} -> {c['now']}"
        if c["sample"] == "found while tuning":
            back += [name] if linked else []
            continue
        if linked:
            right, total = score.get(c["sample"], [0, 0])
            score[c["sample"]] = [right + c["right"], total + 1]
        elif c["right"]:
            lost.append(name)
    for sample, (right, total) in score.items():
        print(f"{sample}: {right}/{total} right")
    for title, names in (("Right links now missing", lost), ("Known mistakes back", back)):
        print(f"{title}: {len(names)}", *names, sep="\n  ")
    sys.exit(bool(lost or back))


if __name__ == "__main__":
    main()
