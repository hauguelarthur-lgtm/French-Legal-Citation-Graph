import sqlite3
import zlib
from datetime import date
from types import SimpleNamespace

import pytest
import yaml

from legal_graph.config import CODES_FILE
from legal_graph.graph.build import neighbourhood, text_graph
from legal_graph.graph.contents import add_contents
from legal_graph.ingest.versions import SCHEMA
from legal_graph.models import Alinea, Article, RawLink, Section
from legal_graph.models import Text as LegalText
from legal_graph.refs.corpus import order_key
from legal_graph.refs.parse import ReferenceParser, canon, numeral
from legal_graph.refs.resolve import MAX_RANGE, Resolver, build_graph
from legal_graph.store import CorpusWriter, article_rows, connect
from legal_graph.ui.pyvis_view import render

CPC, CC, COJ = "LEGITEXT000006070716", "LEGITEXT000006070721", "LEGITEXT000006071164"
NAMES = yaml.safe_load(CODES_FILE.read_text(encoding="utf-8"))


def parse(*lines):
    p = ReferenceParser(NAMES)
    return [r for line in lines for r in p.parse(line)]


def nums(*lines):
    return [(r.num, r.text.id if r.text else None) for r in parse(*lines) if r.kind == "article"]


def sel(text):
    return [(s.kind, s.value, s.within) for s in parse(text)[0].selectors]


# --- parsing --------------------------------------------------------------------------------


def test_lists_ranges_and_codes():
    assert nums("aux articles 390,391 et 494-3 du code civil") == [
        ("390", CC), ("391", CC), ("494-3", CC),
    ]  # fmt: skip
    r = parse("les articles 517-2 à 517-4 et 10 jours après")
    assert [(x.num, x.num_end) for x in r] == [("517-2", "517-4")]
    assert parse("les articles 26 et suivants")[0].onward


def test_same_code_and_change_of_code_inside_a_list():
    travail = NAMES["Code du travail"]
    assert nums("aux articles L. 3253-2 du code du travail et L. 5 du même code") == [
        ("L3253-2", travail), ("L5", travail),
    ]  # fmt: skip


def test_local_code_is_not_the_national_one():
    assert nums("l'article 73 du code civil local")[0][1] == "LOCAL:code civil"


def test_typos_in_code_names():
    assert nums("l'article 1007 du code civilest formée")[0][1] == CC


def test_laws_and_regulations():
    assert nums("article 4 de la directive (UE) 2024/1069 du 11 avril 2024")[0] == (
        "4", "DIRECTIVE:2024/1069",
    )  # fmt: skip
    assert nums("l'article 17 de la loi du 30 juin 1878")[0][1] == "LOI:1878-06-30"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("au troisième alinéa de l'article 472", [("ord", 3, None)]),
        ("aux deuxième à quatrième alinéas de l'article 5",
         [("ord", 2, None), ("ord", 3, None), ("ord", 4, None)]),
        ("aux alinéas 2 et 3 de l'article 93", [("ord", 2, None), ("ord", 3, None)]),
        ("au a) du 3° de l'article 7", [("mark", "a)", "3°")]),
        ("aux 1° et 2° du II de l'article 5", [("mark", "1°", "II"), ("mark", "2°", "II")]),
        ("aux 1° à 3° de l'article 5",
         [("mark", "1°", None), ("mark", "2°", None), ("mark", "3°", None)]),
        ("de l'article 1836 (2e alinéa)", [("ord", 2, None)]),
        ("aux deux premiers alinéas de l'article 5", [("first", 2, None)]),
    ],
)  # fmt: skip
def test_selectors(text, expected):
    assert sel(text) == expected


def test_list_continued_on_the_following_lines():
    lines = ["s'appliquent les articles :", "1° 1446,1447 (alinéa 2) ;", "2° 1452 à 1458, etc."]
    assert [n for n, _ in nums(*lines)] == ["1446", "1447", "1452"]
    assert nums("1° 1446 euros")  == []  # fmt: skip


def test_section_chains_only_go_outwards():
    refs = parse("du titre II du livre III, de la section 1 du chapitre IX du présent titre")
    assert [(r.chain, r.anchor) for r in refs] == [
        ((("titre", "2"), ("livre", "3")), None),
        ((("section", "1"), ("chapitre", "9")), "titre"),
    ]
    assert parse("le paragraphe 4 de l'article 57")[0].kind == "article"


def test_text_that_is_not_a_reference():
    assert parse("estimatif, article par article, dans le présent article et cet article") == []


def test_numeral():
    assert [numeral(x) for x in ("Ier", "IV", "XIX", "II bis", "1er")] == [
        "1", "4", "19", "2 bis", "1",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("les articles 150 U, 150-0 B ter et 1635 bis Q du CGI",
         ["150 U", "150-0 B ter", "1635 bis Q"]),
        ("les articles R.* 421-1 et LO 274", ["R421-1", "LO274"]),
        ("les articles 5 ET 6", ["5", "6"]),
        ("l'article L. 16 B du livre des procédures fiscales", ["L16 B"]),
    ],
)  # fmt: skip
def test_number_formats(text, expected):
    assert [n for n, _ in nums(text)] == expected


def test_one_spelling_per_number():
    assert canon("Article R.* 1 bis") == canon("R1 bis") == "R1BIS"
    assert canon("1er") == "1"


def test_order_of_articles():
    expected = ["39", "39 A", "39 bis", "39 bis A", "39 decies", "39 undecies", "40"]
    assert sorted(reversed(expected), key=order_key) == expected
    assert order_key("Annexe") is None


def test_other_ways_to_name_a_text():
    assert nums("l'article 39 du CGI")[0][1] == NAMES["Code général des impôts"]
    assert nums("l'article 34 de la Constitution")[0][1] == "CONSTITUTION"
    assert parse("l'article 5 du présent décret")[0].text.kind == "own"
    travail = "l'article L. 1 du code du travail", "l'article L. 2 du code précité"
    assert nums(*travail)[1][1] == NAMES["Code du travail"]
    assert parse("l'article 12 du protocole")[0].text.kind == "unknown"


def test_back_reference_needs_the_same_kind_of_text():
    law = "l'article 1 de la loi n° 78-17 du 6 janvier 1978"
    assert nums(law, "l'article 2 de la même loi")[1][1] == "LOI:78-17"
    assert nums(law, "l'article 2 de la loi")[1][1] == "LOI:78-17"
    for other in ("du décret", "de la loi du 25 ventôse an XI", "de la loi de finances pour 1986"):
        assert parse(law, f"l'article 2 {other}")[-1].text.kind == "unknown", other


def test_annexed_deliberation_is_not_the_text_itself():
    p = ReferenceParser(NAMES)
    p.nature = "ARRETE"
    assert p.parse("l'article 2 de la présente délibération")[0].text.kind == "unknown"
    p.nature = "DELIBERATION"
    assert p.parse("l'article 2 de la présente délibération")[0].text.kind == "own"


def test_adjective_before_the_date():
    assert parse("prévu par le décret susvisé du 26 mai 1955")[0].text.id == "DECRET:1955-05-26"
    assert parse("la loi modifiée n° 78-17 du 6 janvier 1978")[0].text.id == "LOI:78-17"


def test_headings_are_not_references():
    assert parse("TITRE II", "Article 4 - Durée", "Articles 1er et 2") == []


def test_former_articles():
    assert parse("les anciens articles 23 à 30 reproduits")[0].text.kind == "unknown"


# --- resolution, on a small made-up corpus ----------------------------------------------------

LAW, ARR1, ARR2 = "JORFTEXT1", "JORFTEXT2", "JORFTEXT3"
TEXTS = {
    CPC: ("CODE", "", "2999-01-01", "Code de procédure civile"),
    CC: ("CODE", "", "2999-01-01", "Code civil"),
    LAW: ("LOI", "78-17", "1978-01-06", "Loi n° 78-17 du 6 janvier 1978 relative à l'informatique"),
    ARR1: ("ARRETE", "", "2010-03-05", "Arrêté du 5 mars 2010 relatif aux conditions de travail"),
    ARR2: ("ARRETE", "", "2010-03-05", "Arrêté du 5 mars 2010 fixant le modèle du certificat"),
}


def make(num, text, code=CPC, links=(), sections=("Titre Ier : A",)):
    aid = f"{code[-3:]}-{num}"
    alineas = [
        Alinea(id=f"{aid}#{i}", article_id=aid, n=i, n_main=i, marker=None, parent_id=None, text=t)
        for i, t in enumerate(text.split("\n"), 1)
    ]
    return Article(
        id_legi=aid, text_id=code, num=num, etat="VIGUEUR", date_debut=date(2000, 1, 1),
        date_fin=date(2999, 1, 1), nota="", alineas=alineas,
        path=[Section(id=f"{code[-3:]}-{s}", title=s) for s in sections],
        links=[RawLink(article_id=aid, direction=d, target_id=t, target_text_id=c, target_num=n)
               for d, t, c, n in links],
    )  # fmt: skip


@pytest.fixture
def corpus(tmp_path):
    def write(*articles):
        path = tmp_path / "x.sqlite"
        w = CorpusWriter(path)
        for a in articles:
            w.add(article_rows(a))
        used = {a.text_id for a in articles}
        w.finish(
            [(LegalText(id=i, nature=n, num=num, date=d, nor="", short="", title=t), i in used)
             for i, (n, num, d, t) in TEXTS.items()],
            {},
        )  # fmt: skip
        return path

    return write


@pytest.fixture
def solve(corpus):
    def run(*articles):
        r = Resolver(connect(corpus(*articles)), NAMES)
        parts = [r.process(t) for t in sorted({a.text_id for a in articles})]
        return SimpleNamespace(
            edges=[e for p in parts for e in p[0]],
            external=[x for p in parts for x in p[1]],
            unresolved=[u for p in parts for u in p[2]],
            ignored=[x for p in parts for x in p[3]],
        )

    return run


def pairs(r):
    return sorted((e.src_article, e.dst) for e in r.edges)


def test_range_follows_the_code_not_arithmetic(solve):
    arts = [make(n, "x") for n in ("10", "10-1", "11", "12")]
    r = solve(make("1", "les articles 10 à 11"), *arts)
    assert [d for _, d in pairs(r)] == ["716-10", "716-10-1", "716-11"]


def test_too_wide_a_range_is_logged_not_expanded(solve):
    arts = [make(str(n), "x") for n in range(10, 11 + MAX_RANGE)]
    r = solve(make("1", f"les articles 10 à {10 + MAX_RANGE}"), *arts)
    assert r.edges == [] and "too wide" in r.unresolved[0].reason


def test_old_official_target_confirms_the_regex(solve):
    link = ("source", "OLD-VERSION", CPC, "2")
    r = solve(make("1", "selon l'article 2", links=[link]), make("2", "x"))
    (e,) = r.edges
    assert (e.dst, e.sources, e.confidence, e.raw_target_id) == (
        "716-2", ["regex", "official"], 1.0, "OLD-VERSION",
    )  # fmt: skip


def test_official_link_without_support_in_the_text_is_ignored(solve):
    r = solve(make("1", "rien", links=[("source", "716-2", CPC, "2")]), make("2", "x"))
    assert r.edges == [] and len(r.ignored) == 1


def test_official_link_to_the_wrong_code_is_ignored(solve):
    link = ("source", "721-2", CC, "2")
    r = solve(make("1", "selon l'article 2", links=[link]), make("2", "x"), make("2", "y", CC))
    assert pairs(r) == [("716-1", "716-2")]


def test_code_named_later_is_settled_by_the_official_link(solve):
    text = "aux articles 2 et 3 et à l'article 4 du code civil"
    both = [make(n, "x", c) for n in "234" for c in (CPC, CC)]
    assert pairs(solve(make("1", text), *both))[0] == ("716-1", "716-2")
    links = [("source", "?", CC, "2"), ("source", "?", CC, "3")]
    assert [d for _, d in pairs(solve(make("1", text, links=links), *both))] == [
        "721-2", "721-3", "721-4",
    ]  # fmt: skip


def test_neighbours_alineas_and_self(solve):
    r = solve(
        make("1", "a\nb\nc"),
        make("2", "le deuxième alinéa de l'article précédent"),
        make("3", "les articles 1 à 3"),
        make("4", "le neuvième alinéa de l'article 1"),
    )
    got = {(e.src_article, e.dst, e.dst_alinea) for e in r.edges}
    assert got == {
        ("716-2", "716-1", "716-1#2"), ("716-3", "716-1", None), ("716-3", "716-2", None),
        ("716-4", "716-1", None),
    }  # fmt: skip
    assert any("alinéa not found" in e.rule for e in r.edges)


def test_missing_article_is_reported(solve):
    r = solve(make("1", "l'article 99 et l'article 2"), make("2", "x"))
    assert [u.reason for u in r.unresolved] == ["article not in force on the reference date"]


def test_section_target(solve):
    deep = ("Titre Ier : A", "Chapitre II : B")
    r = solve(make("1", "au chapitre II du présent titre"), make("2", "x", sections=deep))
    assert (r.edges[0].dst, r.edges[0].dst_kind) == ("716-Chapitre II : B", "section")


def test_law_found_by_number(solve):
    r = solve(make("1", "l'article 2 de la loi n° 78-17 du 6 janvier 1978"), make("2", "x", LAW))
    assert pairs(r) == [("716-1", "XT1-2")]


def test_arretes_of_the_same_day_are_told_apart_by_their_title(solve):
    arretes = make("1", "x", ARR1), make("1", "y", ARR2)
    ref = "l'article 1er de l'arrêté du 5 mars 2010"
    assert pairs(solve(make("1", f"{ref} fixant le modèle du certificat"), *arretes)) == [
        ("716-1", "XT3-1")
    ]
    r = solve(make("1", ref), *arretes)
    assert r.edges == [] and r.unresolved[0].reason == "several texts share this date"
    # another arrêté of that day, which LEGI does not have
    r = solve(make("1", f"{ref} portant nomination de juges"), *arretes)
    assert [e.dst_kind for e in r.edges] == ["external"]


def test_article_of_a_repealed_text_is_a_leaf(solve):
    r = solve(make("1", "l'article 2 de la loi n° 78-17"))
    assert (r.edges[0].dst, r.edges[0].dst_kind) == (f"{LAW}|2", "external")
    assert "no longer in force" in r.edges[0].rule


def test_number_used_twice_in_a_text(solve):
    """A decree and the statute annexed to it both have an article 1 and 2."""
    annex = ("Annexe",)
    r = solve(
        make("1", "l'article 2", LAW, sections=()),
        make("2", "x", LAW, sections=()),
        make("3", "l'article 2", LAW, sections=annex),
        make("2 ", "y", LAW, sections=annex),
    )
    assert pairs(r) == [("XT1-1", "XT1-2"), ("XT1-3", "XT1-2 ")]


def test_statute_refers_to_the_statutory_half_of_a_code(solve):
    halves = (
        make("L1", "x", CC, sections=("Partie législative", "Titre II : A")),
        make("R1", "x", CC, sections=("Partie réglementaire", "Titre II : B")),
    )
    ref = "le titre II du code civil"
    assert [e.dst for e in solve(make("5", ref, LAW), *halves).edges] == ["721-Titre II : A"]
    r = solve(make("5", ref, ARR1), *halves)
    assert r.edges == [] and r.unresolved[0].reason == "section not found or ambiguous"


def test_amending_text_does_not_cite_its_own_articles(solve):
    line = "3° L'article 2 est remplacé par les dispositions suivantes :"
    r = solve(make("1", line, LAW), make("2", "x", LAW))
    assert r.edges == [] and r.unresolved[0].reason == "article of the text being amended"
    assert len(solve(make("1", line), make("2", "x")).edges) == 1  # codes do not amend


def test_own_section_is_not_a_citation(corpus):
    """CPC art. 1506: "sous réserve des dispositions du présent titre"."""
    own, other = ("Titre II : A",), ("Titre II : A", "Chapitre II : B")
    path = corpus(
        make("1", "sous réserve du présent titre", sections=own),
        make("2", "le chapitre II du présent titre", sections=own),
        make("3", "x", sections=other),
    )
    build_graph(path, NAMES)
    db = connect(path)
    types = dict(db.execute("SELECT src_article, type FROM edge"))
    assert types == {"716-1": "OWN_SECTION", "716-2": "CITES"}
    assert set(neighbourhood(db, "716-1")[0]) == {"716-1"}


def test_only_articles_lead_further(corpus, tmp_path):
    """A title is not drawn as an article, and sharing a title or a text relates nothing."""
    path = corpus(
        make("1", "le chapitre II du présent titre et la loi n° 78-17", sections=("Titre II : A",)),
        make("2", "le chapitre II du présent titre", sections=("Titre II : A",)),
        make("3", "x", sections=("Titre II : A", "Chapitre II : B")),
        make("4", "la loi n° 78-17"),
        make("1", "x", LAW),
    )
    build_graph(path, NAMES)
    g, left_out = neighbourhood(connect(path), "716-1", depth=3)
    assert set(g) == {"716-1", LAW} and left_out == 0
    assert g.nodes["716-1"]["parts"] == ["chapitre II du présent titre → Chapitre II : B"]
    render(g, tmp_path / "g.html", root="716-1")
    assert "Also refers to: chapitre II" in (tmp_path / "g.html").read_text(encoding="utf-8")


def test_whole_and_repealed_texts_can_be_read(corpus):
    path = corpus(
        make("1", "la loi n° 78-17"), make("10", "dix", LAW), make("2", "deux", LAW),
    )  # fmt: skip
    build_graph(path, NAMES)
    db = connect(path)
    g, _ = neighbourhood(db, "716-1")
    for n in ("OLD|5", "OLD", "UNKNOWN"):
        g.add_node(n, kind="external", label=n)
    past = sqlite3.connect(":memory:")
    past.executescript(SCHEMA)
    rows = [("a", "5", "2000-01-01", "2010-01-01", "first"), ("b", "5", "2010-01-01", "2019-01-01",
            "last"), ("c", "6", "2000-01-01", "2020-01-01", "six")]  # fmt: skip
    for i, num, start, end, body in rows:
        past.execute("INSERT INTO version VALUES (?,?,?,?,?,?,?,?)",
                     (i, "OLD", num, num, start, end, "",
                      zlib.compress(body.encode())))  # fmt: skip
    add_contents(db, g, past, "2026-11-08")
    assert g.nodes[LAW]["body"] == "Art. 2: deux\n\nArt. 10: dix"
    assert g.nodes["OLD|5"]["body"] == "No longer in force since 2019-01-01. Last wording:\n\nlast"
    assert "since 2020-01-01" in g.nodes["OLD"]["body"] and "Art. 6: six" in g.nodes["OLD"]["body"]
    assert g.nodes["UNKNOWN"]["body"] == "The wording is not in the database."


def test_short_form_of_a_range(solve):
    arts = [make(f"L1-{n}", "x") for n in (6, 7, 8, 9)]
    assert len(solve(make("L5", "les articles L. 1-7 à 9"), *arts).edges) == 3


def test_whole_corpus_run_then_view(corpus, tmp_path):
    path = corpus(
        make("1", "l'article 2"), make("2", "l'article 3 et la loi n° 78-17"), make("3", "x"),
        make("4", "x"), make("1", "l'article 2 du code de procédure civile", LAW),
    )  # fmt: skip
    build_graph(path, NAMES)
    count = build_graph(path, NAMES)  # running it again replaces the graph
    assert count["edges regex -> article"] == 3 and count["edges regex -> text"] == 1
    db = connect(path)
    g, left_out = neighbourhood(db, "716-2")
    assert set(g) == {"716-1", "716-2", "716-3", LAW, "XT1-1"} and left_out == 0
    assert set(neighbourhood(db, "716-3")[0]) == {"716-2", "716-3"}
    small, left_out = neighbourhood(db, "716-2", max_nodes=3)
    assert len(small) == 3 and left_out == 2
    assert set(text_graph(db, CPC)) == {"716-1", "716-2", "716-3"}
    render(g, tmp_path / "g.html", root="716-2", note="Around art. 2")
    page = (tmp_path / "g.html").read_text(encoding="utf-8")
    assert "art. 3" in page and "<br>Around art. 2</p>" in page
