"""Advertise a stable `<name>.local` hostname with mDNS (Bonjour).

The phone bookmarks http://boardpad-xxxx.local:PORT instead of an IP, so the
Home Screen app keeps working (and keeps its stored pairing) when the
computer gets a new IP address from the router.
"""

from __future__ import annotations

import socket

from zeroconf import IPVersion
from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf


class MdnsAdvertiser:
    def __init__(self, name: str, port: int):
        self.name = name
        self.port = port
        self._zc = None
        self._info = None

    def _make_info(self, ips):
        return AsyncServiceInfo(
            "_http._tcp.local.",
            f"{self.name}._http._tcp.local.",
            addresses=[socket.inet_aton(ip) for ip in ips],
            port=self.port,
            server=f"{self.name}.local.",
            properties={"path": "/", "app": "boardpad"},
        )

    async def start(self, ips):
        self._zc = AsyncZeroconf(ip_version=IPVersion.V4Only)
        self._info = self._make_info(ips)
        await self._zc.async_register_service(self._info, allow_name_change=False)

    async def update(self, ips):
        if not self._zc:
            return
        self._info = self._make_info(ips)
        await self._zc.async_update_service(self._info)

    async def stop(self):
        if not self._zc:
            return
        try:
            await self._zc.async_unregister_service(self._info)
        finally:
            await self._zc.async_close()
            self._zc = None
