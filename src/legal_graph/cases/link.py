"""Link each decision to the articles in force today.

1. Which version did the court apply? The one it names ("dans sa rédaction issue de…"), otherwise
   the one in force on the day of the decision. The facts are older than the decision, so the
   versions of the preceding years are considered too: when they lead to different articles of
   today, the choice needs evidence in the decision's own words, or the citation is left out.
2. What has that version become? The same article, or the one that official concordances give.
   The two texts are compared: the same number may hold another rule today (art. 1382).

Everything left out is logged in `not_linked`, with its reason.
"""

import math
import re
import sqlite3
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache

from legal_graph.cases.cite import Mention
from legal_graph.refs.corpus import Corpus, subject
from legal_graph.refs.parse import canon, fold

LOOK_BACK = 10  # years between the facts and the decision
# Two wordings of one rule share many word pairs. Neighbouring articles of a code share few, but
# often the same vocabulary: hence a higher bar for vocabulary (see `_goes_on`).
PAIRS, TOPICS, DRIFT = 0.35, 0.6, 0.4
RENUMBERED = 0.15  # shared word pairs, when an official concordance already links the two
REFORM = 20  # articles of one text changed on one day: numbers may have been given to new rules
RARE = 0.2  # likeness on rare words, needed when an article was both renumbered and rewritten
MAIN = 0.4  # share of a split article that its main successor must have taken over
MOVED = 0.6  # the same, for a text found under another number without any concordance
OLD_NAMES = {"code rural et de la peche maritime": "code rural"}
STOP = set(
    "le la les l un une des du de d a au aux en et ou par pour que qui quoi dont dans sur sans "
    "sous ce cet cette ces son sa ses leur leurs il elle ils elles est sont etre ete ne pas se s "
    "n y si avec qu plus article articles alinea code loi present presente meme tout toute tous "
    "toutes lorsque lorsqu peut peuvent".split()
)


@dataclass(frozen=True)
class Version:
    id: str
    text_id: str
    num: str
    start: str
    end: str
    laws: str
    body: str


@dataclass(frozen=True)
class Link:
    article: str  # in force today
    version: str  # the version the court applied, as far as is known
    changed: bool
    similarity: float
    rule: str


@lru_cache(maxsize=20000)
def words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", fold(s))


def shared(a: str, b: str) -> float:
    """Share of the shorter text's word pairs that the longer one also has."""
    x, y = words(a), words(b)
    p, q = Counter(zip(x, x[1:], strict=False)), Counter(zip(y, y[1:], strict=False))
    least = min(sum(p.values()), sum(q.values()))
    return sum((p & q).values()) / least if least else float(x == y)


def covered(old: str, new: str) -> float:
    """Share of the old text's word pairs that the new text has kept."""
    x, y = words(old), words(new)
    p, q = Counter(zip(x, x[1:], strict=False)), Counter(zip(y, y[1:], strict=False))
    return sum((p & q).values()) / (sum(p.values()) or 1)


@lru_cache(maxsize=20000)
def topics(s: str) -> set[str]:
    """The vocabulary, reduced to the beginning of each word ("condamne", "condamnation")."""
    return {w[:5] for w in words(s) if w not in STOP and len(w) > 3 and not w.isdigit()}


def vocabulary(a: str, b: str) -> float:
    x, y = topics(a), topics(b)
    least = min(len(x), len(y))
    return len(x & y) / least if least >= 4 else 0.0


class Linker:
    def __init__(self, corpus: sqlite3.Connection, versions: sqlite3.Connection, today: str):
        self.corpus, self.versions, self.today = corpus, versions, today
        self.texts = Corpus(corpus, articles=False)
        self._known: Counter | None = None  # word -> number of articles, on a sample
        self._read = 0
        # Several codes have had the same name: Code pénal (1810 and 1994), Code de commerce…
        self.same_name: dict[str, list[str]] = {}
        for t in self.texts.texts.values():
            if t.nature == "CODE" and t.source != "LOCAL":
                name = base_name(t.title)
                self.same_name.setdefault(OLD_NAMES.get(name, name), []).append(t.id)

    def _name(self, text_id: str) -> str:
        name = base_name(self.texts.texts[text_id].title)
        return OLD_NAMES.get(name, name)

    # --- the version applied ----------------------------------------------------------------

    @lru_cache(maxsize=60000)  # noqa: B019 - one linker per process
    def _versions(self, text_id: str, key: str) -> tuple[Version, ...]:
        rows = self.versions.execute(
            "SELECT id, text_id, num, start, end, laws, body FROM version "
            "WHERE text_id = ? AND key = ? ORDER BY start", (text_id, key),
        )  # fmt: skip
        return tuple(Version(*r[:6], zlib.decompress(r[6]).decode()) for r in rows)

    @lru_cache(maxsize=60000)  # noqa: B019
    def _version(self, vid: str) -> Version | None:
        r = self.versions.execute(
            "SELECT id, text_id, num, start, end, laws, body FROM version WHERE id = ?", (vid,)
        ).fetchone()
        return r and Version(*r[:6], zlib.decompress(r[6]).decode())

    def _named(self, found: list[Version], m: Mention) -> Version | None:
        """The version the decision describes by the law that made it, or that replaced it."""
        w = m.wording
        made = [v for v in found if w.law and w.law in v.laws.split()]
        if made:
            if not w.before:
                return made[-1] if len(made) == 1 else made[0]
            older = [v for v in found if v.end <= made[0].start]
            return older[-1] if older else None
        if w.day:  # the version in force when the law was signed is the one it changed
            on_day = [v for v in found if v.start <= w.day < v.end]
            if w.before:
                return on_day[-1] if on_day else None
            later = [v for v in found if w.day <= v.start <= f"{int(w.day[:4]) + 2}{w.day[4:]}"]
            return later[0] if later else None
        return None

    def _treaty(self, key: str, about: str) -> str | None:
        """Which of the treaties of that day? The only one of the kind named ("la convention",
        beside accession agreements), or the one whose own words are in the decision:
        "régimes matrimoniaux", not "contrats d'intermédiaires"."""
        kind = key.split(":")[0]
        found = [i for i in self.texts.by_ref.get(key, ())
                 if (t := self.texts.texts[i]).source == "TREATY" and t.nature == kind]  # fmt: skip
        if len(found) < 2:
            return found[0] if found else None
        words = [subject(self.texts.texts[i].title) for i in found]
        said = subject(about)
        scores = []
        for i, own in zip(found, words, strict=True):
            rare = own - set().union(*(w for w in words if w is not own))
            seen = len(rare & said)
            scores.append((seen / len(rare) if seen >= 2 else 0.0, i))
        scores.sort(reverse=True)
        return scores[0][1] if scores[0][0] >= 0.4 and scores[1][0] <= scores[0][0] / 2 else None

    def link(self, m: Mention, date: str, about: str) -> tuple[list[Link], str]:
        """Return the links, or the reason why there is none."""
        if m.text.kind == "code":
            known = self.texts.texts.get(m.text.id)
            if known and known.source in ("TREATY", "LOCAL"):
                return self.current(known.id, m.num)
            if m.text.id not in self.texts.texts:  # the local codes of Alsace-Moselle
                return [], "code not in the corpus"
            ids = self.same_name.get(self._name(m.text.id), [m.text.id])
        else:
            found, why = self.texts.find_text(m.text.id, m.text.tail, set())
            if why.startswith("several"):
                found = self._treaty(m.text.id, about)
            if not found:  # several laws of one day: often only one has such an article
                having = [t for t in self.texts.by_ref.get(m.text.id, ())
                          if self._versions(t, canon(m.num))]  # fmt: skip
                if len(having) != 1:
                    several = having or why.startswith("several")
                    return [], "several laws of that day" if several else "text not in the corpus"
                found = having[0]
            ids = [found]
            if self.texts.texts[found].source != "LEGI":
                return self.current(found, m.num)
        key = canon(m.num)
        every = sorted((v for i in ids for v in self._versions(i, key)), key=lambda v: v.start)
        if not every:
            return [], "article not found in this text"
        if m.wording:
            v = self._named(every, m)
            if v is None:
                return [], "the version named was not found"
            links = self._today(v, m, about, "version named by the decision")
            return links, "" if links else self._why(v)
        oldest = f"{int(date[:4]) - LOOK_BACK}{date[4:]}"
        near = [v for v in every if v.start <= date and v.end > oldest]
        if not near:
            early = date < every[0].start  # the history kept by LEGI is not always complete
            return [], "older than the versions kept in LEGI" if early else "not in force then"
        applied = [v for v in near if v.end > date] or near[-1:]
        if m.newer:  # "nouveau code": the number may also have existed in the old one
            latest = max(near, key=lambda v: v.start).text_id
            near = [v for v in near if v.text_id == latest]
            applied = [v for v in applied if v.text_id == latest] or near[-1:]
        if m.former and len(near) > 1:
            applied = near[:-1]
        # If two codes of the same name were in force, start from the one that still is.
        applied.sort(key=lambda v: (self.texts.texts[v.text_id].in_force, v.start))
        first = applied[-1]
        links = self._today(first, m, about, "in force on the day of the decision")
        others = [v for v in near if v.id != first.id
                  and (v.text_id == first.text_id or v.end > date or m.former)]  # fmt: skip
        goal = {x.article for x in links}
        rivals = [
            v for v in others
            if not self._goes_on(v, first)
            and {x.article for x in self._today(v, m, about, "")} != goal
        ]  # fmt: skip
        if rivals:
            # The number changed hands in those years: let the decision's words decide.
            scores = sorted(
                ((self.speaks_of(about, v.body), v.start, v) for v in [first, rivals[-1]]),
                key=lambda x: x[:2], reverse=True,
            )  # fmt: skip
            # A version already repealed on that day needs stronger evidence.
            margin = 1.5 if scores[0][2].end > date else 2.5
            if m.became:
                older = self._today(rivals[-1], m, about, "new number given by the decision")
                if older:
                    return older, ""
            if scores[0][0] >= margin * scores[1][0] and scores[0][0] > 0:
                links = self._today(
                    scores[0][2], m, about, "version chosen by the decision's wording"
                )
            elif rivals[-1].text_id == first.text_id:
                return [], "the number changed hands: version not certain"
        return links, "" if links else self._why(first)

    def _why(self, v: Version) -> str:
        heirs = self._heirs(v.id)
        if len(heirs) > 1:
            return "article split since: part not certain"
        if heirs:
            return "renumbered and rewritten since: same rule not certain"
        return "no equivalent in force"

    # --- what it has become -----------------------------------------------------------------

    @lru_cache(maxsize=60000)  # noqa: B019
    def _heirs(self, vid: str) -> tuple[tuple[str, float, bool], ...]:
        """Articles in force that descend from this version: (ID, similarity, moved)."""
        v = self._version(vid)
        found: dict[str, tuple[float, bool]] = {}
        seen, layer = {vid}, [(vid, False)]
        for _ in range(40):  # articles amended every year have long histories
            following = []
            for i, moved in layer:
                x = self._version(i)
                if x is None:
                    continue
                if x.start <= self.today < x.end:
                    equal = words(x.body) == words(v.body)
                    sim = 1.0 if equal else min(shared(v.body, x.body), 0.99)
                    enough = RENUMBERED if moved else PAIRS
                    if sim >= enough or vocabulary(v.body, x.body) >= DRIFT:
                        found[i] = (sim, moved)
                    continue
                steps = [(n, True) for (n,) in self.versions.execute(
                    "SELECT new FROM successor WHERE old = ?", (i,))]  # fmt: skip
                later = [y for y in self._versions(x.text_id, canon(x.num)) if y.start >= x.end][:1]
                # The same number is the same article only if the rule is still recognisable.
                steps += [(y.id, moved) for y in later if self._goes_on(x, y)]
                if not steps and (n := self._elsewhere(x)):
                    steps = [(n, True)]
                for n, o in steps:
                    if n not in seen:
                        seen.add(n)
                        following.append((n, o))
            layer = following
        return tuple((i, s, o) for i, (s, o) in found.items())

    def _goes_on(self, x: Version, y: Version) -> bool:
        """Whether the next version under the same number is still the same rule."""
        if shared(x.body, y.body) >= PAIRS:
            return True
        day = (y.text_id, y.start)
        query = "SELECT count(*) FROM version WHERE text_id = ? AND start = ?"
        if self.versions.execute(query, day).fetchone()[0] > REFORM:
            return False  # neighbouring rules share their vocabulary: it proves nothing here
        return vocabulary(x.body, y.body) >= TOPICS

    @lru_cache(maxsize=300)  # noqa: B019
    def _created(self, text_id: str, day: str) -> tuple[dict, dict]:
        """Articles of a text that began on `day`: their word pairs, and an index of these."""
        pairs: dict[str, set] = {}
        index: dict[tuple, list[str]] = defaultdict(list)
        for i, body in self.versions.execute(
            "SELECT id, body FROM version WHERE text_id = ? AND start = ?", (text_id, day)
        ):
            w = words(zlib.decompress(body).decode())
            pairs[i] = set(zip(w, w[1:], strict=False))
            for p in pairs[i]:
                index[p].append(i)
        return pairs, index

    def _elsewhere(self, x: Version) -> str | None:
        """Where the text of an article went on the day it ended, if exactly one place fits."""
        w = words(x.body)
        mine = set(zip(w, w[1:], strict=False))
        if len(mine) < 12:
            return None
        pairs, index = self._created(x.text_id, x.end)
        hits = Counter(i for p in mine for i in index.get(p, ()))
        most = sorted(hits.items(), key=lambda x: (-x[1], x[0]))[:8]  # same order in every run
        best = sorted(
            ((n / min(len(mine), len(pairs[i])), i) for i, n in most
             if len(pairs[i]) >= 12), reverse=True,
        )  # fmt: skip
        if not best or best[0][0] < MOVED or (len(best) > 1 and best[1][0] > 0.8 * best[0][0]):
            return None
        return best[0][1]

    def _today(self, v: Version, m: Mention, about: str, rule: str) -> list[Link]:
        heirs = list(self._heirs(v.id))
        if m.became:
            said = {canon(n) for n in m.became}
            chosen = [h for h in heirs if canon(self._version(h[0]).num) in said]
            heirs = chosen or heirs
        lines = v.body.split("\n")
        if len(heirs) > 1 and m.alinea and m.alinea <= len(lines):
            # The article was split: follow the alinéa that is cited.
            part = lines[m.alinea - 1]
            scores = [shared(part, self._version(h[0]).body) for h in heirs]
            if max(scores) >= PAIRS:
                heirs = [h for h, s in zip(heirs, scores, strict=True) if s >= 0.7 * max(scores)]
        if len(heirs) > 1:
            rule += ", split into several articles"
            heirs = self._main_part(v.body, heirs, about)
        out = []
        for i, sim, official in heirs:
            if official and sim < PAIRS and not m.became:
                # Concordances also link rules that only share a subject (old 2137 -> 2403).
                if self.likeness(v.body, self._version(i).body) < RARE:
                    continue
            if self._in_corpus(i):
                moved = canon(self._version(i).num) != canon(v.num)
                how = f"{rule}, renumbered" if moved else rule
                how += ", largely rewritten" if sim < PAIRS else ""
                out.append(Link(i, v.id, sim < 1, round(sim, 2), how))
        return out

    def likeness(self, a: str, b: str) -> float:
        """Vocabulary in common, where rare words ("novation") count far more than usual ones."""
        x, y = topics(a), topics(b)

        def size(terms: set[str]) -> float:
            return sum(self.rarity(w) ** 2 for w in terms)

        return size(x & y) / (math.sqrt(size(x) * size(y)) or 1)

    def rarity(self, word: str) -> float:
        if self._known is None:
            self._known = Counter()
            for (body,) in self.versions.execute("SELECT body FROM version WHERE rowid % 50 = 0"):
                self._known.update(topics(zlib.decompress(body).decode()))
                self._read += 1
        return math.log((self._read + 1) / (self._known[word] + 1))

    def speaks_of(self, about: str, body: str) -> float:
        """How much a decision speaks of a rule, rare words first."""
        own = topics(body)
        common = sum(self.rarity(w) ** 2 for w in own & topics(about))
        return common / (math.sqrt(sum(self.rarity(w) ** 2 for w in own)) or 1)

    def _main_part(self, old: str, heirs: list[tuple], about: str) -> list[tuple]:
        """An article was split: the part that took over most of it, if one clearly did.

        The decision's words alone choose the wrong part about half of the time, so they only
        have a veto: nothing is linked if the decision speaks more of another part.
        """
        ranked = sorted(((covered(old, self._version(h[0]).body), h) for h in heirs), reverse=True)
        (most, main), (second, _) = ranked[:2]
        if most < MAIN or most < 2 * second:
            return []
        said = {h[0]: self.speaks_of(about, self._version(h[0]).body) for h in heirs}
        return [main] if said[main[0]] >= max(said.values()) else []

    @lru_cache(maxsize=60000)  # noqa: B019
    def _in_corpus(self, aid: str) -> bool:
        return bool(
            self.corpus.execute("SELECT 1 FROM article WHERE id_legi = ?", (aid,)).fetchone()
        )

    @lru_cache(maxsize=20000)  # noqa: B019
    def _articles(self, text: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = defaultdict(list)
        for aid, num in self.corpus.execute(
            "SELECT id_legi, num FROM article WHERE text_id = ?", (text,)
        ):
            out[canon(num)].append(aid)
        return out

    def current(self, text: str, num: str) -> tuple[list[Link], str]:
        """EU law, treaties, agreements: only today's wording is known, so none is compared."""
        info = self.texts.texts.get(text)
        if info is None or not info.in_force:
            return [], "text not in force, or not in the corpus"
        if text.startswith("CEDH"):
            num = re.split(r"[-.\s§]", num)[0]  # "6-1" and "6.1" are article 6, paragraph 1
        found = self._articles(text).get(canon(num), [])
        if len(found) != 1:
            return [], "several articles share this number" if found else "article not in force"
        aid = found[0]
        if text.startswith("CEDH"):
            return [Link(aid, aid, False, 1.0, "Convention on human rights")], ""
        if info.source == "LOCAL":
            return [
                Link(aid, "", True, 0.0, "code of an overseas territory: wording not compared")
            ], ""
        if info.source != "EU":
            return [Link(aid, "", True, 0.0, "treaty or agreement: wording not compared")], ""
        (version,) = self.corpus.execute(
            "SELECT version FROM text WHERE id = ?", (text,)
        ).fetchone()
        if version.startswith("0"):  # amended since: past wordings of EU law are not available
            return [Link(aid, "", True, 0.0, "EU act amended since: wording not compared")], ""
        return [Link(aid, aid, False, 1.0, "EU act never amended")], ""


def base_name(title: str) -> str:
    """ "Code pénal (ancien)" -> "code penal"."""
    t = re.sub(r"\([^)]*\)|\b(?:ancien|nouveau)\b", " ", fold(title))
    return " ".join(t.strip(" .").split())
