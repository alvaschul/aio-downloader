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
import os, re, sys, subprocess, argparse, tempfile
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

def _get(url, ref=None):
    headers = {"User-Agent": UA}
    if ref:
        headers["Referer"] = ref
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "ignore")

def resolve(url):
    """Return the final m3u8 URL for a streamrizz /d/<id> link."""
    html = _get(url)
    m_id = re.search(r"var iframeId\s*=\s*'([^']+)'", html)
    m_tok = re.search(r"var embedToken\s*=\s*'([^']+)'", html)
    if not m_id or not m_tok:
        raise RuntimeError("could not find iframeId/embedToken on page")
    iframe_id, token = m_id.group(1), m_tok.group(1)

    player_html = _get(f"https://streamrizz.com/ip129jk?id={iframe_id}&t={token}", ref=url)
    m_path = re.search(r'playerPath\s*=\s*"([^"]+)"', player_html)
    if not m_path:
        raise RuntimeError("could not find playerPath in player html")
    player_path = m_path.group(1).replace("\\u0026", "&")

    stream_html = _get(player_path, ref="https://streamrizz.com/")
    m3u8 = re.search(r'https?://[^\'"\\ < ]+\.m3u8', stream_html)
    if not m3u8:
        raise RuntimeError("no m3u8 manifest found in stream.php")
    return m3u8.group(0)

def download(url, outdir="/root/downloads", fmt="best"):
    m3u8 = resolve(url)
    outdir = os.path.expanduser(outdir)
    os.makedirs(outdir, exist_ok=True)
    # Derive a readable title from the streamrizz ID
    vid = re.search(r"/d/([A-Za-z0-9_]+)", url)
    title = vid.group(1) if vid else "streamrizz_video"
    out_tpl = os.path.join(outdir, f"{title}.%(ext)s")
    cmd = ["yt-dlp", "-o", out_tpl, "-f", fmt, "--socket-timeout", "30", "--merge-output-format", "mp4", m3u8]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if proc.returncode != 0:
        err = proc.stderr or proc.stdout
        lines = err.strip().splitlines()
        real = next((l for l in lines if "ERROR:" in l), lines[-1] if lines else "unknown")
        raise RuntimeError(f"yt-dlp failed: {real[:200]}")
    return True, m3u8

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
