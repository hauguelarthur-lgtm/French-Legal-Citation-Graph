"""Prototype graph display with pyvis."""

import html
import json
from collections import Counter
from pathlib import Path

import networkx as nx
from pyvis.network import Network

from legal_graph.graph.build import article_label

TEXT_COLOURS = ["#2a78d6", "#d9822b", "#3a9d6e", "#a457c4", "#b8a020", "#d35d8f"]
OTHER_ARTICLE = "#5d6b7a"
PANEL = Path(__file__).with_name("panel.html")
OTHER = {"text": "#8b96a5", "external": "#bcc3cc"}
# vis.js puts the whole tooltip on one line unless told otherwise.
TOOLTIP = "<style>div.vis-tooltip{white-space:pre-wrap !important;max-width:560px}</style>"


def cut(text: str, size: int) -> str:
    return text if len(text) <= size else text[:size].rstrip() + "…"


def _panel(simple: nx.DiGraph) -> str:
    """The side panel opened by a click: full text, and decisions with their links."""
    details = {
        n: {
            "title": article_label(d["num"], d["text_name"])
            if d["kind"] == "article"
            else d.get("heading", d["label"]),
            "path": " > ".join(d.get("sections", [])),
            "body": d.get("body", ""),
            "nota": d.get("nota", ""),
            "url": d.get("url", ""),
            "parts": d.get("parts", []),
            "count": d.get("case_count", 0),
            "cases": d.get("cases", []),
        }
        for n, d in simple.nodes(data=True)
    }
    # "<" is escaped so that no text can close the script.
    data = json.dumps(details, ensure_ascii=False).replace("<", "\\u003c")
    return PANEL.read_text(encoding="utf-8").replace("/*DETAILS*/", data)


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
            return f"{d['label']} {d['text_name']}".strip()
        return d["label"]

    for n, d in simple.nodes(data=True):
        cited = simple.in_degree(n)
        is_root = n == root
        if d["kind"] == "article":
            title = (
                f"{article_label(d['num'], d['text_name'])} (cited by {cited})\n"
                f"{' > '.join(d['sections'])}\n\n{cut(d['body'], 600)}"
            )
            title += "".join(f"\n\nAlso refers to: {p}" for p in d.get("parts", [])[:5])
            if count := d.get("case_count"):
                title += f"\n\n{count} court decision{'s' * (count > 1)} (click to read):"
                title += "".join(f"\n- {c['head']}" for c in d["cases"][:3])
        else:
            title = f"{d.get('heading', d['label'])}\n\n{cut(d.get('body', ''), 1200)}"
        label = name(d)[:48] + (f"\n⚖ {d['case_count']}" if d.get("case_count") else "")
        net.add_node(
            n,
            label=" " if large and cited < 15 else label,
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
        ("Whole text", OTHER["text"]),
        ("Not in the corpus or repealed", OTHER["external"]),
    ]
    legend = "".join(
        f'<span style="color:{c}">●</span> {html.escape(n)} &nbsp; ' for n, c in entries
    )
    legend += "<br>Click a node to read it. ⚖ = number of court decisions on the article."
    if note:
        legend += f"<br>{html.escape(note)}"
    page = net.generate_html(notebook=False).replace(
        "<body>", f'<body>{TOOLTIP}<p style="font:14px sans-serif;margin:8px">{legend}</p>', 1
    )
    page = page.replace("</body>", f"{_panel(simple)}</body>")
    out.write_text(page, encoding="utf-8")
