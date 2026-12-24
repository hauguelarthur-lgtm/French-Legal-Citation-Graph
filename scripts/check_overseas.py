"""Check the codes of New Caledonia and French Polynesia against their PDFs.

    uv run python scripts/check_overseas.py

For each code: articles kept, left out (repealed, empty), numbers used twice, and the lines of the
PDF body that are in no article, headings aside. Lexpol's table of contents gives the first and
last article of each section: all must have been read.
"""

import re
from collections import Counter
from functools import lru_cache
from multiprocessing import Pool
from pathlib import Path

from legal_graph.ingest import overseas as O
from legal_graph.refs.parse import canon

REF = "2026-11-08"
O.pdf_text = lru_cache(maxsize=1)(O.pdf_text)  # read once for the import, once for the check


def words(s: str) -> str:
    return "".join(re.findall(r"\w+", s.lower()))


def check(job: tuple[Path, str, str]):
    path, place, _ = job
    code = O.try_read(job)
    if isinstance(code, tuple):
        return code
    raw = O.pdf_text(path)
    read = {canon(a.num) for a in code.articles} | {canon(p.split(":")[0]) for p in code.problems}
    if place == "NC":
        lines, article, ends = O.nc_lines(raw), O.NC_ARTICLE, set()
    else:
        lines = [x for x in raw.replace("\f", "\n").splitlines() if not O.PF_EDGE.match(x)]
        article = O.PF_ARTICLE
        contents = " ".join(" ".join(lines[: _last(lines) + 3]).split())
        contents = re.sub(r"(?<=\d-) (?=\d)", "", contents)
        ends = {
            canon(n[1])
            for group in re.findall(r"\(\s*((?:Art\.|Article)[^()]*?)\s*\)", contents)
            for part in re.split(r"\s+à\s+(?=Art)", group)
            if (n := re.match(rf"(?:Art\.|Article)\s?({O.NUM})", part))
        }
    flat = [" ".join(x.split()) for x in lines]
    start = next((i for i, x in enumerate(flat) if article.match(O.MADE_BY.sub("", x))), 0)
    start = max(start, _last(lines))
    kept = "".join(words(x.text) for a in code.articles for x in a.alineas)
    kept += "".join(words(s.title) for a in code.articles for s in a.path)
    kept += "".join(words(f"{a.title} {a.nota}") for a in code.articles)
    lost = [
        x for x in flat[start:]
        if len(words(x)) > 25 and words(x) not in kept and not O.HEADING.match(x)
        and not O.MADE_BY.search(x) and not re.match(r"Art|Annexe|ANNEXE", x) and not x.isupper()
    ]  # fmt: skip
    why = Counter(re.sub(r"\d+", "n", p.split(": ")[1]) for p in code.problems)
    return code.text.title, len(code.articles), dict(why), sorted(ends - read), lost, len(flat)


def _last(lines: list[str]) -> int:
    return max((i for i, x in enumerate(lines) if x.strip().startswith("►")), default=-1) + 1


if __name__ == "__main__":
    total = 0
    jobs = sorted(O.files(Path("data")), key=lambda f: "douanes de Poly" not in f[0].name)
    with Pool(12) as pool:  # the longest first
        for r in pool.imap(check, [(p, x, REF) for p, x in jobs], chunksize=1):
            if len(r) == 2:
                print(f"NOT READ {r[0]}: {r[1]}")
                continue
            title, n, why, missing, lost, size = r
            total += n
            print(f"{title[:75]:75} {n:5} {why} missing {missing}; {len(lost)}/{size} lines lost")
            for x in lost[:: max(1, len(lost) // 3)][:3]:
                print("      ", x[:140])
    print(f"{total} articles")
