"""Find archived stories by meaning, with a local Chroma index (ADR 0010, ADR 0011)."""

from pathlib import Path
from typing import Any

from news_summariser import embed
from news_summariser.archive import ArchivedStory, title_of

INDEX_DIR = Path("data/chroma")
# Enough to compare how a story developed, and small enough to keep a question near $0.001.
TOP_STORIES = 5

_COLLECTION = "stories"
# Stored with the index. Vectors from another model can't be compared with new ones, so a change
# here rebuilds it.
_INDEX_INFO = {"model": embed.MODEL_KEY}


def pieces(story: ArchivedStory) -> dict[str, str]:
    """The texts one story is searched by, keyed by section."""
    if story.facts is None:
        # Headline-only: one piece per headline, because together they pass the 128-token limit.
        return {f"headline-{i}": a.headline for i, a in enumerate(story.articles)}
    # Every piece starts with the headline: "focused on the cost to households" means little alone.
    title = title_of(story)
    sections = {"facts": story.facts}
    sections |= {side: framing.text for side, framing in story.framings.items()}
    if story.differs is not None:
        sections["differs"] = story.differs
    return {name: f"{title}\n{text}" for name, text in sections.items()}


class StoryIndex:
    """A Chroma index of the archive; it can be deleted at any time and is rebuilt when needed."""

    def __init__(self, model: embed.Encoder, folder: Path = INDEX_DIR) -> None:
        # Imported here because Chroma is an optional install (ADR 0010).
        import chromadb  # pyright: ignore[reportMissingImports]
        from chromadb.config import Settings  # pyright: ignore[reportMissingImports]

        self._model = model
        self._stories: dict[str, ArchivedStory] = {}
        # Runs inside this process and never as a server: its open advisories are all about the
        # server (ADR 0010). Usage reporting is off.
        self._client = chromadb.PersistentClient(
            path=folder, settings=Settings(anonymized_telemetry=False)
        )
        self._collection = self._open()
        if self._collection.metadata != _INDEX_INFO:
            self._client.delete_collection(_COLLECTION)
            self._collection = self._open()

    def _open(self) -> Any:
        return self._client.get_or_create_collection(
            _COLLECTION,
            metadata=_INDEX_INFO,
            configuration={"hnsw": {"space": "cosine"}},
            # Vectors always come from embed.py, never from Chroma's own model (ADR 0010).
            embedding_function=None,
        )

    def sync(self, stories: list[ArchivedStory]) -> None:
        """Make the index match the archive, embedding only what is new or changed."""
        self._stories = {s.key: s for s in stories}
        wanted = {
            f"{s.key}#{name}": (s.key, text) for s in stories for name, text in pieces(s).items()
        }
        stored = self._collection.get(include=["documents"])
        have = dict(zip(stored["ids"], stored["documents"], strict=True))

        stale = [i for i in have if i not in wanted]
        missing = {i: text for i, (_, text) in wanted.items() if have.get(i) != text}
        # Chroma limits how much one call may change.
        batch = self._client.get_max_batch_size()
        for start in range(0, len(stale), batch):
            self._collection.delete(ids=stale[start : start + batch])
        if not missing:
            return
        vectors = embed.embed_texts(missing, self._model)
        ids = list(missing)
        for start in range(0, len(ids), batch):
            part = ids[start : start + batch]
            self._collection.upsert(
                ids=part,
                documents=[missing[i] for i in part],
                embeddings=[vectors[i].tolist() for i in part],
                metadatas=[{"story": wanted[i][0]} for i in part],
            )

    def search(self, question: str, top: int = TOP_STORIES) -> list[ArchivedStory]:
        """The stories closest to the question, best first, each listed once."""
        total = self._collection.count()
        if not total:
            return []
        vector = embed.embed_texts({"question": question}, self._model)["question"].tolist()
        # Several pieces can belong to one story, so ask for more until enough stories turn up.
        wanted = min(top * 6, total)
        while True:
            found = self._collection.query(
                query_embeddings=[vector], n_results=wanted, include=["metadatas"]
            )
            keys = list(dict.fromkeys(m["story"] for m in found["metadatas"][0]))
            if len(keys) >= top or wanted == total:
                return [self._stories[k] for k in keys[:top]]
            wanted = min(wanted * 2, total)
