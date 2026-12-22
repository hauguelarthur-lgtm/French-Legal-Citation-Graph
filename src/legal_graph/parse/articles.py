"""Parse LEGI article files, keeping the versions in force on a reference date."""

import re
from datetime import date

from lxml import etree

from legal_graph.models import Article, RawLink, Section, Text
from legal_graph.parse.alineas import iter_lines, split_alineas

PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
DATES = re.compile(rb"<DATE_DEBUT>([^<]*)</DATE_DEBUT>\s*<DATE_FIN>([^<]*)</DATE_FIN>")
TEXTE = re.compile(rb"<TEXTE [^>]*>")


def in_force(start: str, end: str, ref: str) -> bool:
    """Compare ISO dates. End dates are exclusive: the next version starts on that same day.

    ETAT is not used: it describes the day the dump was made, and an article marked ABROGE_DIFF
    is still in force until its end date. Articles that only amended another text have
    start = end = 2999-01-01, and so are never in force: they have no content of their own.
    """
    return start <= ref < end


def clean(s: str | None) -> str:
    return " ".join((s or "").split())


def peek(xml: bytes, ref: str) -> tuple[bool, str]:
    """Return (in force, text ID) without parsing the XML: most versions are out of date."""
    m = DATES.search(xml)
    t = TEXTE.search(xml)
    cid = re.search(rb'\bcid="([^"]*)"', t[0]) if t else None
    current = bool(m) and in_force(m[1].decode(), m[2].decode(), ref)
    return current, cid[1].decode() if cid else ""


def _valid(elements: list, ref: str):
    """The title in use on `ref`, or the last one."""
    valid = [t for t in elements if in_force(t.get("debut", ""), t.get("fin", ""), ref)]
    return (valid or elements or [None])[-1]


def parse_text(root: etree._Element, ref: str) -> Text:
    t = root.find("CONTEXTE/TEXTE")
    title = _valid(t.findall("TITRE_TXT"), ref)
    full = clean("".join(title.itertext())) if title is not None else ""
    return Text(
        id=t.get("cid", ""),
        nature=t.get("nature", ""),
        num=t.get("num", ""),
        date=t.get("date_signature", ""),
        nor=t.get("nor", ""),
        short=clean(title.get("c_titre_court")) if title is not None else "",
        title=full,
    )


def parse_path(root: etree._Element, ref: str) -> list[Section]:
    """Read the nested section titles, choosing at each level the title valid on `ref`."""
    path = []
    tm = root.find("CONTEXTE/TEXTE/TM")
    while tm is not None:
        if (chosen := _valid(tm.findall("TITRE_TM"), ref)) is not None:
            title = clean("".join(chosen.itertext()))
            path.append(Section(id=chosen.get("id"), title=title))
        tm = tm.find("TM")
    return path


def parse_article(xml: bytes, ref: str) -> tuple[Text, Article]:
    root = etree.fromstring(xml, PARSER)
    meta = root.find("META/META_SPEC/META_ARTICLE")
    aid = root.findtext("META/META_COMMUN/ID")
    text = parse_text(root, ref)
    content = root.find("BLOC_TEXTUEL/CONTENU")
    nota = root.find("NOTA/CONTENU")
    return text, Article(
        id_legi=aid,
        text_id=text.id,
        num=clean(meta.findtext("NUM")),
        path=parse_path(root, ref),
        etat=meta.findtext("ETAT") or "",
        date_debut=date.fromisoformat(meta.findtext("DATE_DEBUT")),
        date_fin=date.fromisoformat(meta.findtext("DATE_FIN")),
        nota="\n".join(iter_lines(nota)) if nota is not None else "",
        alineas=split_alineas(aid, content) if content is not None else [],
        links=[
            RawLink(
                article_id=aid,
                direction=link.get("sens", ""),
                target_id=link.get("id", ""),
                target_text_id=link.get("cidtexte", ""),
                target_num=clean(link.get("num")),
            )
            for link in root.iterfind("LIENS/LIEN")
            if link.get("typelien") == "CITATION"
        ],
    )
