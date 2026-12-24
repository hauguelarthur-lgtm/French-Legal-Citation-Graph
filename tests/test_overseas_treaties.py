# ruff: noqa: E501
"""Codes of New Caledonia and French Polynesia, treaties from several sources, old EU numbering."""

from collections import Counter
from pathlib import Path

import pytest
import yaml
from lxml import etree

from legal_graph.cases import european
from legal_graph.config import CODES_FILE
from legal_graph.ingest import ocr, treaties, treaty_texts
from legal_graph.ingest.overseas import Unit, _articles, nc_lines, read_nc
from legal_graph.parse.plain import to_articles, units
from legal_graph.refs.parse import ReferenceParser

NC_PAGES = """NOUVELLE-CALÉDONIE
Code du travail

Mis à jour le 3 juin 2026

Titre I : Des principes

Article Lp. 111-1
La loi s'applique à tous les
salariés du secteur privé.

Les accords la complètent.
Code du travail · Mis à jour le 3 juin 2026                                  1/2
\fLes accords la complètent.

Article R. 111-2
Un arrêté du gouvernement fixe la liste.
Code du travail · Mis à jour le 3 juin 2026                                  2/2
"""


def test_line_repeated_on_the_next_page_is_read_once():
    assert sum("Les accords" in x for x in nc_lines(NC_PAGES)) == 1


def test_articles_of_a_local_code():
    name, day, found = read_nc(NC_PAGES)
    assert (name, day) == ("Code du travail", "2026-06-03")
    assert [(u.num, u.lines) for u in found] == [
        ("Lp. 111-1", ["La loi s'applique à tous les salariés du secteur privé.", "Les accords la complètent."]),
        ("R. 111-2", ["Un arrêté du gouvernement fixe la liste."]),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("lines", "kept"),
    [
        (["[Abrogé]."], 0),
        (["Abrogés."], 0),
        (["Article abrogé", "Titre supprimé"], 0),  # what is left of the next heading
        ([], 0),
        (["Sont abrogés :", "1° La délibération n° 12."], 1),
        (["Le deuxième alinéa de l'article L. 251-7 est supprimé."], 1),
    ],
)
def test_repealed_articles_of_a_local_code_are_left_out(lines, kept):
    found = [Unit("L. 1", lines=lines)]
    assert len(_articles("NC-x", found, "2026-06-03", "", "2026-11-08")[0]) == kept


@pytest.fixture(scope="module")
def local():
    p = ReferenceParser(
        yaml.safe_load(CODES_FILE.read_text(encoding="utf-8")),
        local_codes={"NC": {"code de commerce": ["NC-commerce"]}},
    )
    p.place = "NC"
    return p


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("l'article L. 121-1 du code de commerce applicable en Nouvelle-Calédonie", "NC-commerce"),
        ("l'article 12 de la loi du pays n° 2012-1", "LOI_DU_PAYS:NC:2012-1"),
    ],
)
def test_a_local_code_cites_local_law(local, line, text):
    local.reset()
    [ref] = [r for r in local.parse(line) if r.kind == "article"]
    assert ref.text.id == text


AKN = '<akomaNtoso xmlns="http://docs.oasis-open.org/legaldocml/ns/akn/3.0">{}</akomaNtoso>'


@pytest.mark.parametrize(
    ("rows", "bound"),
    [
        ("<tr><td><p>France</p></td><td><p>28 juin 1951</p></td></tr>", True),
        ("<tr><td><p>France</p></td><td><p>1919</p></td></tr>", True),
        ("<tr><td><p>France</p></td><td><p>Tunisie</p></td></tr>", True),
        ("<tr><td><p>France</p></td><td><p>12 500 000</p></td><td><p>3,5</p></td></tr>", False),
        ("<tr><td><p>Suisse</p></td><td><p>1919</p></td></tr>", False),
    ],
)
def test_france_must_be_listed_as_a_party(rows, bound):
    root = etree.fromstring(AKN.format(f"<table>{rows}</table>"))
    assert treaties.binds_france(root) is bound


def _treaty(tid, title, day, words):
    return treaties.make(tid, title, day, "", units(["Article 1", words, "Article 2", words[::-1]]))


def test_same_treaty_under_two_dates_is_kept_once():
    words = " ".join(f"mot{i}" for i in range(60))
    title = "Convention relative aux droits de l'enfant"
    kept = treaties.Consolidated([_treaty("RS-1", title, "1989-11-20", words)])
    text, articles = _treaty("TR-1", title + ", signée à New York", "1990-01-26", words)
    assert kept.same_as(text, articles).id == "RS-1"
    other = " ".join(f"autre{i}" for i in range(60))
    assert kept.same_as(*_treaty("TR-2", title, "1990-01-26", other)) is None


def test_words_cut_at_the_end_of_a_line_are_put_together():
    known = Counter(
        {"maritime": 9, "navigation": 9, "la": 99, "pêche": 9, "par": 99, "tout": 99, "partout": 9}
    )
    assert treaty_texts.rejoin(["la navigation mari", "time ou la pêche"], known) == [
        "la navigation maritime",
        "ou la pêche",
    ]
    assert treaty_texts.rejoin(["fixé par", "tout Membre"], known) == ["fixé par", "tout Membre"]


def test_treaty_series_page():
    text = (
        "Convention (n° 999)\f1949      Nations Unies — Recueil des Traités       55\n\n"
        "                    Article 1\n     Le travail est libre2.\n"
        "     1 Pour la date d'entrée en vigueur, voir page 203.\n     8 Autre note.\n"
        "\f1949      Nations Unies — Recueil des Traités       57\n\n"
        "                    Article là\n     Il est protégé.\n     Le texte qui précède est authentique.\n     Fait foi.\n"
    )
    found = units(treaty_texts.body(text, Counter()))
    assert [(u.num, u.lines) for u in found] == [
        ("1", ["Le travail est libre."]), ("2", ["Il est protégé."]),
    ]  # fmt: skip
    assert len(to_articles("UN-1", found, "1949-01-01")) == 2


def test_eu_treaty_numbering_before_1999(tmp_path: Path):
    page = tmp_path / "treaty.html"
    page.write_text(
        "<p>Article 28 (ex-article 30)</p><p>Article 12 (ex-Article 6)</p>"
        "<p>Article 56 (ex-article 73 B)</p>", encoding="utf-8"
    )  # fmt: skip
    assert european.before_1999(page) == {"30": "28", "6": "12", "73B": "56"}
    # the article 7 of Rome became article 6 in Maastricht; the capital movements were rewritten
    assert european.MOVED_1992["7"] == "6"
    assert {"67", "73", "128"} <= european.REWRITTEN_1992


def test_numbers_are_checked_with_the_text_already_in_the_pdf():
    # Tesseract takes 3 for 8, never the reverse, and may add the call of a footnote
    assert (
        ocr.second_reader("les articles 17 à 28", "les articles 17 a 23") == "les articles 17 à 23"
    )
    assert ocr.second_reader("en 1935", "en 1985") == "en 1935"
    assert ocr.second_reader("l'article 835 de", "l'article 35 de") == "l'article 35 de"


def test_lines_of_a_scan():
    known = Counter(
        {"intéressées": 9, "réparation": 9, "assurance": 9, "invalidité": 9, "les": 900}
    )
    text = (
        "les répa-\nration mtéressées\nl'assurance-\ninvalidité\nh) L'un\n1) L'autre\n1949 Nations"
    )
    found = ocr.lines_of(text, known).split("\n")
    assert found[0].strip() == "les réparation"
    assert "intéressées" in found[1]
    assert found[2].strip() == "l'assurance-invalidité"
    assert found[-2].strip() == "i) L'autre"


def test_calls_of_notes_are_removed_but_not_references():
    text = "\f      Article 1\n  La Constitution 1, à l'article 2, paragraphes 2, 3 et 4.\n"
    (line,) = treaty_texts.body(text, Counter())[1:]
    assert line == "La Constitution, à l'article 2, paragraphes 2, 3 et 4."


@pytest.mark.parametrize(
    ("lines", "title", "first"),
    [
        (["Coût et financement", "de la surveillance", "Les Parties paient."],
         "Coût et financement de la surveillance", "Les Parties paient."),
        (["Le présent accord entrera en vigueur", "à la date de sa signature."],
         "", "Le présent accord entrera en vigueur à la date de sa signature."),
        (["Objectifs", "l. Les Parties coopèrent."], "Objectifs", "1. Les Parties coopèrent."),
    ],
)  # fmt: skip
def test_title_cut_in_two(lines, title, first):
    found = units(["Article 1", *lines])[-1]
    assert (found.title, found.lines[0]) == (title, first)


def test_misread_headings_and_numbers_of_a_scan():
    lines = ["Article 1", "x", "Article Il", "x", "Article 27", "x", "Article 5", "x", "Article 6"]
    found = [x for x in treaty_texts.renumber(lines) if x != "x"]
    assert found == ["Article 1", "Article 2", "Article 3", "Article 5", "Article 6"]
    text = (
        "Article 16\nles articles 1, 2, 8 et 4, nonobstant l'article 18 ci-dessus, articles 7 et 8"
    )
    assert treaty_texts.eights(text).endswith(
        "les articles 1, 2, 3 et 4, nonobstant l'article 13 ci-dessus, articles 7 et 8"
    )


def test_marks_read_as_other_signs():
    text = "Article 4\n!. Un\n2, Deux\na) x\n£) y\n“ c) z\n, 3. Trois\n&. Quatre\n— tiret"
    assert ocr.marks(text).split("\n")[1:] == [
        "1. Un", "2. Deux", "a) x", "b) y", "c) z", "3. Trois", "4. Quatre", "— tiret"
    ]  # fmt: skip
