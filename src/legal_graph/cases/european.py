"""Decisions whose articles are given by an official index, not read in their text:

- Court of Justice of the EU: the articles that the EU publications office says it interprets;
- European Court of Human Rights: the articles listed by HUDOC. Only references are used, as the
  Court's texts may not be reproduced freely.
"""

import json
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from legal_graph.cases.read import UNPUBLISHED, Decision, Direct, Summary

# "A15BP2LC": article 15 B, paragraph 2, c); "A07BISP1": article 7 bis, paragraph 1
LOCATION = re.compile(r"A0*(\d+)(BIS|TER|QUATER|QUINQUIES|SEXIES|[A-H](?=P|L|N|$))?")
OLD_TREATIES = re.compile(r"1(?:1997|2002|2006)E0*(\d+)$")
# "11957E030", "11992E073B": the treaty as signed in Rome, then as changed in Maastricht
FIRST_TREATIES = re.compile(r"1(1957|1992)E0*(\d+)([A-Z]?)$")
# What Maastricht moved (its article G). The articles it rewrote have no equivalent before it:
# economic policy, free movement of capital, training, cohesion.
MOVED_1992 = {"7": "6", "8": "7", "8A": "7A", "8B": "7B", "8C": "7C", "129": "198D", "130": "198E"}
REWRITTEN_1992 = {str(n) for n in (*range(67, 74), *range(102, 110), 126, 127, 128)}
TREATIES = {"E": "12016E", "M": "12016M", "P": "12016P"}
FORMATIONS = {"CHAMB_GD_C": ("grande chambre", 1), "FULL_COURT_C": ("assemblée plénière", 1)}


def correspondence(eu_store: Path) -> dict[str, str]:
    """Official table: articles of the EC treaty -> articles of the TFEU."""
    import gzip

    from lxml import html

    db = sqlite3.connect(f"file:{eu_store}?mode=ro", uri=True)
    body = db.execute("SELECT body FROM doc WHERE celex = '12016E/TXT'").fetchone()
    db.close()
    out: dict[str, str] = {}
    for table in html.fromstring(gzip.decompress(body[0])).iter("table"):
        rows = [[" ".join(c.text_content().split()) for c in r.findall("./td")]
                for r in table.iter("tr")]  # fmt: skip
        if not any("Ancienne numérotation" in " ".join(r) for r in rows[:2]):
            continue
        for old, new in (r for r in rows if len(r) == 2):
            a, b = (re.fullmatch(r"Article (\d+)(?: \(.*\))?", x) for x in (old, new))
            if a and b:
                out[a[1]] = b[1]
    return out


def before_1999(page: Path) -> dict[str, str]:
    """Articles of the EC treaty before the treaty of Amsterdam -> after it. The version it
    renumbered names the old article in each heading: "Article 28 (ex-article 30)"."""
    text = re.sub(r"<[^>]+>", " ", page.read_text(encoding="utf-8"))
    number = r"(premier|\d+(?:\s?[A-Z])?)"
    out = {}
    for new, old in re.findall(rf"Article\s+{number}\s*\(ex-article\s+{number}\)", text, re.I):
        old, new = (re.sub(r"\s", "", x).replace("premier", "1") for x in (old, new))
        out[old] = new
    return out


def cjeu(folder: Path, eu_store: Path) -> Iterator[Decision]:
    judgments = json.loads((folder / "judgments.json").read_text(encoding="utf-8"))
    rulings: dict[str, str] = {}
    if (folder / "rulings.sqlite").exists():
        db = sqlite3.connect(folder / "rulings.sqlite")
        rulings = dict(db.execute("SELECT celex, text FROM ruling WHERE text <> ''"))
        db.close()
    renumbered = correspondence(eu_store)
    page = folder / "ec_treaty_1997.html"
    amsterdam = before_1999(page) if page.exists() else {}
    for j in judgments:
        direct, left = [], []
        for target, loc in j["links"]:
            m = LOCATION.match(loc)
            if t := re.fullmatch(r"1(?:2007|2008|2010|2012|2016)([EMP])0*(\d+)", target):
                direct.append(Direct(text=TREATIES[t[1]], num=t[2], evidence=target))
            elif t := OLD_TREATIES.fullmatch(target):
                if new := renumbered.get(t[1]):
                    direct.append(
                        Direct(text="12016E", num=new, evidence=f"{target}, now {new} TFEU")
                    )
                else:
                    left.append((target, "treaty article without equivalent"))
            elif amsterdam and (t := FIRST_TREATIES.fullmatch(target)):
                old = t[2] + t[3]
                if t[1] == "1957":
                    old = "" if old in REWRITTEN_1992 else MOVED_1992.get(old, old)
                if new := renumbered.get(amsterdam.get(old, "")):
                    direct.append(
                        Direct(text="12016E", num=new, evidence=f"{target}, now {new} TFEU")
                    )
                else:
                    left.append((target, "treaty article without equivalent"))
            elif target.startswith("1"):
                left.append((target, "treaty numbering before 1999"))
            elif m:
                num = m[1] + (f" {m[2].lower()}" if m[2] else "")
                direct.append(Direct(text=target, num=num, evidence=f"{target}, {loc}"))
            else:
                left.append((target, "no article given for this act"))
        name, rank = FORMATIONS.get(j["formation"], ("", 3))
        if m := re.search(r"\(([^)]*(?:chambre|plénière)[^)]*)\)", j["head"]):
            name = m[1]
        case = re.sub(r"^Affaires?\s+(?:jointes\s+)?", "", j["case"])
        text = rulings.get(j["celex"], "")
        yield Decision(
            id=j["celex"], court="Cour de justice de l'Union européenne", formation=name,
            rank=rank, date=j["date"], number=case, ecli=j["ecli"], solution="",
            subject=j["subject"], url=f"https://eur-lex.europa.eu/legal-content/FR/TXT/?uri=CELEX:{j['celex']}",
            summaries=[Summary(titles=j["subject"], text=text)] if text or j["subject"] else [],
            passages=[], direct=list({(d.text, d.num): d for d in direct}.values()), left=left,
        )  # fmt: skip


STATES = {"FRA": "France"}
# 35: admissibility, 41: compensation. They are listed in nearly every judgment.
ROUTINE = {"35", "41"}
NOT_EXAMINED = re.compile(r"non-lieu à|irrecevable|pas lieu d|radiation", re.I)
BRANCHES = {"GRANDCHAMBER": "Grande chambre", "CHAMBER": "chambre", "COMMITTEE": "comité"}


def _articles(codes: str) -> dict[str, str]:
    """ "6+6-1;P1-1" -> {("CEDH", "6"), ("CEDH-P1", "1")}, with the code that named each."""
    out: dict[tuple[str, str], str] = {}
    for code in re.split(r"[;+]", codes or ""):
        if m := re.match(r"P(\d+)-(\d+)", code.strip()):
            out.setdefault((f"CEDH-P{m[1]}", m[2]), code)
        elif m := re.match(r"(\d+)(?:-|$)", code.strip()):
            out.setdefault(("CEDH", m[1]), code)
    return out


def hudoc(path: Path) -> Iterator[Decision]:
    for r in json.loads(path.read_text(encoding="utf-8")):
        day = r["kpdate"][:10]
        conclusion = [c.strip() for c in (r.get("conclusion") or "").split(";") if c.strip()]
        direct, left = [], []
        for (text, num), code in _articles(r.get("article") or "").items():
            if text == "CEDH" and num in ROUTINE:
                continue
            if text == "CEDH" and int(num) > 18 and day < "1998-11-01":
                left.append((f"article {num}", "numbering before Protocol 11"))
                continue
            wanted = re.compile(rf"\bart(?:icle)?\.?\s*{num}\b" if text == "CEDH"
                                else rf"\b{text[5:]}-{num}\b")  # fmt: skip
            about = [c for c in conclusion if wanted.search(c)]
            if about and all(NOT_EXAMINED.search(c) for c in about):
                left.append((f"{text}, art. {num}", "the Court did not examine this complaint"))
                continue
            said = [c for c in about if re.search("violation", c, re.I)]
            direct.append(
                Direct(text=text, num=num, evidence="; ".join(said) or f"HUDOC : art. {code}")
            )
        importance = int(r.get("importance") or 4)  # 1 = key case, 4 = of little interest
        french = "FRA" in (r.get("respondent") or "")
        rank = {1: 1, 2: 3}.get(importance, 3 + UNPUBLISHED) + (0 if french else 1)
        name = " ".join((r["docname"] or "").split())
        yield Decision(
            id=f"HUDOC-{r['itemid']}", court="Cour européenne des droits de l'homme",
            formation=BRANCHES.get(r.get("doctypebranch") or "", ""), rank=rank, date=day,
            number=(r.get("appno") or "").replace(";", ", ")[:120], ecli=r.get("ecli") or "",
            solution="", subject=name, url=f"https://hudoc.echr.coe.int/fre?i={r['itemid']}",
            summaries=[Summary(titles=name, text=f"{name} : {' ; '.join(conclusion)}"[:1500])],
            passages=[], direct=direct, left=left,
        )  # fmt: skip
