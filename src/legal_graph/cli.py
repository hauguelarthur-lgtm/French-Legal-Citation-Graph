"""Command line: `legal-graph eu|sources|build|graph|cases|show|view <domain.yaml>`."""

import argparse
import re
import sqlite3
import sys
from pathlib import Path

import yaml

from legal_graph.cases.build import build_cases
from legal_graph.cases.european import cjeu as decisions_of_eu_court
from legal_graph.cases.show import cases_for, count_cases, describe
from legal_graph.config import CODES_FILE, ROOT, DomainConfig, load_domain
from legal_graph.ingest import circulars, cjeu, eu, open_data
from legal_graph.ingest.corpus import build_corpus
from legal_graph.ingest.legi import find_dump
from legal_graph.ingest.versions import build_versions
from legal_graph.refs.parse import canon, fold
from legal_graph.refs.resolve import build_graph
from legal_graph.store import connect

DATA = ROOT / "data"
EU_STORE = DATA / "raw" / "eu" / "eu.sqlite"


def db_path(cfg: DomainConfig) -> Path:
    """One corpus per reference date, shared by the domains that use this date."""
    return DATA / "processed" / f"legi_{cfg.reference_date}.sqlite"


def cases_path(cfg: DomainConfig) -> Path:
    return DATA / "processed" / f"cases_{cfg.reference_date}.sqlite"


def fetch_eu(cfg: DomainConfig) -> None:
    """Download the EU acts in force. Run it again after an interruption: it resumes."""
    decisions: set[str] = set()
    if db_path(cfg).exists():
        db = connect(db_path(cfg))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'external'").fetchone():
            decisions = eu.cited_decisions(db)
        db.close()  # the download is long: do not hold the corpus meanwhile
    store = eu.open_store(EU_STORE)
    print("Listing the acts…", flush=True)
    eu.list_acts(store, decisions)
    for name, n in eu.download(store, cfg.reference_date.isoformat()).items():
        print(f"{n:12,} {name}")


def fetch_sources(cfg: DomainConfig, only: list[str]) -> None:
    """Download the optional sources. Run it again after an interruption: it resumes."""
    raw, ref = DATA / "raw", cfg.reference_date.isoformat()

    def circular_texts() -> None:
        open_data.circulars(raw / "circulaires")
        circulars.extract_deposits(raw / "circulaires")
        for year in range(2014, 2008, -1):  # 19 GB are read, only the text is kept
            circulars.extract_year(raw / "circulaires", year)

    def eu_court() -> None:
        if not EU_STORE.exists():
            sys.exit("The EU Court needs EU law: run `legal-graph eu` first")
        judgments = cjeu.list_judgments(raw / "cjeu" / "judgments.json")
        cjeu.old_treaty(raw / "cjeu" / "ec_treaty_1997.html")
        acts = {c for (c,) in eu.open_store(EU_STORE).execute("SELECT celex FROM act")}
        acts |= set(eu.BASE_TEXTS)
        wanted = {
            d.id
            for d in decisions_of_eu_court(raw / "cjeu", EU_STORE)
            if any(x.text in acts for x in d.direct)
        }
        cjeu.fetch_rulings(judgments, raw / "cjeu" / "rulings.sqlite", wanted)

    steps = {
        "agreements": lambda: open_data.dila_full("KALI", raw / "kali"),
        "treaties": lambda: open_data.treaties(raw, ref),
        "circulars": circular_texts,
        "courts": lambda: [open_data.dila_full(n, raw / "cases") for n in ("INCA", "JADE")],
        "eu-court": eu_court,
        "human-rights-court": lambda: open_data.hudoc(raw / "hudoc"),
        "tax-guidance": lambda: open_data.bofip(raw / "bofip"),
    }
    if unknown := set(only) - set(steps):
        sys.exit(f"Unknown source {', '.join(unknown)}. Choose from: {', '.join(steps)}")
    for name, step in steps.items():
        if not only or name in only:
            print(f"{name}…", flush=True)
            step()


def build(cfg: DomainConfig) -> None:
    dump, dump_date = find_dump(DATA / "raw" / "legi")
    if cfg.reference_date > dump_date:
        sys.exit(f"reference_date {cfg.reference_date} is later than the dump ({dump_date}).")
    print(f"Reading {dump.name}")
    count = build_corpus(dump, cfg.reference_date.isoformat(), db_path(cfg), EU_STORE, DATA / "raw")
    for name, n in count.items():
        print(f"{n:12,} {name}")
    print(f"Wrote {db_path(cfg).relative_to(ROOT)}. Next: legal-graph graph")


def graph(cfg: DomainConfig) -> None:
    """Extract citations from the parsed articles and store them as edges."""
    if not db_path(cfg).exists():
        sys.exit("No corpus for this date: run `legal-graph build` first")
    count = build_graph(db_path(cfg), yaml.safe_load(CODES_FILE.read_text(encoding="utf-8")))
    for name, n in sorted(count.items(), key=lambda x: (x[0].split()[0], -x[1])):
        if n >= 100 or not name.startswith("unresolved"):
            print(f"{n:12,} {name}")


def cases(cfg: DomainConfig) -> None:
    """Link the court decisions to the articles in force."""
    if not db_path(cfg).exists():
        sys.exit("No corpus for this date: run `legal-graph build` first")
    dump, _ = find_dump(DATA / "raw" / "legi")
    versions = db_path(cfg).with_name(f"versions_{dump.name.split('_')[3][:8]}.sqlite")
    if not versions.exists():  # depends on the dump only, not on the reference date
        print("Reading the past versions of the articles…", flush=True)
        build_versions(dump, versions)
    aliases = yaml.safe_load(CODES_FILE.read_text(encoding="utf-8"))
    print("Reading the decisions…", flush=True)
    count = build_cases(DATA / "raw", db_path(cfg), versions, cases_path(cfg), aliases,
                        cfg.reference_date.isoformat())  # fmt: skip
    for name, n in sorted(count.items()):
        print(f"{n:12,} {name}")


def find_texts(db: sqlite3.Connection, name: str) -> list[tuple[str, str]]:
    """Texts in force by ID, number ("78-17") or the beginning of their title."""
    rows = db.execute(
        "SELECT id, title FROM text WHERE in_force AND (id = ?1 OR num = ?1)", (name,)
    ).fetchall()
    if rows:
        return rows
    wanted = " ".join(re.findall(r"\w+", fold(name)))
    every = db.execute("SELECT id, title FROM text WHERE in_force ORDER BY nature <> 'CODE', id")
    found = [(i, t) for i, t in every if " ".join(re.findall(r"\w+", fold(t))).startswith(wanted)]
    exact = [(i, t) for i, t in found if fold(t).strip(" .") == fold(name).strip(" .")]
    return exact or found


def find_articles(db, cfg: DomainConfig, num: str, text: str | None) -> list[str]:
    if text:
        texts = find_texts(db, text)
        if not texts:
            sys.exit(f"No text in force matches {text!r}")
        if len(texts) > 1:
            for i, title in texts[:15]:
                print(f"  {i}  {title[:110]}")
            sys.exit(f"{len(texts)} texts match {text!r}: use an ID or a longer title")
        ids = [texts[0][0]]
    else:
        ids = list(cfg.code_ids().values())
    found = [
        a
        for t in ids
        for a, n in db.execute("SELECT id_legi, num FROM article WHERE text_id = ?", (t,))
        if canon(n) == canon(num)
    ]
    if not found:
        sys.exit(f"No article {num} in force in {text or ', '.join(cfg.main_codes)}")
    return found


def show(cfg: DomainConfig, num: str, text: str | None) -> None:
    from legal_graph.graph.build import article_label, section_path

    db = connect(db_path(cfg))
    decisions = connect(cases_path(cfg)) if cases_path(cfg).exists() else None
    for aid in find_articles(db, cfg, num, text):
        title, n, start, section, nota = db.execute(
            "SELECT t.title, a.num, a.date_debut, a.section_id, a.nota "
            "FROM article a JOIN text t ON t.id = a.text_id WHERE a.id_legi = ?", (aid,)
        ).fetchone()  # fmt: skip
        print(f"\n{article_label(n, title)} ({aid}, since {start})")
        print("  " + " > ".join(section_path(db, section)))
        for n, parent, line in db.execute(
            "SELECT n, parent_n, text FROM alinea WHERE article_id = ? ORDER BY n", (aid,)
        ):
            print(f"  [{n}{f' in {parent}' if parent else ''}] {line}")
        if nota:
            print(f"  NOTA: {nota}")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'edge'").fetchone():
            continue  # `legal-graph graph` has not been run yet
        count = "SELECT count(DISTINCT {}) FROM edge WHERE {} = ? AND type <> 'OWN_SECTION'"
        out = db.execute(count.format("dst", "src_article"), (aid,)).fetchone()[0]
        cited = db.execute(count.format("src_article", "dst"), (aid,)).fetchone()[0]
        print(f"  Cites {out} articles or texts, cited by {cited} articles")
        if decisions:
            print(f"  {count_cases(decisions, aid)} court decisions")
            for case in cases_for(decisions, aid):
                print(f"  - {describe(case, num)}")


def view(cfg: DomainConfig, num: str | None, text: str | None, depth: int, nodes: int) -> None:
    from legal_graph.graph.build import article_label, neighbourhood, text_graph
    from legal_graph.graph.contents import add_cases, add_contents
    from legal_graph.ui.pyvis_view import render

    db = connect(db_path(cfg))
    if num is None:
        texts = find_texts(db, text or cfg.main_codes[0])
        if len(texts) != 1:
            sys.exit(f"{len(texts)} texts match {text!r}: use an ID or a longer title")
        tid, title = texts[0]
        g, root, note, name = text_graph(db, tid), None, title, tid
        if not g:
            sys.exit(f"No citation between the articles of {title}")
    else:
        root = find_articles(db, cfg, num, text)[0]
        g, left_out = neighbourhood(db, root, depth, nodes)
        d = g.nodes[root]
        note = f"Around {article_label(d['num'], d['text_name'])}"
        note += f": {left_out} more neighbours not shown" if left_out else ""
        name = root.replace("/", "_")  # EU articles: "32016R0679/a6"
    past = sorted((DATA / "processed").glob("versions_*.sqlite"))  # made by `legal-graph cases`
    add_contents(db, g, connect(past[-1]) if past else None, cfg.reference_date.isoformat())
    if cases_path(cfg).exists():
        add_cases(connect(cases_path(cfg)), g)
    out = DATA / "processed" / "views" / f"{name}.html"
    out.parent.mkdir(exist_ok=True)
    render(g, out, root, note)
    print(note)
    print(f"{g.number_of_nodes()} nodes, {g.number_of_edges()} citations: {out.relative_to(ROOT)}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="legal-graph")
    sub = parser.add_subparsers(dest="cmd", required=True)
    helps = {
        "eu": "download EU law (optional, before build)",
        "sources": "download treaties, collective agreements, circulars and more courts (optional)",
        "build": "read every text in force from the dump",
        "graph": "extract the citations (run after build)",
        "cases": "link court decisions to the articles (optional, after build)",
        "show": "print an article, and the main decisions about it",
        "view": "draw the surroundings of an article, or a whole text, as an HTML page",
    }
    for cmd, about in helps.items():
        p = sub.add_parser(cmd, help=about)
        p.add_argument("config", type=Path)
        if cmd == "sources":
            p.add_argument("only", nargs="*", help="only these ones, e.g. treaties circulars")
        if cmd in ("show", "view"):
            p.add_argument("num", nargs="?" if cmd == "view" else None)
            p.add_argument("--text", help='title, number ("78-17") or ID; default: the main codes')
        if cmd == "view":
            p.add_argument("--depth", type=int, default=1)
            p.add_argument("--nodes", type=int, default=250, help="most nodes to draw")
    args = parser.parse_args()
    cfg = load_domain(args.config)
    if args.cmd == "eu":
        fetch_eu(cfg)
    elif args.cmd == "sources":
        fetch_sources(cfg, args.only)
    elif args.cmd == "build":
        build(cfg)
    elif args.cmd == "graph":
        graph(cfg)
    elif args.cmd == "cases":
        cases(cfg)
    elif args.cmd == "show":
        show(cfg, args.num, args.text)
    else:
        view(cfg, args.num, args.text, args.depth, args.nodes)


if __name__ == "__main__":
    main()
