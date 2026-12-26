from typing import Dict, Optional, Type, List
import logging
from urllib.parse import urlparse

from .base import BaseExtractor, ExtractorInfo

logger = logging.getLogger(__name__)


class ExtractorRegistry:

    _extractors: Dict[str, Type[BaseExtractor]] = {}
    _domain_map: Dict[str, str] = {}

    @classmethod
    def register(cls, key: str, extractor_class: Type[BaseExtractor]) -> None:
        cls._extractors[key] = extractor_class

        try:
            instance = extractor_class()
            for domain in instance.info.domains:
                cls._domain_map[domain.lower()] = key
                logger.debug(f"Registered domain '{domain}' -> extractor '{key}'")
        except Exception as e:
            logger.warning(f"Could not instantiate {extractor_class.__name__} for registration: {e}")

    @classmethod
    def get_extractor(cls, key: str) -> Optional[BaseExtractor]:
        if key not in cls._extractors:
            logger.warning(f"Extractor '{key}' not found in registry")
            return None

        try:
            return cls._extractors[key]()
        except Exception as e:
            logger.error(f"Failed to instantiate extractor '{key}': {e}")
            return None

    @classmethod
    def find_extractor(cls, url: str) -> Optional[BaseExtractor]:
        parsed = urlparse(url)
        domain = parsed.netloc.lower()

        if domain.startswith("www."):
            domain = domain[4:]

        matched = domain if domain in cls._domain_map else next(
            (d for d in cls._domain_map if domain.endswith("." + d)), None)
        if matched:
            extractor = cls.get_extractor(cls._domain_map[matched])
            if extractor and extractor.can_extract(url):
                return extractor

        for key, extractor_class in cls._extractors.items():
            try:
                extractor = extractor_class()
                if extractor.can_extract(url):
                    return extractor
            except Exception as e:
                logger.debug(f"Extractor {key} failed: {e}")
                continue

        logger.warning(f"No suitable extractor found for URL: {url}")
        return None

    @classmethod
    def list_extractors(cls) -> Dict[str, ExtractorInfo]:
        result = {}
        for key, extractor_class in cls._extractors.items():
            try:
                instance = extractor_class()
                result[key] = instance.info
            except Exception as e:
                logger.debug(f"Could not get info for {key}: {e}")
        return result

    @classmethod
    def get_supported_domains(cls) -> List[str]:
        return list(cls._domain_map.keys())
