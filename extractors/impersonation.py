"""Shared yt-dlp browser impersonation (curl_cffi).

Cloudflare's anti-bot challenge keys on the TLS/JA3 fingerprint of the
client. A plain yt-dlp request has a Python fingerprint and gets a 403
("Got HTTP Error 403 caused by Cloudflare anti-bot challenge; see
yt-dlp#impersonation") even on sites a real browser opens without any
visible check. yt-dlp's fix is impersonation: with curl_cffi installed
it can present a genuine Chrome fingerprint.

Every yt-dlp download path in this repo (the server's shared subprocess
args, the site extractors that build their own commands, and the
Python-API generic extractor) takes its impersonation settings from
here so the target is chosen in exactly one place.

Resilience contract: if curl_cffi is somehow missing at runtime,
impersonation silently disables itself (one logged warning) and the
download proceeds as a plain attempt, exactly as before — it must
never crash a job.
"""

import logging

log = logging.getLogger(__name__)

# Generic alias: yt-dlp resolves it to the newest Chrome target the
# installed curl_cffi offers, so it stays current across upgrades.
TARGET = "chrome"

_available = None  # cached probe result
_warned = False


def impersonation_available() -> bool:
    """True when curl_cffi is importable (probed once, then cached)."""
    global _available, _warned
    if _available is None:
        try:
            import curl_cffi  # noqa: F401
            _available = True
        except Exception:
            _available = False
    if not _available and not _warned:
        _warned = True
        log.warning(
            "curl_cffi is not available: yt-dlp downloads will run "
            "WITHOUT browser impersonation (Cloudflare-fronted sites "
            "may refuse them with a 403 anti-bot challenge)")
    return _available


def cli_args() -> list:
    """yt-dlp CLI fragment: ['--impersonate', TARGET] or []."""
    if impersonation_available():
        return ["--impersonate", TARGET]
    return []


def api_target():
    """ImpersonateTarget for yt_dlp.YoutubeDL options, or None.

    The Python API requires an ImpersonateTarget object — a plain
    string raises. Returns None when impersonation is unavailable so
    callers can simply omit the option.
    """
    if not impersonation_available():
        return None
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        return ImpersonateTarget.from_str(TARGET)
    except Exception:
        log.warning("yt-dlp impersonation target %r unavailable; "
                    "continuing without impersonation", TARGET,
                    exc_info=True)
        return None
