"""Find legal references in French text.

This module only reads the wording ("articles 9 à 11 du même code"). Deciding which article that
is, on the reference date, is the job of `resolve.py`.
"""

import re
import unicodedata
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from typing import Literal

NBSP = str.maketrans({"\u00a0": " ", "\u202f": " ", "’": "'", "‑": "-"})  # same length

ORDINALS = {
    "premier": 1, "première": 1, "second": 2, "seconde": 2, "deuxième": 2, "troisième": 3,
    "quatrième": 4, "cinquième": 5, "sixième": 6, "septième": 7, "huitième": 8, "neuvième": 9,
    "dixième": 10, "onzième": 11, "douzième": 12, "treizième": 13, "quatorzième": 14,
    "quinzième": 15, "avant-dernier": -2, "dernier": -1,
}  # fmt: skip
COUNTS = {"deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6}
MONTHS = {
    "janvier": 1, "février": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7,
    "août": 8, "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12,
}  # fmt: skip
LEVELS = [
    "partie", "livre", "titre", "sous-titre", "chapitre", "section", "sous-section", "paragraphe",
]  # fmt: skip


@dataclass(frozen=True)
class Text:
    """The code, law or regulation a reference points into."""

    kind: Literal["own", "code", "law", "unknown"]
    id: str = ""
    label: str = ""
    # "du même code", "de ladite loi": named earlier "here" (same article) or in an "earlier" one
    anaphora: Literal["here", "earlier"] | None = None
    rival: str = (
        ""  # ID of the national code of the same name, when a local code cites "le code civil"
    )
    tail: str = ""  # what follows a date: "relatif à…", to tell apart texts of the same day


@dataclass(frozen=True)
class Selector:
    """A part of an article: ("ord", 2) = 2nd alinéa, ("first", 3) = first three, ("mark", "2°")."""

    kind: Literal["ord", "first", "last", "mark"]
    value: int | str
    within: str | None = None  # marker of the enclosing item: "a) du 2°"


@dataclass(frozen=True)
class Ref:
    kind: Literal["article", "neighbour", "section", "text"]
    start: int
    end: int
    evidence: str
    text: Text | None = None  # None: nothing said, so the source's own code by default
    inherited: Text | None = None  # named only by a later reference in the same enumeration
    num: str | None = None
    num_end: str | None = None  # "9 à 11"
    onward: bool = False  # "et suivants"
    annex: bool = False
    selectors: tuple[Selector, ...] = ()
    offset: int = 0  # neighbour: -1 = "précédent", +1 = "suivant", 0 = unspecified number
    # section: outermost last, e.g. [("section", 2), ("chapitre", 8)]
    chain: tuple[tuple[str, str], ...] = ()
    anchor: str | None = None  # "du présent titre"


def _alt(words) -> str:
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


LATIN = (
    r"(?:bis|ter|quater|quinquies|sexies|septies|octies|nonies"
    r"|(?:un|duo|ter|quater|quin|sex|sept|octo|novo)?"
    r"(?:decies|vicies|tricies|quadragies|quinquagies|sexagies|septuagies))\b"
)
BIS = rf"(?:\s{LATIN})?"
# "L. 221-7", "LO 274", "R.* 421-1", "1er", "30-IV", "150-0 B ter", "44 sexies-0 A", "1635 bis Q"
CAPITALS = r"(?:\s(?-i:(?!(?:ET|OU|DU|DE|LA|LE|LES|AU|AUX|DES|EST|EN)\b)[A-Z]{1,4})\b(?!'))?"
# Overseas: LP. "loi du pays"; DEL. "délibération"; PS., PN., AN. rules of a province
SERIES = r"L\.?\s?O|L[Pp]|DEL|P[NS]|AN|[LRDA]"
# "article R. 171/4" of the traffic code of New Caledonia. Elsewhere, "3/4" is no article number.
SLASH = "∕"
WITH_SLASH = re.compile(r"(\b(?:articles?|et|ou|,|à)\s(?:R\.\s?)?\d{1,3})/(?=\d{1,2}\b)")
ART = (
    rf"(?:(?-i:{SERIES})\.?\s?\*{{0,2}}\s?(?=\d))?\d+(?:er\b)?(?:{SLASH}\d+)?(?:-\d+)*(?:-(?-i:[IVX]+)\b)?"
    rf"(?:\.\d+\b){{0,3}}{BIS}(?:-\d+)?{CAPITALS}{BIS}(?:-\d+)*"
    r"(?![\d°/])(?!\s?°|\s\d{3}\b|\s?%|\s(?:euros?|francs?|jours?|mois|ans?|années|heures?)\b)"
)
ORD = rf"(?:(?:{_alt(ORDINALS)})s?\b|\d+(?:er|e|ème)\b)"
AND = r"\s*(?:,|\bet\b|\bou\b)\s*(?:(?:au|du|le|aux|des|les)\s+)?"
SEL = (
    rf"(?:{ORD}(?:(?:{AND}|\s+à\s+){ORD})*\s+alinéas?"
    rf"|(?:{_alt(COUNTS)})\s+(?:premiers|derniers)\s+alinéas"
    rf"|alinéas?\s+{ORD}"
    rf"|alinéas?\s+\d+(?:(?:{AND}|\s+à\s+)\d+)*(?![\d°])"
    rf"|\d+°{BIS}|(?<![\w-])(?-i:[IVX]+){BIS}(?![\w-])|(?<!\w)[a-z]\)?(?=\s+du\s+\d+°)|(?<!\w)[a-z]\))"
)
BEFORE = re.compile(
    rf"({SEL}(?:(?:{AND}|\s+du\s+|\s+à\s+){SEL})*)\s+(?:de\s+l'|des\s+|du\s+même\s+|dudit\s+|de\s+cet\s+)$",
    re.I,
)
AFTER = re.compile(
    rf"\s*\(((?:alinéas?|al\.)\s[^)]*|{ORD}[^)]*alinéas?|\d+°[^)]*)\)"
    rf"|,?\s+({ORD}\s+alinéa|alinéa\s+(?:{ORD}|\d+))\b(?!\s+de\s+l')",
    re.I,
)
# EU style: "l'article 6, paragraphe 1, points a) et b), du règlement (UE) 2016/679"
_PARA = r"\d+(?:\s?(?:bis|ter|quater|quinquies)|\s?[a-z]\b(?!\)))?"
_POINT = (
    rf"(?:[a-z]{{1,4}}(?:\s{LATIN})?\)(?:\s?(?:[ivx]+|[a-z])\))?|\d+\)?(?![\w/])(?:\s[a-z]\))?)"
)
_LIST = r"(?:\s*,\s*|\s+et\s+|\s+ou\s+|\s+à\s+)"
_PART = (
    rf"(?:paragraphes?\s+(?:{_PARA})(?:{_LIST}(?:{_PARA}))*(?![\w/])"
    rf"|points?\s+{_POINT}(?:{_LIST}{_POINT})*"
    rf"|(?:{ORD}|dernière)(?:{_LIST}{ORD})*\s+(?:alinéas?|phrases?|tirets?)"
    r"|(?:partie|phrase)\s+introductive)"
)
DETAIL = re.compile(rf"(?:\s*,\s*|\s+)(?:aux?\s+)?{_PART}(?:{_LIST}(?:aux?\s+)?{_PART})*", re.I)


def detail_selectors(s: str) -> tuple[Selector, ...]:
    """The paragraph, or the point inside it. Only when a single one is named."""
    paras = re.findall(r"paragraphes?\s+(\d+(?:\s?(?:bis|ter|[a-z]))?)(?![\w)])", s, re.I)
    points = re.findall(r"points?\s+([a-z]{1,4}\))", s, re.I)
    if len(paras) != 1 or re.search(r"paragraphes\s", s, re.I):
        return ()
    if len(points) == 1 and not re.search(r"points\s", s, re.I):
        return (Selector("mark", points[0], within=f"{paras[0]}."),)
    return (Selector("mark", f"{paras[0]}."),)


# "1506 : (…) 455 (alinéa 1)": a bare number is an article if an alinéa follows in brackets.
BARE = r"(?<![\d-])(?<!article )(?<!articles )\d+(?:-\d+)*(?=\s\((?:alinéa|\d+(?:er|e)\s+alinéa))"
QUALIFIED = r"(?:\s+(?:précités?|susvisés?|susmentionnés?|ci-dessus|ci-après))?"
SEP = re.compile(
    r"(?:\s*,\s*(?:et\s+|ou\s+)?|\s+(?:et|ou|ainsi\s+que|ainsi\s+qu')\s+)(?:(?:à|aux|des|de)\s+)?",
    re.I,
)

NUMERAL = r"(?:(?-i:[IVX]+)(?:er)?|\d+(?:er)?|premier|première|unique|préliminaire)" + BIS
LEVEL = _alt(LEVELS)
COMPONENT = rf"(?:{LEVEL})s?\s+{NUMERAL}(?:(?:\s*,\s*|\s+et\s+|\s+ou\s+|\s+à\s+){NUMERAL})*\b"

# "le décret susvisé du 26 mai 1955"
SEEN = r"(?:susvisée?|précitée?|susmentionnée?|modifiée?)"
# "de la loi de finances pour 1986", "du règlement intérieur": a text with a name of its own, so
# not the last one mentioned.
NAMED = re.compile(
    r"\s+(?:du\s+\d|des\s+\d|n[°o]\s*\d|d[eu]s?\s+(?:finances|financement|programm|\w+\s+\d{4})|d'"
    r"|relati(?:f|ve)\s|portant\s|sur\s|organique\s+du|locale|int[ée]rieur|général|sanitaire"
    r"|financier|délégué|européen|national|type|collective|départemental|municipal|technique)",
    re.I,
)
ELSEWHERE = re.compile(
    r"\s+(?:mentionn|vis|défini|prév|cit)[ée]?u?e?s?\s+(?:au|à|aux|par|dans)\b[^,;.:]{0,60}?\bl'article\b",
    re.I,
)
LAW = re.compile(
    r"(?P<nature>loi|ordonnance|décret-loi|décret|arrêté|règlement|directive|convention|traité|décision)\b(?!-cadre)"
    r"(?:\s+(?:déléguée?|d'exécution))?"
    rf"(?:\s+{SEEN}(?=\s+n[°o]))?"
    r"(?:\s+(?:organique|constitutionnelle))?(?:\s+(?:\((?P<org>UE|C\.?\s?E\.?(?:\s?E\.?)?|Euratom)[^)]*\)|(?:UE|CE|CEE)\b))?"
    r"(?:\s+n[°o]\s*(?P<num>\d+(?:[-/]\d+)*)|\s+(?P<num2>\d{2,4}/\d+|\d{2,4}-\d+\b))?"
    # Its own date first, never that of another act: "la loi du 3 mai et l'arrêté du 4 juin".
    r"(?:(?P<name>\s+(?:(?!\b(?:loi|ordonnance|décret|arrêté|articles?|code|convention"
    r"|circulaire)\b)"
    r"[^,;:.]){0,60}?)??\s+du\s+(?P<day>\d{1,2})(?:er)?\s+(?P<month>" + _alt(MONTHS) + r")"
    r"\s+(?P<year>\d{4}))?",
    re.I,
)
_CEDH = (
    r"convention(?:\s+européenne)?\s+(?:de\s+sauvegarde\s+)?(?:européenne\s+)?des\s+droits\s+de\s+l'homme"
    r"(?:\s+et\s+des\s+libertés\s+fondamentales)?(?:\s+(?:du\s+4\s+novembre\s+1950|\(CEDH\)))?"
)
CEDH = re.compile(_CEDH, re.I)
CEDH_PROTOCOL = re.compile(
    rf"(?:(?:premier|1er)\s+)?protocole(?P<which>(?:\s+additionnel|\s+n[°o]\s*\d+|\s+\d+)*)"
    rf"(?:\s+du\s+\d+\s+\w+\s+\d{{4}})?\s+(?:annexé\s+)?(?:à|de)\s+la\s+{_CEDH}",
    re.I,
)
# Treaties, collective agreements and circulars are known by their date and their subject:
# "la convention relative au statut des réfugiés, signée à Genève le 28 juillet 1951".
_NAME = (
    r"(?:(?!\b(?:loi|décret|ordonnance|arrêté|articles?|code|convention|accord|protocole|règlement"
    r"|directive|décision|avenant|avant|après|depuis|compter|jusqu|vigueur|que|qui|dont|ser(?:a|ont)|au\s+plus\s+tard|publiée?|et\s+stocké)\b)"
    r"[^;:.()]){0,200}?"
)
NAMED_ACT = re.compile(
    r"(?P<nature>convention|accord|protocole|traité(?!\s+(?:et|ou|par|dans|conform))|arrangement"
    r"|circulaire)\b"
    rf"(?P<name>{_NAME})\s+(?:du|le|en\s+date\s+du)\s+(?P<day>\d{{1,2}})(?:er)?\s+(?P<month>{_alt(MONTHS)})"
    r"\s+(?P<year>\d{4})\b",
    re.I,
)
SUBJECT = re.compile(
    r"\s*,?\s*(?:modifiée?\s+)?(?:relati|concernant|sur\b|pour\b|entre\b|en\s+(?:vue|matière)|tendant|portant|visant"
    r"|fixant|instituant|contre\b|d(?:e|u|es)\s+(?:l'|la\s+)?\w)",
    re.I,
)
LABOUR = re.compile(r"\bO\.?I\.?T\b|\bB\.?I\.?T\b|internationale?\s+du\s+travail", re.I)
# "n° 1998 / 2006", "n° 92- 376 du 1er avril"
SPACED = re.compile(
    r"(?<=[°o]\s)(\d{2,4})(?:\s+(/)\s*(\d{2,4})\b|(?:\s+(-)\s*|(-)\s+)(\d{2,4})(?=\s+du\s))"
)
UNKNOWN_NAME = re.compile(r"\s*(?:du|de\s+la|de\s+l')\s*[A-Z]{3,}\b")  # "article 17 de la CML"
# "l'article 1er, A, 2° de la convention": section A of article 1. Blanks keep the positions.
TREATY_PART = re.compile(
    r"(\barticle\s+(?:1er|premier|\d+(?!\d)))(?:[\s,]+(?:[A-F]\b|§?\s*\d{1,2}\s?[°)]?(?=[\s,])|\(?[a-z]\)))+"
    r"\s*,?(?=\s*(?:de\s+la\s+(?:même\s+)?[Cc]onvention|de\s+l'[Aa]ccord|du\s+(?:[Pp]rotocole|[Tt]raité))\b)"
)
EU_NATURES = {"REGLEMENT", "DIRECTIVE", "DECISION", "TRAITE", "CHARTE", "CONVENTION"}
# "paragraphe 6, alinéa a, de l'annexe D": the letter hides what follows
LETTER_PART = re.compile(r"(?<=\d),?\s+alinéas?\s+[a-z]\)?(?=\s*,?\s+(?:de\s+la\b|de\s+l'|du\b))")
CONSTITUTION = Text("law", "CONSTITUTION", "Constitution du 4 octobre 1958")
# The noun is no text: "Constitution du dossier", "2. Constitution de provisions".
IS_TEXT = re.compile(r"\b(?:la|cette|notre)\s+$", re.I)
IS_NOUN = re.compile(
    r"\s+(?:d'|des?\b|du\b)(?!\s*(?:4\s+octobre|1958|la\s+(?:V|République|France)))"
)
YEAR_1958 = re.compile(
    r"\s+(?:du\s+4\s+octobre\s+1958|de\s+1958|française)|\s*,?\s+(?:notamment|art)"
)
OLDER = re.compile(r"\s+(?:du\s+(\d+)(?:er)?\s+(\w+)\s+|de\s+)(1[78]\d\d|194\d)\b")
ANNEX_OF = re.compile(
    r"(?:l')?annexe\s+(?P<n>[IVX]+)\s+(?:au|du)\s+(?P<same>même\s+code|présent\s+code|dit\s+code)?"
)
ACRONYMS = {
    "CGI": "Code général des impôts",
    "LPF": "Livre des procédures fiscales",
    "CSP": "Code de la santé publique",
    "CSS": "Code de la sécurité sociale",
    "CGCT": "Code général des collectivités territoriales",
    "CCH": "Code de la construction et de l'habitation",
    "CASF": "Code de l'action sociale et des familles",
    "CESEDA": "Code de l'entrée et du séjour des étrangers et du droit d'asile",
    "CRPM": "Code rural et de la pêche maritime",
    "CMF": "Code monétaire et financier",
    "CPP": "Code de procédure pénale",
    "CPC": "Code de procédure civile",
}
ACRONYM = re.compile(rf"\s+(?:du\s+)?({'|'.join(ACRONYMS)})\b")
# "l'article 12 du protocole" must not be read as article 12 of the text that says so.
FOREIGN = re.compile(
    r"(?:traité|protocole|accord|statuts?|convention|charte|pacte|avenant|cahier|arrangement"
    r"|instruction|circulaire|délibération|règlements|modèle|concordat|norme|annexe|document"
    r"|décision|contrat)\b(?!\s+d'accompagnement)",
    re.I,
)
TREATIES = [
    ("fonctionnement de l'union", "TRAITE:TFUE", "Traité sur le fonctionnement de l'UE"),
    ("traité fue", "TRAITE:TFUE", "Traité sur le fonctionnement de l'UE"),
    ("traité ue", "TRAITE:TUE", "Traité sur l'Union européenne"),
    ("sur l'union européenne", "TRAITE:TUE", "Traité sur l'Union européenne"),
    ("instituant la communauté", "TRAITE:TCE", "Traité instituant la Communauté européenne"),
]
# How the codes of New Caledonia and French Polynesia tell the local code from the national one
PLACE = (
    r"(?:nouvelle[- ]caledonie|polynesie francaise|provinces?\s+(?:sud|nord|des\s+iles\s+loyaute))"
)
LOCALLY = re.compile(
    r"\s*,?\s*(?:(?:tel\s+(?:que\s+rendu\s+|qu')|(?:dans\s+)?(?:sa|leur)\s+(?:version|redaction)\s+)?"
    rf"applicable\s+(?:localement|(?:en|a|dans)\s+(?:la\s+)?{PLACE})|(?:de\s+la|de|en)\s+{PLACE})\b"
)
NATIONAL = re.compile(r"\s+(?:national|metropolitain|de\s+l'etat|de\s+la\s+metropole)\b")
# "code de l'environnement de la province Sud": another code than the national one
OF_A_PLACE = re.compile(rf"\s+(?:de\s+la|de)\s+{PLACE}\b")
LOCAL_LAW = re.compile(
    r"loi\s+du\s+pays(?:\s+(?:modifiée|susvisée|précitée))?(?:\s+n[°o]\s*(?P<num>\d+(?:[-/]\s?\d+)*))?"
    r"(?:\s+du\s+(?P<day>\d{1,2})(?:er)?\s+(?P<month>" + _alt(MONTHS) + r")\s+(?P<year>\d{4}))?",
    re.I,
)
# Most lines contain no reference at all: this quick test avoids the full search.
TRIGGER = re.compile(
    r"article|livre|titre|section|chapitre|paragraphe|partie|code|loi|ordonnance|décret|arrêté"
    r"|règlement|directive|convention|traité|constitution|accord|protocole|circulaire|arrangement|\((?:alin|\d+e)|^\d+°|^[a-z]\)|^-",
    re.I,
)
SAME = r"(?:ce\s+même|cette\s+même|même|ledit|dudit|ladite|dite|ce|cet|cette)"

HEAD = re.compile(
    rf"(?P<neighbour>\b(?:(?P<count>{_alt(COUNTS)})\s+)?articles?\s+(?:qui\s+)?"
    r"(?P<way>précédent|précèdent|suivant|suivent)s?\b"
    rf"|\b(?:(?P<count2>{_alt(COUNTS)})\s+)?précédents?\s+articles?\b)"
    rf"|(?P<article>\barticles?\s+(?P<annex>annexe\s+)?(?={ART}))"
    rf"|(?P<bare>{BARE})"
    r"|(?P<samearticle>\b(?:même|dudit|cet)\s+article\b(?!\s+(?:[LRDA]\.?O?\.?\s*)?\d))"
    rf"|(?P<section>\b{COMPONENT})"
    rf"|(?P<here>\bprésente?\s+(?P<herelevel>{LEVEL})\b)"
    r"|(?P<code>\b(?:code|livre\s+des\s+procédures)\b)"
    r"|(?P<constitution>\b(?-i:Constitution)\b)"
    r"|(?P<law>\b(?:loi|ordonnance|décret-loi|décret|règlement|directive|convention|traité|arrêté)\s+(?=n[°o]|\(|\d|(?:UE|CE|CEE)\s|déléguée?\s|d'exécution\s|du\s+\d"
    rf"|{SEEN}\s+(?:du\s+\d|n[°o])|d[eu]\s|européenne))"
    rf"|(?P<act>\b(?:(?:convention|accord|traité|arrangement|circulaire)\b(?={_NAME}\s(?:du|le)\s+\d{{1,2}}(?:er)?\s+(?:{_alt(MONTHS)})\s+\d{{4}})"
    rf"|convention\s+(?=internationale|relative|unique|des\s|sur\s)|(?:(?:premier|1er)\s+)?protocole\s))",
    re.I,
)


def _nature(t: Text) -> str:
    """ "LOI:78-17" -> "LOI" """
    if t.id.startswith("CEDH"):
        return "PROTOCOLE" if "-" in t.id else "CONVENTION"
    return t.id.split(":")[0]


def fold(s: str) -> str:
    """Lowercase without accents, for comparing names."""
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def normalise_num(num: str) -> str:
    """ "L. 221-7" -> "L221-7", "1er" -> "1"."""
    num = re.sub(r"(?<=\d)er\b", "", " ".join(num.split()))
    return re.sub(rf"^({SERIES})\.?\s?\*{{0,2}}\s?(?=\d)",
                  lambda m: re.sub(r"\W", "", m[1]), num)  # fmt: skip


def canon(num: str) -> str:
    """One spelling per article number, for comparing: "Article R.* 1 bis" -> "R1BIS"."""
    num = re.sub(r"^\s*articles?\s+(?=\S)", "", num, flags=re.I)
    num = re.sub(r"(?<=\d)\s?er\b", "", num, flags=re.I)
    # "7.1" is not article 71, but the dot of "L. 121-1" means nothing
    return re.sub(r"[\s*]|(?<!\d)\.|\.(?!\d)", "", num).upper().replace(SLASH, "/")


def roman(s: str) -> int:
    values = {"I": 1, "V": 5, "X": 10}
    total = 0
    for a, b in zip(s, s[1:] + " ", strict=True):
        total += -values[a] if values.get(b, 0) > values[a] else values[a]
    return total


def numeral(s: str) -> str:
    """Normalise a section number: "Ier" -> "1", "II bis" -> "2 bis", "préliminaire" as is."""
    m = re.match(r"([IVX]+|\d+)?(?:er)?\s*(.*)$", s.strip())
    head, rest = m.groups()
    if not head:
        return {"premier": "1", "première": "1"}.get(s.lower(), s.lower())
    return f"{roman(head) if head[0] in 'IVX' else int(head)} {rest.lower()}".strip()


def parse_selectors(s: str) -> tuple[Selector, ...]:
    out: list[Selector] = []
    token = re.compile(
        rf"(?P<few>{_alt(COUNTS)})\s+(?P<end>premiers|derniers)|(?P<to>\bà\b)|(?P<ord>{ORD})"
        rf"|(?P<mark>\d+°{BIS}|(?<![\w-])(?-i:[IVX]+){BIS}(?![\w-])|(?<!\w)[a-z]\)?(?=\s+du\b|$|\s*,|\s+et\b|\s+ou\b))"
        r"|(?P<of>\bdu\b)|(?P<and>,|\bet\b|\bou\b)|(?P<int>\d+)",
        re.I,
    )
    nested = rng = False
    scoped = 0  # selectors before this index already have their enclosing item
    for m in token.finditer(s):
        kind = m.lastgroup if m.lastgroup != "end" else "few"
        if kind == "few":
            side = "first" if m["end"].lower() == "premiers" else "last"
            out.append(Selector(side, COUNTS[m["few"].lower()]))
        elif kind in ("ord", "int"):
            word = m[0].lower()
            value = ORDINALS.get(word) or ORDINALS.get(word.rstrip("s"))
            value = value or int(re.match(r"\d+", word)[0])
            if rng and out and out[-1].kind == "ord" and 0 < out[-1].value < value:
                out += [Selector("ord", v) for v in range(out[-1].value + 1, value)]
            out.append(Selector("ord", value))
        elif kind == "mark":
            mark = m[0] + ")" if re.fullmatch(r"[a-z]", m[0]) else m[0]
            if nested and len(out) > scoped:  # "a) du 2°", "premier et deuxième alinéas du II"
                out[scoped:] = [replace(x, within=mark) for x in out[scoped:]]
                scoped = len(out)
            else:
                ends = [
                    re.fullmatch(r"(\d+)°", str(x)) for x in (out[-1].value if out else "", mark)
                ]
                if rng and all(ends):
                    lo, hi = (int(e[1]) for e in ends)
                    out += [Selector("mark", f"{v}°") for v in range(lo + 1, hi)]
                out.append(Selector("mark", mark))
        nested, rng = kind == "of", kind == "to"
    return tuple(out)


def _older(m: re.Match) -> Text:
    """The Constitution of 1946, 1848…: parts of these two are still in force."""
    day = {"1946": "1946-10-27", "1848": "1848-11-04"}.get(m[3], m[3])
    return Text("law", f"CONSTITUTION:{day}", f"Constitution de {m[3]}")


class ReferenceParser:
    """Reads the alinéas of one article in order, remembering what "le même code" refers to."""

    def __init__(
        self,
        code_names: dict[str, str],
        treaty_names: dict[str, str] | None = None,
        local_codes: dict[str, dict[str, list[str]]] | None = None,
    ):
        # {"NC": {"code de commerce": [ID]}}: what this name means inside a local code
        self.local_codes = local_codes or {}
        self.place = ""  # NC or PF while reading one of their codes
        # "convention relative aux droits de l'enfant" -> ID: treaties cited without their date
        self.treaties = sorted((treaty_names or {}).items(), key=lambda x: -len(x[0]))
        self.treaty_ids = {t for _, t in self.treaties}
        self.source = ""  # ID of the text being read
        self.nature = ""  # LOI, DECRET, CODE…
        titles = {fold(n): (i, n) for n, i in code_names.items()}
        self.acronyms = {
            a: titles.get(fold(n), ("", n)) for a, n in ACRONYMS.items()
        }  # fmt: skip
        self.names = sorted(
            ((fold(n), n, i) for n, i in code_names.items()), key=lambda x: -len(x[0])
        )
        self._codes_seen: dict[str, tuple[Text, int] | None] = {}
        # "Code général des impôts, annexe III" is a text of its own.
        self.annexes: dict[tuple[str, str], Text] = {}
        for name, cid in code_names.items():
            if m := re.match(r"(.+?),? annexe (\d|[IVX]+)\b", name, re.I):
                n = m[2] if not m[2].isdigit() else ["", "I", "II", "III", "IV"][int(m[2])]
                if base := code_names.get(m[1]):
                    self.annexes[base, n.upper()] = Text("code", cid, name)
        self.reset()

    def reset(self) -> None:
        """Forget everything. Call this before each new code."""
        self.last_code: Text | None = None
        self.laws: dict[str, Text] = {}  # last one named of each kind: LOI, DECRET…
        self.cited: dict[str, Text] = {}  # article number -> the text it was last cited from
        self.next_article()

    def next_article(self) -> None:
        """Start a new article. What earlier articles named stays usable, but marked as such."""
        self.last_article: Ref | None = None
        self.listing = False  # the previous line ended with "les articles :"
        self.fresh: set[str] = set()  # kinds of text named in this article

    def _back(self, t: Text) -> Text:
        kind = _nature(t) if t.kind == "law" else "code"
        return replace(t, anaphora="here" if kind in self.fresh else "earlier")

    # --- which text -----------------------------------------------------------------------

    def _code_at(self, s: str, pos: int) -> tuple[Text, int] | None:
        """Read "code civil" or "livre des procédures fiscales" at `pos`."""
        rest = s[pos : pos + 130]
        if self.local_codes.get(self.place):
            found = self._local_code(rest) or self._read_code(rest)
            return found and (found[0], pos + found[1])
        if rest not in self._codes_seen:
            if len(self._codes_seen) > 20000:
                self._codes_seen.clear()
            self._codes_seen[rest] = self._read_code(rest)
        found = self._codes_seen[rest]
        return found and (found[0], pos + found[1])

    def _local_code(self, s: str) -> tuple[Text, int] | None:
        """ "le code de commerce", said by a local code: the local one, unless it says otherwise."""
        rest = fold(s)
        if len(rest) != len(s):
            return None
        codes = self.local_codes[self.place]
        for base in sorted(codes, key=len, reverse=True):
            if not rest.startswith(base) or rest[len(base) : len(base) + 1].isalnum():
                continue
            here, end = LOCALLY.match(rest, len(base)), len(base)
            if m := NATIONAL.match(rest, end):
                national = self._read_code(s[:end])
                return national and (national[0], m.end())
            exact = self._read_code(s)  # "code de l'environnement de la province Nord"
            if exact and exact[1] > end:
                return exact
            if m := OF_A_PLACE.match(rest, end):  # that of another place, or not in the corpus
                if not re.search(r"caledonie|polynesie", m[0]):
                    return Text("code", f"LOCAL:{rest[: m.end()]}", s[: m.end()]), m.end()
            ids = codes[base]
            if len(ids) > 1:
                ids = [self.source] if self.source in ids else []
            if not ids:
                return Text("unknown", label=f"{s[:end]}: province not stated"), end
            national = next((i for n, _, i in self.names if n == base), "")
            rival = "" if here else national
            return Text("code", ids[0], s[:end], rival=rival), here.end() if here else end
        return None

    def _read_code(self, s: str) -> tuple[Text, int] | None:
        rest = fold(s)
        if len(rest) != len(s):  # folding must keep positions
            return None
        for folded, name, cid in self.names:
            if rest.startswith(folded) and not rest[len(folded) : len(folded) + 1].isalnum():
                end = len(folded)
                if m := OF_A_PLACE.match(rest, end):
                    return Text("code", f"LOCAL:{rest[: m.end()]}", s[: m.end()]), m.end()
                if m := re.compile(r"\s+locale?\b", re.I).match(s, end):
                    return Text("code", f"LOCAL:{folded}", f"{name} local"), m.end()
                return Text("code", cid, name), end
        for folded, name, cid in self.names:  # the official text has typos: "code civilest"
            if cid[:3] in ("NC-", "PF-"):  # "province Sud" is no typo for "province Nord"
                continue
            matcher = SequenceMatcher(None, rest[: len(folded)], folded)
            if matcher.quick_ratio() > 0.94 and matcher.ratio() > 0.94:
                return Text("code", cid, name), re.compile(r"\w*").match(s, len(folded)).end()
        if m := re.compile(r"code\s+(?:de\s+la\s+|de\s+l'|des\s+|du\s+|de\s+)?[\w-]+", re.I).match(
            s
        ):
            return Text("unknown", label=m[0]), m.end()
        return None

    def _law_at(self, s: str, pos: int) -> tuple[Text, int] | None:
        if m := CEDH_PROTOCOL.match(s, pos):
            n = re.search(r"\d+", m["which"])
            n = int(n[0]) if n else 1
            return Text("law", f"CEDH-P{n}", f"Protocole n° {n} à la CEDH"), m.end()
        if m := CEDH.match(s, pos):
            return Text("law", "CEDH", "Convention européenne des droits de l'homme"), m.end()
        if m := LOCAL_LAW.match(s, pos):  # voted in Nouméa or Papeete: not in the corpus
            when = (
                f"{m['year']}-{MONTHS[m['month'].lower()]:02}-{int(m['day']):02}"
                if m["day"]
                else ""
            )
            if not (m["num"] or when):
                return None
            num = re.sub(r"\s", "", m["num"] or when)
            key = f"LOI_DU_PAYS:{self.place or '?'}:{num}"
            return Text("law", key, " ".join(m[0].split())), m.end()
        m = LAW.match(s, pos)
        if m and not (m["num"] or m["num2"] or m["year"]):
            m = None
        if fold(s[pos : pos + 4]) in ("conv", "acco", "prot", "trai", "arra", "circ") and not (
            m and (m["num"] or m["num2"])
        ):
            return self._act_at(s, pos)
        if not m:
            return None
        nature = m["nature"].lower().replace("décret-loi", "décret")
        num = m["num"] or m["num2"]
        if self.place and nature == "arrêté" and not re.search(r"minist", s[pos : m.end() + 60]):
            # an act of the local government: its number says nothing to LEGI
            day = m["year"] and f"{m['year']}-{MONTHS[m['month'].lower()]:02}-{int(m['day']):02}"
            return Text("law", f"ARRETE_{self.place}:{num or day}", " ".join(m[0].split())), m.end()
        if num:
            key = fold(nature).upper() + ":" + num
            if nature == "convention" and LABOUR.search(s[max(0, pos - 150) : m.end() + 150]):
                key = f"CONVENTION:OIT-{num}"
        elif m["year"]:
            month = MONTHS[m["month"].lower()]
            key = f"{fold(nature).upper()}:{m['year']}-{month:02}-{int(m['day']):02}"
        else:
            return None
        tail = "" if num else s[m.end() : m.end() + 160]
        return Text("law", key, " ".join(m[0].split()), tail=tail), m.end()

    def _act_at(self, s: str, pos: int) -> tuple[Text, int] | None:
        """A treaty, collective agreement or circular, by its date or by its exact name."""
        if s[pos : pos + 6].lower() == "traité":  # those of the EU are known by name
            rest = s[pos : pos + 70].lower()
            for words, key, label in TREATIES:
                if words in rest:
                    return Text("law", key, label), pos + 6
        if m := NAMED_ACT.match(s, pos):
            nature = fold(m["nature"]).upper()
            day = f"{m['year']}-{MONTHS[m['month'].lower()]:02}-{int(m['day']):02}"
            after = s[m.end() : m.end() + 160]
            tail = m["name"].strip(" ,")
            if SUBJECT.match(after):
                tail += " " + re.split(r"[;.]", after)[0]
            label = " ".join(m[0].split())
            return Text("law", f"{nature}:{day}", label, tail=tail.strip() or "-"), m.end()
        rest = fold(s[pos : pos + 220])
        rest_plain = re.sub(r"^convention internationale ", "convention ", rest)
        for name, tid in self.treaties:
            if rest_plain.startswith(name) and not rest_plain[len(name) : len(name) + 1].isalnum():
                end = pos + len(name) + len(rest) - len(rest_plain)
                return Text("code", tid, " ".join(s[pos:end].split())), end
        return None

    def _qualifier(self, s: str, pos: int) -> tuple[Text | None, int]:
        """Read what follows an article number: "du code civil", "de la même loi"…"""
        m = re.compile(
            QUALIFIED + r"\s*,?\s*(?:dudit|du|de\s+ladite|de\s+la|de\s+l'|de|des)\s*", re.I
        ).match(s, pos)
        if x := ACRONYM.match(s, pos):
            return Text("code", self.acronyms[x[1]][0], self.acronyms[x[1]][1]), x.end()
        if not m:
            return None, pos
        p = m.end()
        said_same = re.search(r"dudit|ladite", m[0], re.I)
        if x := re.compile(
            r"présente?s?\s+(?:code|annexe|loi|ordonnance|décret|arrêté|décision|statuts?|règlement|accord"
            r"|convention|délibération|directive|traité|charte|protocole|avenant|arrangement)\b",
            re.I,
        ).match(s, p):
            # A délibération or convention annexed to an arrêté has its own article 2.
            word = fold(x[0].split()[1]).rstrip("s").upper()
            if word in ("DELIBERATION", "CONVENTION", "ACCORD", "STATUT", "DIRECTIVE", "TRAITE",
                        "CHARTE", "PROTOCOLE", "AVENANT", "ARRANGEMENT"):  # fmt: skip
                same = {"TRAITE", "CONVENTION", "ACCORD", "STATUT", "CHARTE", "ARRANGEMENT"}
                treaty = self.nature in ("CONVENTION", "ACCORD") and word in same
                if not self.nature.startswith(word) and not treaty:
                    return Text("unknown", label=x[0]), x.end()
            return Text("own"), x.end()
        if x := re.compile(r"Constitution\b").match(s, p):
            if old := OLDER.match(s, x.end()):
                return _older(old), old.end()
            if IS_NOUN.match(s, x.end()):  # that of the Universal Postal Union…
                return Text("unknown", label="another constitution"), x.end()
            return CONSTITUTION, x.end()
        if x := re.compile(r"(TFUE|TUE)\b").match(s, p):
            return Text("law", f"TRAITE:{x[1]}", x[1]), x.end()
        if x := re.compile(r"charte\s+des\s+droits\s+fondamentaux", re.I).match(s, p):
            return Text("law", "CHARTE:CDFUE", "Charte des droits fondamentaux de l'UE"), x.end()
        if x := ANNEX_OF.match(s, p):  # "de l'annexe III au code général des impôts"
            here = x["same"] and x["same"].startswith("présent")
            base = (
                Text("code", self.source)
                if here
                else self.last_code
                if x["same"]
                else self._code_at(s, x.end())
            )
            base = base[0] if isinstance(base, tuple) else base
            end = x.end() if x["same"] else (self._code_at(s, x.end()) or (None, p))[1]
            if base and (t := self.annexes.get((base.id, x["n"]))):
                return t, end
        x = re.compile(
            rf"(?:{SAME}\s+)?(code|loi|ordonnance|décret|arrêté|règlement|directive|convention"
            r"|accord|protocole|circulaire)\b",
            re.I,
        ).match(s, p)
        if x and x[1].lower() == "code":
            quoted = re.compile(r"\s+(?:précité|susvisé|susmentionné|visé)").match(s, x.end())
            if said_same or x[0].lower() != "code" or quoted:
                return self._back(self.last_code or Text("own", label="code")), x.end()
        if found := self._code_at(s, p):
            return found
        if found := self._law_at(s, p):
            return found
        if x and x[1].lower() != "code":  # "du règlement", "de la même loi": the last one named
            named = x[0].lower() == x[1].lower() and NAMED.match(s, x.end())
            # "du règlement mentionné au 1° de l'article L. 712-7": named there, not here
            if x[0].lower() == x[1].lower() and ELSEWHERE.match(s, x.end()):
                return Text("unknown", label=f"{x[0]} named in another article"), x.end()
            if (last := self.laws.get(fold(x[1]).upper())) and not named:
                return self._back(last), x.end()
            return Text("unknown", label=x[0]), x.end()
        annex = s[p : p + 6].lower() == "annexe"  # "l'article 1er, paragraphe 6, de l'annexe D"
        if ("," not in m[0] or annex) and (x := FOREIGN.match(s, p)):
            if x[0].lower().startswith("traité"):
                rest = s[p : p + 70].lower()
                for words, key, label in TREATIES:
                    if words in rest:
                        return Text("law", key, label), x.end()
            return Text("unknown", label=x[0]), x.end()
        if x := UNKNOWN_NAME.match(s, pos):
            return Text("unknown", label=x[0].strip()), x.end()
        return None, pos

    def _remember(self, t: Text | None) -> None:
        if t and t.kind in ("own", "code") and t.id not in self.treaty_ids:
            self.last_code = replace(t, anaphora=None)
            self.fresh.add("code")
        elif t and t.kind == "code" and t.id in self.treaty_ids:
            self.laws["CONVENTION"] = replace(t, anaphora=None)
            self.fresh.add("CONVENTION")
        elif t and t.kind == "law":
            self.laws[_nature(t)] = replace(t, anaphora=None)
            self.fresh.add(_nature(t))

    # --- main loop ------------------------------------------------------------------------

    def parse(self, raw: str) -> list[Ref]:
        if not TRIGGER.search(raw):
            self.listing = False
            return []
        s = raw.translate(NBSP)
        if self.place == "NC":
            s = WITH_SLASH.sub(rf"\1{SLASH}", s)
        s = SPACED.sub(lambda m: "".join(filter(None, m.groups())).ljust(len(m[0])), s)
        s = LETTER_PART.sub(lambda m: " " * len(m[0]), s)
        s = TREATY_PART.sub(lambda m: m[1] + " " * (len(m[0]) - len(m[1])), s)
        refs: list[Ref] = []
        groups: list[list[Ref]] = []  # references written with one "article(s)" head
        pos = 0
        item = re.match(r"(?:\d+°|[a-z]\)|-)\s*", s)
        if self.listing and item:  # "s'appliquent les articles : / 1° 1446, 1447 (alinéa 2)…"
            group, pos = self._article_list(s, item.end(), item.end(), (), True, False)
            groups += [group] if group else []
        self.listing = bool(re.search(r"\barticles\s*:$", s)) or (self.listing and bool(item))
        while m := HEAD.search(s, pos):
            pos = max(m.end(), pos + 1)
            group: list[Ref] = []
            if m["article"]:
                group, pos = self._articles(s, m)
                if m.start() == 0 and m[0].startswith("Article ") and group and not group[0].text:
                    continue  # a heading inside an annex: "Article 4 - Durée"
                if m.start() == 0 and pos == len(s) and not any(r.text for r in group):
                    continue  # a table cell; the text is named in another row
                if re.search(r"\banciens?\s+$", s[: m.start()], re.I):
                    old = Text("unknown", label="ancien article")
                    group = [r if r.text else replace(r, text=old) for r in group]
            elif m["bare"]:
                group, pos = self._article_list(s, m.start(), m.start(), (), True, False)
            elif m["neighbour"]:
                sign = -1 if (m["way"] or "préc").lower().startswith("préc") else 1
                said = m["count"] or m["count2"]
                plural = re.search(r"articles", m[0], re.I)
                count = COUNTS[said.lower()] if said else (0 if plural else 1)
                sel, start = self._before(s, m.start())
                base = Ref("neighbour", start, pos, s[start:pos], selectors=sel)
                group = [replace(base, offset=sign * i) for i in range(1, count + 1)] or [base]
            elif m["samearticle"]:
                before = s[: m.start()] + re.match(r"\w+\s+", m[0])[0]
                sel, start = self._before(before, len(before))
                if sel and self.last_article:
                    group = [replace(self.last_article, start=start, end=pos,
                                     evidence=s[start:pos], selectors=sel)]  # fmt: skip
            elif m["section"] or m["here"]:
                group, pos = self._sections(s, m)
                if m.start() == 0:
                    continue  # a heading: "TITRE II"
            elif m["code"]:
                if re.search(r"présent\s+$", s[: m.start()], re.I):
                    self._remember(Text("own"))
                elif found := self._code_at(s, m.start()):
                    self._remember(found[0])
                    pos = found[1]
            elif m["constitution"]:
                text = CONSTITUTION
                if old := OLDER.match(s, pos):
                    text, pos = _older(old), old.end()
                elif IS_NOUN.match(s, pos) or not (
                    IS_TEXT.search(s[: m.start()]) or YEAR_1958.match(s, pos)
                ):
                    continue
                self._remember(text)
                group = [Ref("text", m.start(), pos, s[m.start() : pos], text=text)]
            elif (m["law"] or m["act"]) and (found := self._law_at(s, m.start())):
                self._remember(found[0])
                pos = found[1]
                group = [Ref("text", m.start(), pos, s[m.start() : pos], text=found[0])]
            if group:
                groups.append(group)
        self._inherit(s, groups)
        for g in groups:
            refs += [replace(r, evidence=r.evidence.replace(SLASH, "/")) for r in g]
        return refs

    def _before(self, s: str, pos: int) -> tuple[tuple[Selector, ...], int]:
        lo = max(0, pos - 120)
        if m := BEFORE.search(s[lo:pos]):
            return parse_selectors(m[1]), lo + m.start()
        return (), pos

    def _articles(self, s: str, m: re.Match) -> tuple[list[Ref], int]:
        sel, start = self._before(s, m.start())
        plural = bool(re.match(r"articles", m["article"], re.I))
        items, pos = self._article_list(s, m.end(), start, sel, plural, bool(m["annex"]))
        # "aux articles 2 du code civil, 17 de la loi du…": go on while each part names its text.
        while items and items[-1].text and (sep := SEP.match(s, pos)):
            context = self.last_code, dict(self.laws)
            more, end = self._article_list(s, sep.end(), sep.end(), (), plural, False)
            if not more or not more[-1].text:
                self.last_code, self.laws = context
                break
            items += more
            pos = end
        if items:
            self.last_article = items[-1]
        return items, pos

    def _article_list(
        self, s: str, pos: int, start: int, sel: tuple[Selector, ...], plural: bool, annex: bool
    ) -> tuple[list[Ref], int]:
        """Read numbers sharing one qualifier: "5, 6 et 9 à 11 du code civil"."""
        items: list[Ref] = []
        art = re.compile(ART, re.I)
        while a := art.match(s, pos):
            num_end, onward, own_sel = None, False, ()
            pos = a.end()
            if x := AFTER.match(s, pos):
                own_sel, pos = parse_selectors(next(g for g in x.groups() if g)), x.end()
            if x := DETAIL.match(s, pos):
                own_sel, pos = own_sel or detail_selectors(x[0]), x.end()
            if x := re.compile(rf"\s+(?:à|jusqu'à)\s+(?:l'article\s+)?({ART})", re.I).match(s, pos):
                num_end, pos = normalise_num(x[1]), x.end()
            if x := re.compile(r"\s+et\s+suivants\b", re.I).match(s, pos):
                onward, pos = True, x.end()
            if not own_sel and sel and (not items or plural):
                own_sel = sel
            items.append(
                Ref("article", start, pos, "", num=normalise_num(a[0]), num_end=num_end,
                    onward=onward, annex=annex, selectors=own_sel)
            )  # fmt: skip
            sep = SEP.match(s, pos)
            nxt = sep and art.match(s, sep.end())
            # After a singular "l'article", only an unmistakable number continues the list.
            if not nxt or not (
                plural or self.nature in EU_NATURES or re.match(r"[LRDA]|\d+-\d|\d{3}", nxt[0])
            ):
                break
            pos = sep.end()
        if not items:
            return [], pos
        quoted = re.compile(r"\s+(?:précité|susvisé|susmentionné)").match(s, pos)
        text, pos = self._qualifier(s, pos)
        if quoted and not text and items[0].num in self.cited:
            text = self._back(self.cited[items[0].num])
        self._remember(text)
        for i in items:
            if text and text.kind in ("code", "law"):
                self.cited[i.num] = text
        return [replace(i, text=text, end=pos, evidence=s[start:pos]) for i in items], pos

    def _sections(self, s: str, m: re.Match) -> tuple[list[Ref], int]:
        pos = m.end()
        if m["here"] and m["herelevel"].lower() == "paragraphe" and self.nature in EU_NATURES:
            return [], pos  # "du présent paragraphe": of the same article
        if m["here"]:
            return [Ref("section", m.start(), pos, m[0], anchor=m["herelevel"].lower())], pos
        if re.compile(r"\s+de\s+l'(?:article|annexe)", re.I).match(s, pos):
            return [], pos  # "paragraphe 4 de l'article 57": a part of an article

        level, numbers = re.match(rf"({LEVEL})s?\s+(.*)", m[0], re.I | re.S).groups()
        level = level.lower()
        if level == "paragraphe" and self.nature in EU_NATURES:
            return [], pos  # a paragraph of the same article
        outer: list[tuple[str, str]] = []
        anchor = text = None
        # Join "du titre IV", "du livre V" as long as each level is wider than the one before.
        # "du titre II, de la section I" is two references.
        step = re.compile(
            rf"\s*,?\s+(?:du|de\s+la)\s+(?:(?:présente?|même)\s+(?P<anchor>{LEVEL})\b"
            rf"|(?P<level>{LEVEL})\s+(?P<num>{NUMERAL})\b|(?P<part>{_alt(ORDINALS)})\s+partie\b"
            r"|partie\s+(?P<half>législative|réglementaire)\b)",
            re.I,
        )
        rank = LEVELS.index(level)
        while x := step.match(s, pos):
            if x["anchor"]:
                anchor, pos = x["anchor"].lower(), x.end()
                break
            if x["half"]:
                lv, n = "partie", fold(x["half"])
            elif x["part"]:
                lv, n = "partie", str(ORDINALS[x["part"].lower()])
            else:
                lv, n = x["level"].lower(), numeral(x["num"])
            if LEVELS.index(lv) >= rank and not x["half"]:
                break
            rank, pos = LEVELS.index(lv), x.end()
            outer.append((lv, n))
        if not anchor:
            text, pos = self._qualifier(s, pos)
            self._remember(text)

        found: list[str] = []
        tokens = re.split(r"(\s*,\s*|\s+et\s+|\s+ou\s+|\s+à\s+)", numbers)
        for i in range(0, len(tokens), 2):
            n = numeral(tokens[i])
            if i and tokens[i - 1].strip() == "à" and n.isdigit() and found[-1].isdigit():
                found += [str(k) for k in range(int(found[-1]) + 1, int(n))]
            found.append(n)
        base = Ref("section", m.start(), pos, s[m.start() : pos], text=text, anchor=anchor)
        return [replace(base, chain=((level, n), *outer)) for n in found], pos

    @staticmethod
    def _inherit(s: str, groups: list[list[Ref]]) -> None:
        """ "aux articles 390 et 391 et à l'article 494-3 du code civil": note that the first two
        may also belong to the Code civil. The resolver decides."""
        glue = re.compile(
            rf"(?:\s|,|\bet\b|\bou\b|\bni\b|\bainsi\s+qu(?:e\b|')|\bà\b|\baux?\b|\bd(?:u|e|es)\b"
            rf"|\bles?\b|\bl'|\bcelles\b|{SEL}|\bde\s+l')*",
            re.I,
        )
        for i in range(len(groups) - 2, -1, -1):
            here, after = groups[i], groups[i + 1]
            kinds = {here[0].kind, after[0].kind}
            if not kinds <= {"article", "section"} or here[0].text or here[0].anchor:
                continue
            target = after[0].text or after[0].inherited
            # "article 14 du chapitre II de l'accord du 11 décembre": no doubt about the text
            nested = re.fullmatch(
                r"\s+(?:du|de\s+la|de\s+l'|des)\s+", s[here[-1].end : after[0].start]
            )
            if nested and after[0].kind == "section" and after[0].text:
                groups[i] = [replace(r, text=after[0].text) for r in here]
                continue
            if target and target.kind != "own" and glue.fullmatch(s[here[-1].end : after[0].start]):
                groups[i] = [replace(r, inherited=target) for r in here]
