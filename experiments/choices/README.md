# Chunk size and embedding model

Compares chunk configurations A, B and C and `bge-small` against the shipped `bge-base` on the ground-truth questions. Each variant gets its own database (`ueza_choice_*`), so `ueza_db` is not touched. The results and the decision are in [Data decisions](../../docs/data_decisions.md#what-the-comparison-showed).

```bash
docker compose up -d --wait db
```

```bash
uv run python experiments/choices/run.py
```

The first ingest downloads the articles from Wikipedia; the others read them from the cache. `bge-small` is downloaded on first use. Each run writes `eval/results/<timestamp>_choice-<variant>.json` and `.md`.
