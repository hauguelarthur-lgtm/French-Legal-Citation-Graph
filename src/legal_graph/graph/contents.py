"""What to read on the nodes: whole texts, repealed articles, and the decisions on an article."""

import re
import sqlite3
import zlib

import networkx as nx

from legal_graph.cases.show import cases_for, count_cases, summarise

SHOWN = 5  # articles quoted from a whole text
EXCERPT = 180


def _order(num: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", num)] or [0]


def _opening(articles: list[tuple[str, str]]) -> str:
    """The number of articles of a text, and how the first ones begin."""
    articles = sorted(articles, key=lambda a: (_order(a[0]), a[0]))
    lines = []
    for num, body in [a for a in articles if a[1].strip()][:SHOWN]:
        start = " ".join(body.split())
        lines.append(f"Art. {num}: {start[:EXCERPT]}{'…' if len(start) > EXCERPT else ''}")
    if len(articles) > len(lines):
        lines.append(f"({len(articles)} articles in all)")
    return "\n\n".join(lines)


def _in_force(db: sqlite3.Connection, text_id: str) -> str:
    articles = [
        (num or "(no number)", "\n".join(t for (t,) in db.execute(
            "SELECT text FROM alinea WHERE article_id = ? ORDER BY n", (aid,))))
        for aid, num in db.execute(
            "SELECT id_legi, num FROM article WHERE text_id = ?", (text_id,)
        ).fetchall()
    ]  # fmt: skip
    return _opening(articles)


def _past(versions: sqlite3.Connection, node: str, ref: str) -> str | None:
    """The last wording of a repealed article ("text|5") or text."""
    text_id, _, key = node.partition("|")
    if key:
        row = versions.execute(
            "SELECT body, end FROM version WHERE text_id = ? AND key = ? AND start <= ? "
            "ORDER BY end DESC, start DESC LIMIT 1", (text_id, key, ref)
        ).fetchone()  # fmt: skip
        if not row or row[1] > ref:
            return None
        body = zlib.decompress(row[0]).decode()
        return f"No longer in force since {row[1]}. Last wording:\n\n{body}"
    end = versions.execute("SELECT max(end) FROM version WHERE text_id = ?", (text_id,)).fetchone()
    if not end[0] or end[0] > ref:
        return None
    rows = versions.execute(
        "SELECT num, body FROM version WHERE text_id = ? AND end = ?", (text_id, end[0])
    )
    last = _opening([(num, zlib.decompress(body).decode()) for num, body in rows])
    return f"No longer in force since {end[0]}. As it stood just before:\n\n{last}"


def _official(aid: str, nature: str, source: str, version: str) -> str:
    """The web address of the official text."""
    if source == "LEGI":
        folder = "codes" if nature == "CODE" else "loda"
        return f"https://www.legifrance.gouv.fr/{folder}/article_lc/{aid}"
    if source == "EU":
        return f"https://eur-lex.europa.eu/legal-content/FR/TXT/?uri=CELEX:{aid.split('/a')[0]}"
    return version if version.startswith("http") else ""


def add_contents(
    db: sqlite3.Connection, g: nx.MultiDiGraph, versions: sqlite3.Connection | None, ref: str
) -> None:
    """Give a `body` to the whole texts and external nodes of `g`, and to the articles their note
    and the address of the official text. `ref`: the reference date."""
    for n, d in g.nodes(data=True):
        if d["kind"] == "article":
            row = db.execute(
                "SELECT a.nota, t.nature, t.source, t.version FROM article a "
                "JOIN text t ON t.id = a.text_id WHERE a.id_legi = ?", (n,)
            ).fetchone()  # fmt: skip
            if row:
                d["nota"], d["url"] = row[0] or "", _official(n, *row[1:])
        if d["kind"] == "text":
            (d["heading"],) = db.execute("SELECT title FROM text WHERE id = ?", (n,)).fetchone()
            d["body"] = _in_force(db, n)
        elif d["kind"] == "external":
            past = _past(versions, n, ref) if versions else None
            d["body"] = past or "The wording is not in the database."


def add_cases(decisions: sqlite3.Connection, g: nx.MultiDiGraph) -> None:
    """Attach to each article its number of court decisions and the main ones.

    They are information on a node. Decisions are never nodes themselves.
    """
    for n, d in g.nodes(data=True):
        if d["kind"] == "article" and (count := count_cases(decisions, n)):
            d["case_count"] = count
            d["cases"] = [summarise(c, d["num"]) for c in cases_for(decisions, n)]
