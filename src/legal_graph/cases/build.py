"""Build the database of court decisions, shown beside the articles and not in the graph."""

import multiprocessing as mp
import sqlite3
from collections import Counter
from collections.abc import Iterator
from itertools import chain, islice
from pathlib import Path
from threading import BoundedSemaphore

from legal_graph.cases.bofip import bofip
from legal_graph.cases.cite import CitationReader, Mention
from legal_graph.cases.european import cjeu, hudoc
from legal_graph.cases.link import Link, Linker
from legal_graph.cases.read import FILES, Decision, iter_files
from legal_graph.ingest.corpus import workers
from legal_graph.refs.parse import Text
from legal_graph.refs.resolve import code_names, treaty_names
from legal_graph.store import connect

SCHEMA = """
CREATE TABLE decision(
  id TEXT PRIMARY KEY, court TEXT, formation TEXT, rank INTEGER, date TEXT, number TEXT, ecli TEXT,
  solution TEXT, subject TEXT, url TEXT) WITHOUT ROWID;
CREATE TABLE summary(
  decision_id TEXT NOT NULL, n INTEGER NOT NULL, titles TEXT, text TEXT,
  PRIMARY KEY(decision_id, n)) WITHOUT ROWID;
-- article_id is in force on the reference date; version_id is the version the court applied.
CREATE TABLE article_case(
  article_id TEXT NOT NULL, decision_id TEXT NOT NULL, version_id TEXT, cited_num TEXT,
  found_in TEXT NOT NULL, evidence TEXT NOT NULL, changed INTEGER NOT NULL, similarity REAL,
  rule TEXT NOT NULL, summary_n INTEGER, PRIMARY KEY(article_id, decision_id)) WITHOUT ROWID;
CREATE TABLE not_linked(decision_id TEXT NOT NULL, evidence TEXT, reason TEXT NOT NULL);
"""
INDEXES = """
CREATE INDEX article_case_decision ON article_case(decision_id);
ANALYZE;
"""
# The strongest first: what the court says it applies, then its official summary.
ORDER = {"ruling": 0, "applied": 1, "visa": 2, "quoted": 3, "summary": 4, "guidance": 5}
BATCH = 200
OPENING = 3  # passages at the start of a guidance document that say what it is about


def main_articles(d: Decision, reader: CitationReader) -> set[tuple[str, str]] | None:
    """The articles a guidance document is about: named at its start, or at least twice."""
    passages = [p.text for p in d.passages if p.where == "guidance"]
    if not passages:
        return None
    seen: Counter = Counter()
    for i, text in enumerate(passages):
        for key in {(m.text.id, m.num) for m in reader.read(text)[0]}:
            seen[key] += 2 if i < OPENING else 1
    return {k for k, n in seen.items() if n >= 2}


_state: tuple[CitationReader, Linker] | None = None


def _start(corpus: Path, versions: Path, aliases: dict[str, str], today: str) -> None:
    global _state
    db = connect(corpus)
    db.execute("PRAGMA cache_size = -50000")
    old = connect(versions)
    old.execute("PRAGMA cache_size = -50000")
    _state = CitationReader(code_names(db, aliases), treaty_names(db)), Linker(db, old, today)


def link_decision(d: Decision, reader: CitationReader, linker: Linker):
    """Return {article: (Link, mention, where)} and what was left out."""
    kept: dict[str, tuple] = {}
    left: dict[tuple[str, str], None] = dict.fromkeys(d.left)
    for x in d.direct:
        links, reason = linker.current(x.text, x.num)
        if reason:
            left[f"{x.text}, art. {x.num}", reason] = None
        for link in links:
            m = Mention(Text("law", x.text), x.num, x.evidence)
            kept.setdefault(link.article, (link, m, "finding"))
    main = main_articles(d, reader)
    about = " ".join([d.subject, *(s.titles + " " + s.text for s in d.summaries)])
    for p in sorted(d.passages, key=lambda p: ORDER[p.where]):
        mentions, failed = reader.read(p.text)
        left |= dict.fromkeys(failed)
        for m in mentions:
            if main is not None and (m.text.id, m.num) not in main:
                continue
            links, reason = linker.link(m, d.date, about + " " + p.text)
            if reason:
                left[f"{m.text.label or m.text.id}, art. {m.num}", reason] = None
            for x in links:
                # A passage that names the version is better evidence than a bare number.
                if x.article not in kept or (m.wording and not kept[x.article][1].wording):
                    kept[x.article] = (x, m, p.where)
    return kept, list(left)


def _summary_for(d: Decision, num: str) -> int | None:
    """The summary that names this article, if there is one; the first one otherwise."""
    texts = [s.text.replace(" ", "").replace(".", "") for s in d.summaries]
    wanted = num.replace(" ", "").replace(".", "")
    return next((i for i, t in enumerate(texts) if wanted in t), 0 if texts else None)


def _batch(files: list[tuple[str, str, bytes]]):
    rows: dict[str, list[tuple]] = {
        "decision": [], "summary": [], "article_case": [], "not_linked": []
    }  # fmt: skip
    count: Counter = Counter()
    errors = []
    for kind, name, xml in files:
        try:
            d = xml if isinstance(xml, Decision) else FILES[kind][1](xml)
            if d is None:
                count[f"{kind}: not about the law"] += 1
                continue
            count[f"{kind}: decisions read"] += 1
            kept, left = link_decision(d, *_state)
        except Exception as e:  # one bad file must not stop the build, but it is reported
            errors.append(f"{name}: {type(e).__name__}: {e}")
            continue
        rows["not_linked"] += [(d.id, words[:300], reason) for words, reason in left]
        if not kept:
            count[f"{kind}: no article in force"] += 1
            continue
        count[f"{kind}: linked to an article"] += 1
        rows["decision"].append((d.id, d.court, d.formation, d.rank, d.date, d.number, d.ecli,
                                 d.solution, d.subject, d.url))  # fmt: skip
        rows["summary"] += [(d.id, i, s.titles, s.text) for i, s in enumerate(d.summaries)]
        x: Link
        for x, m, where in kept.values():
            rows["article_case"].append(
                (x.article, d.id, x.version, m.num, where, m.evidence[:300], int(x.changed),
                 x.similarity, x.rule, _summary_for(d, m.num))
            )  # fmt: skip
    return rows, count, errors


def _others(raw: Path, today: str) -> Iterator[tuple[str, str, Decision]]:
    """The sources that are not DILA files. Each one is optional."""
    eu = raw / "eu" / "eu.sqlite"
    if (raw / "cjeu" / "judgments.json").exists() and eu.exists():
        yield from (("cjeu", d.id, d) for d in cjeu(raw / "cjeu", eu) if d.date <= today)
    if (raw / "hudoc" / "hudoc.json").exists():
        yield from (("hudoc", d.id, d) for d in hudoc(raw / "hudoc" / "hudoc.json")
                    if d.date <= today)  # fmt: skip
    if (raw / "bofip" / "bofip.json").exists():
        yield from (("bofip", d.id, d) for d in bofip(raw / "bofip" / "bofip.json", today))


def _batches(files) -> Iterator[list]:
    files = iter(files)
    while batch := list(islice(files, BATCH)):
        yield batch


def build_cases(
    raw: Path, corpus: Path, versions: Path, out: Path, aliases: dict[str, str], today: str
) -> Counter:
    tmp = out.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;" + SCHEMA)
    db.execute("BEGIN")
    count: Counter = Counter()
    with versions.open("rb") as f:  # brings the file into memory: the look-ups are scattered
        while f.read(1 << 24):
            pass
    # The reader must not run ahead of the workers: the files hold a million decisions.
    slots = BoundedSemaphore(workers() * 8)

    def jobs() -> Iterator[list]:
        for batch in _batches(chain(iter_files(raw / "cases"), _others(raw, today))):
            slots.acquire()
            yield batch

    with mp.get_context("fork").Pool(
        workers(), initializer=_start, initargs=(corpus, versions, aliases, today)
    ) as pool:
        for rows, some, errors in pool.imap_unordered(_batch, jobs()):
            slots.release()
            for table, values in rows.items():
                if values:
                    marks = ",".join("?" * len(values[0]))
                    db.executemany(f"INSERT INTO {table} VALUES ({marks})", values)
            count += some
            count["errors"] += len(errors)
            for e in errors[:3]:
                print(f"  ERROR {e}")
    db.execute("COMMIT")
    db.executescript(INDEXES)
    count["links"] = db.execute("SELECT count(*) FROM article_case").fetchone()[0]
    count["articles with a decision"] = db.execute(
        "SELECT count(DISTINCT article_id) FROM article_case"
    ).fetchone()[0]
    for reason, n in db.execute("SELECT reason, count(*) FROM not_linked GROUP BY 1"):
        count[f"left out: {reason}"] = n
    db.close()
    tmp.replace(out)
    return count
