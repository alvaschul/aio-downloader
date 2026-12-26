import base64
import gzip
import http.client
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen

from ..base import BaseExtractor, ExtractorInfo
from ._videq import supported_host

logger = logging.getLogger(__name__)

API_BASE = "https://api.qckenacio.to"
PAGE_ORIGIN = "https://www.cinestreamxzsh.com"
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
)

_AES_KEY = b"CMrhmcd9oFUjWBBleiMfS0BiBfupaVsG"
_AES_IV = b"2Xk4dLo38c9Z2Q2a"

_PAGE_SIZE = 50
_CHUNK = 256 * 1024
_FILE_TIMEOUT = 900
_MAX_DEPTH = 10
_NO_CAP_MAX_FILES = 200
_NO_CAP_MAX_BYTES = 10 * 1024 ** 3
_INFO_MAX_ENTRIES = 100
_PICKER_PAGE_SIZE = 200
_SELECTION_MAX_FILES = 500
_SELECTION_MAX_BYTES = 15 * 1024 ** 3


def _gf_mul(a: int, b: int) -> int:
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1) & 0xFF
        b >>= 1
    return result


def _build_sboxes() -> Tuple[List[int], List[int]]:
    def gf_pow(a: int, e: int) -> int:
        result = 1
        while e:
            if e & 1:
                result = _gf_mul(result, a)
            a = _gf_mul(a, a)
            e >>= 1
        return result

    sbox = [0] * 256
    inv_sbox = [0] * 256
    for i in range(256):
        inv = 0 if i == 0 else gf_pow(i, 254)
        s = inv
        for shift in (1, 2, 3, 4):
            s ^= ((inv << shift) | (inv >> (8 - shift))) & 0xFF
        s = (s ^ 0x63) & 0xFF
        sbox[i] = s
        inv_sbox[s] = i
    return sbox, inv_sbox


_SBOX, _INV_SBOX = _build_sboxes()
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36,
         0x6C, 0xD8, 0xAB, 0x4D]


def _expand_key(key: bytes) -> List[bytes]:
    nk = len(key) // 4
    nr = nk + 6
    words = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        temp = list(words[i - 1])
        if i % nk == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= _RCON[i // nk - 1]
        elif nk > 6 and i % nk == 4:
            temp = [_SBOX[b] for b in temp]
        words.append([words[i - nk][j] ^ temp[j] for j in range(4)])
    return [
        bytes(b for word in words[4 * r:4 * r + 4] for b in word)
        for r in range(nr + 1)
    ]


def _decrypt_block(block: bytes, round_keys: List[bytes]) -> bytes:
    state = [[block[r + 4 * c] for c in range(4)] for r in range(4)]
    nr = len(round_keys) - 1

    def add_round_key(rnd: int) -> None:
        rk = round_keys[rnd]
        for c in range(4):
            for r in range(4):
                state[r][c] ^= rk[r + 4 * c]

    def inv_shift_rows() -> None:
        for r in range(1, 4):
            state[r] = state[r][-r:] + state[r][:-r]

    def inv_sub_bytes() -> None:
        for r in range(4):
            for c in range(4):
                state[r][c] = _INV_SBOX[state[r][c]]

    def inv_mix_columns() -> None:
        for c in range(4):
            col = [state[r][c] for r in range(4)]
            state[0][c] = (_gf_mul(col[0], 14) ^ _gf_mul(col[1], 11)
                           ^ _gf_mul(col[2], 13) ^ _gf_mul(col[3], 9))
            state[1][c] = (_gf_mul(col[0], 9) ^ _gf_mul(col[1], 14)
                           ^ _gf_mul(col[2], 11) ^ _gf_mul(col[3], 13))
            state[2][c] = (_gf_mul(col[0], 13) ^ _gf_mul(col[1], 9)
                           ^ _gf_mul(col[2], 14) ^ _gf_mul(col[3], 11))
            state[3][c] = (_gf_mul(col[0], 11) ^ _gf_mul(col[1], 13)
                           ^ _gf_mul(col[2], 9) ^ _gf_mul(col[3], 14))

    add_round_key(nr)
    for rnd in range(nr - 1, 0, -1):
        inv_shift_rows()
        inv_sub_bytes()
        add_round_key(rnd)
        inv_mix_columns()
    inv_shift_rows()
    inv_sub_bytes()
    add_round_key(0)
    return bytes(state[r][c] for c in range(4) for r in range(4))


def aes_cbc_decrypt(ciphertext: bytes, key: bytes, iv: bytes) -> bytes:
    if not ciphertext or len(ciphertext) % 16:
        raise ValueError("ciphertext is not a whole number of AES blocks")
    round_keys = _expand_key(key)
    out = bytearray()
    prev = iv
    for off in range(0, len(ciphertext), 16):
        block = ciphertext[off:off + 16]
        plain = _decrypt_block(block, round_keys)
        out.extend(p ^ q for p, q in zip(plain, prev))
        prev = block
    pad = out[-1]
    if pad < 1 or pad > 16 or out[-pad:] != bytes([pad]) * pad:
        raise ValueError("invalid PKCS7 padding")
    return bytes(out[:-pad])


def decrypt_download_url(payload: str) -> str:
    text = (payload or "").strip().strip('"')
    if text.startswith("{"):
        try:
            data = json.loads(text)
            text = str(data.get("data") or "").strip()
        except (ValueError, AttributeError):
            pass
    ciphertext = base64.b64decode(text, validate=False)
    return aes_cbc_decrypt(ciphertext, _AES_KEY, _AES_IV).decode("utf-8")


def parse_link(url: str) -> Dict[str, str]:
    parsed = urlparse(url)
    params: Dict[str, str] = {}
    for source in (parsed.query, parsed.fragment):
        query = source.split("?", 1)[1] if "?" in source else source
        for key, values in parse_qs(query).items():
            if values:
                params.setdefault(key.lower(), values[0])
    link_id = params.get("linkid") or params.get("link_id") or ""
    if not link_id:
        fragment = unquote(parsed.fragment or "").strip("/")
        if fragment.isdigit():
            link_id = fragment
    return {
        "link_id": link_id,
        "dir_id": params.get("dir_id") or params.get("dirid") or "",
        "file_id": params.get("file_id") or params.get("fileid") or "",
    }


def _api_post(path: str, payload: Dict[str, Any], timeout: int = 30) -> str:
    request = Request(
        API_BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Origin": PAGE_ORIGIN,
            "Referer": PAGE_ORIGIN + "/",
            "Accept-Encoding": "gzip",
        },
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        body = response.read()
        if (response.headers.get("Content-Encoding") or "").lower() == "gzip":
            body = gzip.decompress(body)
        return body.decode("utf-8", "replace")


def _iter_listing(link_id: str, dir_id: str, state: Dict[str, str],
                  page_size: int = _PAGE_SIZE):
    page = 1
    while True:
        payload = {
            "uid": "",
            "dir_id": dir_id if len(dir_id) > 8 else "",
            "link_id": link_id,
            "open_link": True,
            "page_size": page_size,
            "current_page": page,
        }
        for attempt in range(3):
            try:
                body = _api_post("/v1/h5_open_data", payload)
                break
            except (URLError, ConnectionError, TimeoutError,
                    http.client.HTTPException):
                if attempt == 2:
                    raise
                time.sleep(0.4 * (attempt + 1))
        data = json.loads(body)
        if isinstance(data, dict) and data.get("code") not in (None, 200):
            raise RuntimeError(
                f"share listing failed: {data.get('msg') or data.get('code')}")
        user = data.get("user") or {}
        if user.get("id"):
            state["uid"] = str(user["id"])
        block = data.get("block_config") or {}
        if block.get("regional_ip_block"):
            state["regional_blocked"] = ",".join(
                str(c) for c in block.get("regional_blocked") or [])
            state["country"] = str(data.get("country") or "")
        batch = data.get("files") or []
        if not batch and page == 1 and not dir_id:
            for delay in (1.0, 3.0):
                time.sleep(delay)
                data = json.loads(_api_post("/v1/h5_open_data", payload))
                batch = data.get("files") or []
                if batch:
                    user = data.get("user") or {}
                    if user.get("id"):
                        state["uid"] = str(user["id"])
                    break
        yield from batch
        if len(batch) < page_size:
            return
        page += 1


def list_share_files(link_id: str, dir_id: str = "",
                     page_size: int = _PAGE_SIZE
                     ) -> Tuple[str, List[Dict[str, Any]]]:
    state = {"uid": ""}
    files = list(_iter_listing(link_id, dir_id, state, page_size=page_size))
    return state["uid"], files


def list_picker_entries(url: str, dir_id: Optional[str] = None
                        ) -> Dict[str, Any]:
    link = parse_link(url)
    if not link["link_id"]:
        raise ValueError("cinestreamxzsh link is missing its linkid parameter")
    current_dir = link["dir_id"] if dir_id is None else str(dir_id or "")
    _uid, raw_entries = list_share_files(
        link["link_id"], current_dir, page_size=_PICKER_PAGE_SIZE)
    entries: List[Dict[str, Any]] = []
    direct_files = 0
    direct_folders = 0
    direct_bytes = 0
    for entry in raw_entries:
        meta = entry.get("file_meta") or {}
        entry_type = str(meta.get("type") or "").upper()
        if entry_type not in ("FILE", "DIRECTORY"):
            continue
        is_dir = entry_type == "DIRECTORY"
        size = None if is_dir else int(meta.get("size") or 0)
        if is_dir:
            direct_folders += 1
        else:
            direct_files += 1
            direct_bytes += size or 0
        thumbnail = meta.get("thumbnail")
        if not isinstance(thumbnail, str) or not thumbnail.startswith(
                ("https://", "http://")):
            thumbnail = None
        duration = meta.get("duration")
        entries.append({
            "id": str(entry.get("id") or ""),
            "type": "dir" if is_dir else "file",
            "name": str(meta.get("display_name") or entry.get("id") or ""),
            "size": size,
            "extension": None if is_dir else meta.get("extension"),
            "thumbnail": thumbnail,
            "duration": (int(duration) if isinstance(duration, (int, float))
                         and duration > 0 else None),
            "file_count": None,
        })
    return {
        "extractor": "cinestreamxzsh",
        "link_id": link["link_id"],
        "dir_id": current_dir,
        "is_root": not current_dir,
        "entries": entries,
        "direct_file_count": direct_files,
        "direct_folder_count": direct_folders,
        "direct_total_bytes": direct_bytes,
        "has_subfolders": direct_folders > 0,
    }


class ShareTooLargeError(RuntimeError):
    pass


def collect_share_files(link_id: str, dir_id: str = "",
                        cap: Optional[int] = None,
                        max_files: Optional[int] = None,
                        max_bytes: Optional[int] = None,
                        initial_folder: str = "",
                        limit_message: Optional[str] = None
                        ) -> Tuple[str, List[Dict[str, Any]], bool]:
    state = {"uid": ""}
    entries: List[Dict[str, Any]] = []
    visited = {dir_id} if dir_id else set()
    recursed = False
    total_bytes = 0
    stack = [(_iter_listing(link_id, dir_id, state), initial_folder, 0)]
    while stack:
        iterator, folder, depth = stack[-1]
        try:
            entry = next(iterator)
        except StopIteration:
            stack.pop()
            continue
        meta = entry.get("file_meta") or {}
        if meta.get("type") == "FILE":
            annotated = dict(entry)
            annotated["_folder"] = folder
            entries.append(annotated)
            total_bytes += int(meta.get("size") or 0)
            if cap and len(entries) >= cap:
                return state["uid"], entries, True
            if max_files is not None or max_bytes is not None:
                if (max_files is not None and len(entries) > max_files) or \
                        (max_bytes is not None
                         and total_bytes > max_bytes):
                    raise ShareTooLargeError(limit_message or (
                        "cinestreamxzsh selection is too large — "
                        "split it into smaller selections"))
            elif recursed and not cap and (
                    len(entries) > _NO_CAP_MAX_FILES
                    or total_bytes > _NO_CAP_MAX_BYTES):
                raise ShareTooLargeError(
                    "cinestreamxzsh share contains folders with "
                    f"{len(entries)}+ files "
                    f"({total_bytes / 1024 ** 3:.1f} GB and counting) — "
                    "too large to grab whole; set a Playlist cap "
                    "(items max), or paste a link to a specific "
                    "folder/file")
        elif meta.get("type") == "DIRECTORY":
            folder_id = str(entry.get("id") or "")
            if folder_id and folder_id not in visited \
                    and depth < _MAX_DEPTH:
                visited.add(folder_id)
                recursed = True
                stack.append((
                    _iter_listing(link_id, folder_id, state),
                    str(meta.get("display_name") or folder_id),
                    depth + 1,
                ))
    return state["uid"], entries, False


def normalize_selection(selection: Any) -> Dict[str, List[Dict[str, str]]]:
    if selection is None:
        return {"dirs": [], "files": []}
    if not isinstance(selection, dict):
        raise ValueError("selection must be an object with dirs/files lists")
    normalized: Dict[str, List[Dict[str, str]]] = {"dirs": [], "files": []}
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
            if not item_id or len(item_id) > 128 or \
                    not re.fullmatch(r"[A-Za-z0-9._-]+", item_id):
                raise ValueError(f"selection.{kind} contains an invalid id")
            if item_id in seen:
                continue
            seen.add(item_id)
            entry = {"id": item_id}
            if kind == "dirs":
                entry["name"] = str(item.get("name") or "")[:200]
            else:
                parent = str(item.get("parent_dir_id") or "").strip()
                if parent and (len(parent) > 128 or
                               not re.fullmatch(r"[A-Za-z0-9._-]+", parent)):
                    raise ValueError("selection.files contains an invalid parent_dir_id")
                entry["parent_dir_id"] = parent
                entry["folder"] = str(item.get("folder") or "")[:200]
            normalized[kind].append(entry)
    return normalized


def _selection_limit_message() -> str:
    return (
        "selected cinestreamxzsh items exceed the safety limit "
        f"({_SELECTION_MAX_FILES} files / "
        f"{_SELECTION_MAX_BYTES / 1024 ** 3:.0f} GiB) — "
        "split the selection into smaller batches")


def collect_selected_files(link_id: str, selection: Any
                           ) -> Tuple[str, List[Dict[str, Any]]]:
    selected = normalize_selection(selection)
    if not selected["dirs"] and not selected["files"]:
        raise ValueError("selection is empty")
    uid = ""
    entries: List[Dict[str, Any]] = []
    by_id = set()
    total_bytes = 0

    def add(entry: Dict[str, Any]) -> None:
        nonlocal total_bytes
        file_id = str(entry.get("id") or "")
        if not file_id or file_id in by_id:
            return
        size = int((entry.get("file_meta") or {}).get("size") or 0)
        if len(entries) + 1 > _SELECTION_MAX_FILES or \
                total_bytes + size > _SELECTION_MAX_BYTES:
            raise ShareTooLargeError(_selection_limit_message())
        by_id.add(file_id)
        entries.append(entry)
        total_bytes += size

    for folder in selected["dirs"]:
        folder_uid, folder_entries, _truncated = collect_share_files(
            link_id, folder["id"],
            max_files=_SELECTION_MAX_FILES - len(entries),
            max_bytes=_SELECTION_MAX_BYTES - total_bytes,
            initial_folder=folder.get("name") or "",
            limit_message=_selection_limit_message())
        uid = uid or folder_uid
        for entry in folder_entries:
            add(entry)

    files_by_parent: Dict[str, List[Dict[str, str]]] = {}
    for item in selected["files"]:
        if item["id"] not in by_id:
            files_by_parent.setdefault(item["parent_dir_id"], []).append(item)
    for parent_dir_id, items in files_by_parent.items():
        parent_uid, listing = list_share_files(
            link_id, parent_dir_id, page_size=_PICKER_PAGE_SIZE)
        uid = uid or parent_uid
        listed = {str(e.get("id") or ""): e for e in listing
                  if (e.get("file_meta") or {}).get("type") == "FILE"}
        for item in items:
            entry = listed.get(item["id"])
            if entry is None:
                raise ValueError(
                    "a selected file is no longer in this share "
                    f"({item['id']}) — Detect again and re-pick")
            annotated = dict(entry)
            annotated["_folder"] = item.get("folder") or ""
            add(annotated)
    return uid, entries


def resolve_direct_url(uid: str, file_id: str) -> str:
    body = _api_post("/v1/h5/download_file_url",
                     {"uid": uid, "file_id": file_id})
    url = decrypt_download_url(body)
    if not url.startswith(("http://", "https://")):
        raise RuntimeError("download endpoint returned no usable URL")
    return url


def _safe_name(display_name: str, file_id: str) -> str:
    name = os.path.basename(unquote(display_name or "").strip())
    name = re.sub(r"[\x00-\x1f/\\]", "_", name).strip(" .")
    return name or f"{file_id}.mp4"


def _format_speed(bytes_per_sec: float) -> str:
    for unit in ("B/s", "KiB/s", "MiB/s", "GiB/s"):
        if bytes_per_sec < 1024 or unit == "GiB/s":
            return f"{bytes_per_sec:.2f}{unit}"
        bytes_per_sec /= 1024
    return f"{bytes_per_sec:.2f}GiB/s"


def download_share(url: str, outdir: str, progress_cb=None,
                   playlist_cap: Optional[int] = None,
                   selection: Any = None, ledger=None,
                   force: bool = False,
                   report: Optional[Dict[str, Any]] = None
                   ) -> Tuple[bool, str]:
    link = parse_link(url)
    if not link["link_id"]:
        return False, "cinestreamxzsh link is missing its linkid parameter"
    cap = int(playlist_cap) if playlist_cap else None
    truncated = False
    try:
        normalized = normalize_selection(selection) if selection else None
        if normalized and (normalized["dirs"] or normalized["files"]):
            uid, entries = collect_selected_files(
                link["link_id"], normalized)
        elif link["file_id"]:
            state = {"uid": ""}
            entries = []
            for seen, entry in enumerate(
                    _iter_listing(link["link_id"], link["dir_id"], state)):
                if entry.get("id") == link["file_id"]:
                    entries = [entry]
                    break
                if seen >= _PAGE_SIZE:
                    break
                entries.append(entry)
            uid = state["uid"]
            entries = [e for e in entries
                       if e.get("id") == link["file_id"]]
            if not entries:
                entries = [{"id": link["file_id"], "file_meta": {}}]
        else:
            uid, entries, truncated = collect_share_files(
                link["link_id"], link["dir_id"], cap=cap)
    except ShareTooLargeError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"cinestreamxzsh share listing failed: {exc}"

    if not entries:
        return False, ("cinestreamxzsh share listing came back empty — "
                       "link may be expired, region-blocked for this "
                       "server, or temporarily unavailable; retry later "
                       "or use Detect to check the share")

    os.makedirs(outdir, exist_ok=True)
    total = sum(int((f.get("file_meta") or {}).get("size") or 0)
                for f in entries) or None
    downloaded_all = 0
    started = time.monotonic()
    names: List[str] = []
    skipped: List[Dict[str, Any]] = []
    used_names = set()
    if report is not None:
        report.setdefault("files", [])
        report.setdefault("skipped", [])

    for entry in entries:
        file_id = str(entry.get("id") or "")
        meta = entry.get("file_meta") or {}
        name = _safe_name(meta.get("display_name") or "", file_id)
        if name in used_names:
            folder = _safe_name(entry.get("_folder") or "", "")
            candidate = f"{folder} - {name}" if folder else name
            suffix = 2
            while candidate in used_names:
                stem, dot, ext = name.rpartition(".")
                candidate = (f"{stem} ({suffix}).{ext}" if dot
                             else f"{name} ({suffix})")
                suffix += 1
            name = candidate
        used_names.add(name)
        dest = os.path.join(outdir, name)
        expected = int(meta.get("size") or 0)
        source_key = f"cinestreamxzsh:{link['link_id']}:{file_id}"
        if ledger is not None and not force:
            original = _safe_name(meta.get("display_name") or "", file_id)
            known = ledger.lookup(source_key=source_key, name=name,
                                  size=expected or None)
            if known is None and original != name:
                known = ledger.lookup(name=original,
                                      size=expected or None)
            if known is not None:
                skipped.append({"name": name, "size": expected,
                                "source_key": source_key})
                if report is not None:
                    report["skipped"].append(skipped[-1])
                downloaded_all += expected
                if progress_cb:
                    progress_cb(
                        (downloaded_all * 100.0 / total) if total else 100.0,
                        f"{len(names) + len(skipped)}/{len(entries)} file(s)",
                        None, downloaded_all, total or downloaded_all)
                continue
        if expected and os.path.isfile(dest) \
                and os.path.getsize(dest) == expected:
            downloaded_all += expected
            names.append(name)
            if report is not None:
                report["files"].append(
                    {"name": name, "path": dest, "size": expected,
                     "source_key": source_key})
            if progress_cb:
                progress_cb(
                    (downloaded_all * 100.0 / total) if total else 100.0,
                    f"{len(names)}/{len(entries)} file(s)",
                    None, downloaded_all, total or downloaded_all)
            continue
        try:
            direct_url = resolve_direct_url(uid, file_id)
        except Exception as exc:
            return False, f"cinestreamxzsh resolve failed for {name}: {exc}"
        request = Request(direct_url, headers={"User-Agent": USER_AGENT})
        downloaded = 0
        file_started = time.monotonic()
        last_cb = 0.0
        try:
            with urlopen(request, timeout=30) as response:
                length = response.headers.get("Content-Length")
                file_total = int(length) if length and length.isdigit() else None
                with open(dest, "wb") as fh:
                    while True:
                        if time.monotonic() - file_started > _FILE_TIMEOUT:
                            fh.close()
                            os.remove(dest)
                            return False, (f"cinestreamxzsh download failed: "
                                           f"{name} timed out after "
                                           f"{_FILE_TIMEOUT} seconds")
                        chunk = response.read(_CHUNK)
                        if not chunk:
                            break
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if progress_cb:
                            now = time.monotonic()
                            if now - last_cb >= 0.25:
                                last_cb = now
                                elapsed = max(now - started, 0.001)
                                done = downloaded_all + downloaded
                                pct = (done * 100.0 / total) if total else None
                                progress_cb(
                                    pct,
                                    _format_speed(done / elapsed),
                                    None,
                                    done,
                                    total,
                                )
        except InterruptedError:
            try:
                os.remove(dest)
            except OSError:
                pass
            return False, "cancelled"
        except HTTPError as exc:
            try:
                os.remove(dest)
            except OSError:
                pass
            return False, f"cinestreamxzsh download failed: {name} HTTP {exc.code}"
        except (URLError, OSError) as exc:
            try:
                os.remove(dest)
            except OSError:
                pass
            return False, f"cinestreamxzsh download failed: {name}: {exc}"
        if file_total is not None and downloaded != file_total:
            try:
                os.remove(dest)
            except OSError:
                pass
            return False, (f"cinestreamxzsh download failed: {name} "
                           "incomplete transfer (size mismatch)")
        downloaded_all += downloaded
        names.append(name)
        if report is not None:
            report["files"].append(
                {"name": name, "path": dest, "size": downloaded,
                 "source_key": source_key})
        if progress_cb:
            progress_cb(
                (downloaded_all * 100.0 / total) if total else 100.0,
                f"{len(names)}/{len(entries)} file(s)",
                None,
                downloaded_all,
                total or downloaded_all,
            )

    if progress_cb:
        progress_cb(100.0, "downloaded", None,
                    downloaded_all, total or downloaded_all)
    note = (f" (playlist cap {cap} reached — share has more)"
            if truncated else "")
    skip_note = (f" · {len(skipped)} skipped — already in Drive"
                 if skipped else "")
    if not names and skipped:
        return True, (f"{len(skipped)} skipped — already in Drive "
                      "(nothing new to download)")
    if len(names) == 1:
        return True, f"downloaded {names[0]}{note}{skip_note}"
    return True, (f"downloaded {len(names)} files: "
                  f"{', '.join(names)}{note}{skip_note}")


class CinestreamxzshExtractor(BaseExtractor):
    info = ExtractorInfo(
        name="cinestreamxzsh",
        domains=["cinestreamxzsh.com"],
        supports_playlists=True,
        description="cinestreamxzsh.com share-link resolver "
                    "(iPlayer-style H5 file shares)",
    )

    def can_extract(self, url: str) -> bool:
        if not supported_host(url, ("cinestreamxzsh.com",)):
            return False
        return bool(parse_link(url)["link_id"])

    def extract_info(self, url: str, cookies_path: Optional[str] = None,
                     **kwargs) -> Dict[str, Any]:
        try:
            link = parse_link(url)
            if not link["link_id"]:
                raise RuntimeError("link is missing its linkid parameter")
            _uid, files, truncated = collect_share_files(
                link["link_id"], link["dir_id"], cap=_INFO_MAX_ENTRIES)
            entries = []
            for f in files:
                meta = f.get("file_meta") or {}
                entries.append({
                    "id": f.get("id"),
                    "title": meta.get("display_name"),
                    "ext": meta.get("extension"),
                    "filesize": meta.get("size"),
                    "thumbnail": (meta.get("thumbnail")
                                  if isinstance(meta.get("thumbnail"), str)
                                  and meta["thumbnail"].startswith(
                                      ("https://", "http://")) else None),
                    "folder": f.get("_folder") or None,
                })
            return {
                "url": url,
                "title": (entries[0]["title"] if len(entries) == 1
                          else f"cinestreamxzsh share "
                               f"({'first ' if truncated else ''}"
                               f"{len(entries)} files"
                               f"{', more inside' if truncated else ''})"),
                "extractor": self.info.name,
                "is_playlist": len(entries) > 1,
                "entries": entries,
                "formats": [{"format_id": "direct",
                             "ext": (entries[0]["ext"] if entries else "mp4")}],
            }
        except Exception as exc:
            return {"error": str(exc), "extractor": self.info.name}

    def list_picker(self, url: str,
                    dir_id: Optional[str] = None) -> Dict[str, Any]:
        return list_picker_entries(url, dir_id=dir_id)

    def download(self, url: str, outdir: str, fmt: str = "best",
                 cookies_path=None, **kwargs):
        return download_share(url, outdir, kwargs.get("progress_cb"),
                              playlist_cap=kwargs.get("playlist_cap"),
                              selection=kwargs.get("selection"),
                              ledger=kwargs.get("ledger"),
                              force=bool(kwargs.get("force")),
                              report=kwargs.get("report"))
