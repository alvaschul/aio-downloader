"""vidovr.com extractor."""

from typing import Any, Dict, Optional

from ..base import BaseExtractor, ExtractorInfo
from ._videq import download_resolved, resolve_video, supported_host


class VidovrExtractor(BaseExtractor):
    info = ExtractorInfo(
        name="vidovr",
        domains=["vidovr.com"],
        description="vidovr.com embed-host resolver",
    )

    def can_extract(self, url: str) -> bool:
        return supported_host(url, ("vidovr.com",)) and ("/d/" in url or "/e/" in url)

    def extract_info(self, url: str, cookies_path: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        try:
            direct_url, title, _ = resolve_video(url)
            return {
                "url": url,
                "title": title,
                "extractor": self.info.name,
                "direct_url": direct_url,
                "formats": [{"format_id": "direct", "url": direct_url, "ext": "mp4"}],
            }
        except Exception as exc:
            return {"error": str(exc), "extractor": self.info.name}

    def download(self, url: str, outdir: str, fmt: str = "best", cookies_path=None, **kwargs):
        return download_resolved(url, outdir, fmt, kwargs.get("progress_cb"))
