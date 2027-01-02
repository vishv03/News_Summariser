# News Framing Digest Bot

A Telegram bot that shows how left, right and international outlets report the same story.

Once a day it reads 38 outlets from 7 world regions, groups articles about the same event across
8 languages, and posts a short comparison to a group chat: the top 5 stories, plus 3 "blindspots"
that part of the press is barely covering.

It runs on GitHub Actions with no server, and AI spending is capped at $4 a month.

**Status:** live since 31 October 2026. Breaking-news alerts are [next](#status-and-limits).

## What a story looks like

The wording below is made up to show the layout:

```
📰 Parliament passes new energy bill
The bill passed by 12 votes and takes effect in March. It raises fuel taxes and funds grid upgrades.

🔵 Left: presented as overdue climate action
🔴 Right: presented as a new cost for households
🌍 International: focused on the effect on energy imports
⚠ Loaded language: "tax raid" → tax increase
🔍 What differs: whether climate or household cost leads the story
▸ 📋 9 outlets            (tap to see each outlet's score)

[🔵 Left article]  [🔴 Right article]  [🌍 International article]
```

## Results so far

| Measure | Result | Period |
|---|---|---|
| Days with all 8 stories posted | 32 of 32 | 15 Nov – 16 Dec 2026 |
| Completed workflow runs | 284, none failed | 31 Oct – 16 Dec 2026 |
| Unique article links collected | 63,600+ | 16 Nov – 15 Dec 2026 |
| AI cost | $3.32 | 16 Nov – 15 Dec 2026 |

## How it works

```mermaid
flowchart LR
    RSS[38 RSS feeds] --> ING[Ingest]
    ING --> CL[Cluster<br/>local embeddings]
    CL --> SEL[Select<br/>top 5 + 3 blindspots]
    SEL --> JDG[Judge lean<br/>Claude Haiku]
    JDG --> SUM[Write comparison<br/>Claude Sonnet]
    SUM --> TG[Telegram]
    ING <--> DB[(SQLite)]
    TG --> DB
```

1. **Ingest:** fetches every feed, removes duplicate links and records which feeds are healthy.
2. **Cluster:** a multilingual model that runs locally places articles about the same event close
   together, so nothing is translated or sent to a paid AI yet.
3. **Select:** ranks stories by how many outlets, regions and political sides cover them, with at
   most two top stories per topic.
4. **Judge:** Claude Haiku scores each article's lean, tags its framing and flags loaded words.
5. **Write:** Claude Sonnet turns those judgments into a short comparison.
6. **Send:** posts each story and records it straight away, so a repeat run sends only what's missing.

The full design is in [docs/architecture.md](docs/architecture.md).

## Design decisions

- **Each outlet is scored on its own scale.** A US outlet is placed on the US left/right spectrum, not
  compared directly with one in Spain or Brazil. The judge can also answer "insufficient" instead of
  guessing. ([ADR 0002](docs/adr/0002-lean-judging-ai-with-outlet-baseline.md))
- **Free local matching comes before paid AI.** Only articles in stories that make the digest are
  judged. ([ADR 0006](docs/adr/0006-clustering-embeddings-and-stories.md))
- **The budget is enforced in code.** Each run is checked against the monthly cap first. If it would go
  over, the digest is headlines only. ([ADR 0008](docs/adr/0008-judge-summary-and-budget.md))
- **A missed message is better than a duplicate.** If Telegram times out, the message isn't resent,
  because it may have arrived. ([ADR 0009](docs/adr/0009-telegram-delivery-and-idempotent-posting.md))
- **Article text never enters this repo.** The committed database holds hashes, ids and counters.
  RSS summaries stay in a separate cache for 48 hours. Posted stories are archived with outlets'
  headlines and links only. ([ADR 0005](docs/adr/0005-ingest-store-and-feed-health.md),
  [ADR 0010](docs/adr/0010-story-archive-and-chroma.md))

All eleven decision records, with the options considered, are in [docs/adr](docs/adr/README.md).

## Try it

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.12 if you don't have it.

```bash
git clone https://github.com/vishv03/News_Summariser.git
cd News_Summariser
uv sync
uv run python -m news_summariser digest --dry-run
```

The dry run fetches real news and prints a digest with placeholder AI text. It needs no keys, costs
nothing and posts nothing. The first run downloads a language model of about 470 MB.

| Command | What it does |
|---|---|
| `digest --dry-run` | Prints a digest with placeholder AI text |
| `digest --dry-run --live` | Uses real AI and costs money, but posts nothing |
| `digest` | Builds the digest and posts it to Telegram |
| `ingest` | Fetches the feeds and stores new articles |
| `feed-issues` | Opens or closes GitHub issues for broken feeds |
| `ask "question"` | Answers from past stories, with sources (see below) |

Put `uv run python -m news_summariser` before each one.

### Ask about past stories

Every posted story is kept in `data/archive/`. `ask` searches them by meaning with a local Chroma index,
then Claude Haiku answers from the stories it found and cites the exact section behind each claim. If
the archive doesn't cover the question, it says so.

```bash
uv sync --extra ask
uv run python -m news_summariser ask --search-only "energy bill"
uv run --env-file .env python -m news_summariser ask "How did each side cover the energy bill?"
```

`--search-only` lists the closest stories, and is free and needs no key. A full answer costs about $0.001,
and `ask` stops at $0.10 a month. ([ADR 0011](docs/adr/0011-ask-command.md))

#### Run it with Docker

The image includes the language model and Chroma, so you don't need Python or uv. It takes about
3.4 GB of disk. Run these from the project folder:

```bash
docker compose build
docker compose run --rm ask --search-only "energy bill"
docker compose run --rm ask "How did each side cover the energy bill?"
```

Your `data/` folder is shared with the container, and only `ANTHROPIC_API_KEY` is passed in from `.env`.
On Linux, if your user id isn't 1000, add `--user "$(id -u):$(id -g)"` after `--rm`.

### Use your own keys

Copy `.env.example` to `.env` and fill in the values. The bot doesn't load `.env` by itself, so pass it
to uv:

```bash
uv run --env-file .env python -m news_summariser digest --dry-run --live
```

| Name | Needed for |
|---|---|
| `ANTHROPIC_API_KEY` | Real AI output, and `ask` |
| `TELEGRAM_BOT_TOKEN` | Posting |
| `TELEGRAM_CHAT_ID` | Posting (the group's id) |
| `TELEGRAM_DIGEST_TOPIC_ID` | Posting (the topic inside the group) |

To run it on a schedule, fork the repo, turn on Actions in your fork, and add the same four names as
Actions secrets. The schedule is in [digest.yml](.github/workflows/digest.yml).

## Project layout

```
config/               outlets with their usual lean, AI models, prices and budget
prompts/              instructions for the judge, the write-up and `ask`
src/news_summariser/  the pipeline, one module per step
tests/                186 tests; none call a paid API or post to Telegram
docs/                 architecture and decision records
data/state.db         links seen, feed health, posted stories and AI spend
data/archive/         posted stories as monthly JSONL files
```

## Development

```bash
uv run pytest -q
uv run ruff check .
uv run pyright
```

I designed this project and made its decisions: the sources, thresholds, ranking rules, judging rubric
and budget. [Claude Code](https://claude.com/claude-code) wrote the code under rules set out in
[CLAUDE.md](CLAUDE.md). It can't commit or push, and it must ask before adding packages or changing
sources and prompts.

## Status and limits

- **Arrival time varies.** The digest is scheduled for about 07:00 IST, but GitHub often starts
  scheduled jobs hours late.
- **Lean scores are judgments, not facts.** US and UK baselines draw on public media-bias ratings. The
  "local" baselines, which describe an outlet's stance towards its government, are my own.
- **It reads summaries, not full articles.** The bot uses the title and summary in each RSS feed, and
  doesn't go around paywalls.
- **Next:** breaking-news alerts using [GDELT](https://www.gdeltproject.org/), then an always-on
  version with bot commands.
