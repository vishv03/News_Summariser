import json
import sqlite3
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from conftest import NOW, MakeArticle

from news_summariser import archive, digest, store
from news_summariser.config import Source
from news_summariser.digest import Slot, digest_day_for, record_sent
from news_summariser.models import ChainLink, Pick, RenderedMessage, Selection, Story

DAY = date(2026, 10, 31)
# Real outlet ids, because archiving looks each one up in sources.yaml.
OUTLETS = {"a": "bbc", "b": "foxnews", "c": "guardian"}


@pytest.fixture(autouse=True)
def archive_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep every test here away from the real data/archive/."""
    folder = tmp_path / "archive"
    monkeypatch.setattr(archive, "ARCHIVE_DIR", folder)
    return folder


def _pick(make_article: MakeArticle, *hashes: str, kind: str = "top") -> Pick:
    story = Story(articles=tuple(make_article(h, source_id=OUTLETS[h]) for h in hashes))
    return Pick(story=story, topic="economy", score=1.0, kind=kind)  # type: ignore[arg-type]


def test_digest_day_is_the_ist_date() -> None:
    # 19:00 UTC is already 00:30 the next day in IST.
    assert digest_day_for(datetime(2026, 10, 31, 19, tzinfo=UTC)) == date(2026, 11, 1)
    assert digest_day_for(datetime(2026, 10, 31, 1, 15, tzinfo=UTC)) == DAY


def test_start_is_idempotent(state: sqlite3.Connection) -> None:
    assert store.digest_day(state, DAY) is None
    first = store.start_digest_day(state, DAY, NOW)
    store.record_header_sent(state, DAY)
    again = store.start_digest_day(state, DAY, NOW + timedelta(hours=1))

    assert not first.header_sent
    # A retry keeps the earlier attempt's progress.
    assert again.header_sent and not again.done


def test_each_sent_story_is_recorded_and_counted(
    state: sqlite3.Connection, make_article: MakeArticle, sources: dict[str, Source]
) -> None:
    store.start_digest_day(state, DAY, NOW)
    record_sent(state, DAY, Slot(pick=None, message=RenderedMessage(text="h")), sources, NOW)
    top = _pick(make_article, "a", "b")
    record_sent(state, DAY, Slot(pick=top, message=RenderedMessage(text="t")), sources, NOW)
    record_sent(
        state,
        DAY,
        Slot(pick=_pick(make_article, "c", kind="one_sided"), message=RenderedMessage(text="o")),
        sources,
        NOW,
    )

    progress = store.digest_day(state, DAY)
    assert progress is not None
    assert (progress.header_sent, progress.top_sent, progress.blindspots_sent) == (True, 1, 1)
    # Selection on a retry sees the sent story as a repeat (ADR 0009).
    posted = store.posted_stories(state)
    assert [p.url_hashes for p in posted] == [frozenset({"a", "b"}), frozenset({"c"})]
    assert posted[0].posted_outlets == frozenset({OUTLETS["a"], OUTLETS["b"]})


def test_finish_writes_chain_links_and_marks_done(
    state: sqlite3.Connection, make_article: MakeArticle
) -> None:
    store.start_digest_day(state, DAY, NOW)
    store.record_story_sent(state, DAY, _pick(make_article, "a"), NOW - timedelta(days=2))
    posted_id = store.posted_stories(state)[0].id
    links = [ChainLink(posted_story_id=posted_id, url_hash="z", source_id="sz")]

    store.finish_digest_day(state, DAY, links, NOW)

    progress = store.digest_day(state, DAY)
    assert progress is not None and progress.done
    posted = store.posted_stories(state)[0]
    assert posted.url_hashes == {"a", "z"}
    # Chained articles match follow-ups but aren't "already shown" outlets (ADR 0007).
    assert posted.posted_outlets == {OUTLETS["a"]}
    last_linked = state.execute("SELECT last_linked_at FROM posted_stories").fetchone()[0]
    assert datetime.fromisoformat(last_linked) == NOW


def test_old_digest_days_are_pruned(state: sqlite3.Connection) -> None:
    cache, _ = store.open_db(store.CACHE_PATH, "cache", dry_run=True)
    store.start_digest_day(state, DAY - timedelta(days=40), NOW)
    store.start_digest_day(state, DAY, NOW)

    store.prune(state, cache, NOW)

    assert store.digest_day(state, DAY - timedelta(days=40)) is None
    assert store.digest_day(state, DAY) is not None


def _archived(archive_dir: Path, month: str) -> list[archive.ArchivedStory]:
    lines = (archive_dir / f"{month}.jsonl").read_text(encoding="utf-8").splitlines()
    return [archive.ArchivedStory.model_validate_json(line) for line in lines]


def test_an_update_points_to_the_earlier_archive_entry(
    state: sqlite3.Connection,
    make_article: MakeArticle,
    sources: dict[str, Source],
    archive_dir: Path,
) -> None:
    message = RenderedMessage(text="t")
    record_sent(state, DAY, Slot(pick=_pick(make_article, "a"), message=message), sources, NOW)
    update = _pick(make_article, "a", "b").model_copy(update={"update_of": 1})
    later = NOW + timedelta(days=2)
    record_sent(state, digest_day_for(later), Slot(pick=update, message=message), sources, later)

    first = _archived(archive_dir, "2026-10")[0]
    second = _archived(archive_dir, "2026-11")[0]
    assert (first.key, first.update_of) == ("2026-10-31-1", None)
    assert (second.key, second.update_of) == ("2026-11-02-2", first.key)


def test_keys_stay_unique_when_posted_numbers_restart(
    state: sqlite3.Connection,
    make_article: MakeArticle,
    sources: dict[str, Source],
    archive_dir: Path,
) -> None:
    cache, _ = store.open_db(store.CACHE_PATH, "cache", dry_run=True)
    slot = Slot(pick=_pick(make_article, "a"), message=RenderedMessage(text="t"))
    record_sent(state, DAY, slot, sources, NOW)
    # Long enough without a digest for pruning to empty posted_stories.
    later = NOW + timedelta(days=40)
    store.prune(state, cache, later)
    record_sent(state, digest_day_for(later), slot, sources, later)

    assert [p.id for p in store.posted_stories(state)] == [1]
    keys = [_archived(archive_dir, month)[0].key for month in ("2026-10", "2026-12")]
    assert keys == ["2026-10-31-1", "2026-12-10-1"]


RunDigest = Callable[[], int]


@pytest.fixture
def run_two_stories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_article: MakeArticle
) -> RunDigest:
    """A real run_digest posting a header and two stories, with the feeds, AI and Telegram faked."""
    slots = [
        Slot(pick=None, message=RenderedMessage(text="h")),
        Slot(pick=_pick(make_article, "a"), message=RenderedMessage(text="1")),
        Slot(pick=_pick(make_article, "b"), message=RenderedMessage(text="2")),
    ]

    async def fake_send(
        target: object, messages: Sequence[RenderedMessage], on_sent: Callable[[int], None]
    ) -> list[int]:
        for i in range(len(messages)):
            on_sent(i)
        return []

    target = digest.TelegramTarget(token="t", chat_id=1, topic_id=1)
    selection = Selection(top=(), blindspots=(), chain_links=())
    monkeypatch.setattr(store, "STATE_PATH", tmp_path / "state.db")
    monkeypatch.setattr(store, "CACHE_PATH", tmp_path / "cache.db")
    monkeypatch.setattr(digest, "telegram_target", lambda: target)
    monkeypatch.setattr(digest, "run_ingest", lambda *a, **k: None)
    monkeypatch.setattr(digest, "Anthropic", lambda: None)
    monkeypatch.setattr(digest, "build", lambda *a, **k: (slots, selection))
    monkeypatch.setattr(digest, "_send", fake_send)
    return lambda: digest.run_digest(dry_run=False, now=NOW)


def _progress(tmp_path: Path) -> tuple[int, bool]:
    conn, _ = store.open_db(tmp_path / "state.db", "state")
    progress = store.digest_day(conn, DAY)
    conn.close()
    assert progress is not None
    return progress.top_sent, progress.done


def test_posted_stories_are_archived(
    run_two_stories: RunDigest, archive_dir: Path, tmp_path: Path
) -> None:
    assert run_two_stories() == 0

    lines = (archive_dir / "2026-10.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["story_id"] for line in lines] == ["a", "b"]
    assert _progress(tmp_path) == (2, True)


def test_archive_failure_keeps_sending_then_fails_the_run(
    run_two_stories: RunDigest, archive_dir: Path, tmp_path: Path
) -> None:
    # A file where the folder should be makes every archive write fail.
    archive_dir.write_text("")

    assert run_two_stories() == 1
    # Both stories are on record and the day is done, so a re-run can't post them again.
    assert _progress(tmp_path) == (2, True)


def test_dry_run_archives_nothing(
    run_two_stories: RunDigest, archive_dir: Path, tmp_path: Path
) -> None:
    assert digest.run_digest(dry_run=True, now=NOW) == 0
    assert not archive_dir.exists()
