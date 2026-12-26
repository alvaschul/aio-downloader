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
from .sixma import SixmaExtractor
from .twgd import TwgdExtractor
from .vidlyx import VidlyxExtractor
from .serverhoss import ServerhossExtractor

from ..registry import ExtractorRegistry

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
ExtractorRegistry.register("sixma", SixmaExtractor)
ExtractorRegistry.register("twgd", TwgdExtractor)
ExtractorRegistry.register("vidlyx", VidlyxExtractor)
ExtractorRegistry.register("serverhoss", ServerhossExtractor)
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
    "SixmaExtractor",
    "TwgdExtractor",
    "VidlyxExtractor",
    "ServerhossExtractor",
    "GenericExtractor",
]
