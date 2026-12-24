"""Turn plain text (PDF, or lines without structure) into paragraphs and articles.

Used for treaties and circulars, whose sources have no tags for their articles.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from itertools import zip_longest

from legal_graph.models import Alinea, Article, Section
from legal_graph.parse.eu import NO_HEADING
from legal_graph.parse.eu import split as split_lines

FOREVER = date(2999, 1, 1)
NUM = (
    r"(?P<num>premier|unique|\d+\s?(?:er|ler)?|ler|[IVXL]+(?:er)?(?![a-z]))"
    r"(?P<bis>\s(?:bis|ter|quater|quinquies|sexies)|\s?(?-i:[A-Z])(?![\w'’]))?"
)
HEADING = re.compile(
    rf"(?:Article|Art\.?)\s+{NUM}\s*(?:\(\d+\)\s*)?(?:[.:–—-]*\s*$|\s*[.:–—-]+\s+(?P<title>\S.{{0,140}})$)",
    re.I,
)
DIVISION = re.compile(
    r"(PARTIE|TITRE|CHAPITRE|SECTION)\s+(?:[IVXL]+(?:er)?|\d+(?:er)?|PREMI[EÈ]RE?)\b", re.I
)
RANKS = ["partie", "titre", "chapitre", "section"]
# "ANNEXE II", "PROTOCOLE ADDITIONNEL": what follows has articles of its own
ANNEX = re.compile(
    r"(?:ANNEXES?|APPENDICE|PROTOCOLES?|[ÉE]CHANGES? DE LETTRES|D[ÉE]CLARATIONS?|AVENANT"
    r"|ACCORD ADDITIONNEL)\b"
    r"[^.;a-zà-ÿ]{0,140}$"
)
SIGNED = re.compile(r"\W*(?:Fait|Signé)\s+(?:à|au|en)\s+\w", re.I)
ITEM = re.compile(r"\s*(?:\(?\d{1,3}[.)°]|\(?[a-zA-Z]{1,4}\)|[ivxIVX]+\.|[-–—•▪■□❖➢►])\s")
CONTINUED = re.compile(r"^(?:ARTICLE|Article)\s+\S+\s*\((?:suite|Suite|SUITE)\)\s*$")
END = re.compile(r"[.;:!?»]\s*$")


def paragraphs(text: str) -> list[str]:
    """Join the lines of a PDF into paragraphs, leaving out page numbers and running headers."""
    pages = text.split("\f")
    edges: dict[str, int] = {}
    for p in pages:  # a line met at the top or bottom of several pages is not part of the text
        lines = [x.strip() for x in p.splitlines() if x.strip()]
        for x in {*lines[:2], *lines[-2:]}:
            if HEADING.match(x):
                continue
            key = re.sub(r"\d+", "#", x)
            edges[key] = edges.get(key, 0) + 1
    repeated = {k for k, n in edges.items() if n >= max(3, len(pages) // 3)}
    out: list[str] = []
    gap = True
    before = 0  # indentation of the previous line
    for p in pages:
        for line in p.splitlines():
            x = " ".join(line.split())
            if not x:
                gap = True
                continue
            if re.fullmatch(r"[-–\s]*\d{1,3}(?:\s*/\s*\d{1,3})?[-–\s]*", x):
                continue
            if re.sub(r"\d+", "#", x) in repeated:
                continue
            if CONTINUED.search(x):  # "ARTICLE 5 (suite)", at the top of a page
                continue
            indent = len(line) - len(line.lstrip())
            fresh = (
                not out
                # a centred title, then the first line of the article
                or (len(out) > 1 and HEADING.match(out[-2]) and before >= 4 > indent)
                or ITEM.match(line)
                or HEADING.match(x)
                or HEADING.match(out[-1])
                or DIVISION.match(x)
                or (gap and (END.search(out[-1]) or not x[0].islower()))
                or (END.search(out[-1]) and x[0].isupper() and len(out[-1]) > 40
                    and re.match(r"\s{3,}", line))
            )  # fmt: skip
            if fresh:
                out.append(x)
            elif out[-1].endswith("-") and x[0].islower():
                out[-1] = out[-1][:-1] + x
            else:
                out[-1] += " " + x
            gap, before = False, indent
    return out


@dataclass
class Unit:
    num: str
    title: str = ""
    path: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


def _number(m: re.Match) -> str:
    num = m["num"].lower().replace("ler", "1er")
    num = "1" if num in ("premier", "1er") else re.sub(r"\s?er$", "", num)
    num = num if num[0].isdigit() or num == "unique" else num.upper()
    return num + (" " + m["bis"].strip() if m["bis"] else "")


def _without_note(num: str, last: str) -> str:
    """ "Article 30(17)" loses its brackets in a PDF: after article 29, "3017" is article 30."""
    if num.isdigit() and last.isdigit() and int(num) > int(last) + 40:
        for wanted in (int(last) + 1, int(last) + 2):
            if num.startswith(str(wanted)):
                return str(wanted)
    return num


def _is_title(line: str, following: str | None) -> bool:
    return (
        len(line) <= 130
        and not ITEM.match(line + " ")
        and not re.search(r"[.;:,]\s*$", line)
        and line[0].isupper()
        and following is not None
        and not HEADING.match(following)
        and not SIGNED.match(line)
    )


def _goes_on(title: str, following: str) -> bool:
    """ "Coût et financement des équipements", then "de surveillance frontalière"."""
    return (
        following[0].islower()
        and not ITEM.match(following + " ")
        and not re.search(r"[.;:]\s*$", title)
    )


def units(lines: list[str]) -> list[Unit]:
    """Cut into a preamble, articles and annexes. A text without articles is a single unit."""
    if not any(HEADING.match(x) for x in lines):
        return [Unit("Texte", lines=lines)] if lines else []
    lines = [re.sub(r"^l\. (?=[A-ZÀ-Ý])", "1. ", x) for x in lines]  # a letter typed for a digit
    out = [Unit("Préambule")]
    path: dict[str, str] = {}
    annex = ""
    signed = False
    last = "0"
    seen: set[str] = set()
    i = 0
    while i < len(lines):
        x = lines[i]
        after = lines[i + 1] if i + 1 < len(lines) else None
        if m := HEADING.match(x):
            num, title = _number(m), (m["title"] or "").strip()
            if not annex and num in seen:
                annex = "Annexe"  # the numbers start again without an announced annex
            num = _without_note(num, last)
            last = num
            seen.add(num)
            if (
                not title
                and after
                and _is_title(after, lines[i + 2] if i + 2 < len(lines) else None)
            ):
                title, i = after, i + 1
            first: list[str] = []
            if title and i + 1 < len(lines) and _goes_on(title, lines[i + 1]):
                whole, i = f"{title} {lines[i + 1]}", i + 1
                if re.search(r"[.;:,]\s*$", whole) or len(whole) > 250:
                    title, first = "", [whole]  # the first sentence of the article, no title
                else:
                    title = whole
            here = [annex] if annex else [path[k] for k in RANKS if k in path]
            out.append(Unit(f"ANNEXE, art. {num}" if annex else num, title, here, first))
            signed = False
        elif ANNEX.match(x) and len(out) > 1:
            annex, signed = x.strip(" .:"), False
            out.append(Unit("Annexe", annex, [annex]))
        elif not annex and (m := DIVISION.match(x)) and len(x) < 160:
            level = m[1].lower()
            if after and len(x) < 25 and not HEADING.match(after) and not DIVISION.match(after):
                x, i = f"{x} : {after}", i + 1
            path = {k: v for k, v in path.items() if RANKS.index(k) < RANKS.index(level)}
            path[level] = x
        elif not signed:
            out[-1].lines.append(x)
            signed = len(out) > 1 and bool(SIGNED.match(x))  # then come the signatories
        i += 1
    return [u for u in out if u.lines or u.num not in ("Préambule", "Annexe")]


def to_articles(tid: str, found: list[Unit], start: str, nota: str = "") -> list[Article]:
    out: list[Article] = []
    seen: dict[str, int] = {}
    sections: dict[tuple[str, ...], str] = {}
    for u, after in zip_longest(found, found[1:]):
        note = nota
        if after and u.num.isdigit() and after.num == str(int(u.num) + 2):
            note = f"{NO_HEADING.format(int(u.num) + 1)}\n{nota}".strip()
        key = "a" + re.sub(r"\W+", "-", u.num).strip("-")
        seen[key] = seen.get(key, 0) + 1
        aid = f"{tid}/{key}" + (f"-n{seen[key]}" if seen[key] > 1 else "")
        path = []
        for d in range(1, len(u.path) + 1):
            chain = tuple(u.path[:d])
            sid = sections.setdefault(chain, f"{tid}/s{len(sections) + 1}")
            path.append(Section(id=sid, title=chain[-1]))
        alineas: list[Alinea] = split_lines(aid, u.lines)
        out.append(
            Article(id_legi=aid, text_id=tid, num=u.num, path=path, etat="VIGUEUR",
                    date_debut=date.fromisoformat(start), date_fin=FOREVER, nota=note,
                    alineas=alineas, links=[], title=u.title)
        )  # fmt: skip
    return out
