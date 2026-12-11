"""Catalog filename index for cinestreamxzsh shares.

A catalog share (1,276 folders) cannot be searched folder-by-folder
from the picker. This module builds a local SQLite index of file
metadata (name, size, folder, thumbnail, duration) by listing every
folder once, gently: sequential requests with a delay between them
(a few per second at most), progress persisted after every folder,
resumable after errors or restarts, refreshable on demand.

The index lives in the state dir (share-index.sqlite3) — metadata
only, never file contents, never credentials.
"""
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

try:
    from aio_platform import tools_dir as _platform_tools_dir
except Exception:  # pragma: no cover
    _platform_tools_dir = None

INDEX_FILENAME = "share-index.sqlite3"
# Gentleness budget: at most ~3 listing requests/second against the
# share API. Folder listings take ~1s+ each, so a few concurrent
# workers with a small delay stays inside that budget while keeping
# a 1,276-folder catalog build to minutes, not half an hour.
DEFAULT_DELAY = 0.35
DEFAULT_WORKERS = 3
_LOCK = threading.Lock()


def index_path() -> Path:
    env = os.environ.get("AIO_SHARE_INDEX_PATH")
    if env:
        return Path(env).expanduser()
    if _platform_tools_dir is not None:
        return _platform_tools_dir() / INDEX_FILENAME
    state = os.environ.get("AIO_DOWNLOADER_DIR")
    base = Path(state).expanduser() if state else Path(__file__).resolve().parent
    return base / INDEX_FILENAME


def _connect() -> sqlite3.Connection:
    path = index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS shares (
            link_id TEXT PRIMARY KEY,
            state TEXT NOT NULL DEFAULT 'none',
            root_listed INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS folders (
            link_id TEXT NOT NULL,
            dir_id TEXT NOT NULL,
            name TEXT,
            done INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (link_id, dir_id)
        );
        CREATE TABLE IF NOT EXISTS files (
            link_id TEXT NOT NULL,
            file_id TEXT NOT NULL,
            dir_id TEXT,
            folder_name TEXT,
            name TEXT,
            size INTEGER,
            thumbnail TEXT,
            duration INTEGER,
            PRIMARY KEY (link_id, file_id)
        );
        CREATE INDEX IF NOT EXISTS idx_files_name ON files(link_id, name);
        """
    )
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _set_state(conn, link_id, state, error=None):
    conn.execute(
        "INSERT INTO shares (link_id, state, error, updated_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(link_id) DO UPDATE SET state=excluded.state, "
        "error=excluded.error, updated_at=excluded.updated_at",
        (link_id, state, error, _now()))


def status(link_id) -> dict:
    """Index state for one share: none|building|ready|error + counts."""
    try:
        with _LOCK, _connect() as conn:
            row = conn.execute(
                "SELECT * FROM shares WHERE link_id=?", (link_id,)).fetchone()
            if row is None:
                return {"link_id": link_id, "state": "none",
                        "folders_total": 0, "folders_done": 0,
                        "files": 0, "error": None}
            folders = conn.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(done),0) AS done "
                "FROM folders WHERE link_id=?", (link_id,)).fetchone()
            files = conn.execute(
                "SELECT COUNT(*) AS n FROM files WHERE link_id=?",
                (link_id,)).fetchone()
            return {
                "link_id": link_id,
                "state": row["state"],
                "folders_total": folders["total"],
                "folders_done": folders["done"],
                "files": files["n"],
                "error": row["error"],
                "updated_at": row["updated_at"],
            }
    except Exception as exc:
        return {"link_id": link_id, "state": "error", "folders_total": 0,
                "folders_done": 0, "files": 0, "error": str(exc)}


def _store_listing(conn, link_id, dir_id, folder_name, entries):
    for entry in entries:
        if entry.get("type") == "dir":
            conn.execute(
                "INSERT OR IGNORE INTO folders (link_id, dir_id, name) "
                "VALUES (?, ?, ?)",
                (link_id, entry["id"], entry.get("name") or ""))
        elif entry.get("type") == "file":
            conn.execute(
                "INSERT OR REPLACE INTO files "
                "(link_id, file_id, dir_id, folder_name, name, size, "
                " thumbnail, duration) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (link_id, entry["id"], dir_id, folder_name,
                 entry.get("name") or "", entry.get("size"),
                 entry.get("thumbnail"), entry.get("duration")))


def build(link_id, list_fn, delay=DEFAULT_DELAY, refresh=False,
          sleep=time.sleep, workers=DEFAULT_WORKERS) -> dict:
    """Build/resume the index for *link_id* (blocking; run in a thread).

    ``list_fn(dir_id)`` returns picker-shaped entries for one
    directory ("" = share root). Progress is committed after every
    folder, so an error or restart resumes where it stopped. On
    error the state becomes 'error' with the message — never a
    silent partial index pretending to be complete.
    """
    with _LOCK:
        conn = _connect()
        try:
            if refresh:
                conn.execute("DELETE FROM files WHERE link_id=?", (link_id,))
                conn.execute("DELETE FROM folders WHERE link_id=?", (link_id,))
                conn.execute(
                    "INSERT INTO shares (link_id, state, root_listed, "
                    "error, updated_at) VALUES (?, 'building', 0, NULL, ?) "
                    "ON CONFLICT(link_id) DO UPDATE SET state='building', "
                    "root_listed=0, error=NULL, updated_at=excluded.updated_at",
                    (link_id, _now()))
            else:
                _set_state(conn, link_id, "building")
            conn.commit()
            row = conn.execute(
                "SELECT root_listed FROM shares WHERE link_id=?",
                (link_id,)).fetchone()
            root_listed = bool(row and row["root_listed"])
        finally:
            conn.close()

    try:
        if not root_listed:
            entries = list_fn("")
            with _LOCK, _connect() as conn:
                _store_listing(conn, link_id, "", "", entries)
                conn.execute(
                    "UPDATE shares SET root_listed=1, updated_at=? "
                    "WHERE link_id=?", (_now(), link_id))
            if delay:
                sleep(delay)
        # Reset any in-progress claims from a crashed/interrupted build.
        with _LOCK, _connect() as conn:
            conn.execute(
                "UPDATE folders SET done=0 WHERE link_id=? AND done=2",
                (link_id,))
        stop = threading.Event()
        first_error = []

        def _claim():
            with _LOCK, _connect() as conn:
                nxt = conn.execute(
                    "SELECT dir_id, name FROM folders "
                    "WHERE link_id=? AND done=0 ORDER BY name LIMIT 1",
                    (link_id,)).fetchone()
                if nxt is None:
                    return None
                conn.execute(
                    "UPDATE folders SET done=2 "
                    "WHERE link_id=? AND dir_id=?",
                    (link_id, nxt["dir_id"]))
                return nxt["dir_id"], nxt["name"] or ""

        def _work():
            while not stop.is_set():
                claimed = _claim()
                if claimed is None:
                    return
                dir_id, folder_name = claimed
                try:
                    entries = list_fn(dir_id)
                except Exception as exc:
                    with _LOCK, _connect() as conn:
                        conn.execute(
                            "UPDATE folders SET done=0 "
                            "WHERE link_id=? AND dir_id=?",
                            (link_id, dir_id))
                    if not first_error:
                        first_error.append(exc)
                    stop.set()
                    return
                with _LOCK, _connect() as conn:
                    _store_listing(conn, link_id, dir_id,
                                   folder_name, entries)
                    conn.execute(
                        "UPDATE folders SET done=1 "
                        "WHERE link_id=? AND dir_id=?",
                        (link_id, dir_id))
                    conn.execute(
                        "UPDATE shares SET updated_at=? WHERE link_id=?",
                        (_now(), link_id))
                if delay:
                    sleep(delay)

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = [pool.submit(_work) for _ in range(max(1, workers))]
            for future in futures:
                future.result()
        if first_error:
            raise first_error[0]
    except Exception as exc:
        with _LOCK, _connect() as conn:
            _set_state(conn, link_id, "error", error=str(exc)[:300])
        return status(link_id)

    with _LOCK, _connect() as conn:
        _set_state(conn, link_id, "ready")
    return status(link_id)


def search(link_id, query, limit=300) -> dict:
    """Filename search across the whole indexed share."""
    q = (query or "").strip()
    if not q:
        return {"entries": [], "total": 0}
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    try:
        with _LOCK, _connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM files WHERE link_id=? "
                "AND name LIKE ? ESCAPE '\\'",
                (link_id, f"%{escaped}%")).fetchone()["n"]
            rows = conn.execute(
                "SELECT * FROM files WHERE link_id=? "
                "AND name LIKE ? ESCAPE '\\' "
                "ORDER BY folder_name, name LIMIT ?",
                (link_id, f"%{escaped}%", int(limit))).fetchall()
    except Exception:
        return {"entries": [], "total": 0}
    entries = [{
        "id": row["file_id"],
        "type": "file",
        "name": row["name"],
        "size": row["size"],
        "thumbnail": row["thumbnail"],
        "duration": row["duration"],
        "parent_dir_id": row["dir_id"] or "",
        "folder": row["folder_name"] or "",
        "file_count": None,
    } for row in rows]
    return {"entries": entries, "total": total}
