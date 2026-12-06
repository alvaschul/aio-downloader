"""Streamrizz.com extractor plugin.

Streamrizz serves videos via a multi-step embed chain that yt-dlp cannot
resolve natively (no built-in extractor). This plugin resolves the real HLS
manifest and delegates the actual download to streamrizz.py -> yt-dlp.
"""
import os
import logging
from typing import Dict, Any, Optional

from ..base import BaseExtractor, ExtractorInfo

logger = logging.getLogger(__name__)

TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class StreamrizzExtractor(BaseExtractor):
    info = ExtractorInfo(
        name="streamrizz",
        domains=["streamrizz.com", "www.streamrizz.com"],
        requires_auth=False,
        supports_playlists=False,
        supports_live=False,
        description="Streamrizz.com embed-host resolver (resolves HLS via streamrizz.py)",
    )

    def can_extract(self, url: str) -> bool:
        return "streamrizz.com" in url.lower()

    def get_default_format(self) -> str:
        return "best"

    def extract_info(self, url: str, cookies_path: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        """Resolve the HLS manifest URL for a streamrizz link."""
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "streamrizz_mod", os.path.join(TOOLS_DIR, "streamrizz.py")
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            m3u8 = mod.resolve(url)
            return {
                "url": m3u8,
                "title": url.rsplit("/", 1)[-1] or "streamrizz",
                "extractor": "streamrizz",
                "direct_url": m3u8,
            }
        except Exception as e:
            logger.error(f"streamrizz resolve failed: {e}")
            return {"error": str(e), "extractor": "streamrizz"}

    def download(self, url: str, outdir: str, fmt: str = "best", cookies_path=None, **kwargs) -> tuple[bool, str]:
        """Download via streamrizz.py's download() (yt-dlp on the resolved m3u8).

        The module is called in-process, not through its CLI: the CLI
        boundary silently dropped progress_cb, leaving the UI at 0% and the
        cancel signal with nowhere to go.
        """
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "streamrizz_mod", os.path.join(TOOLS_DIR, "streamrizz.py")
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.download(
                url,
                outdir=outdir,
                fmt=fmt,
                progress_cb=kwargs.get("progress_cb"),
                cf_clearance=kwargs.get("cf_clearance"),
            )
            return True, "downloaded via streamrizz"
        except InterruptedError:
            return False, "cancelled"
        except Exception as e:
            return False, f"streamrizz download failed: {e}"[:200]
