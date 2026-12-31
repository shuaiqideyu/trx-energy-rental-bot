"""按 TRXFEE_BASE_URL 选择上游客户端。"""

from __future__ import annotations

from urllib.parse import urlsplit

from .trxfee import TrxFeeClient


def is_tronergy(base_url: str) -> bool:
    host = urlsplit(base_url).hostname or ""
    return host == "tronergy.io" or host.endswith(".tronergy.io")


def make_client(api_key: str, api_secret: str, base_url: str):
    if is_tronergy(base_url):
        from .tronergy_client import TronergyClient

        return TronergyClient(api_key, base_url)
    return TrxFeeClient(api_key, api_secret, base_url)
