"""Parse LEGI article files, keeping the versions in force on a reference date."""

from datetime import date
from pathlib import Path

from lxml import etree

from legal_graph.models import Article, RawLink, Section
from legal_graph.parse.alineas import iter_lines, split_alineas

PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


def in_force(start: date, end: date, ref: date) -> bool:
    """LEGI end dates are exclusive: the next version starts on that same day.

    ETAT is not used: it describes the day the dump was made, and an article marked ABROGE_DIFF
    is still in force until its end date.
    """
    return start <= ref < end


def parse_path(root: etree._Element, ref: date) -> list[Section]:
    """Read the nested section titles, choosing at each level the title valid on `ref`."""
    path = []
    tm = root.find("CONTEXTE/TEXTE/TM")
    while tm is not None:
        titles = tm.findall("TITRE_TM")
        valid = [
            t
            for t in titles
            if in_force(date.fromisoformat(t.get("debut")), date.fromisoformat(t.get("fin")), ref)
        ]
        if chosen := (valid or titles)[-1:]:
            title = " ".join("".join(chosen[0].itertext()).split())
            path.append(Section(id=chosen[0].get("id"), title=title))
        tm = tm.find("TM")
    return path


def parse_article(file: Path, code_id: str, code_name: str, ref: date) -> Article | None:
    """Return the article, or None if this version is not in force on `ref`."""
    root = etree.parse(str(file), PARSER).getroot()
    meta = root.find("META/META_SPEC/META_ARTICLE")
    start = date.fromisoformat(meta.findtext("DATE_DEBUT"))
    end = date.fromisoformat(meta.findtext("DATE_FIN"))
    if not in_force(start, end, ref):
        return None

    titles = [" ".join((t.text or "").split()) for t in root.iterfind("CONTEXTE/TEXTE/TITRE_TXT")]
    if code_name not in titles:
        raise ValueError(f"{file.name}: expected {code_name!r}, the file says {titles}")

    aid = root.findtext("META/META_COMMUN/ID")
    content = root.find("BLOC_TEXTUEL/CONTENU")
    alineas = split_alineas(aid, content) if content is not None else []
    nota = root.find("NOTA/CONTENU")
    return Article(
        id_legi=aid,
        code_id=code_id,
        num=(meta.findtext("NUM") or "").strip(),
        path=parse_path(root, ref),
        etat=meta.findtext("ETAT") or "",
        date_debut=start,
        date_fin=end,
        text="\n".join(a.text for a in alineas),
        nota="\n".join(iter_lines(nota)) if nota is not None else "",
        alineas=alineas,
        links=[
            RawLink(
                article_id=aid,
                type=link.get("typelien", ""),
                direction=link.get("sens", ""),
                target_id=link.get("id", ""),
                target_text_id=link.get("cidtexte", ""),
                target_nature=link.get("naturetexte", ""),
                target_num=link.get("num", ""),
                label=" ".join("".join(link.itertext()).split()),
            )
            for link in root.iterfind("LIENS/LIEN")
        ],
    )


def parse_code(code_dir: Path, code_id: str, code_name: str, ref: date) -> list[Article]:
    files = sorted(code_dir.rglob("LEGIARTI*.xml"))
    parsed = (parse_article(f, code_id, code_name, ref) for f in files)
    return [a for a in parsed if a is not None]
