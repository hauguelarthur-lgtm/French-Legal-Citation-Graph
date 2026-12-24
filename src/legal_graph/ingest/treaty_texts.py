"""Treaties missing from the consolidated sources, read in two more official collections.

- The United Nations Treaty Series prints the authentic French text of the conventions of the
  International Labour Organization. The files are scans whose own text is poor: the images are
  read again (see `ocr.py`).
- The Official Journal of the European Union prints the Hague conventions the Union joined; the
  Hague Conference itself, two older ones.
- The bill allowing its ratification prints labour convention 190.
"""

import json
import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from lxml import html

from legal_graph.ingest import ocr
from legal_graph.models import Article, Text
from legal_graph.parse.eu import to_lines
from legal_graph.parse.plain import paragraphs, units
from legal_graph.refs.parse import MONTHS, fold

UN = "https://treaties.un.org/doc/Publication/UNTS/Volume%20{0}/volume-{0}-I-{1}-French.pdf"
# Labour convention -> volume and registration number. Checked: the file must name the convention.
LABOUR = {
    1: (38, 584), 3: (38, 586), 6: (38, 589), 9: (38, 592), 13: (38, 596), 16: (38, 599),
    21: (38, 604), 22: (38, 605), 23: (38, 606), 24: (38, 607), 35: (39, 617), 36: (39, 618),
    42: (40, 624), 43: (40, 625),
    52: (40, 631), 55: (40, 633), 56: (40, 634), 62: (40, 637), 63: (40, 638), 68: (264, 3792),
    73: (214, 2901), 74: (94, 1303), 77: (78, 1017), 78: (78, 1018),
    84: (171, 2235), 90: (91, 1239), 92: (160, 2109), 94: (138, 1870), 96: (96, 1340),
    97: (120, 1616), 101: (196, 2624), 106: (325, 4704), 108: (389, 5598), 113: (413, 5950),
    114: (413, 5951), 118: (494, 7238), 124: (614, 8873), 126: (649, 9298), 127: (721, 10355),
    129: (812, 11565), 131: (825, 11821), 134: (859, 12320), 135: (883, 12659),
    137: (976, 14156), 140: (1023, 15032), 145: (1136, 17812), 146: (1138, 17863),
    147: (1259, 20690), 148: (1141, 17906), 149: (1141, 17907), 152: (1260, 20691),
}  # fmt: skip
ALGERIA = (677, 9640)
READ_AGAIN = (
    "Texte issu de la reconnaissance optique, par Tesseract, des pages numérisées du Recueil des "
    "Traités des Nations Unies : une coquille reste possible."
)
VIOLENCE = "https://www.assemblee-nationale.fr/dyn/15/textes/l15b4216_accord-international"
HCCH = "https://www.hcch.net/fr/instruments/conventions/full-text/?cid={}"
# Number on the site of the Hague Conference -> date and title
OLD_HAGUE = {
    84: ("1973-10-02", "Convention de La Haye du 2 octobre 1973 sur la loi applicable à la "
         "responsabilité du fait des produits"),
    87: ("1978-03-14", "Convention de La Haye du 14 mars 1978 sur la loi applicable aux régimes "
         "matrimoniaux"),
}  # fmt: skip
AMENDED = (
    "Rédaction d'origine de 1968. Attention : cet accord a été profondément modifié par les "
    "avenants du 22 décembre 1985, du 28 septembre 1994 et du 11 juillet 2001 ; aucune version "
    "consolidée officielle n'est publiée."
)
# CELEX number of the act that prints it -> date and title
HAGUE = {
    "32009D0397": ("2005-06-30", "Convention de La Haye du 30 juin 2005 sur les accords "
                   "d'élection de for"),
    "32011D0432": ("2007-11-23", "Convention de La Haye du 23 novembre 2007 sur le recouvrement "
                   "international des aliments destinés aux enfants et à d'autres membres de la "
                   "famille"),
    "32009D0941": ("2007-11-23", "Protocole de La Haye du 23 novembre 2007 sur la loi applicable "
                   "aux obligations alimentaires"),
    "22022A0714(01)": ("2019-07-02", "Convention de La Haye du 2 juillet 2019 sur la "
                       "reconnaissance et l'exécution des jugements étrangers en matière civile "
                       "ou commerciale"),
}  # fmt: skip

# running heads ("1949  Nations Unies — Recueil des Traités  63"), and the number at the foot
HEADER = re.compile(r"^\s*(?:\d+\s+)?(?:19\d\d\W+)?(?:United Nations|Nations Unies)\s*[—_-]"
                    r"|Recueil\s+des\s+Traités\W*\d*$|Treaty\s+Series|^ {55,}(?!Art)\S.{0,12}$"
                    r"|^\s*Vol\. ?\d+, ?[I1l]-\d+|^\s*N[°o0«»]s?\.? ?\d{3,5}\s*$")  # fmt: skip
NOTE = re.compile(
    r"^ {1,12}[1-9a*] ?(?:Entrée?s? en|Conformément|Pour la date|Nations Unies|Ibid|Les ratif|Voir"
    r"|Société des Nations|De Martens|Organisation internationale|Pour le texte|Aux termes)"
    r"|^\s+Date d\w{1,2} (?:dépôt|l'enreg)|\.{8}"
)
# "la Constitution 1, …", but not "à l'article 2, …"
NOTE_CALL = re.compile(
    r"(?<=[a-zà-ÿ]{3})(?<!rticle)(?<!rticles)(?<!phe)(?<!phes)(?<!paragraph)(?<!alinéa)"
    r"(?<!alinéas)(?<!annexe)(?<!annexes)(?<!partie)(?<!parties)(?<!chapitre)(?<!titre)"
    r"(?<!section)(?<!sections)(?<!point)(?<!points)(?<!tableau)(?<!numéro)(?<!numéros)(?<!page)"
    r"(?<!volume)(?<!règle)(?<!groupe)(?<!catégorie)(?<!classe) ?\d(?=\s*[,;:.](?:\s|$))"
)
FORMULA = re.compile(
    r"^\s*(?:Le texte qui précède est|Le texte original de la convention fut|"
    r"EN FOI DE QUOI|En foi de quoi)"
)
LONE = re.compile(r"^(\s*)Articl?e?(?:\s*(\S{1,4}?|premier))?\s?[-.;!|]?(?: ?\| ?\w)?$")
# "Article 5. 1. Les gens de mer …", also read "Article IS. 1.", "Article 4 1.", "Article 16, Le"
INLINE = re.compile(
    r"^(\s*)(Article (?:premier|\d+|[I1l][Il1S]?))(?:\s*[.,:]\s+(?=\S)|\s+(?=[1!]\. ))", re.M
)


def vocabulary(texts: Iterable[list[Article]]) -> Counter:
    return Counter(
        w for articles in texts for a in articles for x in a.alineas
        for w in re.findall(r"[a-zà-ÿœ]+", x.text.lower())
    )  # fmt: skip


def rejoin(lines: list[str], known: Counter) -> list[str]:
    """ "mari" + "time" -> "maritime", when only the whole word is known."""
    out: list[str] = []
    for line in lines:
        before = re.search(r"([A-Za-zÀ-ÿœ]+)$", out[-1]) if out else None
        after = re.match(r"\s*([a-zà-ÿœ]+)", line)
        if before and after:
            a, b = before[1].lower(), after[1]
            if known[a + b] >= 2 and (known[a] < 3 or known[b] < 3):
                out[-1] += after[1]
                line = line[after.end() :].lstrip()
                if re.fullmatch(r"[.,;:)]*", line):
                    out[-1] += line
                    continue
                if re.match(r"[.,;:)]", line):
                    mark = re.match(r"[.,;:)]+", line)[0]
                    out[-1] += mark
                    line = line[len(mark) :].lstrip()
        out.append(line)
    return out


def renumber(lines: list[str]) -> list[str]:
    """ "Article là" between 13 and 15 is article 14, misread. The headings are counted, for digits
    are misread too. The count follows the page only where two headings in a row agree."""
    headings = [(i, m) for i, x in enumerate(lines) if (m := LONE.match(x))]
    read = [1 if (m[2] or "").startswith("premi") else int(m[2]) if (m[2] or "").isdigit() else 0
            for _, m in headings]  # fmt: skip
    out = list(lines)
    last = 0
    for k, (i, m) in enumerate(headings):
        n, after = read[k], read[k + 1] if k + 1 < len(read) else 0
        last = n if n and after == n + 1 else last + 1
        out[i] = f"{m[1]}Article {last}"
    return out


def eights(text: str) -> str:
    """A 3 read as 8 is seen when "articles 1, 2, 8 et 4" is out of order, or when the treaty has no
    article 18."""
    last = max((int(n) for n in re.findall(r"^\s*Article (\d+)$", text, re.M)), default=0)

    def ordered(m: re.Match) -> str:
        n = [int(x) for x in re.findall(r"\d+", m[0])]
        better = m[0].replace("8", "3")
        fixed = [int(x) for x in re.findall(r"\d+", better)]
        return better if n != sorted(n) and fixed == sorted(set(fixed)) else m[0]

    def exists(m: re.Match) -> str:
        n, better = int(m[2]), m[2].replace("8", "3")
        return m[1] + better if n > last >= int(better) else m[0]

    text = re.sub(r"\b(?:articles|paragraphes)\s+(?:\d+,\s+)*\d+\s+et\s+\d+", ordered, text)
    return re.sub(r"(l[’']article\s+)(\d+)(?=\s+ci-dessus)", exists, text)


def body(text: str, known: Counter) -> list[str]:
    """The paragraphs of the treaty, without cover, running heads, footnotes and signatures."""
    pages = text.split("\f")
    kept: list[str] = []
    done = False
    for page in pages[1:]:  # the first one is the cover
        lines: list[str] = []
        for line in page.splitlines():
            if NOTE.match(line):
                break
            if HEADER.search(line):
                continue
            if FORMULA.match(line):
                done = True
            elif done and re.match(r"\s*(?:ANNEXE|APPENDICE)\b", line):
                done = False
            if not done:
                lines.append(line.rstrip())
        kept += lines
    joined = INLINE.sub(r"\1\2\n  ", "\n".join(rejoin(kept, known)))
    joined = "\n".join(renumber(joined.split("\n")))
    joined = eights(NOTE_CALL.sub("", joined))
    out = paragraphs(joined)
    item = ""
    for i, x in enumerate(out):  # "a)", then "6)": a misread "b)"
        if item == "a" and re.match(r"6 ?\)", x):
            out[i] = "b" + x[1:]
        if m := re.match(r"([a-z]|\d) ?\)", out[i]):
            item = m[1]
        elif re.match(r"\d+\.|Article", x):
            item = ""
    return out


def _long_date(day: str) -> str:
    month = next(k for k, v in MONTHS.items() if v == int(day[5:7]))
    return f"{int(day[8:]) if day[8:] != '01' else '1er'} {month} {day[:4]}"


def cover(text: str, known: Counter) -> tuple[str, str]:
    """Title and date, from the French half of the first page."""
    first = " ".join(" ".join(rejoin(text.split("\f")[0].splitlines(), known)).split())
    m = re.search(r"\b((?:Convention|Accord)\s(?:(?!Convention \().)*)$", first)
    french = m[1] if m else first
    for k in re.finditer(r"\b(?:Convention|Accord)\b(?=[^.]{0,40}\b(?:tendant|sur|concernant|"
                         r"fixant|pour|relatif|limitant|\(n))", first):  # fmt: skip
        if re.search(r"\b(?:Adoptée?|adoptée?|Signé)\b", first[k.start() :]):
            french = first[k.start() :]
            break
    french = re.split(r"\b(?:Textes? |Enregistrée? )", french)[0]  # another date comes after
    french = re.sub(r"\b[1l](?:er|°\W{0,2}) ?(?=[a-z])", "1 ", french)
    days = re.findall(rf"(\d{{1,2}})\s+({'|'.join(MONTHS)})\s+(\d{{4}})", french, re.I)
    if not days:
        return "", ""
    d, month, year = days[0]
    title = re.split(r",? telle qu'elle|[.,]?\s+(?:Adoptée?|adoptée?|Signée?)\b", french)[0]
    return title, f"{year}-{MONTHS[month.lower()]:02}-{int(d):02}"


def hague_lines(page: bytes) -> list[str]:
    """The paragraphs of a convention on the site of the Hague Conference."""
    main = html.fromstring(page.decode("utf-8")).get_element_by_id("maincontent")
    out: list[str] = []
    for p in main.iter("p"):
        for br in p.iter("br"):
            br.tail = "\n" + (br.tail or "")
        out += [" ".join(x.split()) for x in "".join(p.itertext()).split("\n")]
    out = [re.sub(r"^chapitre", "CHAPITRE", x) for x in out if x]
    return out[next(i for i, x in enumerate(out) if x.startswith("Les Etats signataires")) :]


def french_files(raw: Path) -> dict[str, Path]:
    """The UN files with the French text only: name of the text -> PDF."""
    files = {f"C{n}": x for n, x in LABOUR.items()} | {"algerie": ALGERIA}
    return {k: raw / "un" / f"{volume}-{number}.pdf" for k, (volume, number) in files.items()}


def in_force(register: Path) -> set[int]:
    """Numbers of the labour conventions in force for France, says the foreign ministry."""
    out = set()
    for x in json.loads(register.read_text(encoding="utf-8")):
        m = re.search(r"\btravail\b.{0,40}?n° ?(\d{1,3})\b", x.get("doc_titre") or "", re.I)
        if m and (x.get("mae_vigueur") or "").upper().startswith("EN VIG"):
            out.add(int(m[1]))
    return out


def load(raw: Path, kept: list[tuple[Text, list[Article]]]):
    """(treaties, left out). `kept` are those already read: they are not taken twice."""
    from legal_graph.ingest.treaties import _pdf, alike, make

    found: list[tuple[Text, list[Article]]] = []
    left: list[tuple] = []
    known = vocabulary(a for _, a in kept)
    have = {t.num for t, _ in kept}
    bound = in_force(raw / "mae.json")
    scans = {n: s[:2] for n, s in ocr.SCANS.items()}
    for n, (volume, number) in sorted((LABOUR | scans).items()):
        scan = n in scans
        path = raw / "ocr" / f"C{n}.txt"
        why = ""
        if f"OIT-{n}" in have:
            continue
        if not path.exists():
            why = "scan not read: Tesseract needed"
        elif n not in bound:
            why = "not in force, says the ministry's register"
        else:
            text = ocr.lines_of(path.read_text(encoding="utf-8"), known)
            if n < 145:  # these texts are of 1919-1974: "1985" is a misread 1935
                text = re.sub(r"\b198(?=\d\b)", "193", text)
            title, day = ocr.TITLES.get(n) or cover(text, known)
            said = re.search(r"\((?:n|N)[°o0*]? ?(\d+)\)", title)
            if not day or "travail" not in fold(text[:6000]) or (said and int(said[1]) != n):
                why = "cover not understood"
        if why:
            left.append(("un", str(n), why))
            continue
        same = next((t for t, _ in kept if t.date == day and not t.num
                     and alike(t.title, title) >= 0.5), None)  # fmt: skip
        if same:  # Fedlex gives it without its number
            same.num = f"OIT-{n}"
            continue
        subject = re.sub(r"^Convention\s*(?:\([^)]*\)\s*)?", "", title)
        title = f"Convention internationale du travail n° {n} {subject} du {_long_date(day)}"
        url = (ocr.VOLUME if scan else UN).format(volume, number)
        found.append(make(f"UN-{number}", title, day, url, units(body(text, known)),
                          num=f"OIT-{n}", nota=READ_AGAIN))  # fmt: skip
    path = raw / "an" / "l15b4216.pdf"
    if path.exists() and "OIT-190" not in have:
        title = (
            "Convention internationale du travail n° 190 relative à l'élimination de la violence "
            "et du harcèlement dans le monde du travail du 21 juin 2019"
        )
        found.append(make("AN-l15b4216", title, "2019-06-21", VIOLENCE,
                          units(paragraphs(_pdf(path))), num="OIT-190"))  # fmt: skip
    for cid, (day, title) in OLD_HAGUE.items():
        path = raw / "hcch" / f"{cid}.html"
        if path.exists():
            found.append(make(f"HCCH-{cid}", title, day, HCCH.format(cid),
                              units(hague_lines(path.read_bytes()))))  # fmt: skip
    path = raw / "ocr" / "algerie.txt"
    if path.exists():
        title = (
            "Accord franco-algérien du 27 décembre 1968 relatif à la circulation, à l'emploi et au "
            "séjour en France des ressortissants algériens et de leurs familles"
        )
        found.append(make(f"UN-{ALGERIA[1]}", title, "1968-12-27", UN.format(*ALGERIA),
                          units(body(ocr.lines_of(path.read_text(encoding="utf-8"), known), known)),
                          nota=f"{AMENDED} {READ_AGAIN}"))  # fmt: skip
    for celex, (day, title) in HAGUE.items():
        path = raw / "eu" / f"{celex}.html"
        if not path.exists():
            left.append(("eu", celex, "not downloaded"))
            continue
        lines = [x.text for x in to_lines(path.read_bytes())]
        start = next(
            i for i, x in enumerate(lines)
            if re.match(r"(?:CONVENTION|PROTOCOLE)\b", x) and len(x) < 200
        )  # fmt: skip
        url = f"https://eur-lex.europa.eu/legal-content/FR/TXT/?uri=CELEX:{celex}"
        found.append(make(f"LH-{celex}", title, day, url, units(lines[start + 1 :])))
    return found, left
