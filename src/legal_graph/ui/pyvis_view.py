"""Prototype graph display with pyvis."""

import html
from collections import Counter
from pathlib import Path

import networkx as nx
from pyvis.network import Network

TEXT_COLOURS = ["#2a78d6", "#d9822b", "#3a9d6e", "#a457c4", "#b8a020", "#d35d8f"]
OTHER_ARTICLE = "#5d6b7a"
OTHER = {"section": "#8b96a5", "text": "#8b96a5", "external": "#bcc3cc"}


def render(g: nx.MultiDiGraph, out: Path, root: str | None = None, note: str = "") -> None:
    """Write a standalone HTML page. Parallel citations are merged into one arrow."""
    simple = nx.DiGraph()
    simple.add_nodes_from(g.nodes(data=True))
    evidence: dict[tuple[str, str], list[str]] = {}
    for u, v, d in g.edges(data=True):
        if d["type"] == "CITES":
            simple.add_edge(u, v)
            said = d["evidence_text"] or "official link"
            evidence.setdefault((u, v), []).append(f"{said} ({d['confidence']:.2f}, {d['rule']})")

    # A fixed layout: letting the browser simulate thousands of nodes would freeze it.
    pos = nx.spring_layout(simple.to_undirected(), iterations=25, seed=1)
    size = simple.number_of_nodes()
    scale = (110 if size < 60 else 260) * max(3, size) ** 0.5
    # The texts with the most articles on screen get a colour; the others share one.
    shown = Counter(d["text_name"] for _, d in simple.nodes(data=True) if d["kind"] == "article")
    names = [n for n, _ in sorted(shown.items(), key=lambda x: (-x[1], x[0]))]
    colours = dict(zip(names, TEXT_COLOURS, strict=False))

    net = Network(height="95vh", width="100%", directed=True, cdn_resources="in_line")
    net.toggle_physics(False)
    large = simple.number_of_nodes() > 300

    def name(d: dict) -> str:
        """Numbers alone are ambiguous once several texts are shown."""
        if d["kind"] == "article" and len(names) > 1:
            return f"{d['label']} {d['text_name']}"
        return d["label"]

    for n, d in simple.nodes(data=True):
        cited = simple.in_degree(n)
        is_root = n == root
        title = d["label"] if d["kind"] != "article" else (
            f"{d['text_name']}, art. {d['num']} (cited by {cited})\n"
            f"{' > '.join(d['sections'])}\n\n{d['body'][:600]}"
        )  # fmt: skip
        net.add_node(
            n,
            label=" " if large and cited < 15 else name(d)[:48],
            title=title,
            color="#c8324a" if is_root else colours.get(d["text_name"], OTHER_ARTICLE)
            if d["kind"] == "article" else OTHER[d["kind"]],
            size=8 + 3 * cited**0.5 + (8 if is_root else 0),
            x=float(pos[n][0]) * scale, y=float(pos[n][1]) * scale,
            shape="dot" if d["kind"] == "article" else "square",
        )  # fmt: skip
    for (u, v), notes in evidence.items():
        net.add_edge(u, v, title="\n".join(notes[:5]), color="#c3c9d1", width=0.6)
    net.set_options(
        '{"physics": {"enabled": false}, "interaction": {"hover": true, "hideEdgesOnDrag": true},'
        ' "edges": {"smooth": false, "arrows": {"to": {"enabled": true, "scaleFactor": 0.4}}}}'
    )
    entries = [(n[:60], c) for n, c in colours.items()]
    if len(names) > len(colours):
        entries.append((f"{len(names) - len(colours)} other texts", OTHER_ARTICLE))
    entries += [
        ("Section or whole text", OTHER["section"]),
        ("Outside LEGI or repealed", OTHER["external"]),
    ]
    legend = "".join(
        f'<span style="color:{c}">●</span> {html.escape(n)} &nbsp; ' for n, c in entries
    )
    if note:
        legend += f"<br>{html.escape(note)}"
    page = net.generate_html(notebook=False).replace(
        "<body>", f'<body><p style="font:14px sans-serif;margin:8px">{legend}</p>', 1
    )
    out.write_text(page, encoding="utf-8")
