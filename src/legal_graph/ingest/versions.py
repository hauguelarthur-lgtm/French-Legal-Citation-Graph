"""Every version of every article, past ones included, and which article replaced which.

The corpus only holds the law in force. A court decision cites the law of its time: this file is
what connects "article 1382 du code civil" in 2010 to today's article 1240.
"""

import multiprocessing as mp
import re
import sqlite3
import zlib
from collections import Counter
from pathlib import Path

from lxml import etree

from legal_graph.ingest.corpus import BATCH, workers
from legal_graph.ingest.legi import iter_members
from legal_graph.parse.alineas import iter_lines
from legal_graph.parse.articles import PARSER, clean
from legal_graph.refs.parse import canon

SCHEMA = """
CREATE TABLE version(
  id TEXT PRIMARY KEY, text_id TEXT NOT NULL, key TEXT NOT NULL, num TEXT NOT NULL,
  start TEXT NOT NULL, end TEXT NOT NULL, laws TEXT NOT NULL, body BLOB NOT NULL);
CREATE TABLE successor(old TEXT NOT NULL, new TEXT NOT NULL, PRIMARY KEY(old, new)) WITHOUT ROWID;
"""
# Ministerial orders are half of the dump and are hardly ever cited by the courts.
SKIP = re.compile(rb'<TEXTE [^>]*nature="(?:ARRETE|DELIBERATION|AVIS|DECISION|CIRCULAIRE)[^"]*"')
# Who made this version: "MODIFIE cible" and "MODIFICATION source" both name the amending text.
MAKERS = {
    ("MODIFIE", "cible"), ("CREE", "cible"), ("MODIFICATION", "source"), ("CREATION", "source"),
    ("TRANSFERE", "cible"), ("TRANSFERT", "source"), ("CODIFICATION", "source"),
}  # fmt: skip
# On the old article, CONCORDANCE points to the new one with "cible"; CONCORDE with "source".
FORWARD = {("CONCORDANCE", "cible"), ("CONCORDE", "source")}
BACKWARD = {("CONCORDANCE", "source"), ("CONCORDE", "cible")}


def parse_version(xml: bytes) -> tuple[tuple | None, list[tuple[str, str]]]:
    """Return the row of table `version` and the (old, new) pairs written in this file."""
    root = etree.fromstring(xml, PARSER)
    aid = root.findtext("META/META_COMMUN/ID")
    meta = root.find("META/META_SPEC/META_ARTICLE")
    start, end = meta.findtext("DATE_DEBUT"), meta.findtext("DATE_FIN")
    num = clean(meta.findtext("NUM"))
    if not num or start >= end:  # stillborn versions, and articles that only amend another text
        return None, []
    laws, pairs = set(), []
    for link in root.iterfind("LIENS/LIEN"):
        kind = link.get("typelien", ""), link.get("sens", "")
        other = link.get("id", "")
        if kind in MAKERS:
            laws.update(re.findall(r"\b\d{2,4}-\d+\b(?!-)", "".join(link.itertext())))
        elif other.startswith("LEGIARTI") and kind in FORWARD:
            pairs.append((aid, other))
        elif other.startswith("LEGIARTI") and kind in BACKWARD:
            pairs.append((other, aid))
    # The same article, renumbered: its history lists several numbers.
    history = [v for v in root.iterfind("VERSIONS/VERSION/LIEN_ART") if v.get("id") != aid]
    pairs += [
        (aid, v.get("id"))
        for v in history
        if v.get("num") and canon(v.get("num")) != canon(num) and v.get("debut", "") >= end
    ]
    content = root.find("BLOC_TEXTUEL/CONTENU")
    body = "\n".join(iter_lines(content)) if content is not None else ""
    text_id = root.find("CONTEXTE/TEXTE").get("cid", "")
    row = (aid, text_id, canon(num), num, start, end, " ".join(sorted(laws)),
           zlib.compress(body.encode()))  # fmt: skip
    return row, pairs


def _parse_batch(batch: list[tuple[str, bytes]]):
    rows, pairs, errors = [], [], []
    for name, xml in batch:
        try:
            row, some = parse_version(xml)
            if row:
                rows.append(row)
                pairs += some
        except Exception as e:  # one bad file must not stop the build, but it is reported
            errors.append(f"{name}: {type(e).__name__}: {e}")
    return rows, pairs, errors


def _batches(dump: Path, slots):
    batch = []
    for member in iter_members(dump):
        if SKIP.search(member[1]):
            continue
        batch.append(member)
        if len(batch) == BATCH:
            slots.acquire()  # keeps the reader from filling the memory
            yield batch
            batch = []
    slots.acquire()
    yield batch


def build_versions(dump: Path, out: Path) -> Counter:
    count: Counter = Counter()
    tmp = out.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;" + SCHEMA)
    db.execute("BEGIN")
    n = workers()
    slots = mp.get_context("fork").BoundedSemaphore(n * 6)
    with mp.get_context("fork").Pool(n) as pool:
        for rows, pairs, errors in pool.imap_unordered(_parse_batch, _batches(dump, slots)):
            slots.release()
            # Some articles are filed twice. The copy that ends first is the more recent one.
            db.executemany(
                "INSERT INTO version VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "end = min(end, excluded.end)", rows
            )  # fmt: skip
            db.executemany("INSERT OR IGNORE INTO successor VALUES (?,?)", pairs)
            count["errors"] += len(errors)
            for e in errors[:5]:
                print(f"  ERROR {e}")
    # A link may be copied onto versions it does not concern: a successor is never older.
    count["successors dropped"] = db.execute(
        "DELETE FROM successor WHERE NOT EXISTS (SELECT 1 FROM version o, version n "
        "WHERE o.id = successor.old AND n.id = successor.new AND n.start >= o.start)"
    ).rowcount
    db.execute("COMMIT")
    db.execute("CREATE INDEX version_num ON version(text_id, key, start)")
    db.execute("CREATE INDEX version_day ON version(text_id, start)")
    db.execute("ANALYZE")  # without it, SQLite may read a whole code to find one article
    for table in ("version", "successor"):
        count[table] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    db.close()
    tmp.replace(out)
    return count
