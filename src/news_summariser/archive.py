"""The story archive: one JSON line per posted story, committed to the public repo (ADR 0010)."""

import os
from collections.abc import Mapping
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from news_summariser.config import Source
from news_summariser.models import (
    JudgedStory,
    Lean,
    Pick,
    PickKind,
    SideFraming,
    StoryWriteup,
    Topic,
)
from news_summariser.render import side_framings
from news_summariser.selection import Side
from news_summariser.urls import url_hash

ARCHIVE_DIR = Path("data/archive")


class ArchivedArticle(BaseModel):
    """One article of an archived story; never its text or RSS summary."""

    model_config = ConfigDict(frozen=True)

    headline: str
    source_id: str
    url: str
    # None when the article wasn't judged, which is not the same as "insufficient": there the judge
    # read it and found no clear slant.
    lean: Lean | None


class ArchivedStory(BaseModel):
    """One posted story, as kept in data/archive/."""

    model_config = ConfigDict(frozen=True)

    # From archive_key. story_id can't be the key: an update that shares its earliest article with
    # the original has the same one.
    key: str
    # The key of the story this one updates. It may be missing from the archive, when that story
    # was posted before the archive began.
    update_of: str | None
    story_id: str
    day: date
    kind: PickKind
    topic: Topic
    # headline and differs are None without a write-up; facts is None only when headline-only.
    headline: str | None
    facts: str | None
    framings: dict[Side, SideFraming]
    differs: str | None
    articles: tuple[ArchivedArticle, ...]


def archive_key(posted_on: date, posted_id: int) -> str:
    """The unique key of an archived story: the IST date it was posted plus its posted number."""
    # The number alone can repeat: it is a row id, and SQLite starts again at 1 once pruning has
    # emptied posted_stories (30 days without a digest). By then the date is different.
    return f"{posted_on.isoformat()}-{posted_id}"


def archive_entry(
    key: str,
    update_of: str | None,
    day: date,
    pick: Pick,
    judged: JudgedStory | None,
    writeup: StoryWriteup | None,
    sources: Mapping[str, Source],
) -> ArchivedStory:
    """Build the archive entry for a story that was just posted."""
    judgments = judged.judgments if judged is not None else {}
    return ArchivedStory(
        key=key,
        update_of=update_of,
        story_id=pick.story.story_id,
        day=day,
        kind=pick.kind,
        topic=pick.topic,
        headline=writeup.headline if writeup is not None else None,
        facts=judged.facts if judged is not None else None,
        framings=side_framings(pick.story, judged, writeup, sources),
        differs=writeup.differs if writeup is not None else None,
        articles=tuple(
            ArchivedArticle(
                headline=a.title,
                source_id=a.source_id,
                url=a.url,
                lean=j.lean if (j := judgments.get(a.url_hash)) is not None else None,
            )
            for a in pick.story.articles
        ),
    )


def append_story(entry: ArchivedStory, folder: Path = ARCHIVE_DIR) -> None:
    """Add one story to its month's file, creating the folder and file if needed."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{entry.day:%Y-%m}.jsonl"
    # Bytes, not text: Windows would otherwise write CRLF, and the files must match everywhere.
    line = (entry.model_dump_json() + "\n").encode("utf-8")
    size = path.stat().st_size if path.exists() else 0
    try:
        with path.open("ab") as f:
            f.write(line)
    except OSError:
        # A full disk can leave half a line, and the next story would be glued onto it.
        if path.exists():
            os.truncate(path, size)
        raise


def load_stories(folder: Path = ARCHIVE_DIR) -> list[ArchivedStory]:
    """Read every archived story, oldest file first."""
    return [
        ArchivedStory.model_validate_json(line)
        for path in sorted(folder.glob("*.jsonl"))
        # Not splitlines(): it also splits on characters such as U+2028 that JSON leaves alone.
        for line in path.read_text(encoding="utf-8").split("\n")
        if line.strip()
    ]


def earliest_article(story: ArchivedStory) -> ArchivedArticle:
    """The story's first article, whose headline stands in when there is no write-up."""
    # story_id is the earliest article's url_hash, and the archive keeps no publishing times.
    earliest = (a for a in story.articles if url_hash(a.url) == story.story_id)
    return next(earliest, story.articles[0])


def title_of(story: ArchivedStory) -> str:
    """The headline readers saw: the write-up's, or else the earliest article's."""
    return story.headline if story.headline is not None else earliest_article(story).headline
