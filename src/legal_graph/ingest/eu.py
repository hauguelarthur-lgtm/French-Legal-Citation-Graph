"""Download EU law in French from the Publications Office (no account needed).

Everything goes into one SQLite file, `data/raw/eu/eu.sqlite`:
- `act`: every regulation and directive ever published, with dates and title. Repealed ones are
  only needed to name what French law still cites.
- `version`: the consolidated versions ("02016R0679-20160504" is act 32016R0679 as of that day).
- `doc`: the downloaded pages. Running the download again only fetches what is missing.

IDs are CELEX numbers: 3 = legislation, 2016 = year, R/L/D = regulation/directive/decision, number.
"""

import gzip
import json
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

SPARQL = "https://publications.europa.eu/webapi/rdf/sparql"
CELLAR = "http://publications.europa.eu/resource/celex/"
PREFIX = (
    "PREFIX cdm: <http://publications.europa.eu/ontology/cdm#> "
    "PREFIX x: <http://www.w3.org/2001/XMLSchema#> "
)
FRENCH = "<http://publications.europa.eu/resource/authority/language/FRA>"
WORKERS = 4  # stay polite: this is a public service
# Primary law and the one convention that extends an EU regulation to other countries.
BASE_TEXTS = {
    "12016M/TXT": ("TRAITE", "TUE", "Traité sur l'Union européenne"),
    "12016E/TXT": ("TRAITE", "TFUE", "Traité sur le fonctionnement de l'Union européenne"),
    "12016P/TXT": ("CHARTE", "CDFUE", "Charte des droits fondamentaux de l'Union européenne"),
    "22007A1221(03)": (
        "CONVENTION",
        "",
        "Convention de Lugano du 30 octobre 2007 concernant la compétence judiciaire, la "
        "reconnaissance et l'exécution des décisions en matière civile et commerciale",
    ),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS act(
  celex TEXT PRIMARY KEY, date TEXT, start TEXT, end TEXT, in_force INTEGER, type TEXT,
  title TEXT, subjects TEXT, authors TEXT);
CREATE TABLE IF NOT EXISTS version(celex TEXT PRIMARY KEY, act TEXT, date TEXT);
CREATE TABLE IF NOT EXISTS doc(celex TEXT PRIMARY KEY, status INTEGER, type TEXT, body BLOB);
"""


def open_store(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


class BadAnswer(RuntimeError):
    """The service answered, but not with results."""


def sparql(query: str) -> list[dict[str, str]]:
    data = urllib.parse.urlencode({"query": PREFIX + query}).encode()
    headers = {"Accept": "application/sparql-results+json"}
    problem = ""
    for attempt in range(4):
        if attempt:
            time.sleep(3 * 2**attempt)
        try:
            request = urllib.request.Request(SPARQL, data=data, headers=headers)
            with urllib.request.urlopen(request, timeout=90) as r:
                body = r.read()
            rows = json.loads(body)["results"]["bindings"]
            return [{k: v["value"] for k, v in row.items()} for row in rows]
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):  # refused: insisting would be rude and useless
                raise
            problem = f"HTTP {e.code}: {e.read()[:200]!r}"
        except ValueError:
            problem = f"not JSON: {body[:200]!r}"
        except OSError as e:
            problem = repr(e)
    raise BadAnswer(problem)


PROPERTIES = {
    "work_date_document": "date",
    "resource_legal_date_entry-into-force": "start",
    "resource_legal_date_end-of-validity": "end",
    "resource_legal_in-force": "in_force",
    "work_has_resource-type": "type",
    "resource_legal_is_about_concept_directory-code": "subjects",
    "work_created_by_agent": "authors",
}


def _ids(pattern: str, having: str = "") -> list[str]:
    """CELEX numbers matching a pattern. Each such query reads the whole EU database."""
    rows = sparql(
        "SELECT DISTINCT ?c WHERE { ?w cdm:resource_legal_id_celex ?c . "
        f'{having} FILTER(regex(str(?c), "{pattern}")) }}'
    )
    return [r["c"] for r in rows]


def _describe(celex: list[str]) -> list[tuple]:
    try:
        return _describe_batch(celex)
    except BadAnswer as e:  # some batches are too much for the service: ask for less at once
        if len(celex) < 10:
            raise
        print(f"  batch of {len(celex)} split after: {e}", flush=True)
        half = len(celex) // 2
        return _describe(celex[:half]) + _describe(celex[half:])


def _describe_batch(celex: list[str]) -> list[tuple]:
    """Dates, title… of up to 200 acts. The service refuses much longer queries."""
    ids = " ".join(f'"{c}"^^x:string' for c in celex)
    act = f"VALUES ?c {{ {ids} }} ?w cdm:resource_legal_id_celex ?c . "
    props = " ".join(f"cdm:{p}" for p in PROPERTIES)
    found: dict[str, dict[str, set[str]]] = {c: {} for c in celex}
    for r in sparql(f"SELECT DISTINCT ?c ?p ?o WHERE {{ {act} VALUES ?p {{ {props} }} ?w ?p ?o }}"):
        name = PROPERTIES[r["p"].split("#")[-1]]
        found[r["c"]].setdefault(name, set()).add(r["o"].rsplit("/", 1)[-1])
    titles = {
        r["c"]: " ".join(r["n"].split())
        for r in sparql(
            f"SELECT ?c ?n WHERE {{ {act} ?x cdm:expression_belongs_to_work ?w ; "
            f"cdm:expression_uses_language {FRENCH} ; cdm:expression_title ?n }}"
        )
    }
    return [
        (c, min(p.get("date", {None})), min(p.get("start", {None})), max(p.get("end", {None})),
         int(bool(p.get("in_force", set()) & {"1", "true"})), min(p.get("type", {""})),
         titles.get(c, ""), " ".join(sorted(p.get("subjects", ()))),
         " ".join(sorted(p.get("authors", ()))))
        for c, p in found.items()
    ]  # fmt: skip


def list_acts(store: sqlite3.Connection, decisions: Iterable[str] = ()) -> None:
    """Refresh the list of acts and versions. `decisions`: the CELEX numbers worth having."""
    decades = [f"{d}[0-9]" for d in range(195, date.today().year // 10 + 1)]
    number = "[0-9]{4}([(][0-9]+[)])?"
    flagged = "?w cdm:resource_legal_in-force ?i ."
    with ThreadPoolExecutor(WORKERS) as pool:
        ids = {
            c
            for part in pool.map(lambda d: _ids(f"^3{d}[RL]{number}$", flagged), decades)
            for c in part
        }
        versions = [
            c
            for part in pool.map(lambda d: _ids(f"^0{d}[RLD]{number}-[0-9]{{8}}$"), decades)
            for c in part
        ]
        if len(ids) < 50_000:
            raise RuntimeError(f"only {len(ids)} acts listed: the EU service answered in part")
        # Once loaded, a decision is no longer an unknown text of the graph: keep those we have.
        known = store.execute("SELECT celex FROM act WHERE celex LIKE '_____D%'").fetchall()
        todo = sorted(ids | set(decisions) | {c for (c,) in known})
        batches = [todo[i : i + 200] for i in range(0, len(todo), 200)]
        acts = [a for part in pool.map(_describe, batches) for a in part]
    rows = []
    for c in versions:
        base, day = c.rsplit("-", 1)
        rows.append((c, "3" + base[1:], f"{day[:4]}-{day[4:6]}-{day[6:]}"))
    undated = [a[0] for a in acts if not a[1]]
    print(f"  {len(acts):,} acts listed, {len(undated)} left out without a date {undated[:5]}")
    with store:
        store.execute("DELETE FROM act")
        store.execute("DELETE FROM version")
        store.executemany("INSERT INTO act VALUES (?,?,?,?,?,?,?,?,?)", [a for a in acts if a[1]])
        store.executemany("INSERT INTO version VALUES (?,?,?)", rows)


def acts_in_force(store: sqlite3.Connection, ref: str) -> dict[str, str]:
    """CELEX of each act in force on `ref` -> CELEX of the version to read.

    `in_force` is the EU's own flag, but it is about today: acts repealed or adopted since `ref`
    are settled by their dates. Versions without a French page are passed over: nearly all of them
    only correct another language, so the text before them is still right (see `mark_pdf_only`).
    """
    rows = store.execute(
        "SELECT celex FROM act WHERE date <= :ref AND coalesce(start, date) <= :ref "
        "AND (in_force = 1 OR (end > :ref AND end < '9999'))",
        {"ref": ref},
    )
    out = {c: c for (c,) in rows}
    for version, act in store.execute(
        "SELECT celex, act FROM version WHERE date <= ? AND celex NOT IN "
        "(SELECT celex FROM doc WHERE status = 404) ORDER BY date",
        (ref,),
    ):
        if act in out:
            out[act] = version
    return out


def fetch(celex: str) -> tuple[str, int, str, bytes]:
    url = CELLAR + urllib.parse.quote(celex, safe="")
    headers = {"Accept": "application/xhtml+xml, text/html;q=0.8", "Accept-Language": "fra"}
    for attempt in range(5):
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=headers), timeout=90
            ) as r:
                body = r.read()
                # pictures are embedded and can weigh ten times the text
                body = re.sub(rb'"data:[^"]*"', b'""', body)
                kind = r.headers.get("Content-Type", "").split(";")[0]
                return celex, r.status, kind, gzip.compress(body, 5)
        except urllib.error.HTTPError as e:
            if e.code in (300, 400, 404, 406):
                return celex, e.code, "", b""  # no French text in this format
        except OSError:
            pass
        time.sleep(2 * 2**attempt)
    return celex, 0, "", b""  # tried again on the next run


def mark_pdf_only(store: sqlite3.Connection) -> None:
    """Tell the versions that exist in French as PDF only: there, the text we have is outdated."""
    missing = [
        c for (c,) in store.execute("SELECT celex FROM doc WHERE status = 404 AND type = ''")
    ]
    for i in range(0, len(missing), 100):  # longer queries are refused
        batch = missing[i : i + 100]
        ids = " ".join(f'"{c}"^^x:string' for c in batch)
        rows = sparql(
            f"SELECT DISTINCT ?c WHERE {{ VALUES ?c {{ {ids} }} "
            "?w cdm:resource_legal_id_celex ?c . "
            f"?e cdm:expression_belongs_to_work ?w ; cdm:expression_uses_language {FRENCH} }}"
        )
        french = {r["c"] for r in rows}
        with store:
            store.executemany(
                "UPDATE doc SET type = ? WHERE celex = ?",
                [("pdf" if c in french else "not in French", c) for c in batch],
            )


def download(store: sqlite3.Connection, ref: str) -> dict[str, int]:
    """Fetch what is missing, until every act has the newest version that exists in French."""
    while True:
        before = store.execute("SELECT count(*) FROM doc WHERE status = 404").fetchone()
        count = _download(store, ref)
        if store.execute("SELECT count(*) FROM doc WHERE status = 404").fetchone() == before:
            break
    mark_pdf_only(store)
    return count


def _download(store: sqlite3.Connection, ref: str) -> dict[str, int]:
    """The original is fetched too: consolidated versions have no recitals."""
    versions = acts_in_force(store, ref)
    wanted = {*versions, *versions.values(), *BASE_TEXTS}
    have = {c for (c,) in store.execute("SELECT celex FROM doc WHERE status <> 0")}
    missing = sorted(wanted - have, reverse=True)
    print(f"  {len(versions):,} acts in force, {len(missing):,} documents to fetch", flush=True)
    start = time.monotonic()
    with ThreadPoolExecutor(WORKERS) as pool:
        for i in range(0, len(missing), 200):
            with store:
                store.executemany(
                    "INSERT OR REPLACE INTO doc VALUES (?,?,?,?)",
                    pool.map(fetch, missing[i : i + 200]),
                )
            if i % 2000 == 1800:
                print(f"  {i + 200:,} documents, {time.monotonic() - start:.0f}s", flush=True)
    status = dict(store.execute("SELECT status, count(*) FROM doc GROUP BY 1").fetchall())
    return {"wanted": len(wanted), **{f"status {k}": v for k, v in status.items()}}


def cited_decisions(corpus: sqlite3.Connection) -> set[str]:
    """CELEX numbers of the EU decisions that French law cites ("décision 2007/589")."""
    out = set()
    for (node,) in corpus.execute(
        "SELECT DISTINCT e.dst FROM edge e JOIN article a ON a.id_legi = e.src_article "
        "JOIN text t ON t.id = a.text_id WHERE t.source = 'LEGI' AND e.dst LIKE 'DECISION:%/%'"
    ):
        m = re.match(r"DECISION:(\d{4})/(\d{1,4})\b", node)
        if m:
            out.add(f"3{m[1]}D{int(m[2]):04}")
    return out
