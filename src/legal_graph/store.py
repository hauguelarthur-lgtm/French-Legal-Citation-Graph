"""SQLite storage for parsed codes."""

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from legal_graph.models import Article

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE code(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE article(
  id_legi TEXT PRIMARY KEY, code_id TEXT NOT NULL REFERENCES code, num TEXT NOT NULL,
  path TEXT NOT NULL, etat TEXT, date_debut TEXT, date_fin TEXT, text TEXT, nota TEXT);
CREATE INDEX article_num ON article(code_id, num);
CREATE TABLE alinea(
  id TEXT PRIMARY KEY, article_id TEXT NOT NULL REFERENCES article, n INTEGER NOT NULL,
  n_main INTEGER, marker TEXT, parent_id TEXT REFERENCES alinea, text TEXT NOT NULL);
CREATE INDEX alinea_article ON alinea(article_id, n);
CREATE TABLE raw_link(
  article_id TEXT NOT NULL REFERENCES article, type TEXT, direction TEXT, target_id TEXT,
  target_text_id TEXT, target_nature TEXT, target_num TEXT, label TEXT);
CREATE INDEX raw_link_article ON raw_link(article_id);
"""


def write_db(
    path: Path, meta: dict[str, str], codes: dict[str, str], articles: Iterable[Article]
) -> None:
    """Rebuild the database from scratch, replacing the old one only on success."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    try:
        with db:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
            db.executemany("INSERT INTO code VALUES (?,?)", [(i, n) for n, i in codes.items()])
            for a in articles:
                sections = json.dumps([s.model_dump() for s in a.path], ensure_ascii=False)
                db.execute(
                    "INSERT INTO article VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        a.id_legi,
                        a.code_id,
                        a.num,
                        sections,
                        a.etat,
                        a.date_debut.isoformat(),
                        a.date_fin.isoformat(),
                        a.text,
                        a.nota,
                    ),
                )
                db.executemany(
                    "INSERT INTO alinea VALUES (?,?,?,?,?,?,?)",
                    [
                        (x.id, x.article_id, x.n, x.n_main, x.marker, x.parent_id, x.text)
                        for x in a.alineas
                    ],
                )
                db.executemany(
                    "INSERT INTO raw_link VALUES (?,?,?,?,?,?,?,?)",
                    [tuple(link.model_dump().values()) for link in a.links],
                )
    finally:
        db.close()
    tmp.replace(path)
