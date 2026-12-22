"""SQLite storage: one database per reference date, shared by all domains."""

import sqlite3
from collections.abc import Iterable
from pathlib import Path

from legal_graph.models import Article, Edge, External, Text, Unresolved

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
-- Repealed texts are listed too (in_force = 0), so that references to them can be named.
CREATE TABLE text(
  id TEXT PRIMARY KEY, nature TEXT, num TEXT, date TEXT, nor TEXT, short TEXT, title TEXT,
  source TEXT, version TEXT, role TEXT, subjects TEXT,
  in_force INTEGER NOT NULL, cited_by INTEGER NOT NULL DEFAULT 0);
CREATE TABLE section(
  id TEXT PRIMARY KEY, text_id TEXT NOT NULL, parent_id TEXT, title TEXT NOT NULL);
CREATE TABLE article(
  id_legi TEXT PRIMARY KEY, text_id TEXT NOT NULL, num TEXT NOT NULL, section_id TEXT,
  etat TEXT, date_debut TEXT, date_fin TEXT, nota TEXT, title TEXT)
  WITHOUT ROWID;
CREATE TABLE alinea(
  article_id TEXT NOT NULL, n INTEGER NOT NULL, n_main INTEGER, marker TEXT, parent_n INTEGER,
  text TEXT NOT NULL, PRIMARY KEY(article_id, n)) WITHOUT ROWID;
CREATE TABLE raw_link(
  article_id TEXT NOT NULL, direction TEXT, target_id TEXT, target_text_id TEXT, target_num TEXT);
"""
INDEXES = """
CREATE INDEX article_num ON article(text_id, num);
CREATE INDEX raw_link_out ON raw_link(article_id) WHERE direction = 'source';
CREATE INDEX raw_link_in ON raw_link(target_id) WHERE direction = 'cible';
"""
GRAPH_SCHEMA = """
DROP TABLE IF EXISTS edge; DROP TABLE IF EXISTS external;
DROP TABLE IF EXISTS unresolved; DROP TABLE IF EXISTS official_ignored;
CREATE TABLE external(id TEXT PRIMARY KEY, label TEXT NOT NULL);
CREATE TABLE edge(
  src_article TEXT NOT NULL, src_alinea TEXT, dst TEXT NOT NULL, dst_kind TEXT NOT NULL,
  dst_alinea TEXT, type TEXT NOT NULL, sources TEXT NOT NULL, confidence REAL NOT NULL,
  rule TEXT NOT NULL, evidence_text TEXT, raw_target_id TEXT);
CREATE TABLE unresolved(src_alinea TEXT NOT NULL, evidence_text TEXT, reason TEXT NOT NULL);
CREATE TABLE official_ignored(src_article TEXT NOT NULL, raw_target_id TEXT, dst TEXT NOT NULL);
"""
GRAPH_INDEXES = """
CREATE INDEX edge_src ON edge(src_article);
CREATE INDEX edge_dst ON edge(dst);
"""


def connect(path: Path, write: bool = False) -> sqlite3.Connection:
    if not write and not path.exists():
        raise FileNotFoundError(f"{path} does not exist: run `legal-graph build` first")
    db = sqlite3.connect(path if write else f"file:{path}?mode=ro", uri=not write)
    db.execute("PRAGMA cache_size = -200000")
    return db


def article_rows(a: Article) -> dict[str, list[tuple]]:
    """Turn an article into table rows. Done in the workers, as it is cheaper to send."""
    parents = [None, *(s.id for s in a.path)]
    return {
        "section": [(s.id, a.text_id, p, s.title) for p, s in zip(parents, a.path, strict=False)],
        "article": [(a.id_legi, a.text_id, a.num, parents[-1], a.etat, a.date_debut.isoformat(),
                     a.date_fin.isoformat(), a.nota, a.title)],
        "alinea": [(a.id_legi, x.n, x.n_main, x.marker,
                    int(x.parent_id.split("#")[1]) if x.parent_id else None, x.text)
                   for x in a.alineas],
        "raw_link": [tuple(link.model_dump().values()) for link in a.links],
    }  # fmt: skip


class CorpusWriter:
    """Builds the database in a temporary file that replaces the old one only on success."""

    def __init__(self, path: Path):
        self.path = path
        self.tmp = path.with_suffix(".tmp")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.tmp.unlink(missing_ok=True)
        self.db = sqlite3.connect(self.tmp)
        self.db.executescript(
            "PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF; PRAGMA cache_size = -1000000;"
        )
        self.db.executescript(SCHEMA)
        self.db.execute("BEGIN")

    def add(self, rows: dict[str, list[tuple]]) -> None:
        for table, values in rows.items():
            if values:
                verb = "INSERT OR IGNORE" if table == "section" else "INSERT"
                marks = ",".join("?" * len(values[0]))
                self.db.executemany(f"{verb} INTO {table} VALUES ({marks})", values)

    def drop(self, articles: Iterable[str]) -> dict[str, int]:
        """Take articles out again. Returns the number of rows removed from each table."""
        ids = [(i,) for i in articles]
        columns = {"article": "id_legi", "alinea": "article_id", "raw_link": "article_id"}
        self.db.execute("CREATE TEMP TABLE gone (id TEXT PRIMARY KEY)")
        self.db.executemany("INSERT INTO gone VALUES (?)", ids)
        return {
            table: self.db.execute(
                f"DELETE FROM {table} WHERE {column} IN (SELECT id FROM gone)"
            ).rowcount
            for table, column in columns.items()
        }

    def finish(self, texts: Iterable[tuple[Text, bool]], meta: dict[str, str]) -> int:
        """Write the texts and the indexes. Returns the number of texts in force."""
        self.db.executemany(
            "INSERT INTO text VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)",
            [(*t.model_dump().values(), int(current)) for t, current in texts],
        )
        self.db.execute(
            "UPDATE text SET in_force = 0 WHERE id NOT IN (SELECT text_id FROM article)"
        )
        in_force = self.db.execute("SELECT count(*) FROM text WHERE in_force").fetchone()[0]
        self.db.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
        self.db.execute("COMMIT")
        self.db.executescript(INDEXES)
        self.db.execute("ANALYZE")
        self.db.close()
        self.tmp.replace(self.path)
        return in_force

    def abort(self) -> None:
        self.db.close()
        self.tmp.unlink(missing_ok=True)


def edge_row(e: Edge) -> tuple:
    return (e.src_article, e.src_alinea, e.dst, e.dst_kind, e.dst_alinea, e.type,
            "+".join(sorted(e.sources)), e.confidence, e.rule, e.evidence_text,
            e.raw_target_id)  # fmt: skip


def write_graph(
    db: sqlite3.Connection,
    results: Iterable[tuple[list[Edge], list[External], list[Unresolved], list[tuple]]],
) -> None:
    """Replace the graph tables, in one transaction. The articles are left as they are."""
    db.execute("BEGIN")
    try:
        for statement in filter(str.strip, GRAPH_SCHEMA.split(";")):
            db.execute(statement)
        for edges, external, unresolved, ignored in results:
            db.executemany(f"INSERT INTO edge VALUES ({','.join('?' * 11)})", map(edge_row, edges))
            db.executemany(
                "INSERT OR IGNORE INTO external VALUES (?,?)", [(x.id, x.label) for x in external]
            )
            db.executemany(
                "INSERT INTO unresolved VALUES (?,?,?)",
                [(u.src_alinea, u.evidence_text, u.reason) for u in unresolved],
            )
            db.executemany("INSERT INTO official_ignored VALUES (?,?,?)", ignored)
        for statement in filter(str.strip, GRAPH_INDEXES.split(";")):
            db.execute(statement)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
