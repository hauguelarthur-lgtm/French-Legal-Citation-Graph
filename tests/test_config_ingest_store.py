import re
import shutil
import tarfile
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from legal_graph.config import ROOT, DomainConfig, load_domain
from legal_graph.ingest.corpus import build_corpus
from legal_graph.ingest.legi import find_dump, iter_members
from legal_graph.store import connect

DOMAIN = ROOT / "configs/domains/procedure_civile.yaml"
FIXTURES = Path(__file__).parent / "fixtures"


def test_domain_loads_and_codes_resolve():
    assert load_domain(DOMAIN).code_ids()["Code civil"] == "LEGITEXT000006070721"


def test_config_rejects_typos_and_unknown_codes():
    data = load_domain(DOMAIN).model_dump()
    with pytest.raises(ValidationError):
        DomainConfig.model_validate(data | {"refrence_date": "2026-01-01"})
    with pytest.raises(ValueError, match="Code inconnu"):
        DomainConfig.model_validate(data | {"main_codes": ["Code inconnu"]}).code_ids()


def test_find_dump_takes_latest(tmp_path):
    for day in ("20250101", "20261108"):
        (tmp_path / f"Freemium_legi_global_{day}-140000.tar.gz").touch()
    assert find_dump(tmp_path)[1] == date(2026, 11, 8)


@pytest.fixture
def dump(tmp_path):
    """A small dump. Long paths, and one article filed twice as in the real one."""
    src = tmp_path / "src"
    for folder in ("non_vigueur", "vigueur"):
        d = src / "legi/global" / folder / "/".join(["a_long_folder_name"] * 6) / "article"
        d.mkdir(parents=True)
        for f in FIXTURES.glob("*.xml") if folder == "vigueur" else [FIXTURES / "cpc_54.xml"]:
            name = re.search(r"<ID>(LEGIARTI\d+)</ID>", f.read_text(encoding="utf-8"))[1]
            shutil.copy(f, d / f"{name}.xml")  # in the dump, files are named by article ID
        (d / "LEGISCTA1.xml").write_text("<x/>")
        (d / "LEGIARTIbad.xml").write_text(
            "<DATE_DEBUT>2000-01-01</DATE_DEBUT><DATE_FIN>2999-01-01</DATE_FIN>"
        )
    return src


@pytest.mark.parametrize("fmt", [tarfile.GNU_FORMAT, tarfile.PAX_FORMAT])
def test_stream_reads_the_same_as_tarfile(dump, tmp_path, fmt):
    path = tmp_path / "d.tar.gz"
    with tarfile.open(path, "w:gz", format=fmt) as t:
        t.add(dump / "legi", "legi")
    with tarfile.open(path) as t:
        expected = [(m.name.split("/")[-1], t.extractfile(m).read()) for m in t if m.isfile()]
    expected = [x for x in expected if x[0].startswith("LEGIARTI")]
    assert list(iter_members(path)) == expected and len(expected) == 9


def test_truncated_dump_is_an_error(dump, tmp_path):
    path = tmp_path / "d.tar.gz"
    with tarfile.open(path, "w:gz") as t:
        t.add(dump / "legi", "legi")
    path.write_bytes(path.read_bytes()[:-3000])
    with pytest.raises(RuntimeError, match="truncated"):
        list(iter_members(path))


def test_build_corpus(dump, tmp_path):
    path = tmp_path / "d.tar.gz"
    with tarfile.open(path, "w:gz") as t:
        t.add(dump / "legi", "legi")
    out = tmp_path / "corpus.sqlite"
    count = build_corpus(path, "2026-11-08", out)
    # 6 fixtures, one of them filed twice; the bad file is reported without stopping the build
    assert (count["article"], count["errors"]) == (6, 1)
    db = connect(out)
    assert db.execute("SELECT count(*) FROM text WHERE in_force").fetchone() == (2,)
    query = "SELECT count(*) FROM alinea WHERE article_id = 'LEGIARTI000042597347'"
    assert db.execute(query).fetchone() == (8,)
    assert not out.with_suffix(".tmp").exists()


def test_copy_with_an_end_date_wins(dump, tmp_path):
    """One of the two copies of art. 54 says it ended in 2020."""
    name = next(dump.rglob("non_vigueur/**/LEGIARTI[0-9]*.xml")).name
    old = next(p for p in dump.rglob(name) if "non_vigueur" not in p.parts)
    xml = old.read_bytes()
    assert xml.count(b"<DATE_FIN>2999-01-01</DATE_FIN>") == 1
    old.write_bytes(xml.replace(b"<DATE_FIN>2999-01-01<", b"<DATE_FIN>2020-06-01<"))
    path = tmp_path / "d.tar.gz"
    with tarfile.open(path, "w:gz") as t:
        t.add(dump / "legi", "legi")
    out = tmp_path / "corpus.sqlite"
    assert build_corpus(path, "2026-11-08", out)["article"] == 5
    left = "SELECT count(*) FROM alinea WHERE article_id NOT IN (SELECT id_legi FROM article)"
    assert connect(out).execute(left).fetchone() == (0,)
