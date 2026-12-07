"""SQLite persistence for chat history and uploaded room files."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from .config import AGENT_KEYS, settings

DB_PATH = settings.data_dir / "chat.db"
_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _lock, _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                speaker     TEXT NOT NULL,            -- user | dana | alon | noa | lior
                kind        TEXT NOT NULL DEFAULT 'message', -- message | reaction | notice | error
                content     TEXT NOT NULL,
                targets     TEXT,                     -- json list (user messages)
                sources     TEXT,                     -- json list (agent sources)
                attachments TEXT,                     -- json list of attachment dicts (user messages)
                reply_to    INTEGER,                  -- for reactions: id of reacted message
                created_at  TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS files (
                id             TEXT PRIMARY KEY,
                name           TEXT NOT NULL,
                stored_name    TEXT NOT NULL,
                ext            TEXT NOT NULL,
                mime           TEXT NOT NULL,
                kind           TEXT NOT NULL,         -- document | image
                size           INTEGER NOT NULL,
                status         TEXT NOT NULL,         -- ready | partial | error
                is_chunked     INTEGER NOT NULL DEFAULT 0,
                chunk_count    INTEGER NOT NULL DEFAULT 0,
                char_count     INTEGER NOT NULL DEFAULT 0,
                ocr_used       INTEGER NOT NULL DEFAULT 0,
                note           TEXT,
                extracted_text TEXT,
                extra_images   TEXT,                  -- json list of helper vision page filenames
                allowed_agents TEXT,                  -- json list of agent keys allowed to read
                created_at     TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meta (
                key   TEXT PRIMARY KEY,
                value TEXT
            );
            """
        )
        # Non-destructive migration for existing databases
        msg_cols = {r["name"] for r in c.execute("PRAGMA table_info(messages)").fetchall()}
        if "attachments" not in msg_cols:
            c.execute("ALTER TABLE messages ADD COLUMN attachments TEXT")


def _msg_row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["targets"] = json.loads(d["targets"]) if d.get("targets") else None
    d["sources"] = json.loads(d["sources"]) if d.get("sources") else None
    d["attachments"] = json.loads(d["attachments"]) if d.get("attachments") else None
    return d


def _file_row(r: sqlite3.Row, include_text: bool = False) -> dict[str, Any]:
    d = dict(r)
    d["is_chunked"] = bool(d.get("is_chunked"))
    d["ocr_used"] = bool(d.get("ocr_used"))
    d["extra_images"] = json.loads(d["extra_images"]) if d.get("extra_images") else []
    d["allowed_agents"] = json.loads(d["allowed_agents"]) if d.get("allowed_agents") else []
    if not include_text:
        d.pop("extracted_text", None)
    return d


def attachment_summary(f: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f["id"],
        "name": f["name"],
        "ext": f["ext"],
        "mime": f["mime"],
        "kind": f["kind"],
        "size": f["size"],
        "status": f["status"],
        "is_chunked": bool(f.get("is_chunked")),
        "chunk_count": int(f.get("chunk_count") or 0),
        "char_count": int(f.get("char_count") or 0),
        "ocr_used": bool(f.get("ocr_used")),
        "note": f.get("note") or "",
    }


def add_message(
    speaker: str,
    content: str,
    kind: str = "message",
    targets: list[str] | None = None,
    sources: list[str] | None = None,
    attachments: list[dict[str, Any]] | None = None,
    reply_to: int | None = None,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO messages (speaker, kind, content, targets, sources, attachments, reply_to, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                speaker,
                kind,
                content,
                json.dumps(targets, ensure_ascii=False) if targets else None,
                json.dumps(sources, ensure_ascii=False) if sources else None,
                json.dumps(attachments, ensure_ascii=False) if attachments else None,
                reply_to,
                now,
            ),
        )
        row = c.execute("SELECT * FROM messages WHERE id=?", (cur.lastrowid,)).fetchone()
    return _msg_row(row)


def list_messages(limit: int | None = None) -> list[dict[str, Any]]:
    with _lock, _conn() as c:
        if limit:
            rows = c.execute(
                "SELECT * FROM (SELECT * FROM messages ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                (limit,),
            ).fetchall()
        else:
            rows = c.execute("SELECT * FROM messages ORDER BY id ASC").fetchall()
    return [_msg_row(r) for r in rows]


def clear_messages() -> None:
    with _lock, _conn() as c:
        c.execute("DELETE FROM messages")
        c.execute("DELETE FROM meta WHERE key LIKE 'notice_%'")
        # Reset message-based agent grants until files are re-attached
        c.execute("UPDATE files SET allowed_agents='[]'")


# --------------------------------------------------------------------------- files CRUD
def add_file(rec: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    with _lock, _conn() as c:
        c.execute(
            """
            INSERT INTO files (
                id, name, stored_name, ext, mime, kind, size, status,
                is_chunked, chunk_count, char_count, ocr_used, note,
                extracted_text, extra_images, allowed_agents, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                rec["id"],
                rec["name"],
                rec["stored_name"],
                rec["ext"],
                rec["mime"],
                rec["kind"],
                int(rec["size"]),
                rec["status"],
                1 if rec.get("is_chunked") else 0,
                int(rec.get("chunk_count") or 0),
                int(rec.get("char_count") or 0),
                1 if rec.get("ocr_used") else 0,
                rec.get("note") or "",
                rec.get("extracted_text") or "",
                json.dumps(rec.get("extra_images") or [], ensure_ascii=False),
                json.dumps(rec.get("allowed_agents") or [], ensure_ascii=False),
                now,
            ),
        )
        row = c.execute("SELECT * FROM files WHERE id=?", (rec["id"],)).fetchone()
    return _file_row(row, include_text=False)


def get_file(file_id: str, include_text: bool = True) -> dict[str, Any] | None:
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    return _file_row(row, include_text=include_text) if row else None


def list_files(include_text: bool = False) -> list[dict[str, Any]]:
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM files ORDER BY created_at DESC, rowid DESC").fetchall()
    return [_file_row(r, include_text=include_text) for r in rows]


def grant_file_agents(file_id: str, targets: list[str]) -> dict[str, Any] | None:
    with _lock, _conn() as c:
        row = c.execute("SELECT allowed_agents FROM files WHERE id=?", (file_id,)).fetchone()
        if not row:
            return None
        cur_agents = json.loads(row["allowed_agents"]) if row["allowed_agents"] else []
        merged = list(dict.fromkeys([*cur_agents, *targets]))
        c.execute("UPDATE files SET allowed_agents=? WHERE id=?", (json.dumps(merged, ensure_ascii=False), file_id))
        updated = c.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    return _file_row(updated, include_text=False)


def _recompute_allowed_agents(c: sqlite3.Connection, file_id: str) -> None:
    rows = c.execute("SELECT targets, attachments FROM messages WHERE attachments IS NOT NULL").fetchall()
    allowed: list[str] = []
    for r in rows:
        atts = json.loads(r["attachments"]) if r["attachments"] else []
        if any(a.get("id") == file_id for a in atts):
            t = json.loads(r["targets"]) if r["targets"] else list(AGENT_KEYS)
            for ag in t:
                if ag not in allowed:
                    allowed.append(ag)
    c.execute("UPDATE files SET allowed_agents=? WHERE id=?", (json.dumps(allowed, ensure_ascii=False), file_id))


def remove_message_attachment(msg_id: int, file_id: str) -> dict[str, Any] | None:
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
        if not row:
            return None
        atts = json.loads(row["attachments"]) if row["attachments"] else []
        new_atts = [a for a in atts if a.get("id") != file_id]
        c.execute(
            "UPDATE messages SET attachments=? WHERE id=?",
            (json.dumps(new_atts, ensure_ascii=False) if new_atts else None, msg_id),
        )
        _recompute_allowed_agents(c, file_id)
        updated = c.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
    return _msg_row(updated)


def delete_file_record(file_id: str) -> dict[str, Any] | None:
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not row:
            return None
        info = _file_row(row, include_text=False)
        c.execute("DELETE FROM files WHERE id=?", (file_id,))
        # Also remove from any message attachment chips
        msg_rows = c.execute("SELECT id, attachments FROM messages WHERE attachments IS NOT NULL").fetchall()
        for mr in msg_rows:
            atts = json.loads(mr["attachments"]) if mr["attachments"] else []
            new_atts = [a for a in atts if a.get("id") != file_id]
            if len(new_atts) != len(atts):
                c.execute(
                    "UPDATE messages SET attachments=? WHERE id=?",
                    (json.dumps(new_atts, ensure_ascii=False) if new_atts else None, mr["id"]),
                )
    return info


def get_meta(key: str) -> str | None:
    with _lock, _conn() as c:
        r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else None


def set_meta(key: str, value: str | None) -> None:
    with _lock, _conn() as c:
        if value is None:
            c.execute("DELETE FROM meta WHERE key=?", (key,))
        else:
            c.execute(
                "INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
