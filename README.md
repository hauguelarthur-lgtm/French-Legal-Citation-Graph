# French-Legal-Citation-Graph
 French Legal Citation Graph (“Citation graph + LLM as judge”)

Ask a question about a legal situation in French, get an interactive graph of the relevant law
articles. The output helps find texts; it is not legal advice.

## Status
- [x] Step 0: project setup, domain config, embedder and reranker benchmark (LLM still to time)
- [x] M1: LEGI dump → articles and alinéas in force on the reference date
- [ ] M2: citation graph

## Usage
Put the LEGI full dump (`Freemium_legi_global_*.tar.gz`, from
https://echanges.dila.gouv.fr/OPENDATA/LEGI/) under `data/raw/legi/`, then:

```bash
uv sync
uv run legal-graph build configs/domains/procedure_civile.yaml
uv run legal-graph show configs/domains/procedure_civile.yaml 145
uv run pytest
```

The first build takes about 1.5 minutes to read the archive; later builds take seconds.
The result is `data/processed/<domain>.sqlite`.

## Conventions
- **In force** means `date_debut <= reference_date < date_fin`. `ETAT` is not used.
- **Alinéa**: every line counts. `n` numbers all of them, `n_main` skips list content, and
  `parent_id` links list content to what introduces it.
- `raw_link` holds the official links as published. Their targets are often outdated versions,
  so they must be resolved by code and article number.

## Model speed on CPU (i7-6820HQ, 4 threads)
| Model | Speed |
|---|---|
| `bge-m3` | 5 alinéas/s (about 34 min for both codes, once), 116 ms per query |
| `bge-reranker-v2-m3` | 30 pairs in 6 s |

Reproduce with `uv run --group ml python scripts/benchmark_models.py`.
