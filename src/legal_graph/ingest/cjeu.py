"""Judgments of the Court of Justice of the European Union that interpret an EU text.

The EU publications office records, by hand, which article each judgment interprets. Only these
links are used: a citation in the reasons does not make a judgment a precedent on that article.
Names of the parties are not kept.
"""

import gzip
import json
import re
import sqlite3
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lxml import html

from legal_graph.ingest.eu import fetch, sparql

JUDGMENT = "<http://publications.europa.eu/resource/authority/resource-type/JUDG>"
FRENCH = "<http://publications.europa.eu/resource/authority/language/FRA>"
OWL = "http://www.w3.org/2002/07/owl#"
NOTE = "<http://publications.europa.eu/ontology/annotation#reference_to_modified_location>"
RULING = re.compile(r"(?:dit|déclare)\s+(?:et\s+(?:déclare|arrête)\s+)?pour\s+droit\s*:?", re.I)
END = re.compile(
    r"^\s*(?:Signatures?|\(?\*\)?\s*Langue de procédure|Ainsi prononcé|Le greffier)", re.I
)
SCHEMA = "CREATE TABLE IF NOT EXISTS ruling(celex TEXT PRIMARY KEY, status INTEGER, text TEXT)"


def _short(uri: str) -> str:
    return uri.rsplit("/", 1)[-1].rsplit("#", 1)[-1]


def list_judgments(out: Path) -> list[dict]:
    """One entry per judgment available in French: date, title and articles interpreted."""
    if out.exists():
        return json.loads(out.read_text(encoding="utf-8"))
    pairs = sparql(
        f"SELECT DISTINCT ?c WHERE {{ ?w cdm:work_has_resource-type {JUDGMENT}; "
        "cdm:case-law_interpretes_resource_legal ?a; cdm:resource_legal_id_celex ?c }"
    )
    ids = sorted({p["c"] for p in pairs if re.fullmatch(r"6\d{4}CJ\d{4}", p["c"])})

    def details(batch: list[str]) -> dict[str, dict]:
        values = " ".join(f'"{c}"^^x:string' for c in batch)
        head = f"VALUES ?c {{ {values} }} ?w cdm:resource_legal_id_celex ?c. "
        found: dict[str, dict] = defaultdict(lambda: {"links": []})
        for r in sparql(
            f"SELECT DISTINCT ?c ?t ?loc WHERE {{ {head} "
            "?w cdm:case-law_interpretes_resource_legal ?o."
            " ?o cdm:resource_legal_id_celex ?t. OPTIONAL { "
            f"?a <{OWL}annotatedSource> ?w; <{OWL}annotatedProperty> "
            f"cdm:case-law_interpretes_resource_legal; <{OWL}annotatedTarget> ?o; {NOTE} ?loc }} }}"
        ):
            found[r["c"]]["links"].append([r["t"], r.get("loc", "")])
        for r in sparql(
            f"SELECT DISTINCT ?c ?d ?e ?f WHERE {{ {head} ?w cdm:work_date_document ?d. "
            "OPTIONAL { ?w cdm:case-law_ecli ?e } "
            "OPTIONAL { ?w cdm:case-law_delivered_by_court-formation ?f } }"
        ):
            found[r["c"]] |= {
                "date": r["d"], "ecli": r.get("e", ""), "formation": _short(r.get("f", ""))
            }  # fmt: skip
        for r in sparql(
            f"SELECT DISTINCT ?c ?t WHERE {{ {head} ?e cdm:expression_belongs_to_work ?w; "
            f"cdm:expression_uses_language {FRENCH}; cdm:expression_title ?t }}"
        ):
            found[r["c"]]["title"] = r["t"]
        return found

    rows: list[dict] = []
    with ThreadPoolExecutor(2) as pool:
        for found in pool.map(details, [ids[i : i + 100] for i in range(0, len(ids), 100)]):
            for celex, d in found.items():
                if "title" in d and "date" in d:
                    parts = [p.strip() for p in d.pop("title").split("#")]
                    # formation and date # parties # kind of proceedings # subject # case number
                    subject = [p for p in parts[2:-1] if not p.startswith(("Demande", "Recours"))]
                    d["subject"] = " ".join(subject)
                    d["head"], d["case"] = parts[0], parts[-1].strip(". ")
                    rows.append({"celex": celex, **d})
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(sorted(rows, key=lambda r: r["celex"]), ensure_ascii=False), "utf-8")
    return rows


def old_treaty(out: Path) -> None:
    """The EC treaty of 1997, whose headings give the former number of each article."""
    if not out.exists():
        _, status, _, page = fetch("11997E/TXT")
        if status != 200:
            raise RuntimeError(f"EC treaty of 1997: HTTP {status}")
        out.write_bytes(gzip.decompress(page))


def ruling(page: bytes) -> str:
    """The operative part: what the Court "dit pour droit"."""
    tree = html.fromstring(page)
    lines = [" ".join(e.text_content().split()) for e in tree.iter("p", "td", "h2", "dd")]
    lines = [x for x in lines if x]
    starts = [i for i, x in enumerate(lines) if RULING.search(x)]
    if not starts:
        return ""
    first = lines[starts[-1]]
    out = [RULING.split(first)[-1].strip()]
    for x in lines[starts[-1] + 1 :]:
        if END.match(x):
            break
        if x not in out[-1:]:
            out.append(x)
    text = " ".join(dict.fromkeys(x for x in out if x))
    return text[:4000]


def fetch_rulings(judgments: list[dict], store: Path, wanted: set[str]) -> int:
    """Read the ruling of the judgments in `wanted`. Can be interrupted and run again."""
    db = sqlite3.connect(store)
    db.execute(SCHEMA)
    have = {c for (c,) in db.execute("SELECT celex FROM ruling WHERE status <> 0")}
    todo = [j["celex"] for j in judgments if j["celex"] in wanted - have]

    def one(celex: str) -> tuple[str, int, str]:
        _, status, _, body = fetch(celex)
        return celex, status, ruling(gzip.decompress(body)) if body else ""

    start = time.monotonic()
    with ThreadPoolExecutor(4) as pool:
        for i in range(0, len(todo), 100):
            with db:
                db.executemany("INSERT OR REPLACE INTO ruling VALUES (?,?,?)",
                               pool.map(one, todo[i : i + 100]))  # fmt: skip
            if i % 1000 == 900:
                print(f"  {i + 100:,} judgments, {time.monotonic() - start:.0f}s", flush=True)
    db.close()
    return len(todo)
