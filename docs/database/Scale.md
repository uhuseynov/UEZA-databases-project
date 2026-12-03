# Scale

[← Database](./Home.md) | [Documentation Home](../Home.md)

Do the results of the 262-article corpus hold on a corpus ten times larger? We asked the same 71 questions of the 262 articles plus the 2,353 pages they link to most: 2,615 articles and 43,207 chunks, seven times as many chunks as before. Measured on 3 December 2026 on the same laptop, MariaDB 12.3.3, `M=16`, `mhnsw_ef_search` 40.

**In short:**

- The retrieval numbers fell because of the added pages, not because of the index. The exact search and the index give the same Recall@10 (0.883, from 0.950) and almost the same MRR (0.593 and 0.595, from 0.733). The index found 98% of the exact top 10.
- The speed held up, but only once MariaDB had enough memory. The graph of the vector index grew to 84.6 MB and the chunk table to 222.7 MB, and neither fit the settings that serve the 262 articles: the 64 MB index cache and InnoDB's default 128 MB buffer pool. With those settings a search without a filter took 22.9 ms instead of 7.0 ms, a filtered one 148 ms instead of 9.5 ms, and the exact search 584 ms. With a 512 MB index cache and a 1 GB buffer pool, the times were 7.5 ms, 18.5 ms and 74.6 ms.
- The not-found threshold does not carry over. At 0.42 it rejected 5 of the 11 unanswerable questions instead of 8, because the added pages bring the off-topic questions closer to the corpus.

![Search time on 262 and 2,615 articles: with the vector index 7.0 ms on 262 articles; on 2,615, 22.9 ms with a 64 MB cache and 128 MB buffer pool, 10.7 ms with 512 MB cache, 7.5 ms with 512 MB cache and 1 GB pool. With a filter 9.5, 148.0, 112.1 and 18.5 ms. Exact search 23.8 ms on 262 articles, 584.2 ms on 2,615 with 128 MB pool, 74.6 ms with 1 GB](../images/scale.svg)

## Method

- **The corpus** ([experiments/scale/build_list.py](../../experiments/scale/build_list.py)): every title the 262 articles link to is ranked by how many of them link to it, and the most-linked pages are added until the list holds ten times as many articles. Pages that rank high are close to the corpus in topic ("Markov decision process" next to "Q-learning"), so they compete with the right article; random pages would not. Missing, disambiguation, list and short pages are left out, as in the original selection, and every added page is loaded at its revision of the snapshot's newest edit date (4 October 2026).
- **The database**: a second database, `ueza_scaled`, in the same MariaDB container, with the same schema; `ueza_db` and every result measured on it stay as they are ([experiments/scale/run.py](../../experiments/scale/run.py)). The 262 articles are restored into it from the [snapshot](../ingestion/Home.md#snapshot), so their rows, ids and vectors are the ones measured on `ueza_db` and the added pages are the only change. The added pages are then ingested, and the vector index is built once after the load, `M=16` and cosine, as the measured index of `ueza_db`.
- **The measurements**: `python -m src.evaluation run --exact` (the full scan, the reference for the index), then `run` and `ef-sweep`, each after a restart. They ran with the 64 MB index cache of `docker-compose.yml`, then with 512 MB, and then with 512 MB and a 1 GB buffer pool (`run.py --buffer-pool 1024`). Each run discards one warm-up pass and times 3. The FAISS baseline ran on the same vectors twice: once with the 64 MB cache and once with 512 MB and the 1 GB pool.

## The corpus

| | 262 articles | Scaled |
| --- | --- | --- |
| Articles | 262 | 2,615 |
| Chunks | 6,144 | 43,207 (7.0 times) |
| Wikitext, median per article | 43 KB | 20 KB for the added pages |
| Chunk table (InnoDB, with the text) | | 222.7 MB |
| Graph table of the vector index | | 84.6 MB |
| Building the vector index | 5.2 s | 49.9 s |

- **The nine most-linked pages are not about AI.** They are the identifiers that citations link to: Digital object identifier (linked from 235 of the 262 articles), ISBN (215), arXiv (200), ISSN (198), PubMed, Semantic Scholar, Bibcode, PubMed Central and Handle System. Then come the neighbours in topic, from "Neuro-symbolic AI" (115) and "Artificial general intelligence" (114) to "Markov decision process", "Training of large language models" and "Protein structure prediction". The list ends with pages that 5 corpus articles link to, such as "Climate sensitivity". Most added pages are shorter than the corpus articles, so the chunks grew 7 times, not 10.
- **5 pages could not be loaded.** "OpenAI rogue agent breach of Hugging Face", "Black October (information security)", "AI agent benchmark", "Tencent Hy" and "OpenAI bulk release of mathematical papers" have no revision on or before 4 October 2026, the snapshot's date. The ingest reported them and went on, which leaves 2,353 added pages.
- **The ingest took 10 h 21 min**, about 16 s per page for fetching, cleaning and embedding on the laptop's CPU. Building the index took 9.6 times as long for 7.0 times the chunks.
- **The graph needs about 2 KB per chunk** (84.6 MB for 43,207 chunks of 768 dimensions at `M=16`). That is the figure to size `mhnsw_max_cache_size` by.

## Results

| | 262 articles | 2,615: 64 MB cache, 128 MB pool | 512 MB cache, 128 MB pool | 512 MB cache, 1 GB pool |
| --- | --- | --- | --- | --- |
| Recall@10 (exact search) | 0.950 | 0.883 | 0.883 | 0.883 |
| MRR (index) | 0.733 | 0.595 | 0.593 | 0.593 |
| Index recall@10 | 0.975 | 0.978 | 0.983 | 0.983 |
| Without a filter, mean / p95 ms | 7.0 / 11.4 | 22.9 / 47.4 | 10.7 / 21.3 | 7.5 / 12.8 |
| With a filter, mean ms | 9.5 | 148.0 | 112.1 | 18.5 |
| Exact search without a filter, mean ms | 23.8 | 584.2 | 584.2 | 74.6 |
| Questions whose result changed between passes | 0 | 2 | 0 | 0 |

The column for 262 articles comes from the runs of 2 December ([final-2](../../eval/results/20261202-170225_final-2.md), [exact-2](../../eval/results/20261202-171555_exact-2.md)), on another day. Times measured on different days differ by up to 20% on this laptop ([Repeating the measurement](../evaluation/Results.md#repeating-the-measurement)); the differences discussed below are larger than that. The exact search does not use the index cache, so it was measured once per buffer pool size. Index recall is from [scripts/compare_runs.py](../../scripts/compare_runs.py) against the exact search ([report](../../eval/results/20261203-034239_compare-scale.md)).

### Quality: the added pages, not the index

The index and the exact search returned the same Recall@k in every configuration, so the drop is in what the corpus contains. Recall@1 fell from 0.617 to 0.467: 9 answerable questions lost their first place, and for 14 of the 60 the closest chunk is now from an added page. 37% of the titles in the top 5 of all questions are added pages. Four questions lost their article from the top 10. For example, the LSTM question now finds "Gating mechanism", and the Chinese room question finds "Thought experiment".

Several of the pages that now come first are about exactly what the question asks: "Protein structure prediction" for the AlphaFold question, "Chatbot" for the ELIZA question and "Dimensionality reduction" for the PCA question. The ground truth names only articles of the 262, so each of these counts as a miss, and the drop is an upper bound on the loss in quality.

The index itself did slightly better than on 262 articles. It returned 98.3% of the exact top 10 (97.8% with the 64 MB cache): 99.8% for the answerable questions and 90.0% for the unanswerable ones, against 81 to 85% before. With more chunks around an off-topic question, the graph search finds its neighbours more easily. The `mhnsw_ef_search` sweep gave 0.979, 0.983, 0.990 and 0.992 for 20, 40, 80 and 160 at almost the same time (8.5 to 9.3 ms), so 40 is still a sound default ([sweep](../../eval/results/20261203-105637_scale-512mb-pool1024mb-ef-sweep.md)).

### The graph has to fit the index cache

The graph table is 84.6 MB, so it does not fit the 64 MB cache that `docker-compose.yml` sets for the 262 articles. MariaDB then drops its whole cache whenever the cache grows past the limit, and the next search reads the graph from InnoDB again ([Vector Index State, cause 1](./Index-State.md#cause-1-deleted-vectors-and-the-index-cache); [MDEV-42431](https://jira.mariadb.org/browse/MDEV-42431)). A search without a filter took 22.9 ms with the 64 MB cache and 10.7 ms with 512 MB, with nothing else changed ([64 MB](../../eval/results/20261203-034324_scale-64mb.md), [512 MB](../../eval/results/20261203-034815_scale-512mb.md)).

With the 64 MB cache, two questions (4 and 28) also returned a different top 10 in one of the three passes than in the others; with 512 MB, no question did. On the 262 articles, whose graph fits, the results never changed between passes. We did not find the cause. The rule we take from this: `mhnsw_max_cache_size` must be larger than the graph table, which is about 2 KB per chunk at 768 dimensions and `M=16`.

### The table has to fit the buffer pool

The chunk table with its text and vectors is 222.7 MB. MariaDB's default buffer pool is 128 MB, and `docker-compose.yml` does not change it. Every search that reads chunks from the table then reads part of them from disk:

- **The exact search took 584 ms** without a filter, 24.6 times the 23.8 ms on 262 articles, for 7 times the chunks. With a 1 GB buffer pool it took 74.6 ms ([128 MB](../../eval/results/20261203-034239_scale-exact.md), [1 GB](../../eval/results/20261203-105520_scale-exact-pool1024mb.md)).
- **Filtered searches took 112 ms** on average, with the 512 MB cache. MariaDB reads the chunks of the matching articles ([Vector Search](./Vector-Search.md)), and with a 1 GB buffer pool the same searches took 18.5 ms ([run](../../eval/results/20261203-105549_scale-512mb-pool1024mb.md)).
- **Searches with the index went from 10.7 to 7.5 ms.** Most likely this is because the statement reads the text of the 10 chunks it returns from the same table.

So on the larger corpus the index needs two memory settings, and the second one is not about vectors. The index cache must hold the graph, and the buffer pool must hold the table the search reads.

### Weak filters grow with the corpus

"Linked from Artificial intelligence" matched 141 of the 262 articles. It now matches 909 of 2,615. That filter took 93 ms with the 1 GB buffer pool and 0.8 to 1.0 s with the default one, against 21 ms on 262 articles. The added pages were chosen as link targets of the corpus, so "linked from" filters are hit the hardest by construction. Root-category filters, by contrast, never match an added page.

The filter by length also changed its meaning. "Longer than 250,000 characters" was meant to find "Artificial intelligence", and now also finds "The New York Times" and "Wikipedia". A filter written for one corpus selects something else in a larger one.

### The not-found threshold has to be chosen again

At `RAG_MAX_DISTANCE=0.42`, 98% of the answerable questions keep their context, as before, but only 5 of the 11 unanswerable questions are rejected, not 8.

- **Football and tennis.** Two of the seven questions now pass the threshold. The offside question's closest chunk is "Chess" (0.419), and the tennis tie-break question's is also "Chess" (0.392).
- **AIBO.** The question was rejected before (0.439) and now passes (0.351), closest to "Artificial human companion".

The four questions near AI may now have their answer among the added pages, so "unanswerable" holds only for the 262 articles. The best separating threshold on these questions moved to 0.351, with a balanced accuracy of 0.822 instead of 0.896. A threshold has to be measured again for each corpus, and the second check, the model answering `NOT_FOUND`, matters more on a larger one.

### Next to FAISS

With 512 MB of index cache and the 1 GB buffer pool ([report](../../eval/results/20261203-105743_faiss.md)):

| | MariaDB, one statement | FAISS HNSW, then MariaDB for the text |
| --- | --- | --- |
| Without a filter | 6.8 ms, 97.8% of the exact top 10 | 4.9 ms, 90.4% |
| With a filter | 17.9 ms, exact | 22.2 ms, 81.2% (MariaDB first for the ids, 29.6 ms on its own) |
| The search alone | 0.65 ms inside MariaDB (0.46 ms on 6,144 chunks) | 0.11 ms in FAISS |
| Memory | 84.6 MB graph table, cached | 132.5 MB in the process |

With the settings of `docker-compose.yml` ([report](../../eval/results/20261203-035312_faiss.md)), MariaDB took 16.8 ms without a filter and 122.4 ms with one. In that case the FAISS route was faster in both, at 5.3 and 19.9 ms.

Compared with the [FAISS Baseline](./FAISS-Baseline.md) on 262 articles, one result changed and one held:

- **Without a filter, the FAISS route is now the faster one:** 4.9 ms against MariaDB's 6.8 ms. On 262 articles it was the other way round, 6.3 against 5.1 ms. FAISS still returns less of the exact top 10, 90% against 98%.
- **With a filter, MariaDB's one statement is still exact and faster**, but only when it has the memory. With the settings of `docker-compose.yml` it loses both comparisons.

## Limits

- One machine, and one session for each configuration. The 262-article column was measured on another day.
- The added pages are the link targets of the corpus: harder distractors than random pages, and especially hard on "linked from" filters.
- Two cache sizes (64 and 512 MB) and two buffer pool sizes (128 MB and 1 GB). The sizes in between, and the point where each search starts to slow down, were not measured.
- With the 128 MB buffer pool, the per-pass means fell during the run (40.4, 35.1 and 29.4 ms with the 512 MB cache) as the pool warmed up. With 1 GB they were 11.9, 9.6 and 9.0 ms.
- Not measured: concurrent searches.

## Raw reports

| Report | Configuration |
| --- | --- |
| [`20261203-034239_scale-exact`](../../eval/results/20261203-034239_scale-exact.md) | exact search, 128 MB buffer pool |
| [`20261203-034324_scale-64mb`](../../eval/results/20261203-034324_scale-64mb.md), [`…034721_scale-64mb-ef-sweep`](../../eval/results/20261203-034721_scale-64mb-ef-sweep.md) | 64 MB index cache, 128 MB buffer pool |
| [`20261203-034815_scale-512mb`](../../eval/results/20261203-034815_scale-512mb.md), [`…035137_scale-512mb-ef-sweep`](../../eval/results/20261203-035137_scale-512mb-ef-sweep.md) | 512 MB index cache, 128 MB buffer pool |
| [`20261203-035312_faiss`](../../eval/results/20261203-035312_faiss.md) | FAISS, MariaDB with 64 MB index cache, 128 MB buffer pool |
| [`20261203-105520_scale-exact-pool1024mb`](../../eval/results/20261203-105520_scale-exact-pool1024mb.md) | exact search, 1 GB buffer pool |
| [`20261203-105549_scale-512mb-pool1024mb`](../../eval/results/20261203-105549_scale-512mb-pool1024mb.md), [`…105637_scale-512mb-pool1024mb-ef-sweep`](../../eval/results/20261203-105637_scale-512mb-pool1024mb-ef-sweep.md) | 512 MB index cache, 1 GB buffer pool |
| [`20261203-105743_faiss`](../../eval/results/20261203-105743_faiss.md) | FAISS, MariaDB with 512 MB index cache, 1 GB buffer pool |
| [`20261203-034239_compare-scale`](../../eval/results/20261203-034239_compare-scale.md) | index recall per group of questions, against the exact search |

The article list is [experiments/scale/articles_scaled.csv](../../experiments/scale/articles_scaled.csv). The commands are in [experiments/scale](../../experiments/scale/README.md).
