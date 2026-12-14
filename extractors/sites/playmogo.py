from typing import Dict, Any, Optional

from ..base import BaseExtractor, ExtractorInfo


UNSUPPORTED_MSG = (
    "Playmogo/DoodStream CDN unreachable from this server: the final video host "
    "(*.dood.video) is a DNS dead-end (127.0.0.1 by design) and the real CDN "
    "(*.cloudatacdn.com) returns 401 without a browser-signed URL. Download in a "
    "normal browser (DevTools > Network tab during playback) instead."
)


class PlaymogoExtractor(BaseExtractor):
    info = ExtractorInfo(
        name="playmogo",
        domains=["playmogo.com", "www.playmogo.com"],
        requires_auth=False,
        supports_playlists=False,
        supports_live=False,
        description="Playmogo.com / DoodStream clone — detected but CDN-blocked from this server",
    )

    def can_extract(self, url: str) -> bool:
        return "playmogo.com" in url.lower()

    def get_default_format(self) -> str:
        return "best"

    def extract_info(self, url: str, cookies_path: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        return {"error": UNSUPPORTED_MSG, "extractor": "playmogo", "unsupported": True}

    def download(self, url: str, outdir: str, fmt: str = "best", cookies_path=None, **kwargs) -> tuple[bool, str]:
        return False, UNSUPPORTED_MSG
