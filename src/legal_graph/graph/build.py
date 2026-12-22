"""Load parts of the stored graph into NetworkX.

The whole graph (700,000 articles) stays in SQLite, where following an edge either way is an index
lookup. Only what is being looked at is loaded.
"""

import sqlite3

import networkx as nx

EDGE = ["src_article", "dst", "src_alinea", "dst_alinea", "dst_kind", "type", "sources",
        "confidence", "rule", "evidence_text"]  # fmt: skip


def _batches(ids, size: int = 500):
    ids = list(ids)
    for i in range(0, len(ids), size):
        yield ids[i : i + size]


def edges_of(db: sqlite3.Connection, ids, outgoing: bool = True) -> list[dict]:
    """Citations made by the articles `ids`, or citing them (CITED_BY).

    OWN_SECTION edges are left out: "du présent titre" is not a citation.
    """
    column = "src_article" if outgoing else "dst"
    out = []
    for batch in _batches(ids):
        marks = ",".join("?" * len(batch))
        rows = db.execute(
            f"SELECT {', '.join(EDGE)} FROM edge "
            f"WHERE type <> 'OWN_SECTION' AND {column} IN ({marks})",
            batch,
        )
        out += [dict(zip(EDGE, r, strict=True)) for r in rows]
    return out


def section_path(db: sqlite3.Connection, section_id: str | None) -> list[str]:
    """Titles from the outermost section to this one."""
    titles: list[str] = []
    while section_id and (
        row := db.execute(
            "SELECT title, parent_id FROM section WHERE id = ?", (section_id,)
        ).fetchone()
    ):
        titles.insert(0, row[0])
        section_id = row[1] if len(titles) < 20 else None
    return titles


def _describe(db: sqlite3.Connection, ids: set[str]) -> dict[str, dict]:
    """Attributes of each node, whatever its kind."""
    out: dict[str, dict] = {}
    text_name = "CASE WHEN t.nature = 'CODE' OR t.short = '' THEN t.title ELSE t.short END"
    for batch in _batches(ids):
        marks = f"({','.join('?' * len(batch))})"
        for i, tid, num, section, name, nature in db.execute(
            f"SELECT a.id_legi, a.text_id, a.num, a.section_id, {text_name}, t.nature "
            f"FROM article a JOIN text t ON t.id = a.text_id WHERE a.id_legi IN {marks}",
            batch,
        ):
            body = db.execute("SELECT text FROM alinea WHERE article_id = ? ORDER BY n", (i,))
            out[i] = dict(kind="article", text_id=tid, text_name=name, nature=nature, num=num,
                          label=f"art. {num}" if num else "art. (no number)",
                          sections=section_path(db, section),
                          body="\n".join(t for (t,) in body))  # fmt: skip
        for i, tid, title in db.execute(
            f"SELECT id, text_id, title FROM section WHERE id IN {marks}", batch
        ):
            out[i] = dict(kind="section", text_id=tid, label=title)
        for i, name in db.execute(
            f"SELECT t.id, {text_name} FROM text t WHERE id IN {marks}", batch
        ):
            out[i] = dict(kind="text", text_id=i, label=name)
        for i, label in db.execute(f"SELECT id, label FROM external WHERE id IN {marks}", batch):
            out[i] = dict(kind="external", label=label)
    return out


def _graph(db: sqlite3.Connection, nodes: set[str], edges: list[dict]) -> nx.MultiDiGraph:
    g = nx.MultiDiGraph()
    g.add_nodes_from(_describe(db, nodes).items())
    for e in edges:
        g.add_edge(e["src_article"], e["dst"], **e)
    return g


def neighbourhood(
    db: sqlite3.Connection, root: str, depth: int = 1, max_nodes: int = 250, min_conf: float = 0.0
) -> tuple[nx.MultiDiGraph, int]:
    """Everything within `depth` citations of an article, followed both ways.

    Some articles are cited thousands of times, so at most `max_nodes` are kept: nearest first,
    then the most confident. Returns the graph and the number of neighbours left out.
    """
    nodes = {root}
    frontier = {root}
    left_out: set[str] = set()
    edges: dict[tuple, dict] = {}
    for _ in range(depth):
        best: dict[str, float] = {}
        step = edges_of(db, sorted(frontier)) + edges_of(db, sorted(frontier), outgoing=False)
        for e in step:
            if e["confidence"] < min_conf:
                continue
            edges[tuple(e.values())] = e
            for n in (e["src_article"], e["dst"]):
                if n not in nodes:
                    best[n] = max(best.get(n, 0), e["confidence"])
        ranked = sorted(best, key=lambda n: (-best[n], n))
        room = max_nodes - len(nodes)
        frontier = set(ranked[:room])
        left_out |= set(ranked[room:])
        nodes |= frontier
    kept = [e for e in edges.values() if e["src_article"] in nodes and e["dst"] in nodes]
    return _graph(db, nodes, kept), len(left_out - nodes)


def text_graph(db: sqlite3.Connection, text_id: str) -> nx.MultiDiGraph:
    """The citations between the articles of one text."""
    ids = {i for (i,) in db.execute("SELECT id_legi FROM article WHERE text_id = ?", (text_id,))}
    edges = [e for e in edges_of(db, sorted(ids)) if e["dst"] in ids]
    return _graph(db, {n for e in edges for n in (e["src_article"], e["dst"])}, edges)
