"""Stockage SQLite : documents, versions, analyses, suggestions, journal, chat."""
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from .config import DB_PATH

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY, title TEXT, filename TEXT, source TEXT,
  created_at TEXT, updated_at TEXT, current_version INTEGER DEFAULT 0, warnings TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS versions (
  id TEXT PRIMARY KEY, document_id TEXT, number INTEGER, blocks TEXT, label TEXT,
  created_at TEXT, author TEXT, suggestion_ids TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, document_id TEXT, version_number INTEGER, content_hash TEXT, mode TEXT,
  status TEXT, agents TEXT, result TEXT DEFAULT '{}', started_at TEXT, finished_at TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS suggestions (
  id TEXT PRIMARY KEY, document_id TEXT, run_id TEXT, agent TEXT, category TEXT, severity TEXT,
  block_id TEXT, op TEXT, original TEXT, proposed TEXT, explanation TEXT, evidence TEXT, sources TEXT,
  confidence REAL, critic TEXT, status TEXT DEFAULT 'en_attente', motif TEXT, decided_by TEXT, decided_at TEXT,
  applied_version INTEGER, position INTEGER DEFAULT 0, control TEXT
);
CREATE TABLE IF NOT EXISTS journal (
  id TEXT PRIMARY KEY, document_id TEXT, at TEXT, actor TEXT, action TEXT, details TEXT
);
CREATE TABLE IF NOT EXISTS chat (
  id TEXT PRIMARY KEY, document_id TEXT, role TEXT, content TEXT, sources TEXT, suggestion_id TEXT, at TEXT
);
"""

JSON_FIELDS = {"blocks", "suggestion_ids", "agents", "result", "op", "evidence", "sources", "critic", "warnings", "details", "control"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


_conn = conn()
with _lock:
    _conn.executescript(SCHEMA)
    _conn.commit()


def _decode(row):
    if row is None:
        return None
    d = dict(row)
    for k in JSON_FIELDS & d.keys():
        if isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except json.JSONDecodeError:
                pass
    return d


def _encode(v):
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v


def insert(table: str, data: dict) -> dict:
    cols = list(data)
    with _lock:
        _conn.execute(
            f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
            [_encode(data[c]) for c in cols],
        )
        _conn.commit()
    return data


def update(table: str, id_: str, data: dict) -> None:
    cols = list(data)
    with _lock:
        _conn.execute(
            f"UPDATE {table} SET {','.join(c + '=?' for c in cols)} WHERE id=?",
            [_encode(data[c]) for c in cols] + [id_],
        )
        _conn.commit()


def one(sql: str, *args):
    with _lock:
        return _decode(_conn.execute(sql, args).fetchone())


def all_(sql: str, *args):
    with _lock:
        return [_decode(r) for r in _conn.execute(sql, args).fetchall()]


def execute(sql: str, *args) -> None:
    with _lock:
        _conn.execute(sql, args)
        _conn.commit()


def log(document_id: str, action: str, details: dict, actor: str = "système") -> None:
    insert("journal", {"id": new_id("j"), "document_id": document_id, "at": now(),
                       "actor": actor, "action": action, "details": details})
