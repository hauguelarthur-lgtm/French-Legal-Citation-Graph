"""Command line: `legal-graph build <domain.yaml>` and `legal-graph show <domain.yaml> <num>`."""

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from legal_graph.config import ROOT, DomainConfig, load_domain
from legal_graph.ingest.legi import extract_codes, find_dump
from legal_graph.parse.articles import parse_code
from legal_graph.store import write_db

DATA = ROOT / "data"


def db_path(cfg: DomainConfig) -> Path:
    return DATA / "processed" / f"{cfg.domain}.sqlite"


def build(cfg: DomainConfig) -> None:
    dump, dump_date = find_dump(DATA / "raw" / "legi")
    if cfg.reference_date > dump_date:
        sys.exit(f"reference_date {cfg.reference_date} is later than the dump ({dump_date}).")
    codes = cfg.code_ids()
    print(f"Extracting from {dump.name} (skipped if already done)")
    dirs = extract_codes(dump, list(codes.values()), DATA / "interim" / dump_date.isoformat())

    articles = []
    for name, cid in codes.items():
        arts = parse_code(dirs[cid], cid, name, cfg.reference_date)
        articles += arts
        dupes = [n for n, c in Counter(a.num for a in arts).items() if c > 1]
        empty = [a.num for a in arts if not a.alineas]
        print(
            f"{name}: {len(arts)} articles in force, {sum(len(a.alineas) for a in arts)} alinéas, "
            f"{sum(x.marker is not None for a in arts for x in a.alineas)} list items"
        )
        print(f"  duplicate numbers: {dupes or 'none'} | empty: {empty or 'none'}")
    meta = {"reference_date": cfg.reference_date.isoformat(), "dump": dump.name}
    write_db(db_path(cfg), meta, codes, articles)
    print(f"Wrote {db_path(cfg).relative_to(ROOT)}")


def show(cfg: DomainConfig, num: str) -> None:
    db = sqlite3.connect(f"file:{db_path(cfg)}?mode=ro", uri=True)
    rows = db.execute(
        "SELECT a.id_legi, c.name, a.path, a.date_debut FROM article a "
        "JOIN code c ON c.id = a.code_id WHERE a.num = ?",
        (num,),
    ).fetchall()
    if not rows:
        sys.exit(f"No article {num} in {cfg.domain}")
    for aid, code, path, start in rows:
        print(f"\n{code}, art. {num} ({aid}, since {start})")
        print("  " + " > ".join(s["title"] for s in json.loads(path)))
        for n, parent, text in db.execute(
            "SELECT n, parent_id, text FROM alinea WHERE article_id = ? ORDER BY n", (aid,)
        ):
            print(f"  [{n}{' in ' + parent.split('#')[1] if parent else ''}] {text}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="legal-graph")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("build", "show"):
        p = sub.add_parser(cmd)
        p.add_argument("config", type=Path)
        if cmd == "show":
            p.add_argument("num")
    args = parser.parse_args()
    cfg = load_domain(args.config)
    if args.cmd == "build":
        build(cfg)
    else:
        show(cfg, args.num)


if __name__ == "__main__":
    main()
