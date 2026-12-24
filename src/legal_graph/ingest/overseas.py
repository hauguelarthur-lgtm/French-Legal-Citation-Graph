"""Codes of New Caledonia and French Polynesia, from PDFs downloaded by hand.

Their official sites (Juridoc, Lexpol) do not allow automated downloads, and Légifrance does not
have these codes. The files are read from `data/manually downloaded/nc` and `…/pf`. A file is used
only if it is laid out like an export of one of the two sites; the others are reported.
"""

import re
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from legal_graph.models import Article, Section, Text
from legal_graph.parse.eu import split as split_lines
from legal_graph.parse.plain import FOREVER
from legal_graph.refs.parse import LATIN, MONTHS, canon, fold

FOLDER = "manually downloaded"
PLACES = {"NC": "Nouvelle-Calédonie", "PF": "Polynésie française"}
SITES = {"NC": "https://juridoc.gouv.nc/", "PF": "https://lexpol.cloud.pf/"}
DAY = rf"(\d{{1,2}})(?:er)?\s+({'|'.join(MONTHS)})\s+(\d{{4}})"

NUM = (
    r"(?P<num>(?:[A-Z][A-Za-z]{0,2}\.?\s?)?\d+(?:er\b)?(?:[-./]\d+|-[A-Z]\b)*"
    rf"(?:\s{LATIN}(?:-\d+)*)?(?:\s[A-Z]\b)?)"
)
# "Article Lp. 111-1", "Article 2- Définition", "Article 111-3- . - Principes généraux"
NC_ARTICLE = re.compile(rf"Article {NUM}(?:\s?-\s+(?:\.\s-\s)?(?P<title>\S.*))?$")
# "Art. LP. 110-3", "Art. D. 135-1.- Des objectifs", "Article 1er - Définition"
PF_ARTICLE = re.compile(
    rf"(?:Art\.|Article)\s?{NUM}\s*(?:\.?\s?[-–—]\s?(?P<title>\S.*)|\.)?(?P<note>\s\d{{1,2}})?$"
)
UNMARKED = re.compile(rf"(Art\. {NUM}) (?=[A-ZÉÈÀ][a-zé]+ [a-zéû]+$)")  # "Art. A. 647-12 Le fût"
FRONT = re.compile(r"(?P<num>Préambule|Observations préliminaires)$")
MADE_BY = re.compile(r"\s*Rédaction issue de\s+(.*)$")
RANKS = ["partie", "livre", "titre", "sous-titre", "chapitre", "section", "sous-section",
         "paragraphe", "sous-paragraphe"]  # fmt: skip
_RANK = "|".join(sorted(RANKS, key=len, reverse=True))
HEADING = re.compile(
    rf"(?:(?P<level>{_RANK})\s+(?:[IVX]+(?:er)?|\d+(?:er|ère)?|premier|première|deuxième"
    r"|unique|préliminaire|liminaire|législative|réglementaire|lois?\s+du\s+pays|délibérations?"
    r"|délibérative|arrêtés?)(?:\s(?:bis|ter|quater))?(?=\s*[-–—:.]|$)"
    r"|(?:première|deuxième|troisième|quatrième|1re|1ère|2e|3e)\s+(?P<level2>partie|sous-section))",
    re.I,
)
ITEM = re.compile(r"(?:\(?\d{1,3}\s?[.)°]|[a-zA-Z]{1,2}[.)]|[IVX]{1,5}\s?[-–.)]|[-–—•▪■►])\s?\S")
LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl", "\u00ad": "", "’": "'"}
REPEALED = re.compile(
    r"\W*(?:article\s+)?(?:(?:abrogé|supprimé)e?s?(?: et réservée?s?)?|néant|non applicables?)\W*$",
    re.I,
)
# "Annexe 1 - Tarif des douanes", "ANNEXES": what follows no longer belongs to the last article
ANNEX = re.compile(
    r"(?P<num>(?:ANNEXES?|Annexes?)(?:\s+(?:n\s?°\s?)?(?:\d+|[IVX]+|[A-Z])(?:-\d+)*\b)?"
    r"(?:\s\([Aa]rticle [^)]*\)(?:\s\(\d+\))?)?)\s*(?:[-–:.]+\s*(?P<title>\S.*)?)?$"
)
MAX_ANNEX = 1500  # alinéas: beyond that, it is a table (the customs tariff has 12,000 lines)
CUT = "Annexe reproduite en partie seulement : ses {} premières lignes sur {}."


@dataclass
class Unit:
    num: str
    title: str = ""
    made_by: str = ""  # the act that gave the article its present wording
    path: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


@dataclass
class Code:
    text: Text
    place: str
    articles: list[Article]
    problems: list[str]


def pdf_text(path: Path) -> str:
    if path.suffix.lower() == ".doc":
        with tempfile.TemporaryDirectory() as tmp:
            profile = f"-env:UserInstallation=file://{tmp}/profile"
            command = ["soffice", "--headless", profile, "--outdir", tmp]
            command += ["--convert-to", "txt:Text (encoded):UTF8", str(path)]
            subprocess.run(command, capture_output=True, timeout=120, check=True)
            text = next(Path(tmp).glob("*.txt")).read_text(encoding="utf-8-sig")
    else:
        done = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True)
        text = done.stdout.decode("utf-8", "replace")
    for a, b in LIGATURES.items():
        text = text.replace(a, b)
    return text


def _join(a: str, b: str) -> str:
    """These sites break lines after a hyphen or an apostrophe, and never inside a word."""
    return a + b if a.endswith(("-", "'")) and not a.endswith(" -") else f"{a} {b}"


def _key(s: str) -> str:
    return re.sub(r"\W", "", fold(s))


# --- New Caledonia (Juridoc) --------------------------------------------------------------------

NC_FOOT = re.compile(r"^.* · Mis à jour le \d")


def nc_lines(raw: str) -> list[str]:
    """The lines without footers. The last line of a page is printed again on the next page."""
    out: list[str] = []
    for page in raw.split("\f"):
        lines = page.splitlines()
        foot = [i for i, x in enumerate(lines) if NC_FOOT.match(x)]
        if foot:
            del lines[foot[-1] :]
        ends = [i for i, x in enumerate(out) if x.strip()][-2:]
        for i in ends:
            again = [" ".join(x.split()) for x in out[i:] if x.strip()]
            if again == [" ".join(x.split()) for x in lines if x.strip()][: len(again)]:
                del out[i:]
                break
        out += [TURN, *lines]
    return out


TURN = "\f"  # where a page ended


def read_nc(raw: str) -> tuple[str, str, list[Unit]]:
    """Return (title, day of the update, articles). Blank lines separate the alinéas."""
    updated = re.search(rf"Mis à jour le {DAY}", raw)
    foot = re.search(r"^(Code .+?|Ancien code .+?) · Mis à jour", raw, re.M | re.I)
    if "NOUVELLE-CALÉDONIE" not in raw[:300] or not updated or not foot:
        raise ValueError("not an export of Juridoc")
    name = ""
    for x in raw[: updated.start()].splitlines()[1:]:
        name = _join(name, x.strip()) if x.strip() else name
    lines = nc_lines(raw)
    first = next(i for i, x in enumerate(lines) if NC_ARTICLE.match(x.strip()))
    contents = _contents(lines[:first], r"$^")
    # the headings just above the first article belong to the body, not to the table of contents
    while first and not lines[first - 1].strip().startswith("Sommaire") and first > 1:
        first -= 1
        if lines[first] == TURN or not (lines[first].strip() or lines[first - 1].strip()):
            break
    return name.strip(), _iso(updated), _units(_nc_blocks(lines[first:]), NC_ARTICLE, contents)


def _nc_blocks(lines: list[str]) -> list[str]:
    out: list[str] = []
    gap, turned = True, False
    for line in lines:
        if line == TURN:
            turned = True
            continue
        x = " ".join(line.split())
        if not x:
            gap = True
            continue
        same = turned and out and not re.search(r"[.;:]$", out[-1]) and x[0].islower()
        turned = False
        starts = NC_ARTICLE.match(x) or HEADING.match(x) or ITEM.match(x) or ANNEX.match(x)
        after = out and (NC_ARTICLE.match(out[-1]))
        if not out or starts or after or (gap and not same):
            out.append(x)
        else:
            out[-1] = _join(out[-1], x)
        gap = False
    return out


# --- French Polynesia (Lexpol) ------------------------------------------------------------------

PF_EDGE = re.compile(
    r"\s*Page LEXPOL \d+ sur \d+|\s*Secrétariat général du gouvernement de la Polynésie française"
    r"|.*, Version en vigueur au \d\d/\d\d/\d{4} - |.*, version du \d\d/\d\d/\d{4}\s+Page"
    r"|\s{30,}(?:Page|(?:Page )?\d+/\d+)\s*$|\s*Source : lexpol\.cloud\.pf"
    # the list of all the acts that changed the code, at its end
    r"|\s*Voir toutes les modifications dans le temps|.*, JOPF n\s?° .* à la page \d+\s*$"
)
WITH_RANGE = re.compile(r"\s*\(\s*(?:Préambule|Annexe|Art).*$", re.S)


def read_pf(raw: str) -> tuple[str, str, list[Unit], str]:
    """Return (title, day of the version, articles, web address)."""
    day = re.search(r"Version en vigueur au (\d\d)/(\d\d)/(\d{4})", raw[:3000])
    url = re.search(r"https://lexpol\.cloud\.pf/\S+", raw[:3000])
    if not day or not url:
        raise ValueError("not an export of Lexpol")
    name = " ".join(raw[url.end() : day.start()].split())
    lines = [x for x in raw.replace("\f", "\n").splitlines() if not PF_EDGE.match(x)]
    last = max(i for i, x in enumerate(lines) if x.strip().startswith("►"))
    contents = _contents(lines[: last + 4], WITH_RANGE)
    first = next(i for i in range(last + 1, len(lines)) if not lines[i].strip())
    blocks = _pf_blocks(lines[first:], contents)
    return name, f"{day[3]}-{day[2]}-{day[1]}", _units(blocks, PF_ARTICLE, contents), url[0]


def _contents(lines: list[str], tail) -> set[str]:
    """The headings announced by the table of contents, to recognise those without a number."""
    entries: list[str] = []
    for line in lines:
        x = " ".join(line.split())
        if not x or x == "Sommaire":
            continue
        if x.startswith("►") or HEADING.match(x) or not entries:
            entries.append(x.strip("► "))
        else:
            entries[-1] = _join(entries[-1], x)
    return {k for e in entries if (k := _key(re.sub(tail, "", e))) and len(k) > 5}


def _pf_blocks(lines: list[str], contents: set[str]) -> list[str]:
    """Alinéas are not separated by blank lines here: a line that could have taken the next word
    ends one, as does a full stop before a capital letter or a list item."""
    out: list[str] = []
    room = 0  # what was left on the previous line
    centred: list[str] = []
    left = 0  # where the heading being read starts
    widths = Counter(len(x.rstrip()) for x in lines if len(x) - len(x.lstrip()) < 2)
    long = [n for n, k in widths.items() for _ in range(k) if n > 60]
    margin = sorted(long)[int(len(long) * 0.85)] if long else 110

    def close() -> None:
        if centred:
            out.append(" ".join(centred))
            centred.clear()

    fresh = True
    for line in lines:
        x = UNMARKED.sub(r"\1 - ", " ".join(line.split()))
        if not x:
            close()
            continue
        indent = len(line) - len(line.lstrip())
        if (indent >= 2 and "  " not in line.strip()) and (
            HEADING.match(x)
            or (centred and indent >= left // 2)
            or _key(x) in contents
            or MADE_BY.match(x)
            or ANNEX.match(x)
        ):  # a centred heading, on one or several lines
            if HEADING.match(x) and centred:
                close()
            if not MADE_BY.match(x):
                left = left if centred else indent
                centred.append(x)
            else:
                close()
            fresh = True
            continue
        close()
        bare = MADE_BY.sub("", x)
        head = (PF_ARTICLE.match(bare) or ANNEX.match(bare) or FRONT.match(bare)) and indent < 2
        word = len(x.split()[0])
        ended = bool(out) and re.search(r"[.;:»]$", out[-1]) is not None
        if head or fresh or ITEM.match(x) or room > word + 12:
            out.append(x)
        elif ended and x[0].isupper():
            out.append(x)
        else:
            out[-1] = _join(out[-1], x)
        fresh = bool(head)
        room = margin - len(line.rstrip())
        if head and MADE_BY.search(x) and not re.search(r"\d{4}$", x):
            fresh = False  # "Rédaction issue de Arrêté n° 1843 CM du 15 / décembre 2003"
            room = 0
    close()
    return out


# --- both ---------------------------------------------------------------------------------------


def _iso(m: re.Match) -> str:
    return f"{m[3]}-{MONTHS[m[2].lower()]:02}-{int(m[1]):02}"


def _units(blocks: list[str], article: re.Pattern, contents: set[str]) -> list[Unit]:
    out: list[Unit] = []
    path: dict[str, str] = {}
    annex = False
    seen: set[str] = set()
    for x in blocks:
        made = MADE_BY.search(x)
        bare = MADE_BY.sub("", x)
        head = article.match(bare)
        if not head and article is PF_ARTICLE and FRONT.match(bare) and made:
            out.append(Unit(bare, "", made[1]))
        elif head and annex and head["num"][0].isdigit():
            out[-1].lines.append(bare)  # an annex has articles of its own
        elif head and head["title"] and canon(head["num"]) in seen and article is NC_ARTICLE:
            out[-1].lines.append(x)  # an article of another text, quoted as a source
        elif head:
            annex = False
            seen.add(canon(head["num"]))
            u = Unit(head["num"].strip(" ."), (head["title"] or "").strip(" .-"),
                     made[1] if made else "", list(path.values()))  # fmt: skip
            if (
                out
                and out[-1].num == u.num
                and (
                    not out[-1].lines or (len(out[-1].lines) == 1 and out[-1].lines[0][0].islower())
                )
            ):
                out.pop()  # announced at the foot of a page, printed again on the next one
            out.append(u)
        elif out and (m := ANNEX.match(bare)):
            annex = True
            path = {}
            listed = next((x for x in reversed(out) if x.num.startswith("Annexe")
                           and canon(x.num) == canon("Annexe" + m["num"][6:])), None)  # fmt: skip
            u = Unit("Annexe" + m["num"][6:].removeprefix("S").removeprefix("s"),
                     (m["title"] or "").strip(), made[1] if made else "")  # fmt: skip
            if (
                listed
                and not listed.lines
                and (
                    not u.title or not listed.title or _key(u.title)[:12] == _key(listed.title)[:12]
                )
            ):
                # first announced in a list, printed further on
                u.title, u.made_by = listed.title or u.title, listed.made_by or u.made_by
                out.remove(listed)
            out.append(u)
        elif m := HEADING.match(x):
            # "Chapitre II du titre…" at the start of a sentence is no heading
            if len(x) > 40 and _key(x) not in contents and re.search(r"[.;]$", x):
                if out:
                    out[-1].lines.append(x)
                continue
            level = (m["level"] or m["level2"]).lower()
            path = {k: v for k, v in path.items() if RANKS.index(k) < RANKS.index(level)}
            path[level] = x
        elif _key(x) in contents or re.fullmatch(r"(?:Titre|Chapitre|Section) abrogée?", x, re.I):
            continue  # a heading without a number
        elif made and made.start() == 0:
            if annex and not out[-1].lines:
                out[-1].made_by = made[1]
            continue  # the act that last changed a heading
        elif made and annex and not out[-1].lines:  # the title of an annex, on two lines
            out[-1].title, out[-1].made_by = _join(out[-1].title, bare), made[1]
        elif out:
            out[-1].lines.append(x)
    return out


def read_word(raw: str) -> tuple[str, str, list[Unit]]:
    """The two consolidations published by the Polynesian government as Word files."""
    updated = re.search(rf"Mis à jour au {DAY}", raw, re.I)
    if not updated or "Polynésie française" not in raw:
        raise ValueError("not a consolidation of the Polynesian government")
    name = next(x.strip() for x in raw.splitlines() if x.strip().startswith("CODE"))
    lines = [" ".join(x.split()) for x in raw.splitlines() if x.strip()]
    # the table of contents gives page numbers after a tab
    toc = [i for i, x in enumerate(raw.splitlines()) if re.search(r"\S\t+\d+\s*$", x)]
    if toc:
        lines = [" ".join(x.split()) for x in raw.splitlines()[toc[-1] + 1 :] if x.strip()]
    split: list[str] = []
    for x in lines:  # "Art. L. 11-2.— (Loi n° 93-1…) Comme il est dit…"
        if m := re.match(
            r"Art\.\s?([A-Z])[.,]?\s?(\d+)[-.](\d+(?:-\d+)*)\b[\s.]*(\(.*?\))?[\s.—–-]*", x
        ):
            split.append(f"Art. {m[1]}. {m[2]}-{m[3]}")
            x = f"{m[4] or ''} {x[m.end() :]}".strip()
        if x and not re.fullmatch(r"\d{1,2}", x):
            split.append(x)
    return name, _iso(updated), _units(split, PF_ARTICLE, set())


def _later(made_by: str, ref: str) -> bool:
    m = re.search(DAY, made_by)
    return bool(m) and _iso(m) > ref


def read(path: Path, place: str, ref: str) -> Code:
    raw = pdf_text(path)
    url, warning = SITES[place], ""
    if place == "NC":
        name, day, found = read_nc(raw)
        warning = f"Version consolidée publiée par Juridoc, mise à jour le {_french(day)}."
    elif path.suffix.lower() == ".doc":
        name, day, found = read_word(raw)
        name = f"{name[0]}{name[1:].lower()}"
        warning = (
            f"Consolidation du gouvernement de la Polynésie française mise à jour au {_french(day)}"
            " seulement, sans valeur officielle : à vérifier."
        )
    else:
        name, day, found, url = read_pf(raw)
        name = f"{name[0]}{name[1:].lower()}" if name.isupper() else name
        warning = f"Version consolidée publiée par Lexpol, en vigueur au {_french(day)}."
    name = re.sub(r"polynésie française|polynesie francaise", PLACES["PF"], name, flags=re.I)
    for plain, right in (("procedure", "procédure"), ("utilite", "utilité"),
                         ("applicable a la", "applicable à la")):  # fmt: skip
        name = name.replace(plain, right)
    if place == "PF" and "polyn" not in fold(name):
        name += f" ({PLACES[place]})"
    tid = f"{place}-{re.sub(r'[^a-z0-9]+', '-', fold(name)).strip('-')}"
    text = Text(id=tid, nature="CODE", num="", date="", nor="", short="", title=name,
                source="LOCAL", version=url, role=place)  # fmt: skip
    articles, problems = _articles(tid, found, day, warning, ref)
    return Code(text, place, articles, problems)


def _french(day: str) -> str:
    y, m, d = day.split("-")
    return f"{int(d)} {next(k for k, v in MONTHS.items() if v == int(m))} {y}"


def _articles(
    tid: str, found: list[Unit], day: str, warning: str, ref: str
) -> tuple[list[Article], list[str]]:
    out: list[Article] = []
    problems: list[str] = []
    sections: dict[tuple[str, ...], str] = {}
    seen: Counter = Counter()
    used: set[str] = set()
    for u in found:
        # Nothing under the number, or "Abrogé" and then only what is left of the next heading.
        if not u.lines or REPEALED.match(u.lines[0]):
            problems.append(f"{u.num}: {'repealed' if u.lines else 'empty'}")
            continue
        seen[canon(u.num)] += 1
        n = seen[canon(u.num)]
        # the traffic code has both an "R. 171/4" and an "R. 171-4"
        slug = re.sub(r"[^A-Za-z0-9_]+", "-", u.num.replace("/", "_")).strip("-")
        aid = f"{tid}/a{slug}"
        while aid in used:
            aid += f"-n{n}"
        used.add(aid)
        path = []
        for d in range(1, len(u.path) + 1):
            chain = tuple(u.path[:d])
            sid = sections.setdefault(chain, f"{tid}/s{len(sections) + 1}")
            path.append(Section(id=sid, title=chain[-1]))
        nota = [warning]
        if len(u.lines) > MAX_ANNEX and u.num.startswith("Annexe"):
            nota.append(CUT.format(MAX_ANNEX, len(u.lines)))
            problems.append(f"{u.num}: shortened from {len(u.lines)} lines")
            u.lines = u.lines[:MAX_ANNEX]
        if u.made_by:
            nota.append(f"Rédaction issue de {u.made_by}.")
        if _later(u.made_by, ref):
            nota.append(
                f"Attention : rédaction postérieure au {_french(ref)}, date de référence. "
                "Le texte applicable à cette date pouvait être différent."
            )
            problems.append(f"{u.num}: worded after the reference date")
        made = re.search(DAY, u.made_by)
        start = min(_iso(made) if made else day, ref)
        out.append(
            Article(id_legi=aid, text_id=tid, num=u.num, path=path, etat="VIGUEUR",
                    date_debut=date.fromisoformat(start), date_fin=FOREVER, nota="\n".join(nota),
                    alineas=split_lines(aid, u.lines), links=[], title=u.title)
        )  # fmt: skip
    problems += [f"{k}: number used {n} times" for k, n in seen.items() if n > 1]
    return out, problems


def files(data: Path) -> list[tuple[Path, str]]:
    return [
        (p, place)
        for place in PLACES
        for p in sorted((data / FOLDER / place.lower()).glob("*"))
        if p.suffix.lower() in (".pdf", ".doc")
    ]


def try_read(job: tuple[Path, str, str]) -> Code | tuple[str, str]:
    path, place, ref = job
    try:
        return read(path, place, ref)
    except Exception as e:  # not one of these codes: reported, never guessed
        return path.name, str(e) or type(e).__name__
