"""Read court decisions of the DILA files: Cour de cassation, published (CASS) or not (INCA),
Conseil constitutionnel (CONSTIT), Conseil d'État and administrative courts (JADE).

Only passages where the court itself names the law are kept: the articles listed as applied, the
"Vu l'article…" line, the official summary, and the ruling of the Conseil constitutionnel. An
administrative court has no such line: it quotes the law ("Aux termes de l'article…"). The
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
    where: str  # "applied", "visa", "quoted", "summary", "ruling", "finding" or "guidance"
    text: str


class Summary(BaseModel):
    titles: str
    text: str


class Direct(BaseModel):
    """An article given by an official index: nothing has to be read in the text."""

    text: str  # ID of the text in the corpus
    num: str
    evidence: str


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
    direct: list[Direct] = []
    left: list[tuple[str, str]] = []  # (words, reason) already known not to be linkable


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


UNPUBLISHED = 10  # added to the rank: such decisions come after all the others


def parse_inca(xml: bytes) -> Decision:
    """A decision the Cour de cassation did not publish in its Bulletin."""
    d = parse_cass(xml)
    return d.model_copy(
        update={"formation": f"{d.formation}, inédit", "rank": d.rank + UNPUBLISHED}
    )


# --- administrative courts ----------------------------------------------------------------------

# From here on the court speaks; before come the requests and arguments of the parties.
REASONS = re.compile(r"\W*(?:\d+\s*[.°]\s*)?consid[ée]rant\b", re.I)
DECIDES = re.compile(r"\W*(?:D\s?[ÉE]\s?C\s?I\s?D\s?E|ORDONNE)\b|Article (?:1er|premier)\s*:")
QUOTES = re.compile(
    r"\b(?:aux\s+termes\s+(?:de\s+l['’]|des\s+|du\s+)|en\s+vertu\s+(?:de\s+l['’]|des\s+)(?=articles?\b)"
    r"|(?:l['’]|\s)article\s[^;:«\"]{1,120}?\s(?:dispose|prévoit)\b)",
    re.I,
)
CLAIMS = re.compile(
    r"\b(?:souti(?:ent|ennent)|fait valoir|font valoir|se préva|invoqu|moyen)", re.I
)
COSTS = re.compile(
    r"L\.?\s?761-1|L\.?\s?8-1\b|75(?:-I)?\s+de\s+la\s+loi\s+(?:n°\s*91-647|du\s+10\s+juillet)", re.I
)
SENTENCE = re.compile(r"(?<=[.;])\s+(?=[A-ZÀ-Ý]|qu['’])")
ADMIN_RANKS = {"A": 3, "B": 4}
SMALL = {"de", "du", "des", "la", "le", "et", "d'appel", "d'etat"}


def _admin_court(name: str) -> str:
    name = re.sub(r"^CAA\b", "Cour administrative d'appel", name.strip(), flags=re.I)
    if re.match(r"conseil d['’][ée]tat", name, re.I):
        return "Conseil d'État"
    if re.match(r"tribunal des conflits", name, re.I):
        return "Tribunal des conflits"
    m = re.match(
        r"(cour administrative d['’]appel|tribunal administratif)\s+(?:(de|d['’])\s?)?(.*)$",
        name,
        re.I,
    )
    if not m:
        return name
    city = "-".join(w.capitalize() for w in m[3].lower().split("-"))
    head = "Cour administrative d'appel" if m[1][0] in "cC" else "Tribunal administratif"
    return f"{head} de {city}" if city else head


AGAIN = re.compile(
    r"\b(?P<link>du|de|dudit|de\s+ladite|de\s+l['’]|ladite|ledit)?\s*(?:(?:même|ce|cette|cet)\s+)*"
    r"(?P<what>code|livre|loi|décret|ordonnance|convention|arrêté)\b(?!\s+(?:d[eu']|n°|\w*al\b|civil))"
)
_DATED = (
    r"\s+(?:organique\s+)?(?:n[°o]\s*[\d-]+|(?:[^;:«»()]{0,60}?\s)?du\s+\d+(?:er)?\s+\w+\s+\d{4})"
)
_NAMES = {
    "code": r"code\s+(?:d[eu]s?\b|d['’]|général|civil|pénal|électoral|rural|monétaire"
    r"|disciplinaire)",
    "livre": r"livre\s+des\s+procédures",
    "convention": r"convention\s+(?:européenne|internationale|relative|de\s|des\s|d['’]"
    r"|franco|du\s+\d)",
} | {w: rf"{w}{_DATED}" for w in ("loi", "décret", "ordonnance", "arrêté")}
LAST = {w: re.compile(rf"\b{p}", re.I) for w, p in _NAMES.items()}
STOP = re.compile(
    r"[;:«»()\"]|\barticles?\b|\bdans\s+(?:sa|leur)\b|,\s+(?:dans|qui|que|alors|en)\b"
)


def name_again(part: str, before: str) -> str:
    """ "l'article 53 dudit code" -> "l'article 53 du code du travail", the last one named."""
    m = AGAIN.search(part)
    if not m or not re.search(r"même|dit|\bc(?:e|et|ette)\b", m[0]):
        return part
    seen = before + " " + part[: m.start()]
    named = list(LAST[m["what"]].finditer(seen))
    if not named:
        return part
    tail = seen[named[-1].start() : named[-1].start() + 160]
    name = STOP.split(tail)[0].strip(" ,.")
    link = {"loi": "de la", "convention": "de la", "ordonnance": "de l'"}.get(m["what"], "du")
    head = re.sub(r"\s+(?:du|de(?:\s+la|\s+l['’])?)\s*$", "", part[: m.start()])
    return f"{head} {link} {name}{part[m.end() :]}".replace("l' ", "l'")


def quoted_law(line: str, before: str = "") -> list[str]:
    """The words by which the court introduces an article, without the text it quotes. `before`
    is what the court wrote until then: it tells which code "the same code" is."""
    out = []
    for sentence in SENTENCE.split(line):
        for m in QUOTES.finditer(sentence):
            if CLAIMS.search(sentence[: m.start()]):
                break  # "le requérant soutient qu'aux termes de…"
            rest = sentence[m.start() :].lstrip(" '’")
            if part := re.split(r"\s?[:«\"“]", rest[:350])[0]:
                if not COSTS.search(part):
                    seen = before + " " + line[: line.find(sentence) + m.start()]
                    out.append(name_again(part, seen))
    return out


def parse_jade(xml: bytes) -> Decision:
    root = etree.fromstring(xml, PARSER)
    get = lambda tag: clean(root.findtext(f".//{tag}"))  # noqa: E731
    summaries = []
    titles = {e.get("ID", "")[:-1]: _text(e) for e in root.iterfind(".//SOMMAIRE/SCT")}
    texts = {e.get("ID", "")[:-1]: _text(e) for e in root.iterfind(".//SOMMAIRE/ANA")}
    code = re.compile(r"^(?:\d\d(?:-\d+)*(?:\s?,\s?(?:RJ|RP)\d+)*[,\s]*)+")  # "54-07-03,RJ1 "
    abstracts = list(texts.values())
    for i, t in enumerate(titles.values()):
        body = abstracts[i] if i < len(abstracts) else ""
        summaries.append(Summary(titles=code.sub("", t), text=code.sub("", body)))
    passages = [
        Passage(where="applied", text=clean("".join(e.itertext())))
        for e in root.iterfind("LIENS/LIEN")
        if e.get("typelien") == "CITATION" and "".join(e.itertext()).strip()
    ]
    passages = [p for p in passages if not COSTS.search(p.text)]
    reasons, before = False, ""
    for line in iter_lines(root.find(".//BLOC_TEXTUEL/CONTENU")):
        reasons = reasons or bool(REASONS.match(line))
        if reasons and DECIDES.match(line):
            break
        if reasons:
            passages += [Passage(where="quoted", text=q) for q in quoted_law(line, before)]
            before += " " + line
    passages += [Passage(where="summary", text=s.text) for s in summaries if s.text]
    court, did = _admin_court(get("JURIDICTION")), get("ID")
    rank = ADMIN_RANKS.get(get("PUBLI_RECUEIL"), 3 + UNPUBLISHED)
    formation = clean(get("FORMATION")).capitalize()
    if re.search(r"assembl|^section$", formation, re.I) and rank < UNPUBLISHED:
        rank = 1
    rank += 0 if court in ("Conseil d'État", "Tribunal des conflits") else 1
    level = {"A": "publié au recueil Lebon", "B": "mentionné aux tables"}.get(get("PUBLI_RECUEIL"))
    return Decision(
        id=did, court=court, formation=", ".join(filter(None, (formation, level or "inédit"))),
        rank=rank, date=get("DATE_DEC"), number=get("NUMERO"), ecli=get("ECLI"),
        solution=get("SOLUTION"), subject=summaries[0].titles if summaries else "",
        url=f"https://www.legifrance.gouv.fr/ceta/id/{did}", summaries=summaries, passages=passages,
    )  # fmt: skip


FILES = {
    "cass": ("JURITEXT", parse_cass), "constit": ("CONSTEXT", parse_constit),
    "inca": ("JURITEXT", parse_inca), "jade": ("CETATEXT", parse_jade),
}  # fmt: skip
REQUIRED = {"cass", "constit"}


def iter_files(raw: Path) -> Iterator[tuple[str, str, bytes]]:
    """Yield (kind, name, xml) from the latest full file of each court."""
    published: set[str] = set()  # a few decisions are in both files of the Cour de cassation
    for kind, (prefix, _) in FILES.items():
        files = sorted(raw.glob(f"Freemium_{kind}_global_*.tar.gz"))
        if not files:
            if kind not in REQUIRED:
                continue
            raise FileNotFoundError(f"No Freemium_{kind}_global_*.tar.gz under {raw}")
        seen: set[str] = set()
        for name, xml in iter_members(files[-1], prefix):
            if name not in seen and name not in published:  # a few decisions are filed twice
                seen.add(name)
                yield kind, name, xml
        if kind == "cass":
            published = seen
