"""Knowledge sources: Dana's HR summary file and Alon's local RAG index."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from pathlib import Path

from .config import settings

log = logging.getLogger("war-room.knowledge")

SUPPORTED_EXT = {".md", ".markdown", ".txt", ".vtt", ".srt"}
CHUNK_SCHEMA_VERSION = "v2"


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1255", "latin-1"):
        try:
            text = raw.decode(enc)
            if enc == "utf-16" and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
                continue
            return text
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


# --------------------------------------------------------------------------- HR (Dana)
class HRKnowledge:
    def __init__(self, primary_path: Path):
        self.primary_path = primary_path
        self.path: Path = primary_path
        self._mtime: float | None = None
        self._resolved: Path | None = None
        self.text: str = ""

    def _find_best_file(self) -> Path | None:
        candidates: list[Path] = [self.primary_path]
        hr_dir = self.primary_path.parent / "HR-Dana"
        if hr_dir.is_dir():
            for p in sorted(hr_dir.rglob("*")):
                if p.is_file() and p.suffix.lower() in {".md", ".markdown", ".txt"} and not p.name.startswith((".", "_")):
                    candidates.append(p)
        existing = [p for p in candidates if p.exists() and p.stat().st_size > 0]
        if not existing:
            return self.primary_path if self.primary_path.exists() else None
        # Pick the most recently modified non-empty file so edits in either location take effect
        return max(existing, key=lambda p: p.stat().st_mtime)

    def refresh(self) -> None:
        """Load at startup; cheaply re-load if the file changed on disk."""
        chosen = self._find_best_file()
        if chosen is None or not chosen.exists():
            self.path = self.primary_path
            self.text, self._mtime, self._resolved = "", None, None
            return
        mtime = chosen.stat().st_mtime
        if chosen != self._resolved or mtime != self._mtime:
            self.path = chosen
            self._resolved = chosen
            self.text = read_text(chosen).strip()
            self._mtime = mtime
            log.info("HR summary loaded from %s: %s chars", chosen.relative_to(settings.root), len(self.text))

    @property
    def available(self) -> bool:
        return bool(self.text)

    def status(self) -> dict:
        self.refresh()
        return {
            "available": self.available,
            "file": self.path.name,
            "chars": len(self.text),
            "exists": self._resolved is not None and self._resolved.exists(),
        }


# --------------------------------------------------------------------------- PM RAG (Alon)
def _clean_transcript(text: str, ext: str) -> str:
    if ext in (".vtt", ".srt"):
        lines = []
        for line in text.splitlines():
            s = line.strip()
            if not s or s == "WEBVTT" or s.isdigit() or "-->" in s or s.startswith(("NOTE", "Kind:", "Language:")):
                continue
            lines.append(re.sub(r"<[^>]+>", "", s))
        out: list[str] = []
        for l in lines:
            if not out or out[-1] != l:
                out.append(l)
        return " ".join(out)
    return text


def chunk_text(text: str, size: int, overlap: int) -> list[str]:
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]

    pieces: list[str] = []
    for p in paras:
        if len(p) <= size:
            pieces.append(p)
            continue
        sentences = re.split(r"(?<=[.!?。])\s+", p)
        buf = ""
        for s in sentences:
            while len(s) > size:
                pieces.append(s[:size])
                s = s[size - overlap:]
            if len(buf) + len(s) + 1 > size and buf:
                pieces.append(buf)
                buf = buf[-overlap:] + " " + s if overlap else s
            else:
                buf = f"{buf} {s}".strip()
        if buf:
            pieces.append(buf)

    chunks: list[str] = []
    buf = ""
    for piece in pieces:
        if len(buf) + len(piece) + 2 > size and buf:
            chunks.append(buf.strip())
            tail = buf[-overlap:] if overlap and len(piece) + overlap + 2 <= size else ""
            buf = (tail + "\n\n" + piece) if tail else piece
        else:
            buf = f"{buf}\n\n{piece}" if buf else piece
    if buf.strip():
        chunks.append(buf.strip())
    return chunks


HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$", re.MULTILINE)


def chunk_document(text: str, ext: str, size: int, overlap: int) -> list[dict[str, str]]:
    """Return [{'text': ..., 'heading': ...}, ...], respecting Markdown sections/lectures."""
    if ext not in (".md", ".markdown") or not HEADING_RE.search(text):
        return [{"text": c, "heading": ""} for c in chunk_text(text, size, overlap)]

    text = re.sub(r"\r\n?", "\n", text)
    matches = list(HEADING_RE.finditer(text))
    if not matches:
        return [{"text": c, "heading": ""} for c in chunk_text(text, size, overlap)]

    out: list[dict[str, str]] = []
    h1 = ""
    h2 = ""

    # Any preamble before first heading
    pre = text[: matches[0].start()].strip()
    if pre:
        for c in chunk_text(pre, size, overlap):
            out.append({"text": c, "heading": ""})

    for idx, m in enumerate(matches):
        level = len(m.group(1))
        title = m.group(2).strip()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[m.end() : end].strip()

        if level == 1:
            h1, h2 = title, ""
        elif level == 2:
            h2 = title

        if not body or body == "---":
            continue

        label = h2 or h1 or title
        context_prefix = f"{h1} > {title}" if (level >= 2 and h1 and h1 not in title) else title
        budget = max(400, size - len(context_prefix) - 6)
        sub_chunks = chunk_text(body, budget, min(overlap, budget // 4))
        for sc in sub_chunks:
            out.append({"text": f"## {context_prefix}\n{sc}", "heading": label})

    return out or [{"text": c, "heading": ""} for c in chunk_text(text, size, overlap)]


class PMIndex:
    def __init__(self, folder: Path):
        self.folder = folder
        self.lock = threading.RLock()
        self.state = "idle"  # idle | indexing | ready | error
        self.error: str | None = None
        self.files: list[str] = []
        self.chunks: int = 0
        self.embedder_label = ""
        self._collection = None
        self._embed_fn = None
        self._provider: str | None = None

    @property
    def provider(self) -> str:
        return self._provider or self._resolve_provider()

    def _resolve_provider(self) -> str:
        p = settings.embedding_provider
        if p == "gemini" and not settings.gemini_key:
            log.info("No GEMINI_API_KEY - using local embeddings (Chroma default model).")
            return "local"
        return p if p in ("gemini", "local") else "local"

    def _embed(self, texts: list[str], task: str) -> list[list[float]]:
        if self._provider == "gemini":
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=settings.gemini_key)
            out: list[list[float]] = []
            for i in range(0, len(texts), 50):
                batch = texts[i : i + 50]
                resp = client.models.embed_content(
                    model=settings.embedding_model,
                    contents=batch,
                    config=types.EmbedContentConfig(task_type=task),
                )
                out.extend([list(e.values) for e in resp.embeddings])
            return out
        if self._embed_fn is None:
            from chromadb.utils import embedding_functions

            self._embed_fn = embedding_functions.DefaultEmbeddingFunction()
        out_local: list[list[float]] = []
        for i in range(0, len(texts), 64):
            batch = texts[i : i + 64]
            out_local.extend([list(map(float, v)) for v in self._embed_fn(batch)])
        return out_local

    def _get_collection(self):
        import chromadb
        from chromadb.config import Settings as ChromaSettings

        self._provider = self._resolve_provider()
        model = settings.embedding_model if self._provider == "gemini" else "minilm"
        name = re.sub(r"[^a-zA-Z0-9_-]", "_", f"pm_{self._provider}_{model}")[:60]
        self.embedder_label = f"{self._provider}:{model}"
        client = chromadb.PersistentClient(
            path=str(settings.data_dir / "chroma"),
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        return client.get_or_create_collection(name=name, metadata={"hnsw:space": "cosine"}), name

    def _scan(self) -> dict[str, Path]:
        found: dict[str, Path] = {}
        for p in sorted(self.folder.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in SUPPORTED_EXT:
                continue
            if any(part.startswith((".", "_")) for part in p.relative_to(self.folder).parts):
                continue
            found[p.relative_to(self.folder).as_posix()] = p
        return found

    def sync(self) -> None:
        """Incrementally (re)index the folder: embed new/changed files, drop removed ones."""
        with self.lock:
            self.state, self.error = "indexing", None
            try:
                coll, name = self._get_collection()
                self._collection = coll
                manifest_path = settings.data_dir / f"manifest_{name}.json"
                manifest: dict[str, str] = {}
                if manifest_path.exists() and coll.count() > 0:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

                files = self._scan()
                for rel in list(manifest):
                    if rel not in files:
                        coll.delete(where={"source": rel})
                        manifest.pop(rel)
                        log.info("Removed from index: %s", rel)

                for rel, path in files.items():
                    raw = path.read_bytes()
                    digest = f"{CHUNK_SCHEMA_VERSION}:{settings.chunk_size}:{hashlib.sha1(raw).hexdigest()}"
                    if manifest.get(rel) == digest:
                        continue
                    ext = path.suffix.lower()
                    text = _clean_transcript(read_text(path), ext)
                    items = chunk_document(text, ext, settings.chunk_size, settings.chunk_overlap)
                    coll.delete(where={"source": rel})
                    if items:
                        docs = [it["text"] for it in items]
                        vectors = self._embed(docs, "RETRIEVAL_DOCUMENT")
                        coll.add(
                            ids=[f"{rel}::{i}" for i in range(len(items))],
                            documents=docs,
                            embeddings=vectors,
                            metadatas=[
                                {"source": rel, "chunk": i, "heading": it["heading"][:160]}
                                for i, it in enumerate(items)
                            ],
                        )
                    manifest[rel] = digest
                    log.info("Indexed %s (%s chunks)", rel, len(items))
                    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
                self.files = sorted(files)
                self.chunks = coll.count()
                self.state = "ready"
            except Exception as exc:
                log.exception("Indexing failed")
                self.state, self.error = "error", str(exc)[:300]

    @property
    def available(self) -> bool:
        return self.state == "ready" and self.chunks > 0

    def retrieve(self, query: str | list[str], k: int) -> list[dict]:
        queries = [query] if isinstance(query, str) else [q for q in query if q and q.strip()]
        if not queries:
            return []
        with self.lock:
            if not self.available or self._collection is None:
                return []
            vecs = self._embed(queries, "RETRIEVAL_QUERY")
            res = self._collection.query(query_embeddings=vecs, n_results=min(k, self.chunks))

        best: dict[tuple[str, int], dict] = {}
        for docs, metas, dists in zip(res["documents"], res["metadatas"], res["distances"]):
            for doc, meta, dist in zip(docs, metas, dists):
                key = (meta["source"], int(meta.get("chunk", 0)))
                if key not in best or dist < best[key]["distance"]:
                    best[key] = {
                        "source": meta["source"],
                        "chunk": int(meta.get("chunk", 0)),
                        "heading": meta.get("heading", ""),
                        "text": doc,
                        "distance": dist,
                    }
        return sorted(best.values(), key=lambda h: h["distance"])[:k]

    def status(self) -> dict:
        return {
            "available": self.available,
            "state": self.state,
            "error": self.error,
            "files": self.files,
            "file_count": len(self.files),
            "chunks": self.chunks,
            "embedder": self.embedder_label,
        }


hr = HRKnowledge(settings.hr_file)
pm = PMIndex(settings.pm_dir)
