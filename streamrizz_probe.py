#!/usr/bin/env python3
"""Probe streamrizz.com embed flow to find the real video URL.
Step 1: GET /d/<id> -> extract iframeId + embedToken
Step 2: GET /ip129jk?id=..&t=.. -> look for mp4/m3u8/src
Only prints discovered URLs; does NOT download the video.
"""
import sys, re, json
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://streamrizz.com/"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "ignore"), r.geturl()

def main(url):
    html, _ = get(url)
    m_id = re.search(r"var iframeId\s*=\s*'([^']+)'", html)
    m_tok = re.search(r"var embedToken\s*=\s*'([^']+)'", html)
    if not m_id or not m_tok:
        print("STEP1 FAIL: could not find iframeId/embedToken")
        print("iframeId:", bool(m_id), "embedToken:", bool(m_tok))
        return
    iframe_id = m_id.group(1)
    token = m_tok.group(1)
    print(f"STEP1 OK: iframeId={iframe_id} token_len={len(token)}")

    # Step 2: fetch the iframe player source
    player_url = f"https://streamrizz.com/ip129jk?id={iframe_id}&t={token}"
    print(f"STEP2 GET {player_url}")
    phtml, _ = get(player_url)

    # Find any media URLs
    media = set(re.findall(r"https?://[^\"'\\ ]+\.(?:mp4|m3u8|ts)(?:\?[^\"'\\ ]*)?", phtml))
    # Also look for src= or file: inside json/player config
    srcs = re.findall(r"(?:src|file|source)\s*[:=]\s*\"(https?://[^\"]+)\"", phtml)
    data_urls = re.findall(r"\"(https?://[^\"]+\.(?:mp4|m3u8))\"", phtml)

    print(f"STEP2 html size: {len(phtml)} bytes")
    if media:
        print("MEDIA URLS (regex):")
        for u in sorted(media)[:10]:
            print("  ", u)
    if data_urls:
        print("JSON MEDIA URLS:")
        for u in sorted(set(data_urls))[:10]:
            print("  ", u)
    if not media and not data_urls:
        print("No direct media URL found in player HTML.")
        print("--- last 1500 chars of player html ---")
        print(phtml[-1500:])

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "https://streamrizz.com/d/9gqhvgcx33r0")
