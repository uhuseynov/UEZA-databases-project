# Scale experiment

Do the results of the 262-article corpus hold on a corpus ten times larger, whose added pages
are the ones the corpus links to most? The same 71 questions, a second database
(`ueza_scaled`) in the same MariaDB container, `ueza_db` untouched.

| File | Does |
| --- | --- |
| [build_list.py](./build_list.py) | ranks every title the 262 articles link to by how many of them link to it, resolves the most-linked ones through the MediaWiki API (redirects followed; missing, disambiguation, list and short pages left out) and writes `articles_scaled.csv`: the 262 rows unchanged, then the added pages, loaded at their revision of the snapshot's newest edit date |
| [run.py](./run.py) | `setup` (database, grant, schema, the 262 articles restored from the snapshot, vector index dropped for the load), `ingest` (the added pages; resumable), `index` (adds the index, prints the build time and the graph table's size), `measure` (an exact run, then 64 MB and 512 MB index cache, `run` and `ef-sweep` each), `faiss` (with the largest cache size); `--buffer-pool MB` runs `measure` and `faiss` with another InnoDB buffer pool |
| [buffer-pool.yml](./buffer-pool.yml) | the Compose override behind `--buffer-pool`: the server settings of `docker-compose.yml` plus `--innodb-buffer-pool-size` |
| `articles_scaled.csv` | the list `build_list.py` wrote on 2 December 2026 and the ingest loaded: 2,620 rows, of which 5 pages had no revision at the snapshot's date |

```bash
uv run python experiments/scale/build_list.py --target 2620   # needs ueza_db loaded and Wikipedia
uv run python experiments/scale/run.py setup                  # needs snapshot/ueza-snapshot.jsonl.gz
uv run python experiments/scale/run.py ingest                 # hours; run it again to continue
uv run python experiments/scale/run.py index measure faiss
uv run python experiments/scale/run.py measure faiss --cache 512 --buffer-pool 1024
```

The 262 articles are restored from the snapshot, not fetched again: the same rows, ids and
vectors as in `ueza_db`, so the added pages are the only thing that changes, and the article
deleted from Wikipedia since the snapshot is still there. The ingest fetches and embeds every
added page on the CPU: 10 h 21 min for the 2,358 pages on our laptop, about 16 s each. Keep the
computer plugged in and set it not to sleep while it runs. An interrupted run continues where it stopped: `ingest` passes
`--skip-stored`, so the articles already in `ueza_scaled` are left out.

The vector index is added after the load, in one build, instead of growing with every inserted
chunk. That is also how the measured index of the 262-article corpus was built (`make reindex`),
so the two are comparable.

Results: [Scale](../../docs/database/Scale.md).
