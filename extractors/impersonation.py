import logging

log = logging.getLogger(__name__)

TARGET = "chrome"

_available = None
_warned = False


def impersonation_available() -> bool:
    global _available, _warned
    if _available is None:
        try:
            import curl_cffi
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
    if impersonation_available():
        return ["--impersonate", TARGET]
    return []


def api_target():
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
