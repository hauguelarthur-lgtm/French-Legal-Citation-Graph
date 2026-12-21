import sqlite3
import tarfile
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from legal_graph.config import ROOT, DomainConfig, load_domain
from legal_graph.ingest.legi import extract_codes, find_dump
from legal_graph.parse.articles import parse_article
from legal_graph.store import write_db

DOMAIN = ROOT / "configs/domains/procedure_civile.yaml"


def test_domain_loads_and_codes_resolve():
    cfg = load_domain(DOMAIN)
    assert cfg.code_ids()["Code civil"] == "LEGITEXT000006070721"


def test_config_rejects_typos_and_unknown_codes():
    data = load_domain(DOMAIN).model_dump()
    with pytest.raises(ValidationError):
        DomainConfig.model_validate(data | {"refrence_date": "2026-01-01"})
    with pytest.raises(ValueError, match="Code inconnu"):
        DomainConfig.model_validate(data | {"codes": ["Code inconnu"]}).code_ids()


def test_find_dump_takes_latest(tmp_path):
    for day in ("20250101", "20261108"):
        (tmp_path / f"Freemium_legi_global_{day}-140000.tar.gz").touch()
    assert find_dump(tmp_path)[1] == date(2026, 11, 8)


def test_extract_once_then_reuse(tmp_path):
    src = tmp_path / "src/legi/LEGITEXT1/article"
    src.mkdir(parents=True)
    (src / "a.xml").write_text("<a/>")
    dump = tmp_path / "d.tar.gz"
    with tarfile.open(dump, "w:gz") as t:
        t.add(tmp_path / "src/legi", "legi")
    out = tmp_path / "out"
    dirs = extract_codes(dump, ["LEGITEXT1"], out)
    assert (dirs["LEGITEXT1"] / "article/a.xml").exists()
    dump.unlink()  # a second call must not need the archive
    assert extract_codes(dump, ["LEGITEXT1"], out) == dirs


def test_store_round_trip(tmp_path):
    code = ("LEGITEXT000006070716", "Code de procédure civile")
    fixture = Path(__file__).parent / "fixtures/cpc_54.xml"
    a = parse_article(fixture, *code, date(2026, 11, 8))
    path = tmp_path / "x.sqlite"
    write_db(path, {}, {code[1]: code[0]}, [a])
    write_db(path, {}, {code[1]: code[0]}, [a])  # rebuilding replaces
    db = sqlite3.connect(path)
    assert db.execute("SELECT count(*) FROM alinea").fetchone() == (8,)
    assert db.execute("SELECT count(*) FROM raw_link").fetchone() == (len(a.links),)
