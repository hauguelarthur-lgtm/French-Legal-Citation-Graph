"""Circulars and instructions deposited by the ministries (DILA, base CIRCULAIRES).

Each deposit is a description (XML) and a PDF. The PDF archives weigh 19 GB, so they are read as
they arrive and only their text is kept, in `texts.sqlite`. Scanned PDFs have no text: the
circular is then represented by its official abstract.
"""

import io
import re
import sqlite3
import subprocess
import tarfile
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import date
from itertools import islice
from pathlib import Path

from lxml import etree

from legal_graph.models import Article, Text
from legal_graph.parse.articles import PARSER, clean
from legal_graph.parse.plain import paragraphs, split_lines

DILA = "https://echanges.dila.gouv.fr/OPENDATA/CIRCULAIRES"
FOREVER = date(2999, 1, 1)
MAX_LINES = 1500
# Code des relations entre le public et l'administration, art. L. 312-2 and R. 312-7
DEEMED_REPEALED = (
    "Circulaire signée avant 2019 : elle est réputée abrogée si elle n'a pas été publiée sur un "
    "site officiel désigné (CRPA, art. L. 312-2 et R. 312-7). À vérifier avant de l'invoquer."
)
CONNECTIONS = 6
ABSTRACT_ONLY = "Le texte n'est pas disponible sous forme exploitable : résumé officiel seulement."
CIRCULAR_ID = re.compile(r"cir_(\d+)")


def _members(archive: tarfile.TarFile) -> Iterator[tuple[str, bytes]]:
    for m in archive:
        if not m.isfile():
            continue
        body = archive.extractfile(m).read()
        if m.name.endswith((".tar.gz", ".tar")):  # some deposits are archives of archives
            with tarfile.open(fileobj=io.BytesIO(body)) as inner:
                yield from _members(inner)
        else:
            yield m.name, body


def pdf_text(pdf: bytes) -> str:
    try:
        done = subprocess.run(
            ["pdftotext", "-layout", "-", "-"], input=pdf, capture_output=True, timeout=60
        )
    except subprocess.TimeoutExpired:
        return ""
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


def _store(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=120)
    db.execute("CREATE TABLE IF NOT EXISTS body(id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS done(archive TEXT PRIMARY KEY, files INTEGER)")
    return db


def _extract(db: sqlite3.Connection, name: str, members, pool, replace: bool) -> int:
    verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
    pdfs = (
        (int(m[1]), b) for n, b in members if n.endswith(".pdf") and (m := CIRCULAR_ID.search(n))
    )
    total = 0
    while batch := list(islice(pdfs, 48)):
        texts = pool.map(pdf_text, [b for _, b in batch])
        db.executemany(f"{verb} INTO body VALUES (?,?)",
                       [(i, t) for (i, _), t in zip(batch, texts, strict=True)])  # fmt: skip
        db.commit()  # two archives are read at once: never hold the file for long
        total += len(batch)
    db.execute("INSERT OR REPLACE INTO done VALUES (?,?)", (name, total))
    db.commit()
    return total


def extract_deposits(raw: Path, workers: int = 4) -> int:
    """Read the PDFs of the deposits already downloaded (2014 onwards)."""
    db = _store(raw / "texts.sqlite")
    known = {a for (a,) in db.execute("SELECT archive FROM done")}
    total = 0
    with ProcessPoolExecutor(workers) as pool:
        for f in sorted((raw / "flux").glob("*.tar.gz")):
            if f.name not in known:
                with tarfile.open(f) as archive:
                    total += _extract(db, f.name, _members(archive), pool, replace=True)
    db.close()
    return total


def extract_year(raw: Path, year: int, workers: int = 4) -> int:
    """Read the PDFs of one year (2009 to 2014). The archive (0.6 to 15 GB) is not kept."""
    name = f"{year}_pdf.tar.gz"
    db = _store(raw / "texts.sqlite")
    if db.execute("SELECT 1 FROM done WHERE archive = ?", (name,)).fetchone():
        return 0
    parts = _in_parts(f"{DILA}/pdf/{name}", raw / "parts" / name)
    cat = subprocess.Popen(["cat", *map(str, parts)], stdout=subprocess.PIPE)
    with ProcessPoolExecutor(workers) as pool, tarfile.open(fileobj=cat.stdout, mode="r|gz") as t:
        total = _extract(db, name, _members(t), pool, replace=False)
    cat.wait()
    db.close()
    for p in parts:
        p.unlink()
    return total


def _in_parts(url: str, out: Path) -> list[Path]:
    """Download with a few connections: the server limits the speed of each one."""
    head = subprocess.run(["curl", "-sSfI", url], capture_output=True, text=True, check=True).stdout
    size = int(re.search(r"content-length:\s*(\d+)", head, re.I)[1])
    step = size // CONNECTIONS + 1
    out.parent.mkdir(parents=True, exist_ok=True)

    def fetch(i: int) -> Path:
        start, end = i * step, min((i + 1) * step, size)
        part = out.with_name(f"{out.name}.{i}")
        for _ in range(20):
            have = part.stat().st_size if part.exists() else 0
            if have == end - start:
                return part
            with part.open("ab") as f:  # resumes where it stopped
                subprocess.run(
                    ["curl", "-sS", "-f", "-r", f"{start + have}-{end - 1}", url], stdout=f
                )
        raise RuntimeError(f"{part.name}: download interrupted")

    with ThreadPoolExecutor(CONNECTIONS) as pool:
        return list(pool.map(fetch, range(CONNECTIONS)))


# --- reading ----------------------------------------------------------------------------------


def _description(xml: bytes) -> dict[str, str] | None:
    try:
        root = etree.fromstring(xml, PARSER)
    except etree.XMLSyntaxError:  # a few files hold control characters, or bytes of cp1252
        try:
            body = xml.decode("utf-8")
        except UnicodeDecodeError:
            body = xml.decode("cp1252", "replace")
        body = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", re.sub(r"^\s*<\?xml[^>]*\?>", "", body))
        root = etree.fromstring(body, PARSER)
    get = lambda tag: clean(root.findtext(tag))  # noqa: E731
    if not get("ID_CIRCULAIRE"):
        return None
    return {
        "id": get("ID_CIRCULAIRE"), "state": get("ETAT"), "title": get("TITRE"),
        "nor": get("NUMERO_NOR"), "num": get("NUMERO_INTERNE"), "date": get("DATE_SIGNATURE"),
        "deposit": get("DATE_DEPOT"), "abstract": get("RESUME"),
        "refs": "\n".join(clean(e.text) for e in root.iterfind(".//TEXTE_REF") if clean(e.text)),
    }  # fmt: skip


def _descriptions_in(path: Path) -> list[dict[str, str]]:
    with tarfile.open(path) as archive:
        found = [_description(b) for n, b in _members(archive) if n.endswith(".xml")]
    return [d for d in found if d]


def descriptions(raw: Path, pool) -> dict[str, dict[str, str]]:
    """The latest description of each circular."""
    files = sorted(raw.glob("*_xml.tar.gz")) + sorted((raw / "flux").glob("*.tar.gz"))
    out: dict[str, dict[str, str]] = {}
    for found in pool.imap(_descriptions_in, files, chunksize=4):
        for d in found:
            if d["id"] not in out or d["deposit"] >= out[d["id"]]["deposit"]:
                out[d["id"]] = d
    return out


def parse_circular(d: dict[str, str], body: str) -> tuple[Text, list[Article]]:
    tid = f"CIRC-{d['id']}"
    title = d["title"].rstrip(".")
    text = Text(
        id=tid, nature="CIRCULAIRE", num=d["nor"], date=d["date"], nor=d["nor"],
        short=title if len(title) <= 90 else f"Circulaire {d['nor'] or d['id']}", title=title,
        source="CIRCULAIRE",
        version=f"https://www.legifrance.gouv.fr/circulaire/id/{d['id']}",
    )  # fmt: skip
    lines = paragraphs(body)
    notes = [DEEMED_REPEALED] if d["date"] < "2019-01-01" else []
    if sum(map(len, lines)) < 400:
        lines = [x for x in (d["abstract"], *d["refs"].split("\n")) if x]
        notes.insert(0, ABSTRACT_ONLY)
    if len(lines) > MAX_LINES:
        notes.insert(0, f"Texte tronqué : {MAX_LINES} lignes sur {len(lines)}.")
        lines = lines[:MAX_LINES]
    aid = f"{tid}/a"
    article = Article(
        id_legi=aid, text_id=tid, num="Texte", path=[], etat="VIGUEUR",
        date_debut=date.fromisoformat(d["date"]), date_fin=FOREVER, nota="\n".join(notes),
        alineas=split_lines(aid, lines or [title]), links=[],
    )  # fmt: skip
    return text, [article]
