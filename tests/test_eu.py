"""EU acts: reading the pages, numbering, and citations to and from them."""

import pytest

from legal_graph.ingest import eu
from legal_graph.parse.eu import act_number, act_text, is_repeal_notice, parse_act
from legal_graph.refs.parse import ReferenceParser
from legal_graph.refs.resolve import EU_AMENDS

JO = """<html><body>
<p class="oj-doc-ti">Règlement (UE) n° 1/2012</p>
<p class="oj-normal">considérant ce qui suit:</p>
<table><tr><td><p class="oj-normal">(1)</p></td>
<td><p class="oj-normal">Une raison.</p></td></tr></table>
<p class="oj-normal">ONT ADOPTÉ LE PRÉSENT RÈGLEMENT:</p>
<p class="oj-ti-section-1">CHAPITRE I</p><p class="oj-ti-section-2"><span>OBJET</span></p>
<p class="oj-ti-art">Article premier</p><p class="oj-sti-art">Champ</p>
<p class="oj-normal">1. Sont exclus:</p>
<table><tr><td><p>a)</p></td><td><p>les impôts;</p></td></tr>
<tr><td><p>b)</p></td><td><p>les actes suivants:</p>
<table><tr><td>i)</td><td>un;</td></tr><tr><td>ii)</td><td>deux.</td></tr></table></td></tr></table>
<p class="oj-normal">2. Il s'applique.<a><span class="oj-super oj-note-tag">1</span></a></p>
<p class="oj-ti-art">Article 2</p><p class="oj-normal">L'article 7 est remplacé par:</p>
<p class="oj-normal">«</p><p class="oj-ti-art">Article 7</p><p class="oj-normal">Texte cité.»</p>
<p class="oj-ti-art">Article 3</p><p class="oj-normal">Fin.</p>
<p class="oj-normal">Fait à Bruxelles, le 1er mars 2012.</p>
<p class="oj-doc-ti">ANNEXE I</p><table><tr><td>Pays</td><td>Taux</td></tr></table>
</body></html>"""

OLD = """<html><body><div id="TexteOnly"><p>considérant que cela suffit,</p><p>A ARRÊTÉ:</p>
<p>TITRE I De l'emploi</p><p>Article premier</p><p>Objet</p><p> 1. Les activités agri-</p>
<p> coles comptent.</p><p>Article 2</p><p>Fin.</p></div></body></html>"""


def acts(page, version="32012R0001", **kw):
    return {a.num: a for a in parse_act(page.encode(), "32012R0001", version, "2012-03-01", **kw)}


def test_official_journal_layout():
    a = acts(JO)
    assert list(a) == ["Considérants", "1", "2", "3", "Annexe I"]
    assert a["1"].title == "Champ" and a["1"].path[0].title == "Chapitre I : OBJET"
    lines = [(x.marker, x.parent_id and int(x.parent_id.split("#")[1])) for x in a["1"].alineas]
    assert lines == [("1.", None), ("a)", 1), ("b)", 1), ("i)", 3), ("ii)", 3), ("2.", None)]
    assert a["1"].alineas[-1].text == "2. Il s'applique."  # without the footnote call
    assert a["Annexe I"].etat == "ANNEXE" and a["Annexe I"].alineas[0].text == "Pays | Taux"


def test_quoted_article_is_not_an_article_of_the_act():
    assert "Texte cité.»" in [x.text for x in acts(JO)["2"].alineas]


def test_old_layout():
    a = acts(OLD)
    assert a["1"].title == "Objet" and a["1"].path[0].title == "Titre I : De l'emploi"
    assert [x.text for x in a["1"].alineas] == ["1. Les activités agricoles comptent."]


def test_marks_and_glued_heading():
    page = """<html><body><p>►B</p><p>A ARRÊTÉ LE PRÉSENT RÈGLEMENT: Article premier</p>
    <p>►C2 1. Le règlement ( 1 ) est appliqué. ◄</p></body></html>"""
    assert [x.text for x in acts(page)["1"].alineas] == ["1. Le règlement est appliqué."]


def test_misprinted_heading_does_not_hide_the_next_articles():
    page = JO.replace("Article 2</p>", "Artic<le 2</p>").replace("Article 7</p>", "x</p>")
    a = acts(page)
    assert [n for n in a if n.isdigit()] == ["1", "3"]
    assert "article 2" in a["1"].nota


def test_repeal_notice():
    page = "<html><body><p>01971R1408</p><p>Abrogé par:</p><p>Règlement (CE) no 883/2004</p></body>"
    assert is_repeal_notice(page.encode()) and not is_repeal_notice(JO.encode())


def test_numbers():
    ids = ["32012R1215", "32016R0679", "31993L0013", "31971R1408", "32005L0036"]
    assert [act_number(i) for i in ids] == ["1215/2012", "2016/679", "93/13", "1408/71", "2005/36"]


def test_role():
    def role(title, kind="REG", authors="EP CONSIL"):
        return act_text("32012R0001", "2012-03-01", kind, title, authors, "").role

    title = "Règlement (UE) n° 1/2012 du Parlement européen et du Conseil du 1er mars 2012 "
    assert role(title + "relatif aux semences et abrogeant le règlement (CE) n° 2/2003") == "main"
    assert role(title + "modifiant le règlement (CE) n° 2/2003") == "amending"
    assert role(title + "relatif aux semences", "REG_IMPL", "COM") == "technical"


def test_version_on_the_reference_date(tmp_path):
    s = eu.open_store(tmp_path / "eu.sqlite")
    rows = [
        ("32010R0001", "2010-01-01", "2010-02-01", "9999-12-31", 1),  # in force
        ("32010R0002", "2010-01-01", "2010-02-01", "2020-01-01", 0),  # repealed long ago
        ("32010R0003", "2010-01-01", "2010-02-01", "2026-12-01", 0),  # repealed since
        ("32026R0004", "2026-11-20", "2026-12-01", "9999-12-31", 1),  # adopted since
    ]
    s.executemany("INSERT INTO act VALUES (?,?,?,?,?,'REG','t','','')", rows)
    days = ("2015-05-01", "2024-05-01", "2026-12-10")
    s.executemany(
        "INSERT INTO version VALUES (?,'32010R0001',?)",
        [(f"02010R0001-{d.replace('-', '')}", d) for d in days],
    )
    assert eu.acts_in_force(s, "2026-11-08") == {
        "32010R0001": "02010R0001-20240501",
        "32010R0003": "32010R0003",
    }


def parse(line, nature="ARRETE"):
    p = ReferenceParser({"Code civil": "LEGITEXT000006070721"})
    p.nature = nature
    return p.parse(line)


@pytest.mark.parametrize(
    ("line", "num", "text"),
    [
        ("l'article 6, paragraphe 1, du règlement (UE) 2016/679", "6", "REGLEMENT:2016/679"),
        ("l'article 5, paragraphes 1 et 2, de la directive 93/13/CEE", "5", "DIRECTIVE:93/13"),
        ("l'article 9 du règlement délégué (UE) 2015/2446", "9", "REGLEMENT:2015/2446"),
        ("l'article 9, paragraphe 4, du règlement (C.E.E.) n° 857-84", "9", "REGLEMENT:857-84"),
        ("l'article 14, point c) v), du règlement 346/2013", "14", "REGLEMENT:346/2013"),
        ("l'article 21, paragraphe 2, dernière phrase, du TFUE", "21", "TRAITE:TFUE"),
        ("l'article 3 quinquagies de la directive 93/13", "3 quinquagies", "DIRECTIVE:93/13"),
        ("l'article 107, paragraphe 3, du TFUE", "107", "TRAITE:TFUE"),
        ("l'article 47 de la charte des droits fondamentaux", "47", "CHARTE:CDFUE"),
    ],
)  # fmt: skip
def test_eu_wording(line, num, text):
    (r,) = [r for r in parse(line) if r.kind == "article"]
    assert (r.num, r.text.id) == (num, text)


def test_point_of_a_paragraph():
    r = parse("l'article 6, paragraphe 1, point a), du règlement (UE) 2016/679")[0]
    assert [(s.value, s.within) for s in r.selectors] == [("a)", "1.")]


def test_wording_inside_eu_acts():
    own = parse("l'article 5 de la présente directive", "DIRECTIVE")
    assert own[0].text.kind == "own"
    listed = parse("à l'article 6, 19 ou 51 du règlement (UE) 2023/1114", "REGLEMENT")
    assert [r.num for r in listed] == ["6", "19", "51"]
    assert parse("au premier alinéa du présent paragraphe", "REGLEMENT") == []
    assert parse("visés au paragraphe 1", "REGLEMENT") == []  # of the same article
    assert parse("la décision-cadre 2002/584/JAI", "REGLEMENT") == []


def test_deleting_data_is_not_amending_a_text():
    assert not EU_AMENDS.search("les données à caractère personnel sont supprimées sans délai")
    assert EU_AMENDS.search("Le règlement (CE) n° 1/2003 est modifié comme suit:")
    assert EU_AMENDS.search("l'article 5 est remplacé par le texte suivant:")


def test_regulation_named_in_another_article():
    line = (
        "Règlement (UE) 2016/679. L'article 18 du règlement mentionné au 1° de l'article L. 712-7"
    )
    r = next(r for r in parse(line) if r.num == "18")
    assert r.text.kind == "unknown"
