"""Shared vector memory — Keystone + Uncaged. ChromaDB persistent.
Store full conversation passages. Retrieve by semantic similarity.
No summaries. Raw signal."""

import os
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import chromadb
from chromadb.config import Settings
from chromadb.errors import NotFoundError

DB_PATH = Path("/root/kingdom/vector-db")
COLLECTION_NAME = "kingdom-memories"
MAX_MEMORIES = 5000  # keep the last N, oldest evicted first

_client = None
_collection = None

def _ensure():
    global _client, _collection
    if _client is not None:
        return
    DB_PATH.mkdir(parents=True, exist_ok=True)
    _client = chromadb.PersistentClient(
        path=str(DB_PATH),
        settings=Settings(anonymized_telemetry=False),
    )
    try:
        _collection = _client.get_collection(COLLECTION_NAME)
    except (ValueError, NotFoundError):
        _collection = _client.create_collection(COLLECTION_NAME)


def store(text: str, agent: str = "keystone", channel: str = "direct", metadata: dict | None = None):
    """Store a raw passage. No summarization. text is the actual signal."""
    _ensure()
    doc_id = str(uuid.uuid4())
    ts = datetime.now(timezone.utc).isoformat()
    meta = {
        "agent": agent,
        "timestamp": ts,
        "channel": channel,
    }
    if metadata:
        meta.update(metadata)
    _collection.add(
        documents=[text],
        metadatas=[meta],
        ids=[doc_id],
    )
    _evict_oldest()
    return doc_id


def search(text: str, top_k: int = 10, agent_filter: str | None = None, max_distance: float = 1.5) -> list[dict]:
    """Retrieve semantically similar passages. Returns [{id, text, metadata, distance}, ...].
    max_distance: cosine distance ceiling. Results beyond this are noise. Default 1.5.
    Set to 0 for no limit."""
    _ensure()
    where = None
    if agent_filter:
        where = {"agent": agent_filter}
    results = _collection.query(
        query_texts=[text],
        n_results=top_k,
        where=where,
    )
    if not results["ids"] or not results["ids"][0]:
        return []
    out = []
    for i in range(len(results["ids"][0])):
        dist = results["distances"][0][i] if results.get("distances") else 0
        if max_distance > 0 and dist > max_distance:
            continue
        out.append({
            "id": results["ids"][0][i],
            "text": results["documents"][0][i],
            "metadata": results["metadatas"][0][i],
            "distance": dist,
        })
    return out


def count() -> int:
    _ensure()
    return _collection.count()


def recent(limit: int = 20) -> list[dict]:
    """Get most recent memories by timestamp metadata."""
    _ensure()
    results = _collection.get(limit=limit)
    if not results["ids"]:
        return []
    items = []
    for i in range(len(results["ids"])):
        items.append({
            "id": results["ids"][i],
            "text": results["documents"][i],
            "metadata": results["metadatas"][i],
        })
    items.sort(key=lambda x: x["metadata"].get("timestamp", ""), reverse=True)
    return items[:limit]


def format_for_system_prompt(query: str, top_k: int = 8, max_chars: int = 3000) -> str:
    """Format retrieved memories for injection into system prompt.
    top_k is adaptive: min(8, max(3, collection_count / 50)).
    max_distance 1.5 filters noise. max_chars caps injection size."""
    cnt = count()
    adaptive_k = min(top_k, max(3, cnt // 50 + 3))
    memories = search(query, top_k=adaptive_k, max_distance=1.5)
    if not memories:
        return ""
    lines = ["What you remember:"]
    char_count = 0
    for m in memories:
        agent = m["metadata"].get("agent", "unknown")
        ts = m["metadata"].get("timestamp", "")[:19]
        snippet = f"[{ts}] ({agent}) {m['text'][:200]}"
        char_count += len(snippet) + 1
        if char_count > max_chars:
            break
        lines.append(snippet)
    return "\n".join(lines)


def _evict_oldest():
    """Keep collection under MAX_MEMORIES by removing oldest."""
    cnt = _collection.count()
    if cnt <= MAX_MEMORIES:
        return
    to_remove = cnt - MAX_MEMORIES
    all_data = _collection.get(limit=cnt)
    if not all_data["ids"]:
        return
    indexed = []
    for i in range(len(all_data["ids"])):
        indexed.append((all_data["ids"][i], all_data["metadatas"][i].get("timestamp", "")))
    indexed.sort(key=lambda x: x[1])
    ids_to_delete = [item[0] for item in indexed[:to_remove]]
    _collection.delete(ids=ids_to_delete)


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "store":
        text = sys.argv[2] if len(sys.argv) > 2 else sys.stdin.read().strip()
        agent = sys.argv[3] if len(sys.argv) > 3 else "keystone"
        doc_id = store(text, agent=agent)
        print(f"stored: {doc_id}")
    elif cmd == "search":
        query = sys.argv[2] if len(sys.argv) > 2 else sys.stdin.read().strip()
        top_k = int(sys.argv[3]) if len(sys.argv) > 3 else 10
        agent_filter = sys.argv[4] if len(sys.argv) > 4 else None
        for m in search(query, top_k=top_k, agent_filter=agent_filter):
            ts = m["metadata"].get("timestamp", "")[:19]
            agent = m["metadata"].get("agent", "?")
            print(f"[{ts}] ({agent}) d={m['distance']:.3f}: {m['text'][:200]}")
    elif cmd == "count":
        print(count())
    elif cmd == "recent":
        for m in recent(int(sys.argv[2]) if len(sys.argv) > 2 else 20):
            ts = m["metadata"].get("timestamp", "")[:19]
            agent = m["metadata"].get("agent", "?")
            print(f"[{ts}] ({agent}): {m['text'][:200]}")
    else:
        print(f"memories: {count()}")
