# Topic and articles

We chose Artificial Intelligence on English Wikipedia. The articles link to each other a lot, are edited often (good for the "edited since" filter and for live sync), and have many categories, so the hybrid SQL + vector search has real data to work with.

# Selection (262 articles)

- 6 root categories plus one level of subcategories: Machine learning (50), Deep learning (50), Natural language processing (50), Philosophy of AI (50), Computer vision (25), Reinforcement learning (14).
- 23 core articles added by hand (for example Artificial intelligence, Supervised learning, Retrieval-augmented generation), because the root categories missed them.
- Stubs under 3000 characters, "List of..." pages and people/company/fiction subcategories were skipped.
- Each root has a cap of 50 so that no category dominates. Computer vision has a cap of 25 because its subcategories drift into 3D imaging and optics.
- Off-topic articles (products, films, optics, finite-state machines) were removed by hand in three rounds. The list is in the `remove` variable of `data/build_article_list.py`. The script repeats the method, not the data: it writes a new candidate list to `data/articles.generated.csv` and never touches `data/articles.csv`, the committed research snapshot. A rerun gives a different list, because categories, lengths and edit dates have changed since. How to run it, what it guarantees and how to regenerate safely: [Scripts and Experiments](./development/Scripts.md#building-the-article-list-databuild_article_listpy).

## Limitations

The cap favours long, broad articles. Reinforcement learning is small because the category itself is small. The `category` column in `articles.csv` only holds the first category found, so the full category list is loaded by the ingest.

# Metadata for SQL filters

To test hybrid search (vector + SQL), we store:

- `article_categories`: many-to-many table, so we can JOIN and filter by category.
- `article_links`: table for filtering articles linked from another article.
- `article_length`
- `last_edit_date`

# Cleaning strategy

Before chunking, we clean the raw Wikipedia text.

Keep: the lead section, body paragraphs and section headings.

Remove:

- Infoboxes (`{{Infobox ...}}`) and tables (`{| ... |}`)
- Sections like `== References ==`, `== External links ==` and `== See also ==`
- Image and file links (`[[File:...]]`, `[[Image:...]]`)
- Leftover HTML markup

Reason: these parts are not running text. They add noise to the embeddings and would make unrelated chunks look similar.

# Chunk size and overlap

Chunks are counted in tokens of the embedding model, and every chunk starts with the article title. The splitter breaks at paragraphs first, then lines, sentences and words. Three configurations are in [src/ingestion/chunker.py](../src/ingestion/chunker.py):

| Config | Size | Overlap | Idea |
|---|---|---|---|
| **A (used)** | 256 tokens | up to 32 | precise matches for small facts |
| B | 512 tokens | up to 64 | more context per chunk |
| C | one paragraph, at most 512 | 0 | follows the structure of the article |

We do not use 1024 tokens: the embedding models read about 512 tokens, so the rest of the chunk would be ignored.

**The overlap is a ceiling, not a fixed amount.** The splitter overlaps only whole pieces (paragraphs, lines, sentences or words) that fit within the limit. In configuration A, on the 6,144 chunks of the snapshot, 2,154 of the 5,882 pairs of neighbouring chunks share any text (37%). Where they do, the median is 5 tokens; over all pairs the mean is 3.8.

# Embedding model

| Model | Dimension | Note |
|---|---|---|
| **`BAAI/bge-base-en-v1.5` (used)** | 768 | reads 512 tokens, MIT License |
| `BAAI/bge-small-en-v1.5` | 384 | half the vector size, faster |
| `intfloat/e5-base-v2` | 768 | needs "query: " and "passage: " prefixes; not tried |

The vector dimension decides the size of the VECTOR column, so another dimension needs a table created for it ([Schema Management](./database/Schema.md)).

# What the comparison showed

Measured on 7 December 2026 with [experiments/choices/run.py](../experiments/choices/run.py): each variant ingested the same 261 articles into its own database, and the 60 answerable questions ran with exact search, so the index plays no part.

| Chunks | Model | Chunk rows | Recall@1 | Recall@5 | Recall@10 | MRR |
|---|---|---|---|---|---|---|
| A | bge-base | 6,127 | 0.633 | 0.883 | 0.967 | 0.749 |
| B | bge-base | 2,763 | 0.633 | 0.900 | 0.950 | 0.742 |
| C | bge-base | 17,381 | 0.600 | 0.900 | 0.933 | 0.718 |
| A | bge-small | 6,127 | 0.633 | 0.900 | 0.933 | 0.746 |

Raw reports: [A, bge-base](../eval/results/20261207-203621_choice-a-base.md), [B](../eval/results/20261207-204212_choice-b-base.md), [C](../eval/results/20261207-204851_choice-c-base.md), [bge-small](../eval/results/20261207-205446_choice-a-small.md).

**No variant is clearly better.** One question is 0.017 of recall, and the variants are one or two questions apart.

**Why we keep A with `bge-base`:**

- It has the highest Recall@10 and MRR of the four, by a margin too small to prove anything. On Recall@5 it is the lowest, 0.883 against 0.900.
- Against B: the same k sends the language model half as much text, at most 1,280 tokens for the top 5 instead of 2,560. B would halve the number of vectors, and is the first thing to try if the index has to shrink.
- Against C: C stores almost three times as many vectors and ranked the right article lower.
- Against `bge-small`: it found the right article within the top 5 for one question more and within the top 10 for two fewer. It is a reasonable choice when memory or speed matters, since its vectors are half as large.

The comparison was run after the first choice, on questions written by the team for one topic. A larger question set could change the order.
