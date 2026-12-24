"""Data model shared by all domains."""

from datetime import date
from typing import Literal

from pydantic import BaseModel


class Text(BaseModel):
    """A code, law, ordinance, decree, arrêté…"""

    id: str  # the CID: LEGITEXT… for codes, JORFTEXT… for the others
    nature: str  # CODE, LOI, DECRET, ARRETE…
    num: str  # "93-975"; empty for codes and most arrêtés
    date: str  # signature date
    nor: str
    short: str  # "Décret n°93-975 du 27 juillet 1993"
    title: str
    source: str = "LEGI"  # or EU, KALI (collective agreements), TREATY, CIRCULAIRE
    # or LOCAL: the codes of New Caledonia and French Polynesia (role: NC or PF)
    # EU: the consolidated version read, e.g. 02016R0679-20160504. Other sources: the web address
    version: str = ""
    # EU: main, council, technical or amending; "cited" once the graph shows French law cites it
    role: str = ""
    # EU: codes of the official subject classification. Treaties: other days they are cited by
    subjects: str = ""


class Section(BaseModel):
    id: str
    title: str


class RawLink(BaseModel):
    """An official citation. `target_id` may be an outdated version: it is resolved later."""

    article_id: str
    direction: str  # LEGI "sens": source = this article cites, cible = this article is cited
    target_id: str
    target_text_id: str
    target_num: str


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
    text_id: str
    num: str
    path: list[Section]  # outermost first; the levels vary between codes
    etat: str  # EU: VIGUEUR, or ANNEXE and CONSIDERANTS for what is not an article
    date_debut: date
    date_fin: date
    nota: str
    alineas: list[Alinea]
    links: list[RawLink]
    title: str = ""  # EU articles have one; LEGI articles do not


class Edge(BaseModel):
    """A citation. CITED_BY is not stored: it is CITES read backwards."""

    src_article: str
    src_alinea: str | None  # None when only the official link, which has no alinéa, is known
    dst: str
    dst_kind: Literal["article", "section", "text", "external"]
    dst_alinea: str | None = None
    # OWN_SECTION: "du présent titre" says where the article itself sits. It cites nothing else,
    # so it is kept for traceability but is not part of the citation graph.
    type: Literal["CITES", "OWN_SECTION", "SEMANTIC"] = "CITES"
    sources: list[Literal["official", "regex", "embedding"]]
    confidence: float
    rule: str  # how the target was found
    evidence_text: str | None = None
    raw_target_id: str | None = None  # the official target before resolution


class External(BaseModel):
    """A target outside the corpus (EU law, repealed text…): a leaf of the graph."""

    id: str
    label: str


class Unresolved(BaseModel):
    src_alinea: str
    evidence_text: str
    reason: str
