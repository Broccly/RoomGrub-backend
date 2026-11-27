import ipaddress
from fastapi import Request
from db.config import get_trusted_proxy_ip_header


def _parse_ip(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not value:
        return None
    try:
        ip = ipaddress.ip_address(value.split(",")[0].strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def get_client_ip_key(request: Request) -> str:
    """The client's IP as a rate-limit bucket.

    Reads the trusted proxy header only when TRUSTED_PROXY_IP_HEADER names one; any
    client can send that header, so it is ignored when no proxy is known to overwrite it.
    IPv6 addresses are grouped by their /64, since one subscriber gets a whole /64 and
    can rotate through it freely.
    """
    ip = None
    header = get_trusted_proxy_ip_header()
    if header:
        ip = _parse_ip(request.headers.get(header))
    if ip is None:
        ip = _parse_ip(request.client.host if request.client else None)
    if ip is None:
        return "unknown"
    if isinstance(ip, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)
