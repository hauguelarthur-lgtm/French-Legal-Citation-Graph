"""Check the evaluation questions against the corpus, and write the sheet for the legal reviewer.

    uv run python scripts/check_questions.py

Every expected article must be in force on the reference date and every expected alinéa must exist.
The sheet quotes the law from the database, so that the reviewer reads what the search will read.
"""

import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).parents[1]
QUESTIONS = ROOT / "eval" / "questions.jsonl"
SHEET = ROOT / "eval" / "questions_a_relire.md"
INTRO = """# Questions d'évaluation à relire

Ces 20 questions serviront à mesurer si l'outil retrouve les bons articles. Elles ont été rédigées
par une IA et **n'ont pas encore été validées par un juriste**. Droit en vigueur au {date}.

Pour chaque question, merci d'indiquer :
1. si la question est claire et réaliste ;
2. si les articles **indispensables** le sont vraiment, et s'il en manque ;
3. si les articles **utiles** sont bien secondaires ;
4. si les alinéas cités sont les bons ;
5. si la réponse en bref est exacte.
"""


def article(db: sqlite3.Connection, ref: dict) -> dict | None:
    rows = db.execute(
        "SELECT a.id_legi, t.title, t.short, t.nature, a.date_debut, t.source FROM article a "
        "JOIN text t ON t.id = a.text_id WHERE a.text_id = ? AND a.num = ? AND a.etat <> 'ANNEXE'",
        (ref["text"], ref["num"]),
    ).fetchall()
    if len(rows) != 1:
        return None
    aid, title, short, nature, since, source = rows[0]
    lines = dict(db.execute("SELECT n, text FROM alinea WHERE article_id = ?", (aid,)))
    name = title.rstrip(". ") if nature == "CODE" else short
    return {"name": f"{name}, art. {ref['num']}", "since": since, "source": source, "lines": lines}


def main() -> None:
    dbs = sorted((ROOT / "data/processed").glob("legi_*.sqlite"))
    if not dbs:
        sys.exit("No corpus: run `legal-graph build`")
    db = sqlite3.connect(f"file:{dbs[-1]}?mode=ro", uri=True)
    questions = [json.loads(x) for x in QUESTIONS.read_text(encoding="utf-8").splitlines()]
    problems = []
    out = [INTRO.format(date=dbs[-1].stem.removeprefix("legi_"))]
    for q in questions:
        out += [
            f"\n---\n\n## {q['id'][1:]}. {q['question']}\n",
            f"*{q['domain']} : {q['issue']}*\n",
        ]
        both = [(r["text"], r["num"]) for r in q["core"] + q["related"]]
        if len(both) != len(set(both)):
            problems.append(f"{q['id']}: an article is listed twice")
        for title, refs in (("Indispensables", q["core"]), ("Utiles", q["related"])):
            out.append(f"**{title}**\n")
            for ref in refs:
                a = article(db, ref)
                if not a:
                    problems.append(f"{q['id']}: {ref['text']} art. {ref['num']} not found once")
                    continue
                since = f" (version du {a['since']})" if a["source"] == "LEGI" else ""
                out.append(f"- [ ] {a['name']}{since}")
                for n in ref.get("alineas", []):
                    if n not in a["lines"]:
                        problems.append(f"{q['id']}: {a['name']} has no alinéa {n}")
                        continue
                    out.append(f"  > (al. {n}) {a['lines'][n]}")
            out.append("")
        out.append(f"**Réponse en bref** : {q['answer']}\n")
        if q["doubt"]:
            out.append(f"**Point à trancher** : {q['doubt']}\n")
        out.append("**Votre avis** :\n")
    for p in problems:
        print(p)
    count = Counter(q["split"] for q in questions)
    print(f"{len(questions)} questions ({dict(count)}), {len(problems)} problems")
    if problems:
        sys.exit(1)
    SHEET.write_text("\n".join(out), encoding="utf-8")
    print(f"Wrote {SHEET.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
