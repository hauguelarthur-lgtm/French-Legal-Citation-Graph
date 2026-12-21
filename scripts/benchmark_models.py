"""Time the embedder and the reranker on this machine, using real alinéas.

Run it with nothing else using the CPU:
    uv run --group ml python scripts/benchmark_models.py
"""

import argparse
import random
import sqlite3
import statistics
import time
from pathlib import Path

import torch
from sentence_transformers import CrossEncoder, SentenceTransformer

QUESTION = "Puis-je demander une expertise avant tout procès pour conserver une preuve ?"
DB = Path(__file__).parents[1] / "data/processed/procedure_civile.sqlite"


def timed(fn):
    start = time.perf_counter()
    result = fn()
    return result, time.perf_counter() - start


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--embedder", default="BAAI/bge-m3")
    ap.add_argument("--reranker", default="BAAI/bge-reranker-v2-m3")
    ap.add_argument("--sample", type=int, default=96)
    args = ap.parse_args()

    texts = [t for (t,) in sqlite3.connect(DB).execute("SELECT text FROM alinea ORDER BY id")]
    sample = random.Random(0).sample(texts, args.sample)
    print(f"torch {torch.__version__}, {torch.get_num_threads()} threads, {len(texts)} alinéas")

    model, load = timed(lambda: SentenceTransformer(args.embedder, device="cpu"))
    model.encode(sample[:8])  # warm-up
    _, secs = timed(lambda: model.encode(sample, batch_size=16))
    _, query = timed(lambda: model.encode([QUESTION]))
    total = secs / len(sample) * len(texts) / 60
    print(f"{args.embedder}: load {load:.1f}s, {len(sample) / secs:.1f} alinéas/s "
          f"(all: ~{total:.0f} min), one query {query * 1000:.0f} ms")  # fmt: skip
    del model

    model, load = timed(lambda: CrossEncoder(args.reranker, device="cpu"))
    pairs = [(QUESTION, t) for t in sample[:30]]
    model.predict(pairs[:4])
    runs = [timed(lambda: model.predict(pairs, batch_size=8))[1] for _ in range(3)]
    print(f"{args.reranker}: load {load:.1f}s, 30 pairs in {statistics.median(runs):.1f}s "
          f"(runs: {', '.join(f'{r:.1f}' for r in runs)})")  # fmt: skip


if __name__ == "__main__":
    main()
