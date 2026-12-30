"""Access rules shared by the Birth Navi collectors.

Birth Navi's robots.txt disallows ``/api/``. Collectors in this repository
request only canonical facility pages, robots.txt and the sitemap. Every
request URL passes through :func:`assert_allowed_url`, so a disallowed path is
refused before any network access.
"""
from __future__ import annotations

from urllib.parse import urlparse

BIRTH_NAVI_HOST = "birth-navi.mhlw.go.jp"
DISALLOWED_PATH_PREFIXES = ("/api/",)


class DisallowedRequest(PermissionError):
    """Raised for a Birth Navi URL that robots.txt does not allow."""


def assert_allowed_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname == BIRTH_NAVI_HOST:
        path = parsed.path or "/"
        if any(path.startswith(prefix) for prefix in DISALLOWED_PATH_PREFIXES):
            raise DisallowedRequest(f"robots.txt disallows {path}; not requested: {url}")
    return url
