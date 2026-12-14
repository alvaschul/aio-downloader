from typing import Dict, Optional, Any

from .. import impersonation
from ..base import BaseExtractor, ExtractorInfo


class GenericExtractor(BaseExtractor):

    info = ExtractorInfo(
        name="generic",
        domains=[],
        requires_auth=False,
        supports_playlists=True,
        supports_live=True,
        description="Generic extractor for any yt-dlp supported site"
    )

    def can_extract(self, url: str) -> bool:
        try:
            import yt_dlp
            return True
        except ImportError:
            return False

    def extract_info(self, url: str, cookies_path: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        try:
            import yt_dlp
        except ImportError:
            return {
                "error": "yt-dlp not installed",
                "formats": []
            }

        try:
            ydl_opts = {
                "skip_download": True,
                "quiet": True,
                "no_warnings": True,
            }

            target = impersonation.api_target()
            if target is not None:
                ydl_opts["impersonate"] = target

            if cookies_path:
                ydl_opts["cookiefile"] = cookies_path

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)

            return {
                "title": info.get("title", "Video"),
                "description": info.get("description", ""),
                "formats": self._normalize_formats(info.get("formats", [])),
                "uploader": info.get("uploader", ""),
                "is_playlist": info.get("_type") == "playlist",
                "entries": len(info.get("entries", [])) if info.get("_type") == "playlist" else None,
            }
        except Exception as e:
            return {"error": str(e), "formats": []}

    def _normalize_formats(self, formats: list) -> list:
        normalized = []
        for fmt in formats:
            normalized.append({
                "format_id": fmt.get("format_id", ""),
                "ext": fmt.get("ext", "mp4"),
                "height": fmt.get("height"),
                "width": fmt.get("width"),
                "filesize": fmt.get("filesize"),
            })
        return normalized

    def get_default_format(self) -> str:
        return "best"
