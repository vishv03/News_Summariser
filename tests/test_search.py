import re
import zlib
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from news_summariser.archive import ArchivedArticle, ArchivedStory, append_story, load_stories
from news_summariser.models import SideFraming
from news_summariser.search import StoryIndex, pieces

# Chroma is an optional install; everything else must still be testable without it.
pytest.importorskip("chromadb")


class WordEncoder:
    """Stands in for the real model: texts that share words get similar vectors."""

    def __init__(self) -> None:
        self.encoded: list[str] = []

    def encode(self, inputs: Sequence[str], /, **kwargs: Any) -> np.ndarray:
        self.encoded += inputs
        vectors = np.full((len(inputs), 256), 1e-3, dtype=np.float32)
        for row, text in zip(vectors, inputs, strict=True):
            for word in re.findall(r"\w+", text.lower()):
                row[zlib.crc32(word.encode()) % 256] += 1
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def _story(n: int, headline: str, facts: str | None = "Something happened.") -> ArchivedStory:
    full = facts is not None
    return ArchivedStory(
        key=f"2027-01-03-{n}",
        update_of=None,
        story_id="x",
        day=date(2027, 1, 3),
        kind="top",
        topic="economy",
        headline=headline if full else None,
        facts=facts,
        framings={"right": SideFraming(text="Costly for households.", is_take=False)}
        if full
        else {},
        differs="Emphasis." if full else None,
        articles=(
            ArchivedArticle(headline=headline, source_id="bbc", url="https://a.com", lean=None),
            ArchivedArticle(
                headline="Segundo titular", source_id="rt", url="https://b.com", lean=None
            ),
        ),
    )


def test_each_section_is_searched_with_its_headline() -> None:
    assert pieces(_story(1, "Energy bill passes")) == {
        "facts": "Energy bill passes\nSomething happened.",
        "right": "Energy bill passes\nCostly for households.",
        "differs": "Energy bill passes\nEmphasis.",
    }


def test_headline_only_story_is_searched_by_each_headline() -> None:
    assert pieces(_story(1, "Energy bill passes", facts=None)) == {
        "headline-0": "Energy bill passes",
        "headline-1": "Segundo titular",
    }


def test_search_returns_each_story_once_best_first(tmp_path: Path) -> None:
    index = StoryIndex(WordEncoder(), tmp_path)
    stories = [_story(i, f"Topic{i} news") for i in range(12)]
    index.sync([*stories, _story(99, "Volcano erupts in Iceland")])

    found = index.search("volcano Iceland")
    assert found[0].key == "2027-01-03-99"
    assert len(found) == len({s.key for s in found}) == 5


def test_search_keeps_looking_past_a_story_with_many_pieces(tmp_path: Path) -> None:
    # One 40-article headline-only story fills the first results on its own.
    big = _story(1, "Volcano", facts=None)
    big = big.model_copy(update={"articles": big.articles[:1] * 40})
    index = StoryIndex(WordEncoder(), tmp_path)
    index.sync([big, _story(2, "Budget vote"), _story(3, "Cup final")])

    assert {s.key for s in index.search("volcano")} == {
        "2027-01-03-1",
        "2027-01-03-2",
        "2027-01-03-3",
    }


def test_sync_embeds_only_what_changed_and_drops_what_is_gone(tmp_path: Path) -> None:
    first, second = _story(1, "Energy bill passes"), _story(2, "Budget vote")
    StoryIndex(WordEncoder(), tmp_path).sync([first, second])

    encoder = WordEncoder()
    index = StoryIndex(encoder, tmp_path)
    index.sync([first, second])
    assert encoder.encoded == []

    edited = first.model_copy(update={"facts": "It passed by 12 votes."})
    index.sync([edited])
    assert encoder.encoded == ["Energy bill passes\nIt passed by 12 votes."]
    assert [s.key for s in index.search("budget vote")] == [first.key]


def test_archive_round_trip_survives_odd_line_breaks(tmp_path: Path) -> None:
    # U+2028 is a line break to str.splitlines() but not to JSON.
    stories = [_story(1, "Odd\u2028headline"), _story(2, "Budget vote")]
    for story in stories:
        append_story(story, tmp_path)
    assert load_stories(tmp_path) == stories
