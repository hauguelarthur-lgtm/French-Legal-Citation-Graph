"""Official tax guidance (BOFiP), linked to the articles each document is mainly about.

It is not case law, but it is binding on the tax administration (LPF, art. L. 80 A).
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path

from lxml import html

from legal_graph.cases.read import Decision, Passage, Summary

RANK = 9  # after the published decisions, before the unpublished ones
PAGE = re.compile(r"/(\d+)-PGP")  # the same BOI number can be used by two pages in force
BLOCKS = "p li td h1 h2 h3 h4 h5 h6".split()


def bofip(path: Path, today: str) -> Iterator[Decision]:
    for r in json.loads(path.read_text(encoding="utf-8")):
        name = r.get("identifiant_juridique") or ""
        if r["type"] != "Contenu" or not name or r["debut_de_validite"] > today:
            continue  # news items, and guidance newer than the reference date
        lines = [r["titre"]]
        if body := (r.get("contenu_html") or "").replace('""', '"'):
            for el in html.fromstring(f"<div>{body}</div>").iter(*BLOCKS):
                if el.find(".//p") is None and (t := " ".join(el.text_content().split())):
                    lines.append(t)
        page = PAGE.search(r["permalien"])[1]
        yield Decision(
            id=f"BOFIP-{page}", court="Administration fiscale (BOFiP)",
            formation="doctrine en vigueur", rank=RANK, date=r["debut_de_validite"],
            number=name, ecli="", solution="",
            subject=r["titre"], url=r["permalien"],
            summaries=[Summary(titles=r["titre"], text="")],
            passages=[Passage(where="guidance", text=t) for t in lines if "rticle" in t],
        )  # fmt: skip
