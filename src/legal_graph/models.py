"""Data model shared by all domains."""

from datetime import date
from typing import Literal

from pydantic import BaseModel


class Section(BaseModel):
    id: str
    title: str


class RawLink(BaseModel):
    """A LIEN element as published. `target_id` may be an outdated version: resolve it in M2."""

    article_id: str
    type: str
    direction: str  # LEGI "sens": source = this article cites, cible = this article is cited
    target_id: str
    target_text_id: str
    target_nature: str
    target_num: str
    label: str


class Alinea(BaseModel):
    id: str  # "<article_id>#<n>"
    article_id: str
    n: int  # position counting every line, list items included
    n_main: int | None  # position ignoring list content; None inside a list
    marker: str | None  # "1°", "a)", "-", "II."
    parent_id: str | None  # the alinéa this one hangs from, inside a list
    text: str


class Article(BaseModel):
    id_legi: str
    code_id: str
    num: str
    path: list[Section]  # outermost first; the levels vary between codes
    etat: str
    date_debut: date
    date_fin: date
    text: str
    nota: str
    alineas: list[Alinea]
    links: list[RawLink]


class Edge(BaseModel):
    """A citation. CITED_BY is not stored: it is CITES read backwards."""

    src_alinea: str | None  # None when only the official link, which has no alinéa, is known
    src_article: str
    dst: str
    dst_alinea: str | None = None
    type: Literal["CITES", "STRUCTURE", "SEMANTIC"]
    sources: list[Literal["official", "regex", "embedding"]]
    confidence: float
    evidence_text: str | None = None
    raw_target_id: str | None = None
