"""Web 与浏览器 adapter 共用的最小网络目标校验。"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit


def validate_http_url(url: str) -> tuple[str, int]:
    """只接受没有内嵌凭据的 HTTP(S) URL; 返回主机和端口。"""

    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only absolute http:// or https:// URLs are supported.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Credentials embedded in URLs are not allowed.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as error:
        raise ValueError("URL contains an invalid port.") from error
    return parsed.hostname, port


def domain_is_allowed(host: str, allowed_domains: tuple[str, ...]) -> bool:
    """按规范化主机名匹配精确域名或显式 `*.example.com` 子域规则。"""

    normalized = host.rstrip(".").lower()
    for rule in allowed_domains:
        candidate = rule.strip().rstrip(".").lower()
        if candidate == "*":
            return True
        if candidate.startswith("*."):
            suffix = candidate[2:]
            if normalized.endswith(f".{suffix}") and normalized != suffix:
                return True
        elif normalized == candidate:
            return True
    return False


async def validate_network_target(
    url: str,
    *,
    allow_private_networks: bool,
    allowed_domains: tuple[str, ...],
) -> None:
    """解析目标并默认拒绝回环、私网、链路本地和其他非全局地址。"""

    host, port = validate_http_url(url)
    if not domain_is_allowed(host, allowed_domains):
        raise PermissionError(f"Web target domain {host!r} is not allowlisted.")
    if allow_private_networks:
        return
    try:
        literal = ipaddress.ip_address(host)
        addresses = [literal]
    except ValueError:
        loop = asyncio.get_running_loop()
        records = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(record[4][0]) for record in records]
    if not addresses or any(not address.is_global for address in addresses):
        raise PermissionError("Web target resolves to a non-public network address.")
