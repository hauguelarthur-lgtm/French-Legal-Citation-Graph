import sqlite3
import time
import zlib

import networkx as nx
import pytest
import yaml

from legal_graph.cases.build import SCHEMA as CASES
from legal_graph.cases.cite import CitationReader, Wording
from legal_graph.cases.link import Linker
from legal_graph.cases.read import parse_cass, parse_constit
from legal_graph.cases.show import warning
from legal_graph.config import CODES_FILE
from legal_graph.graph.contents import add_cases
from legal_graph.ingest.versions import SCHEMA as VERSIONS
from legal_graph.ingest.versions import parse_version
from legal_graph.refs.parse import canon
from legal_graph.store import SCHEMA
from legal_graph.ui.pyvis_view import render

CPC, CC = "LEGITEXT000006070716", "LEGITEXT000006070721"
END = "2999-01-01"
FAULT = "Tout fait quelconque de l'homme, qui cause à autrui un dommage, oblige celui par la faute duquel il est arrivé à le réparer."  # noqa: E501
PRESUMPTION = "Les présomptions qui ne sont pas établies par la loi, sont laissées à l'appréciation du juge, qui ne doit les admettre que si elles sont graves, précises et concordantes."  # noqa: E501
THIRTY = "Toutes les actions, tant réelles que personnelles, sont prescrites par trente ans, sans que celui qui allègue cette prescription soit obligé d'en rapporter un titre."  # noqa: E501
TOLERANCE = "Les actes de pure faculté et ceux de simple tolérance ne peuvent fonder ni possession ni prescription."  # noqa: E501
CONTRACT = "Les conventions légalement formées tiennent lieu de loi à ceux qui les ont faites.\nElles ne peuvent être révoquées que de leur consentement mutuel, ou pour les causes que la loi autorise.\nElles doivent être exécutées de bonne foi."  # noqa: E501
INTERIM = "Le président peut toujours, même en présence d'une contestation sérieuse, prescrire en référé les mesures conservatoires ou de remise en état qui s'imposent."  # noqa: E501
ROWS = [  # id, text, num, start, end, laws, body
    ("old1382", CC, "1382", "1804-03-21", "2016-10-01", "", FAULT),
    ("new1382", CC, "1382", "2016-10-01", END, "2016-131", PRESUMPTION),
    ("new1240", CC, "1240", "2016-10-01", END, "2016-131", FAULT),
    ("old2262", CC, "2262", "1804-03-21", "2008-06-19", "", THIRTY),
    ("new2262", CC, "2262", "2008-06-19", END, "2008-561", TOLERANCE),
    ("old1134", CC, "1134", "1804-03-21", "2016-10-01", "", CONTRACT),
    ("new1103", CC, "1103", "2016-10-01", END, "2016-131",
     "Les contrats légalement formés tiennent lieu de loi à ceux qui les ont faits."),
    ("new1193", CC, "1193", "2016-10-01", END, "2016-131",
     "Les contrats ne peuvent être modifiés ou révoqués que du consentement mutuel des parties, "
     "ou pour les causes que la loi autorise."),
    ("new1104", CC, "1104", "2016-10-01", END, "2016-131",
     "Les contrats doivent être négociés, formés et exécutés de bonne foi. Cette disposition est "
     "d'ordre public."),
    ("old809", CPC, "809", "1987-06-23", "2020-01-01", "", INTERIM),
    ("new809", CPC, "809", "2020-01-01", END, "2019-1333",
     "Le ministère public doit avoir communication des affaires gracieuses."),
    ("new835", CPC, "835", "2020-01-01", END, "2019-1333", INTERIM.replace(
        "Le président peut", "Le président du tribunal judiciaire peut")),
]  # fmt: skip
SUCCESSORS = [("old1382", "new1240"), ("old1134", "new1103"), ("old1134", "new1193"),
              ("old1134", "new1104")]  # fmt: skip


@pytest.fixture(scope="module")
def linker():
    corpus, versions = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
    corpus.executescript(SCHEMA)
    versions.executescript(VERSIONS)
    for i, title in ((CPC, "Code de procédure civile"), (CC, "Code civil")):
        corpus.execute(
            "INSERT INTO text VALUES (?,'CODE','','','','',?,'LEGI','','','',1,0)", (i, title)
        )
    for i, text, num, start, end, laws, body in ROWS:
        row = (i, text, canon(num), num, start, end, laws, zlib.compress(body.encode()))
        versions.execute("INSERT INTO version VALUES (?,?,?,?,?,?,?,?)", row)
        if end == END:
            corpus.execute("INSERT INTO article VALUES (?,?,?,NULL,'VIGUEUR',?,?,'','')",
                           (i, text, num, start, end))  # fmt: skip
    versions.executemany("INSERT INTO successor VALUES (?,?)", SUCCESSORS)
    linker = Linker(corpus, versions, "2026-11-08")
    linker.rarity = lambda word: 1.0 if word in ("contr", "partie") else 5.0
    return linker


@pytest.fixture(scope="module")
def reader():
    return CitationReader(yaml.safe_load(CODES_FILE.read_text(encoding="utf-8")))


@pytest.fixture
def today(linker, reader):
    def run(passage, date, about=""):
        links, reasons = [], []
        for m in reader.read(passage)[0]:
            found, reason = linker.link(m, date, about)
            links += [x.article for x in found]
            reasons += [reason] if reason else []
        return links or reasons

    return run


def cited(reader, s):
    return [(m.text.id, m.num) for m in reader.read(s)[0]]


# --- reading citations ----------------------------------------------------------------------


def test_abbreviated_lists(reader):
    assert cited(reader, "Code civil 1382, 1384 al. 5 CASSATION") == [(CC, "1382"), (CC, "1384")]
    assert cited(reader, "nouveau Code de procédure civile 263 et suivants") == [(CPC, "263")]
    assert cited(reader, "LOI 65-557 1965-07-10 ART. 9") == [("LOI:65-557", "9")]
    assert cited(reader, "Loi 1881-07-29 art. 29, art. 32") == [
        ("LOI:1881-07-29", "29"), ("LOI:1881-07-29", "32"),
    ]  # fmt: skip


def test_capitals_without_accents(reader):
    assert cited(reader, "VU L'ARTICLE 14 DU DECRET DU 20 DECEMBRE 1946 ;") == [
        ("DECRET:1946-12-20", "14")
    ]
    assert cited(reader, "VU L'ARTICLE 65 DU DECRET N 58-1292 DU 22 DECEMBRE 1958") == [
        ("DECRET:58-1292", "65")
    ]


def test_a_part_of_the_article_does_not_hide_the_code(reader):
    cpp = reader.read("l'article 622, 4°, du code de procédure pénale")[0][0]
    assert (cpp.num, cpp.text.label) == ("622", "Code de procédure pénale")
    m = reader.read("article 1134, alinéa 3, du code civil")[0][0]
    assert (m.text.id, m.num, m.alinea) == (CC, "1134", 3)


def test_new_numbers_and_versions_given_by_the_court(reader):
    a, b = reader.read("les articles 1134 et 1147, devenus 1103 et 1231-1, du code civil")[0]
    assert (a.num, a.became, b.num, b.became) == ("1134", ("1103",), "1147", ("1231-1",))
    a, b = reader.read(
        "Articles 1109 et 1110 du code civil, dans leur rédaction antérieure à celle issue de "
        "l'ordonnance n° 2016-131 du 10 février 2016"
    )[0]
    assert a.wording == b.wording == Wording(True, "2016-131", "2016-02-10")
    m = reader.read("l'article 9 du code civil, dans sa rédaction issue de la loi n° 94-653")[0][0]
    assert not m.wording.before


def test_long_lists_are_read_quickly(reader):
    """A ruling of the Conseil constitutionnel (CONSTEXT000029708933) used to take minutes."""
    numbers = "L. 311-3, L. 311-5, L. 313-1, L. 313-4, L. 313-6, L. 313-7-1, L. 313-11, L. 314-3"
    start = time.perf_counter()
    for end in ("sont conformes", "devenaient applicables", "sont devenus conformes"):
        found = reader.read(f"les articles {numbers} et L. 314-4 du code civil {end}")[0]
        assert len(found) == 9
    assert time.perf_counter() - start < 1


def test_an_agreement_is_not_a_law(reader):
    found, failed = reader.read("Vu l'article 33 de la convention collective nationale")
    assert not found and failed


# --- the article of today -------------------------------------------------------------------


def test_a_renumbered_article(today):
    assert today("Code civil 1382", "2010-05-04") == ["new1240"]
    assert today("article 1240 du code civil", "2022-05-04") == ["new1240"]


def test_renumbered_and_rewritten(linker):
    """An official concordance is not enough: the rare words must be the same."""
    old = "La novation s'opère lorsque le débiteur contracte une nouvelle dette"
    assert linker.likeness(old, "La novation substitue une obligation à une autre dette") > 0.2
    assert linker.likeness(old, "Le contrat est formé par la rencontre des volontés") < 0.2


def test_a_reused_number_is_left_out(today):
    assert today("Code civil 2262", "2001-05-04") == ["no equivalent in force"]


def test_a_big_reform_reuses_numbers_for_neighbouring_rules(linker, monkeypatch):
    old, new = linker._version("old1134"), linker._version("new1193")
    monkeypatch.setattr("legal_graph.cases.link.PAIRS", 0.99)  # only the vocabulary is alike
    monkeypatch.setattr("legal_graph.cases.link.TOPICS", 0.3)
    assert linker._goes_on(old, new)
    monkeypatch.setattr("legal_graph.cases.link.REFORM", 2)
    assert not linker._goes_on(old, new)


def test_text_moved_without_any_concordance(today):
    assert today("article 809 du code de procédure civile", "2015-05-04") == ["new835"]


def test_version_named_by_the_court(today):
    old = "article 1382 du code civil, dans sa rédaction antérieure à l'ordonnance n° 2016-131"
    assert today(old, "2021-05-04") == ["new1240"]


def test_after_the_change_the_decision_itself_must_settle_it(today):
    plain = "article 1382 du code civil"
    assert today(plain, "2018-05-04", "Faute ayant causé un dommage, réparation") == ["new1240"]
    assert today(plain, "2018-05-04", "Présomptions graves, précises et concordantes, juge") == [
        "new1382"
    ]
    assert today(plain, "2018-05-04") == ["the number changed hands: version not certain"]


def test_the_main_part_of_a_split_article(linker):
    old, other = linker._version("old1382"), linker._version("new1104")
    heirs = [("new1240", 1.0, True), (other.id, 0.2, True)]
    assert linker._main_part(old.body, heirs, "") == heirs[:1]
    assert linker._main_part(old.body, heirs, "contrats exécutés de bonne foi") == []


def test_a_split_article_follows_the_decision(today):
    assert today("Code civil 1134", "2000-05-04") == ["article split since: part not certain"]
    given = "les articles 1134, devenu 1104, et 1382 du code civil"
    assert today(given, "2017-05-04", "faute, dommage, réparation, conventions")[0] == "new1104"
    assert today("Code civil 1134 al. 3", "2000-05-04") == ["new1104"]
    assert today("Code civil 1134 al. 1", "2000-05-04") == ["new1103"]


# --- files ----------------------------------------------------------------------------------


def test_successors_run_from_old_to_new():
    xml = """<ARTICLE><META><META_COMMUN><ID>LEGIARTI2</ID></META_COMMUN><META_SPEC><META_ARTICLE>
    <NUM>2262</NUM><DATE_DEBUT>2008-06-19</DATE_DEBUT><DATE_FIN>2999-01-01</DATE_FIN>
    </META_ARTICLE></META_SPEC></META><CONTEXTE><TEXTE cid="T"/></CONTEXTE><BLOC_TEXTUEL>
    <CONTENU>x</CONTENU></BLOC_TEXTUEL><LIENS>
    <LIEN typelien="CONCORDE" sens="cible" id="LEGIARTI1" num="2232">Code civil 2232</LIEN>
    <LIEN typelien="CONCORDANCE" sens="cible" id="LEGIARTI3" num="9">Code civil 9</LIEN>
    <LIEN typelien="MODIFIE" sens="cible" id="LEGIARTI4">LOI n°2008-561 - art. 2</LIEN>
    </LIENS></ARTICLE>"""
    row, pairs = parse_version(xml.encode())
    assert pairs == [("LEGIARTI1", "LEGIARTI2"), ("LEGIARTI2", "LEGIARTI3")]
    assert row[6] == "2008-561"


CASS = """<TEXTE_JURI_JUDI><META><META_COMMUN><ID>JURITEXT1</ID></META_COMMUN><META_SPEC><META_JURI>
<DATE_DEC>1995-10-10</DATE_DEC><SOLUTION>Cassation.</SOLUTION></META_JURI><META_JURI_JUDI>
<NUMEROS_AFFAIRES><NUMERO_AFFAIRE>94-05112</NUMERO_AFFAIRE></NUMEROS_AFFAIRES>
<FORMATION>CHAMBRE_CIVILE_1</FORMATION><PRESIDENT>M. Untel</PRESIDENT></META_JURI_JUDI></META_SPEC>
</META><TEXTE><BLOC_TEXTUEL><CONTENU>Vu l'article 668 du code civil ;<br/>Attendu que M. X...
invoque l'article 12 du code civil ;<br/>PAR CES MOTIFS :<br/>Vu l'article 700 du code de procédure
civile ;<br/></CONTENU></BLOC_TEXTUEL><SOMMAIRE><SCT ID="8A">APPEL</SCT><ANA ID="8A">Résumé.</ANA>
</SOMMAIRE></TEXTE><LIENS><LIEN typelien="CITATION">Code civil 668</LIEN></LIENS></TEXTE_JURI_JUDI>
"""


def test_only_what_the_court_applies_is_kept():
    d = parse_cass(CASS.encode())
    assert [(p.where, p.text) for p in d.passages] == [
        ("applied", "Code civil 668"), ("visa", "Vu l'article 668 du code civil ;"),
        ("summary", "Résumé."),
    ]  # fmt: skip
    assert d.number == "94-05.112" and d.formation == "1re chambre civile"
    assert "Untel" not in d.model_dump_json()  # judges are not recorded


def test_constitutional_ruling():
    xml = """<T><ID>CONSTEXT1</ID><NATURE_QUALIFIEE>{}</NATURE_QUALIFIEE>
    <TITRE>M. Jonas A. [Mandat d'arrêt]</TITRE><DATE_DEC>2022-06-03</DATE_DEC><TEXTE><BLOC_TEXTUEL>
    <CONTENU>L'article 5 est invoqué.<br/>Article 1er. - L'article 173 du code de procédure pénale
    est conforme à la Constitution.<br/>Article 2. - Cette décision sera publiée au Journal officiel
    selon l'article 23-11 de l'ordonnance.</CONTENU></BLOC_TEXTUEL></TEXTE></T>"""
    d = parse_constit(xml.format("QPC").encode())
    assert d.subject == "Mandat d'arrêt"  # without the party's name
    assert [p.text for p in d.passages] == [
        "L'article 173 du code de procédure pénale est conforme à la Constitution"
    ]
    assert parse_constit(xml.format("AN").encode()) is None  # election disputes


def test_warnings():
    case = {"rule": "in force on the day of the decision, renumbered", "changed": 0}
    assert warning(case | {"cited_num": "1382"}, "1240") == "rendue sur l'ancien article 1382"
    assert warning({"rule": "in force on the day of the decision", "changed": 0}, "9") == ""


def test_decisions_are_shown_on_the_article_not_as_nodes(tmp_path):
    db = sqlite3.connect(":memory:")
    db.executescript(CASES)
    url = "https://www.legifrance.gouv.fr/juri/id/"
    for i in range(7):
        db.execute(
            "INSERT INTO decision VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                f"J{i}",
                "Cour de cassation",
                "Avis",
                1,
                f"200{i}-01-01",
                f"0{i}-1",
                "",
                "",
                "</script>sujet",
                url + f"J{i}",
            ),
        )
        db.execute(
            "INSERT INTO article_case VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("A", f"J{i}", "v", "1382", "applied", "x", 0, 1.0, "renumbered", None),
        )
    g = nx.MultiDiGraph()
    for n in "AB":
        g.add_node(
            n,
            kind="article",
            text_name="Code civil",
            num="1240",
            label="art. 1240",
            sections=[],
            body="Tout fait quelconque",
        )
    add_cases(db, g)
    assert set(g) == {"A", "B"} and "cases" not in g.nodes["B"]
    assert g.nodes["A"]["case_count"] == 7 and len(g.nodes["A"]["cases"]) == 5
    assert g.nodes["A"]["cases"][0]["warning"] == "rendue sur l'ancien article 1382"
    render(g, tmp_path / "g.html")
    page = (tmp_path / "g.html").read_text(encoding="utf-8")
    assert url + "J6" in page and "</script>sujet" not in page


def test_treaties_signed_the_same_day():
    corpus = sqlite3.connect(":memory:")
    corpus.executescript(SCHEMA)
    for i, nature, day, title in (
        ("A", "CONVENTION", "1978-03-14", "Convention sur la loi applicable aux contrats "
         "d'intermédiaires et à la représentation"),
        ("B", "CONVENTION", "1978-03-14", "Convention sur la loi applicable aux régimes "
         "matrimoniaux"),
        ("C", "CONVENTION", "1990-06-19", "Convention d'application de l'Accord de Schengen"),
        ("D", "ACCORD", "1990-06-19", "Accord d'adhésion de l'Autriche à la convention"),
    ):  # fmt: skip
        corpus.execute("INSERT INTO text VALUES (?,?,'',?,'','',?,'TREATY','','','',1,0)",
                       (i, nature, day, title))  # fmt: skip
    choose = Linker(corpus, None, "2026-11-08")._treaty
    assert choose("CONVENTION:1978-03-14", "régime matrimonial - époux : le contrat") == "B"
    assert choose("CONVENTION:1978-03-14", "loi applicable") is None
    assert choose("CONVENTION:1990-06-19", "") == "C"
