"""cinestreamxzsh.com extractor.

cinestreamxzsh is one of the mirror domains for an iPlayer-style
file-share H5 page (the same backend also serves hugeboxfly.com and
friends).  A share link looks like::

    https://www.cinestreamxzsh.com/?linkid=<link_id>
    https://www.cinestreamxzsh.com/h5?linkid=<link_id>&dir_id=<dir_id>

The page itself is a Vue SPA shell — yt-dlp's generic extractor sees
no media in it — but everything the page does goes through a public
JSON API at ``api.qckenacio.to``:

* ``POST /v1/h5_open_data`` with ``{uid:"", dir_id, link_id,
  open_link:true, page_size, current_page}`` returns the share's
  owner (``user.id``) and its file listing (``files[]``, each with
  ``id`` and ``file_meta{display_name,size,type,...}``).
* ``POST /v1/h5/download_file_url`` with ``{uid, file_id}`` returns
  the direct file URL as base64 AES-256-CBC ciphertext (PKCS7),
  key/IV hardcoded in the site's own JS bundle.  The decrypted URL
  is a plain CDN MP4 (range requests work, no Referer/cookies).

Note the apex domain has no DNS A record; the site lives on ``www``.
Both hosts are matched so a pasted apex link still routes here (the
API calls do not depend on the page host at all).

A share can hold several files (and folders).  This extractor
downloads every FILE entry in the listing, recursing into folders
depth-first (some shares — e.g. linkId 2125624156862181377 — have
*only* folders at the root: 1,276 of them, files nested inside).
``playlist_cap`` bounds how many files are taken and stops the
folder walk as soon as the cap is met.  Without a cap, a recursed
share that turns out to be catalog-sized (more than
``_NO_CAP_MAX_FILES`` files or ``_NO_CAP_MAX_BYTES`` bytes) is
refused with a truthful message instead of filling the disk; set a
Playlist cap, or pass a link with ``dir_id`` to target one folder's
contents, or ``file_id`` to take a single file.
"""

import base64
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

# Hardcoded in the site's JS bundle (play-page chunk): the download
# URL endpoint answers AES-256-CBC/PKCS7 ciphertext under this key/IV.
_AES_KEY = b"CMrhmcd9oFUjWBBleiMfS0BiBfupaVsG"
_AES_IV = b"2Xk4dLo38c9Z2Q2a"

_PAGE_SIZE = 50
_CHUNK = 256 * 1024
_FILE_TIMEOUT = 900
_MAX_DEPTH = 10
# No-cap safety guard for recursed shares: a root link can point at a
# whole catalog (1,276 folders / likely hundreds of GB), which must
# not be grabbed wholesale onto the server disk by accident.
_NO_CAP_MAX_FILES = 200
_NO_CAP_MAX_BYTES = 10 * 1024 ** 3
# extract_info (Detect) only samples the share; never walk it all.
_INFO_MAX_ENTRIES = 100


# ---------------------------------------------------------------------------
# Minimal AES (decrypt only) — avoids a new dependency for one endpoint.
# S-boxes are generated from the GF(2^8) definition instead of embedding
# 512 table entries.
# ---------------------------------------------------------------------------

def _gf_mul(a: int, b: int) -> int:
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1) & 0xFF
        b >>= 1
    return result


def _build_sboxes() -> Tuple[List[int], List[int]]:
    # Multiplicative inverse in GF(2^8) via exponentiation (a^254).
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
    """AES key expansion; returns the round keys (16 bytes each)."""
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
    # State is column-major: state[r][c] = block[r + 4c].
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
    """AES-CBC decrypt with PKCS7 unpadding."""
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
    """Decrypt a download_file_url response body to the direct URL."""
    text = (payload or "").strip().strip('"')
    # Tolerate a JSON envelope ({"data": "<base64>"}) as well as the
    # bare base64 string the endpoint currently returns.
    if text.startswith("{"):
        try:
            data = json.loads(text)
            text = str(data.get("data") or "").strip()
        except (ValueError, AttributeError):
            pass
    ciphertext = base64.b64decode(text, validate=False)
    return aes_cbc_decrypt(ciphertext, _AES_KEY, _AES_IV).decode("utf-8")


# ---------------------------------------------------------------------------
# Link parsing + API
# ---------------------------------------------------------------------------

def parse_link(url: str) -> Dict[str, str]:
    """Extract link_id / dir_id / file_id from a share URL.

    The site reads ``linkid`` from the query (case-insensitively) and
    also accepts it in the hash; deep links use ``link_id``.  Params
    may sit in the query string or after ``#/play?...``.
    """
    parsed = urlparse(url)
    params: Dict[str, str] = {}
    for source in (parsed.query, parsed.fragment):
        query = source.split("?", 1)[1] if "?" in source else source
        for key, values in parse_qs(query).items():
            if values:
                params.setdefault(key.lower(), values[0])
    link_id = params.get("linkid") or params.get("link_id") or ""
    if not link_id:
        # Hash-only form: https://www.cinestreamxzsh.com/#<link_id>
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
        },
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def _iter_listing(link_id: str, dir_id: str, state: Dict[str, str]):
    """Yield one directory's entries page by page.

    ``state["uid"]`` is filled with the share owner's uid from the
    first response.  Being a generator, callers can stop early (cap
    reached) without paging through a thousand-folder root.
    """
    page = 1
    while True:
        body = _api_post("/v1/h5_open_data", {
            "uid": "",
            "dir_id": dir_id if len(dir_id) > 8 else "",
            "link_id": link_id,
            "open_link": True,
            "page_size": _PAGE_SIZE,
            "current_page": page,
        })
        data = json.loads(body)
        if isinstance(data, dict) and data.get("code") not in (None, 200):
            raise RuntimeError(
                f"share listing failed: {data.get('msg') or data.get('code')}")
        user = data.get("user") or {}
        if user.get("id"):
            state["uid"] = str(user["id"])
        batch = data.get("files") or []
        yield from batch
        if len(batch) < _PAGE_SIZE:
            return
        page += 1


def list_share_files(link_id: str, dir_id: str = "") -> Tuple[str, List[Dict[str, Any]]]:
    """Return ``(owner_uid, files)`` for one directory (all pages)."""
    state = {"uid": ""}
    files = list(_iter_listing(link_id, dir_id, state))
    return state["uid"], files


class ShareTooLargeError(RuntimeError):
    """A recursed share exceeded the no-cap safety guard."""


def collect_share_files(link_id: str, dir_id: str = "",
                        cap: Optional[int] = None
                        ) -> Tuple[str, List[Dict[str, Any]], bool]:
    """Collect FILE entries, recursing into folders depth-first.

    Returns ``(owner_uid, entries, truncated)``; each entry carries a
    ``_folder`` annotation (the containing folder's display name, ""
    at the root).  With ``cap`` the walk stops the moment the cap is
    met (``truncated`` True).  Without a cap, a recursed share larger
    than the safety guard raises :class:`ShareTooLargeError`.
    """
    state = {"uid": ""}
    entries: List[Dict[str, Any]] = []
    visited = {dir_id} if dir_id else set()
    recursed = False
    total_bytes = 0
    stack = [(_iter_listing(link_id, dir_id, state), "", 0)]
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
            if recursed and not cap and (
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


def resolve_direct_url(uid: str, file_id: str) -> str:
    """Resolve one file's direct CDN URL via the download endpoint."""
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
                   playlist_cap: Optional[int] = None) -> Tuple[bool, str]:
    """Download the files in a cinestreamxzsh share link.

    Folders are recursed depth-first; ``playlist_cap`` bounds the
    file count (and stops the folder walk early).  See the module
    docstring for the no-cap safety guard on catalog-sized shares.
    """
    link = parse_link(url)
    if not link["link_id"]:
        return False, "cinestreamxzsh link is missing its linkid parameter"
    cap = int(playlist_cap) if playlist_cap else None
    truncated = False
    try:
        if link["file_id"]:
            # Single-file link: one listing page for the owner uid
            # (and the file's name/size if it sits at the top); the
            # download endpoint only needs uid + file_id, so there
            # is no need to walk folders looking for it.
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
        return False, "cinestreamxzsh share contains no downloadable files"

    os.makedirs(outdir, exist_ok=True)
    total = sum(int((f.get("file_meta") or {}).get("size") or 0)
                for f in entries) or None
    downloaded_all = 0
    started = time.monotonic()
    names: List[str] = []
    used_names = set()

    for entry in entries:
        file_id = str(entry.get("id") or "")
        meta = entry.get("file_meta") or {}
        name = _safe_name(meta.get("display_name") or "", file_id)
        if name in used_names:
            # Same display name in another folder: prefix the folder
            # so neither file overwrites the other in the flat outdir.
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
        if expected and os.path.isfile(dest) \
                and os.path.getsize(dest) == expected:
            # Already downloaded (e.g. re-run with a higher cap).
            downloaded_all += expected
            names.append(name)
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
    if len(names) == 1:
        return True, f"downloaded {names[0]}{note}"
    return True, f"downloaded {len(names)} files: {', '.join(names)}{note}"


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
            # Sample only: a folders-only root can hide a whole
            # catalog, and Detect must stay fast.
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

    def download(self, url: str, outdir: str, fmt: str = "best",
                 cookies_path=None, **kwargs):
        return download_share(url, outdir, kwargs.get("progress_cb"),
                              playlist_cap=kwargs.get("playlist_cap"))
