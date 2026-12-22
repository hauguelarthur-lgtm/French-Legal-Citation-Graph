"""Parse EU acts (CELEX pages in French) into the same articles and alinéas as LEGI.

Three layouts exist: consolidated versions, Journal officiel pages, and plain paragraphs for older
acts. All three are first turned into a list of lines, so that one reader handles them.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from itertools import zip_longest

from lxml import html

from legal_graph.models import Alinea, Article, Section, Text
from legal_graph.refs.corpus import order_key
from legal_graph.refs.parse import LATIN, ORDINALS

BLOCKS = {"p", "div", "table", "tbody", "thead", "tr", "td", "th", "li", "ul", "ol", "dl", "dt",
          "dd", "h1", "h2", "h3", "h4", "h5", "br", "hr", "body", "article", "section"}  # fmt: skip
SKIP = {"head", "script", "style", "img", "col"}
# Amendment arrows, footnotes and their calls: not part of the law's wording
SKIP_CLASS = re.compile(
    r"\b(?:arrow|modref|(?:oj-)?note-tag|(?:oj-)?note|footnote|toc-\d|langue)\b"
)
MARKER = re.compile(
    r"(?:«\s*)?(?:\(?(?:\d{1,3}|[a-z]{1,3}|[ivxlc]{1,7}|[IVXLC]{1,7})(?:\s?(?:bis|ter|quater))?[.)]"
    r"|[—–•·-])"
)
MARKERS = re.compile(rf"{MARKER.pattern}(?:\s+{MARKER.pattern})*")  # "1." then "a)"
ITEM = re.compile(rf"(?P<m>{MARKER.pattern})\s+(?=\S)")
ARTICLE = re.compile(
    rf"Article\s+(premier|unique|\d+(?:er)?(?:\s?{LATIN}|\s?[a-z]{{1,2}})?)\s*\.?(?:\s\(\d+\))?",
    re.I,
)
LEVELS = ["partie", "livre", "titre", "chapitre", "section", "sous-section"]
DIVISION = re.compile(
    rf"(?:(?P<level>partie|livre|titre|chapitre|section|sous-section)\s+(?P<num>[IVXLC]+|\d+|unique|"
    rf"premi[eè]re?|[A-Z])(?:\s(?:bis|ter|quater))?|(?P<ord>{'|'.join(ORDINALS)})\s+partie)"
    r"\s*[.:–-]?\s*(?P<title>\S.{0,250})?",
    re.I,
)
ANNEX = re.compile(r"ANNEXES?(?:\s+(?P<num>[IVXLC]+|\d+|[A-Z])(?:\s?(?:bis|ter|[a-z]))?)?", re.I)
ENACTING = re.compile(r"\W*(?:A|ONT)\s+(?:ADOPT|ARR[ÊE]T|D[ÉE]CID|PRIS)", re.I)
GLUED = re.compile(
    r"((?:A|ONT)\s+(?:ADOPT|ARR[ÊE]T)\S*\s.{0,60}?:)\s+(Article\s+(?:premier|unique))$", re.I
)
SIGNED = re.compile(r"\W*Fait\s+(?:à|au)\s+\w", re.I)
RECITAL = re.compile(r"\(\d+\)\s|consid[ée]rant\b", re.I)
RECITALS = "Considérants"
FOREVER = date(2999, 1, 1)
MAX_ANNEX = 1000  # lines; some annexes are data tables of several hundred MB
CUT = "Annexe tronquée : {} lignes sur {}. Le texte complet est sur EUR-Lex."
NO_HEADING = "Intitulé manquant dans la source : l'article {} peut se trouver à la fin de celui-ci."
NO_TEXT = "Texte absent de la source (souvent publié en image)."


@dataclass
class Line:
    text: str
    css: str = ""


@dataclass
class Unit:
    """An article, an annex, or all the recitals together."""

    kind: str  # ARTICLE, ANNEXE, CONSIDERANTS
    num: str
    title: str = ""
    path: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


MARKS = re.compile(r"[►▼][A-Z]\d*\s?|◄|(?<=\S)\s?\(\s+\*?\d+\s+\)|\s?\(\*\d*\)")
REPEALED = re.compile(r"Abrogée? par\s*:?")


def _clean(s: str) -> str:
    return " ".join(MARKS.sub(" ", s.replace("\u00ad", "")).split())


def is_repeal_notice(page: bytes) -> bool:
    """The last "consolidated version" of a repealed act only names the act that repealed it.
    The EU may still flag such an act as in force, for its transitional effects."""
    lines = to_lines(page)
    return len(lines) < 40 and any(REPEALED.fullmatch(x.text) for x in lines)


def to_lines(page: bytes) -> list[Line]:
    """Flatten the page. "1." or "a)" set in its own cell is put back before its text."""
    root = html.fromstring(page.decode("utf-8", "replace").encode(), parser=UTF8)
    body = root.find(".//body")
    out: list[Line] = []
    buf: list[str] = []

    def flush(css: str) -> None:
        text = _clean("".join(buf))
        buf.clear()
        if m := GLUED.match(text):  # "A ARRÊTÉ LE PRÉSENT RÈGLEMENT: Article premier"
            out.append(Line(m[1], css))
            text = m[2]
        if text:
            out.append(Line(text, css))

    def row(tr, css: str) -> None:
        cells = [c for c in tr if c.tag in ("td", "th")]
        first = _clean(cells[0].text_content()) if cells else ""
        if len(cells) < 2 or MARKER.fullmatch(first) or not first:
            for c in cells:
                walk(c, css)
                flush(css)
        else:  # a table of data: one line per row
            text = " | ".join(_clean(c.text_content()) for c in cells)
            if text.strip(" |"):
                out.append(Line(text, "row"))

    def walk(el, css: str) -> None:
        own = el.get("class") or css
        if el.text:
            buf.append(el.text)
        for c in el:
            if isinstance(c.tag, str) and c.tag not in SKIP:
                inner = c.get("class") or ""
                if not SKIP_CLASS.search(inner):
                    if c.tag in BLOCKS:
                        flush(own)
                        if c.tag == "tr":
                            row(c, inner or own)
                        else:
                            walk(c, own)
                        flush(inner or own)
                    else:
                        walk(c, inner and own or own)
            if c.tail:
                buf.append(c.tail)

    walk(body if body is not None else root, "")
    flush("")
    joined: list[Line] = []
    for line in out:
        if joined and MARKERS.fullmatch(joined[-1].text) and line.css != "row":
            joined[-1] = Line(f"{joined[-1].text} {line.text}", line.css)
        elif (  # old pages keep the line breaks of the printed page: "agri-" / "coles"
            joined and not line.css and re.search(r"[a-zà-ÿ]-$", joined[-1].text)
            and re.match(r"[a-zà-ÿ]{2}", line.text)
        ):  # fmt: skip
            joined[-1] = Line(joined[-1].text[:-1] + line.text)
        else:
            joined.append(line)
    return joined


UTF8 = html.HTMLParser(encoding="utf-8", huge_tree=True)


def _article_num(m: re.Match) -> str:
    n = _clean(m[1]).lower()
    n = {"premier": "1", "1er": "1"}.get(n, n)
    return re.sub(r"(?<=\d)(?=[a-z])", " ", n)


def read_units(lines: list[Line], consolidated: bool) -> list[Unit]:
    units: list[Unit] = []
    recitals = Unit("CONSIDERANTS", RECITALS)
    path: list[tuple[int, str]] = []
    unit: Unit | None = None
    state = "preamble"
    last: tuple | None = None
    # where each article heading is last seen, to tell a misprinted heading from a quoted one
    final = {_article_num(m): k for k, x in enumerate(lines) if (m := ARTICLE.fullmatch(x.text))}
    i = 0
    while i < len(lines):
        line = lines[i]
        text = line.text
        i += 1
        annex = ANNEX.fullmatch(text)
        if annex and state != "preamble" and line.css != "row":
            num = "Annexe" + (f" {text.split(maxsplit=1)[1].upper()}" if " " in text else "")
            unit = Unit("ANNEXE", num)
            units.append(unit)
            state = "annex"
            continue
        if state in ("annex", "signed"):
            if state == "annex":
                unit.lines.append(text)
            continue
        if (m := ARTICLE.fullmatch(text)) and (
            _follows(last, num := _article_num(m), consolidated)
            or (not consolidated and _after_misprint(last, num, final, i))
        ):
            unit = Unit("ARTICLE", num, path=[t for _, t in path])
            units.append(unit)
            last = order_key(num)
            state = "articles"
            if i < len(lines) and _is_subtitle(lines, i):
                unit.title = lines[i].text.removesuffix("()").strip()
                i += 1
            continue
        if state == "preamble":
            if RECITAL.match(text) and not ENACTING.match(text):
                recitals.lines.append(text)
                continue
        elif SIGNED.match(text):
            state = "signed"
            continue
        if (d := DIVISION.fullmatch(text)) and (state != "preamble" or _article_soon(lines, i)):
            level = LEVELS.index((d["level"] or "partie").lower())
            title = _clean(d["title"] or "")
            head = text if not title else text[: d.start("title")].strip(" .:–-")
            if not title and i < len(lines) and _is_division_title(lines[i]):
                title = lines[i].text
                i += 1
            path = [p for p in path if p[0] < level]
            path.append((level, _head(head, title)))
            unit = None
            continue
        if state == "articles" and unit:
            unit.lines.append(text)
    if recitals.lines:
        units.insert(0, recitals)
    return units


def _head(head: str, title: str) -> str:
    head = re.sub(r"^\S+", lambda m: m[0].capitalize(), head)
    return f"{head} : {title}" if title else head


def _article_soon(lines: list[Line], i: int) -> bool:
    """A division before the first article is real if an article follows, not in a contents list."""
    ahead = lines[i : i + 7]
    return any(ARTICLE.fullmatch(x.text) for x in ahead)


def _is_division_title(line: Line) -> bool:
    if re.search(r"division-2|ti-section-2", line.css):
        return True
    t = line.text
    return len(t) < 250 and not (
        ARTICLE.fullmatch(t)
        or DIVISION.fullmatch(t)
        or ITEM.match(t)
        or t.endswith((".", ";", ":"))
    )


def _is_subtitle(lines: list[Line], i: int) -> bool:
    line = lines[i]
    if re.search(r"sti-art|stitle-article", line.css):
        return True
    if re.search(r"ti-art|normal|norm", line.css):  # these layouts mark their subtitles
        return False
    t = line.text
    after = lines[i + 1].text if i + 1 < len(lines) else ""
    return (
        len(t) < 160
        and t[:1].isupper()
        and not t.endswith((".", ";", ":", ","))
        and not ITEM.match(t)
        and bool(after)
        and not (ARTICLE.fullmatch(after) or DIVISION.fullmatch(after) or SIGNED.match(after))
    )


def _follows(last: tuple | None, num: str, consolidated: bool) -> bool:
    """Is this heading the act's next article, or one quoted from the act it amends?

    An original act counts 1, 2, 3… A consolidated one has articles 5 bis and gaps, and its
    amendments are already applied, so any higher number is accepted.
    """
    if last is None:
        return num in ("1", "unique") or consolidated
    key = order_key(num)
    if key is None or key <= last:
        return False
    return consolidated or key[2] == ((1, last[2][0][1] + 1, ""),)


def _after_misprint(last: tuple | None, num: str, final: dict[str, int], i: int) -> bool:
    """Official pages misprint some headings ("Artic<le premier"). Go on at the next article or
    two if the expected one never comes; if it does come later, this heading is a quotation."""
    if not num.isdigit():
        return False
    n = last[2][0][1] if last else 0
    missing = range(n + 1, int(num))
    return len(missing) in (1, 2) and all(final.get(str(k), -1) < i for k in missing)


def _treaty_itself(lines: list[Line]) -> list[Line]:
    """The page of a treaty also holds its protocols, each starting again at article 1."""
    starts = [
        i for i, x in enumerate(lines)
        if (m := ARTICLE.fullmatch(x.text)) and _article_num(m) == "1"
    ]  # fmt: skip
    # the divisions announced just above the first article belong to it
    return lines[max(0, starts[0] - 6) : starts[1] if len(starts) > 1 else None]


def split(article_id: str, lines: list[str]) -> list[Alinea]:
    """Attach list items to what introduces them: "1." > "a)" > "i)" > "—"."""
    out: list[Alinea] = []
    open_items: list[tuple[int, str, str | None]] = []  # (depth, alinéa ID, marker)
    main = 0
    for n, text in enumerate(lines, 1):
        m = ITEM.match(text)
        marker = m["m"].strip("«( \u00a0") if m else None
        depth = _depth(marker, open_items)
        aid = f"{article_id}#{n}"
        while open_items and open_items[-1][0] >= depth:
            open_items.pop()
        parent = open_items[-1][1] if open_items and depth else None
        if parent is None:
            main += 1
        out.append(
            Alinea(id=aid, article_id=article_id, n=n, n_main=None if parent else main,
                   marker=marker, parent_id=parent, text=text)
        )  # fmt: skip
        open_items.append((depth, aid, marker))
    return out


def _depth(marker: str | None, open_items: list) -> int:
    if (
        marker is None
        or re.fullmatch(r"\d+(?:\s?\w+)?\.", marker)
        or re.match(r"[IVXLC]+\.", marker)
    ):
        return 0
    if marker in "—–•·-":
        return 4
    if marker[0].isdigit():
        return 1
    if re.fullmatch(r"[ivx]+\)", marker):
        # "i)" after "h)" is a letter; after "a)" it opens a sub-list
        letters = [x[2] for x in open_items if x[0] == 2]
        if any(x[0] == 3 for x in open_items) or not (letters and letters[-1] == "h)"):
            return 3 if letters else 2
    return 2


def parse_act(
    page: bytes, act: str, version: str, start: str, treaty: bool = False
) -> list[Article]:
    """Return the units of an act as Article objects."""
    consolidated = version.startswith("0")
    day = date.fromisoformat(start)
    out: list[Article] = []
    sections: dict[tuple[str, ...], str] = {}
    seen: set[str] = set()
    lines = to_lines(page)
    units = read_units(_treaty_itself(lines) if treaty else lines, consolidated)
    for u, after in zip_longest(units, units[1:]):
        prefix = {"ARTICLE": "a", "ANNEXE": "x", "CONSIDERANTS": "c"}[u.kind]
        key = "" if prefix == "c" else re.sub(r"^Annexe|\W", "", u.num)
        aid = f"{act}/{prefix}{key}"
        k = 2
        while aid in seen:  # several annexes without a number
            aid = f"{act}/{prefix}{key}-{k}"
            k += 1
        seen.add(aid)
        path = []
        for d in range(1, len(u.path) + 1):
            chain = tuple(u.path[:d])
            sid = sections.setdefault(chain, f"{act}/s{len(sections) + 1}")
            path.append(Section(id=sid, title=chain[-1]))
        nota = "" if u.lines else NO_TEXT
        if after and u.num.isdigit() and after.num.isdigit() and not consolidated:
            if int(after.num) == int(u.num) + 2:
                nota = NO_HEADING.format(int(u.num) + 1)
        if u.kind == "ANNEXE" and len(u.lines) > MAX_ANNEX:
            nota = CUT.format(MAX_ANNEX, len(u.lines))
            u.lines = u.lines[:MAX_ANNEX]
        article = Article(
            id_legi=aid, text_id=act, num=u.num, path=path,
            etat="VIGUEUR" if u.kind == "ARTICLE" else u.kind,
            date_debut=day, date_fin=FOREVER, nota=nota,
            alineas=split(aid, u.lines), links=[], title=u.title,
        )  # fmt: skip
        out.append(article)
    return out


NATURES = {"R": "REGLEMENT", "L": "DIRECTIVE", "D": "DECISION"}
AMENDING = re.compile(
    r"\d{4},?\s+(?:modifiant|abrogeant|rectifiant|portant\s+(?:\w+\s+)?"
    r"(?:modification|adaptation|abrogation|rectification))",
    re.I,
)


def act_number(celex: str) -> str:
    """32012R1215 -> 1215/2012, 32016R0679 -> 2016/679, 31993L0013 -> 93/13."""
    year, kind, n = int(celex[1:5]), celex[5], str(int(celex[6:10]))
    if kind == "R" and year < 2015:
        return f"{n}/{year if year > 1998 else year % 100}"
    return f"{year if year > 1998 else year % 100}/{n}"


def act_text(
    celex: str, day: str, kind: str, title: str, authors: str, version: str, subjects: str = ""
) -> Text:
    title = re.sub(r"\bn\s?[°oº]\s*(?=\d)", "n° ", title)
    m = re.match(r".{0,160}?\b\d{1,2}\s?(?:er)?\s+[a-zéû]+\s+\d{4}\b", title)
    if AMENDING.search(title[:330]):
        role = "amending"
    elif kind.endswith(("_IMPL", "_DEL")):
        role = "technical"
    elif celex[5] == "L" or {"EP", "CONSIL"} <= set(authors.split()):
        role = "main"
    else:
        role = "council" if "CONSIL" in authors.split() else "technical"
    return Text(id=celex, nature=NATURES[celex[5]], num=act_number(celex), date=day, nor="",
                short=m[0] if m else title[:90], title=title, source="EU", version=version,
                role=role, subjects=subjects)  # fmt: skip
