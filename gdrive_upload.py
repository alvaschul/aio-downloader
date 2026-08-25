"""Google Drive auto-upload for termux-video-tools.

Uploads finished downloads into a Google Drive folder. Configuration comes
from the environment (or a .env-style export) — nothing private is hardcoded:

    GDRIVE_FOLDER_ID   - destination folder id (required for uploads)
    GOOGLE_TOKEN_PATH  - path to the OAuth token JSON
                         (default: /root/.hermes/google_token.json)

Idempotent: skips files already present in the target folder.
"""
import os
import sys

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

# Upload destination: configured via env, no hardcoded private IDs.
DRIVE_FOLDER_ID = os.environ.get("GDRIVE_FOLDER_ID", "")
TOKEN_PATH = os.environ.get("GOOGLE_TOKEN_PATH", "/root/.hermes/google_token.json")
CLIENT_SECRET_PATH = os.environ.get(
    "GDRIVE_CLIENT_SECRET", os.path.join(os.path.dirname(os.path.abspath(__file__)), "client_secret.json")
)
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
            creds = flow.run_local_server(port=0)
        with open(TOKEN_PATH, "w") as token:
            token.write(creds.to_json())
    return build("drive", "v3", credentials=creds)


def upload_file(service, path, folder_id=None):
    name = os.path.basename(path)
    # idempotent: skip if a file with this name already exists in the target folder
    q = f"name = '{name.replace(chr(39), chr(92)+chr(39))}' and trashed = false"
    if folder_id:
        q += f" and '{folder_id}' in parents"
    existing = service.files().list(q=q, fields="files(id,name)", pageSize=1).execute()
    if existing.get("files"):
        print(f"  SKIP (already uploaded): {name}")
        return existing["files"][0]

    meta = {"name": name}
    if folder_id:
        meta["parents"] = [folder_id]
    # Simple upload (no resumable) — avoids the next_chunk() hang on this VPS.
    # Drive allows simple uploads up to 5GB; our files are well under that.
    media = MediaFileUpload(path, resumable=False)
    r = service.files().create(
        body=meta, media_body=media, fields="id, name, webViewLink, size"
    ).execute()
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
