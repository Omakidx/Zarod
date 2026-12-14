"""Retry a failed VPN request once through the host's default network when enabled."""

from __future__ import annotations

import logging
from typing import Callable

from .platforms import Adapter, NetworkError

log = logging.getLogger(__name__)
AdapterFactory = Callable[[str, dict[str, str], str, str | None], Adapter]


class NetworkFallbackAdapter:
    def __init__(self, factory: AdapterFactory, platform: str, cookies: dict[str, str],
                 user_agent: str, proxy: str):
        self.platform = platform
        self._factory = factory
        self._cookies = cookies
        self._user_agent = user_agent
        self._proxy = proxy
        self._adapter = factory(platform, cookies, user_agent, proxy)
        self._direct = False
        self.used_direct = False

    async def _call(self, method: str, *args):
        # A cached worker adapter tries its pinned VPN again for each new task.
        if self._direct:
            self._cookies = self.export_cookies() or self._cookies
            await self._adapter.aclose()
            self._adapter = self._factory(self.platform, self._cookies, self._user_agent, self._proxy)
            self._direct = False
        try:
            return await getattr(self._adapter, method)(*args)
        except NetworkError:
            self._cookies = self.export_cookies() or self._cookies
            await self._adapter.aclose()
            log.warning("VPN request failed for %s; retrying through the default network", self.platform)
            self._adapter = self._factory(self.platform, self._cookies, self._user_agent, None)
            self._direct = True
            self.used_direct = True
            return await getattr(self._adapter, method)(*args)

    async def verify(self) -> str:
        return await self._call("verify")

    async def follow(self, handle: str):
        return await self._call("follow", handle)

    def export_cookies(self) -> dict[str, str]:
        return self._adapter.export_cookies()

    async def aclose(self) -> None:
        await self._adapter.aclose()


def network_adapter(factory: AdapterFactory, platform: str, cookies: dict[str, str],
                    user_agent: str, proxy: str | None, enabled: bool) -> Adapter:
    if enabled and proxy:
        return NetworkFallbackAdapter(factory, platform, cookies, user_agent, proxy)
    return factory(platform, cookies, user_agent, proxy)
