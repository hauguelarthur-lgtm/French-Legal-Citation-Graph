"""Read the scans of the UN Treaty Series with Tesseract.

The PDFs of the UN contain a text already, but it has lost its hyphens, often its accents, and some
of its digits. It is only used as a second reading, to check the numbers.

Optional: without Tesseract these texts are simply left out. The text read is kept beside the
sources (`treaties/ocr`), so the import itself does not need the program.
"""

import os
import re
import shutil
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

from legal_graph.refs.parse import MONTHS

VOLUME = "https://treaties.un.org/doc/Publication/UNTS/Volume%20{0}/v{0}.pdf"
MODEL = "https://github.com/tesseract-ocr/tessdata_best/raw/main/fra.traineddata"
# Labour convention -> volume, registration number, cover page, last page of the French text.
# The French text is on every other page after the cover, facing the English one.
SCANS = {
    8: (38, 591, 131, 137), 12: (38, 595, 177, 183), 17: (38, 600, 241, 251),
    37: (39, 619, 219, 239), 38: (39, 620, 243, 263), 45: (40, 627, 73, 79),
    49: (40, 629, 107, 115), 53: (40, 632, 163, 173), 69: (164, 2157, 45, 53),
    71: (442, 6352, 249, 261), 82: (218, 2961, 361, 385), 85: (214, 2898, 47, 59),
    95: (138, 1871, 235, 253), 99: (172, 2244, 179, 191), 125: (684, 9728, 95, 111),
}  # fmt: skip
TITLES = {
    77: ("Convention concernant l'examen médical d'aptitude à l'emploi dans l'industrie des "
         "enfants et des adolescents", "1946-10-09"),
    97: ("Convention concernant les travailleurs migrants (revisée en 1949)", "1949-07-01"),
    8: ("Convention concernant l'indemnité de chômage en cas de perte par naufrage", "1920-07-09"),
    12: ("Convention concernant la réparation des accidents du travail dans l'agriculture",
         "1921-11-12"),
    17: ("Convention concernant la réparation des accidents du travail", "1925-06-10"),
    37: ("Convention concernant l'assurance-invalidité obligatoire des salariés des entreprises "
         "industrielles et commerciales, des professions libérales, ainsi que des travailleurs à "
         "domicile et des gens de maison", "1933-06-29"),
    38: ("Convention concernant l'assurance-invalidité obligatoire des salariés des entreprises "
         "agricoles", "1933-06-29"),
    45: ("Convention concernant l'emploi des femmes aux travaux souterrains dans les mines de "
         "toutes catégories", "1935-06-21"),
    49: ("Convention concernant la réduction de la durée du travail dans les verreries à "
         "bouteilles", "1935-06-25"),
    53: ("Convention concernant le minimum de capacité professionnelle des capitaines et "
         "officiers de la marine marchande", "1936-10-24"),
    69: ("Convention concernant le diplôme de capacité professionnelle des cuisiniers de navires",
         "1946-06-27"),
    71: ("Convention concernant les pensions des gens de mer", "1946-06-28"),
    82: ("Convention concernant la politique sociale dans les territoires non métropolitains",
         "1947-07-11"),
    85: ("Convention concernant l'inspection du travail dans les territoires non métropolitains",
         "1947-07-11"),
    95: ("Convention concernant la protection du salaire", "1949-07-01"),
    99: ("Convention concernant les méthodes de fixation des salaires minima dans l'agriculture",
         "1951-06-28"),
    125: ("Convention concernant les brevets de capacité des pêcheurs", "1966-06-21"),
}  # fmt: skip
# The standard French model takes 3 for 8 in the old volumes. The accurate one does not at 450 dpi.
DPI = 450


def program() -> str | None:
    """Tesseract: the one named by $TESSERACT, or the one installed."""
    return os.environ.get("TESSERACT") or shutil.which("tesseract")


def read_page(pdf: Path, page: int, model: Path) -> str:
    image = subprocess.run(
        ["pdftoppm", "-r", str(DPI), "-gray", "-f", str(page), "-l", str(page), str(pdf)],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    done = subprocess.run(
        [program(), "-", "-", "-l", model.stem, "--psm", "4", "--tessdata-dir", str(model.parent)],
        input=image, capture_output=True, check=True, env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )  # fmt: skip
    text = done.stdout.decode().replace("\f", "")
    other = subprocess.run(
        ["pdftotext", "-layout", "-f", str(page), "-l", str(page), str(pdf), "-"],
        capture_output=True, check=True,
    ).stdout.decode()  # fmt: skip
    return second_reader(text, other)


def second_reader(text: str, other: str) -> str:
    """Correct the numbers with the text already in the PDF, read by another program.

    Tesseract may take a 3 for an 8, never the reverse: 3 wins. It may also read the call of a
    footnote as one more digit ("l'article 8" and note 3 -> 83): the shorter number wins.
    """
    number = re.compile(r"(?<!\w)\d{1,5}(?!\w)")
    a, b = list(number.finditer(text)), [m[0] for m in number.finditer(other)]
    out, last = [], 0
    for op, i, j, k, m in SequenceMatcher(None, [x[0] for x in a], b, False).get_opcodes():
        if op != "replace" or j - i != m - k:
            continue
        for x, y in zip(a[i:j], b[k:m], strict=True):
            new = x[0]
            if len(new) == len(y):
                if all(p == q or (p, q) == ("8", "3") for p, q in zip(new, y, strict=True)):
                    new = y
            elif len(y) == len(new) - 1 and len(new) != 4:
                if any(new[:n] + new[n + 1 :] == y for n in range(len(new))):
                    new = y
            out += [text[last : x.start()], new]
            last = x.end()
    return "".join([*out, text[last:]])


# Letters that look alike in a worn print: read -> printed
ALIKE = [("c", "e"), ("e", "c"), ("m", "in"), ("in", "m"), ("n", "u"), ("u", "n"), ("rn", "m"),
         ("m", "rn"), ("l", "i"), ("i", "l"), ("t", "l"), ("l", "t"), ("n", "ri"), ("m", "ni"),
         ("ni", "m"), ("iu", "u"), ("mi", "m"), ("li", "h"), ("cl", "ch"), ("h", "l"), ("h", "li"),
         ("g", "q")]  # fmt: skip


def respell(text: str, known: Counter) -> str:
    """ "mtéressées" -> "intéressées": an unknown word, one look-alike away from one known word."""

    def fix(m: re.Match) -> str:
        w = m[0].lower()
        near = {
            w[:i] + b + w[i + len(a) :]
            for a, b in ALIKE for i in range(len(w)) if w.startswith(a, i)
        }  # fmt: skip
        best = sorted(near, key=lambda x: -known[x])[:2]
        if not best or known[best[0]] < max(2, 2000 * known[w]):
            return m[0]
        if len(best) > 1 and known[best[1]] * 20 > known[best[0]]:
            return m[0]
        new = best[0]
        return new.capitalize() if m[0][0].isupper() else new

    return re.sub(r"(?<![\w'’-])[A-Za-zÀ-ÿ]?[a-zà-ÿ]+(?![\w-])", fix, text)


# "N° 1871", "Vol. 138-16" at the foot of a page, and specks
FOOT = re.compile(r"\W*(?:(?:N\W{0,2}[a-zº]?|Vol)\W{1,3})?\d{3,4}(?:\s?-\s?\d+)?\W*$|\W*\w?\W*$")
# A footnote, whose number was read as another sign: "! Conformément à l'article 19, …"
NOTE = re.compile(
    r"^[\W_]{0,3}(?:[1-9?!*°l}\\]\W{0,3}(?=Conformément|Voir|Nations Unies|Pour l"
    r"|Société des Nations|Entrée? en|Les ratifications d)"
    r"|[\W_]{0,6}(?=Pour la date d.entrée en vigueur))", re.M,
)  # fmt: skip
YEAR = re.compile(r"\s*(?:1[89]|20)\d\d\W?\s*$")  # right under a line: the end of its date
GARBLED = re.compile(r"^(\s*)[|1lIiïìí]{1,3}([).]) ")
ROMAN = ["i", "ii", "iii"]


def marks(text: str) -> str:
    """Specks before a paragraph, "3," for "3.", and signs read for its letter or number: after
    "e)", "£)" is "f)"; after paragraph 4, "&." is "5."."""
    out, letter, number = [], "", 0
    for line in text.split("\n"):
        line = re.sub(r"^(?:[“”.,:;_] ?\(? ?)+(?=\S)", "", line)
        line = re.sub(r"^(\d{1,2}), (?=[A-ZÀ-Ý])", r"\1. ", line)
        if letter and re.match(r"[^\w\s«(—/!-]g?\) ", line):
            line = f"{chr(ord(letter) + 1)}{line[line.index(')') :]}"
        elif letter == "a" and re.match(r"[4-6]\) ", line):
            line = f"b{line[1:]}"
        elif not letter and re.match(r"@\) ", line):
            line = f"a{line[1:]}"
        elif re.match(r"(?:[Ii!]?[Il1]|[^\w\s«(—-]l?)\. (?=[A-ZÀ-Ý])", line) and (
            number == 0 or line[0] == "&"
        ):
            line = f"{number + 1}{line[line.index('.') :]}"
        if m := re.match(r"(\d{1,2})\. |Article\b", line):
            letter, number = "", int(m[1] or 0)
        elif re.match(r"[A-D]\. ", line):
            letter, number = "", 0
        elif (m := re.match(r"([a-y])\) ", line)) and (m[1] != "i" or letter == "h"):
            letter = m[1]
        out.append(line)
    return "\n".join(out)


def points(text: str) -> str:
    """Restore "i)", "ii)" and "1.", which look alike once scanned: "|)", "1)", "l."."""
    out, count, letter, upper, sub = [], 0, "", False, False
    number = 0
    for line in text.split("\n"):
        if number in (2, 4):  # after paragraph 2 comes 3, not 8; after 4, not "b."
            line = re.sub(r"^(\s*)[8b]\. ", rf"\g<1>{number + 1}. ", line)
        if x := re.match(r"\s*(?:(\d+)\. |Article)", line):
            number = int(x[1] or 0)
        m = GARBLED.match(line)
        if m and m[2] == ")":
            capital = line[m.end() :][:1].isupper()
            ninth = letter == "h" and (capital == upper) and (count == 0 or sub != upper)
            if ninth and (count or line[m.end() :][:3].lower() in ("l'e", "l’e", "les")):
                line, letter, count = f"{m[1]}i) {line[m.end() :]}", "i", 0
            elif count < 3:
                count, sub = count + 1, capital
                line = f"{m[1]}{ROMAN[count - 1]}) {line[m.end() :]}"
        elif m and m[2] == "." and re.match(r"\s*[lI|]\.", line):
            line, count = f"{m[1]}1. {line[m.end() :]}", 0
        elif x := re.match(r"\s*(?:([a-hj-z])\)|\d+\.|Article)\s*(.?)", line):
            letter, upper, count = x[1] or "", x[2].isupper(), 0
        out.append(line)
    return re.sub(r"(paragraphe|article) [|l\]](?=[ .,;])", r"\1 1", "\n".join(out))


def unbroken(text: str, known: Counter) -> str:
    """Put together the words cut at the end of a line, keeping the hyphen of "assurance-vie"."""

    def join(m: re.Match) -> str:
        a, b = m[1].lower(), m[2].lower()
        real = not known[a + b] and known[a] >= 3 and known[b] >= 3
        return f"{m[1]}{'-' if real else ''}{m[2]}{m[3]}\n"

    return re.sub(r"([A-Za-zÀ-ÿ]+)-\n([A-Za-zÀ-ÿ]+)([,;:.]?) ?", join, text)


def lines_of(text: str, known: Counter) -> str:
    """The text of a scan, laid out like that of the other PDFs: indented, notes included."""
    text = re.sub(r"\b1\W{1,3}(?=\s*(?:" + "|".join(MONTHS) + r")\b)", "1er", text)
    text = re.sub(r"[‘\"]|(?<=CONVENTION)\s?[!:?1’]", "", text)
    text = re.sub(rf"\b({'|'.join(MONTHS)})\s*\n\s*(?=\d{{4}}\b)", r"\1 ", text)
    lines = text.split("\n")
    text = "\n".join(
        re.sub(r"^\| |\s\|$", "", x)
        for before, x in zip(["", *lines], lines, strict=False)
        if not x.strip() or not FOOT.match(x) or (before.strip() and YEAR.match(x))
    )
    text = re.sub(r"^&\)", "b)", NOTE.sub("1 ", text), flags=re.M)
    text = re.sub(r"^(?:Arhcle|[ÀÁÂ]r[tl]icle)\b", "Article", text, flags=re.M)
    text = re.sub(r"^(Article \d+\. )[!Il]\. ", r"\g<1>1. ", text, flags=re.M)
    text = re.sub(r"\bartiele(?=s? )", "article", text)
    text = re.sub(r"(?<=article )IO\b", "10", text)
    text = re.sub(
        r"(?<=\bparagraphe )[I|l](?= )|(?<=\bparagraphe 1)!", lambda m: "1" * (m[0] != "!"), text
    )
    text = marks(points(respell(unbroken(text, known), known)))
    return "\n".join(f"  {x}" if x.strip() else "" for x in text.split("\n"))


def page_count(pdf: Path) -> int:
    out = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True, check=True).stdout
    return int(out.split("Pages:")[1].split()[0])


def read_scans(folder: Path, model: Path, french: dict[str, Path], threads: int = 6) -> int:
    """Read what has not been read yet. `folder` is that of the treaties.

    `french` are the files of the UN with the French text only: name -> PDF."""
    jobs = {
        f"C{n}": (folder / "un" / f"v{v}.pdf", [first, *range(first + 2, last + 1, 2)])
        for n, (v, _, first, last) in SCANS.items()
    }
    jobs |= {k: (p, list(range(1, page_count(p) + 1))) for k, p in french.items() if p.exists()}
    out = folder / "ocr"
    out.mkdir(exist_ok=True)
    todo = {k: j for k, j in jobs.items() if j[0].exists() and not (out / f"{k}.txt").exists()}
    with ThreadPoolExecutor(threads) as pool:
        pages = {
            k: [pool.submit(read_page, pdf, p, model) for p in numbers]
            for k, (pdf, numbers) in todo.items()
        }
        for k, found in pages.items():
            text = "\f".join(x.result() for x in found)
            (out / f"{k}.txt").write_text(text, encoding="utf-8")
    return len(todo)
