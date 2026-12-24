"""Turn parsed references and official links into graph edges, one text at a time.

Confidence reflects how the target was found, not how relevant it is:
  1.00  regex and official link agree
  0.95  the text names the code or law            0.90  none named: the source's own text;
                                                        or a law found by its date and title
  0.85  inside a range, or "article précédent"    0.80  "du même code", or code named later on
  0.70  same, but the text was named in an earlier article
  0.60  several articles share this number (e.g. a decree and its annex): the closest is taken
  0.50  "et suivants" (assumed to stop at the end of the section)
  0.60  official link only, target ID in force    0.40  same, but found again by its number

An official link that the regex did not find is kept only if the target's number appears in the
article. Otherwise it is logged: such links are leftovers from earlier versions of the text.
"""

import multiprocessing as mp
import re
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

from legal_graph.ingest.corpus import workers
from legal_graph.models import Edge, External, Unresolved
from legal_graph.parse.eu import RECITALS
from legal_graph.refs.corpus import Art, Corpus
from legal_graph.refs.parse import ART, NBSP, Ref, ReferenceParser, Text, canon, fold, normalise_num
from legal_graph.store import connect, write_graph

# Wider ranges ("les articles 711 à 2279 sont applicables à Mayotte") say where the law applies.
# Expanding them would drown the real citations.
# The EU acts worth ranking first in a search (see rank_eu)
MAJOR_EU = (
    "source = 'EU' AND in_force AND (cited_by > 0 OR role IN ('main', 'council, cited subject'))"
)
MAX_RANGE = 60
NUMBER = re.compile(rf"(?<![\d-]){ART}", re.I)

Result = tuple[list[Edge], list[External], list[Unresolved], list[tuple]]


def code_names(db: sqlite3.Connection, aliases: dict[str, str]) -> dict[str, str]:
    """Every name a code may be cited by: the titles in LEGI, plus the aliases."""
    names = {}
    # Repealed codes first: a code in force wins if two share a title.
    for i, title, source in db.execute(
        "SELECT id, title, source FROM text WHERE nature = 'CODE' ORDER BY in_force, id DESC"
    ):
        if source == "LOCAL":  # always with its place: "code civil" alone is the national one
            names |= dict.fromkeys(local_spellings(title), i)
            continue
        title = re.sub(r",\s*(?:CGI|LPF)[A-Z0-9]*\b\.?", "", title.rstrip(". "))
        names[title[:1].upper() + title[1:]] = i
    return names | aliases


_PLACES = {"nouvelle-caledonie": "NC", "polynesie francaise": "PF"}


def local_base(title: str) -> tuple[str, str]:
    """ "Code civil applicable en Nouvelle-Calédonie" -> ("code civil", "nouvelle-caledonie")."""
    name = re.sub(r"nouvelle caledonie", "nouvelle-caledonie", fold(title))
    name = re.sub(r"^ancien |\(taxes et redevances\) ", "", name)
    place = r"(nouvelle-caledonie|polynesie francaise|province .+)"
    m = re.match(rf"(.+?)(?: applicable)?(?: \(| (?:de la|de|en|a la) ){place}\)?$", name)
    if m:
        return m[1], m[2]
    return name.replace("code polynesien", "code"), "polynesie francaise"


def local_spellings(title: str) -> set[str]:
    base, place = local_base(title)
    links = ("de la", "en", "applicable en", "applicable a la", "tel qu'applicable en",
             "dans sa version applicable en", "dans sa redaction applicable en")  # fmt: skip
    names = {re.sub(r"^ancien ", "", fold(title)), *(f"{base} {x} {place}" for x in links)}
    if place == "nouvelle-caledonie":
        names |= {f"{base} de {place}", f"{base} applicable a {place}"}
    return {n[0].upper() + n[1:] for n in names}


def local_codes(db: sqlite3.Connection) -> dict[str, dict[str, list[str]]]:
    """What a code's name means inside the codes of New Caledonia and of French Polynesia."""
    out: dict[str, dict[str, list[str]]] = {"NC": defaultdict(list), "PF": defaultdict(list)}
    for i, title, role in db.execute("SELECT id, title, role FROM text WHERE source = 'LOCAL'"):
        out[role][local_base(title)[0]].append(i)
    return out


def treaty_names(db: sqlite3.Connection) -> dict[str, str]:
    """The names of the treaties that can be cited without their date, when only one has it."""
    names: dict[str, list[str]] = defaultdict(list)
    for i, title in db.execute("SELECT id, title FROM text WHERE source = 'TREATY' AND in_force"):
        if i.startswith("RS-") and title.lower().startswith("convention"):
            name = re.split(r", faite à|\s*\(| du \d", title)[0]
            name = re.sub(r"^convention internationale ", "convention ", fold(name))
            if len(name.split()) >= 4 or re.search(r"\bde (?:vienne|geneve)\b", name):
                names[name.replace("’", "'")].append(i)
    return {n: ids[0] for n, ids in names.items() if len(ids) == 1}


# The articles named by an amendment to an agreement or a treaty are those of the amended text.
AMENDING_TITLE = re.compile(
    r"(?!convention\s+collective|annexe)(?:(?:[\w'’-]+\s+){0,4}avenant\b|(?:\w+\s+){0,3}(?:modifi|amend)"
    r"|.*\b(?:portant\s+(?:modification|révision|amendement)|modifiant)\b)",
    re.I,
)
# Accessions and the treaties of Nice and Lisbon speak of the EU treaties before their articles were
# renumbered, and of the acts they amend.
EU_TREATY = re.compile(
    r".*(?:adhésion\b.*\bunion\s+européenne|modifiant\s+le\s+traité\s+sur\s+l['’]union)", re.I
)
# "3° L'article 4 est remplacé par…" in a decree is about article 4 of the text it amends, which
# was named several lines earlier. Never read it as article 4 of the decree itself.
AMENDS = re.compile(
    r"\W*(?:[IVX]+\W+|\d+[°)]\W*|[a-z]\)\W*)?(?:[AÀ]\s+|Après\s+|Aux?\s+[^.;]{0,60}?de\s+)?"
    r"(?:l['’]|les\s+)?articles?\s.*?(?:"
    r"(?:est|sont|sera|seront)\s+(?:ainsi\s+)?"
    r"(?:remplac|abrog|modifi|supprim|complét|rétabli|rédig|insér|ajout)"
    r"|il\s+est\s+(?:insér|ajout|rétabli)|les\s+mots\s*:|ainsi\s+(?:modifié|rédigé))",
    re.I | re.S,
)

# "Le règlement (UE) n° X est modifié comme suit:" — every bare "article 5" below is article 5 of X.
EU_AMENDS = re.compile(
    r"modifiée?s?\s+comme\s+suit|remplacée?s?\s+par\s+(?:le\s+texte|ce\s+qui|l[ea]s?\s+[^.;]{0,40}suivant)"
    r"|(?:remplacée?s?\s+par|insérée?s?|ajoutée?s?|supprimée?s?)\s*:",
    re.I,
)


class Resolver:
    def __init__(self, db: sqlite3.Connection, aliases: dict[str, str]):
        self.db = db
        self.corpus = Corpus(db)
        self.parser = ReferenceParser(code_names(db, aliases), treaty_names(db), local_codes(db))

    def process(self, text_id: str) -> Result:
        """Resolve every citation made by one text."""
        self.edges: list[Edge] = []
        self.external: dict[str, External] = {}
        self.unresolved: list[Unresolved] = []
        self.ignored: list[tuple] = []
        self._load(text_id)
        self.parser.reset()
        self.parser.source = text_id
        info = self.corpus.texts[text_id]
        self.parser.nature = info.nature
        self.parser.place = info.role if info.source == "LOCAL" else ""
        arts = self.corpus.of_text[text_id]
        ordered = self.corpus.order(text_id)[1]
        done = {a.id for a in ordered}
        # in the text's order, because "précité" looks backwards
        for a in [*ordered, *(a for a in arts if a.id not in done)]:
            self.parser.next_article()
            if a.num == RECITALS:
                continue  # reasons, not rules: a citation there binds nobody
            eu_amends = info.source == "EU" and (
                info.role == "amending" or any(EU_AMENDS.search(x) for _, x in self.lines[a.id])
            )
            of_another = info.source in ("KALI", "TREATY") and AMENDING_TITLE.match(info.title)
            for n, line in self.lines[a.id]:
                self.line = line
                amends = (
                    eu_amends or of_another or (self.parser.nature != "CODE" and AMENDS.match(line))
                )
                for ref in self.parser.parse(line):
                    # In an EU amending act, "le présent règlement" is said by the quoted text.
                    named = ref.text and not (eu_amends and ref.text.kind == "own")
                    unnamed = not (named or ref.inherited) and (eu_amends or not ref.anchor)
                    if amends and ref.kind != "text" and unnamed:
                        self._fail(ref, f"{a.id}#{n}", "article of the text being amended")
                        continue
                    self._resolve(ref, a, f"{a.id}#{n}")
        self._dedupe()
        self._merge_official()
        for e in self.edges:
            if e.dst_kind == "section":
                if e.dst in self.corpus.path(self.corpus.articles[e.src_article]):
                    e.type = "OWN_SECTION"
        used = {e.dst for e in self.edges}
        external = [x for x in self.external.values() if x.id in used]
        return self.edges, external, self.unresolved, self.ignored

    def _load(self, text_id: str) -> None:
        mine = "(SELECT id_legi FROM article WHERE text_id = ?)"
        self.lines: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for aid, n, line in self.db.execute(
            f"SELECT article_id, n, text FROM alinea WHERE article_id IN {mine} "
            "ORDER BY article_id, n",
            (text_id,),
        ):
            self.lines[aid].append((n, line))
        # Outgoing links, plus the same citations recorded on the cited article. The latter count
        # only if the citing version is in force, which `mine` guarantees.
        self.links: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
        for row in self.db.execute(
            "SELECT article_id, target_id, target_text_id, target_num FROM raw_link "
            f"WHERE direction = 'source' AND article_id IN {mine}",
            (text_id,),
        ):
            self.links[row[0]].append(row[1:])
        for src, dst in self.db.execute(
            "SELECT target_id, article_id FROM raw_link "
            f"WHERE direction = 'cible' AND target_id IN {mine}",
            (text_id,),
        ):
            if a := self.corpus.articles.get(dst):
                self.links[src].append((a.id, a.text, a.num))
        self.hints = {
            src: {x for target, text, _ in links for x in (target, text) if x}
            for src, links in self.links.items()
        }
        self.official_nums = {
            src: {(text, canon(num)) for _, text, num in links if num}
            for src, links in self.links.items()
        }

    # --- regex references -------------------------------------------------------------------

    def _fail(self, ref: Ref, alinea: str, reason: str) -> None:
        self.unresolved.append(
            Unresolved(src_alinea=alinea, evidence_text=ref.evidence, reason=reason)
        )

    def _add(self, ref: Ref, src: Art, alinea: str, dst: str, kind: str, conf: float, rule: str):
        if dst in (src.id, src.text):
            return  # an article within its own range, or quoting itself, is not a citation
        targets: list[str | None] = [None]
        if kind == "article" and ref.selectors:
            found = self.corpus.find_alineas(dst, ref.selectors)
            if found is None:
                rule += ", alinéa not found"
            targets = found or [None]
        for t in targets:
            self.edges.append(
                Edge(src_article=src.id, src_alinea=alinea, dst=dst, dst_kind=kind, dst_alinea=t,
                     sources=["regex"], confidence=conf, rule=rule, evidence_text=ref.evidence)
            )  # fmt: skip

    def _add_external(self, ref, src, alinea, text: Text, num: str | None, conf, rule) -> None:
        node = f"{text.id}|{canon(num)}" if num else text.id
        label = f"{text.label}, art. {num}" if num else text.label
        self.external.setdefault(node, External(id=node, label=label[:200]))
        self._add(ref, src, alinea, node, "external", conf, rule)

    def _identify(self, t: Text, src: Art) -> tuple[Text | None, str]:
        """Replace "décret n° 93-975" by its LEGI text. None if it cannot be told which it is."""
        if t.kind != "law":
            return t, "names the text"
        found, how = self.corpus.find_text(t.id, t.tail, self.hints.get(src.id, set()))
        if found:
            info = self.corpus.texts[found]
            return replace(t, kind="code", id=found, label=info.label), how
        if how == "text not in the corpus":  # EU law, treaties, individual decisions…
            return t, "names the text"
        return None, how

    def _choose_text(self, ref: Ref, src: Art) -> tuple[Text | None, float, str]:
        info = self.corpus.texts[src.text]
        own = Text("code", src.text, info.label)
        named = ref.text
        if named and named.kind == "own":
            if named.anaphora and named.label == "code" and info.nature != "CODE":
                return Text("unknown", label="code"), 0, ""
            if named.anaphora:
                return own, 0.80, "refers back to this text"
            return own, 0.95, "names this text"
        if named:
            t, how = self._identify(named, src)
            if t is None or t.kind == "unknown":
                return t, 0, how
            if named.anaphora == "earlier":
                return t, 0.70, "refers back to a text named in an earlier article"
            if named.anaphora:
                return t, 0.80, "refers back to a text named in this article"
            return t, 0.95 if how == "names the text" else 0.90, how
        official = self.official_nums.get(src.id, set())
        if ref.num:
            num = canon(ref.num)
            exists = self.corpus.find(src.text, ref.num, src, set())[0] is not None
            if ref.inherited:
                # "aux articles 390 et 391 et à l'article 494-3 du code civil" is ambiguous, so let
                # the official links decide, then whether the number exists.
                other, _ = self._identify(ref.inherited, src)
                if other:
                    here, there = (src.text, num) in official, (other.id, num) in official
                    if (there and not here) or (not here and not exists):
                        return other, 0.80, "text named later in the enumeration"
            if not exists:
                hits = {t for t, n in official if n == num and t != src.text}
                if len(hits) == 1 and (info := self.corpus.texts.get(next(iter(hits)))):
                    return (
                        Text("code", info.id, info.label),
                        0.80,
                        "text given by the official link",
                    )
        return own, 0.90, "no text named: this one"

    def _resolve(self, ref: Ref, src: Art, alinea: str) -> None:
        if ref.kind == "neighbour":
            if not ref.offset:
                self._fail(ref, alinea, "vague: number of articles not stated")
            elif a := self.corpus.neighbour(src, ref.offset):
                self._add(ref, src, alinea, a.id, "article", 0.85, "neighbouring article")
            else:
                self._fail(ref, alinea, "no neighbouring article")
            return

        text, conf, rule = self._choose_text(ref, src)
        source = self.corpus.texts[src.text].source
        if source in ("EU", "TREATY") and text and text.id not in ("", src.text):
            # "code de procédure pénale" may be the Tunisian one, "Constitution" a mere noun
            known = self.corpus.texts.get(text.id)
            if text.id == "CONSTITUTION" or (known and known.source not in ("EU", "TREATY")):
                self._fail(
                    ref, alinea, "national law named by an EU act or treaty: country not certain"
                )
                return
        if text and text.rival:
            text, conf, rule = self._local_or_national(ref, src, text, conf, rule)
        if source == "TREATY" and text and ref.kind != "text":
            eu_law = self.corpus.texts.get(text.id)
            old_number = text.id in ("12016E", "12016M") or not (eu_law and eu_law.source == "EU")
            if old_number and EU_TREATY.match(self.corpus.texts[src.text].title):
                self._fail(ref, alinea, "EU accession or amending treaty: numbers changed since")
                return
        if src.num.startswith("Annexe") and rule == "no text named: this one":
            if source == "LOCAL":  # an annexed form or contract has articles of its own
                self._fail(ref, alinea, "no text named, in the annex of a code")
                return
            if source == "TREATY":  # it may be about the treaty, or an act listed in the annex
                self._fail(ref, alinea, "no text named, in the annex of a treaty")
                return
            if self.corpus.texts[src.text].source == "EU":
                if ref.kind == "section":  # "partie 5" is a part of an annex, or of an accord
                    self._fail(ref, alinea, "section named in an annex: text not certain")
                    return
                if " | " in self.line:  # correlation tables list the articles of other acts
                    self._fail(ref, alinea, "table in an annex: text not certain")
                    return
                conf, rule = 0.60, "no text named, in an annex: this act"
        if text is None:
            self._fail(ref, alinea, rule)
            return
        if text.kind == "unknown":
            self._fail(ref, alinea, f"text not identified: {text.label.lower()}")
            return
        info = self.corpus.texts.get(text.id)
        current = info is not None and info.in_force
        if info and not current:
            rule += ", no longer in force"
        if ref.kind == "text":
            if current:
                self._add(ref, src, alinea, text.id, "text", conf, rule)
            else:
                self._add_external(ref, src, alinea, text, None, conf, rule)
        elif ref.kind == "section":
            self._section(ref, src, alinea, text, conf, rule, current)
        elif current:
            self._article(ref, src, alinea, text.id, conf, rule)
        else:
            if ref.num_end:
                rule += ", range not expanded"
                self._add_external(ref, src, alinea, text, ref.num_end, conf, rule)
            self._add_external(ref, src, alinea, text, ref.num, conf, rule)

    def _local_or_national(self, ref, src, text: Text, conf: float, rule: str):
        """ "Le code de commerce", said by a local code, is the one applicable there. But if only
        the national code has such an article, nothing says which was meant."""
        if not ref.num or self._find_local(text.id, ref.num, src)[0]:
            return text, min(conf, 0.80), "the code of that name applicable in the territory"
        if self.corpus.find(text.rival, ref.num, src, set())[0]:
            return None, 0, "local or national code: not certain"
        return text, conf, rule

    def _find_local(self, text: str, num: str, src: Art) -> tuple[Art | None, bool]:
        """An article "L. 12" rewritten by a "loi du pays" becomes "Lp. 12"."""
        a, certain = self.corpus.find(text, num, src, set())
        if a is None and self.corpus.texts[text].source == "LOCAL" and re.match(r"L\.?\d", num):
            a, certain = self.corpus.find(text, "LP" + num[1:], src, set())
        return a, certain

    def _section(self, ref, src, alinea, text, conf, rule, current) -> None:
        if not current:
            label = " du ".join(f"{lv} {n}" for lv, n in ref.chain)
            self._add_external(ref, src, alinea, text, label, conf, rule)
            return
        origin = src if text.id == src.text else None
        hints = self.hints.get(src.id, set())
        nature = self.corpus.texts[src.text].nature
        statute = nature.startswith(("LOI", "ORDONNANCE")) or src.num.startswith("L")
        if s := self.corpus.find_section(text.id, ref.chain, ref.anchor, origin, hints, statute):
            own = not ref.chain and s.id in self.corpus.path(src)
            self._add(ref, src, alinea, s.id, "section", conf, "own section" if own else rule)
        elif ref.inherited and (other := self._identify(ref.inherited, src)[0]):
            info = self.corpus.texts.get(other.id)
            rule = "text named later in the enumeration"
            self._section(replace(ref, inherited=None), src, alinea, other, 0.80, rule,
                          info is not None and info.in_force)  # fmt: skip
        else:
            self._fail(ref, alinea, "section not found or ambiguous")

    def _article(self, ref, src, alinea, text, conf, rule) -> None:
        num, num_end = ref.num, ref.num_end
        hints = self.hints.get(src.id, set())
        in_annex = src.num.upper().startswith("ANNEXE") and text == src.text and not ref.text
        if (ref.annex or in_annex) and self.corpus.find(text, f"ANNEXE, art. {num}", src, hints)[0]:
            num = f"ANNEXE, art. {num}"
            num_end = num_end and f"ANNEXE, art. {num_end}"

        if num_end:
            # "L. 2241-7 à 17" is short for "L. 2241-7 à L. 2241-17"
            stem, _, last = num.rpartition("-")
            if stem and num_end.isdigit() and last.isdigit() and int(last) < int(num_end):
                if num[0].isalpha() or int(num_end) < int(re.search(r"\d+", num)[0]):
                    num_end = f"{stem}-{num_end}"
            arts = self.corpus.between(text, num, num_end)
            if not arts:
                self._fail(ref, alinea, "empty or reversed range")
            if len(arts) > MAX_RANGE:
                self._fail(ref, alinea, f"range too wide: {len(arts)} articles")
                return
            ends = canon(num), canon(num_end)
            for a in arts:
                end = canon(a.num) in ends
                self._add(ref, src, alinea, a.id, "article", conf if end else min(conf, 0.85),
                          rule if end else f"{rule}, inside a range")  # fmt: skip
            return
        first, certain = self.corpus.find(text, num, src, hints)
        if first is None and (renamed := self._find_local(text, num, src)[0]):
            first, certain = renamed, True
            conf, rule = min(conf, 0.70), f"{rule}, now numbered Lp."
        if first is None:
            named = not ref.text and re.match(r"[LRDA]", num)
            if named and not any(k[1] for k in self.corpus.order(text)[0]):
                self._fail(ref, alinea, "code not named")
            else:
                self._fail(ref, alinea, "article not in force on the reference date")
            return
        if not certain and "no text named" in rule and self.corpus.texts[text].source == "TREATY":
            self._fail(ref, alinea, "no text named, in the annex of a treaty")
            return
        if not certain:
            conf, rule = min(conf, 0.60), f"{rule}, several articles share this number"
        self._add(ref, src, alinea, first.id, "article", conf, rule)
        if ref.onward:
            arts = self.corpus.order(text)[1]
            start = arts.index(first) + 1 if first in arts else len(arts)
            for a in arts[start:]:
                if a.section != first.section or a.section is None:
                    break
                self._add(ref, src, alinea, a.id, "article", 0.50, f"{rule}, et suivants")

    def _dedupe(self) -> None:
        """Keep the most confident edge for each (source alinéa, target, target alinéa)."""
        best: dict[tuple, Edge] = {}
        for e in self.edges:
            key = (e.src_alinea, e.dst, e.dst_alinea)
            if key not in best or e.confidence > best[key].confidence:
                best[key] = e
        self.edges = list(best.values())

    # --- official links ---------------------------------------------------------------------

    def _official_target(self, target: str, text: str, num: str, src: Art):
        """Resolve one official link to (node, kind, rule, confidence), or None."""
        c = self.corpus
        info = c.texts.get(text)
        if target in c.articles:
            return target, "article", "official link", 0.60
        if target in c.parent:
            return target, "section", "official link", 0.60
        if info is None:
            return None
        if not num:
            return text, "text" if info.in_force else "external", "official link", 0.60
        if info.in_force:
            a = c.find(text, num, src, set())[0]
            rule = "official link to an old version, found by number"
            return (a.id, "article", rule, 0.40) if a else None
        return f"{text}|{canon(num)}", "external", "official link, text no longer in force", 0.60

    def _merge_official(self) -> None:
        found = defaultdict(list)
        elsewhere = defaultdict(set)  # numbers already matched to an article or text
        texts = defaultdict(set)  # texts already cited, themselves or through an article
        for e in self.edges:
            found[e.src_article, e.dst].append(e)
            if e.dst_kind == "article":
                a = self.corpus.articles[e.dst]
                elsewhere[e.src_article].add(canon(a.num))
                texts[e.src_article].add(a.text)
            elif e.dst_kind in ("external", "text"):
                text, _, num = e.dst.partition("|")
                elsewhere[e.src_article].add(num)
                texts[e.src_article].add(text)
        for src, links in self.links.items():
            written = None
            for raw, text, num in links:
                target = self._official_target(raw, text, num, self.corpus.articles[src])
                if target is None or target[0] in (src, self.corpus.articles[src].text):
                    continue
                node, kind, rule, conf = target
                if known := found[src, node]:
                    for e in known:
                        if "regex" in e.sources and "official" not in e.sources:
                            e.sources.append("official")
                            e.confidence, e.raw_target_id = 1.0, raw
                    continue
                if kind == "section" or (kind in ("text", "external") and "|" not in node):
                    # The regex reads every numbered section and every numbered law.
                    if text not in texts[src]:
                        self.ignored.append((src, raw, node))
                    continue
                n = canon(self.corpus.articles[node].num if kind == "article" else num)
                if written is None:
                    joined = "\n".join(t for _, t in self.lines[src]).translate(NBSP)
                    written = {canon(normalise_num(m[0])) for m in NUMBER.finditer(joined)}
                if n not in written or n in elsewhere[src]:
                    # Not in the text, or the text reads as another code: trust the text.
                    self.ignored.append((src, raw, node))
                    continue
                if kind == "external":
                    label = f"{self.corpus.texts[text].label}, art. {num}"
                    self.external.setdefault(node, External(id=node, label=label))
                e = Edge(
                    src_article=src,
                    src_alinea=None,
                    dst=node,
                    dst_kind=kind,
                    sources=["official"],
                    confidence=conf,
                    rule=rule,
                    raw_target_id=raw,
                )
                found[src, node].append(e)
                self.edges.append(e)


# --- running over the whole corpus ------------------------------------------------------------

_resolver: Resolver | None = None  # inherited by the forked workers


def _attach(path: Path) -> None:
    _resolver.db = _resolver.corpus.db = connect(path)  # connections cannot cross a fork


def _process(ids: list[str]) -> Result:
    out: Result = ([], [], [], [])
    for i in ids:
        for total, part in zip(out, _resolver.process(i), strict=True):
            total.extend(part)
    return out


def _chunks(corpus: Corpus, size: int = 300) -> Iterator[list[str]]:
    """Group the texts so that each chunk has about `size` articles; the largest go first."""
    chunk: list[str] = []
    total = 0
    for t, arts in sorted(corpus.of_text.items(), key=lambda x: (-len(x[1]), x[0])):
        chunk.append(t)
        total += len(arts)
        if total >= size:
            yield chunk
            chunk, total = [], 0
    if chunk:
        yield chunk


def rank_eu(db: sqlite3.Connection) -> dict[str, int]:
    """Count the French articles citing each EU act, and tell major acts from the mass.

    An act matters if French law cites it, or if it is a main directive, a main regulation of
    Parliament and Council, or a main Council regulation in a subject French law cites often.
    """
    db.execute("BEGIN")
    db.execute(
        "UPDATE text SET cited_by = 0, role = 'council' WHERE role = 'council, cited subject'"
    )
    db.execute("UPDATE text SET cited_by = 0 WHERE source = 'EU'")
    db.execute(
        "WITH hit AS (SELECT coalesce(a.text_id, s.text_id, substr(e.dst, 1, "
        "  CASE instr(e.dst, '|') WHEN 0 THEN 99 ELSE instr(e.dst, '|') - 1 END)) AS tid,"
        "  e.src_article AS src FROM edge e"
        "  JOIN article o ON o.id_legi = e.src_article JOIN text t ON t.id = o.text_id"
        "  LEFT JOIN article a ON a.id_legi = e.dst LEFT JOIN section s ON s.id = e.dst"
        "  WHERE t.source = 'LEGI' AND e.dst_kind <> 'article' OR a.id_legi LIKE '%/%' AND"
        "  t.source = 'LEGI'),"
        " n AS (SELECT tid, count(DISTINCT src) AS k FROM hit GROUP BY tid)"
        " UPDATE text SET cited_by = (SELECT k FROM n WHERE tid = text.id)"
        " WHERE source = 'EU' AND id IN (SELECT tid FROM n)"
    )
    acts, cited = Counter(), Counter()
    council = []
    for i, subjects, role, k in db.execute(
        "SELECT id, subjects, role, cited_by FROM text WHERE source = 'EU' AND in_force"
    ):
        own = {s[:4] for s in subjects.split()}
        acts.update(own)
        cited.update(own if k else ())
        if role == "council":
            council.append((i, own))
    chosen = [(i,) for i, own in council if any(cited[s] >= max(3, acts[s] / 10) for s in own)]
    db.executemany("UPDATE text SET role = 'council, cited subject' WHERE id = ?", chosen)
    db.execute("COMMIT")
    major = f"SELECT count(*) FROM text WHERE {MAJOR_EU}"
    named = "SELECT count(*) FROM text WHERE source = 'EU' AND in_force AND cited_by > 0"
    return {
        "EU acts in force cited by French law": db.execute(named).fetchone()[0],
        "EU acts marked as major": db.execute(major).fetchone()[0],
    }


def build_graph(path: Path, aliases: dict[str, str]) -> Counter:
    """Resolve every citation of the corpus and store the edges."""
    import gc

    global _resolver
    start = time.monotonic()
    count: Counter = Counter()
    db = connect(path, write=True)
    db.isolation_level = None
    # The workers read while this process writes, which the default journal does not allow.
    db.execute("PRAGMA journal_mode = WAL")
    _resolver = Resolver(db, aliases)
    print(f"  corpus loaded, {time.monotonic() - start:.0f}s", flush=True)
    gc.freeze()  # so that workers do not copy the shared memory when collecting garbage

    def results(pool) -> Iterator[Result]:
        for i, r in enumerate(pool.imap_unordered(_process, _chunks(_resolver.corpus)), 1):
            for e in r[0]:
                count[f"edges {'+'.join(sorted(e.sources))} -> {e.dst_kind}"] += 1
            for u in r[2]:
                count[f"unresolved: {u.reason.split(':')[0]}"] += 1
            count["official links ignored"] += len(r[3])
            if i % 500 == 0:
                print(f"  {i} chunks, {time.monotonic() - start:.0f}s", flush=True)
            yield r

    try:
        with mp.get_context("fork").Pool(workers(), _attach, (path,)) as pool:
            write_graph(db, results(pool))
        count.update(rank_eu(db))
    finally:
        _resolver = None
        gc.unfreeze()
        try:
            db.execute("PRAGMA journal_mode = DELETE")
        except sqlite3.OperationalError:  # another program is reading: harmless, all is saved
            print("  database in use elsewhere: its -wal file stays until the next run")
        db.close()
    return count
