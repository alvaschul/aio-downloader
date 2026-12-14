import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

try:
    from aio_platform import tools_dir as _platform_tools_dir
except Exception:
    _platform_tools_dir = None

LEDGER_FILENAME = "download-ledger.sqlite3"
_LOCK = threading.Lock()


def ledger_path() -> Path:
    env = os.environ.get("AIO_LEDGER_PATH")
    if env:
        return Path(env).expanduser()
    if _platform_tools_dir is not None:
        return _platform_tools_dir() / LEDGER_FILENAME
    state = os.environ.get("AIO_DOWNLOADER_DIR")
    base = Path(state).expanduser() if state else Path(__file__).resolve().parent
    return base / LEDGER_FILENAME


def _connect() -> sqlite3.Connection:
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS downloads (
            id INTEGER PRIMARY KEY,
            source_key TEXT,
            extractor TEXT,
            name TEXT NOT NULL,
            size INTEGER,
            drive_id TEXT,
            drive_link TEXT,
            job_id TEXT,
            downloaded_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_downloads_source_key "
        "ON downloads(source_key) WHERE source_key IS NOT NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_downloads_name_size "
        "ON downloads(name, size)"
    )
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record(source_key=None, extractor=None, name=None, size=None,
           drive_id=None, drive_link=None, job_id=None) -> bool:
    if not name:
        return False
    try:
        size = int(size) if size is not None else None
    except (TypeError, ValueError):
        size = None
    try:
        with _LOCK, _connect() as conn:
            if source_key:
                conn.execute(
                    """
                    INSERT INTO downloads
                        (source_key, extractor, name, size, drive_id,
                         drive_link, job_id, downloaded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_key) WHERE source_key IS NOT NULL
                    DO UPDATE SET extractor=excluded.extractor,
                        name=excluded.name, size=excluded.size,
                        drive_id=excluded.drive_id,
                        drive_link=excluded.drive_link,
                        job_id=excluded.job_id,
                        downloaded_at=excluded.downloaded_at
                    """,
                    (source_key, extractor, name, size, drive_id,
                     drive_link, job_id, _now()),
                )
            else:
                existing = conn.execute(
                    "SELECT id FROM downloads WHERE name=? AND size IS ?",
                    (name, size),
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE downloads SET extractor=?, drive_id=?, "
                        "drive_link=?, job_id=?, downloaded_at=? WHERE id=?",
                        (extractor, drive_id, drive_link, job_id, _now(),
                         existing["id"]),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO downloads
                            (source_key, extractor, name, size, drive_id,
                             drive_link, job_id, downloaded_at)
                        VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (extractor, name, size, drive_id, drive_link,
                         job_id, _now()),
                    )
        return True
    except Exception:
        return False


def lookup(source_key=None, name=None, size=None):
    try:
        with _LOCK, _connect() as conn:
            row = None
            if source_key:
                row = conn.execute(
                    "SELECT * FROM downloads WHERE source_key=?",
                    (source_key,),
                ).fetchone()
            if row is None and name and size is not None:
                row = conn.execute(
                    "SELECT * FROM downloads WHERE name=? AND size=? "
                    "ORDER BY downloaded_at DESC LIMIT 1",
                    (name, int(size)),
                ).fetchone()
            if row is None and name:
                row = conn.execute(
                    "SELECT * FROM downloads WHERE name=? AND size IS NULL "
                    "ORDER BY downloaded_at DESC LIMIT 1",
                    (name,),
                ).fetchone()
            return dict(row) if row else None
    except Exception:
        return None


def lookup_many(items):
    items = list(items)
    results = [None] * len(items)
    if not items:
        return results
    try:
        with _LOCK, _connect() as conn:
            keys = [it.get("source_key") for it in items if it.get("source_key")]
            by_key = {}
            if keys:
                marks = ",".join("?" * len(keys))
                for row in conn.execute(
                        f"SELECT * FROM downloads WHERE source_key IN ({marks})",
                        keys):
                    by_key[row["source_key"]] = dict(row)
            by_name_size = {}
            pairs = [(it.get("name"), it.get("size")) for it in items
                     if it.get("name") and it.get("size") is not None]
            if pairs:
                names = sorted({p[0] for p in pairs})
                marks = ",".join("?" * len(names))
                for row in conn.execute(
                        f"SELECT * FROM downloads WHERE name IN ({marks})",
                        names):
                    if row["size"] is not None:
                        by_name_size[(row["name"], row["size"])] = dict(row)
                    else:
                        by_name_size.setdefault((row["name"], None), dict(row))
            for i, it in enumerate(items):
                row = None
                if it.get("source_key"):
                    row = by_key.get(it["source_key"])
                if row is None and it.get("name") and it.get("size") is not None:
                    row = by_name_size.get((it["name"], int(it["size"])))
                if row is None and it.get("name"):
                    row = by_name_size.get((it["name"], None))
                results[i] = row
    except Exception:
        return [None] * len(items)
    return results


def forget(source_key=None, name=None, size=None) -> int:
    try:
        with _LOCK, _connect() as conn:
            if source_key:
                cur = conn.execute(
                    "DELETE FROM downloads WHERE source_key=?", (source_key,))
            elif name:
                cur = conn.execute(
                    "DELETE FROM downloads WHERE name=? AND size IS ?",
                    (name, int(size) if size is not None else None))
            else:
                return 0
            return cur.rowcount
    except Exception:
        return 0


def count() -> int:
    try:
        with _LOCK, _connect() as conn:
            return conn.execute("SELECT COUNT(*) AS n FROM downloads").fetchone()["n"]
    except Exception:
        return 0


def backfill_from_jobs(jobs) -> int:
    recorded = 0
    for job in (jobs or {}).values():
        if not isinstance(job, dict) or job.get("status") != "done":
            continue
        gdrive = job.get("gdrive") or {}
        items = gdrive.get("items") if isinstance(gdrive, dict) else None
        if not items and isinstance(gdrive, dict) and gdrive.get("name"):
            items = [gdrive]
        for item in items or []:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            if record(extractor=job.get("extractor"), name=item["name"],
                      size=item.get("size"), drive_id=item.get("id"),
                      drive_link=item.get("link"), job_id=job.get("id")):
                recorded += 1
    return recorded
