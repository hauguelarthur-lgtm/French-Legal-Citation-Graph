from datetime import timedelta
from pathlib import Path

import pytest
from lxml import etree

from legal_graph.parse.alineas import iter_lines, read_marker, split_alineas
from legal_graph.parse.articles import in_force, parse_article, peek

FIXTURES = Path(__file__).parent / "fixtures"  # real LEGI files
REF = "2026-11-08"


def article(name, ref=REF):
    """None if the article is not in force on `ref`."""
    xml = (FIXTURES / f"{name}.xml").read_bytes()
    current, _ = peek(xml, ref)
    return parse_article(xml, ref)[1] if current else None


def split(xml):
    return split_alineas("A", etree.fromstring(f"<CONTENU>{xml}</CONTENU>"))


def parents(alineas):
    return {a.n: int(a.parent_id.split("#")[1]) if a.parent_id else None for a in alineas}


def test_145_has_three_alineas_in_two_paragraphs():
    a = article("cpc_145")
    assert [x.n for x in a.alineas] == [1, 2, 3]
    assert a.alineas[2].text.startswith("Par dérogation au deuxième alinéa")
    assert [s.title for s in a.path][2] == "Sous-titre II : Les mesures d'instruction."
    assert any(x.direction == "cible" and x.target_num == "1449" for x in a.links)
    assert "2025-619" in a.nota


def test_54_nested_list():
    assert parents(article("cpc_54").alineas) == {
        1: None, 2: None, 3: 2, 4: 2, 5: 2, 6: 5, 7: 2, 8: 2,
    }  # fmt: skip


def test_789_text_after_list_is_top_level():
    a = article("cpc_789")
    after = next(x for x in a.alineas if x.text.startswith("Par dérogation au premier"))
    assert after.parent_id is None and after.n_main == 2 and after.n > 2


@pytest.mark.parametrize("name", ["cpc_975", "cciv_2508"])
def test_interrupted_list_keeps_its_introduction(name):
    items = [x for x in article(name).alineas if x.marker and x.marker[0].isdigit()]
    assert len(items) > 2
    assert len({x.parent_id for x in items}) == 1


def test_interrupting_line_belongs_to_previous_item():
    xs = split("<p>Contient :</p><p>1° A ;</p><p>suite de A.</p><p>2° B.</p><p>Fin.</p>")
    assert parents(xs) == {1: None, 2: 1, 3: 2, 4: 1, 5: None}
    assert [x.n_main for x in xs] == [1, None, None, None, 2]


def test_second_list_uses_its_own_introduction():
    xs = split("<p>A :</p><p>1° a</p><p>2° b</p><p>B :</p><p>1° c</p><p>C :</p><p>2° d</p>")
    assert parents(xs) == {1: None, 2: 1, 3: 1, 4: None, 5: 4, 6: None, 7: 6}


def test_abroge_diff_is_kept_until_its_end_date():
    a = article("cpc_abroge_diff")
    assert a.etat == "ABROGE_DIFF"
    assert article("cpc_abroge_diff", str(a.date_fin - timedelta(days=1))) is not None
    assert article("cpc_abroge_diff", str(a.date_fin)) is None


def test_validity_interval_is_half_open():
    start, end = "2020-01-01", "2021-01-01"
    assert in_force(start, end, start) and not in_force(start, end, end)
    assert not in_force("2999-01-01", "2999-01-01", REF)  # articles that only amended a text


def test_text_is_described():
    text, a = parse_article((FIXTURES / "cpc_145.xml").read_bytes(), REF)
    assert (text.id, text.nature, text.title) == (
        "LEGITEXT000006070716", "CODE", "Code de procédure civile",
    )  # fmt: skip
    assert a.text_id == text.id


def test_inline_tags_and_comments_do_not_split_lines():
    content = etree.fromstring(
        "<CONTENU><p>le 1<sup>er</sup> <!--x-->mars<br/><br/>b</p>c</CONTENU>"
    )
    assert list(iter_lines(content)) == ["le 1er mars", "b", "c"]


@pytest.mark.parametrize(
    ("text", "marker"),
    [("1° bis Statuer", "1° bis"), ("a) Pour", "a)"), ("II.-La", "II."), ("- des", "-"),
     ("Il énonce", None), ("Il. est", None), ("I l'article", None), ("10 000 euros", None)],
)  # fmt: skip
def test_read_marker(text, marker):
    found = read_marker(text)
    assert (found and found[1]) == marker
