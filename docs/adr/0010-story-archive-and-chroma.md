# 0010. Story archive and vector search: monthly JSONL files, indexed locally with Chroma

- **Status:** Accepted
- **Date:** 2027-01-02

## Context
We want an `ask` command that answers questions from past digest stories and links its sources
(retrieval-augmented generation, RAG). A main goal is to learn and show RAG with a vector database
in this portfolio project.

Nothing searchable is kept today. Article text is pruned after 48 hours (ADR 0005), `state.db`
records only hashes and ids for posted stories (ADR 0007), and write-ups exist only as Telegram
messages. Stories posted before the archive starts won't be in it.

The constraints:
- The repo is public, so outlets' article text must stay out of it (ADR 0005).
- `state.db` is already 19 MB, past the 5 MB signal in ADR 0007, and is committed several times a day.
- The archive will hold about 8 stories a day with roughly 20 articles each: an estimated 50 KB a
  day, or 20 MB a year.
- The embedding model reads at most 128 tokens, so a whole write-up may not fit in one vector.

## Options considered
### What each archived story holds
#### Write-up, headlines, outlets, lean scores and links (chosen)
- ✅ Answers can cite articles and compare sides.
- ✅ Leaves out article text and RSS summaries.
- ❌ Puts outlets' headlines in the public repo, which ADRs 0005 and 0007 ruled out until now.

#### Write-up only
- ✅ Smallest, and entirely our own text.
- ❌ Answers can't link to the articles.

#### The chosen fields plus RSS summaries
- ✅ More text to search.
- ❌ Republishes outlets' text in a public repo.

### Where the archive lives
#### One JSONL file per month in `data/archive/` (chosen)
- ✅ Append-only text: readable on GitHub, and a commit adds only the new lines.
- ✅ Doesn't make `state.db` bigger.
- ❌ The workflow must commit a second path.
- ❌ Not in the same transaction as the posted record: a crash between the two loses one entry.

#### New tables in `state.db`
- ✅ Saved in the same transaction as the posted record, with no workflow change.
- ❌ Grows a binary file that is already too big and is rewritten in every state commit.

### Vector search
#### Chroma, embedded in the command (chosen)
- ✅ A widely known vector database, with metadata filters (date, topic) built in.
- ✅ Runs in-process and saves to a local folder; no server or paid service.
- ❌ Heavy: about 23 MB itself, plus new dependencies such as onnxruntime, grpcio and kubernetes.
- ❌ Version 1.5.9, the latest on 2027-01-02, has four open advisories with no fixed release listed:
  CVE-2026-45829, -45830, -45831 and -45833. All four describe attacks on a running Chroma
  **server**, which we never start.

#### sqlite-vec
- ✅ Under 300 KB with no dependencies, and fits the SQLite we already use. Its one listed advisory
  was fixed in 0.1.3; the latest is 0.1.9.
- ❌ Less widely known, and still a 0.x release.

#### numpy, with no vector database
- ✅ No new package, and fast enough for a few thousand stories.
- ❌ Doesn't meet the goal of learning a vector database.

## Decision
- **Archive:** after a story is sent, append one JSON line to `data/archive/YYYY-MM.jsonl`. It is
  validated by a pydantic model and holds:
  - its unique key: the date it was posted (IST) plus its posted number, the row id in
    `posted_stories`, such as `2027-01-02-412`. The number alone can repeat, because SQLite starts
    again at 1 if 30 days without a digest let pruning empty the table;
  - the key of the earlier story it updates, if any;
  - the story id, digest date, kind and topic. The story id can't be the key: an update that shares
    its earliest article with the original has the same one;
  - the write-up: headline, facts, each side's framing and what differs;
  - for each article: headline, outlet id, link, and lean score, or a mark that it wasn't judged.
- **Never archived:** article text, RSS summaries, or the judge's quotes and reasons.
- **If the write-up fails** but the judge's output exists, the entry keeps the judge's facts and the one
  take per side shown in the message, marked as takes.
- **If archiving fails** after a story is posted, the digest carries on and the run exits with an
  error at the end. The day is still marked done, so nothing is posted twice; that entry is lost.
  A half-written line is removed, so it can't damage the next entry.
- **Headline-only days** are archived without a write-up. `--dry-run` archives nothing.
- **This amends ADRs 0005 and 0007:** outlets' headlines may be committed, in `data/archive/` only.
- **Index:** Chroma's `PersistentClient` saves to `data/chroma/`, which is gitignored. The JSONL files
  are the source of truth; the index can be deleted and rebuilt from them at any time.
- **Embeddings** come from our pinned model in `embed.py` and are passed to Chroma, so its own
  embedding functions are never used.
- **Chroma is an optional dependency** (`ask` extra), so the daily workflow doesn't install it.
- **Safety rule:** never run Chroma as a server (`chroma run`) or expose it to a network while
  these advisories are open.

Chroma is chosen over the lighter sqlite-vec because learning a well-known vector database is a goal
here, not because this amount of data needs one.

## Consequences
- Past stories become searchable, starting from the first digest after this ships.
- `digest.yml` must also commit `data/archive/` (approved by the owner on 2027-01-02).
- A digest slot must carry the judged story and write-up through to the send step, not only the
  rendered message.
- A person needs the `ask` extra and a locally built index to use the command.
- Security scanners will flag Chroma until a fixed version is released.
- Still to decide, before the `ask` command is built: how stories are split for search, the answering
  model and its prompt, the test questions, and a spending limit. `ask` runs locally, so its spend
  won't reach the `state.db` that GitHub Actions uses to enforce the $4 cap.

## Revisit if
- An advisory affects embedded use, or `ask` moves to an always-on server (v2).
- Chroma still has no fixed release by 2027-07-01: switch to sqlite-vec by rebuilding the index.
- `data/archive/` passes 50 MB.
- An outlet objects to its headlines being stored.
