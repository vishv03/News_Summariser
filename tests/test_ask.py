import io
import sqlite3
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from anthropic.types import Message
from conftest import FakeClient

from news_summariser import ai, budget, cli, store
from news_summariser.archive import ArchivedArticle, ArchivedStory
from news_summariser.ask import (
    ASK_PROMPT_PATH,
    NO_ANSWER,
    OverLimit,
    answer_question,
    run_ask,
    sections,
)
from news_summariser.config import Settings, Source
from news_summariser.models import SideFraming, TokenUsage
from news_summariser.urls import url_hash

NOW = datetime(2027, 1, 15, 12, tzinfo=UTC)


def _article(source_id: str, lean: Any = "0") -> ArchivedArticle:
    return ArchivedArticle(
        headline=f"{source_id} headline",
        source_id=source_id,
        url=f"https://example.com/{source_id}",
        lean=lean,
    )


STORY = ArchivedStory(
    key="2027-01-03-9",
    update_of="2027-01-02-4",
    story_id="x",
    day=date(2027, 1, 3),
    kind="top",
    topic="economy",
    headline="Energy bill passes",
    facts="The bill passed by 12 votes.",
    framings={
        "left": SideFraming(text="Overdue climate action.", is_take=False),
        "right": SideFraming(text="A cost to households.", is_take=True),
    },
    differs="Climate or cost.",
    articles=(
        _article("guardian", "-1"),
        _article("foxnews", "+1"),
        _article("rt", None),
        _article("bbc", "insufficient"),
    ),
)


@pytest.fixture
def ask_db() -> sqlite3.Connection:
    conn, _ = store.open_db(Path("unused"), "ask", dry_run=True)
    return conn


def _reply(*parts: tuple[str, list[tuple[int, int, int]]], stop: str = "end_turn") -> Message:
    content = [
        {
            "type": "text",
            "text": text,
            "citations": [
                {
                    "type": "content_block_location",
                    "cited_text": "…",
                    "document_index": doc,
                    "start_block_index": start,
                    "end_block_index": end,
                }
                for doc, start, end in cites
            ]
            or None,
        }
        for text, cites in parts
    ]
    return Message.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-test",
            "content": content,
            "stop_reason": stop,
            "usage": {"input_tokens": 7_000, "output_tokens": 800},
        }
    )


def _ask(
    client: FakeClient, conn: sqlite3.Connection, settings: Settings, sources: dict[str, Source]
) -> str:
    return answer_question(
        client.as_client(), conn, settings, "prompt", "Why?", [STORY], {}, sources, NOW
    )


def test_sections_give_the_model_what_the_prompt_promises(sources: dict[str, Source]) -> None:
    texts = [s.text for s in sections(STORY, None, sources)]

    assert texts[0].startswith("Posted on 3 Jan 2027. Headline: Energy bill passes")
    assert "isn't in the archive" in texts[0]
    assert texts[2] == "Framing by left outlets: Overdue climate action."
    assert texts[3] == "Framing by right outlets, one article's take: A cost to households."
    rt = next(t for t in texts if "Outlet: RT" in t)
    assert "Side: international" in rt
    assert "Lean score: not judged" in rt
    bbc = next(t for t in texts if "Outlet: BBC" in t)
    assert "Side: centre. Lean score: insufficient" in bbc


def test_an_update_names_the_earlier_story(sources: dict[str, Source]) -> None:
    earlier = STORY.model_copy(
        update={"headline": "Energy bill debated", "day": date(2027, 1, 2), "update_of": None}
    )
    intro = sections(STORY, earlier, sources)[0].text
    assert "updates a story posted on 2 Jan 2027: Energy bill debated" in intro


def test_a_borrowed_headline_names_and_links_its_outlet(sources: dict[str, Source]) -> None:
    rt = STORY.articles[2]
    bare = STORY.model_copy(
        update={
            "headline": None,
            "facts": None,
            "framings": {},
            "differs": None,
            "story_id": url_hash(rt.url),
        }
    )
    intro = sections(bare, None, sources)[0]
    assert "rt headline (one outlet's own headline, from RT)" in intro.text
    assert intro.articles == (rt,)
    # The same goes for the earlier story an update points to.
    assert "from RT)" in sections(STORY, bare, sources)[0].text


def test_citations_become_numbered_sources_with_links(
    ask_db: sqlite3.Connection, settings: Settings, sources: dict[str, Source]
) -> None:
    client = FakeClient(
        [
            _reply(
                ("The right stressed cost", [(0, 3, 4)]),
                (", the left climate", [(0, 2, 3)]),
                (", and cost again", [(0, 3, 4)]),
            )
        ]
    )
    text = _ask(client, ask_db, settings, sources)

    assert text.startswith("The right stressed cost [1], the left climate [2], and cost again [1]")
    assert "[1] Energy bill passes · 3 Jan 2027 · right framing, one article's take" in text
    assert "    Fox News: https://example.com/foxnews" in text
    # A side's citation links only that side's articles.
    first, second = text.index("[1] Energy"), text.index("[2] Energy")
    assert "Guardian" not in text[first:second]
    # RT isn't linked here, but the answer could have named it, so it is still marked.
    assert "🏛 State media among these stories' outlets: RT" in text


def test_request_enables_citations_on_every_story(
    ask_db: sqlite3.Connection, settings: Settings, sources: dict[str, Source]
) -> None:
    client = FakeClient([_reply(("Yes", [(0, 1, 2)]))])
    _ask(client, ask_db, settings, sources)

    call = client.messages.calls[0]
    *documents, question = call["messages"][0]["content"]
    assert [d["citations"] for d in documents] == [{"enabled": True}]
    assert question["text"] == "Question: Why?"
    # The API rejects citations together with a structured output format.
    assert "format" not in call["output_config"]
    assert call["model"] == settings.models.ask.id


def test_no_answer_lists_the_closest_stories(
    ask_db: sqlite3.Connection, settings: Settings, sources: dict[str, Source]
) -> None:
    text = _ask(FakeClient([_reply((NO_ANSWER, []))]), ask_db, settings, sources)
    assert text == f"{NO_ANSWER} Closest stories:\n  Energy bill passes · 3 Jan 2027"


def test_prompt_uses_the_same_no_answer_sentence() -> None:
    assert f'"{NO_ANSWER}"' in ai.load_prompt(ASK_PROMPT_PATH)


def test_an_uncited_answer_is_flagged(
    ask_db: sqlite3.Connection, settings: Settings, sources: dict[str, Source]
) -> None:
    text = _ask(FakeClient([_reply(("Trust me.", []))]), ask_db, settings, sources)
    assert "cites no source" in text


def test_spend_is_logged_and_the_limit_stops_the_next_call(
    ask_db: sqlite3.Connection, settings: Settings, sources: dict[str, Source]
) -> None:
    client = FakeClient([_reply(("Yes", [(0, 1, 2)]))])
    _ask(client, ask_db, settings, sources)
    # Haiku 5.5: 7,000 x $0.10/M + 800 x $0.50/M.
    assert budget.month_to_date(ask_db, NOW) == pytest.approx(0.0011)

    usage = TokenUsage(input_tokens=1_000_000, output_tokens=0)
    budget.record_call(ask_db, settings, settings.models.ask.id, "ask", usage, NOW)
    with pytest.raises(OverLimit):
        _ask(client, ask_db, settings, sources)
    assert len(client.messages.calls) == 1


def test_a_refusal_is_still_charged(
    ask_db: sqlite3.Connection, settings: Settings, sources: dict[str, Source]
) -> None:
    client = FakeClient([_reply(("", []), stop="refusal")])
    with pytest.raises(ai.Refused):
        _ask(client, ask_db, settings, sources)
    assert budget.month_to_date(ask_db, NOW) > 0


def test_an_outlet_removed_from_sources_still_works(
    ask_db: sqlite3.Connection, settings: Settings, sources: dict[str, Source]
) -> None:
    # Every other outlet too, so each lookup meets one that is missing.
    client = FakeClient([_reply(("Yes", [(0, 0, 9)]))] * 2)
    text = _ask(client, ask_db, settings, {k: v for k, v in sources.items() if k != "foxnews"})
    assert "    foxnews: https://example.com/foxnews" in text
    assert "foxnews: https://example.com/foxnews" in _ask(client, ask_db, settings, {})

    article = next(s for s in sections(STORY, None, {}) if "Outlet: foxnews" in s.text)
    assert "Country, region and side: unknown. Lean score: +1" in article.text
    bare = STORY.model_copy(update={"headline": None})
    assert "from guardian)" in sections(bare, None, {})[0].text


def test_redirected_output_can_hold_any_character(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = io.BytesIO()
    # What Python uses on Windows when output goes to a file.
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))

    def fake_run_ask(question: str, *, search_only: bool) -> int:
        print("🏛 中文")
        return 0

    monkeypatch.setattr(cli, "run_ask", fake_run_ask)
    assert cli.main(["ask", "Why?"]) == 0
    sys.stdout.flush()
    assert raw.getvalue().decode("utf-8").strip() == "🏛 中文"


def test_an_empty_archive_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert run_ask("Why?") == 1
    assert "archive is empty" in capsys.readouterr().out
