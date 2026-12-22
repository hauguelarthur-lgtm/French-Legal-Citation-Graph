"""The decisions to display beside an article."""

import re
import sqlite3

# Authority first, then decisions about this very article, then the most recent. A link to an
# article that has only partly replaced the one applied says less about it.
QUERY = """
SELECT d.id, d.court, d.formation, d.date, d.number, d.solution, d.subject, d.url,
  c.found_in, c.evidence, c.cited_num, c.changed, c.similarity, c.rule, s.titles, s.text
FROM article_case c JOIN decision d ON d.id = c.decision_id
LEFT JOIN summary s ON s.decision_id = d.id AND s.n = c.summary_n
WHERE c.article_id = ?
ORDER BY c.found_in = 'visa', d.rank, c.rule LIKE '%split%', d.date DESC, d.id LIMIT ? OFFSET ?
"""


def cases_for(db: sqlite3.Connection, article: str, limit: int = 5, offset: int = 0) -> list[dict]:
    cursor = db.execute(QUERY, (article, limit, offset))
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor]


def count_cases(db: sqlite3.Connection, article: str) -> int:
    query = "SELECT count(*) FROM article_case WHERE article_id = ?"
    return db.execute(query, (article,)).fetchone()[0]


def warning(case: dict, num: str) -> str:
    """What the reader must know before relying on this decision. Empty if nothing changed."""
    rule = case["rule"]
    if rule.startswith("EU act amended"):
        return "acte européen modifié depuis : rédaction non comparée"
    notes = []
    if "renumbered" in rule:
        notes.append(f"rendue sur l'ancien article {case['cited_num']}")
    if "split" in rule:
        notes.append("réparti depuis entre plusieurs articles")
    if "largely rewritten" in rule:
        notes.append("texte largement réécrit depuis")
    elif case["changed"]:
        notes.append("texte modifié depuis")
    return ", ".join(notes)


def summarise(case: dict, num: str) -> dict[str, str]:
    """What to display: reference, beginning of the official summary, warning and link."""
    day = "/".join(reversed(case["date"].split("-")))
    head = f"{case['court']}, {case['formation']}, {day}, n° {case['number']}"
    if case["solution"]:
        head += f" ({case['solution'].strip(' .').lower()})"
    about = " ".join((case["text"] or case["subject"] or "").split())
    if len(about) > 300:
        about = re.sub(r"\s\S*$", "", about[:300]) + "…"
    return {"head": head, "about": about, "warning": warning(case, num), "url": case["url"]}


def describe(case: dict, num: str) -> str:
    c = summarise(case, num)
    lines = [c["head"], f"    {c['about']}"]
    if c["warning"]:
        lines.append(f"    Attention : {c['warning']}")
    return "\n".join([*lines, f"    {c['url']}"])
