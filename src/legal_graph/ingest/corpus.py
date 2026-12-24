"""Build the corpus database: every article in force on the reference date, from every text."""

import gzip
import multiprocessing as mp
import os
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from lxml import etree

from legal_graph.ingest import circulars, eu, kali, overseas, treaties
from legal_graph.ingest.legi import iter_members
from legal_graph.models import Text
from legal_graph.parse.articles import PARSER, parse_article, parse_text, peek
from legal_graph.parse.eu import act_text, is_repeal_notice, parse_act
from legal_graph.store import CorpusWriter, article_rows

BATCH = 400


def workers() -> int:
    return max(1, (os.cpu_count() or 2) - 2)  # leave room for the reader and the writer


def _batches(dump: Path, slots, ref: str, ended: set[str]) -> Iterator[list[tuple[str, bytes]]]:
    """Group files. `slots` stops the reader from running far ahead and filling the memory."""
    batch = []
    seen: set[str] = set()
    for member in iter_members(dump):
        # About 12,500 articles are filed twice, and 372 of these pairs disagree on the dates. An
        # end date is only added when a version closes, so the copy that has one is the newer:
        # an article is in force only if both copies say so.
        if member[0] in seen:
            if not peek(member[1], ref)[0]:
                ended.add(member[0].split(".")[0])
            continue
        seen.add(member[0])
        batch.append(member)
        if len(batch) == BATCH:
            slots.acquire()
            yield batch
            batch = []
    if batch:
        slots.acquire()
        yield batch


def parse_batch(job: tuple[list[tuple[str, bytes]], str]):
    batch, ref = job
    rows: dict[str, list[tuple]] = {"section": [], "article": [], "alinea": [], "raw_link": []}
    current: dict[str, Text] = {}
    others: dict[str, Text] = {}
    errors = []
    for name, xml in batch:
        try:
            valid, cid = peek(xml, ref)
            if valid:
                text, article = parse_article(xml, ref)
                current[text.id] = text
                for table, values in article_rows(article).items():
                    rows[table] += values
            elif cid not in current and cid not in others:
                others[cid] = parse_text(etree.fromstring(xml, PARSER), ref)
        except Exception as e:  # one bad file must not stop the build, but it is reported
            errors.append((name, f"{type(e).__name__}: {e}"))
    return len(batch), rows, current, others, errors


PDF_ONLY = "Attention : la version du {} n'existe qu'en PDF, ce texte est une version antérieure."


def _eu_jobs(path: Path, ref: str) -> tuple[list[tuple], list[tuple[Text, bool]]]:
    """The acts to parse, and the description of those that are only named."""
    store = eu.open_store(path)
    versions = eu.acts_in_force(store, ref)
    ok = {c for (c,) in store.execute("SELECT celex FROM doc WHERE status = 200")}
    pdf = dict(
        store.execute(
            "SELECT v.act, max(v.date) FROM doc d JOIN version v ON v.celex = d.celex "
            "WHERE d.type = 'pdf' AND v.date <= ? GROUP BY 1", (ref,)
        )
    )  # fmt: skip
    jobs, named = [], []
    for c, day, start, kind, title, authors, subjects in store.execute(
        "SELECT celex, date, start, type, title, authors, subjects FROM act WHERE title <> ''"
    ):
        version = next((v for v in (versions.get(c), c) if v in ok), None)
        text = act_text(c, day, kind, title, authors, version or "", subjects)
        if c in versions and version:
            newer = pdf.get(c, "")
            if version[0] == "0" and newer <= f"{version[-8:-4]}-{version[-4:-2]}-{version[-2:]}":
                newer = ""
            jobs.append((text, max(start or day, day), False, newer))
        else:
            named.append((text, False))
    for c, (nature, num, title) in eu.BASE_TEXTS.items():
        if c in ok:
            tid = c.split("/")[0]
            day = "2007-10-30" if nature == "CONVENTION" else "2016-06-07"
            text = Text(id=tid, nature=nature, num=num, date=day, nor="", short=title, title=title,
                        source="EU", version=c, role="main")  # fmt: skip
            jobs.append((text, day, nature != "CONVENTION", ""))
    store.close()
    return jobs, named


def parse_eu_batch(job: tuple[Path, list[tuple]]):
    path, acts = job
    rows: dict[str, list[tuple]] = {"section": [], "article": [], "alinea": []}
    texts, errors, repealed = [], [], 0
    store = eu.open_store(path)

    def page(celex: str) -> bytes | None:
        row = store.execute("SELECT body FROM doc WHERE celex = ? AND status = 200", (celex,))
        found = row.fetchone()
        return found and gzip.decompress(found[0])

    for text, start, treaty, newer in acts:
        try:
            body = page(text.version)
            if text.version.startswith("0") and is_repeal_notice(body):
                texts.append((text, False))
                repealed += 1
                continue
            articles = parse_act(body, text.id, text.version, start, treaty)
            if text.version.startswith("0") and (original := page(text.id)):
                recitals = parse_act(original, text.id, text.id, start)
                articles = [a for a in recitals if a.etat == "CONSIDERANTS"] + [
                    a for a in articles if a.etat != "CONSIDERANTS"
                ]
            for a in articles:
                if newer and a.etat != "CONSIDERANTS":
                    a.nota = f"{PDF_ONLY.format(newer)} {a.nota}".strip()
                for table, values in article_rows(a).items():
                    if table in rows:
                        rows[table] += values
            if not any(a.etat == "VIGUEUR" for a in articles):
                errors.append((text.id, "no article found"))
            texts.append((text, bool(articles)))
        except Exception as e:  # one bad page must not stop the build, but it is reported
            errors.append((text.id, f"{type(e).__name__}: {e}"))
            texts.append((text, False))
    store.close()
    return rows, texts, errors, repealed


def add_eu(writer: CorpusWriter, pool, path: Path, ref: str, count: Counter) -> list:
    """Add the EU acts in force on `ref`. Returns their texts."""
    jobs, texts = _eu_jobs(path, ref)
    store = eu.open_store(path)
    heavy = {c for (c,) in store.execute("SELECT celex FROM doc WHERE length(body) > 1000000")}
    store.close()
    # Pages of up to 430 MB: one per batch, and only two at a time to spare the memory.
    big = [(path, [j]) for j in jobs if {j[0].version, j[0].id} & heavy]
    jobs = [j for j in jobs if not {j[0].version, j[0].id} & heavy]
    batches = [(path, jobs[i : i + 25]) for i in range(0, len(jobs), 25)]
    with mp.Pool(2, maxtasksperchild=4) as two:
        problems = _collect(writer, two.imap_unordered(parse_eu_batch, big), texts, count)
    problems += _collect(writer, pool.imap_unordered(parse_eu_batch, batches), texts, count)
    count["EU acts in force"] = sum(ok for _, ok in texts)
    count["EU acts without any article"] = len(problems)
    for name, error in problems[:8]:
        print(f"  EU {name}: {error}")
    return texts


def _collect(writer: CorpusWriter, results, texts: list, count: Counter) -> list[tuple[str, str]]:
    problems: list[tuple[str, str]] = []
    for rows, some, errors, repealed in results:
        writer.add(rows)
        texts += some
        problems += errors
        count["EU acts repealed, though flagged in force"] += repealed
        for r in rows["article"]:
            count[f"EU {r[4].lower().replace('vigueur', 'article')}"] += 1
        count["EU alinea"] += len(rows["alinea"])
    return problems


# --- collective agreements, treaties, circulars -------------------------------------------------


def _rows(found: list[tuple[Text, list]]) -> dict[str, list[tuple]]:
    rows: dict[str, list[tuple]] = {"section": [], "article": [], "alinea": [], "raw_link": []}
    for _, articles in found:
        for a in articles:
            for table, values in article_rows(a).items():
                rows[table] += values
    return rows


def parse_kali_batch(job: tuple[list[tuple[str, bytes]], str]):
    batch, ref = job
    found, errors = [], []
    for name, xml in batch:
        try:
            if parsed := kali.parse(xml, ref):
                found.append((parsed[0], [parsed[1]]))
        except Exception as e:  # one bad file must not stop the build, but it is reported
            errors.append((name, f"{type(e).__name__}: {e}"))
    return _rows(found), {t.id: t for t, _ in found}, errors


def add_kali(writer: CorpusWriter, pool, dump: Path, ref: str, count: Counter) -> list:
    texts: dict[str, Text] = {}

    def jobs():
        batch, seen = [], set()
        for member in kali.members(dump):
            if member[0] not in seen:
                seen.add(member[0])
                batch.append(member)
            if len(batch) == BATCH:
                yield batch, ref
                batch = []
        yield batch, ref

    for rows, some, errors in pool.imap_unordered(parse_kali_batch, jobs()):
        writer.add(rows)
        texts.update(some)
        count["collective agreements: articles"] += len(rows["article"])
        for name, error in errors:
            print(f"  ERROR {name}: {error}")
    count["collective agreements: texts"] = len(texts)
    return [(t, True) for t in texts.values()]


def add_treaties(writer: CorpusWriter, pool, raw: Path, ref: str, count: Counter) -> list:
    kept, left = treaties.load(raw, ref, pool)
    rows = _rows(kept)
    writer.add(rows)
    count["treaties: texts"] = len(kept)
    count["treaties: articles"] = len(rows["article"])
    for (kind, reason), n in Counter((k, why) for k, _, why in left).items():
        count[f"treaties left out ({kind}): {reason[:70]}"] = n
    return [(t, True) for t, _ in kept]


def parse_circular_batch(job: tuple[Path, list[dict[str, str]]]):
    store, batch = job
    db = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    found = []
    for d in batch:
        row = db.execute("SELECT text FROM body WHERE id = ?", (int(d["id"]),)).fetchone()
        found.append(circulars.parse_circular(d, row[0] if row else ""))
    db.close()
    return _rows(found), [t for t, _ in found]


def add_circulars(writer: CorpusWriter, pool, raw: Path, ref: str, count: Counter) -> list:
    every = circulars.descriptions(raw, pool)
    good = []
    for d in every.values():
        if d["state"] != "V":
            count["circulars left out: repealed"] += 1
        elif not re.fullmatch(r"\d{4}-\d\d-\d\d", d["date"]) or not "1900" < d["date"] <= ref:
            count["circulars left out: no valid date"] += 1
        else:
            good.append(d)
    texts = []
    jobs = [(raw / "texts.sqlite", good[i : i + 100]) for i in range(0, len(good), 100)]
    for rows, some in pool.imap_unordered(parse_circular_batch, jobs):
        writer.add(rows)
        texts += some
        count["circulars with an abstract only"] += sum(
            a[7].startswith(circulars.ABSTRACT_ONLY) for a in rows["article"]
        )
    count["circulars: texts"] = len(texts)
    return [(t, True) for t in texts]


def add_overseas(writer: CorpusWriter, pool, data: Path, ref: str, count: Counter) -> list:
    texts = []
    jobs = [(path, place, ref) for path, place in overseas.files(data)]
    for code in pool.imap(overseas.try_read, jobs, chunksize=1):
        if isinstance(code, tuple):
            print(f"  overseas file not read: {code[0]} ({code[1]})")
            continue
        writer.add(_rows([(code.text, code.articles)]))
        texts.append((code.text, True))
        count[f"overseas codes: {code.place}"] += 1
        count["overseas codes: articles"] += len(code.articles)
        later = sum("after the reference date" in p for p in code.problems)
        count["overseas codes: articles worded after the reference date"] += later
    return texts


def add_others(writer: CorpusWriter, pool, raw: Path, ref: str, count: Counter) -> list:
    """Each of these sources is optional: `legal-graph sources` downloads them."""
    texts = []
    if dumps := sorted((raw / "kali").glob("Freemium_kali_global_*.tar.gz")):
        texts += add_kali(writer, pool, dumps[-1], ref, count)
    if (raw / "treaties" / "decrees.jsonl").exists():
        texts += add_treaties(writer, pool, raw / "treaties", ref, count)
    if (raw / "circulaires" / "texts.sqlite").exists():
        texts += add_circulars(writer, pool, raw / "circulaires", ref, count)
    texts += add_overseas(writer, pool, raw.parent, ref, count)
    return texts


def build_corpus(
    dump: Path, ref: str, out: Path, eu_store: Path | None = None, raw: Path | None = None
) -> Counter:
    start = time.monotonic()
    count: Counter = Counter()
    current: dict[str, Text] = {}
    others: dict[str, Text] = {}
    errors: list[tuple[str, str]] = []
    ended: set[str] = set()
    n = workers()
    slots = mp.get_context("fork").BoundedSemaphore(n * 6)
    writer = CorpusWriter(out)
    try:
        with mp.get_context("fork").Pool(n) as pool:
            jobs = ((b, ref) for b in _batches(dump, slots, ref, ended))
            for size, rows, cur, oth, err in pool.imap_unordered(parse_batch, jobs):
                slots.release()
                writer.add(rows)
                current.update(cur)
                others.update(oth)
                errors += err
                count["files"] += size
                for table, values in rows.items():
                    count[table] += len(values)
                if count["files"] % (BATCH * 500) == 0:
                    seconds = time.monotonic() - start
                    print(f"  {count['files']:,} files, {seconds:.0f}s", flush=True)
            eu_texts = []
            if eu_store and eu_store.exists():
                eu_texts = add_eu(writer, pool, eu_store, ref, count)
            if raw:
                eu_texts += add_others(writer, pool, raw, ref, count)
        texts = [(t, True) for t in current.values()] + eu_texts
        texts += [(t, False) for i, t in others.items() if i and i not in current]
        for table, n in writer.drop(ended).items():
            count[table] -= n
        in_force = writer.finish(texts, {"reference_date": ref, "dump": dump.name})
    except BaseException:
        writer.abort()
        raise
    del count["section"]  # counted once per article: not the number of sections
    count["texts in force"] = in_force
    count["texts repealed or empty"] = len(texts) - in_force
    count["errors"] = len(errors)
    for name, error in errors[:20]:
        print(f"  ERROR {name}: {error}")
    return count
