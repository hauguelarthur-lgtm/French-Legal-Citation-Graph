"""International treaties that bind France.

There is no single official base with their texts, so several official sources are combined,
each one only for what it does best:

- echr.coe.int: the European Convention on Human Rights and its protocols;
- Fedlex, the Swiss official collection: consolidated French text of the multilateral treaties.
  A treaty is kept only if its official list of parties names France with a date;
- impots.gouv.fr: the tax treaties, amended versions included;
- the United Nations Treaty Series and the Official Journal of the EU: see `treaty_texts`;
- the Journal officiel: the other treaties, in the decrees "portant publication de l'accord…".

The French foreign ministry's register of treaties tells which ones have ended.
"""

import json
import re
import subprocess
from collections import defaultdict
from collections.abc import Iterator
from datetime import date
from pathlib import Path

from lxml import etree, html

from legal_graph.ingest import treaty_texts
from legal_graph.models import Article, Text
from legal_graph.parse.alineas import iter_lines
from legal_graph.parse.articles import PARSER, clean, parse_text
from legal_graph.parse.plain import Unit, paragraphs, to_articles, units
from legal_graph.refs.parse import MONTHS, fold

AKN = "{http://docs.oasis-open.org/legaldocml/ns/akn/3.0}"
DAY = rf"(\d{{1,2}})(?:\s?er)?\s+({'|'.join(MONTHS)})\s+(\d{{4}})"
NATURES = (
    ("AVENANT", r"avenant|protocole (?:additionnel|modifi)|amendement"),
    ("PROTOCOLE", r"protocole"),
    ("CONVENTION", r"convention|trait[ée]|charte|pacte|statuts?|constitution"),
    ("ACCORD", r""),
)
SWISS = re.compile(r"suisse|confédération helv|conseil fédéral|liechtenstein", re.I)
GENERIC = set(
    "convention accord protocole traite avenant entre avec pour dans relatif relative relatifs "
    "relatives concernant portant gouvernement republique francaise france signe signee signes "
    "fait faite ensemble annexe annexes lettres echange echanges forme deux sous international "
    "internationale additionnel paris decret publication".split()
)


def iso(day: str, month: str, year: str) -> str:
    return f"{year}-{MONTHS[month.lower()]:02}-{int(day):02}"


def nature(title: str) -> str:
    start = fold(title)[:60]
    return next(n for n, p in NATURES if re.match(fold(p), start))


def key_words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", fold(title))} - GENERIC - set(map(fold, MONTHS))


def alike(a: str, b: str) -> float:
    x, y = key_words(a), key_words(b)
    return len(x & y) / min(len(x), len(y)) if x and y else 0.0


def wording(articles: list[Article]) -> set[tuple[str, ...]]:
    """Every run of four words."""
    text = " ".join(x.text for a in articles for x in a.alineas)
    words = re.findall(r"[a-z0-9]+", fold(text))
    return set(zip(words, words[1:], words[2:], words[3:], strict=False))


def _ordinal(day: str) -> int:
    return date.fromisoformat(day).toordinal()


class Consolidated:
    """The treaties already taken from a consolidated source, to recognise them in the Journal
    officiel. One source may give the day of adoption and the other the day France signed, so the
    texts are compared: the same treaty shares at least 68 % of its wording, and the closest
    different ones (terrorist bombings, terrorist financing) 58 %. Tax treaties all follow one
    model, so they must also name the same country."""

    def __init__(self, kept: list[tuple[Text, list[Article]]]):
        self.kept = [(t, a, key_words(t.title)) for t, a in kept]
        self.words: dict[str, set] = {}

    def same_as(self, text: Text, articles: list[Article]) -> Text | None:
        mine, words = key_words(text.title), None
        for t, a, title in self.kept:
            if abs(_ordinal(t.date) - _ordinal(text.date)) > 800:
                continue
            tax = t.id.startswith("FISC-")
            if tax:
                country = [x[:5] for x in t.id.split("-")[1].split("_") if len(x) > 3]
                named = country and all(re.search(rf"\b{c}", fold(text.title)) for c in country)
                if not named or text.nature == "AVENANT":
                    continue
            elif min(len(mine), len(title)) > 1:  # "Accord de Paris" says nothing
                if len(mine & title) < 2 or alike(t.title, text.title) < 0.5:
                    continue
            words = words or wording(articles)
            other = self.words.setdefault(t.id, wording(a) if t.id not in self.words else set())
            common = len(words & other)
            enough = (0.8, 0.8) if tax else (0.65, 0.5)
            if common >= enough[0] * len(words) and common >= enough[1] * len(other):
                return t
        return None


def make(tid: str, title: str, day: str, url: str, found: list[Unit], num: str = "",
         nota: str = "") -> tuple[Text, list[Article]]:  # fmt: skip
    title = clean(title).rstrip(". ")
    short = title if len(title) <= 110 else re.sub(r"\s\S*$", "", title[:107]) + "…"
    text = Text(id=tid, nature=nature(title), num=num, date=day, nor="", short=short, title=title,
                source="TREATY", version=url)  # fmt: skip
    return text, to_articles(tid, found, day, nota)


# --- European Convention on Human Rights --------------------------------------------------------

ECHR_URL = "https://www.echr.coe.int/documents/d/echr/convention_fra"
# France has not signed Protocol 12, which the Court prints with the others.
ECHR_PARTS = [
    (r"Convention de sauvegarde", "CEDH", "1950-11-04",
     "Convention de sauvegarde des droits de l'homme et des libertés fondamentales (Convention "
     "européenne des droits de l'homme)"),
    (r"Protocole additionnel", "CEDH-P1", "1952-03-20", "Protocole additionnel (n° 1)"),
    (r"Protocole n° 4\b", "CEDH-P4", "1963-09-16", "Protocole n° 4"),
    (r"Protocole n° 6\b", "CEDH-P6", "1983-04-28", "Protocole n° 6"),
    (r"Protocole n° 7\b", "CEDH-P7", "1984-11-22", "Protocole n° 7"),
    (r"Protocole n° 12\b", "", "", ""),
    (r"Protocole n° 13\b", "CEDH-P13", "2002-05-03", "Protocole n° 13"),
    (r"Protocole n° 16\b", "CEDH-P16", "2013-10-02", "Protocole n° 16"),
]  # fmt: skip


def _pdf(path: Path, *options: str) -> str:
    done = subprocess.run(["pdftotext", "-layout", *options, str(path), "-"], capture_output=True)
    return done.stdout.decode("utf-8", "replace")


def echr(path: Path) -> Iterator[tuple[Text, list[Article]]]:
    """The booklet prints two pages side by side."""
    text = ""
    info = subprocess.run(["pdfinfo", str(path)], capture_output=True).stdout.decode()
    for page in range(1, int(re.search(r"Pages:\s+(\d+)", info)[1]) + 1):
        for x in (0, 298):
            text += _pdf(path, "-f", str(page), "-l", str(page), "-x", str(x), "-y", "0",
                         "-W", "298", "-H", "420")  # fmt: skip
    text = text[list(re.finditer(r"Protocole n° 16\s*\.{3}.*", text))[-1].end() :]  # the contents
    starts = []
    for pattern, *rest in ECHR_PARTS:
        m = re.compile(rf"^\s*{pattern}", re.M).search(text, starts[-1][1] if starts else 0)
        starts.append((m.start(), m.end(), rest))
    for i, (_, end, (tid, day, title)) in enumerate(starts):
        if not tid:
            continue
        part = text[end : starts[i + 1][0] if i + 1 < len(starts) else None]
        if tid != "CEDH":
            title += (
                " à la Convention de sauvegarde des droits de l'homme et des libertés fondamentales"
            )
        yield make(tid, title, day, ECHR_URL, units(paragraphs(part)))


# --- Fedlex -------------------------------------------------------------------------------------


def _bare(root: etree._Element) -> None:
    """Take out the footnotes, which are Swiss."""
    for note in list(root.iter(AKN + "authorialNote")):
        parent, before = note.getparent(), note.getprevious()
        tail = note.tail or ""
        if before is not None:
            before.tail = (before.tail or "") + tail
        else:
            parent.text = (parent.text or "") + tail
        parent.remove(note)


def _words(el: etree._Element | None) -> str:
    return clean(" ".join(el.itertext())) if el is not None else ""


def binds_france(root: etree._Element) -> bool:
    """Whether the table of parties has a line "France | 23 juin 1954 | 21 septembre 1954"."""
    for row in root.iter(AKN + "tr"):
        cells = [_words(c) for c in row]
        if cells and re.match(r"France(?:\s?[a-z*]{1,3})*$", cells[0]):
            if re.search(rf"\d\s+(?:{'|'.join(MONTHS)})|{'|'.join(MONTHS)}", " ".join(cells[1:])):
                return True
    # Some lists give only a year, or put two countries on a line. Budgets are full of numbers.
    if "ERIC" in _words(root.find(f".//{AKN}docTitle")):
        return False  # research consortia: their members are institutes
    for row in root.iter(AKN + "tr"):
        cells = [c for c in map(_words, row) if c]
        others = [c for c in cells if not re.fullmatch(r"France(?:\s[a-z*]{1,3})*", c)]
        if len(cells) == len(others) + 1 and others and all(map(PARTY.fullmatch, others)):
            return True
    return False


# another country, a year, or "6 déc."
PARTY = re.compile(r"[A-ZÉÎ][^\d:]{2,45}|1[89]\d\d|20\d\d|\d{1,2}(?:er)?\s[a-zéû]{3,5}\.?")

# "Voir le champ d'application de la Conv. du 12 août 1949 pour l'amélioration… (RS 0.518.12)"
SAME_PARTIES = re.compile(
    r"Voir le champ d.application (?:de la conv|du trait)[^()]{0,200}\(?\s?RS\s(0\.[\d.]+\d)", re.I
)


def bound_with(path: Path, root: etree._Element) -> bool:
    """Whether the list of parties is the one printed with another treaty, which binds France."""
    if m := SAME_PARTIES.search(_words(root)):
        other = path.with_name(f"{m[1]}.xml")
        return other.exists() and binds_france(etree.parse(str(other), PARSER).getroot())
    return False


BLOCK = {AKN + t for t in ("p", "item", "tr", "listIntroduction", "listWrapUp", "blockList",
                           "paragraph", "content", "heading", "block")}  # fmt: skip
# "Champ d'application", "Réserves et déclarations": lists added by the Swiss publisher
EDITORIAL = re.compile(
    r"champ d.application(?: \w+)? le \d|r[ée]serves et|d[ée]clarations? et|[ée]tats parties", re.I
)


def _akn_lines(el: etree._Element) -> list[str]:
    out: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        line = clean("".join(buf))
        buf.clear()
        if line and not re.fullmatch(r"\W*", line):
            if out and re.fullmatch(r"\(?\w{1,5}[.)°]?|[–—-]", out[-1]):
                out[-1] += " " + line  # a number alone on its line belongs to what follows
            else:
                out.append(line)

    def walk(x: etree._Element) -> None:
        if not isinstance(x.tag, str):
            return
        block = x.tag in BLOCK
        if block:
            flush()
        if x.tag == AKN + "num":
            flush()
        buf.append(x.text or "")
        for child in x:
            walk(child)
            if child.tag == AKN + "num":
                buf.append(" ")
            if child.tag == AKN + "td":
                buf.append(" | ")
            buf.append(child.tail or "")
        if block:
            flush()

    walk(el)
    flush()
    return [x.strip(" |") for x in out if x.strip(" |")]


def _fedlex_units(root: etree._Element) -> list[Unit]:
    out: list[Unit] = []
    if (preamble := root.find(f".//{AKN}preamble")) is not None:
        out.append(Unit("Préambule", lines=_akn_lines(preamble)))
    seen: set[str] = set()

    def walk(el: etree._Element, path: list[str], annex: bool) -> None:
        for x in el:
            if not isinstance(x.tag, str):
                continue
            tag = etree.QName(x).localname
            if tag == "article":
                num = re.sub(r"^\s*Art(?:icle|\.)?\s*", "", _words(x.find(AKN + "num")), flags=re.I)
                num = re.sub(r"(?<=\d)\s?er\b", "", num).strip(" .")
                num = "1" if num.lower() == "premier" else re.sub(r"(?<=\d)(?=[a-z])", " ", num)
                title = _words(x.find(AKN + "heading"))
                body = [c for c in x if c.tag not in (AKN + "num", AKN + "heading")]
                lines = [line for c in body for line in _akn_lines(c)]
                if not num:
                    continue
                again = annex or num in seen
                seen.add(num)
                out.append(Unit(f"ANNEXE, art. {num}" if again else num, title, path, lines))
                continue
            head = " ".join(filter(None, (_words(x.find(AKN + t)) for t in ("num", "heading"))))
            if EDITORIAL.search(head[:80]) or tag in ("signature", "conclusions"):
                continue
            if tag in ("part", "title", "chapter", "section", "subsection", "level",
                       "proviso",
                       "transitional", "disposition", "hcontainer", "body",
                       "mainBody"):  # fmt: skip
                inside = annex or bool(re.match(r"annexe|appendice|protocole", head, re.I))
                below = path + [head[:200]] if head else path
                if inside and next(x.iter(AKN + "article"), None) is None:
                    body = [c for c in x if c.tag not in (AKN + "num", AKN + "heading")]
                    lines = [line for c in body for line in _akn_lines(c)]
                    if lines:
                        out.append(Unit("Annexe", head[:200], below, lines[:1000]))
                else:
                    walk(x, below, inside)

    if (body := root.find(f".//{AKN}body")) is not None:
        walk(body, [], False)
    if len(out) <= 1 and body is not None:
        out = [Unit("Texte", lines=_akn_lines(body)[:1500])]
    return [u for u in out if u.lines]


def fedlex(path: Path) -> tuple[Text, list[Article]] | None:
    root = etree.parse(str(path), PARSER).getroot()
    if not binds_france(root) and not bound_with(path, root):
        return None
    _bare(root)
    title = _words(root.find(f".//{AKN}docTitle"))
    preface = _words(root.find(f".//{AKN}preface"))
    dates = {d.get("name", ""): d.get("date", "") for d in root.iter(AKN + "FRBRdate")}
    day = dates.get("jolux:dateDocument", "")
    if not title or not day or SWISS.search(title):
        return None
    title = re.sub(rf"\s*(?:du\s+)?{DAY}", "", title, flags=re.I)
    title = re.sub(r"\b[nN]\s?[°o]\s*(?=\d)", "n° ", title)
    made = rf"\b(?:Conclue?|Adoptée?|Signée?|Faite?)\s+(?:à|au)\s+([^,\d]+?)\s+le\s+{DAY}"
    if m := re.search(made, preface, re.I):
        title += f", faite à {m[1]} le {int(m[2])} {m[3]} {m[4]}"
    else:
        month = next(k for k, v in MONTHS.items() if v == int(day[5:7]))
        title += f" du {int(day[8:])} {month} {day[:4]}"
    labour = re.search(r"^Convention (?:internationale )?n° (\d+)", title)
    if labour and "organisation internationale du travail" not in fold(" ".join(root.itertext())):
        labour = None
    url = re.sub(r"/(?:fr/)?xml$", "/fr", root.findtext(f".//{AKN}x") or "")
    source = next((x.get("value", "") for x in root.iter(AKN + "FRBRuri")), url)
    found = _fedlex_units(root)
    if not found:
        return None
    return make(f"RS-{path.stem}", title, day, source.replace("fedlex.data", "www.fedlex"), found,
                num=f"OIT-{labour[1]}" if labour else "")  # fmt: skip


# --- tax treaties -------------------------------------------------------------------------------

TAX = "https://www.impots.gouv.fr/les-conventions-internationales"
MERGED = (
    "Version consolidée par l'administration fiscale pour faciliter la lecture : les textes "
    "d'origine et la convention multilatérale font seuls foi."
)


NOT_A_TREATY = re.compile(
    r"non entr|ex-URSS|vue d'ensemble|travailleurs|notice|t[ée]l[ée]travail|arr[êe]t", re.I
)


def tax_list(index: Path) -> list[tuple[str, str, str]]:
    """(file, label, URL) of the treaties in force, one version of each."""
    page = html.fromstring(index.read_text(encoding="utf-8", errors="replace"))
    best: dict[tuple[str, str], tuple[int, str, str, str]] = {}
    for a in page.iter("a"):
        url = a.get("href") or ""
        label = clean("".join(a.itertext()))
        if "10_conventions/" not in url or not url.endswith(".pdf"):
            continue
        label = re.sub(r"\s*PDF\s+–.*$", "", label)
        if NOT_A_TREATY.search(label):
            continue
        file = url.split("10_conventions/")[1].replace("/", "__")
        country = file.split("__")[0]
        merged = "multilatérale" in label
        kind = nature(re.sub(r"^version consolidée de (?:la |l')", "", label, flags=re.I))
        subject = fold(label.split(" - ", 1)[1])[:20] if " - " in label else ""
        topic = "succession" if "succ" in fold(label) or "deces" in fold(label) else "revenu"
        slot = (country, topic if kind == "CONVENTION" and (merged or "impot" in subject or not
                subject or topic == "succession") else file)  # fmt: skip
        full = url if url.startswith("http") else "https://www.impots.gouv.fr" + url
        if slot not in best or merged > best[slot][0]:
            best[slot] = (merged, file, label, full)
    return [(f, label, u) for _, f, label, u in best.values()]


def tax(folder: Path, file: str, label: str, url: str) -> tuple[Text, list[Article]] | None:
    text = _pdf(folder / file)
    merged = "multilatérale" in label
    if merged and (m := re.search(r"^\s*Version consolidée de l", text, re.M)):
        text = text[m.start() :]
    lines = paragraphs(text)
    if sum(map(len, lines)) < 2000:
        return None  # a scan without text
    head = " ".join(lines[:40])
    said = (
        re.search(rf"\bsignée?s?\s+[àa]u?\s+[^,;()]{{2,40}}?,?\s+le\s+{DAY}", head, re.I)
        or re.search(rf"\bdu\s+{DAY}", label, re.I)
        or re.search(rf"\b(?:du|le)\s+{DAY}", head, re.I)
        or re.search(rf"^\s*Fait à\s[^,\n]{{2,40}},?\s+le\s+{DAY}", text, re.M)
    )
    if not said:
        return None
    day = iso(*said.groups()[-3:])
    title = re.sub(r"^Version consolidée de (?:la |l')", "", label, flags=re.I)
    title = re.sub(r"\s*modifiée par la convention multilatérale", "", title)
    title = f"{title[0].upper()}{title[1:]}"
    title = re.sub(r"^Convention(?! fiscale)", "Convention fiscale", title)
    if not re.search(DAY, title, re.I):
        title += f" du {int(day[8:])} {said.groups()[-2].lower()} {day[:4]}"
    slug = re.sub(r"\W+", "-", file.rsplit(".", 1)[0].split("__")[-1])[:60].strip("-")
    return make(f"FISC-{file.split('__')[0]}-{slug}", title, day, url, units(lines),
                nota=MERGED if merged else "")  # fmt: skip


# --- Journal officiel ---------------------------------------------------------------------------

PUBLISHES = re.compile(
    r"portant publication (?:de la |de l['’]|du |des |d['’]un[e]? )(?P<what>.+)$", re.I
)
UNSURE = (
    "État en vigueur non confirmé : traité absent du registre du ministère des affaires étrangères."
)
NO_DATE = "Date de signature non indiquée : la date retenue est celle du décret de publication."


class Register:
    """The treaties listed by the foreign ministry, found by date of signature and subject."""

    def __init__(self, path: Path, ref: str):
        self.ref = ref
        self.by_day: dict[str, list[dict]] = defaultdict(list)
        self.by_issue: dict[str, list[dict]] = defaultdict(list)  # day of the Journal officiel
        for x in json.loads(path.read_text(encoding="utf-8")):
            self.by_day[x.get("doc_dat_edit") or ""].append(x)
            if m := re.match(r"(\d\d)-(\d\d)-(\d{4})", x.get("mae_date_decr_jo") or ""):
                self.by_issue[f"{m[3]}-{m[2]}-{m[1]}"].append(x)

    def status(self, day: str, title: str, issue: str = "") -> str:
        """ "in force", "ended" or "unknown". Some dates of signature are wrong in the register,
        so the issue of the Journal officiel is tried too."""
        for entries in (self.by_day.get(day, []), self.by_issue.get(issue, [])):
            near = [(alike(title, x.get("doc_titre") or ""), i) for i, x in enumerate(entries)]
            if near and max(near)[0] >= 0.5:
                return self._status(entries[max(near)[1]])
        return "unknown"

    def _status(self, x: dict) -> str:
        if (x.get("mae_vigueur") or "").upper().startswith(("EN VIG", "PART")):
            return "in force"
        # For multilateral treaties the register gives wrong end dates (chemical weapons: 1996).
        if x.get("mae_type1") == "BILATERAL" and x.get("mae_vigueur"):
            return "ended"
        ended = x.get("mae_date_denonc") or ""
        if m := re.match(r"(\d\d)-(\d\d)-(\d{4})", ended):
            ended = f"{m[3]}-{m[2]}-{m[1]}"
        return "ended" if ended and ended <= self.ref else "unknown"


def decrees(path: Path) -> dict[str, list[tuple[str, bytes]]]:
    """Articles of the publishing decrees, by decree. See `open_data.treaty_decrees`."""
    out: dict[str, list[tuple[str, bytes]]] = defaultdict(list)
    with path.open(encoding="utf-8") as f:
        for line in f:
            cid, name, xml = json.loads(line)
            out[cid].append((name, xml.encode()))
    return out


def _article_id(name: str) -> str:
    return name.rsplit("/", 1)[-1].removesuffix(".xml")


PIECE = re.compile(r"art(?:icle|\.)\s*(premier|\d+|[ivxl]+\b)", re.I)
FORMAL = re.compile(r"exécution du présent décret|sera publiée? au Journal officiel", re.I)


def in_order(pieces: list[tuple[str, list[str]]], order: dict[str, int]) -> list[str]:
    """Old decrees do not have their articles in the order of the file names, and the order given
    by the Journal officiel is wrong when there are chapters. Keep the one where numbers run."""
    keys = {}
    for name, lines in pieces:
        found = [m[1].lower() for x in lines if (m := PIECE.match(x))]
        first = next(
            (1 if n == "premier" else int(n) for n in found if n.isdigit() or n == "premier"), 0
        )
        last = re.match(r"\(\d\)|annexe", lines[0], re.I)  # footnotes of the decree, annexes
        keys[name] = 10_000 if last else first

    def disorder(some: list[tuple[str, list[str]]]) -> int:
        numbers = [keys[name] for name, _ in some if keys[name]]
        return sum(a > b for a, b in zip(numbers, numbers[1:], strict=False))

    choices = [sorted(pieces, key=lambda p: p[0])]
    if all(_article_id(name) in order for name, _ in pieces):
        choices.append(sorted(pieces, key=lambda p: order[_article_id(p[0])]))
    numbers = [k for k in keys.values() if 0 < k < 10_000]
    if len(numbers) == len(set(numbers)):
        choices.append(sorted(choices[0], key=lambda p: keys[p[0]]))
    return [line for _, lines in min(choices, key=disorder) for line in lines]


def published(cid: str, files: list[tuple[str, bytes]], ref: str, register: Register, order=None):
    """Return (treaty or None, reason why not)."""
    pieces: list[tuple[str, list[str]]] = []
    text, issue, said = None, "", ""
    for name, xml in files:
        root = etree.fromstring(xml, PARSER)
        if text is None:
            text = parse_text(root, ref)
            issue = root.find("CONTEXTE/TEXTE").get("date_publi", "")
        content = root.find("BLOC_TEXTUEL/CONTENU")
        num = clean(root.findtext("META/META_SPEC/META_ARTICLE/NUM"))
        if content is not None and len(all_of := clean(" ".join(content.itertext()))) < 1500:
            if re.match(r"1(?:er)?$", num) or re.match(r"art(?:icle|\.)\s*1er", all_of, re.I):
                said = said or all_of
        if content is not None and not re.match(r"\d", num):  # articles 1 and 2 are the decree's
            lines = list(iter_lines(content))
            if lines and not (sum(map(len, lines)) < 1000 and FORMAL.search(" ".join(lines))):
                pieces.append((name, lines))
    body = in_order(pieces, order or {}) if pieces else []
    if not text or not (m := PUBLISHES.search(text.title)):
        return None, "title not understood"
    if sum(map(len, body)) < 600:
        return None, "text not in the Journal officiel file"
    title = re.sub(r"\s*\(\d\)\s*$", "", m["what"])
    days = re.findall(DAY, title, re.I) or re.findall(rf"Fait [àa][^.]{{0,60}}?{DAY}",
                                                      "\n".join(body), re.I)  # fmt: skip
    if not days:  # "Article 1er. - La convention n° 158…, adoptée à Genève le 22 juin 1982"
        days = re.findall(
            rf"\b(?:adopt|sign|fait|conclu)[ée]*s?\s+[^;()]{{0,60}}?{DAY}", said, re.I
        )
    nota = ""
    if (
        not days and text.nature == "DECRET" and nature(title) != "ACCORD"
    ):  # amendments decided by a commission
        d = text.date
        days = [(d[8:], next(k for k, v in MONTHS.items() if v == int(d[5:7])), d[:4])]
        nota = NO_DATE
    if not days:
        return None, "date of signature not found"
    signed = re.search(rf"\b(?:sign|fait|adopt|conclu)[ée]*s?\s+[^;()]{{0,60}}?{DAY}", title, re.I)
    day = iso(*(signed.groups() if signed else days[0]))
    if day > text.date:
        return None, "date of signature not found"
    status = register.status(day, title, issue)
    if status == "ended":
        return None, "ended, says the ministry's register"
    title = title[0].upper() + title[1:].rstrip(". ")
    if not nota and not re.search(DAY, title, re.I):
        month = next(k for k, v in MONTHS.items() if v == int(day[5:7]))
        title += f" du {int(day[8:])} {month} {day[:4]}"
    if status == "unknown":
        nota = f"{UNSURE} {nota}".strip()
    labour = re.search(
        r"\bconvention(?: (?:de l['’]organisation )?internationale du travail)? n° (\d+)\b",
        title,
        re.I,
    )
    if labour and "travail" not in fold(f"{title} {said}"):
        labour = None
    url = f"https://www.legifrance.gouv.fr/jorf/id/{cid}"
    return make(f"TR-{cid}", title, day, url, units(body), nota=nota,
                num=f"OIT-{labour[1]}" if labour else ""), ""  # fmt: skip


# --- all together -------------------------------------------------------------------------------


def _one(job: tuple):
    kind, *args = job
    try:
        if kind == "echr":
            return kind, list(echr(*args)), "", str(args[0].name)
        found = fedlex(*args) if kind == "fedlex" else tax(*args)
        why = (
            ""
            if found
            else ("France not listed as a party" if kind == "fedlex" else "scan or no date")
        )
        return (
            kind,
            [found] if found else [],
            why,
            str(args[0].name if kind == "fedlex" else args[1]),
        )
    except Exception as e:  # one bad file must not stop the build, but it is reported
        return kind, [], f"{type(e).__name__}: {e}", str(args[-1])


def load(raw: Path, ref: str, pool) -> tuple[list[tuple[Text, list[Article]]], list[tuple]]:
    """Every treaty in force, and what was left out: (kind, name, reason)."""
    jobs: list[tuple] = [("echr", raw / "echr.pdf")]
    jobs += [("fedlex", p) for p in sorted((raw / "fedlex").glob("*.xml"))]
    jobs += [("tax", raw / "tax", *x) for x in tax_list(raw / "tax" / "index.html")]
    kept: list[tuple[Text, list[Article]]] = []
    left: list[tuple] = []
    for kind, found, why, name in pool.imap(_one, jobs, chunksize=4):
        if kind == "fedlex" and any(t.id.startswith("RS-0.101") for t, _ in found):
            if found[0][0].id.count(".") <= 2 and "sauvegarde" in fold(found[0][0].title):
                continue  # the Court's own edition of the Convention is used
        kept += found
        if why:
            left.append((kind, name, why))
    more, missing = treaty_texts.load(raw, kept)
    kept += more
    left += missing
    known: dict[str, list[str]] = defaultdict(list)
    for t, _ in kept:
        if not t.id.startswith("HCCH-"):  # The Hague signed two conventions that day: compare texts
            known[t.date].append(t.title)
    consolidated = Consolidated(kept)
    register = Register(raw / "mae.json", ref)
    order = json.loads((raw / "order.json").read_text(encoding="utf-8"))
    for cid, files in decrees(raw / "decrees.jsonl").items():
        found, why = published(cid, files, ref, register, order)
        if found and any(alike(found[0].title, x) >= 0.5 for x in known[found[0].date]):
            found, why = None, "already taken from a consolidated source"
        elif found and (same := consolidated.same_as(*found)):
            if found[0].date != same.date:  # it is cited by either day
                same.subjects = f"{same.subjects} date:{found[0].date}".strip()
            found, why = None, "already taken from a consolidated source"
        if found:
            kept.append(found)
        else:
            left.append(("jorf", cid, why))
    return kept, left
