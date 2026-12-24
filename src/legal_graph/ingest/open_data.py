"""Download the other official sources. No account is needed for any of them.

- DILA files: collective agreements (KALI), Journal officiel (JORF, for the treaties it publishes),
  administrative courts (JADE), unpublished decisions of the Cour de cassation (INCA), circulars.
- BOFiP: the tax administration's guidance in force, as one JSON export.
- Treaties: the Convention on human rights (Council of Europe), the multilateral treaties kept up to
  date by the Swiss federal chancellery (Fedlex), the tax treaties published by the French tax
  administration, and the foreign ministry's register, which tells what is still in force.
- HUDOC: reference, articles at stake and conclusion of the judgments of the European Court of
  Human Rights. Its texts may be reproduced for private or educational use only, so they are not
  stored; other uses need the Court's written permission.

An interrupted download resumes when the command is run again.
"""

import gzip
import html
import json
import re
import subprocess
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from legal_graph.ingest import eu, ocr, treaty_texts
from legal_graph.ingest.legi import iter_members

TITLE = re.compile(rb"<TITRE_TXT[^>]*>([^<]*)")
CID = re.compile(rb'<TEXTE [^>]*\bcid="([^"]*)"')
DILA = "https://echanges.dila.gouv.fr/OPENDATA"
BOFIP = "https://data.economie.gouv.fr/api/explore/v2.1/catalog/datasets/bofip-vigueur/exports/json"
HUDOC = "https://hudoc.echr.coe.int/app/query/results?"
HUDOC_FIELDS = (
    "itemid,docname,appno,article,conclusion,importance,kpdate,ecli,respondent,doctypebranch"
)
PAGE = 500


def curl(url: str, out: Path) -> Path:
    """Download to a .part file, renamed only once complete."""
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    subprocess.run(
        ["curl", "-sS", "-f", "-L", "--compressed", "-C", "-", "--retry", "5", "--retry-delay",
         "10", "-o", str(part), url], check=True
    )  # fmt: skip
    if out.name.endswith(".gz"):
        subprocess.run(["gzip", "-t", str(part)], check=True)
    part.replace(out)
    return out


def listing(folder: str, pattern: str) -> list[str]:
    with urllib.request.urlopen(f"{DILA}/{folder}/", timeout=60) as r:
        return sorted(set(re.findall(rf'href="({pattern})"', r.read().decode("utf-8", "replace"))))


def dila_full(name: str, raw: Path) -> Path:
    """The latest full file of a DILA base."""
    file = listing(name, rf"Freemium_{name.lower()}_global_[\d-]+\.tar\.gz")[-1]
    return curl(f"{DILA}/{name}/{file}", raw / file)


def circulars(raw: Path) -> list[Path]:
    """Descriptions up to 2014 by year, then one small file per deposit (with the PDF)."""
    jobs = [(f"CIRCULAIRES/xml/{f}", raw / f) for f in listing("CIRCULAIRES/xml", r"\w+\.tar\.gz")]
    for year in listing("CIRCULAIRES/FLUX", r"[\w-]+/"):
        folder = f"CIRCULAIRES/FLUX/{year.strip('/')}"
        jobs += [
            (f"{folder}/{f}", raw / "flux" / f) for f in listing(folder, r"circulaire_\w+\.tar\.gz")
        ]
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(lambda j: curl(f"{DILA}/{j[0]}", j[1]), jobs))


def bofip(raw: Path) -> Path:
    return curl(BOFIP, raw / "bofip.json")


def _hudoc(query: str, start: int, length: int) -> dict:
    args = {"query": query, "select": HUDOC_FIELDS, "sort": "kpdate Ascending",
            "start": start, "length": length}  # fmt: skip
    done = subprocess.run(
        ["curl", "-sS", "-f", "--retry", "5", "--retry-delay", "5", "--max-time", "120",
         HUDOC + urllib.parse.urlencode(args)], check=True, capture_output=True
    )  # fmt: skip
    return json.loads(done.stdout)


def hudoc(raw: Path) -> Path:
    """Every judgment available in French, year by year: the service stops after 10,000 results."""
    out = raw / "hudoc.json"
    if out.exists():
        return out
    base = (
        "contentsitename:ECHR AND (NOT (doctype=PR OR doctype=HFCOMOLD OR doctype=HECOMOLD))"
        ' AND (languageisocode="FRE") AND (documentcollectionid="JUDGMENTS")'
    )
    total = _hudoc(base, 0, 1)["resultcount"]
    rows: dict[str, dict] = {}
    for year in range(1959, time.localtime().tm_year + 1):
        first, last = f"{year}-01-01T00:00:00.0Z", f"{year}-12-31T23:59:59.0Z"
        query = f'{base} AND (kpdate>="{first}" AND kpdate<="{last}")'
        start = 0
        while True:
            page = _hudoc(query, start, PAGE)
            for r in page["results"]:
                rows[r["columns"]["itemid"]] = r["columns"]
            start += PAGE
            if start >= page["resultcount"]:
                break
    if len(rows) < 0.99 * total:
        raise RuntimeError(f"HUDOC gave {len(rows)} judgments out of {total}")
    raw.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(list(rows.values()), ensure_ascii=False), encoding="utf-8")
    return out


def treaty_decrees(jorf: Path, out: Path) -> Path:
    """Copy from the Journal officiel (1.6 GB) the decrees that publish a treaty."""
    if out.exists():
        return out
    part = out.with_name(out.name + ".part")
    with part.open("w", encoding="utf-8") as f:
        seen: set[str] = set()
        for name, xml in iter_members(jorf, "JORFARTI"):
            if b"portant publication d" not in xml or name in seen:
                continue
            title = TITLE.search(xml)
            if title and re.search(rb"portant publication d", title[1]):
                seen.add(name)
                cid = CID.search(xml)[1].decode()
                f.write(json.dumps([cid, name, xml.decode()], ensure_ascii=False) + "\n")
    part.replace(out)
    return out


def decree_order(jorf: Path, decrees: Path, out: Path) -> Path:
    """The order of the articles of these decrees: {article file: position}. Older issues of the
    Journal officiel number them at random."""
    if out.exists():
        return out
    with decrees.open(encoding="utf-8") as f:
        wanted = {json.loads(line)[0] for line in f}
    order: dict[str, int] = {}
    for name, xml in iter_members(jorf, "JORFTEXT"):
        cid = name.rsplit("/", 1)[-1].removesuffix(".xml")
        if cid not in wanted or b"<TEXTELR" not in xml[:200]:
            continue  # the same name is used by the file with the title of the text
        wanted.discard(cid)
        for i, m in enumerate(re.finditer(rb'<LIEN_ART[^>]*\bid="(JORFARTI\d+)"', xml)):
            order[m[1].decode()] = i
        if not wanted:
            break
    out.write_text(json.dumps(order), encoding="utf-8")
    return out


ECHR = "https://www.echr.coe.int/documents/d/echr/convention_fra"
REGISTER = (
    "https://basedoc.diplomatie.gouv.fr/api/explore/v2.1/catalog/datasets/"
    "basedoc_tra_doc_traites_accords_france/exports/json"
)
TAX = "https://www.impots.gouv.fr"
TAX_INDEX = f"{TAX}/les-conventions-internationales"
FEDLEX = "https://fedlex.data.admin.ch/sparqlendpoint"
FEDLEX_PREFIX = (
    "PREFIX jolux: <http://data.legilux.public.lu/resource/ontology/jolux#> "
    "PREFIX skos: <http://www.w3.org/2004/02/skos/core#> "
)
# The numbers starting with "0." are the international law of the Swiss collection.
FEDLEX_TREATIES = (
    "?ca a jolux:ConsolidationAbstract; jolux:classifiedByTaxonomyEntry/skos:notation ?n. "
    'FILTER(STRSTARTS(str(?n), "0.")) '
)
FRENCH = "<http://publications.europa.eu/resource/authority/language/FRA>"
SWISS = re.compile(r"suisse|confédération helv|conseil fédéral", re.I)  # bilateral treaties


def _fedlex(query: str) -> list[dict[str, str]]:
    done = subprocess.run(
        ["curl", "-sS", "-f", "--retry", "3", "--max-time", "120", "-H",
         "Accept: application/sparql-results+json", "--data-urlencode",
         f"query={FEDLEX_PREFIX}{query}", FEDLEX], check=True, capture_output=True
    )  # fmt: skip
    rows = json.loads(done.stdout)["results"]["bindings"]
    return [{k: v["value"] for k, v in row.items()} for row in rows]


def fedlex(raw: Path, ref: str) -> list[Path]:
    """The version in force at `ref` of every treaty that is not only between Switzerland and
    another State. Whether France is a party is read in the text (see `treaties.fedlex`)."""
    files: dict[str, dict[str, str]] = {}
    for x in _fedlex(
        f"SELECT DISTINCT ?ca ?d ?f WHERE {{ {FEDLEX_TREATIES} ?c jolux:isMemberOf ?ca; "
        "jolux:dateApplicability ?d; jolux:isRealizedBy ?e. "
        f"?e jolux:language {FRENCH}; jolux:isEmbodiedBy ?m. "
        "?m jolux:userFormat <https://fedlex.data.admin.ch/vocabulary/user-format/xml>; "
        "jolux:isExemplifiedBy ?f }"
    ):
        files.setdefault(x["ca"], {})[x["d"]] = x["f"]
    jobs = {}
    for x in _fedlex(
        f"SELECT ?ca ?n ?title ?end WHERE {{ {FEDLEX_TREATIES} "
        "OPTIONAL { ?ca jolux:dateNoLongerInForce ?end } ?ca jolux:isRealizedBy ?e. "
        f"?e jolux:language {FRENCH}; jolux:title ?title }}"
    ):
        days = [d for d in files.get(x["ca"], {}) if d <= ref]
        if days and "end" not in x and not SWISS.search(re.sub("<[^>]+>", "", x["title"])):
            jobs[x["n"]] = files[x["ca"]][max(days)]
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(lambda j: curl(j[1], raw / f"{j[0]}.xml"), jobs.items()))


def tax_treaties(raw: Path) -> None:
    index = curl(TAX_INDEX, raw / "index.html").read_text(encoding="utf-8", errors="replace")
    links = {
        html.unescape(x) for x in re.findall(r'href="([^"]*10_conventions/[^"]+\.pdf)"', index)
    }

    def one(link: str) -> None:
        name = link.split("10_conventions/")[1].replace("/", "__")
        try:
            curl(link if link.startswith("http") else TAX + link, raw / name)
        except subprocess.CalledProcessError:
            print(f"  not available: {name}")

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one, sorted(links)))


def scans(raw: Path) -> None:
    """Download the UN volumes to read again, and read them if Tesseract is there."""
    folder = raw / "treaties"
    for volume in sorted({v for v, *_ in ocr.SCANS.values()}):
        out = folder / "un" / f"v{volume}.pdf"
        if not out.exists():
            curl(ocr.VOLUME.format(volume), out)
            time.sleep(2)  # asked by the site
    if not ocr.program():
        print("  Tesseract not found: the scans are left out ($TESSERACT may give its path)")
        return
    model = raw / "tessdata" / "fra.traineddata"
    curl(ocr.MODEL, model)
    print(f"{ocr.read_scans(folder, model, treaty_texts.french_files(folder)):12,} scans read")


def treaties(raw: Path, ref: str) -> None:
    folder = raw / "treaties"
    curl(ECHR, folder / "echr.pdf")
    curl(REGISTER, folder / "mae.json")
    fedlex(folder / "fedlex", ref)
    tax_treaties(folder / "tax")
    jorf = dila_full("JORF", raw / "jorf")
    treaty_decrees(jorf, folder / "decrees.jsonl")
    decree_order(jorf, folder / "decrees.jsonl", folder / "order.json")
    for volume, number in [*treaty_texts.LABOUR.values(), treaty_texts.ALGERIA]:
        out = folder / "un" / f"{volume}-{number}.pdf"
        if not out.exists():
            curl(treaty_texts.UN.format(volume, number), out)
            time.sleep(2)  # asked by the site
    scans(raw)
    curl(treaty_texts.VIOLENCE, folder / "an" / "l15b4216.pdf")
    for cid in treaty_texts.OLD_HAGUE:
        out = folder / "hcch" / f"{cid}.html"
        if not out.exists():
            curl(treaty_texts.HCCH.format(cid), out)
            time.sleep(10)  # asked by the site
    for celex in treaty_texts.HAGUE:
        out = folder / "eu" / f"{celex}.html"
        if not out.exists():
            _, status, _, page = eu.fetch(celex)
            if status == 200:
                out.parent.mkdir(exist_ok=True)
                out.write_bytes(gzip.decompress(page))
