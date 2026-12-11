"""
Built-in site extractors.
Automatically registered when imported.
"""

from .youtube import YouTubeExtractor
from .instagram import InstagramExtractor
from .tiktok import TikTokExtractor
from .twitch import TwitchExtractor
from .twitter import TwitterExtractor
from .generic import GenericExtractor
from .streamrizz import StreamrizzExtractor
from .playmogo import PlaymogoExtractor
from .kpopping import KpoppingExtractor
from .pinterest_dl import PinterestExtractor
from .vidovr import VidovrExtractor
from .jwplyr import JwplyrExtractor
from .detikwatch import DetikwatchExtractor
from .jvplayer import JvplayerExtractor
from .aceimg import AceimgExtractor
from .cinestreamxzsh import CinestreamxzshExtractor

from ..registry import ExtractorRegistry

# Auto-register all built-in extractors
ExtractorRegistry.register("youtube", YouTubeExtractor)
ExtractorRegistry.register("instagram", InstagramExtractor)
ExtractorRegistry.register("tiktok", TikTokExtractor)
ExtractorRegistry.register("twitch", TwitchExtractor)
ExtractorRegistry.register("twitter", TwitterExtractor)
ExtractorRegistry.register("streamrizz", StreamrizzExtractor)
ExtractorRegistry.register("playmogo", PlaymogoExtractor)
ExtractorRegistry.register("kpopping", KpoppingExtractor)
ExtractorRegistry.register("pinterest", PinterestExtractor)
ExtractorRegistry.register("vidovr", VidovrExtractor)
ExtractorRegistry.register("jwplyr", JwplyrExtractor)
ExtractorRegistry.register("detikwatch", DetikwatchExtractor)
ExtractorRegistry.register("jvplayer", JvplayerExtractor)
ExtractorRegistry.register("aceimg", AceimgExtractor)
ExtractorRegistry.register("cinestreamxzsh", CinestreamxzshExtractor)
ExtractorRegistry.register("generic", GenericExtractor)

__all__ = [
    "YouTubeExtractor",
    "InstagramExtractor",
    "TikTokExtractor",
    "TwitchExtractor",
    "TwitterExtractor",
    "StreamrizzExtractor",
    "PlaymogoExtractor",
    "KpoppingExtractor",
    "PinterestExtractor",
    "VidovrExtractor",
    "JwplyrExtractor",
    "DetikwatchExtractor",
    "JvplayerExtractor",
    "AceimgExtractor",
    "CinestreamxzshExtractor",
    "GenericExtractor",
]
