#!/usr/bin/env python3
"""
Upload local video files to Google Drive using the existing OAuth token at
/root/.hermes/google_token.json (has the Drive scope).

Usage:
  gdrive_upload.py <file1> [file2 ...]
  gdrive_upload.py --dir /root/downloads

Uploads each file to the Drive root (or a configurable folder). Prints the
resulting file id + web link.
"""
import os
import sys
import json
import httplib2

from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from google.oauth2.credentials import Credentials

TOKEN_PATH = "/root/.hermes/google_token.json"
# Upload destination: the "Nagato Uploads" Drive folder.
DRIVE_FOLDER_ID = "1z9qNiWwaU7aAugwpo3mU9t2bkRHsZ9Wu"  # "Nagato Uploads"


def get_service():
    import google.auth.transport.requests as gtr
    creds = Credentials.from_authorized_user_file(TOKEN_PATH)
    if creds.expired:
        creds.refresh(gtr.Request())
    service = build("drive", "v3", credentials=creds, cache_discovery=False)
    return service


def upload_file(service, path, folder_id=None):
    name = os.path.basename(path)
    # idempotent: skip if a file with this name already exists in the target folder
    q = f"name = '{name.replace(chr(39), chr(92)+chr(39))}' and trashed = false"
    if folder_id:
        q += f" and '{folder_id}' in parents"
    existing = service.files().list(q=q, fields="files(id,name)", pageSize=1).execute()
    if existing.get("files"):
        print(f"  SKIP (already in Nagato Uploads): {name}")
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
    Upload a single file into the Nagato Uploads Drive folder.
    Returns (True, {id, name, webViewLink}) on success,
            (False, error_string) on failure.
    Idempotent: skips if a file with the same name already exists there.
    """
    try:
        service = get_service()
        r = upload_file(service, path, DRIVE_FOLDER_ID)
        return True, r
    except Exception as e:
        return False, str(e)


def main():
    args = sys.argv[1:]
    files = []
    if args and args[0] == "--dir":
        d = args[1]
        for fn in sorted(os.listdir(d)):
            if fn.lower().endswith((".mp4", ".mkv", ".webm", ".mov", ".avi")):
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
            print(f"  FAIL {f}: {e}")


if __name__ == "__main__":
    main()
