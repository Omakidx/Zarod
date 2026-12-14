import pytest

from followbot.network_fallback import network_adapter
from followbot.platforms import FollowResult, NetworkError, Outcome, RateLimited


class Adapter:
    platform = "x"

    def __init__(self, proxy, response, cookies):
        self.proxy = proxy
        self.response = response
        self.cookies = cookies
        self.calls = []
        self.closed = False

    async def verify(self):
        self.calls.append("verify")
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    async def follow(self, handle):
        self.calls.append(handle)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    def export_cookies(self):
        return self.cookies

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
async def test_vpn_network_failure_retries_direct_then_returns_to_vpn():
    made = []
    def factory(platform, cookies, ua, proxy):
        response = (NetworkError("proxy down") if proxy and len([a for a in made if a.proxy]) == 0 else
                    FollowResult(Outcome.FOLLOWED, True))
        adapter = Adapter(proxy, response, cookies)
        made.append(adapter)
        return adapter

    adapter = network_adapter(factory, "x", {"auth_token": "secret"}, "ua", "http://vpn:8888", True)
    result = await adapter.follow("one")
    assert result.outcome == Outcome.FOLLOWED
    assert [a.proxy for a in made] == ["http://vpn:8888", None]
    assert made[0].closed
    assert made[1].cookies == {"auth_token": "secret"}
    await adapter.follow("two")
    assert [a.proxy for a in made] == ["http://vpn:8888", None, "http://vpn:8888"]
    assert made[1].closed
    await adapter.aclose()
    assert made[2].closed


@pytest.mark.asyncio
async def test_platform_rate_limit_never_falls_back():
    made = []
    def factory(platform, cookies, ua, proxy):
        made.append(proxy)
        return Adapter(proxy, RateLimited("slow down", 60), cookies)

    adapter = network_adapter(factory, "x", {}, "ua", "http://vpn:8888", True)
    with pytest.raises(RateLimited):
        await adapter.follow("one")
    assert made == ["http://vpn:8888"]
    await adapter.aclose()


@pytest.mark.asyncio
async def test_disabled_fallback_keeps_vpn_failure():
    made = []
    def factory(platform, cookies, ua, proxy):
        made.append(proxy)
        return Adapter(proxy, NetworkError("proxy down"), cookies)

    adapter = network_adapter(factory, "x", {}, "ua", "http://vpn:8888", False)
    with pytest.raises(NetworkError):
        await adapter.verify()
    assert made == ["http://vpn:8888"]
    await adapter.aclose()
