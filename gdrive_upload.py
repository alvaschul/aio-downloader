"""Google Drive auto-upload for AIO Downloader.

Uploads finished downloads into a Google Drive folder. Configuration comes
from the environment (or a .env-style export) — nothing private is hardcoded:

    GDRIVE_FOLDER_ID   - destination folder id (required for uploads)
    GOOGLE_TOKEN_PATH  - path to the OAuth token JSON
                         (default: <tools dir>/.runtime/google_token.json)
    GDRIVE_CLIENT_SECRET - path to the OAuth client-secret JSON
                         (default: <tools dir>/.runtime/client_secret.json)
    GDRIVE_RESUMABLE   - "1" to use resumable (chunked) uploads instead of
                         the default simple upload (see upload_file)

Idempotent: skips files already present in the target folder — but only
when the remote size matches the local size. Every upload is verified:
the size Drive reports afterwards must equal the local file size.
"""
import os
import sys
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

# Upload destination: configured via env, no hardcoded private IDs.
DRIVE_FOLDER_ID = os.environ.get("GDRIVE_FOLDER_ID", "")
TOOLS_DIR = Path(os.environ.get("AIO_DOWNLOADER_DIR", Path(__file__).resolve().parent))
TOKEN_PATH = os.environ.get(
    "GOOGLE_TOKEN_PATH", str(TOOLS_DIR / ".runtime" / "google_token.json")
)
CLIENT_SECRET_PATH = os.environ.get(
    "GDRIVE_CLIENT_SECRET", str(TOOLS_DIR / ".runtime" / "client_secret.json")
)
OAUTH_PORT = int(os.environ.get("GDRIVE_OAUTH_PORT", "8765"))
MAX_FILE_BYTES = int(os.environ.get("GDRIVE_MAX_FILE_SIZE_MB", "5120")) * 1024 * 1024
# Simple upload is the default: resumable uploads were observed to hang in
# next_chunk() on the original VPS. Opt in with GDRIVE_RESUMABLE=1 on hosts
# where chunked uploads behave (e.g. a local Linux machine).
RESUMABLE_UPLOAD = os.environ.get("GDRIVE_RESUMABLE", "").lower() in ("1", "true", "yes", "on")
UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024
MEDIA_EXTENSIONS = frozenset(
    ".mp4 .mkv .webm .mov .avi .jpg .jpeg .png .webp .gif".split()
)
TEMP_SUFFIXES = frozenset((".part", ".tmp", ".ytdl", ".aria2", ".crdownload"))
# Match the scopes the existing token was issued with (full drive scope).
SCOPES = ["https://www.googleapis.com/auth/drive"]


def get_service():
    creds = None
    if os.path.exists(TOKEN_PATH):
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CLIENT_SECRET_PATH):
                raise RuntimeError(
                    f"No valid token at {TOKEN_PATH} and no client secret at "
                    f"{CLIENT_SECRET_PATH} — cannot authenticate to Drive."
                )
            flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_PATH, SCOPES)
            # A fixed loopback port makes one-time OAuth usable on a headless VPS
            # through SSH forwarding: ssh -L 8765:127.0.0.1:8765 user@host.
            creds = flow.run_local_server(port=OAUTH_PORT, host="127.0.0.1")
        token_path = Path(TOKEN_PATH)
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.touch(mode=0o600, exist_ok=True)
        token_path.chmod(0o600)
        with token_path.open("w") as token:
            token.write(creds.to_json())
    return build("drive", "v3", credentials=creds)


def upload_file(service, path, folder_id=None):
    name = os.path.basename(path)
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        limit_mb = MAX_FILE_BYTES // (1024 * 1024)
        raise ValueError(f"file exceeds GDRIVE_MAX_FILE_SIZE_MB ({limit_mb} MB)")
    # idempotent: skip if a file with this name already exists in the target
    # folder — but only when it is really the same file (size match). A
    # same-name file with a different size is a collision, not a duplicate:
    # refuse rather than silently linking the wrong file.
    q = f"name = '{name.replace(chr(39), chr(92)+chr(39))}' and trashed = false"
    if folder_id:
        q += f" and '{folder_id}' in parents"
    existing = service.files().list(q=q, fields="files(id,name,size)", pageSize=1).execute()
    if existing.get("files"):
        remote = existing["files"][0]
        remote_size = remote.get("size")
        if remote_size is not None and int(remote_size) != size:
            raise ValueError(
                f"Drive already has a different file named '{name}' "
                f"({remote_size} bytes vs local {size}) — refusing to skip"
            )
        print(f"  SKIP (already uploaded): {name}")
        return remote

    meta = {"name": name}
    if folder_id:
        meta["parents"] = [folder_id]
    # Simple upload by default (no resumable) — avoids the next_chunk() hang
    # seen on the original VPS. Drive allows simple uploads up to 5GB; our
    # files are well under that. GDRIVE_RESUMABLE=1 switches to chunked
    # resumable uploads, which can resume an interrupted transfer.
    media = MediaFileUpload(path, resumable=RESUMABLE_UPLOAD, chunksize=UPLOAD_CHUNK_BYTES)
    r = service.files().create(
        body=meta, media_body=media, fields="id, name, webViewLink, size"
    ).execute()
    # Verify: the size Drive stored must match the local file exactly.
    stored_size = r.get("size")
    if stored_size is not None and int(stored_size) != size:
        raise ValueError(
            f"upload size mismatch for '{name}': local {size} bytes, "
            f"Drive stored {stored_size} bytes"
        )
    return r


def upload_to_nagato(path):
    """
    Upload a single file into the configured Drive folder.
    Returns (True, {id, name, webViewLink}) on success,
            (False, error_string) on failure.
    """
    try:
        if not DRIVE_FOLDER_ID:
            return False, "GDRIVE_FOLDER_ID not set - auto-upload disabled"
        service = get_service()
        r = upload_file(service, path, DRIVE_FOLDER_ID)
        return True, r
    except Exception as e:
        return False, str(e)


def iter_completed_media(paths):
    """Yield unique, non-empty completed media files from *paths*.

    Downloaders commonly leave sidecar/partial files beside the final asset.
    Only regular files with a supported media extension are eligible. Duplicate
    paths and names are collapsed so a batch cannot request the same asset
    twice; Drive-side name matching remains the final idempotency check.
    """
    seen_paths = set()
    seen_names = set()
    for raw_path in paths:
        path = Path(raw_path)
        try:
            resolved = path.resolve()
            stat = resolved.stat()
        except (OSError, RuntimeError):
            continue
        if not resolved.is_file() or stat.st_size <= 0:
            continue
        if resolved.suffix.lower() not in MEDIA_EXTENSIONS:
            continue
        if any(resolved.name.lower().endswith(suffix) for suffix in TEMP_SUFFIXES):
            continue
        key = str(resolved)
        name = resolved.name.lower()
        if key in seen_paths or name in seen_names:
            continue
        seen_paths.add(key)
        seen_names.add(name)
        yield resolved


def upload_completed_files(paths, uploader=None):
    """Upload completed media paths, returning ``(uploaded, errors)``.

    This is the shared post-download hook for CLI, custom extractors, and web
    jobs. The uploader is injectable for tests and must return the same
    ``(ok, result)`` pair as :func:`upload_to_nagato`.
    """
    uploader = uploader or upload_to_nagato
    uploaded = []
    errors = []
    for target in iter_completed_media(paths):
        try:
            ok, result = uploader(str(target))
            if ok:
                uploaded.append({
                    "id": result.get("id"),
                    "name": result.get("name") or target.name,
                    "link": result.get("webViewLink"),
                    "path": str(target),
                })
            else:
                errors.append(f"{target.name}: {str(result)[:120]}")
        except Exception as exc:
            errors.append(f"{target.name}: {str(exc)[:120]}")
    return uploaded, errors


def main():
    args = sys.argv[1:]
    video_exts = (".mp4", ".mkv", ".webm", ".mov", ".avi",
                  ".jpg", ".jpeg", ".png", ".webp", ".gif")
    files = []
    if args and args[0] == "--dir":
        d = args[1]
        for fn in sorted(os.listdir(d)):
            if fn.lower().endswith(video_exts):
                files.append(os.path.join(d, fn))
    else:
        files = args

    if not files:
        print("no files to upload")
        sys.exit(1)

    service = get_service()
    for f in files:
        if not os.path.exists(f):
            print(f"SKIP (missing): {f}")
            continue
        size = os.path.getsize(f)
        print(f"Uploading {os.path.basename(f)} ({size/1e6:.1f} MB)...")
        try:
            r = upload_file(service, f, DRIVE_FOLDER_ID)
            print(f"  OK id={r.get('id')} link={r.get('webViewLink')}")
        except Exception as e:
            print(f"  FAIL: {e}")


if __name__ == "__main__":
    main()
