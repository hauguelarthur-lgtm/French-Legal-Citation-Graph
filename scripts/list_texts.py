"""Write LEGISLATIONS.md: every text in force in the corpus, read from the built database.

    uv run python scripts/list_texts.py configs/domains/procedure_civile.yaml

The index holds the counts and the codes; the other texts go to docs/legislations/, in files
small enough to be displayed by GitHub.
"""

import re
import sqlite3
import sys
from pathlib import Path

from legal_graph.cli import db_path
from legal_graph.config import load_domain

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "legislations"
MAX_BYTES = 450_000

# (file name, heading, source, natures); None takes every nature not listed before
GROUPS = [
    (
        "constitutions",
        "Constitutions et lois constitutionnelles",
        "LEGI",
        ("CONSTITUTION", "LOI_CONSTIT"),
    ),
    ("lois-organiques", "Lois organiques", "LEGI", ("LOI_ORGANIQUE",)),
    ("lois", "Lois", "LEGI", ("LOI", "LOI_PROGRAMME")),
    ("ordonnances", "Ordonnances", "LEGI", ("ORDONNANCE",)),
    ("decrets", "Décrets et décrets-lois", "LEGI", ("DECRET", "DECRET_LOI")),
    ("arretes", "Arrêtés", "LEGI", ("ARRETE",)),
    ("autres", "Autres textes français", "LEGI", None),
    (
        "ue-traites",
        "Union européenne : traités, Charte et conventions",
        "EU",
        ("TRAITE", "CHARTE", "CONVENTION"),
    ),
    ("ue-reglements", "Union européenne : règlements", "EU", ("REGLEMENT",)),
    ("ue-directives", "Union européenne : directives", "EU", ("DIRECTIVE",)),
    ("ue-autres", "Union européenne : autres actes", "EU", None),
    ("traites", "Conventions internationales, traités et accords bilatéraux", "TREATY", None),
    (
        "conventions-collectives",
        "Conventions collectives nationales",
        "KALI",
        ("CONVENTION_COLLECTIVE",),
    ),
    (
        "accords-collectifs",
        "Autres accords collectifs, avenants et arrêtés d'extension",
        "KALI",
        None,
    ),
    ("circulaires", "Circulaires", "CIRCULAIRE", None),
    (
        "outre-mer",
        "Codes de la Nouvelle-Calédonie et de la Polynésie française",
        "LOCAL",
        None,
    ),
]


def clean(title: str) -> str:
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", " ".join(title.split()))


def number(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def year(date: str) -> str:
    # LEGI writes 2999-01-01 for "no date"
    return date[:4] if date and not date.startswith("2999") else "sans date"


def line(text_id: str, title: str) -> str:
    return f"- {clean(title)} — `{text_id}`\n" if text_id else f"- {clean(title)}\n"


def chunks(rows: list[tuple[str, str, str]]):
    part, size = [], 0
    for row in rows:
        length = len(line(row[0], row[2]).encode())
        if part and size + length > MAX_BYTES:
            yield part
            part, size = [], 0
        part.append(row)
        size += length
    if part:
        yield part


def write_group(name: str, heading: str, rows: list[tuple[str, str, str]]) -> list[str]:
    """Write one group, sorted by date, and return its lines for the index."""
    parts = list(chunks(rows))
    index = [f"\n### {heading} ({number(len(rows))})\n"]
    for i, part in enumerate(parts, 1):
        file = f"{name}-{i:02}.md" if len(parts) > 1 else f"{name}.md"
        first, last = year(part[0][1]), year(part[-1][1])
        if last == "sans date" != first:
            dated = [year(r[1]) for r in part if year(r[1]) != "sans date"]
            span = f"{first} à {dated[-1]}, et sans date"
        else:
            span = first if first == last else f"{first} à {last}"
        body, current = [f"# {heading} — {span}\n"], None
        for text_id, date, title in part:
            if year(date) != current:
                current = year(date)
                body.append(f"\n## {current}\n\n")
            body.append(line(text_id, title))
        (OUT / file).write_text("".join(body), encoding="utf-8")
        index.append(f"- [{span}](docs/legislations/{file}) : {number(len(part))} textes\n")
    return index


def main() -> None:
    cfg = load_domain(Path(sys.argv[1]))
    db = sqlite3.connect(f"file:{db_path(cfg)}?mode=ro", uri=True)
    rows = db.execute(
        "SELECT source, nature, id, date, title FROM text WHERE in_force "
        "ORDER BY CASE WHEN date LIKE '2999%' OR date = '' THEN '9' ELSE date END, title, id"
    ).fetchall()

    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.md"):
        old.unlink()

    codes = sorted((r for r in rows if r[1] == "CODE" and r[0] != "LOCAL"), key=lambda r: r[4])
    left = [r for r in rows if r[1] != "CODE" or r[0] == "LOCAL"]
    index, total = [], len(codes)
    for name, heading, source, natures in GROUPS:
        found = [r for r in left if r[0] == source and (natures is None or r[1] in natures)]
        taken = set(map(id, found))
        left = [r for r in left if id(r) not in taken]
        total += len(found)
        if found:
            index += write_group(name, heading, [(r[2], r[3], r[4]) for r in found])
    if total != len(rows):
        sys.exit(f"{len(rows) - total} texts belong to no group")

    head = (
        "# Législations répertoriées\n\n"
        f"Tous les textes en vigueur au {cfg.reference_date} présents dans le corpus : "
        f"**{number(len(rows))}** textes, issus des bases LEGI, KALI, JORF et Circulaires de "
        "la DILA, de l'Office des publications de l'Union européenne, du Conseil de l'Europe, "
        "de Fedlex, du Recueil des Traités des Nations Unies, de la Conférence de La Haye, "
        "de l'Assemblée nationale et de l'administration fiscale, "
        "et des codes de Nouvelle-Calédonie et de Polynésie française téléchargés à la main.\n\n"
        "Non inclus : les textes abrogés, les lois du pays et délibérations non codifiées de "
        "Nouvelle-Calédonie et de Polynésie française, et les traités sans texte numérique "
        "officiel disponible.\n\n"
        "Chaque ligne se termine par l'identifiant du texte, utilisable avec `--text` "
        "(`legal-graph show` et `view`).\n\n"
        "Fichier généré par `scripts/list_texts.py` : ne pas le modifier à la main.\n\n"
        f"## Codes ({len(codes)})\n\n"
    )
    body = head + "".join(line(r[2], r[4]) for r in codes) + "\n## Autres textes\n" + "".join(index)
    (ROOT / "LEGISLATIONS.md").write_text(body, encoding="utf-8")
    print(f"{len(rows)} texts, {len(codes)} codes")


if __name__ == "__main__":
    main()
