"""Answer questions about past stories, citing the archive (ADR 0011)."""

import logging
import os
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

import anthropic
from anthropic import Anthropic
from anthropic.types import ContentBlockParam, Message
from pydantic import BaseModel, ConfigDict

from news_summariser import ai, archive, budget, store
from news_summariser.archive import ArchivedArticle, ArchivedStory, earliest_article, title_of
from news_summariser.config import Settings, Source, load_settings, load_sources
from news_summariser.render import SIDES, STATE_ICON
from news_summariser.selection import Side, side_of

log = logging.getLogger(__name__)

ASK_PROMPT_PATH = Path("prompts/ask.md")
# Must match prompts/ask.md word for word: the closest stories are listed when this comes back.
NO_ANSWER = "The archive doesn't cover this."
# Plenty for 150 words plus thinking, and it caps one answer at a fraction of a cent.
MAX_TOKENS = 4_000
# Links shown under one source; a big story has over 20 articles.
MAX_LINKS = 3
KEY_VAR = "ANTHROPIC_API_KEY"


class Section(BaseModel):
    """One citable block: what the model reads, and what readers see if it is cited."""

    model_config = ConfigDict(frozen=True)

    text: str
    label: str
    articles: tuple[ArchivedArticle, ...]


class OverLimit(Exception):
    """This month's spending limit for `ask` is used up."""


def _day(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def _side(article: ArchivedArticle, sources: Mapping[str, Source]) -> Side | None:
    # The archive outlives sources.yaml, so an outlet may no longer be listed there.
    source = sources.get(article.source_id)
    return side_of(source) if source is not None else None


def _name(source_id: str, sources: Mapping[str, Source]) -> str:
    return sources[source_id].name if source_id in sources else source_id


def _is_state(source_id: str, sources: Mapping[str, Source]) -> bool:
    return source_id in sources and sources[source_id].ownership == "state"


def _one_per_side(
    story: ArchivedStory, sources: Mapping[str, Source]
) -> tuple[ArchivedArticle, ...]:
    # Facts and differences belong to the whole story, so their links show every side equally.
    firsts = [next((a for a in story.articles if _side(a, sources) == s), None) for s in SIDES]
    return tuple(a for a in firsts if a is not None) or story.articles[:1]


def _article_text(article: ArchivedArticle, sources: Mapping[str, Source]) -> str:
    source = sources.get(article.source_id)
    if source is None:
        # Not "centre": that would be a claim about the outlet.
        details = "Country, region and side: unknown."
    else:
        details = (
            f"Country: {source.country}. Region: {source.region}."
            f" Side: {side_of(source) or 'centre'}."
        )
    return (
        f"Article. Outlet: {_name(article.source_id, sources)}. {details}"
        f" Lean score: {article.lean or 'not judged'}."
        f" Headline: {article.headline}"
    )


def _headline(story: ArchivedStory, sources: Mapping[str, Source]) -> str:
    if story.headline is not None:
        return story.headline
    # Without the outlet's name, the model could repeat its claim as the digest's own or as fact.
    outlet = _name(earliest_article(story).source_id, sources)
    return f"{title_of(story)} (one outlet's own headline, from {outlet})"


def sections(
    story: ArchivedStory, earlier: ArchivedStory | None, sources: Mapping[str, Source]
) -> list[Section]:
    """Split one story into the blocks the model reads and can cite."""
    whole_story = _one_per_side(story, sources)
    intro = f"Posted on {_day(story.day)}. Headline: {_headline(story, sources)}"
    if earlier is not None:
        intro += (
            f"\nThis updates a story posted on {_day(earlier.day)}: {_headline(earlier, sources)}"
        )
    elif story.update_of is not None:
        intro += "\nThis updates an earlier story that isn't in the archive."
    # A borrowed headline links to the outlet that wrote it.
    headline_links = whole_story if story.headline is not None else (earliest_article(story),)
    result = [Section(text=intro, label="headline", articles=headline_links)]
    if story.facts is not None:
        result.append(Section(text=f"Facts: {story.facts}", label="facts", articles=whole_story))
    for side in SIDES:
        framing = story.framings.get(side)
        if framing is None:
            continue
        # The exact mark prompts/ask.md explains, so one article isn't read as its whole side.
        mark = ", one article's take" if framing.is_take else ""
        result.append(
            Section(
                text=f"Framing by {side} outlets{mark}: {framing.text}",
                label=f"{side} framing{mark}",
                articles=tuple(a for a in story.articles if _side(a, sources) == side),
            )
        )
    if story.differs is not None:
        result.append(
            Section(
                text=f"What differs: {story.differs}", label="what differs", articles=whole_story
            )
        )
    result += [
        Section(text=_article_text(a, sources), label="outlet's headline", articles=(a,))
        for a in story.articles
    ]
    return result


def _content(
    question: str, stories: Sequence[ArchivedStory], blocks: Sequence[Sequence[Section]]
) -> list[ContentBlockParam]:
    content: list[ContentBlockParam] = [
        {
            "type": "document",
            "title": f"{title_of(story)} ({_day(story.day)})",
            # One block per section: the API cites whole blocks and never splits them further.
            "source": {
                "type": "content",
                "content": [{"type": "text", "text": s.text} for s in story_blocks],
            },
            "citations": {"enabled": True},
        }
        for story, story_blocks in zip(stories, blocks, strict=True)
    ]
    content.append({"type": "text", "text": f"Question: {question}"})
    return content


def _links(articles: Sequence[ArchivedArticle], sources: Mapping[str, Source]) -> list[str]:
    lines: list[str] = []
    for a in articles[:MAX_LINKS]:
        state = f"{STATE_ICON} " if _is_state(a.source_id, sources) else ""
        lines.append(f"    {state}{_name(a.source_id, sources)}: {a.url}")
    if len(articles) > MAX_LINKS:
        lines.append(f"    +{len(articles) - MAX_LINKS} more")
    return lines


def _story_line(story: ArchivedStory) -> str:
    return f"{title_of(story)} · {_day(story.day)}"


def closest(stories: Sequence[ArchivedStory]) -> str:
    """List stories by headline and date."""
    return "\n".join(f"  {_story_line(s)}" for s in stories)


def format_answer(
    reply: Message,
    stories: Sequence[ArchivedStory],
    blocks: Sequence[Sequence[Section]],
    sources: Mapping[str, Source],
) -> str:
    """Turn a reply into text with numbered markers, followed by its sources and links."""
    # The same section cited twice keeps one number.
    numbers: dict[tuple[int, int], int] = {}
    answer = ""
    for block in reply.content:
        if block.type != "text":
            continue
        cited: list[int] = []
        for c in block.citations or []:
            if c.type != "content_block_location":
                continue
            for i in range(c.start_block_index, c.end_block_index):
                number = numbers.setdefault((c.document_index, i), len(numbers) + 1)
                if number not in cited:
                    cited.append(number)
        answer += block.text + "".join(f" [{n}]" for n in cited)
    answer = answer.strip()

    if answer == NO_ANSWER:
        return f"{answer} Closest stories:\n{closest(stories)}"
    parts = [answer]
    if numbers:
        lines: list[str] = []
        for (doc, i), number in numbers.items():
            section = blocks[doc][i]
            lines.append(f"[{number}] {_story_line(stories[doc])} · {section.label}")
            lines += _links(section.articles, sources)
        parts.append("\n".join(lines))
    else:
        parts.append("⚠ This answer cites no source, so treat it with care.")
    # Every state outlet the model could have named, not only the ones linked above: an answer may
    # shorten a name, so searching its text for them would miss some (ADR 0011).
    outlets = {a.source_id for s in stories for a in s.articles}
    state = sorted(_name(o, sources) for o in outlets if _is_state(o, sources))
    if state:
        parts.append(f"{STATE_ICON} State media among these stories' outlets: {', '.join(state)}")
    return "\n\n".join(parts)


def answer_question(
    client: Anthropic,
    spend_conn: sqlite3.Connection,
    settings: Settings,
    prompt: str,
    question: str,
    stories: Sequence[ArchivedStory],
    by_key: Mapping[str, ArchivedStory],
    sources: Mapping[str, Source],
    now: datetime,
) -> str:
    """Answer from the given stories; raises OverLimit, ai.Refused or anthropic.APIError."""
    if budget.month_to_date(spend_conn, now) >= settings.budget.ask_cap_usd:
        raise OverLimit
    # Oldest first, so a story that developed reads in order.
    stories = sorted(stories, key=lambda s: s.day)
    blocks = [
        sections(s, by_key.get(s.update_of) if s.update_of else None, sources) for s in stories
    ]
    model = settings.models.ask
    # Not ai.ask: the API doesn't allow citations together with structured output.
    reply = client.messages.create(
        model=model.id,
        max_tokens=MAX_TOKENS,
        system=prompt,
        messages=[{"role": "user", "content": _content(question, stories, blocks)}],
        output_config={"effort": model.effort},
    )
    # Logged before anything can fail, so every billed call counts toward the limit.
    budget.record_call(
        spend_conn, settings, model.id, "ask", budget.usage_from_api(reply.usage), now
    )
    if reply.stop_reason == "refusal":
        raise ai.Refused(str(reply.stop_details))
    text = format_answer(reply, stories, blocks, sources)
    if reply.stop_reason != "end_turn":
        text += "\n\n⚠ This answer was cut off."
    return text


def run_ask(question: str, *, search_only: bool = False, now: datetime | None = None) -> int:
    """Search the archive, answer the question and print it; return the process exit code."""
    stories = archive.load_stories()
    if not stories:
        print("The archive is empty: it fills as digests are posted. Pull the latest main first.")
        return 1
    if not search_only and not os.environ.get(KEY_VAR):
        print(f"{KEY_VAR} isn't set. Add it to .env, or use --search-only, which is free.")
        return 1
    # Imported late: loading the model is slow, and these checks shouldn't wait for it.
    from news_summariser import embed, search

    try:
        index = search.StoryIndex(embed.load_model())
    except ModuleNotFoundError as e:
        if e.name != "chromadb":
            raise
        print("ask needs its optional packages. Run: uv sync --extra ask")
        return 1
    index.sync(stories)
    found = index.search(question)
    if search_only:
        print(closest(found))
        return 0

    sources = {s.id: s for s in load_sources(include_disabled=True)}
    conn, _ = store.open_db(store.ASK_PATH, "ask")
    with closing(conn):
        settings = load_settings()
        try:
            print(
                answer_question(
                    Anthropic(),
                    conn,
                    settings,
                    ai.load_prompt(ASK_PROMPT_PATH),
                    question,
                    found,
                    {s.key: s for s in stories},
                    sources,
                    now or datetime.now(UTC),
                )
            )
        except OverLimit:
            print(
                f"This month's ${settings.budget.ask_cap_usd:.2f} limit for ask is used up."
                f" Closest stories:\n{closest(found)}"
            )
            return 1
        except ai.Refused:
            print(f"The model declined to answer. Closest stories:\n{closest(found)}")
            return 1
        except anthropic.APIError as e:
            log.error("the API call failed: %s", type(e).__name__)
            return 1
    return 0
