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
- [x] Treaties (human rights, refugees, Vienna, The Hague, ILO, tax and other bilateral ones),
  national collective agreements, circulars
- [x] Codes of New Caledonia and French Polynesia, from files downloaded by hand
- [x] Case law, shown beside the articles: Cour de cassation (published or not), Conseil
  constitutionnel, Conseil d'État and administrative courts, EU Court of Justice, European Court of
  Human Rights; and the official tax guidance (BOFiP)
- [ ] M3: search. The 20 evaluation questions are drafted (`eval/questions.jsonl`) and wait for a
  legal review

## Usage
Put the LEGI full dump (`Freemium_legi_global_*.tar.gz`, from
https://echanges.dila.gouv.fr/OPENDATA/LEGI/) under `data/raw/legi/`, then:

```bash
uv sync
uv run legal-graph eu configs/domains/procedure_civile.yaml       # EU law, about 45 minutes, optional
uv run legal-graph sources configs/domains/procedure_civile.yaml  # treaties, agreements, circulars, courts: optional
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

`build` and `graph` (6 processes) take 20 to 45 minutes together with every source. `eu` can be run
again at any time: it refreshes the list of acts and only downloads what is missing.

`sources` downloads about 45 GB and keeps about 30 GB, most of it circulars (PDF) and the Journal
officiel; `sources <domain> treaties agreements` limits it to some of them (`agreements`, `treaties`,
`circulars`, `courts`, `eu-court`, `human-rights-court`, `tax-guidance`). It resumes after an
interruption. `build` and `cases` use whatever is there.

Reading the scanned treaties needs Tesseract 5, as `tesseract` or at the path in `$TESSERACT`. Without it
they are left out and logged. It takes about 15 minutes, once.

`cases` needs at least the two files `Freemium_cass_global_*` and `Freemium_constit_global_*` under
`data/raw/cases/`; `sources … courts` downloads them. It first reads the past versions of all articles
from the LEGI dump (done once per dump), then takes 30 to 60 minutes for more than a million decisions.

The result is one database per reference date, `data/processed/legi_<date>.sqlite` (4.9 GB), shared by all domains. The domain
file does not limit what is in it: `main_codes` only says where to look for an article number given
without its code. `--text` takes a title, a number or a LEGI ID.

## Coverage
201,199 texts in force on the reference date, 1.1 million articles and annexes, 16.5 million alinéas:

| Source | Texts | Articles |
|---|---|---|
| French law (LEGI): everything in force | 119,056 | 696,219 |
| EU law | 17,620 | 110,098, plus recitals and annexes |
| Treaties | 3,531 | 57,429 |
| National collective agreements | 29,346 | 185,747 |
| Circulars | 31,603 | one per circular |
| Codes of New Caledonia and French Polynesia | 43 | 29,047 |

Repealed texts are known by title only, so that citations to them can
be labelled. Not included: texts published only in the Journal officiel, and the texts listed under
"Not available" below. Citations to those end on a leaf node.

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

### Treaties
`src/legal_graph/ingest/treaties.py`. Every article has the address of its source in `text.version`.

| Texts | Source | ID |
|---|---|---|
| European Convention on Human Rights, protocols 1, 4, 6, 7, 13, 16 | Council of Europe | `CEDH`, `CEDH-P1`… |
| Multilateral treaties (Geneva 1951, Vienna 1961 and 1963, The Hague, ILO…) | Fedlex, the Swiss federal collection, in French and up to date | `RS-0.142.30` |
| ILO conventions missing from Fedlex, Franco-Algerian agreement of 1968 | United Nations Treaty Series, French pages of the scans, read again with Tesseract | `UN-…` |
| ILO convention 190 (violence and harassment) | National Assembly, bill allowing its ratification | `AN-…` |
| Hague conventions of 2005, 2007 and 2019 | Official Journal of the EU, which joined them | `LH-…` |
| Hague conventions of 2 October 1973 (product liability) and 14 March 1978 (matrimonial property) | Hague Conference (HCCH) | `HCCH-…` |
| Tax treaties | French tax administration (consolidated) | `FISC-…` |
| Bilateral and other treaties | decrees publishing them in the Journal officiel | `TR-JORFTEXT…` |

- **Party**: a Fedlex treaty is kept only if its table of parties names France, or if it says it has the
  same parties as a treaty that does (Geneva Conventions II to IV). Protocol 12
  to the Convention is left out: France has not signed it. Swiss notes and reservations are removed.
- **In force**: the foreign ministry's register removes the bilateral treaties that ended. When it
  does not know a treaty, the `nota` says so. It is not a consolidated source: a treaty taken from a
  decree is in its original wording, and its amendments are separate texts.
- **Same treaty in two sources**: one may give the day of adoption and the other the day France signed.
  The wordings are compared, one text is kept, and citations by either day lead to it.
- **Scans** (`ingest/ocr.py`): the text inside the UN files is poor, so Tesseract reads the images again.
  Numbers are compared with the text inside the file, because Tesseract sometimes takes a 3 for an 8, and
  headings are counted. A stray letter is still possible, and the `nota` says so.
- **Reuse**: the Hague Conference allows reuse of its texts with attribution, except commercial reuse.
- **The Franco-Algerian agreement of 27 December 1968** is in its original wording. The amendments of 1985,
  1994 and 2001 changed it deeply and no official consolidated version exists: the `nota` warns of it.
- **Citations** by date need a matching subject too, because the corpus does not have every treaty.
  ILO conventions are cited by number, the main ones also by name without a date.

### Collective agreements and circulars
- **Agreements** (KALI, `ingest/kali.py`): national agreements, their amendments and annexes, in force
  on the reference date. `text.num` is the IDCC. The `nota` says when a text is not extended, so
  binding only on the members of the signatories.
- **Circulars** (`ingest/circulars.py`): one article per circular, read from its PDF. 5,343 of them, mostly
  scans, have their official summary only, and the `nota` says so. A circular signed before 2019 and not published again
  on an official site is deemed repealed (CRPA, art. L. 312-2 and R. 312-7): its `nota` warns of it.

### New Caledonia and French Polynesia
`src/legal_graph/ingest/overseas.py` reads the PDF and Word files put by hand in
`data/manually downloaded/nc` and `pf`: 43 codes, 29,047 articles, `NC-…` and `PF-…`.

- **Permission**: Lexpol allows no copy of its database without the written agreement of the Polynesian
  general secretariat, and Juridoc refuses automated access. Nothing is fetched from them by this
  project; get their agreement before you share these texts or publish anything made with them.
- **Version**: that of the file, given in the `nota` with its date. Most are of 2025 or 2026, but the
  ports code is of 2018, the expropriation code of 2014 and the code of communal taxes of 2007. Articles whose
  wording is later than the reference date say so too.
- **Citations**: "le code de commerce" in a local code is the local one. If only the national code has
  that article number, the citation is logged, not linked.
- **Decisions**: about 1,970 links to local articles. Past wordings are not available, so none is compared and
  each link is marked as possibly changed.
- Repealed and "non applicable" articles are left out. In the New Caledonian files a heading may stay at the end
  of the article before it.
- Annexes are cut at 1,500 lines, with a note: this shortens the Polynesian customs tariff.
- `uv run python scripts/check_overseas.py` compares each code with its PDF.

### Not available
- **Local laws outside the codes** (lois du pays, délibérations), the environment code of the Southern
  Province and the Polynesian labour code: not in the files provided.
- **Bilateral treaties without an official digital text**: mostly those published before 1990.

### Case law
Decisions are resources shown beside an article: in `show`, and in the pages made by `view`, where
⚖ gives their number and a click on the article opens the main ones with a link to Légifrance. They are not nodes of the graph, are not embedded
and never reach the LLM. They live in their own file, `cases_<date>.sqlite`, so a change there does not
touch the law. Code: `src/legal_graph/cases/`.

| Court | Source | How the link is made |
|---|---|---|
| Cour de cassation, published or not | DILA, CASS and INCA | articles applied, "Vu l'article…", summary |
| Conseil constitutionnel | DILA, CONSTIT | the ruling |
| Conseil d'État, administrative courts of appeal, some tribunals | DILA, JADE | articles applied, summary, and the articles the court quotes in its reasons ("Aux termes de l'article…"), not those a party relies on |
| EU Court of Justice | Publications Office | its index of the articles each judgment interprets, plus the ruling |
| European Court of Human Rights | HUDOC | its index of articles and the conclusions |
| Tax guidance (BOFiP), not case law | tax administration, open licence | the articles a document names at its start, or at least twice |

- **Order**: published decisions first, unpublished ones last ("inédit"), guidance in between.
- **European Court of Human Rights**: only references, conclusions and links are stored. Its texts are
  free for private or educational use; anything else needs the Court's written permission. Complaints
  it did not examine are not linked, nor are articles 35 and 41, listed in nearly every judgment.
- **EU Court**: articles of the EC treaty are converted by the official table of the TFEU, those from
  before 1999 first by the numbers the 1997 treaty prints beside its own (30 → 28 → 34). Articles
  repealed or rewritten since are logged. The wording is not compared.
- **Which passages count**: only those where the court itself names the law. That is the list of
  articles applied, the "Vu l'article…" lines, the official summary, and the ruling of the Conseil
  constitutionnel. Articles cited by the parties are ignored, and so is the final "Vu l'article 700".
- **Which version was applied**: the one the decision names ("dans sa rédaction issue de…"), otherwise
  the one in force that day. If the number held another rule in the ten years before, the decision's
  own words must settle it.
- **Treaties signed the same day** (two in The Hague on 14 March 1978): the decision's subject must
  contain the words of one title and not of the other. Otherwise the link is left out.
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
- **Size**: 623,138 decisions and documents linked to 53,220 articles by 1,285,261 links, out of 1,153,759
  read. The others cite nothing readable, or only articles that no longer have a certain equivalent
  (`cases` 987 MB, `versions` 751 MB).
- **Precision**: 356 links right out of 360 read by hand, 60 per source, in `eval/case_links.jsonl`. Read
  by comparing the texts, not by a lawyer.
- **Limits**: LEGI's history is incomplete before the 1980s,
  and codes replaced before then (Code du travail before 1973) are absent.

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

- **Precision** on hand-checked references: 60/60 for French law, 62/62 for EU law, 99/100 for the CPC; 77
  right out of 80 random ones in the treaties, agreements and circulars; 84/84 for the overseas codes,
  the added ILO and Hague conventions and the national texts citing local codes (`eval/references_*.jsonl`).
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
- The same holds for a whole amendment to a collective agreement or a treaty, told by its title: the
  bare article numbers in it are logged, not linked.
- Accession treaties and the treaties of Nice and Lisbon cite the EU treaties by numbers that changed
  since: logged, not linked.
- "Constitution" is a text only after "la" or before its date: "Constitution du dossier" is a noun.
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
