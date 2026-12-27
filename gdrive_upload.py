import inspect
import os
import re
import sys
from pathlib import Path

import drive_settings

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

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
RESUMABLE_UPLOAD = os.environ.get("GDRIVE_RESUMABLE", "").lower() in ("1", "true", "yes", "on")
UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024
MEDIA_EXTENSIONS = frozenset(
    ".mp4 .mkv .webm .mov .avi .jpg .jpeg .png .webp .gif".split()
)
TEMP_SUFFIXES = frozenset((".part", ".tmp", ".ytdl", ".aria2", ".crdownload"))
SCOPES = ["https://www.googleapis.com/auth/drive"]


def resolve_account(account=None):
    if account:
        return drive_settings.validate_account_name(account)
    return drive_settings.active_account_name()


def get_service(account=None):
    name = resolve_account(account)
    if not name:
        accounts = drive_settings.list_accounts()
        if not accounts:
            raise RuntimeError(
                "No Google Drive account on this machine yet — add your own "
                "with: gdrive_upload.py add-account <name>"
            )
        raise RuntimeError(
            "Several Drive accounts exist on this machine but none is "
            "selected — pick one with: gdrive_upload.py set-account <name>"
        )
    token_path = drive_settings.account_token_path(name)
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CLIENT_SECRET_PATH):
                raise RuntimeError(
                    f"No valid token at {token_path} and no client secret at "
                    f"{CLIENT_SECRET_PATH} — cannot authenticate to Drive. "
                    f"Add the account with: gdrive_upload.py add-account {name}"
                )
            flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_PATH, SCOPES)
            creds = flow.run_local_server(port=OAUTH_PORT, host="127.0.0.1")
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.touch(mode=0o600, exist_ok=True)
        token_path.chmod(0o600)
        with token_path.open("w") as token:
            token.write(creds.to_json())
    return build("drive", "v3", credentials=creds)


_FOLDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,}$")
_folder_id_cache = {}


def looks_like_folder_id(value):
    return bool(_FOLDER_ID_RE.match((value or "").strip()))


def _validate_folder_id(service, folder_id):
    try:
        meta = service.files().get(
            fileId=folder_id, fields="id,name,mimeType,trashed"
        ).execute()
    except HttpError as e:
        raise ValueError(
            f"Drive folder ID '{folder_id}' could not be read ({e}) — "
            "check the ID, or use a folder name instead"
        ) from e
    if meta.get("trashed"):
        raise ValueError(f"Drive folder ID '{folder_id}' is in the trash")
    if meta.get("mimeType") != "application/vnd.google-apps.folder":
        raise ValueError(
            f"Drive ID '{folder_id}' is not a folder "
            f"(it is {meta.get('mimeType') or 'unknown type'})"
        )
    return folder_id


def _find_or_create_folder(service, name, parent_id=None):
    cache_key = (parent_id or "", name)
    if cache_key in _folder_id_cache:
        return _folder_id_cache[cache_key]
    q = (
        f"name = '{name.replace(chr(39), chr(92) + chr(39))}' and "
        "mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    )
    if parent_id:
        q += f" and '{parent_id}' in parents"
    found = service.files().list(
        q=q, fields="files(id,name,parents)", pageSize=100).execute()
    files = found.get("files") or []
    if parent_id:
        files = [f for f in files if parent_id in (f.get("parents") or [])] or files[:1]
    if files:
        folder_id = files[0]["id"]
    else:
        body = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
        if parent_id:
            body["parents"] = [parent_id]
        created = service.files().create(
            body=body, fields="id,name,parents").execute()
        folder_id = created["id"]
    _folder_id_cache[cache_key] = folder_id
    return folder_id


def resolve_subfolder_id(service, root_folder_id, relative_path):
    parts = []
    if relative_path:
        rel = Path(relative_path)
        parts = [part for part in rel.parent.parts if part not in ("", ".", "..", "/")]
    folder_id = root_folder_id
    for part in parts:
        folder_id = _find_or_create_folder(service, part, parent_id=folder_id)
    return folder_id


def resolve_folder_id(service, folder=None):
    value = folder if folder is not None else drive_settings.load_settings().get("drive_folder")
    value = (value or "").strip()
    if not value:
        return os.environ.get("GDRIVE_FOLDER_ID", "") or None
    if looks_like_folder_id(value):
        return _validate_folder_id(service, value)
    return _find_or_create_folder(service, value)


def effective_destination(folder=None, account=None):
    settings = drive_settings.load_settings()
    name = resolve_account(account)
    value = folder if folder is not None else settings.get("drive_folder")
    value = (value or "").strip()
    source = "override" if folder is not None else ("settings" if value else "env")
    if not value:
        value = os.environ.get("GDRIVE_FOLDER_ID", "")
    return {
        "account": name,
        "account_email": drive_settings.account_email(name) if name else None,
        "folder": value,
        "folder_source": source if value else "none",
    }


def list_folders(account=None):
    service = get_service(account=account)
    folders = []
    page_token = None
    while True:
        resp = service.files().list(
            q="mimeType = 'application/vnd.google-apps.folder' "
              "and trashed = false",
            fields="nextPageToken, files(id,name)",
            orderBy="name", pageSize=200, pageToken=page_token,
        ).execute()
        folders.extend(
            {"id": f["id"], "name": f.get("name") or ""}
            for f in resp.get("files") or [])
        page_token = resp.get("nextPageToken")
        if not page_token:
            return folders


def create_folder(name, account=None):
    name = (name or "").strip()
    if not name or len(name) > 256 or any(ord(c) < 32 for c in name):
        raise ValueError("invalid folder name")
    service = get_service(account=account)
    folder_id = _find_or_create_folder(service, name)
    return {"id": folder_id, "name": name}


def upload_file(service, path, folder_id=None, relative_path=None):
    name = os.path.basename(path)
    folder_id = resolve_subfolder_id(service, folder_id, relative_path)
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        limit_mb = MAX_FILE_BYTES // (1024 * 1024)
        raise ValueError(f"file exceeds GDRIVE_MAX_FILE_SIZE_MB ({limit_mb} MB)")
    q = f"name = '{name.replace(chr(39), chr(92)+chr(39))}' and trashed = false"
    if folder_id:
        q += f" and '{folder_id}' in parents"
    existing = service.files().list(
        q=q, fields="files(id,name,size,parents,webViewLink)", pageSize=100).execute()
    remotes = existing.get("files") or []
    if folder_id:
        in_folder = [r for r in remotes if folder_id in (r.get("parents") or [])]
        remotes = in_folder or remotes
    for remote in remotes:
        remote_size = remote.get("size")
        if remote_size is not None and int(remote_size) == size:
            print(f"  SKIP (already uploaded): {name}")
            return remote
    if remotes:
        remote = remotes[0]
        remote_size = remote.get("size")
        if remote_size is not None and int(remote_size) != size:
            where = f"{Path(relative_path).parent.as_posix()}/" if relative_path and str(Path(relative_path).parent) != "." else ""
            raise ValueError(
                f"Drive already has a different file named '{where}{name}' "
                f"({remote_size} bytes vs local {size}) — refusing to skip"
            )
        print(f"  SKIP (already uploaded): {name}")
        return remote

    meta = {"name": name}
    if folder_id:
        meta["parents"] = [folder_id]
    media = MediaFileUpload(path, resumable=RESUMABLE_UPLOAD, chunksize=UPLOAD_CHUNK_BYTES)
    r = service.files().create(
        body=meta, media_body=media, fields="id, name, webViewLink, size"
    ).execute()
    stored_size = r.get("size")
    if stored_size is not None and int(stored_size) != size:
        raise ValueError(
            f"upload size mismatch for '{name}': local {size} bytes, "
            f"Drive stored {stored_size} bytes"
        )
    return r


def upload_to_nagato(path, folder=None, account=None, relative_path=None):
    try:
        service = get_service(account=account)
        folder_id = resolve_folder_id(service, folder)
        if not folder_id:
            return False, (
                "no Drive destination configured — set a default folder in "
                "Settings or GDRIVE_FOLDER_ID; auto-upload disabled"
            )
        r = upload_file(service, path, folder_id, relative_path=relative_path)
        return True, r
    except Exception as e:
        return False, str(e)


def iter_completed_media(paths):
    seen_paths = set()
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
        if key in seen_paths:
            continue
        seen_paths.add(key)
        yield resolved


def upload_completed_files(paths, uploader=None, folder=None, account=None, base_dir=None):
    if uploader is None:
        uploader = lambda p, rel=None: upload_to_nagato(
            p, folder=folder, account=account, relative_path=rel)
    base = Path(base_dir).resolve() if base_dir else None
    positional = [param for param in inspect.signature(uploader).parameters.values()
                  if param.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                    inspect.Parameter.VAR_POSITIONAL)]
    accepts_relative = len(positional) > 1 or any(
        param.kind == inspect.Parameter.VAR_POSITIONAL for param in positional)
    uploaded = []
    errors = []
    for target in iter_completed_media(paths):
        relative_path = Path(target.name)
        if base is not None:
            try:
                relative_path = target.relative_to(base)
            except ValueError:
                relative_path = Path(target.name)
        try:
            if accepts_relative:
                ok, result = uploader(str(target), relative_path)
            else:
                ok, result = uploader(str(target))
            if ok:
                try:
                    size = target.stat().st_size
                except OSError:
                    size = None
                uploaded.append({
                    "id": result.get("id"),
                    "name": result.get("name") or target.name,
                    "relative_path": relative_path.as_posix(),
                    "link": result.get("webViewLink"),
                    "path": str(target),
                    "size": size,
                })
            else:
                errors.append(f"{relative_path.as_posix()}: {str(result)[:160]}")
        except Exception as exc:
            errors.append(f"{relative_path.as_posix()}: {str(exc)[:160]}")
    return uploaded, errors


def add_account(name):
    name = drive_settings.validate_account_name(name)
    if name == drive_settings.LOCAL_ACCOUNT:
        raise ValueError(
            "'local' is reserved for a token already on this machine — "
            "pick another name"
        )
    if not os.path.exists(CLIENT_SECRET_PATH):
        raise RuntimeError(
            f"No client secret at {CLIENT_SECRET_PATH} — create a Google "
            "OAuth Desktop-app client, download its JSON there "
            "(or set GDRIVE_CLIENT_SECRET), then retry."
        )
    token_path = drive_settings.account_token_path(name)
    print(f"Signing in for account '{name}'...")
    print(
        "A Google consent page will open (or print a URL). On a headless "
        f"host, forward the callback port first: "
        f"ssh -N -L {OAUTH_PORT}:127.0.0.1:{OAUTH_PORT} user@host"
    )
    flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_PATH, SCOPES)
    creds = flow.run_local_server(port=OAUTH_PORT, host="127.0.0.1")
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.touch(mode=0o600, exist_ok=True)
    token_path.chmod(0o600)
    with token_path.open("w") as token:
        token.write(creds.to_json())
    email = None
    try:
        about = build("drive", "v3", credentials=creds).about().get(
            fields="user(emailAddress,displayName)"
        ).execute()
        email = (about.get("user") or {}).get("emailAddress")
    except Exception:
        pass
    drive_settings.save_account_email(name, email)
    print(f"Saved account '{name}'" + (f" ({email})" if email else "") + f" → {token_path}")
    return name


def _cmd_accounts():
    accounts = drive_settings.list_accounts()
    if not accounts:
        print("No Drive accounts on this machine yet.")
        print("Add your own with: gdrive_upload.py add-account <name>")
        return
    for a in accounts:
        marker = "*" if a["active"] else " "
        label = a["name"] + (f" ({a['email']})" if a["email"] else "")
        print(f"{marker} {label}  [{a['source']}]")
    print("(* = active; choose with: gdrive_upload.py set-account <name>)")


def _cmd_settings():
    settings = drive_settings.load_settings()
    dest = effective_destination()
    print(f"settings file : {drive_settings.settings_path()}")
    print(f"account (set) : {settings.get('drive_account') or '(auto)'}")
    print(f"account (used): {dest['account'] or '(none)'}"
          + (f" ({dest['account_email']})" if dest["account_email"] else ""))
    print(f"folder        : {dest['folder'] or '(not configured)'}"
          f"  [from {dest['folder_source']}]")


def main():
    args = sys.argv[1:]

    if args and args[0] == "accounts":
        _cmd_accounts()
        return
    if args and args[0] == "settings":
        _cmd_settings()
        return
    if args and args[0] == "set-account":
        if len(args) != 2:
            print("usage: gdrive_upload.py set-account <name>")
            sys.exit(1)
        saved = drive_settings.save_settings({"drive_account": args[1]})
        print(f"Active Drive account: {saved['drive_account']}")
        return
    if args and args[0] == "set-folder":
        value = args[1] if len(args) > 1 else ""
        saved = drive_settings.save_settings({"drive_folder": value})
        print(f"Default Drive folder: {saved['drive_folder'] or '(cleared)'}")
        return
    if args and args[0] == "add-account":
        if len(args) != 2:
            print("usage: gdrive_upload.py add-account <name>")
            sys.exit(1)
        try:
            add_account(args[1])
        except Exception as e:
            print(f"FAIL: {e}")
            sys.exit(1)
        return

    if args and args[0] == "upload":
        args = args[1:]
    folder = None
    account = None
    directory = None
    files = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--folder" and i + 1 < len(args):
            folder = args[i + 1]
            i += 2
        elif arg == "--account" and i + 1 < len(args):
            account = args[i + 1]
            i += 2
        elif arg == "--dir" and i + 1 < len(args):
            directory = args[i + 1]
            i += 2
        else:
            files.append(arg)
            i += 1
    if directory:
        video_exts = (".mp4", ".mkv", ".webm", ".mov", ".avi",
                      ".jpg", ".jpeg", ".png", ".webp", ".gif")
        for fp in sorted(Path(directory).rglob("*")):
            if fp.is_file() and fp.suffix.lower() in video_exts:
                files.append(str(fp))

    if not files:
        print("no files to upload")
        sys.exit(1)

    service = get_service(account=account)
    folder_id = resolve_folder_id(service, folder)
    for f in files:
        if not os.path.exists(f):
            print(f"SKIP (missing): {f}")
            continue
        size = os.path.getsize(f)
        print(f"Uploading {os.path.basename(f)} ({size/1e6:.1f} MB)...")
        try:
            rel = Path(f).relative_to(directory) if directory else None
            r = upload_file(service, f, folder_id, relative_path=rel)
            print(f"  OK id={r.get('id')} link={r.get('webViewLink')}")
        except Exception as e:
            print(f"  FAIL: {e}")


if __name__ == "__main__":
    main()
