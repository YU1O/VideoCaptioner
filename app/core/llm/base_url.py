"""API Base URL 规范化工具。"""

from urllib.parse import urlparse, urlunparse


def normalize_base_url(base_url: str) -> str:
    """规范化 API Base URL：域名无路径时补 /v1，并去掉末尾斜杠。"""
    url = (base_url or "").strip()
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")

    if not path:
        path = "/v1"

    normalized = urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            path,
            parsed.params,
            parsed.query,
            parsed.fragment,
        )
    )

    return normalized