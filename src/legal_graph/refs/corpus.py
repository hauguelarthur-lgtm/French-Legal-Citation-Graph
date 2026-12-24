"""Look up texts, articles, alinéas and sections of the corpus.

Loaded once, then shared with the worker processes. Anything specific to one text (number index,
article order, section tree) is built the first time that text is needed.
"""

import re
import sqlite3
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from legal_graph.refs.parse import LATIN, LEVELS, ORDINALS, Selector, canon, fold, numeral

UNITS = "bis ter quater quinquies sexies septies octies nonies decies".split()
PREFIXES = dict(un=1, duo=2, ter=3, quater=4, quin=5, sex=6, sept=7, octo=8, novo=9)
TENS = dict(
    decies=10, vicies=20, tricies=30, quadragies=40, quinquagies=50, sexagies=60, septuagies=70
)
TOKEN = re.compile(rf"\d+|{LATIN}|[A-Z]+", re.I)


@dataclass(frozen=True, slots=True)
class Art:
    id: str
    text: str
    num: str
    section: str | None


@dataclass(frozen=True, slots=True)
class Sec:
    id: str
    parent: str | None
    title: str
    level: str | None
    number: str | None


@dataclass(frozen=True, slots=True)
class TextInfo:
    id: str
    nature: str
    label: str
    title: str
    in_force: bool
    source: str = "LEGI"
    role: str = ""


def latin_rank(word: str) -> int:
    word = word.lower()
    if word in UNITS:
        return UNITS.index(word) + 2
    ten = next(t for t in TENS if word.endswith(t))
    return TENS[ten] + PREFIXES.get(word.removesuffix(ten), 0)


def order_key(num: str) -> tuple | None:
    """Natural order: 373-2-9 < 373-3, 39 < 39 A < 39 bis < 39 bis A < 40.

    The first two elements name the series (annexes, L., R.…): only articles of the same series
    can be compared. None if the number has no order ("Annexe", "unique").
    """
    m = re.match(
        r"\s*(annexe\b.*?\bart\.?\s*)?(?:article\s+)?(?:(L\.?O|LP|DEL|P[NS]|AN|[LRDA])[.\s*]*)?(?=\d)",
        num,
        re.I,
    )
    if not m:
        return None
    rest = re.sub(r"(?<=\d)\s?er\b", "", num[m.end() :])
    tokens = []
    for t in TOKEN.findall(rest):
        if t.isdigit():
            tokens.append((1, int(t), ""))
        elif re.fullmatch(LATIN, t, re.I):
            tokens.append((3, latin_rank(t), ""))
        else:
            tokens.append((2, 0, t.upper()))
    # R. and D. articles are interleaved in one series, and so are L. and LO.
    series = (m[2] or "").upper().replace(".", "")
    return bool(m[1]), {"D": "R", "LO": "L"}.get(series, series), tuple(tokens)


TITLE = re.compile(
    rf"({'|'.join(sorted(LEVELS, key=len, reverse=True))})\s+"
    r"((?-i:[IVX]+)(?:er)?|\d+(?:er)?|unique|préliminaire)((?:\s(?:bis|ter|quater))?)\b",
    re.I,
)


LEGISLATIVE = ("partie", "legislative")
PART = re.compile(
    rf"(?:({'|'.join(ORDINALS)})\s+partie|partie\s+(législative|réglementaire))\b", re.I
)


def read_title(title: str) -> tuple[str | None, str | None]:
    """ "Chapitre Ier bis : …" -> ("chapitre", "1 bis")."""
    if m := PART.match(title):
        return "partie", str(ORDINALS[m[1].lower()]) if m[1] else fold(m[2])
    m = TITLE.match(title)
    return (m[1].lower(), numeral(m[2] + m[3])) if m else (None, None)


def text_group(nature: str) -> str:
    """LOI, LOI_ORGANIQUE, LOI_CONSTIT… are all cited as "loi"."""
    if nature == "DECRET_LOI":
        return "DECRET"
    return "LOI" if nature.startswith("LOI") else nature


# How each kind of text is cited. People write "accord" for a convention, and the reverse.
_TREATY = ("CONVENTION", "ACCORD", "PROTOCOLE", "TRAITE", "ARRANGEMENT")
KINDS = {"TREATY": _TREATY, "KALI": ("CONVENTION", "ACCORD"), "CIRCULAIRE": ("CIRCULAIRE",)}
NOT_CITED = {"ARRETE_EXTENSION", "ACTE_COLLECTIF", "AVENANT_COLLECTIF"}
COMMON = set(
    "conve accor proto trait aveno relat conce entre signe faite fait gouve repub franc natio "
    "inter inter colle ensem annex dans avec pour cette celle leurs leur sont etre vigue arran "
    "circu portant porta europ".split()
)


def subject(s: str) -> set[str]:
    """The significant words of a title, cut to five letters: "franco-algérien" ~ "Algérie"."""
    return {w[:5] for w in re.findall(r"[a-z]{4,}", fold(s))} - COMMON


class Corpus:
    def __init__(self, db: sqlite3.Connection, articles: bool = True):
        self.db = db
        self.texts: dict[str, TextInfo] = {}
        self.by_ref: dict[str, list[str]] = defaultdict(list)  # "LOI:65-557", "LOI:1965-07-10"
        eu_acts: list[tuple[str, str]] = []
        for i, nature, num, day, short, title, current, source, role, subjects in db.execute(
            "SELECT id, nature, num, date, short, title, in_force, source, role, subjects FROM text"
        ):
            label = title if nature == "CODE" else (short or title[:100])
            self.texts[i] = TextInfo(i, nature, label.rstrip(". "), title, bool(current),
                                     source, role)  # fmt: skip
            group = text_group(nature)
            if nature == "CONSTITUTION":
                self.by_ref["CONSTITUTION"].append(i)
            if source in ("TREATY", "KALI", "CIRCULAIRE"):
                # adopted on one day, signed by France on another
                days = {day, *re.findall(r"date:(\S+)", subjects or "")}
                for g in KINDS[source] if nature not in NOT_CITED else ():
                    for d in days:
                        self.by_ref[f"{g}:{d}"].append(i)
                if num.startswith("OIT-"):
                    self.by_ref[f"CONVENTION:{num}"].append(i)
                if i.startswith("CEDH"):
                    self.by_ref[i].append(i)
                continue
            for key in {num, day} - {"", None}:
                self.by_ref[f"{group}:{key}"].append(i)
            if source == "EU" and "/" in num:
                eu_acts.append((i, group))
        self._eu_aliases(eu_acts)
        self.articles: dict[str, Art] = {}
        self.of_text: dict[str, list[Art]] = defaultdict(list)
        if not articles:  # enough to identify laws by number or date
            return
        for row in db.execute("SELECT id_legi, text_id, num, section_id FROM article"):
            a = self.articles[row[0]] = Art(*row)
            self.of_text[a.text].append(a)
        self.section_rows: dict[str, list[tuple]] = defaultdict(list)
        self.parent: dict[str, str | None] = {}
        for i, text, parent, title in db.execute(
            "SELECT id, text_id, parent_id, title FROM section"
        ):
            self.section_rows[text].append((i, parent, title))
            self.parent[i] = parent

    def _eu_aliases(self, acts: list[tuple[str, str]]) -> None:
        """EU numbers are often written with another year format or the wrong way round:
        "n° 679/2016", "2013/575", "93/13" or "1993/13". Official spellings keep priority."""
        official = {k for k, v in self.by_ref.items() if v}
        for celex, group in acts:
            year, n = celex[1:5], str(int(celex[6:10]))
            spellings = {f"{year}/{n}", f"{n}/{year}"}
            if year < "2000":
                spellings |= {f"{year[2:]}/{n}", f"{n}/{year[2:]}"}
            spellings |= {s.replace("/", "-") for s in spellings}  # "(C.E.E.) n° 857-84"
            for s in spellings:
                if (key := f"{group}:{s}") not in official:
                    self.by_ref[key].append(celex)

    # --- texts ------------------------------------------------------------------------------

    def find_text(self, key: str, tail: str, hints: set[str]) -> tuple[str | None, str]:
        """Identify a law, decree or arrêté. Return (text ID or None, how or why not).

        Many arrêtés share a date, so the title is compared with the words that follow the
        reference; `hints` are the texts the official links of the source article point to.
        """
        found = self.by_ref.get(key, [])
        if key.split(":")[0] in (*_TREATY, "CIRCULAIRE") and re.search(r":\d{4}-", key):
            return self._find_act(found, tail, hints)
        if key == "CONSTITUTION" or not re.search(r":\d{4}-\d\d-\d\d$", key):
            current = [t for t in found if self.texts[t].in_force]
            pool = current or found
            if key == "CONSTITUTION":  # those of 1848 and 1946 still have articles in force
                pool = [t for t in pool if "1958" in self.texts[t].title]
            hinted = [t for t in pool if t in hints]
            if len(pool) == 1 or len(hinted) == 1:
                return (hinted or pool)[0], "names the text"
            return None, "several texts share this number" if pool else "text not in the corpus"
        if not found:
            return None, "text not in the corpus"
        words = fold(tail).strip(" ,")
        described = re.match(
            r"(?:modifiee?\s+)?(relati|fixant|portant|pris|modifi|concernant|autoris|instituant|definissant|determinant|approuvant)",
            words,
        )
        if described:
            words = words[described.start(1) :]
            scores = sorted(((self._shared(t, words), t) for t in found), reverse=True)
            if scores[0][0] >= 18 and (len(scores) == 1 or scores[0][0] > scores[1][0]):
                return scores[0][1], "text found by date and title"
            if scores[0][0] < 18:
                return None, "text not in the corpus"
        hinted = [t for t in found if t in hints]
        if len(found) == 1 or len(hinted) == 1:
            return (hinted or found)[0], "text found by date"
        return None, "several texts share this date"

    def _find_act(self, found: list[str], tail: str, hints: set[str]) -> tuple[str | None, str]:
        """A treaty, agreement or circular of that day. The corpus does not have all of them, so
        the date alone proves little: the subject must agree when one is given."""
        if not found:
            return None, "text not in the corpus"
        if re.match(r"collective|nationale", tail):  # not an amendment signed the same day
            found = [t for t in found if self.texts[t].nature == "CONVENTION_COLLECTIVE"
                     or self.texts[t].source != "KALI"]  # fmt: skip
            if not found:
                return None, "text not in the corpus"
        said = subject(tail)
        if not said:  # "la convention du 28 juillet 1951"
            treaties = [t for t in found if self.texts[t].source in ("TREATY", "EU")]
            hinted = [t for t in found if t in hints]
            if len(treaties) == 1 and len(found) == 1 or len(hinted) == 1:
                return (hinted or treaties)[0], "text found by date"
            return None, "several texts share this date"
        scores = []
        for t in found:
            own = subject(self.texts[t].title)
            common = len(said & own)
            enough = common >= 2 or (common == 1 and min(len(said), len(own)) <= 2)
            scores.append((common if enough else 0, t))
        scores.sort(reverse=True)
        if not scores[0][0]:
            return None, "text not in the corpus"
        if len(scores) > 1 and scores[1][0] == scores[0][0]:
            return None, "several texts share this date"
        return scores[0][1], "text found by date and title"

    def _shared(self, text: str, words: str) -> int:
        """Length of the beginning that `words` has in common with the title, after its date."""
        title = fold(self.texts[text].title)
        for after_date in (r"\b\d{1,2}(?:er)?\s+\w+\s+\d{4},?\s+", r"\b\d{4}\s+"):
            parts = re.split(after_date, title, maxsplit=1)
            if len(parts) == 2:
                title = parts[1]
                break
        n = 0
        for a, b in zip(" ".join(title.split()), " ".join(words.split()), strict=False):
            if a != b:
                break
            n += 1
        return n if n < len(title) else 1000  # the whole title matched

    # --- articles ---------------------------------------------------------------------------

    @lru_cache(maxsize=4000)  # noqa: B019 - one corpus per process
    def nums(self, text: str) -> dict[str, list[Art]]:
        out: dict[str, list[Art]] = defaultdict(list)
        for a in self.of_text.get(text, ()):
            out[canon(a.num)].append(a)
        return dict(out)

    @lru_cache(maxsize=4000)  # noqa: B019
    def order(self, text: str) -> tuple[list[tuple], list[Art]]:
        keyed = [(k, a) for a in self.of_text.get(text, ()) if (k := order_key(a.num))]
        keyed.sort(key=lambda x: (x[0], x[1].id))
        return [k for k, _ in keyed], [a for _, a in keyed]

    def path(self, a: Art) -> list[str]:
        """Section IDs from the innermost to the outermost."""
        out = []
        s = a.section
        while s and s not in out:
            out.append(s)
            s = self.parent.get(s)
        return out

    def find(
        self, text: str, num: str, src: Art | None, hints: set[str]
    ) -> tuple[Art | None, bool]:
        """Return (article, certain). A decree and its annexed statute may both have an "1"."""
        nums = self.nums(text)
        # "l'article 5 A" may be the article "5 A", or part A of article 5
        for n in dict.fromkeys((num, re.sub(r"\s[A-Z]{1,4}$", "", num))):
            if arts := nums.get(canon(n)):
                break
        else:
            return None, False
        if len(arts) == 1:
            return arts[0], True
        if hinted := [a for a in arts if a.id in hints]:
            return hinted[0], len(hinted) == 1
        if src and src.text == text:
            for s in self.path(src):  # the closest one: same section, then the unit above…
                near = [a for a in arts if s in self.path(a)]
                if near:
                    return near[0], len(near) == 1
        main = [a for a in arts if not a.section]
        if len(main) == 1:
            return main[0], True
        return arts[0], False

    def between(self, text: str, first: str, last: str) -> list[Art]:
        """Articles from `first` to `last`, using the text's order. The ends may be repealed."""
        lo, hi = order_key(first), order_key(last)
        if lo is None or hi is None or lo[:2] != hi[:2] or lo > hi:
            return []
        keys, arts = self.order(text)
        return arts[bisect_left(keys, lo) : bisect_right(keys, hi)]

    def neighbour(self, a: Art, offset: int) -> Art | None:
        key = order_key(a.num)
        keys, arts = self.order(a.text)
        if key is None or len(self.nums(a.text)[canon(a.num)]) > 1:
            return None
        i = arts.index(a) + offset
        return arts[i] if 0 <= i < len(arts) and keys[i][:2] == key[:2] else None

    # --- alinéas ----------------------------------------------------------------------------

    def find_alineas(self, article_id: str, selectors: tuple[Selector, ...]) -> list[str] | None:
        """Alinéa IDs, or None if one selector matches nothing.

        Ordinals count every line, list items included: in the codes, every reference that can
        tell the two conventions apart follows this one (e.g. "sixième alinéa de l'article 906-3").
        """
        lines = self.db.execute(
            "SELECT n, marker FROM alinea WHERE article_id = ? ORDER BY n", (article_id,)
        ).fetchall()
        found: list[int] = []
        for s in selectors:
            scope = self._item(lines, s.within) if s.within else lines
            if s.kind == "ord":
                i = s.value - 1 if s.value > 0 else len(scope) + s.value
                hit = scope[i : i + 1] if i >= 0 else []
            elif s.kind == "first":
                hit = scope[: s.value] if s.value <= len(scope) else []
            elif s.kind == "last":
                hit = scope[-s.value :] if s.value <= len(scope) else []
            else:
                hit = self._item(scope, s.value)[:1]
            if not hit:
                return None
            found += [h[0] for h in hit if h[0] not in found]
        return [f"{article_id}#{n}" for n in found]

    @staticmethod
    def _item(lines: list[tuple], marker: str) -> list[tuple]:
        """The lines of item `marker`, up to the next item of the same kind."""

        def key(m: str | None) -> str:
            return re.sub(r"[\s.–-]", "", m or "")

        def family(m: str | None) -> str:
            k = key(m)
            return "" if not k else "I" if k[0] in "IVX" else "1" if k[0].isdigit() else "a"

        starts = [i for i, x in enumerate(lines) if key(x[1]) == key(marker)]
        if len(starts) != 1:
            return []  # absent, or ambiguous: not guessed
        i = starts[0]
        end = i + 1
        while end < len(lines) and family(lines[end][1]) != family(marker):
            end += 1
        return lines[i:end]

    # --- sections ---------------------------------------------------------------------------

    @lru_cache(maxsize=4000)  # noqa: B019
    def tree(self, text: str) -> tuple[dict[str, Sec], dict[str | None, list[Sec]]]:
        secs = {i: Sec(i, p, t, *read_title(t)) for i, p, t in self.section_rows.get(text, ())}
        children: dict[str | None, list[Sec]] = defaultdict(list)
        for s in secs.values():
            children[s.parent].append(s)
        return secs, dict(children)

    def find_section(
        self,
        text: str,
        chain: tuple[tuple[str, str], ...],
        anchor: str | None,
        src: Art | None,
        hints: set[str],
        statute: bool = False,
    ) -> Sec | None:
        """Resolve "section 2 du chapitre VIII du présent titre", innermost level first."""
        secs, children = self.tree(text)
        enclosing = [secs[i] for i in self.path(src) if i in secs] if src else []
        if anchor:
            root = next((s for s in enclosing if s.level == anchor), None)
            if root is None:
                return None
            return self._descend(secs, children, root.id, chain) if chain else root
        # No anchor: the nearest enclosing unit that contains the chain, then the whole text.
        for scope in enclosing:
            if hit := self._descend(secs, children, scope.id, chain):
                return hit
        hits = [h for top in children.get(None, ())
                for h in [self._match(secs, children, top, chain)] if h]  # fmt: skip
        # The statutory and regulatory halves of a code often have the same numbering.
        hinted = [h for h in hits if h.id in hints]
        if len(hits) == 1 or len(hinted) == 1:
            return (hinted or hits)[0]
        if statute and hits:  # a statute refers to the statutory half
            halves = [t for t in children.get(None, ()) if (t.level, t.number) == LEGISLATIVE]
            found = [h for t in halves if (h := self._match(secs, children, t, chain))]
            return found[0] if len(found) == 1 else None
        return None

    def _match(self, secs, children, top: Sec, chain) -> Sec | None:
        if (top.level, top.number) == chain[-1]:
            return self._descend(secs, children, top.id, chain[:-1]) if chain[:-1] else top
        return self._descend(secs, children, top.id, chain)

    @staticmethod
    def _descend(secs, children, root: str, chain) -> Sec | None:
        """Follow the chain from outermost to innermost below `root`; None if ambiguous."""
        current = root
        for level, number in reversed(chain):
            layer = children.get(current, [])
            hits: list[Sec] = []
            while layer and not hits:  # a level may be skipped ("chapitre II du livre V")
                hits = [s for s in layer if (s.level, s.number) == (level, number)]
                layer = [c for s in layer for c in children.get(s.id, [])]
            if len(hits) != 1:
                return None
            current = hits[0].id
        return secs[current]
