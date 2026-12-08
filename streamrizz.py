#!/usr/bin/env python3
"""
streamrizz.com downloader — follows the embed chain to the real HLS manifest
and downloads via yt-dlp (which handles m3u8/HLS natively).

Chain:
  1. GET /d/<id>  -> extract iframeId + embedToken
  2. GET /ip129jk?id=..&t=.. -> extract playerPath (stream.php?...)
  3. GET stream.php -> extract .m3u8 master URL
  4. yt-dlp <m3u8>  -> download + merge to mp4
"""
import os, re, sys, subprocess, argparse, tempfile, time
import urllib.request
import urllib.parse

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

try:
    from extractors import impersonation as _impersonation
except Exception:  # standalone use outside the repo layout
    _impersonation = None


def _impersonate_args():
    return _impersonation.cli_args() if _impersonation is not None else []

def _cookie_header(cf_clearance):
    """Build a Cookie header that carries a Cloudflare cf_clearance token
    (grabbed from a real browser session) so datacenter-IP fetches can pass
    Cloudflare's stream.php challenge."""
    if not cf_clearance:
        return {}
    return {"Cookie": f"cf_clearance={cf_clearance}"}

def _get(url, ref=None, cf_clearance=None):
    headers = {"User-Agent": UA}
    if ref:
        headers["Referer"] = ref
    if cf_clearance:
        headers["Cookie"] = f"cf_clearance={cf_clearance}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "ignore")

def resolve(url, cf_clearance=None):
    """Return the final m3u8 URL for a streamrizz /d/<id> link.
    cf_clearance: optional Cloudflare clearance cookie from a browser session;
    required when stream.php is Cloudflare-gated against datacenter IPs."""
    html = _get(url, cf_clearance=cf_clearance)
    m_id = re.search(r"var iframeId\s*=\s*'([^']+)'", html)
    m_tok = re.search(r"var embedToken\s*=\s*'([^']+)'", html)
    if not m_id or not m_tok:
        raise RuntimeError("could not find iframeId/embedToken on page")
    iframe_id, token = m_id.group(1), m_tok.group(1)

    player_html = _get(f"https://streamrizz.com/ip129jk?id={iframe_id}&t={token}", ref=url, cf_clearance=cf_clearance)
    m_path = re.search(r'playerPath\s*=\s*"([^"]+)"', player_html)
    if not m_path:
        raise RuntimeError("could not find playerPath in player html")
    player_path = m_path.group(1).replace("\\u0026", "&")

    # stream.php intermittently serves a Cloudflare/anti-bot block page (no
    # manifest) from datacenter IPs. Retry the manifest extraction a few times
    # so a transient block doesn't kill the job.
    last_err = None
    for attempt in range(3):
        try:
            return _extract_manifest(player_path, cf_clearance)
        except RuntimeError as e:
            last_err = e
            if attempt < 2:
                time.sleep(3)
    raise last_err or RuntimeError("no manifest found in stream.php")


def _extract_manifest(player_path, cf_clearance=None):
    """Fetch stream.php and pull the video source. Raises RuntimeError if no
    manifest is present (e.g. an intermittent Cloudflare/anti-bot block page)."""
    stream_html = _get(player_path, ref="https://streamrizz.com/", cf_clearance=cf_clearance)
    # Prefer a real <source>/<video> src attribute (most reliable, extension-agnostic)
    src_hit = re.search(r'<source[^>]*\ssrc=["\']([^"\']+)', stream_html) \
              or re.search(r'<video[^>]*\ssrc=["\']([^"\']+)', stream_html)
    if src_hit:
        return src_hit.group(1)
    m3u8 = re.search(r'https?://[^\'"\\ < ]+\.m3u8', stream_html)
    if m3u8:
        return m3u8.group(0)
    # Fallback: some videos serve a direct mp4 instead of HLS (URL may lack .mp4 ext,
    # e.g. overfetch.video / vidoycdn bare-file links)
    mp4 = re.search(r'https?://[^\'"\\ < ]+\.mp4', stream_html)
    if mp4:
        return mp4.group(0)
    bare = re.search(r'https?://[^\'"\\ < ]*overfetch\.video[^\'"\\ < ]*', stream_html)
    if bare:
        return bare.group(0)
    raise RuntimeError("no m3u8 or mp4 manifest found in stream.php (Cloudflare may be blocking this IP — try a cf_clearance cookie)")


def download(url, outdir="/root/downloads", fmt="best", cookies=None, progress_cb=None, cf_clearance=None):
    media = resolve(url, cf_clearance=cf_clearance)
    outdir = os.path.expanduser(outdir)
    os.makedirs(outdir, exist_ok=True)
    # Derive a readable title from the streamrizz ID
    vid = re.search(r"/d/([A-Za-z0-9_]+)", url)
    title = vid.group(1) if vid else "streamrizz_video"
    out_path = os.path.join(outdir, f"{title}.mp4")

    if media.endswith(".m3u8"):
        # HLS playlist -> yt-dlp handles merging
        cmd = ["yt-dlp", "--newline", "-o", out_path, "-f", fmt, "--socket-timeout", "30",
               "--merge-output-format", "mp4",
               "--user-agent", UA,
               "--referer", "https://streamrizz.com/",
               "--add-header", "Origin:streamrizz.com"]
        cmd += _impersonate_args()
        cmd += [media]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
        import re as _re
        speed = None
        try:
            for line in proc.stdout:
                line = line.strip()
                m = _re.search(r"\[?\s*([\d.]+)\s*%\]?", line)
                if m and progress_cb:
                    sp = None
                    ms = _re.search(r"at\s+([\d.]+\s*\w*/s)", line)
                    if ms:
                        speed = ms.group(1).strip()
                    progress_cb(float(m.group(1)), speed, line if "ERROR:" in line else None)
        except InterruptedError:
            proc.kill()
            proc.wait()
            raise
        proc.wait(timeout=900)
        if proc.returncode != 0:
            raise RuntimeError("yt-dlp failed (see logs)")
        return True, media
    else:
        # Direct mp4 -> curl with resume; report progress from file size
        # First probe Content-Length for percentage
        total = 0
        try:
            req = urllib.request.Request(media, headers={"User-Agent": UA, "Referer": "https://streamrizz.com/"}, method="HEAD")
            with urllib.request.urlopen(req, timeout=30) as r:
                total = int(r.headers.get("Content-Length", 0))
        except Exception:
            total = 0
        cmd = ["curl", "-L", "--retry", "5", "--retry-delay", "3", "--retry-all-errors",
               "-C", "-", "-A", UA, "-e", "https://streamrizz.com/", media, "-o", out_path]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Poll file size for progress
        import time as _t
        try:
            while proc.poll() is None:
                _t.sleep(1.5)
                if not os.path.exists(out_path):
                    continue
                sz = os.path.getsize(out_path)
                if total > 0 and progress_cb:
                    pct = min(99.0, sz / total * 100.0)
                progress_cb(pct, None, None)
        except InterruptedError:
            proc.kill()
            proc.wait()
            raise
        proc.wait(timeout=900)
        if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
            raise RuntimeError("curl failed (no output)")
        if progress_cb:
            progress_cb(100.0, None, None)
        return True, media

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--outdir", default="/root/downloads")
    ap.add_argument("--format", default="best")
    args = ap.parse_args()
    try:
        ok, m = download(args.url, args.outdir, args.format)
        print("OK:", m)
    except Exception as e:
        print("FAIL:", e)
        sys.exit(1)
