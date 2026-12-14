from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Dict, List, Optional, Any
import re


@dataclass
class ExtractorInfo:
    name: str
    domains: List[str]
    requires_auth: bool = False
    supports_playlists: bool = False
    supports_live: bool = False
    description: str = ""


class BaseExtractor(ABC):

    info: ExtractorInfo

    def __init__(self):
        if not hasattr(self, 'info') or self.info is None:
            raise NotImplementedError(f"{self.__class__.__name__} must define 'info' attribute")

    @abstractmethod
    def can_extract(self, url: str) -> bool:
        pass

    @abstractmethod
    def extract_info(self, url: str, cookies_path: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        pass

    def get_default_format(self) -> str:
        return "best"

    def get_custom_headers(self) -> Dict[str, str]:
        return {}

    def requires_cookies(self) -> bool:
        return self.info.requires_auth

    def validate_url(self, url: str) -> bool:
        for domain in self.info.domains:
            if domain.lower() in url.lower():
                return True
        return False
