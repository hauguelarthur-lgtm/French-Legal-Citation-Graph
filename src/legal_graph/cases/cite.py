"""Read which articles a decision cites, and which version of them when it says so."""

import re
from dataclasses import dataclass, replace

from legal_graph.refs.parse import ART, MONTHS, NBSP, ReferenceParser, Text, fold, normalise_num

# Before 2006 or so, the lists are abbreviated: "Code civil 1382, 1384 al. 5", "LOI 65-557
# 1965-07-10 ART. 9", "Code de procédure civile 74 NOUVEAU CASSATION".
COMPACT_CODE = re.compile(
    r"(?P<name>(?:code|livre des procédures fiscales|CGI)\b[^\d()]*?)\s+(?P<nums>(?:ART\.?\s*)?"
    r"(?:[LRDA]\.?\s?[O*]?\.?\s?)?\d.*)$",
    re.I,
)
COMPACT_LAW = re.compile(
    r"(?P<nature>loi|décret-loi|décret|ordonnance|constitution)(?:\s+(?P<num>\d+-\d+))?"
    r"\s+(?P<day>\d{4}-\d\d-\d\d)\b(?P<nums>.*)$",
    re.I,
)
# "Convention européenne de sauvegarde … 1950-11-04 art. 6-1"
COMPACT_TREATY = re.compile(
    r"(?P<nature>convention|accord)\b(?P<name>[^\d;]*?)\s+(?P<day>\d{4}-\d\d-\d\d)\b"
    r"(?P<more>.*?)\bart(?:icle)?s?\.?\s*(?P<nums>\d.*)$",
    re.I,
)
NOISE = re.compile(
    r"\bal(?:inéa)?s?\.?\s*\d+\w*|\bpar(?:agraphe)?\.?\s*\d+|\bart(?:icle)?s?\.?|\bet\s+suivants?"
    r"|\b(?:nouveau|ancien|cassation|rejet|irrecevabilité|décret|loi)\b|§\s*\d+|\d+°",
    re.I,
)
NUM = re.compile(ART, re.I)
ALINEA = re.compile(rf"(?P<num>{ART})\s*,?\s*al(?:inéa|\.)?\s*(?P<n>\d{{1,2}}|1er)\b(?!-)", re.I)
NUM_LIST = rf"{ART}(?:(?:\s*,\s*|\s+et\s+)(?:l'article\s+)?{ART})*"
# (?>…): a list once read is not cut again. Without it, ten numbers in a row take minutes.
# "articles 1134 et 1147, devenus 1103 et 1231-1, du code civil"
BECAME = re.compile(
    rf"(?P<old>(?>{NUM_LIST}))\s*[,(]?\s*devenue?s?\s+(?:depuis\s+)?(?:les?\s+|l')?(?:articles?\s+)?"
    rf"(?P<new>(?>{NUM_LIST}))\s*[,)]?",
    re.I,
)
WORDING = re.compile(
    r"(?P<all>leurs?|ces\s+textes)?\s*(?:version|rédaction)s?\s+(?P<rest>[^;]{0,220})", re.I
)
OLDER = re.compile(r"antérieure?s?|avant", re.I)
LAW_NUM = re.compile(r"n[°o]\s*(\d+-\d+)")
LAW_DAY = re.compile(rf"\bdu\s+(\d{{1,2}})(?:er)?\s+({'|'.join(MONTHS)})\s+(\d{{4}})", re.I)


# Decisions up to the 1980s are in capitals without accents, and write "N 66-537" or "n. 66-537".
SPELLING = [
    (re.compile(r"\bdecret\b", re.I), "décret"), (re.compile(r"\barrete\b", re.I), "arrêté"),
    (re.compile(r"\breglement\b", re.I), "règlement"),
    (re.compile(r"(?<=\d )decembre\b", re.I), "décembre"),
    (re.compile(r"(?<=\d )fevrier\b", re.I), "février"),
    (re.compile(r"(?<=\d )aout\b", re.I), "août"),
    (re.compile(r"\balinea(s?)\b", re.I), r"alinéa\1"),
    (re.compile(r"\bn\s?[.°o]?\s*(?=\d{2,4}-\d)", re.I), "n° "),
    (re.compile(r"(?<=\d)\s+anciens?(?=\s+d)", re.I), ""),
]  # fmt: skip
# The administrative courts write "CGIAN3 38 sexies" for annex III of the tax code.
TAX_CODE = re.compile(
    r"^CGI\s+(?=Livre)|^CGI(?:\s?AN+(?:EXE)?\s?([1-4]|I{1,3}|IV))?(?=\s+\S)|^CGI(LPF)\b"
)


def tax_code(m: re.Match) -> str:
    if m[0].strip() == "CGI" and m.string[m.end() :].lstrip().lower().startswith("livre"):
        return ""
    if m[2]:
        return "Livre des procédures fiscales"
    annex = {"1": "I", "2": "II", "3": "III", "4": "IV"}.get(m[1], m[1])
    return "Code général des impôts" + (f", annexe {annex}" if annex else "")


# The part of the article does not matter here, and "622, 4°, du code" hides the code's name.
_ONE = r"(?:1er|\d+(?!-)|premier|second|dernier)"
PART = re.compile(
    rf"\s*,?\s*(?:\balinéas?\s+{_ONE}(?:\s*(?:,|et|à)\s*{_ONE}(?![\d-]))*|§+\s*\d+(?:\.\d+)?|\b\d+°"
    rf"(?:\s*(?:,|et)?\s*[a-z]\)?(?=\s*,))?)\s*,?(?=\s*(?:,|;|\.|du\b|de\b|des\b|et\b|dans\b|$))",
    re.I,
)


@dataclass(frozen=True)
class Wording:
    """ "dans sa rédaction issue de (or antérieure à) la loi n° 2016-131"."""

    before: bool
    law: str = ""  # number
    day: str = ""  # date of the law


@dataclass(frozen=True)
class Mention:
    text: Text
    num: str
    evidence: str
    wording: Wording | None = None
    became: tuple[str, ...] = ()  # the new numbers, when the court gives them
    former: bool = False  # "ancien article", "ancien code"
    alinea: int | None = None  # when a single one is cited
    newer: bool = False  # "nouveau code de procédure civile"


def read_wording(s: str) -> tuple[Wording | None, bool]:
    """Return (which version, whether it applies to every article named before)."""
    m = WORDING.search(s)
    if not m:
        return None, False
    rest = m["rest"]
    num, day = LAW_NUM.search(rest), LAW_DAY.search(rest)
    iso = f"{day[3]}-{MONTHS[day[2].lower()]:02}-{int(day[1]):02}" if day else ""
    if not (num or iso):
        return None, False  # "alors applicable": it does not say which one
    head = rest[: min(x.start() for x in (num, day) if x)]
    return Wording(bool(OLDER.search(head)), num[1] if num else "", iso), bool(m["all"])


def _numbers(s: str) -> list[str]:
    out = []
    for part in re.split(r"[,;]|\bet\b", NOISE.sub(" ", s)):
        if m := NUM.match(part.strip()):
            out.append(normalise_num(m[0]))
    return out


def _alineas(s: str) -> dict[str, int]:
    """ "1134, alinéa 3" -> {"1134": 3}. Articles cited with several alinéas are left out."""
    found: dict[str, int] = {}
    for m in ALINEA.finditer(s):
        if not re.match(r"\s*(?:,|et|à)\s*(?:al\S*\s*)?(?:\d{1,2}|1er)\b(?!-)", s[m.end() :]):
            found[normalise_num(m["num"])] = int(re.match(r"\d+", m["n"])[0])
    return found


class CitationReader:
    def __init__(self, code_names: dict[str, str], treaty_names: dict[str, str] | None = None):
        self.parser = ReferenceParser(code_names, treaty_names)
        self.names = sorted(
            ((fold(n), i, n) for n, i in code_names.items()), key=lambda x: -len(x[0])
        )

    def read(self, passage: str) -> tuple[list[Mention], list[tuple[str, str]]]:
        """Return the articles cited and what could not be read, as (words, reason)."""
        s = passage.translate(NBSP).strip()
        s = re.sub(r"^(?:Sur les? numéros?[^:]*:\s*|\(\d+\)\s*|\d+°\s*:\s*)", "", s)
        # "nouveau code de procédure civile" is the current one, and "nouveau code pénal" too
        newer = bool(re.search(r"\bnouveau\b", s, re.I))
        former = not newer and bool(re.search(r"\banciens?\b", s, re.I))
        s = re.sub(r"\b(?:nouveau|nouvel|ancien)\s+(?=code\b)", "", s, flags=re.I)
        s = TAX_CODE.sub(tax_code, s)
        for pattern, new in SPELLING:
            s = pattern.sub(new, s)
        cited = _alineas(s)
        if re.search(r"\barticles?\s+(?:[LRDA]|\d)", s, re.I):
            found, failed = self._prose(PART.sub(" ", s), former)
        else:
            found, failed = self._compact(s, former), []
        return [replace(m, newer=newer, alinea=cited.get(m.num)) for m in found], failed

    def _compact(self, s: str, former: bool) -> list[Mention]:
        if m := COMPACT_LAW.match(s):
            nature = fold(m["nature"]).upper().replace("DECRET-LOI", "DECRET")
            key = "CONSTITUTION" if nature == "CONSTITUTION" else f"{nature}:{m['num'] or m['day']}"
            text = Text("law", key, clean_label(s[: m.start("nums")]))
            return [Mention(text, n, s[:300]) for n in _numbers(m["nums"])]
        if m := COMPACT_TREATY.match(s):
            tail = f"{m['name']} {m['more']}".strip()
            key = f"{m['nature'].upper()}:{m['day']}"
            nums = re.sub(r"\bpar\.?\s*\d+", "", m["nums"])
            if m["day"] == "1950-11-04":
                key = "CEDH"
                nums = re.sub(r"(\d+)[-.]\d+", r"\1", nums)
            text = Text("law", key, clean_label(s[: m.start("nums")]), tail=tail or "-")
            return [Mention(text, n, s[:300]) for n in dict.fromkeys(_numbers(nums))]
        if m := COMPACT_CODE.match(s):
            name = fold(" ".join(m["name"].split()))
            name = "code general des impots" if name == "cgi" else name
            for known, cid, label in self.names:
                if name == known:
                    text = Text("code", cid, label)
                    return [Mention(text, n, s[:300], former=former) for n in _numbers(m["nums"])]
        return []

    def _prose(self, s: str, former: bool) -> tuple[list[Mention], list[tuple[str, str]]]:
        became: dict[str, tuple[str, ...]] = {}

        def note(m: re.Match) -> str:
            old = [normalise_num(x[0]) for x in NUM.finditer(m["old"])]
            new = [normalise_num(x[0]) for x in NUM.finditer(m["new"])]
            for i, n in enumerate(old):
                became[n] = (new[i],) if len(old) == len(new) else tuple(new)
            return m["old"]

        if "devenu" in s.lower():
            s = BECAME.sub(note, s)
        self.parser.reset()
        refs = [r for r in self.parser.parse(s) if r.kind == "article"]
        out: list[Mention] = []
        failed: list[tuple[str, str]] = []
        waiting: list[int] = []  # articles of this sentence that "leur rédaction" may refer to
        for i, r in enumerate(refs):
            text = r.text or r.inherited
            if text is None or text.kind in ("unknown", "own"):
                failed.append((r.evidence, "text not named"))
                continue
            after = next((x.start for x in refs[i + 1 :] if x.start >= r.end), len(s))
            tail = s[r.end : after]
            wording, every = read_wording(tail.split(";")[0])
            m = Mention(replace(text, anaphora=None), r.num, r.evidence, wording,
                        became.get(r.num, ()), former)  # fmt: skip
            out.append(m)
            waiting.append(len(out) - 1)
            if every:
                for k in waiting:
                    if not out[k].wording:
                        out[k] = replace(out[k], wording=wording)
            if ";" in tail or "." in tail:
                waiting = []
            if r.num_end:
                out.append(replace(m, num=r.num_end))
                failed.append((r.evidence, "range: only its two ends are linked"))
        return out, failed


def clean_label(s: str) -> str:
    return " ".join(s.split())
