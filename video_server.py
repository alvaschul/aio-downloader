#!/usr/bin/env python3
"""
AIO Downloader - server and CLI
Features:
- Extensible extractor plugin system for site-specific handling
- yt-dlp downloads (via Python API or subprocess) with resume/retries
- Format presets: best, 1080p, 720p, 480p, audio (MP3), plus per-site
  quality rules (settings.json "site_rules") when no format is chosen
- Parallel download queue: a worker pool (settings "max_parallel",
  default 2, 1..4) with strictly per-job cancellation
- Playlist support with an item cap, per-item failure isolation and a
  download archive so re-runs skip completed items
- aria2 integration via aria2p RPC (extract direct URLs via yt-dlp then add to aria2)
- cookies.txt support (per-job upload/path, or a configured default)
- simple Flask web UI with AJAX polling
Runs on Termux (Android) and Linux — see aio_platform.py.
"""
import os
import sys
import uuid
import json
import re
import threading
import queue
import signal
from collections import deque
import argparse
import time
import logging
from datetime import datetime
from pathlib import Path
from shutil import which

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Flask import (optional if running CLI-only)
try:
    from flask import Flask, request, redirect, url_for, jsonify, render_template, send_from_directory
    FLASK_AVAILABLE = True
except Exception:
    FLASK_AVAILABLE = False

# External libs
try:
    import yt_dlp as ytdlp_pkg
except Exception:
    ytdlp_pkg = None

try:
    import aria2p
except Exception:
    aria2p = None

# Extractor system
try:
    from extractors.registry import ExtractorRegistry
    import extractors.sites  # Auto-registers extractors
    EXTRACTORS_AVAILABLE = True
    logger.info("Extractor system loaded successfully")
except Exception as e:
    EXTRACTORS_AVAILABLE = False
    logger.warning(f"Extractor system not available: {e}")

# yt-dlp browser impersonation (curl_cffi) — shared helper; guarded so a
# missing extractor package can never take the server down with it.
try:
    from extractors import impersonation as _impersonation
except Exception:
    _impersonation = None

# Google Drive auto-upload (destination from local Drive settings)
try:
    import gdrive_upload as _gdrive_mod
    GDRIVE_AVAILABLE = True
except Exception as e:
    _gdrive_mod = None
    GDRIVE_AVAILABLE = False
    logger.warning(f"gdrive_upload not available: {e}")

# Catalog filename index for cinestreamxzsh shares
try:
    import share_index as _share_index
    SHARE_INDEX_AVAILABLE = True
except Exception as e:
    _share_index = None
    SHARE_INDEX_AVAILABLE = False
    logger.warning(f"share_index not available: {e}")

# Already-downloaded memory (skip files already in Drive)
try:
    import download_ledger as _ledger
    LEDGER_AVAILABLE = True
except Exception as e:
    _ledger = None
    LEDGER_AVAILABLE = False
    logger.warning(f"download_ledger not available: {e}")

# Local Drive settings (which account/folder uploads use on THIS machine)
try:
    import drive_settings as _drive_settings
    DRIVE_SETTINGS_AVAILABLE = True
except Exception as e:
    _drive_settings = None
    DRIVE_SETTINGS_AVAILABLE = False
    logger.warning(f"drive_settings not available: {e}")


def drive_dest_label(folder_override=None):
    """Display-safe effective Drive destination: {account, folder}.

    Names/IDs only — never token material. Empty strings when Drive is
    not configured on this machine.
    """
    label = {"account": "", "folder": ""}
    if not DRIVE_SETTINGS_AVAILABLE:
        return label
    try:
        settings = _drive_settings.load_settings()
        label["account"] = _drive_settings.active_account_name(settings)
        folder = folder_override if folder_override is not None else settings.get("drive_folder")
        label["folder"] = (folder or "").strip() or os.environ.get("GDRIVE_FOLDER_ID", "")
    except Exception:
        pass
    return label


def drive_settings_view():
    """Full settings payload for /api/settings (no token contents, ever)."""
    view = {
        "available": bool(DRIVE_SETTINGS_AVAILABLE and GDRIVE_AVAILABLE),
        "drive_account": "",
        "drive_folder": "",
        "effective_account": "",
        "accounts": [],
        "max_parallel": 2,
        "effective_max_parallel": 2,
        "site_rules": {},
        "notify_webhook": "",
    }
    if not DRIVE_SETTINGS_AVAILABLE:
        return view
    settings = _drive_settings.load_settings()
    view["drive_account"] = settings.get("drive_account", "")
    view["drive_folder"] = settings.get("drive_folder", "")
    view["effective_account"] = _drive_settings.active_account_name(settings)
    view["accounts"] = _drive_settings.list_accounts()
    view["env_folder_id"] = os.environ.get("GDRIVE_FOLDER_ID", "")
    view["max_parallel"] = settings.get("max_parallel", 2)
    view["effective_max_parallel"] = _drive_settings.effective_max_parallel(settings)
    view["site_rules"] = settings.get("site_rules", {})
    view["notify_webhook"] = settings.get("notify_webhook", "")
    return view

# Platform layer (Termux vs Linux paths) — falls back to the historical
# ~/aio-downloader default if the module is somehow unavailable.
try:
    from aio_platform import is_termux, tools_dir as _platform_tools_dir
    IS_TERMUX = is_termux()
except Exception:
    IS_TERMUX = False
    _platform_tools_dir = None

HOME = Path.home()
# Allow non-Termux/shared deployments to select writable locations without
# changing the default Termux layout.
if _platform_tools_dir is not None:
    TOOLS_DIR = _platform_tools_dir()
else:
    TOOLS_DIR = Path(os.environ.get("AIO_DOWNLOADER_DIR", str(HOME / "aio-downloader")))
OUT_DIR = Path(os.environ.get("VIDEO_OUTPUT_DIR", str(TOOLS_DIR / "downloads")))
GDRIVE_DELETE_LOCAL = os.environ.get("GDRIVE_DELETE_LOCAL", "false").lower() in ("1", "true", "yes", "on")
COOKIES_DIR = TOOLS_DIR / "cookies"
JOBS_FILE = TOOLS_DIR / "jobs.json"
STATIC_DIR = TOOLS_DIR / "static"
# yt-dlp download archive: playlist re-runs skip items already completed.
ARCHIVE_FILE = TOOLS_DIR / "download-archive.txt"

TOOLS_DIR.mkdir(parents=True, exist_ok=True)
COOKIES_DIR.mkdir(parents=True, exist_ok=True)
OUT_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

# In-memory job store + persistence lock
JOBS = {}
JOBS_LOCK = threading.RLock()


class JobQueue:
    """Ordered pending-job queue with reorder + pause-aware picking.

    Workers take the first *runnable* job (queued and not paused);
    paused-queued jobs keep their place without blocking later jobs.
    put/get/task_done/empty keep the old queue.Queue surface for
    callers/tests that drain it.
    """

    def __init__(self):
        self._ids = deque()
        self._cond = threading.Condition()

    def put(self, jobid):
        with self._cond:
            self._ids.append(jobid)
            self._cond.notify_all()

    def empty(self):
        with self._cond:
            return not self._ids

    def qsize(self):
        with self._cond:
            return len(self._ids)

    def task_done(self):
        pass

    def get(self, timeout=None):
        with self._cond:
            if timeout is not None:
                self._cond.wait_for(lambda: bool(self._ids), timeout)
            if not self._ids:
                raise queue.Empty
            return self._ids.popleft()

    def snapshot(self):
        with self._cond:
            return list(self._ids)

    def wake(self):
        with self._cond:
            self._cond.notify_all()

    def move(self, jobid, direction, is_queued):
        """Swap *jobid* with the neighbouring queued job.

        direction -1 = earlier, +1 = later. Returns True if moved.
        Non-queued ids in the deque (stale) are skipped over.
        """
        with self._cond:
            ids = list(self._ids)
            if jobid not in ids:
                return False
            i = ids.index(jobid)
            j = i + direction
            while 0 <= j < len(ids) and not is_queued(ids[j]):
                j += direction
            if not (0 <= j < len(ids)):
                return False
            ids[i], ids[j] = ids[j], ids[i]
            self._ids = deque(ids)
            self._cond.notify_all()
            return True

    def next_runnable(self, classify, timeout=1.0):
        """Pop and return the first runnable job id, or None.

        classify(jobid) -> 'run' | 'skip' (keep waiting, e.g. paused)
        | 'drop' (stale: cancelled/removed/finished).
        """
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                for jobid in list(self._ids):
                    verdict = classify(jobid)
                    if verdict == "drop":
                        self._ids.remove(jobid)
                    elif verdict == "run":
                        self._ids.remove(jobid)
                        return jobid
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)


TASK_QUEUE = JobQueue()
# Jobs paused while running: their progress callback blocks (and a
# yt-dlp subprocess is SIGSTOPped) until resumed or cancelled.
PAUSED_JOBS = set()

# Cancellation support for interactive queue management.
# CANCEL_EVENTS[jobid] = threading.Event set when the user cancels a running job
#   (the progress callback raises InterruptedError when set).
# CANCELLED[jobid] = True is a durable flag that a cancel was requested for a
#   running job; it is NOT cleared by the per-job finally block, so the final
#   status decision (cancel wins over a transient kill error) can read it.
# ACTIVE_PROCS[jobid] = subprocess.Popen so the worker can terminate it on cancel.
CANCEL_EVENTS = {}
CANCELLED = set()
ACTIVE_PROCS = {}
CANCEL_LOCK = threading.Lock()

# Parallel workers share the output dir, so the post-download upload phase
# is serialized and each output file is claimed by exactly one job —
# otherwise two jobs finishing together could both try to upload (or
# delete) the same new file. CLAIMED_FILES holds resolved paths taken by
# an upload pass that is still in flight; a pass releases its claims when
# it ends, so a later job producing the same path uploads it normally.
UPLOAD_LOCK = threading.Lock()
CLAIMED_FILES = set()

# aria2 RPC defaults
ARIA2_HOST = "http://localhost"
ARIA2_PORT = 6800

def save_jobs():
    try:
        with JOBS_LOCK:
            with open(JOBS_FILE, "w") as f:
                json.dump(JOBS, f, indent=2, default=str)
    except Exception as e:
        logger.error(f"Failed to save jobs: {e}")

# Jobs in these states have no live worker after a restart: the process
# that owned them is gone, so nothing will ever move them again. Every
# other status in the store is terminal and is left exactly as saved.
NON_TERMINAL_STATUSES = ("queued", "running", "uploading", "cancelling", "paused")
INTERRUPTED_MESSAGE = "Interrupted by server restart — retry resumes from the partial file"

def reconcile_interrupted_jobs():
    """Mark jobs left non-terminal by a previous server process as errored.

    Job records persist across restarts, but their workers do not: a job
    saved as queued/running/uploading/cancelling would sit in that state
    forever, holding a parallel slot, with no process able to finish or
    cancel it. Downloads are NOT auto-restarted — the user retries
    manually, and yt-dlp resumes from the .part file left behind.
    """
    reconciled = 0
    with JOBS_LOCK:
        for jobid, job in JOBS.items():
            previous = job.get("status")
            if previous not in NON_TERMINAL_STATUSES:
                continue
            job["status"] = "error"
            job["message"] = INTERRUPTED_MESSAGE
            job["finished_at"] = str(datetime.utcnow())
            reconciled += 1
            logger.warning(
                f"Job {jobid} was '{previous}' when the server stopped — "
                f"marked error (interrupted by server restart)"
            )
        if reconciled:
            save_jobs()
    if reconciled:
        logger.info(f"Reconciled {reconciled} interrupted job(s) from the previous run")

def load_jobs():
    if JOBS_FILE.exists():
        try:
            with open(JOBS_FILE, "r") as f:
                data = json.load(f)
            with JOBS_LOCK:
                JOBS.update(data)
            logger.info(f"Loaded {len(JOBS)} jobs from persistent storage")
            reconcile_interrupted_jobs()
        except Exception as e:
            logger.error(f"Failed to load jobs: {e}")

def normalize_selection(selection):
    """Validate a picker selection for storage on a job.

    Only cinestreamxzsh supports selections today; its extractor
    re-validates and re-reads names/sizes from the share at download
    time, so what is stored here is just ids plus display hints.
    Returns None for no/empty selection, raises ValueError if the
    shape is malformed.
    """
    if selection is None:
        return None
    if not isinstance(selection, dict):
        raise ValueError("selection must be an object with dirs/files lists")
    normalized = {"dirs": [], "files": []}
    for kind in ("dirs", "files"):
        raw = selection.get(kind) or []
        if not isinstance(raw, list) or len(raw) > 5000:
            raise ValueError(f"selection.{kind} must be a list of at most 5000 items")
        seen = set()
        for item in raw:
            if isinstance(item, str):
                item = {"id": item}
            if not isinstance(item, dict):
                raise ValueError(f"selection.{kind} items must be objects")
            item_id = str(item.get("id") or "").strip()
            if not item_id or len(item_id) > 128 or not re.fullmatch(r"[A-Za-z0-9._-]+", item_id):
                raise ValueError(f"selection.{kind} contains an invalid id")
            if item_id in seen:
                continue
            seen.add(item_id)
            entry = {"id": item_id}
            if kind == "dirs":
                entry["name"] = str(item.get("name") or "")[:200]
            else:
                parent = str(item.get("parent_dir_id") or "").strip()
                if parent and (len(parent) > 128 or not re.fullmatch(r"[A-Za-z0-9._-]+", parent)):
                    raise ValueError("selection.files contains an invalid parent_dir_id")
                entry["parent_dir_id"] = parent
                entry["folder"] = str(item.get("folder") or "")[:200]
            normalized[kind].append(entry)
    raw_entries = selection.get("entries") or []
    if raw_entries:
        if not isinstance(raw_entries, list) or len(raw_entries) > 500:
            raise ValueError("selection.entries must be a list of at most 500 items")
        entries = []
        seen_entries = set()
        for item in raw_entries:
            if isinstance(item, str):
                item = {"id": item}
            if not isinstance(item, dict):
                raise ValueError("selection.entries items must be objects")
            entry_id = str(item.get("id") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", entry_id):
                raise ValueError("selection.entries contains an invalid id")
            if entry_id in seen_entries:
                continue
            seen_entries.add(entry_id)
            entries.append({"id": entry_id,
                            "title": str(item.get("title") or "")[:200]})
        if entries:
            normalized["entries"] = entries
    if not normalized["dirs"] and not normalized["files"] \
            and not normalized.get("entries"):
        return None
    return normalized


def url_source_key(url, extractor_key=None):
    """Stable ledger identity for a plain (non-picker) download URL."""
    if extractor_key == "youtube" or "youtube.com" in (url or "") or "youtu.be" in (url or ""):
        m = re.search(r"(?:v=|youtu\.be/|/shorts/|/live/)([A-Za-z0-9_-]{6,})", url or "")
        if m and "list=" not in (url or ""):
            return f"youtube:{m.group(1)}"
    return f"url:{(url or '').strip()}"


def enqueue_download(url, fmt=None, use_aria2=False, cookies_path=None, outdir=None, cf_clearance=None, playlist_cap=None, gdrive_folder=None, selection=None, force=False):
    jobid = str(uuid.uuid4())

    # Format resolution: explicit choice > site rule for the host > default.
    resolved_fmt, fmt_source = resolve_job_format(url, fmt)

    # Detect extractor
    extractor_key = "generic"
    if EXTRACTORS_AVAILABLE:
        try:
            extractor = ExtractorRegistry.find_extractor(url)
            if extractor:
                extractor_key = extractor.info.name
                logger.info(f"Selected extractor '{extractor_key}' for URL: {url[:60]}...")
        except Exception as e:
            logger.warning(f"Failed to detect extractor: {e}")

    job = {
        "id": jobid,
        "url": url,
        "format": resolved_fmt,
        "format_requested": (fmt or "").strip() or None,
        "format_source": fmt_source,
        "format_label": f"{resolved_fmt} ({fmt_source})",
        "use_aria2": bool(use_aria2),
        "cookies": str(cookies_path) if cookies_path else None,
        "cf_clearance": cf_clearance or None,
        "playlist_cap": int(playlist_cap) if playlist_cap else None,
        "selection": normalize_selection(selection),
        "force_redownload": bool(force),
        "gdrive_folder": (str(gdrive_folder).strip() or None) if gdrive_folder else None,
        "gdrive_dest": drive_dest_label(gdrive_folder),
        "outdir": str(outdir or OUT_DIR),
        "extractor": extractor_key,
        "status": "queued",
        "progress": 0.0,
        "size_downloaded": None,
        "size_total": None,
        "message": "",
        "created_at": str(datetime.utcnow())
    }
    with JOBS_LOCK:
        JOBS[jobid] = job
        save_jobs()
    TASK_QUEUE.put(jobid)
    return jobid

_SIZE_UNIT_BYTES = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}
_SIZE_VALUE_RE = r"([\d.]+)\s*(B|KiB|MiB|GiB|TiB)"


def _size_value_to_bytes(num, unit):
    """'927.65' + 'MiB' -> byte count (yt-dlp sizes are 1024-based)."""
    try:
        return int(float(num) * _SIZE_UNIT_BYTES[unit])
    except (KeyError, ValueError):
        return None


def _parse_progress(line):
    """Parse a yt-dlp progress line.

    Returns (percent, speed, downloaded_bytes, total_bytes); each element
    is None when the line doesn't carry it. yt-dlp prints either
    "[download]  12.3% of  927.65MiB at  407.74KiB/s" (percent + total -
    downloaded is derived from the two) or "[download]  12.34MiB at
    500.00KiB/s" (downloaded so far, total unknown). The aria2-style
    "1.2MiB/9.3MiB(13%)" fragment form is recognised as well.
    """
    import re
    m = re.search(r"\[?\s*([\d.]+)\s*%\]?", line)
    pct = float(m.group(1)) if m else None
    speed = None
    ms = re.search(r"at\s+([\d.]+\s*\w+/s)", line)
    if ms:
        speed = ms.group(1).strip()
    downloaded = None
    total = None
    mslash = re.search(_SIZE_VALUE_RE + r"\s*/\s*" + _SIZE_VALUE_RE, line)
    if mslash:
        downloaded = _size_value_to_bytes(mslash.group(1), mslash.group(2))
        total = _size_value_to_bytes(mslash.group(3), mslash.group(4))
    else:
        mtotal = re.search(r"\bof\s+~?\s*" + _SIZE_VALUE_RE, line)
        if mtotal:
            total = _size_value_to_bytes(mtotal.group(1), mtotal.group(2))
        if total is not None and pct is not None:
            downloaded = int(total * pct / 100.0)
        elif pct is None:
            mlead = re.search(r"\[download\]\s+" + _SIZE_VALUE_RE, line)
            if mlead:
                downloaded = _size_value_to_bytes(mlead.group(1), mlead.group(2))
    return pct, speed, downloaded, total


def default_cookies_path():
    """Configured default cookies.txt, if any.

    Resolution order: $AIO_COOKIES_FILE, then cookies/cookies.txt inside
    the tools dir, then cookies.txt in the tools dir. A per-job cookies
    file always wins over this default. Returns a str path or None.
    """
    env = os.environ.get("AIO_COOKIES_FILE")
    if env and Path(env).expanduser().exists():
        return str(Path(env).expanduser())
    for cand in (COOKIES_DIR / "cookies.txt", TOOLS_DIR / "cookies.txt"):
        if cand.exists():
            return str(cand)
    return None


# Friendly format presets -> (yt-dlp format selector, extra CLI args).
# Anything not listed here is passed through as a raw yt-dlp selector,
# which keeps every previously accepted --format value working.
FORMAT_PRESETS = {
    "best": ("best", []),
    "1080p": ("bestvideo[height<=1080]+bestaudio/best[height<=1080]/best", []),
    "720p": ("bestvideo[height<=720]+bestaudio/best[height<=720]/best", []),
    "480p": ("bestvideo[height<=480]+bestaudio/best[height<=480]/best", []),
    "audio": ("bestaudio/best", ["--extract-audio", "--audio-format", "mp3"]),
}


def resolve_format(fmt):
    """Map a preset name to (selector, extra_args); pass raw selectors through."""
    key = (fmt or "best").strip().lower()
    if key in FORMAT_PRESETS:
        selector, extra = FORMAT_PRESETS[key]
        return selector, list(extra)
    return fmt or "best", []


# Bare yt-dlp atoms that are valid selectors but not friendly presets.
_RAW_FORMAT_ATOMS = {"worst", "bestvideo", "bestaudio", "worstvideo", "worstaudio"}


def _is_acceptable_rule_value(value):
    """Site-rule values must be a preset name, a known bare yt-dlp atom,
    or something that clearly looks like a raw selector (brackets, +, /,
    , or *). Anything else is almost certainly a typo'd preset name."""
    if not isinstance(value, str):
        return False
    v = value.strip()
    if not v:
        return False
    if v.lower() in FORMAT_PRESETS or v.lower() in _RAW_FORMAT_ATOMS:
        return True
    return any(c in v for c in "[]()+/,*")


def resolve_job_format(url, explicit_fmt=None):
    """Pick a job's format: explicit per-job choice wins, then the
    site rule for the URL's host, then the global default ('best').

    Returns (format_value, source) where source is 'explicit',
    'site rule: <host>', or 'default' — shown on the job so the user can
    see WHY a format was chosen.
    """
    explicit = (explicit_fmt or "").strip()
    if explicit:
        return explicit, "explicit"
    if DRIVE_SETTINGS_AVAILABLE:
        try:
            value, host = _drive_settings.match_site_rule(url)
            if value:
                return value, f"site rule: {host}"
        except Exception:
            pass
    return "best", "default"


def _ytdlp_common_args(cookies_path=None, playlist_cap=None):
    """Shared robustness args for every yt-dlp subprocess download.

    - resume (--continue) + generous retries for flaky networks
    - parallel fragment downloads
    - cookies: the per-job file, else the configured default
    - --js-runtimes node when node is installed (verified fix for
      YouTube's "confirm you're not a bot" wall, Nov 2026)
    - --impersonate chrome when curl_cffi is installed (fix for
      Cloudflare's TLS-fingerprint anti-bot 403, Dec 2026); silently
      omitted when curl_cffi is missing so jobs degrade to plain
      attempts instead of crashing
    - playlist mode (only when a cap is set): stop after N items, keep
      going past per-item failures, and record completed items in the
      download archive so re-runs skip them
    """
    args = ["--socket-timeout", "30", "--continue",
            "--retries", "10", "--fragment-retries", "10",
            "--concurrent-fragments", "4"]
    cookies = cookies_path or default_cookies_path()
    if cookies:
        args += ["--cookies", str(cookies)]
    if _impersonation is not None:
        args += _impersonation.cli_args()
    if which("node"):
        args += ["--js-runtimes", "node"]
    if playlist_cap:
        args += ["--playlist-end", str(int(playlist_cap)),
                 "--ignore-errors",
                 "--download-archive", str(ARCHIVE_FILE)]
    return args


_ITEM_RE = re.compile(r"Downloading item (\d+) of (\d+)")


def _stream_ytdlp(cmd, progress_cb=None, on_proc=None, on_item=None, label="yt-dlp"):
    """Run a yt-dlp subprocess, streaming progress/item callbacks."""
    import subprocess
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
    except Exception as e:
        return False, f"{label} failed to start: {e}"
    if on_proc:
        on_proc(proc)
    speed = None
    err_line = None
    try:
        for line in proc.stdout:
            line = line.strip()
            m = _ITEM_RE.search(line)
            if m and on_item:
                on_item(int(m.group(1)), int(m.group(2)))
            pct, sp, downloaded, total = _parse_progress(line)
            if sp:
                speed = sp
            if progress_cb and (pct is not None or downloaded is not None):
                progress_cb(pct, speed, line if "ERROR" in line else None,
                            downloaded, total)
            if "ERROR:" in line:
                err_line = line
        proc.wait(timeout=600)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
        return False, f"{label} download timed out after 10 minutes"
    except Exception as e:
        return False, f"{label} failed: {e}"
    if proc.returncode != 0:
        return False, f"{label} failed: {(err_line or 'see logs')[:200]}"
    return True, "Downloaded"


def _ytdlp_flat_playlist(url, cookies_path=None):
    """yt-dlp flat playlist extraction -> parsed JSON dict."""
    import subprocess
    cmd = ["yt-dlp", "--flat-playlist", "--dump-single-json",
           "--no-warnings", "--socket-timeout", "30"]
    cookies = cookies_path or default_cookies_path()
    if cookies:
        cmd += ["--cookies", str(cookies)]
    if _impersonation is not None:
        cmd += _impersonation.cli_args()
    if which("node"):
        cmd += ["--js-runtimes", "node"]
    cmd += [url]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(tail[-1][:200] if tail else "yt-dlp failed")
    return json.loads(proc.stdout)


def run_yt_dlp_download(url, outdir, fmt, cookies_path=None, progress_cb=None, on_proc=None, on_item=None, playlist_cap=None):
    outtpl = str(Path(outdir) / "%(title)s.%(ext)s")
    selector, extra = resolve_format(fmt)
    cmd = ["yt-dlp", "--newline", "-o", outtpl, "-f", selector]
    cmd += _ytdlp_common_args(cookies_path, playlist_cap)
    cmd += extra
    cmd += [url]
    ok, msg = _stream_ytdlp(cmd, progress_cb, on_proc, on_item, label="yt-dlp")
    return ok, msg


def run_yt_dlp_download_using_external_aria2(url, outdir, fmt, cookies_path=None, progress_cb=None, on_proc=None, on_item=None, playlist_cap=None):
    outtpl = str(Path(outdir) / "%(title)s.%(ext)s")
    selector, extra = resolve_format(fmt)
    cmd = ["yt-dlp", "--newline", "-o", outtpl, "-f", selector,
           "--external-downloader", "aria2c", "--external-downloader-args", "-x 4 -s 4 -k 1M"]
    cmd += _ytdlp_common_args(cookies_path, playlist_cap)
    cmd += extra
    cmd += [url]
    ok, msg = _stream_ytdlp(cmd, progress_cb, on_proc, on_item, label="aria2c")
    if ok:
        msg = "Downloaded via aria2c"
    return ok, msg

def maybe_upload(jobid):
    """After a successful download, auto-upload the output file(s) to the
    Nagato Uploads Drive folder. Finds files in the job's outdir modified
    since the job started — videos AND images (galleries). Uploads every
    candidate (oldest first so multi-file jobs keep their order). Records
    the result on the job so the UI can show it. On a CONFIRMED successful
    upload, the local file is deleted (Drive becomes the persistent store).
    Runs best-effort — never fails the job, and never deletes unless the
    upload succeeded."""
    if not GDRIVE_AVAILABLE:
        return
    with JOBS_LOCK:
        job = JOBS.get(jobid)
        if not job or job.get("status") not in ("uploading", "done"):
            return
        outdir = Path(job.get("outdir") or OUT_DIR)
        started = job.get("started_at")
        before_files = job.get("before_files")
    try:
        from datetime import datetime as _dt
        start_ts = _dt.strptime(started, "%Y-%m-%d %H:%M:%S.%f") if started else None
    except Exception:
        start_ts = None
    # candidate output files: videos + images (photo-album extractors)
    candidates = []
    try:
        for fn in os.listdir(outdir):
            if Path(fn).suffix.lower() in _gdrive_mod.MEDIA_EXTENSIONS:
                fp = outdir / fn
                try:
                    mtime = _dt.fromtimestamp(fp.stat().st_mtime)
                except Exception:
                    continue
                try:
                    signature = [fp.stat().st_mtime_ns, fp.stat().st_size]
                except OSError:
                    continue
                previous = before_files.get(str(fp))
                if before_files is not None:
                    # Include newly-created files and files overwritten by the
                    # current download; ignore unrelated pre-existing assets.
                    if previous == signature:
                        continue
                elif start_ts and mtime < start_ts:
                    # Backward-compatible fallback for jobs created before
                    # before_files was introduced.
                    continue
                candidates.append((mtime, fp))
    except Exception as e:
        logger.warning(f"Auto-upload for job {jobid}: could not scan {outdir}: {e}")
        return
    if not candidates:
        return
    # oldest first -> multi-file jobs upload in creation order
    candidates.sort()
    # Claim this job's files before uploading: with parallel workers, a
    # file another job already claimed belongs to that job's upload pass.
    with JOBS_LOCK:
        claimed_now = []
        for _, fp in candidates:
            key = str(fp)
            if key not in CLAIMED_FILES:
                CLAIMED_FILES.add(key)
                claimed_now.append(fp)
    total_candidates = len(candidates)
    candidates = [(m, fp) for (m, fp) in candidates if fp in claimed_now]
    if not candidates:
        # Every candidate is claimed by another job's in-flight upload
        # pass. That pass owns the upload — but never skip silently:
        # leave a trace in the log and on this job's record.
        logger.warning(
            f"Auto-upload for job {jobid}: skipped — all "
            f"{total_candidates} candidate file(s) already claimed by "
            "another job's upload pass"
        )
        with JOBS_LOCK:
            j = JOBS.get(jobid)
            if j:
                j["gdrive_note"] = (
                    "Upload skipped: output file(s) already claimed by "
                    "another job's in-flight upload pass"
                )
                save_jobs()
        return
    try:
        uploaded = []   # [{id, name, link}]
        errors = []
        deleted_local = False
        completed = [target for _, target in candidates]
        job_folder = job.get("gdrive_folder")
        with JOBS_LOCK:
            j = JOBS.get(jobid)
            if j:
                j["gdrive_dest"] = drive_dest_label(job_folder)
                save_jobs()
        uploaded, errors = _gdrive_mod.upload_completed_files(
            completed,
            uploader=lambda p: _gdrive_mod.upload_to_nagato(p, folder=job_folder),
        )
        if GDRIVE_DELETE_LOCAL:
            for item in uploaded:
                target = Path(item["path"])
                try:
                    os.remove(target)
                    deleted_local = True
                except Exception as de:
                    logger.warning(f"Auto-upload OK but local delete failed for {target}: {de}")
        for item in uploaded:
            logger.info(f"Auto-upload {item['name']}: OK")
        if LEDGER_AVAILABLE and uploaded:
            with JOBS_LOCK:
                _job = JOBS.get(jobid) or {}
                file_sources = dict(_job.get("file_sources") or {})
                job_url = _job.get("url")
                job_extractor = _job.get("extractor")
            for item in uploaded:
                source_key = (file_sources.get(item.get("path"))
                              or file_sources.get(item.get("name")))
                if not source_key and len(uploaded) == 1 and job_url:
                    source_key = url_source_key(job_url, job_extractor)
                _ledger.record(
                    source_key=source_key, extractor=job_extractor,
                    name=item.get("name"), size=item.get("size"),
                    drive_id=item.get("id"), drive_link=item.get("link"),
                    job_id=jobid)
        for error in errors:
            logger.info(f"Auto-upload FAIL {error}")
        with JOBS_LOCK:
            j = JOBS.get(jobid)
            if j:
                if uploaded:
                    if len(uploaded) == 1:
                        j["gdrive"] = uploaded[0]
                    else:
                        # batch: keep first link top-level for simple UI use
                        j["gdrive"] = {
                            "count": len(uploaded),
                            "link": uploaded[0].get("link"),
                            "items": uploaded,
                        }
                    j["local_deleted"] = deleted_local
                if errors:
                    j["gdrive_error"] = "; ".join(errors)[:200]
                save_jobs()
    finally:
        # Claims exist only to stop two CONCURRENT passes taking the same
        # file. Release this pass's claims however it ended — success,
        # upload errors, or an exception — so the next job that produces
        # the same output path gets its own upload pass.
        with JOBS_LOCK:
            for fp in claimed_now:
                CLAIMED_FILES.discard(str(fp))

def _download_playlist_selection(jobid, job, entries, outdir, fmt,
                                 cookies, use_aria2, force, progress_cb):
    """Download exactly the picker-selected YouTube entries.

    Per-entry failure isolation (one bad video does not stop the
    rest), ledger skips for entries already in Drive, and a
    file_sources map so uploads record youtube:<id> identities.
    """
    total = len(entries)
    downloaded = 0
    skipped = 0
    errors = []
    file_sources = {}
    for index, entry in enumerate(entries, start=1):
        with JOBS_LOCK:
            if jobid in JOBS:
                JOBS[jobid]["playlist_item"] = index
                JOBS[jobid]["playlist_total"] = total
                save_jobs()
        video_id = entry["id"]
        if LEDGER_AVAILABLE and not force:
            if _ledger.lookup(source_key=f"youtube:{video_id}"):
                skipped += 1
                progress_cb(index * 100.0 / total,
                            f"{index}/{total} entries", None, None, None)
                continue
        before = {str(p) for p in outdir.iterdir() if p.is_file()}

        def _entry_cb(pct, speed, err, downloaded_bytes=None, total_bytes=None,
                      _index=index):
            overall = ((_index - 1) + (pct or 0) / 100.0) * 100.0 / total
            progress_cb(overall, speed, err, downloaded_bytes, total_bytes)

        def _register(proc):
            with CANCEL_LOCK:
                ACTIVE_PROCS[jobid] = proc

        entry_url = f"https://www.youtube.com/watch?v={video_id}"
        if use_aria2:
            ok, msg = run_yt_dlp_download_using_external_aria2(
                entry_url, outdir, fmt, cookies, progress_cb=_entry_cb,
                on_proc=_register)
        else:
            ok, msg = run_yt_dlp_download(
                entry_url, outdir, fmt, cookies, progress_cb=_entry_cb,
                on_proc=_register)
        if ok:
            downloaded += 1
            for path in outdir.iterdir():
                if path.is_file() and str(path) not in before:
                    file_sources[str(path)] = f"youtube:{video_id}"
        else:
            errors.append(f"{entry.get('title') or video_id}: {msg}"[:160])
    with JOBS_LOCK:
        if jobid in JOBS:
            if skipped:
                JOBS[jobid]["skipped_count"] = skipped
            if file_sources:
                JOBS[jobid]["file_sources"] = file_sources
            save_jobs()
    skip_note = f" · {skipped} skipped — already in Drive" if skipped else ""
    if downloaded == 0 and skipped and not errors:
        return True, f"{skipped} skipped — already in Drive (nothing new to download)"
    if downloaded == 0:
        return False, ("playlist selection failed: "
                       + ("; ".join(errors)[:240] or "no entries downloaded"))
    message = f"downloaded {downloaded} of {total} selected entries{skip_note}"
    if errors:
        message += f" · {len(errors)} failed: {'; '.join(errors)[:200]}"
    return True, message


def process_job(jobid):
    with JOBS_LOCK:
        job = JOBS.get(jobid)
        if not job:
            return
        job["status"] = "running"
        job["started_at"] = str(datetime.utcnow())
        save_jobs()

    url = job.get("url")
    fmt = job.get("format", "best")
    use_aria2 = job.get("use_aria2", False)
    cookies = job.get("cookies") or default_cookies_path()
    playlist_cap = job.get("playlist_cap")
    selection = job.get("selection")
    cf_clearance = job.get("cf_clearance")
    outdir = Path(job.get("outdir") or OUT_DIR)
    outdir.mkdir(parents=True, exist_ok=True)
    with JOBS_LOCK:
        job["before_files"] = {
            str(path): [path.stat().st_mtime_ns, path.stat().st_size]
            for path in outdir.iterdir()
            if path.is_file()
        }
        save_jobs()

    # Progress callback updates the in-memory job live
    def _cb(pct, speed, err, downloaded=None, total=None):
        # Pause: block here (download stalls between chunks; a yt-dlp
        # subprocess is also SIGSTOPped by the pause endpoint) until
        # resumed. Cancel still interrupts a paused job.
        while True:
            with CANCEL_LOCK:
                ev = CANCEL_EVENTS.get(jobid)
                cancelled = jobid in CANCELLED
                paused = jobid in PAUSED_JOBS
            if (ev is not None and ev.is_set()) or cancelled:
                raise InterruptedError("cancelled")
            if not paused:
                break
            time.sleep(0.2)
        with JOBS_LOCK:
            if jobid in JOBS:
                if pct is not None:
                    JOBS[jobid]["progress"] = round(float(pct), 1)
                if speed:
                    JOBS[jobid]["speed"] = speed
                if downloaded is not None:
                    JOBS[jobid]["size_downloaded"] = int(downloaded)
                if total is not None:
                    JOBS[jobid]["size_total"] = int(total)
                if err:
                    JOBS[jobid]["message"] = err[:200]
                save_jobs()

    # Playlist progress: yt-dlp announces "Downloading item X of Y" per entry
    def _item_cb(current, total):
        with JOBS_LOCK:
            if jobid in JOBS:
                JOBS[jobid]["playlist_item"] = current
                JOBS[jobid]["playlist_total"] = total
                save_jobs()

    force = bool(job.get("force_redownload"))
    extractor_key = job.get("extractor", "generic")
    # Plain paste-and-go skip: a single known URL already in Drive is
    # not downloaded again (picker/cinestream jobs skip per file
    # inside the extractor instead).
    if (LEDGER_AVAILABLE and not force and not selection
            and extractor_key != "cinestreamxzsh" and not playlist_cap):
        known = _ledger.lookup(
            source_key=url_source_key(url, extractor_key))
        if known:
            with JOBS_LOCK:
                job["status"] = "done"
                job["progress"] = 100.0
                job["message"] = "1 skipped — already in Drive"
                job["skipped_count"] = 1
                if known.get("drive_link") or known.get("drive_id"):
                    job["gdrive"] = {
                        "id": known.get("drive_id"),
                        "name": known.get("name"),
                        "link": known.get("drive_link"),
                    }
                job["finished_at"] = str(datetime.utcnow())
                save_jobs()
            return

    if selection and selection.get("entries"):
        try:
            success, message = _download_playlist_selection(
                jobid, job, selection["entries"], outdir, fmt, cookies,
                use_aria2, force, _cb)
        except InterruptedError:
            success, message = False, "cancelled"
        with CANCEL_LOCK:
            CANCEL_EVENTS.pop(jobid, None)
            ACTIVE_PROCS.pop(jobid, None)
            cancelled = jobid in CANCELLED
            CANCELLED.discard(jobid)
        if cancelled:
            with JOBS_LOCK:
                job["status"] = "cancelled"
                job["message"] = "Cancelled by user"
                job["finished_at"] = str(datetime.utcnow())
                save_jobs()
            return
        with JOBS_LOCK:
            job["status"] = "uploading" if success else "error"
            job["finished_at"] = str(datetime.utcnow())
            job["message"] = message
            job["progress"] = 100.0 if success else job.get("progress", 0.0)
            save_jobs()
        if success:
            with UPLOAD_LOCK:
                maybe_upload(jobid)
            with JOBS_LOCK:
                job["status"] = "done"
                save_jobs()
        return

    # Route any registered site extractor (except generic fallback) through its
    # own download() — e.g. streamrizz (custom HLS resolver) or playmogo (reports
    # unsupported with a truthful reason instead of a raw yt-dlp 403).
    if extractor_key not in ("generic",) and EXTRACTORS_AVAILABLE:
        try:
            extractor = ExtractorRegistry.find_extractor(url)
            if extractor and extractor.info.name != "generic":
                fmt_selector, _fmt_extra = resolve_format(fmt)
                report = {}
                success, message = extractor.download(url, str(outdir), fmt_selector, cookies, progress_cb=_cb, cf_clearance=cf_clearance, playlist_cap=playlist_cap, selection=selection, ledger=_ledger if LEDGER_AVAILABLE else None, force=force, report=report)
                with JOBS_LOCK:
                    if report.get("skipped"):
                        job["skipped_count"] = len(report["skipped"])
                        job["skipped_files"] = [
                            f.get("name") for f in report["skipped"]][:50]
                    if report.get("files"):
                        job["file_sources"] = {
                            f.get("path"): f.get("source_key")
                            for f in report["files"] if f.get("source_key")}
                    save_jobs()
                with CANCEL_LOCK:
                    CANCEL_EVENTS.pop(jobid, None)
                    ACTIVE_PROCS.pop(jobid, None)
                    cancelled = jobid in CANCELLED
                if cancelled:
                    with JOBS_LOCK:
                        job["status"] = "cancelled"
                        job["message"] = "Cancelled by user"
                        job["finished_at"] = str(datetime.utcnow())
                        save_jobs()
                    return
                with JOBS_LOCK:
                    job["status"] = "uploading" if success else "error"
                    job["finished_at"] = str(datetime.utcnow())
                    job["message"] = message
                    job["progress"] = 100.0 if success else job.get("progress", 0.0)
                    save_jobs()
                if success:
                    with UPLOAD_LOCK:
                        maybe_upload(jobid)
                    with JOBS_LOCK:
                        job["status"] = "done"
                        save_jobs()
                return
        except InterruptedError:
            with JOBS_LOCK:
                job["status"] = "cancelled"
                job["message"] = "Cancelled by user"
                job["finished_at"] = str(datetime.utcnow())
                save_jobs()
            return
        except Exception as e:
            logger.warning(f"{extractor_key} extractor path failed, falling back: {e}")

    try:
        def _register(proc):
            with CANCEL_LOCK:
                ACTIVE_PROCS[jobid] = proc
        if use_aria2:
            success, message = run_yt_dlp_download_using_external_aria2(url, outdir, fmt, cookies, progress_cb=_cb, on_proc=_register, on_item=_item_cb, playlist_cap=playlist_cap)
        else:
            success, message = run_yt_dlp_download(url, outdir, fmt, cookies, progress_cb=_cb, on_proc=_register, on_item=_item_cb, playlist_cap=playlist_cap)
    except InterruptedError:
        with CANCEL_LOCK:
            CANCEL_EVENTS.pop(jobid, None)
            ACTIVE_PROCS.pop(jobid, None)
        with JOBS_LOCK:
            job["status"] = "cancelled"
            job["message"] = "Cancelled by user"
            job["finished_at"] = str(datetime.utcnow())
            save_jobs()
        return
    except Exception as e:
        success = False
        message = f"Unexpected error: {e}"
    finally:
        with CANCEL_LOCK:
            CANCEL_EVENTS.pop(jobid, None)
            ACTIVE_PROCS.pop(jobid, None)

    # If the user requested cancellation while this job ran, report cancelled
    # rather than letting the short-lived failure (e.g. process killed) win.
    with CANCEL_LOCK:
        was_cancelled = jobid in CANCELLED
    if was_cancelled:
        with CANCEL_LOCK:
            CANCELLED.discard(jobid)
        with JOBS_LOCK:
            job["status"] = "cancelled"
            job["message"] = "Cancelled by user"
            job["finished_at"] = str(datetime.utcnow())
            save_jobs()
        return

    with JOBS_LOCK:
        job["status"] = "uploading" if success else "error"
        job["finished_at"] = str(datetime.utcnow())
        job["message"] = message
        job["progress"] = 100.0 if success else job.get("progress", 0.0)
        save_jobs()
    if success:
        with UPLOAD_LOCK:
            maybe_upload(jobid)
        with JOBS_LOCK:
            job["status"] = "done"
            save_jobs()


def _classify_queued(jobid):
    with JOBS_LOCK:
        job = JOBS.get(jobid)
        if not job:
            return "drop"
        if job.get("status") != "queued":
            return "drop"
        if job.get("paused"):
            return "skip"
        return "run"


def _signal_proc(jobid, sig):
    with CANCEL_LOCK:
        proc = ACTIVE_PROCS.get(jobid)
    if proc is not None and proc.poll() is None:
        try:
            os.kill(proc.pid, sig)
            return True
        except Exception:
            return False
    return False


def worker():
    """One worker of the download pool. Workers are interchangeable: each
    pulls job ids from the shared queue and runs process_job(). Cancel
    state is keyed by job id (CANCEL_EVENTS / CANCELLED / ACTIVE_PROCS),
    so a worker only ever touches its own job's process — cancelling one
    job cannot disturb another worker's download."""
    global _ACTIVE_WORKERS
    try:
        while True:
            # Pool shrink: surplus workers exit instead of taking new jobs.
            with WORKER_LOCK:
                if _ACTIVE_WORKERS > _workers_wanted():
                    return
            jobid = TASK_QUEUE.next_runnable(_classify_queued, timeout=1)
            if jobid is None:
                continue
            with CANCEL_LOCK:
                CANCEL_EVENTS.pop(jobid, None)
                CANCELLED.discard(jobid)
            try:
                process_job(jobid)
            except Exception as e:
                with JOBS_LOCK:
                    if jobid in JOBS:
                        JOBS[jobid]["status"] = "error"
                        JOBS[jobid]["message"] = f"Worker failed: {e}"
                        save_jobs()
            finally:
                with CANCEL_LOCK:
                    PAUSED_JOBS.discard(jobid)
    finally:
        with WORKER_LOCK:
            _ACTIVE_WORKERS -= 1


# Worker-pool bookkeeping. The pool size is a live setting (max_parallel,
# default 2, clamped 1..4; $AIO_MAX_PARALLEL overrides): ensure_workers()
# grows the pool immediately; shrinking takes effect as surplus workers
# finish their current job and exit (see worker()).
WORKER_LOCK = threading.Lock()
_ACTIVE_WORKERS = 0


def _workers_wanted():
    if DRIVE_SETTINGS_AVAILABLE:
        try:
            return _drive_settings.effective_max_parallel()
        except Exception:
            pass
    env = os.environ.get("AIO_MAX_PARALLEL", "").strip()
    try:
        return max(1, min(4, int(env))) if env else 2
    except ValueError:
        return 2


def ensure_workers():
    """Start workers until the pool reaches the configured size."""
    global _ACTIVE_WORKERS
    with WORKER_LOCK:
        wanted = _workers_wanted()
        while _ACTIVE_WORKERS < wanted:
            _ACTIVE_WORKERS += 1
            thread = threading.Thread(
                target=worker, daemon=True, name=f"aio-worker-{_ACTIVE_WORKERS}"
            )
            thread.start()


# --- Job-done webhook notifications -------------------------------------
# A tiny watcher thread notices jobs reaching done/error and POSTs a
# JSON payload to the configured webhook URL (settings
# "notify_webhook", empty = off). Watching centrally covers every
# completion path (extractor, yt-dlp, skip) without touching them.
# Browser notifications are handled client-side from the same poll.

def _webhook_payload(job):
    gdrive = job.get("gdrive") or {}
    return {
        "event": "job_finished",
        "job_id": job.get("id"),
        "status": job.get("status"),
        "url": job.get("url"),
        "extractor": job.get("extractor"),
        "message": job.get("message") or "",
        "skipped_count": job.get("skipped_count") or 0,
        "drive_link": gdrive.get("link") if isinstance(gdrive, dict) else None,
        "finished_at": job.get("finished_at"),
    }


def _post_webhook(webhook_url, payload):
    import urllib.request
    request = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "User-Agent": "AIO-Downloader webhook"},
        method="POST")
    with urllib.request.urlopen(request, timeout=5) as response:
        response.read()


def _check_job_notifications(prev_statuses, since=None):
    """Fire webhooks for jobs that just reached done/error.

    *prev_statuses* is the watcher's memory (jobid -> status); the
    updated memory is returned. Jobs already terminal when the
    watcher started never fire (no replay of history), but a job
    created after *since* that finishes between two polls — first
    seen already terminal — still fires.
    """
    webhook_url = ""
    if DRIVE_SETTINGS_AVAILABLE:
        try:
            webhook_url = (_drive_settings.load_settings()
                           .get("notify_webhook") or "").strip()
        except Exception:
            webhook_url = ""
    with JOBS_LOCK:
        snapshot = {jid: dict(job) for jid, job in JOBS.items()}
    new_statuses = {}
    for jobid, job in snapshot.items():
        status = job.get("status")
        new_statuses[jobid] = status
        prev = prev_statuses.get(jobid)
        just_finished = prev is not None and prev != status
        instant = (prev is None and since
                   and (job.get("created_at") or "") >= since)
        if webhook_url and status in ("done", "error") \
                and (just_finished or instant):
            try:
                _post_webhook(webhook_url, _webhook_payload(job))
            except Exception as e:
                logger.warning(f"Webhook notify failed for {jobid}: {e}")
    return new_statuses


def _webhook_watcher():
    since = str(datetime.utcnow())
    with JOBS_LOCK:
        prev = {jid: job.get("status") for jid, job in JOBS.items()}
    while True:
        time.sleep(2)
        try:
            prev = _check_job_notifications(prev, since=since)
        except Exception:
            pass


# Start the background worker pool
ensure_workers()
threading.Thread(target=_webhook_watcher, daemon=True,
                 name="aio-webhook-watcher").start()
load_jobs()
if LEDGER_AVAILABLE:
    try:
        with JOBS_LOCK:
            _backfilled = _ledger.backfill_from_jobs(dict(JOBS))
        if _backfilled:
            logger.info(f"Ledger backfill: {_backfilled} historical upload(s)")
    except Exception as e:
        logger.warning(f"Ledger backfill failed: {e}")

# Flask routes and simple static site
if FLASK_AVAILABLE:
    app = Flask(__name__, static_folder=str(STATIC_DIR), template_folder=str(STATIC_DIR))

    @app.route("/")
    def index():
        # Serves static/index.html
        return send_from_directory(str(STATIC_DIR), "index.html")

    def _pwa_asset(filename, mimetype):
        # PWA assets ship with the code; the state dir's static/ is a
        # symlink to them in the container, but fall back to the
        # checkout's static/ so a bare state dir still serves them.
        for base in (STATIC_DIR, Path(__file__).resolve().parent / "static"):
            if (base / filename).is_file():
                return send_from_directory(str(base), filename,
                                           mimetype=mimetype)
        return jsonify({"error": "not found"}), 404

    @app.route("/manifest.webmanifest")
    def pwa_manifest():
        return _pwa_asset("manifest.webmanifest",
                          "application/manifest+json")

    @app.route("/sw.js")
    def pwa_service_worker():
        # Served from the root so its scope covers the whole app.
        resp = _pwa_asset("sw.js", "application/javascript")
        if hasattr(resp, "headers"):
            resp.headers["Service-Worker-Allowed"] = "/"
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    def _pwa_icon(filename):
        # Icons are base64-embedded in pwa_icons.py (the repo push
        # path is UTF-8-only); a real file in static/ wins if present.
        for base in (STATIC_DIR, Path(__file__).resolve().parent / "static"):
            if (base / filename).is_file():
                return send_from_directory(str(base), filename,
                                           mimetype="image/png")
        try:
            from flask import Response
            import pwa_icons
            return Response(pwa_icons.icon_bytes(filename),
                            mimetype="image/png")
        except Exception:
            return jsonify({"error": "not found"}), 404

    @app.route("/icon-192.png")
    def pwa_icon_192():
        return _pwa_icon("icon-192.png")

    @app.route("/icon-512.png")
    def pwa_icon_512():
        return _pwa_icon("icon-512.png")

    @app.route("/apple-touch-icon.png")
    def pwa_apple_icon():
        return _pwa_icon("apple-touch-icon.png")

    @app.route("/api/download", methods=["POST"])
    def api_download():
        use_aria2 = request.form.get("use_aria2", "false").lower() in ("1", "true", "yes", "on")
        # Empty/missing format = no explicit choice: site rules apply.
        fmt = (request.form.get("format") or "").strip() or None
        url = request.form.get("url")
        cf_clearance = request.form.get("cf_clearance")
        try:
            playlist_cap = int(request.form.get("playlist_cap") or 0) or None
        except (TypeError, ValueError):
            playlist_cap = None
        urls_field = request.form.get("urls")
        if url:
            urls = [url]
        elif urls_field:
            # Accept newline, comma, or whitespace separated links
            urls = [u.strip() for u in re.split(r"[\n,]+|\s+", urls_field) if u.strip()]
        else:
            urls = []

        if not urls:
            return jsonify({"error": "missing url"}), 400

        gdrive_folder = (request.form.get("gdrive_folder") or "").strip() or None
        force = request.form.get("force", "false").lower() in ("1", "true", "yes", "on")

        selection = None
        raw_selection = request.form.get("selection")
        if raw_selection:
            try:
                selection = normalize_selection(json.loads(raw_selection))
            except (TypeError, ValueError) as e:
                return jsonify({"error": f"invalid selection: {e}"}), 400
            if selection and len(urls) != 1:
                return jsonify({"error": "a picker selection applies to one share link at a time"}), 400
            if selection:
                extractor = ExtractorRegistry.find_extractor(urls[0]) if EXTRACTORS_AVAILABLE else None
                if selection.get("entries"):
                    if "youtube.com" not in urls[0] and "youtu.be" not in urls[0]:
                        return jsonify({"error": "playlist entry selections are only supported for YouTube links"}), 400
                elif not extractor or extractor.info.name != "cinestreamxzsh":
                    return jsonify({"error": "picker selections are only supported for cinestreamxzsh share links"}), 400

        cookies_file = None
        if "cookies_file" in request.files and request.files["cookies_file"].filename:
            f = request.files["cookies_file"]
            jobid_tmp = str(uuid.uuid4())
            cookies_path = COOKIES_DIR / f"{jobid_tmp}-cookies.txt"
            f.save(str(cookies_path))
            cookies_file = str(cookies_path)
        else:
            # optionally accept a path string
            cookies_path_field = request.form.get("cookies")
            if cookies_path_field:
                cookies_file = cookies_path_field

        job_ids = []
        for u in urls:
            job_ids.append(enqueue_download(u, fmt=fmt, use_aria2=use_aria2, cookies_path=cookies_file, outdir=OUT_DIR, cf_clearance=cf_clearance, playlist_cap=playlist_cap, gdrive_folder=gdrive_folder, selection=selection, force=force))

        if len(job_ids) == 1:
            return jsonify({"job_id": job_ids[0]})
        return jsonify({"job_ids": job_ids, "queued": len(job_ids)})

    @app.route("/api/settings", methods=["GET"])
    def api_settings_get():
        return jsonify(drive_settings_view())

    @app.route("/api/settings", methods=["POST"])
    def api_settings_post():
        if not DRIVE_SETTINGS_AVAILABLE:
            return jsonify({"error": "drive settings not available"}), 500
        data = request.get_json(silent=True) or {}
        updates = {}
        if "drive_account" in data or "drive_account" in request.form:
            updates["drive_account"] = data.get("drive_account", request.form.get("drive_account", ""))
        if "drive_folder" in data or "drive_folder" in request.form:
            updates["drive_folder"] = data.get("drive_folder", request.form.get("drive_folder", ""))
        if "max_parallel" in data or "max_parallel" in request.form:
            updates["max_parallel"] = data.get("max_parallel", request.form.get("max_parallel", ""))
        if "notify_webhook" in data or "notify_webhook" in request.form:
            updates["notify_webhook"] = data.get("notify_webhook", request.form.get("notify_webhook", ""))
        if "site_rules" in data or "site_rules" in request.form:
            raw_rules = data.get("site_rules")
            if raw_rules is None and "site_rules" in request.form:
                try:
                    raw_rules = json.loads(request.form.get("site_rules") or "{}")
                except (TypeError, ValueError):
                    return jsonify({"error": "site_rules must be a JSON object"}), 400
            if isinstance(raw_rules, dict):
                for host, value in raw_rules.items():
                    if not _is_acceptable_rule_value(value):
                        return jsonify({
                            "error": f"site rule for {host!r}: {value!r} is not a "
                                     "known preset (best, 1080p, 720p, 480p, audio) "
                                     "or a raw yt-dlp format selector"
                        }), 400
            updates["site_rules"] = raw_rules
        if not updates:
            return jsonify({"error": "nothing to update"}), 400
        try:
            _drive_settings.save_settings(updates)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        if "max_parallel" in updates:
            ensure_workers()  # growing the pool takes effect immediately
        return jsonify(drive_settings_view())

    @app.route("/api/drive/folders", methods=["GET"])
    def api_drive_folders():
        """Folders in the active Drive account, for the folder picker."""
        if not GDRIVE_AVAILABLE:
            return jsonify({"available": False, "folders": [],
                            "default": ""})
        default = ""
        if DRIVE_SETTINGS_AVAILABLE:
            default = _drive_settings.load_settings().get("drive_folder", "")
        try:
            folders = _gdrive_mod.list_folders()
        except Exception as e:
            return jsonify({"available": False, "folders": [],
                            "default": default, "error": str(e)[:200]})
        return jsonify({"available": True, "folders": folders,
                        "default": default})

    @app.route("/api/drive/folders", methods=["POST"])
    def api_drive_folders_create():
        if not GDRIVE_AVAILABLE:
            return jsonify({"error": "Drive upload not available"}), 500
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or request.form.get("name") or "").strip()
        if not name:
            return jsonify({"error": "missing folder name"}), 400
        try:
            folder = _gdrive_mod.create_folder(name)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        except Exception as e:
            return jsonify({"error": str(e)[:200]}), 502
        return jsonify({"folder": folder})

    @app.route("/api/jobs", methods=["GET"])
    def api_jobs():
        with JOBS_LOCK:
            return jsonify(JOBS)

    @app.route("/api/status/<jobid>", methods=["GET"])
    def api_status(jobid):
        with JOBS_LOCK:
            job = JOBS.get(jobid)
            if not job:
                return jsonify({"error": "job not found"}), 404
            return jsonify(job)

    @app.route("/api/retry/<jobid>", methods=["POST"])
    def api_retry(jobid):
        with JOBS_LOCK:
            job = JOBS.get(jobid)
            if not job:
                return jsonify({"error": "job not found"}), 404
            # enqueue a fresh job with same parameters; re-run format
            # resolution from the ORIGINAL request (jobs saved before
            # format_requested existed fall back to their resolved format)
            orig_fmt = job.get("format_requested") if "format_requested" in job else job.get("format")
            newjid = enqueue_download(job["url"], fmt=orig_fmt, use_aria2=job.get("use_aria2"), cookies_path=job.get("cookies"), outdir=job.get("outdir"), cf_clearance=job.get("cf_clearance"), playlist_cap=job.get("playlist_cap"), gdrive_folder=job.get("gdrive_folder"), selection=job.get("selection"), force=bool(job.get("force_redownload")))
            return jsonify({"new_job_id": newjid})

    @app.route("/api/cancel/<jobid>", methods=["POST"])
    def api_cancel(jobid):
        with JOBS_LOCK:
            job = JOBS.get(jobid)
            if not job:
                return jsonify({"error": "job not found"}), 404
            # queued -> mark cancelled directly; running -> signal + kill process
            if job["status"] == "queued":
                job["status"] = "cancelled"
                job["message"] = "Cancelled by user"
                job["finished_at"] = str(datetime.utcnow())
                save_jobs()
                with CANCEL_LOCK:
                    CANCEL_EVENTS[jobid] = threading.Event()  # picked up by worker
                    CANCELLED.add(jobid)
                return jsonify({"status": "cancelled"})
            if job["status"] in ("running", "paused"):
                with CANCEL_LOCK:
                    CANCEL_EVENTS[jobid] = threading.Event()
                    CANCELLED.add(jobid)
                    PAUSED_JOBS.discard(jobid)
                    proc = ACTIVE_PROCS.get(jobid)
                # A SIGSTOPped process must be continued before it can
                # act on SIGTERM.
                _signal_proc(jobid, signal.SIGCONT)
                if proc and proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                job["message"] = "Cancelling..."
                save_jobs()
                return jsonify({"status": "cancelling"})
            # already finished/errored/cancelled
            return jsonify({"status": job["status"]})

    @app.route("/api/pause/<jobid>", methods=["POST"])
    def api_pause(jobid):
        with JOBS_LOCK:
            job = JOBS.get(jobid)
            if not job:
                return jsonify({"error": "job not found"}), 404
            if job["status"] == "queued":
                job["paused"] = True
                job["message"] = "Paused — in queue"
                save_jobs()
                return jsonify({"status": "queued", "paused": True})
            if job["status"] == "running":
                with CANCEL_LOCK:
                    PAUSED_JOBS.add(jobid)
                _signal_proc(jobid, signal.SIGSTOP)
                job["status"] = "paused"
                job["message"] = "Paused"
                save_jobs()
                return jsonify({"status": "paused"})
            return jsonify({"status": job["status"]})

    @app.route("/api/resume/<jobid>", methods=["POST"])
    def api_resume(jobid):
        with JOBS_LOCK:
            job = JOBS.get(jobid)
            if not job:
                return jsonify({"error": "job not found"}), 404
            if job["status"] == "queued" and job.get("paused"):
                job["paused"] = False
                job["message"] = ""
                save_jobs()
                TASK_QUEUE.wake()
                return jsonify({"status": "queued", "paused": False})
            if job["status"] == "paused":
                with CANCEL_LOCK:
                    PAUSED_JOBS.discard(jobid)
                _signal_proc(jobid, signal.SIGCONT)
                job["status"] = "running"
                job["message"] = ""
                save_jobs()
                return jsonify({"status": "running"})
            return jsonify({"status": job["status"]})

    @app.route("/api/move/<jobid>", methods=["POST"])
    def api_move(jobid):
        data = request.get_json(silent=True) or {}
        raw = data.get("direction", request.form.get("direction", ""))
        try:
            direction = -1 if int(raw) < 0 else 1
        except (TypeError, ValueError):
            return jsonify({"error": "direction must be -1 or 1"}), 400
        with JOBS_LOCK:
            job = JOBS.get(jobid)
            if not job:
                return jsonify({"error": "job not found"}), 404
            if job.get("status") != "queued":
                return jsonify({"error": "only queued jobs can move"}), 400

        def _is_queued(jid):
            with JOBS_LOCK:
                j = JOBS.get(jid)
                return bool(j and j.get("status") == "queued")

        moved = TASK_QUEUE.move(jobid, direction, _is_queued)
        return jsonify({"moved": moved, "order": TASK_QUEUE.snapshot()})

    @app.route("/api/retry-failed", methods=["POST"])
    def api_retry_failed():
        with JOBS_LOCK:
            failed = [dict(j) for j in JOBS.values()
                      if j.get("status") == "error"]
        new_ids = []
        for job in failed:
            orig_fmt = job.get("format_requested") if "format_requested" in job else job.get("format")
            new_ids.append(enqueue_download(
                job["url"], fmt=orig_fmt, use_aria2=job.get("use_aria2"),
                cookies_path=job.get("cookies"), outdir=job.get("outdir"),
                cf_clearance=job.get("cf_clearance"),
                playlist_cap=job.get("playlist_cap"),
                gdrive_folder=job.get("gdrive_folder"),
                selection=job.get("selection"),
                force=bool(job.get("force_redownload"))))
        return jsonify({"retried": len(new_ids), "new_job_ids": new_ids})

    @app.route("/api/clear-completed", methods=["POST"])
    def api_clear_completed():
        with JOBS_LOCK:
            removed = [jid for jid, j in JOBS.items()
                       if j.get("status") in ("done", "cancelled")]
            for jid in removed:
                del JOBS[jid]
            save_jobs()
        with CANCEL_LOCK:
            for jid in removed:
                CANCEL_EVENTS.pop(jid, None)
                ACTIVE_PROCS.pop(jid, None)
                CANCELLED.discard(jid)
                PAUSED_JOBS.discard(jid)
        return jsonify({"status": "cleared", "removed": len(removed)})

    @app.route("/api/remove/<jobid>", methods=["POST"])
    def api_remove(jobid):
        with JOBS_LOCK:
            if jobid not in JOBS:
                return jsonify({"error": "job not found"}), 404
            del JOBS[jobid]
            save_jobs()
        with CANCEL_LOCK:
            CANCEL_EVENTS.pop(jobid, None)
            ACTIVE_PROCS.pop(jobid, None)
            CANCELLED.discard(jobid)
            PAUSED_JOBS.discard(jobid)
        return jsonify({"status": "removed"})

    @app.route("/api/clear", methods=["POST"])
    def api_clear():
        with JOBS_LOCK:
            removed = list(JOBS.keys())
            JOBS.clear()
            save_jobs()
        with CANCEL_LOCK:
            for jid in removed:
                CANCEL_EVENTS.pop(jid, None)
                ACTIVE_PROCS.pop(jid, None)
                CANCELLED.discard(jid)
        return jsonify({"status": "cleared", "removed": len(removed)})

    @app.route("/api/extractors", methods=["GET"])
    def api_extractors():
        """List all available extractors and supported sites."""
        if not EXTRACTORS_AVAILABLE:
            return jsonify({
                "error": "Extractor system not available",
                "extractors": {}
            })
        
        try:
            extractors_info = ExtractorRegistry.list_extractors()
            supported_domains = ExtractorRegistry.get_supported_domains()
            
            result = {
                "total_extractors": len(extractors_info),
                "total_domains": len(supported_domains),
                "extractors": {}
            }
            
            for key, info in extractors_info.items():
                result["extractors"][key] = {
                    "name": info.name,
                    "domains": info.domains,
                    "requires_auth": info.requires_auth,
                    "supports_playlists": info.supports_playlists,
                    "supports_live": info.supports_live,
                    "description": info.description,
                }
            
            result["supported_domains"] = sorted(supported_domains)
            return jsonify(result)
        except Exception as e:
            logger.error(f"Error listing extractors: {e}")
            return jsonify({"error": str(e)}), 500

    @app.route("/api/share/list", methods=["POST"])
    def api_share_list():
        """List one directory of a cinestreamxzsh share for the picker.

        Body: {"url": share link, "dir_id": optional folder to open}.
        Omitting dir_id lists the link's own directory (its dir_id if
        it has one, else the share root); dir_id "" forces the root.
        Folder counts/sizes are not in the share API, so folder
        entries carry nulls until that folder is listed — the direct_*
        totals describe the directory being returned.
        """
        data = request.get_json(silent=True) or {}
        url = data.get("url") or request.form.get("url")
        if not url:
            return jsonify({"error": "missing url"}), 400
        if not EXTRACTORS_AVAILABLE:
            return jsonify({"error": "Extractor system not available"}), 500
        extractor = ExtractorRegistry.find_extractor(url)
        if not extractor or extractor.info.name != "cinestreamxzsh" \
                or not hasattr(extractor, "list_picker"):
            return jsonify({
                "error": "share listing is only supported for "
                         "cinestreamxzsh share links"}), 400
        if "dir_id" in data:
            dir_id = data.get("dir_id") or ""
        elif "dir_id" in request.form:
            dir_id = request.form.get("dir_id") or ""
        else:
            dir_id = None
        try:
            listing = extractor.list_picker(url, dir_id=dir_id)
            if LEDGER_AVAILABLE:
                files = [e for e in listing.get("entries", [])
                         if e.get("type") == "file"]
                rows = _ledger.lookup_many([
                    {"source_key": f"cinestreamxzsh:{listing.get('link_id')}:{e.get('id')}",
                     "name": e.get("name"), "size": e.get("size")}
                    for e in files])
                for entry, row in zip(files, rows):
                    entry["in_drive"] = row is not None
                    if row and row.get("drive_link"):
                        entry["drive_link"] = row["drive_link"]
            return jsonify(listing)
        except Exception as e:
            logger.error(f"Error listing share: {e}")
            return jsonify({"error": str(e)}), 502

    _index_threads = {}

    def _share_link_id(url):
        extractor = ExtractorRegistry.find_extractor(url) if EXTRACTORS_AVAILABLE else None
        if not extractor or extractor.info.name != "cinestreamxzsh":
            return None, None
        from extractors.sites.cinestreamxzsh import parse_link
        return extractor, parse_link(url)["link_id"]

    @app.route("/api/share/index", methods=["GET", "POST"])
    def api_share_index():
        """Catalog index status (GET) / start-or-resume build (POST)."""
        if not SHARE_INDEX_AVAILABLE:
            return jsonify({"error": "share index not available"}), 500
        data = request.get_json(silent=True) or {}
        url = data.get("url") or request.form.get("url")             or request.args.get("url")
        if not url:
            return jsonify({"error": "missing url"}), 400
        extractor, link_id = _share_link_id(url)
        if not link_id:
            return jsonify({
                "error": "catalog index is only supported for "
                         "cinestreamxzsh share links"}), 400
        if request.method == "GET":
            return jsonify(_share_index.status(link_id))
        refresh = bool(data.get("refresh"))
        thread = _index_threads.get(link_id)
        if thread is not None and thread.is_alive() and not refresh:
            return jsonify(_share_index.status(link_id))
        share_url = f"https://www.cinestreamxzsh.com/?linkid={link_id}"

        def _list(dir_id):
            return extractor.list_picker(share_url, dir_id=dir_id)["entries"]

        def _build():
            _share_index.build(link_id, _list, refresh=refresh)

        thread = threading.Thread(target=_build, daemon=True,
                                  name=f"aio-index-{link_id}")
        _index_threads[link_id] = thread
        thread.start()
        return jsonify(_share_index.status(link_id))

    @app.route("/api/share/search", methods=["GET", "POST"])
    def api_share_search():
        """Search filenames across the whole indexed share."""
        if not SHARE_INDEX_AVAILABLE:
            return jsonify({"error": "share index not available"}), 500
        data = request.get_json(silent=True) or {}
        url = data.get("url") or request.form.get("url")             or request.args.get("url")
        query = data.get("q") or request.form.get("q")             or request.args.get("q") or ""
        if not url:
            return jsonify({"error": "missing url"}), 400
        _extractor, link_id = _share_link_id(url)
        if not link_id:
            return jsonify({
                "error": "catalog search is only supported for "
                         "cinestreamxzsh share links"}), 400
        result = _share_index.search(link_id, query)
        if LEDGER_AVAILABLE and result["entries"]:
            rows = _ledger.lookup_many([
                {"source_key": f"cinestreamxzsh:{link_id}:{e['id']}",
                 "name": e["name"], "size": e["size"]}
                for e in result["entries"]])
            for entry, row in zip(result["entries"], rows):
                entry["in_drive"] = row is not None
        result["index"] = _share_index.status(link_id)
        result["link_id"] = link_id
        return jsonify(result)

    @app.route("/api/playlist/list", methods=["POST"])
    def api_playlist_list():
        """List a YouTube playlist's entries for the picker.

        Flat extraction only (title/thumbnail/duration — sizes are
        not known without resolving every entry, so none are faked).
        Cookies from the well apply when sent as cookies_text.
        """
        data = request.get_json(silent=True) or {}
        url = data.get("url") or request.form.get("url")
        if not url:
            return jsonify({"error": "missing url"}), 400
        if ("youtube.com" not in url and "youtu.be" not in url) \
                or "list=" not in url:
            return jsonify({
                "error": "playlist listing needs a YouTube playlist "
                         "link (with list=)"}), 400
        cookies_text = data.get("cookies_text") or ""
        cookies_path = None
        if cookies_text.strip():
            cookies_path = COOKIES_DIR / f"playlist-{uuid.uuid4()}-cookies.txt"
            cookies_path.write_text(cookies_text)
        try:
            info = _ytdlp_flat_playlist(url, cookies_path)
        except Exception as e:
            return jsonify({"error": f"playlist listing failed: {e}"}), 502
        finally:
            if cookies_path:
                try:
                    cookies_path.unlink()
                except OSError:
                    pass
        entries = []
        for entry in (info.get("entries") or []):
            if not entry or not entry.get("id"):
                continue
            thumbs = entry.get("thumbnails") or []
            thumb = None
            for candidate in thumbs:
                if candidate.get("url"):
                    thumb = candidate["url"]
                    if (candidate.get("width") or 0) >= 320:
                        break
            entries.append({
                "id": entry["id"],
                "title": entry.get("title") or entry["id"],
                "duration": entry.get("duration"),
                "thumbnail": thumb,
                "url": f"https://www.youtube.com/watch?v={entry['id']}",
            })
        total = len(entries)
        entries = entries[:500]
        if LEDGER_AVAILABLE and entries:
            rows = _ledger.lookup_many([
                {"source_key": f"youtube:{e['id']}"} for e in entries])
            for entry, row in zip(entries, rows):
                entry["in_drive"] = row is not None
        return jsonify({
            "extractor": "youtube",
            "title": info.get("title") or "YouTube playlist",
            "entries": entries,
            "total": total,
            "truncated": total > len(entries),
        })

    @app.route("/api/detect", methods=["POST"])
    def api_detect():
        """Detect which extractor will handle a given URL."""
        url = request.json.get("url") if request.is_json else request.form.get("url")
        
        if not url:
            return jsonify({"error": "missing url"}), 400
        
        if not EXTRACTORS_AVAILABLE:
            return jsonify({
                "error": "Extractor system not available",
                "extractor": None
            })
        
        try:
            extractor = ExtractorRegistry.find_extractor(url)
            if extractor:
                return jsonify({
                    "extractor": extractor.info.name,
                    "requires_auth": extractor.info.requires_auth,
                    "supports_playlists": extractor.info.supports_playlists,
                    "supports_live": extractor.info.supports_live,
                    "description": extractor.info.description,
                    "default_format": extractor.get_default_format(),
                })
            else:
                return jsonify({
                    "error": "No suitable extractor found",
                    "extractor": None
                }), 404
        except Exception as e:
            logger.error(f"Error detecting extractor: {e}")
            return jsonify({"error": str(e)}), 500

# CLI entrypoint
def cli_main():
    parser = argparse.ArgumentParser(prog="video_server.py")
    parser.add_argument("--serve", action="store_true", help="Run web UI")
    parser.add_argument("--port", type=int, default=8080, help="Port for web UI")
    parser.add_argument("--download", nargs="+", help="Download URL (CLI mode)")
    parser.add_argument("--format", default=None, help="Format preset (best, 1080p, 720p, 480p, audio) or a raw yt-dlp format selector. Default: the site rule for the URL's host if one is set, else best")
    parser.add_argument("--playlist-cap", type=int, default=None, help="For playlist URLs: download at most N items, skip failures per item, and skip items already in the download archive")
    parser.add_argument("--use-aria2", action="store_true", help="Use aria2 RPC (requires aria2c running with RPC)")
    parser.add_argument("--cookies", help="Path to cookies.txt file")
    parser.add_argument("--folder", default=None, help="Google Drive destination override for this download: a folder name (found/created) or folder ID. Default: the folder from Drive settings")
    parser.add_argument("--status", help="Query status for job id")
    parser.add_argument("--list-extractors", action="store_true", help="List all available extractors")
    parser.add_argument("--detect", help="Detect extractor for a URL")
    args = parser.parse_args()

    if args.serve:
        if not FLASK_AVAILABLE:
            print("Flask is not installed. Please pip install Flask and try again.")
            sys.exit(1)
        print(f"Starting web UI on http://0.0.0.0:{args.port}")
        print(f"Extractor system: {'ENABLED' if EXTRACTORS_AVAILABLE else 'DISABLED'}")
        app.run(host="0.0.0.0", port=args.port, threaded=True)
    elif args.download:
        url = " ".join(args.download)
        jid = enqueue_download(url, fmt=args.format, use_aria2=args.use_aria2, cookies_path=args.cookies, outdir=OUT_DIR, playlist_cap=args.playlist_cap, gdrive_folder=args.folder)
        print("Enqueued job:", jid)
        # Wait for completion (optional)
        print("Waiting for job to finish (polling)...")
        while True:
            with JOBS_LOCK:
                status = JOBS.get(jid, {}).get("status")
                message = JOBS.get(jid, {}).get("message", "")
            print("status:", status, "message:", message)
            if status in ("done", "error"):
                break
            time.sleep(1)
    elif args.status:
        jid = args.status
        with JOBS_LOCK:
            job = JOBS.get(jid)
        if not job:
            print("Job not found.")
            sys.exit(1)
        print(json.dumps(job, indent=2))
    elif args.list_extractors:
        if not EXTRACTORS_AVAILABLE:
            print("Extractor system not available")
            sys.exit(1)
        
        try:
            extractors_info = ExtractorRegistry.list_extractors()
            print("\n=== Available Extractors ===\n")
            for key, info in extractors_info.items():
                print(f"Name: {info.name}")
                print(f"  Domains: {', '.join(info.domains) if info.domains else 'Any (fallback)'}")
                print(f"  Auth Required: {info.requires_auth}")
                print(f"  Playlists: {info.supports_playlists}")
                print(f"  Live Streams: {info.supports_live}")
                print(f"  Description: {info.description}")
                print()
        except Exception as e:
            print(f"Error: {e}")
            sys.exit(1)
    elif args.detect:
        if not EXTRACTORS_AVAILABLE:
            print("Extractor system not available")
            sys.exit(1)
        
        try:
            extractor = ExtractorRegistry.find_extractor(args.detect)
            if extractor:
                print(f"Detected Extractor: {extractor.info.name}")
                print(f"  Description: {extractor.info.description}")
                print(f"  Requires Auth: {extractor.info.requires_auth}")
                print(f"  Default Format: {extractor.get_default_format()}")
            else:
                print("No suitable extractor found for this URL")
                sys.exit(1)
        except Exception as e:
            print(f"Error: {e}")
            sys.exit(1)
    else:
        parser.print_help()

if __name__ == "__main__":
    cli_main()
