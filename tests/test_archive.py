import io
from datetime import date
from pathlib import Path

import pytest
from conftest import MakeArticle

from news_summariser.archive import ArchivedStory, append_story, archive_entry, archive_key
from news_summariser.config import Source
from news_summariser.models import (
    ArticleJudgment,
    JudgedStory,
    Lean,
    LoadedWord,
    Pick,
    SideFraming,
    Story,
    StoryWriteup,
)

DAY = date(2026, 10, 31)
KEY = "2026-10-31-7"
EARLIER = "2026-10-30-3"


def _judgment(lean: Lean, take: str) -> ArticleJudgment:
    scored = lean != "insufficient"
    return ArticleJudgment(
        article_id="x",
        lean=lean,
        reason="SECRET reason" if scored else None,
        confidence="high" if scored else None,
        framing_tags=["conflict"],
        loaded_words=[LoadedWord(quote="SECRET quote", neutral="n")],
        take=take,
    )


@pytest.fixture
def pick(make_article: MakeArticle) -> Pick:
    articles = (
        make_article("l1", source_id="nyt", title="Left title", summary="SECRET summary"),
        make_article("r1", source_id="foxnews", title="Right title", summary="SECRET summary"),
        make_article("c1", source_id="bbc", title="Título", summary="SECRET summary"),
    )
    return Pick(story=Story(articles=articles), topic="economy", score=1.0, kind="top", update_of=3)


@pytest.fixture
def judged(pick: Pick) -> JudgedStory:
    return JudgedStory(
        story_id=pick.story.story_id,
        facts="What happened.",
        judgments={
            "l1": _judgment("-1", "Left take."),
            "r1": _judgment("insufficient", "Right take."),
        },
        not_judged=frozenset({"c1"}),
    )


WRITEUP = StoryWriteup(
    headline="Neutral headline",
    left="Left framing.",
    right=None,
    international=None,
    differs="They differ.",
)


def test_full_entry(pick: Pick, judged: JudgedStory, sources: dict[str, Source]) -> None:
    entry = archive_entry(KEY, EARLIER, DAY, pick, judged, WRITEUP, sources)

    assert (entry.key, entry.update_of) == (KEY, EARLIER)
    assert (entry.headline, entry.facts) == ("Neutral headline", "What happened.")
    # The write-up left the right out, so the message showed the judge's take, and it says so.
    assert entry.framings == {
        "left": SideFraming(text="Left framing.", is_take=False),
        "right": SideFraming(text="Right take.", is_take=True),
    }
    # "insufficient" (judged, no slant) stays distinct from None (never judged).
    assert [a.lean for a in entry.articles] == ["-1", "insufficient", None]


def test_failed_writeup_keeps_facts_and_takes(
    pick: Pick, judged: JudgedStory, sources: dict[str, Source]
) -> None:
    entry = archive_entry(KEY, EARLIER, DAY, pick, judged, None, sources)

    assert (entry.headline, entry.facts, entry.differs) == (None, "What happened.", None)
    assert {s: (f.text, f.is_take) for s, f in entry.framings.items()} == {
        "left": ("Left take.", True),
        "right": ("Right take.", True),
    }


def test_headline_only_keeps_the_articles(pick: Pick, sources: dict[str, Source]) -> None:
    entry = archive_entry(KEY, EARLIER, DAY, pick, None, None, sources)

    assert (entry.headline, entry.facts, entry.framings) == (None, None, {})
    assert [a.headline for a in entry.articles] == ["Left title", "Right title", "Título"]


def test_outlet_text_and_judge_notes_are_never_archived(
    pick: Pick, judged: JudgedStory, sources: dict[str, Source]
) -> None:
    # The archive is public: no RSS summaries, judge's reasons or quoted words (ADR 0010).
    for writeup in (WRITEUP, None):
        entry = archive_entry(KEY, EARLIER, DAY, pick, judged, writeup, sources)
        assert "SECRET" not in entry.model_dump_json()


def test_stories_are_appended_to_their_months_file(
    pick: Pick, judged: JudgedStory, sources: dict[str, Source], tmp_path: Path
) -> None:
    folder = tmp_path / "archive"
    entries = [
        archive_entry(archive_key(day, i), None, day, pick, judged, WRITEUP, sources)
        for i, day in enumerate([DAY, DAY, date(2026, 11, 1)])
    ]
    for entry in entries:
        append_story(entry, folder)

    october = (folder / "2026-10.jsonl").read_bytes()
    assert b"\r" not in october
    lines = october.decode("utf-8").splitlines()
    assert [ArchivedStory.model_validate_json(line) for line in lines] == entries[:2]
    assert (folder / "2026-11.jsonl").exists()


class HalfWriter(io.FileIO):
    """A file on a disk that fills up partway through a write."""

    def write(self, data: bytes, /) -> int:  # type: ignore[override]
        super().write(data[: len(data) // 2])
        raise OSError("no space left on device")


def test_a_failed_write_does_not_damage_the_next_entry(
    pick: Pick, sources: dict[str, Source], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, lost, last = (
        archive_entry(archive_key(DAY, i), None, DAY, pick, None, None, sources) for i in range(3)
    )
    append_story(first, tmp_path)
    with monkeypatch.context() as m:
        m.setattr(Path, "open", lambda self, mode: HalfWriter(self, mode))
        with pytest.raises(OSError, match="no space"):
            append_story(lost, tmp_path)
    append_story(last, tmp_path)

    lines = (tmp_path / "2026-10.jsonl").read_text(encoding="utf-8").splitlines()
    assert [ArchivedStory.model_validate_json(line) for line in lines] == [first, last]
