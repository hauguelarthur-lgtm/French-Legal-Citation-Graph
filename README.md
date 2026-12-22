# French-Legal-Citation-Graph
 French Legal Citation Graph (“Citation graph + LLM as judge”)

Ask a question about a legal situation in French, get an interactive graph of the relevant law
articles. The output helps find texts; it is not legal advice.

## Status
- [x] Step 0: project setup, domain config, embedder and reranker benchmark (LLM still to time)
- [x] M1: LEGI dump → articles and alinéas in force on the reference date
- [x] M2: citation graph from the text and the official links
- [x] Whole corpus: every code, law, ordinance, decree and arrêté in LEGI, not only two codes
- [x] EU law: regulations, directives, the treaties, the Charter and the Lugano Convention
- [x] Case law, step 1: Cour de cassation (published decisions) and Conseil constitutionnel, shown
  beside the articles
- [ ] M3: search. The 20 evaluation questions are drafted (`eval/questions.jsonl`) and wait for a
  legal review

## Usage
Put the LEGI full dump (`Freemium_legi_global_*.tar.gz`, from
https://echanges.dila.gouv.fr/OPENDATA/LEGI/) under `data/raw/legi/`, then:

```bash
uv sync
uv run legal-graph eu configs/domains/procedure_civile.yaml       # EU law, about 45 minutes, optional
uv run legal-graph build configs/domains/procedure_civile.yaml
uv run legal-graph graph configs/domains/procedure_civile.yaml
uv run legal-graph cases configs/domains/procedure_civile.yaml    # court decisions, optional
uv run legal-graph show configs/domains/procedure_civile.yaml 145  # with the main decisions
uv run legal-graph view configs/domains/procedure_civile.yaml 145             # around one article
uv run legal-graph view configs/domains/procedure_civile.yaml 1 --text 78-17   # any other text
uv run legal-graph show configs/domains/procedure_civile.yaml 6 --text 32016R0679   # GDPR, by CELEX number
uv run legal-graph view configs/domains/procedure_civile.yaml --text "Code civil"  # a whole text
uv run pytest
uv run python scripts/check_references.py
uv run python scripts/check_cases.py       # links between decisions and articles, checked by hand
```

`build` takes about 7 minutes and `graph` about 5 (6 processes), EU law included. `eu` can be run
again at any time: it refreshes the list of acts and only downloads what is missing.

`cases` needs the two full files `Freemium_cass_global_*` and `Freemium_constit_global_*` (264 MB, from
https://echanges.dila.gouv.fr/OPENDATA/, folders CASS and CONSTIT) under `data/raw/cases/`. It first
reads the past versions of all articles from the LEGI dump (about 2 minutes, done once per dump).

The result is one database per reference date, `data/processed/legi_<date>.sqlite` (2.8 GB), shared by all domains. The domain
file does not limit what is in it: `main_codes` only says where to look for an article number given
without its code. `--text` takes a title, a number or a LEGI ID.

## Coverage
Everything in the LEGI dump that is in force on the reference date: 696,219 articles (6.9 million
alinéas) from 119,056 texts. Repealed texts are known by title only, so that citations to them can
be labelled. Not included: collective agreements (KALI), other treaties such as the ECHR,
and texts published only in the Journal officiel. Citations to those end on a leaf node.

The full list of texts in force is in [LEGISLATIONS.md](LEGISLATIONS.md) (in French), written by
`uv run python scripts/list_texts.py configs/domains/procedure_civile.yaml`.

### EU law
From the Publications Office (`src/legal_graph/ingest/eu.py`), in French: 17,620 acts in force on the
reference date, 110,098 articles. That is every regulation and directive, the TEU, the TFEU, the
Charter, the Lugano Convention of 2007, and the few decisions French law cites by number.

- **Version**: the latest consolidated version on the reference date, or the original if there is
  none in French. `text.version` says which. If a newer version exists only as a PDF, the `nota` of
  each article warns that the text is older.
- **In force** is the EU's own flag, corrected by the dates and by the repeal notices.
- **Recitals and annexes** are stored as articles with `etat` CONSIDERANTS and ANNEXE, never VIGUEUR:
  filter on it to search rules only. Citations made in recitals are not followed. Annexes are cut at
  1,000 lines, with a note.
- **Major acts**: `text.cited_by` counts the French articles citing an act, and `text.role` says
  whether it is `main`, `council`, `technical` or `amending`. `MAJOR_EU` in `refs/resolve.py` combines
  them (about 2,200 acts), to rank these first in a search. Nothing is left out.
- About 30 old or badly formatted acts have no article; `build` lists them. Eight regulations of
  1962-1966 have no French page and are known by title only.
- Consolidated texts have documentary value only. The Journal officiel is authentic.

### Case law
Decisions are resources shown beside an article: in `show`, and in the pages made by `view`, where
⚖ gives their number and a click on the article opens the main ones with a link to Légifrance. They are not nodes of the graph, are not embedded
and never reach the LLM. They live in their own file, `cases_<date>.sqlite`, so a change there does not
touch the law. Code: `src/legal_graph/cases/`.

- **Which passages count**: only those where the court itself names the law. That is the list of
  articles applied, the "Vu l'article…" lines, the official summary, and the ruling of the Conseil
  constitutionnel. Articles cited by the parties are ignored, and so is the final "Vu l'article 700".
- **Which version was applied**: the one the decision names ("dans sa rédaction issue de…"), otherwise
  the one in force that day. If the number held another rule in the ten years before, the decision's
  own words must settle it.
- **What it has become**: the official concordances of LEGI (old 1382 → 1240), the same number if the
  rule is still recognisable, or an article created the same day with nearly the same text
  (CPC 809 → 835).
- **Split articles** (old 1134 → 1103, 1104, 1193) are linked only if the decision gives the new number
  or the alinéa, or if one part took over most of the text. Otherwise the link is left out.
- **Renumbered and rewritten** articles need more than the official concordance, which also joins rules
  that only share a subject: their rare words must match. This loses some right links (old 1165 → 1199).
- **Left out**: anything unclear goes to `not_linked` with its reason. A number that holds another
  rule today is never linked (old 2262).
- **Warnings**: `changed` and `rule` say if the article was reworded, renumbered, split or largely
  rewritten since. Case law that a later decision overturned is not detected.
- **Names**: judges and lawyers are not recorded. The full text is not stored, only a link to
  Légifrance.
- **Size**: 73,662 decisions linked to 15,493 articles by 126,293 links, out of 147,817 decisions read. The
  others cite nothing readable, or only articles that no longer have a certain equivalent. The build
  takes about 3 minutes once the past versions are read (`cases` 213 MB, `versions` 751 MB).
- **Precision**: 59 links right out of 60 read by hand (29/30 on renumbered articles, 30/30 at random),
  in `eval/case_links.jsonl`. Read by comparing the texts, not by a lawyer.
- **Limits**: only decisions published in the Bulletin. LEGI's history is incomplete before the 1980s,
  and codes replaced before then (Code du travail before 1973) are absent. The European Convention on
  Human Rights is not in the corpus, so citations to it are logged.

## Conventions
- **In force** means `date_debut <= reference_date < date_fin`. `ETAT` is not used.
- **Alinéa**: every line counts. `n` numbers all of them, `n_main` skips list content, and
  `parent_id` links list content to what introduces it.
- **Ordinals** ("sixième alinéa") count every line, list items included.
- `raw_link` holds the official links as published. Their targets are often outdated versions, so
  they are resolved by text and article number.

## Citation graph
Every edge stores the wording it comes from, its source, the rule that found the target and a
confidence (scale in `src/legal_graph/refs/resolve.py`). The confidence says how sure the *target*
is, not how relevant it is.

- The text has the last word. An official link that the current text does not support is not an
  edge: it goes to the `official_ignored` table.
- References that cannot be resolved go to `unresolved`, with the reason.
- Ranges of more than 60 articles are logged, not expanded.
- "et suivants" is assumed to stop at the end of the section (confidence 0.5).
- "du présent titre" only says where the article itself sits. It is stored as `OWN_SECTION`, not
  `CITES`, and is neither drawn nor counted. "Chapitre II du présent titre" is a citation if the
  article is not in that chapitre.
- In an amending text, "l'article 4 est remplacé" is about the amended text, so it is logged as
  unresolved rather than linked to the amending text's own article 4.
- In an EU amending act, bare article numbers and "du présent règlement" are about the amended act,
  so they are logged, not linked. So are bare numbers in the tables of EU annexes, and national codes
  named by EU acts (the "code de procédure pénale" may be the Tunisian one).
- "du règlement mentionné à l'article L. 712-7" is logged: it is named in the other article.
- An article filed twice in the dump is in force only if both copies say so.
- "du décret" or "de la même loi" means the last decree or law named, never a text of another kind.
- A text cited by date alone is only resolved if one text fits: the title or an official link must
  settle it when several were signed that day.
- "Livre II du code de commerce" is a real reference, but not to an article: the view gives it in the
  details of the citing article instead of drawing it. Whole texts are drawn as end points: the view
  does not go through them, since two articles naming the same code are not related by that. Hovering
  one shows how its first articles begin; a repealed article shows its last wording, which needs the
  past versions read by `legal-graph cases`.
- The graph stays in SQLite. Views load the surroundings of an article, 250 nodes at most by default.

## Model speed on CPU (i7-6820HQ, 4 threads)
| Model | Speed |
|---|---|
| `bge-m3` | 5 alinéas/s (about 34 min for both codes, once), 116 ms per query |
| `bge-reranker-v2-m3` | 30 pairs in 6 s |

Reproduce with `uv run --group ml python scripts/benchmark_models.py`.
