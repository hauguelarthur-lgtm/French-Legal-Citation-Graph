"""National collective agreements (DILA, base KALI): agreements, amendments and extension orders.

Same files as LEGI, with two differences: each text belongs to a "container" (one agreement and
everything attached to it, identified by its IDCC), and an article is in force only if its status
says so as well: agreements that were terminated often keep an open end date.
"""

import re
from collections.abc import Iterator
from pathlib import Path

from lxml import etree

from legal_graph.ingest.legi import iter_members
from legal_graph.models import Article, Text
from legal_graph.parse.articles import PARSER, clean, parse_article, peek
from legal_graph.refs.parse import fold

STATE = re.compile(rb"<ETAT>VIGUEUR")
HOLDER = re.compile(rb'<CONTENEUR [^>]*\betat="VIGUEUR')
ONLY = "Applicable seulement aux adhérents des organisations signataires : texte non étendu."
SEVERAL = re.compile(r",\s+")  # an extension order files articles "1, 2, 3" together


def nature(raw: str) -> str:
    """The base has 180 spellings: "Avenant ", "ACCORD NATIONAL PROFESSIONNEL"…"""
    s = fold(raw).strip()
    if s.startswith("arrete"):
        return "ARRETE_EXTENSION"
    if s.startswith("avenant"):
        return "AVENANT_COLLECTIF"
    if s.startswith("convention"):
        return "CONVENTION_COLLECTIVE"
    if "accord" in s and not s.startswith(("adhesion", "denonciation", "constat")):
        return "ACCORD_COLLECTIF"
    return "ANNEXE_COLLECTIVE" if s.startswith("annexe") else "ACTE_COLLECTIF"


def members(dump: Path) -> Iterator[tuple[str, bytes]]:
    return iter_members(dump, "KALIARTI")


def parse(xml: bytes, ref: str) -> tuple[Text, Article] | None:
    if not (peek(xml, ref)[0] and STATE.search(xml) and HOLDER.search(xml)):
        return None
    text, article = parse_article(xml, ref)
    root = etree.fromstring(xml, PARSER)
    holder = root.find("CONTEXTE/CONTENEUR")
    idcc = holder.get("num") or ""
    label = clean(holder.get("titre"))
    label = re.split(r"\.?\s+(?=[ÉE]tendue?\b|JO|-\s)", label)[0].rstrip(". ")
    title = re.sub(r"(?<=\w)[.\s]+(?:[ÉE]tendue?|JO(?:NC|RF)?)\s.*$", "", text.title) or text.title
    text.nature = nature(text.nature)
    if label and fold(label)[:60] not in fold(title):
        title = f"{title} ({label}{f', IDCC {idcc}' if idcc else ''})"
    elif idcc:
        title = f"{title} (IDCC {idcc})"
    text.title, text.source, text.num = title, "KALI", idcc
    text.short = "" if len(title) <= 100 else f"{title[:97].rstrip()}…"
    text.version = f"https://www.legifrance.gouv.fr/conv_coll/id/{text.id}"
    article.num = SEVERAL.sub(", ", article.num)
    if article.etat == "VIGUEUR_NON_ETEN":
        article.nota = f"{ONLY}\n{article.nota}".strip()
    return text, article
