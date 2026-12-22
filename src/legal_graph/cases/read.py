"""Read court decisions: Cour de cassation (CASS) and Conseil constitutionnel (CONSTIT).

Only passages where the court itself names the law are kept: the articles listed as applied, the
"Vu l'article…" line, the official summary, and the ruling of the Conseil constitutionnel. The
parties' arguments cite many articles too, but showing them would credit the court with them.

Judges' and lawyers' names are not read: French law forbids using them to profile judges.
"""

import re
from collections.abc import Iterator
from pathlib import Path

from lxml import etree
from pydantic import BaseModel

from legal_graph.ingest.legi import iter_members
from legal_graph.parse.alineas import iter_lines
from legal_graph.parse.articles import PARSER, clean

FORMATIONS = {
    "ASSEMBLEE_PLENIERE": ("Assemblée plénière", 1), "CHAMBRE_MIXTE": ("Chambre mixte", 2),
    "CHAMBRES_REUNIES": ("Chambres réunies", 2), "CHAMBRE_CIVILE_1": ("1re chambre civile", 3),
    "CHAMBRE_CIVILE_2": ("2e chambre civile", 3), "CHAMBRE_CIVILE_3": ("3e chambre civile", 3),
    "CHAMBRE_COMMERCIALE": ("Chambre commerciale", 3), "CHAMBRE_SOCIALE": ("Chambre sociale", 3),
    "CHAMBRE_CRIMINELLE": ("Chambre criminelle", 3),
}  # fmt: skip
VISA = re.compile(r"\W*(?:\d+\s?[.°]\s*)?Vu\s+(?:ensemble\s+)?(?:l['’]\s?|les\s+)articles?\b", re.I)
RULING = re.compile(r"(?:Article|Art\.)\s*(?:premier|1er|\d+)\s*[.:-]", re.I)
# After the reasons come the costs ("Vu l'article 700…"), then the parties' arguments.
THE_END = re.compile(r"\W*(?:PAR CES MOTIFS|MOYENS?\s+ANNEXES?)\b", re.I)
LISTED = re.compile(r"cour d'appel de|^tribunal ", re.I)  # LIENS also names the decision reviewed


class Passage(BaseModel):
    where: str  # "applied", "visa", "summary" or "ruling"
    text: str


class Summary(BaseModel):
    titles: str
    text: str


class Decision(BaseModel):
    id: str
    court: str
    formation: str
    rank: int  # 0 = highest authority
    date: str
    number: str
    ecli: str
    solution: str
    subject: str
    url: str
    summaries: list[Summary]
    passages: list[Passage]


def _text(el: etree._Element | None) -> str:
    return clean("".join(el.itertext())) if el is not None else ""


def parse_cass(xml: bytes) -> Decision:
    root = etree.fromstring(xml, PARSER)
    get = lambda tag: clean(root.findtext(f".//{tag}"))  # noqa: E731
    code = get("FORMATION")
    formation, rank = FORMATIONS.get(code, (code.replace("_", " ").capitalize(), 3))
    titles: dict[str, list[str]] = {}
    texts: dict[str, list[str]] = {}
    for el in root.iterfind(".//SOMMAIRE/*"):
        into = titles if el.tag == "SCT" else texts if el.tag == "ANA" else None
        if into is not None and (t := _text(el)):
            into.setdefault(el.get("ID", ""), []).append(t)
    summaries = [
        Summary(titles=" / ".join(titles.get(i, [])[:1]), text=" ".join(texts.get(i, [])))
        for i in dict.fromkeys([*titles, *texts])
    ]
    # A long list is cut into several LIEN elements, sometimes in the middle of a word.
    applied: list[str] = []
    for el in root.iterfind("LIENS/LIEN"):
        t = "".join(el.itertext())
        if el.get("typelien") != "CITATION" or not t.strip() or LISTED.search(t):
            continue
        if applied and len(applied[-1]) >= 250 and re.match(r"[a-zà-ÿ ]", t):
            applied[-1] += t
        else:
            applied.append(t)
    passages = [Passage(where="applied", text=clean(t)) for t in applied]
    for line in iter_lines(root.find(".//BLOC_TEXTUEL/CONTENU")):
        if THE_END.match(line):
            break
        if VISA.match(line):
            passages.append(Passage(where="visa", text=line))
    passages += [Passage(where="summary", text=s.text) for s in summaries if s.text]
    did = get("ID")
    number = ", ".join(clean(e.text) for e in root.iterfind(".//NUMERO_AFFAIRE") if e.text)
    return Decision(
        id=did, court="Cour de cassation", formation=formation, rank=rank, date=get("DATE_DEC"),
        number=re.sub(r"\b(\d\d-\d\d)(\d{3})\b", r"\1.\2", number), ecli=get("ECLI"),
        solution=get("SOLUTION"), subject=summaries[0].titles if summaries else "",
        url=f"https://www.legifrance.gouv.fr/juri/id/{did}", summaries=summaries, passages=passages,
    )  # fmt: skip


def parse_constit(xml: bytes) -> Decision | None:
    """Rulings on the law only: not elections, appointments or internal organisation."""
    root = etree.fromstring(xml, PARSER)
    get = lambda tag: clean(root.findtext(f".//{tag}"))  # noqa: E731
    nature = get("NATURE_QUALIFIEE")
    if not re.match(r"QPC|DC|L$|LOM|LP", nature):
        return None
    ruling: list[str] = []
    for line in iter_lines(root.find(".//BLOC_TEXTUEL/CONTENU")):
        if m := RULING.match(line):
            ruling.append(line[m.end() :].strip(" -–—.:"))
        elif ruling and not ruling[-1]:  # "Article premier :" alone on its line
            ruling[-1] = line
    ruling = [r for r in ruling if re.search(r"\barticle", r, re.I)
              and re.search(r"constitution|caractère|réserve|législati|réglementaire", r, re.I)
              and not re.search(r"prend(?:ra)? effet|sera (?:publiée|notifiée)", r)]  # fmt: skip
    title = get("TITRE")
    subject = m[1] if (m := re.search(r"\[(.+)\]", title)) else title  # leaves out the parties
    did = get("ID")
    return Decision(
        id=did, court="Conseil constitutionnel", formation=nature[:2] if nature[:2] == "DC"
        else nature, rank=0, date=get("DATE_DEC"), number=get("NUMERO"), ecli=get("ECLI"),
        solution=get("SOLUTION"), subject=subject, summaries=[],
        url=f"https://www.legifrance.gouv.fr/cons/id/{did}",
        passages=[Passage(where="ruling", text=r) for r in ruling],
    )  # fmt: skip


FILES = {"cass": ("JURITEXT", parse_cass), "constit": ("CONSTEXT", parse_constit)}


def iter_files(raw: Path) -> Iterator[tuple[str, str, bytes]]:
    """Yield (kind, name, xml) from the latest full file of each court."""
    for kind, (prefix, _) in FILES.items():
        files = sorted(raw.glob(f"Freemium_{kind}_global_*.tar.gz"))
        if not files:
            raise FileNotFoundError(f"No Freemium_{kind}_global_*.tar.gz under {raw}")
        seen: set[str] = set()
        for name, xml in iter_members(files[-1], prefix):
            if name not in seen:  # a few decisions are filed twice
                seen.add(name)
                yield kind, name, xml
