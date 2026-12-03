"""Local-network helpers."""

from __future__ import annotations

import ipaddress
import socket

_VIRTUAL_HINTS = ("vethernet", "virtualbox", "vmware", "hyper-v", "wsl", "docker", "loopback",
                  "tailscale", "zerotier", "vpn", "tap-", "tun", "utun", "bridge", "virbr", "veth")


def is_lan_address(ip: str) -> bool:
    """True for loopback, private (RFC 1918 / ULA) and link-local addresses."""
    try:
        addr = ipaddress.ip_address((ip or "").split("%")[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr.is_loopback or addr.is_link_local:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return any(addr in net for net in (ipaddress.ip_network("10.0.0.0/8"),
                                           ipaddress.ip_network("172.16.0.0/12"),
                                           ipaddress.ip_network("192.168.0.0/16")))
    return addr in ipaddress.ip_network("fc00::/7")


def primary_ip():
    """The IPv4 address of the interface that holds the default route (no packets are sent)."""
    for target in ("192.168.1.1", "10.255.255.255", "8.8.8.8"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target, 9))
            ip = s.getsockname()[0]
            if is_lan_address(ip) and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            s.close()
    return None


def lan_ips() -> list:
    """Private IPv4 addresses of real network adapters, best guess first."""
    ips = []
    try:
        import ifaddr

        for ad in ifaddr.get_adapters():
            label = f"{ad.nice_name} {ad.name}".lower()
            if any(h in label for h in _VIRTUAL_HINTS):
                continue
            for a in ad.ips:
                if isinstance(a.ip, str) and is_lan_address(a.ip) and not a.ip.startswith(("127.", "169.254.")):
                    ips.append(a.ip)
    except Exception:
        pass
    p = primary_ip()
    if p:
        if p in ips:
            ips.remove(p)
        ips.insert(0, p)
    seen, out = set(), []
    for ip in ips:
        if ip not in seen:
            seen.add(ip)
            out.append(ip)
    return out


def host_is_allowed(host: str, mdns_host: str) -> bool:
    """Is a Host/Origin hostname one we serve? Blocks DNS-rebinding attacks."""
    h = (host or "").strip().lower().rstrip(".")
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if h in ("localhost", mdns_host.lower()):
        return True
    return is_lan_address(h)


def split_host_port(value: str):
    value = (value or "").strip()
    if value.startswith("["):
        end = value.find("]")
        host, rest = value[: end + 1], value[end + 1:]
        port = rest[1:] if rest.startswith(":") else None
    elif value.count(":") == 1:
        host, port = value.split(":")
    else:
        host, port = value, None
    try:
        return host, int(port) if port else None
    except ValueError:
        return host, -1
