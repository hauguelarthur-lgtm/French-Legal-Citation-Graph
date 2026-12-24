# ruff: noqa: E501
"""Treaties, collective agreements, circulars, administrative and European courts, BOFiP."""

import json

import pytest
import yaml

from legal_graph.cases import european
from legal_graph.cases.bofip import bofip
from legal_graph.cases.build import main_articles
from legal_graph.cases.cite import CitationReader
from legal_graph.cases.read import _admin_court, parse_jade, quoted_law
from legal_graph.config import CODES_FILE
from legal_graph.graph.build import article_label
from legal_graph.ingest import kali
from legal_graph.ingest.cjeu import ruling
from legal_graph.ingest.treaties import in_order
from legal_graph.parse.plain import units
from legal_graph.refs.corpus import subject
from legal_graph.refs.parse import ReferenceParser, canon
from legal_graph.refs.resolve import AMENDING_TITLE

CHILD = {"convention relative aux droits de l'enfant": "RS-0.107"}


@pytest.fixture(scope="module")
def parser():
    return ReferenceParser(yaml.safe_load(CODES_FILE.read_text(encoding="utf-8")), CHILD)


@pytest.mark.parametrize(
    ("line", "text", "num"),
    [
        ("l'article 1er A 2° de la convention de Genève du 28 juillet 1951", "CONVENTION:1951-07-28", "1"),
        ("article 31 de la convention signée à Vienne le 18 avril 1961", "CONVENTION:1961-04-18", "31"),
        ("l'article 3 de la convention internationale relative aux droits de l'enfant", "RS-0.107", "3"),
        ("article 8 de la convention n° 87 de l'Organisation internationale du travail", "CONVENTION:OIT-87", "8"),
        ("l'article 6 de l'accord franco-algérien du 27 décembre 1968", "ACCORD:1968-12-27", "6"),
        ("l'article 8 de la convention européenne de sauvegarde des droits de l'homme et des libertés fondamentales", "CEDH", "8"),
        ("l'article 1er du premier protocole additionnel à la convention européenne de sauvegarde des droits de l'homme", "CEDH-P1", "1"),
        ("l'article 2 du protocole n° 4 à la convention de sauvegarde des droits de l'homme", "CEDH-P4", "2"),
    ],
)  # fmt: skip
def test_treaties_are_cited_by_date_number_or_name(parser, line, text, num):
    parser.reset()
    [ref] = [r for r in parser.parse(line) if r.kind == "article"]
    assert (ref.text.id, ref.num) == (text, num)


def test_the_subject_must_agree_not_only_the_date():
    said = subject("franco-algérien relatif à la circulation")
    assert said & subject("Accord avec l'Algérie relatif à la circulation des personnes")
    assert not said & subject("Accord relatif à l'indemnisation du chômage")


def test_plain_text_is_cut_into_articles_and_annexes():
    lines = ["Les Parties conviennent :", "Article 1er", "Objet", "Le présent accord porte sur A.",
             "Article 2", "Il entre en vigueur demain.", "ANNEXE", "Article 1", "Liste."]  # fmt: skip
    assert [u.num for u in units(lines)] == ["Préambule", "1", "2", "ANNEXE, art. 1"]


def test_old_decrees_are_put_back_in_order():
    pieces = [("d/JORFARTI3.xml", ["Article 3", "c"]), ("d/JORFARTI1.xml", ["Convention"]),
              ("d/JORFARTI5.xml", ["Article 1er", "a"]), ("d/JORFARTI4.xml", ["Article 2", "b"])]  # fmt: skip
    assert in_order(pieces, {})[2::2] == ["a", "b", "c"]


KALI = """<ARTICLE><META><META_COMMUN><ID>KALIARTI1</ID></META_COMMUN></META></ARTICLE>"""


def test_a_file_without_text_is_not_an_agreement():
    assert kali.parse(KALI.encode(), "2026-11-08") is None


JADE = """<TEXTE_JURI_ADMIN><META><META_COMMUN><ID>CETATEXT1</ID></META_COMMUN><META_SPEC>
<META_JURI><DATE_DEC>2015-06-10</DATE_DEC><JURIDICTION>CAA de PARIS</JURIDICTION>
<NUMERO>14PA1</NUMERO><SOLUTION/></META_JURI><META_JURI_ADMIN><FORMATION>1ère chambre</FORMATION>
<PUBLI_RECUEIL>C</PUBLI_RECUEIL></META_JURI_ADMIN></META_SPEC></META><TEXTE><BLOC_TEXTUEL><CONTENU>
Vu la requête, qui soutient l'article 9 du code civil ;<br/>
1. Considérant qu'aux termes de l'article L. 1111-1 du code du travail : « Texte. » ;<br/>
3. Considérant qu'aux termes de l'article L. 1111-2 du même code : « Autre » ;<br/>
2. Considérant que le requérant soutient qu'aux termes de l'article 8 du code civil : « x » ;<br/>
4. Considérant qu'aux termes de l'article L. 761-1 du code de justice administrative : « y » ;<br/>
DECIDE :<br/>Article 1er : aux termes de l'article 7 du code civil la requête est rejetée.
</CONTENU></BLOC_TEXTUEL></TEXTE><LIENS/></TEXTE_JURI_ADMIN>"""


def test_administrative_court_quotes_only_its_own_reasons():
    d = parse_jade(JADE.encode())
    reader = CitationReader(yaml.safe_load(CODES_FILE.read_text(encoding="utf-8")))
    found = [(m.text.label, m.num) for p in d.passages for m in reader.read(p.text)[0]]
    assert found == [("Code du travail", "L1111-1"), ("Code du travail", "L1111-2")]
    assert d.court == "Cour administrative d'appel de Paris" and d.rank > 10


def test_administrative_court_names_and_quotes():
    assert (
        _admin_court("Tribunal Administratif de MARSEILLE") == "Tribunal administratif de Marseille"
    )
    assert quoted_law(
        "aux termes de l'article 3 de la même loi : « a »", "la loi du 1er juillet 1901 ;"
    ) == ["aux termes de l'article 3 de la loi du 1er juillet 1901"]


@pytest.mark.parametrize(
    ("line", "label", "num"),
    [
        ("CGIAN3 38 sexies", "Code général des impôts, annexe III", "38 sexies"),
        ("CGI Livre des procédures fiscales L16", "Livre des procédures fiscales", "L16"),
        ("CGI 39", "Code général des impôts", "39"),
    ],
)
def test_short_names_of_the_tax_code(line, label, num):
    codes = yaml.safe_load(CODES_FILE.read_text(encoding="utf-8")) | {
        "Code général des impôts, annexe III": "X3"
    }
    [m] = CitationReader(codes).read(line)[0]
    assert (m.text.label.split(", CGI")[0], m.num.lower()) == (label, num.lower())


def test_human_rights_judgments_link_what_the_court_decided(tmp_path):
    row = {"itemid": "001-1", "docname": "AFFAIRE X c. FRANCE", "appno": "1/20", "importance": "2",
           "article": "6;6-1;13;41;P1-1", "kpdate": "2020-01-02T00:00:00", "ecli": "",
           "respondent": "FRA", "doctypebranch": "CHAMBER",
           "conclusion": "Non-lieu à examiner l'art. 13;Violation de l'article 6;Non-violation de l'article 1 du Protocole n° 1"}  # fmt: skip
    (tmp_path / "h.json").write_text(
        json.dumps([row, row | {"kpdate": "1990-01-01", "article": "50"}])
    )
    new, old = european.hudoc(tmp_path / "h.json")
    assert [(d.text, d.num) for d in new.direct] == [("CEDH", "6"), ("CEDH-P1", "1")]
    assert old.direct == [] and old.left[0][1] == "numbering before Protocol 11"


def test_eu_court_ruling_is_the_operative_part():
    page = b"<html><body><p>Motifs</p><p>Par ces motifs, la Cour dit pour droit :</p><p>L'article 3 s'oppose.</p><p>Signatures</p></body></html>"  # noqa: E501
    assert ruling(page) == "L'article 3 s'oppose."


def test_guidance_is_linked_to_its_main_articles_only(tmp_path):
    page = "<p>L'article 39 du code général des impôts vise X.</p>" + "<p>L'article</p>" * 3
    page += "<p>L'article 209 du code général des impôts.</p>"
    row = {"type": "Contenu", "identifiant_juridique": "BOI-1", "titre": "Charges", "permalien": "https://x/7-PGP.html",
           "debut_de_validite": "2020-01-01", "contenu_html": page}  # fmt: skip
    (tmp_path / "b.json").write_text(json.dumps([row, row | {"debut_de_validite": "2027-01-01"},
                                                    row | {"permalien": "https://x/8-PGP.html"}]))  # fmt: skip
    d, other = bofip(tmp_path / "b.json", "2026-11-08")
    reader = CitationReader(yaml.safe_load(CODES_FILE.read_text(encoding="utf-8")))
    assert {n for _, n in main_articles(d, reader)} == {"39"}
    assert (d.id, other.id, d.number) == ("BOFIP-7", "BOFIP-8", other.number)


def test_location_codes_of_the_eu_index():
    found = [
        european.LOCATION.match(x).groups()
        for x in ("A08P1LA", "A15BP2", "A28", "A02LH", "A07BISP1")
    ]
    assert found == [("8", None), ("15", "B"), ("28", None), ("2", None), ("7", "BIS")]


@pytest.mark.parametrize(
    ("line", "text", "num"),
    [
        (
            "article 107 du traité sur le fonctionnement de l'Union européenne publié le 15 décembre 2023",
            "TRAITE:TFUE",
            "107",
        ),
        ("l'article 5 du code civil et l'article 6 dudit code", "LEGITEXT000006070721", "6"),
    ],
)
def test_the_name_wins_over_a_later_date_and_dudit_looks_back(parser, line, text, num):
    parser.reset()
    ref = [r for r in parser.parse(line) if r.kind == "article"][-1]
    assert ((ref.text or ref.inherited).id, ref.num) == (text, num)


def test_treated_is_not_a_treaty(parser):
    parser.reset()
    refs = parser.parse(
        "le sperme traité et stocké selon la directive 88/407/CEE au 31 décembre 2004"
    )
    assert [r.text.id for r in refs] == ["DIRECTIVE:88/407"]


@pytest.mark.parametrize(
    ("line", "num", "kind"),
    [("l'article 10.7.2 (alinéa 3)", "10.7.2", None), ("l'article 17 de la CML", "17", "unknown")],
)
def test_dotted_numbers_and_unknown_abbreviations(parser, line, num, kind):
    parser.reset()
    [ref] = [r for r in parser.parse(line) if r.kind == "article"]
    assert ref.num == num and (ref.text and ref.text.kind) == kind
    assert canon("7.1") != canon("71") and canon("L. 121-1") == "L121-1"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Constitution du dossier de saisine", []),
        ("2. Constitution", []),
        ("conforme à la Constitution par le Conseil constitutionnel", ["CONSTITUTION"]),
        ("les articles 6 et 7 de la Constitution", ["CONSTITUTION"] * 2),
        ("la Constitution du 4 octobre 1958", ["CONSTITUTION"]),
        ("préambule de la Constitution du 27 octobre 1946", ["CONSTITUTION:1946-10-27"]),
        ("décret du 17 septembre 2007 et de l'arrêté du 10 avril 2008",
         ["DECRET:2007-09-17", "ARRETE:2008-04-10"]),
        ("article 23 de la loi du 26 janvier 1984 et article 1er du décret 89-677 du 18 mai 1989",
         ["LOI:1984-01-26", "DECRET:89-677"]),
        ("article 1 du décret n° 92- 376 du 1er avril 1992", ["DECRET:92-376"]),
        ("la loi de finances rectificative du 8 août 2014", ["LOI:2014-08-08"]),
    ],
)  # fmt: skip
def test_constitution_is_often_a_noun_and_each_act_keeps_its_date(parser, line, expected):
    assert [r.text.id for r in parser.parse(line)] == expected


def test_a_letter_does_not_hide_the_convention_named(parser):
    for line in ("l'article 8 (d) de la Convention de Paris", "l'article 8 j) de la Convention"):
        assert [r.text.kind for r in parser.parse(line)] == ["unknown"]


def test_titles_of_amendments():
    for title in ("Avenant n° 4 du 19 novembre 2015 à l'accord du 19 juin 2009",
                  "Deuxième avenant à la Convention entre la France et le Luxembourg",
                  "Protocole portant modification de la convention du 29 juillet 1960"):  # fmt: skip
        assert AMENDING_TITLE.match(title)
    assert not AMENDING_TITLE.match("Accord du 2 octobre 2019 relatif à la participation")
    assert not AMENDING_TITLE.match("Convention collective nationale mise à jour par avenant n° 4")


def test_the_text_named_after_a_section_or_an_annex(parser):
    line = "l'article 14 du chapitre II de l'accord national du 11 décembre 1986"
    assert parser.parse(line)[0].text.id == "ACCORD:1986-12-11"
    line = "l'article 1er, paragraphe 6, alinéa a, de l'Annexe D au présent Accord"
    assert parser.parse(line)[0].text.kind == "unknown"


def test_a_text_in_one_piece_has_no_article_name():
    assert article_label("Texte", "Circulaire X") == "Circulaire X"
    assert article_label("6", "Code civil") == "Code civil, art. 6"
