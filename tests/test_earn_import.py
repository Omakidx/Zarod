import hashlib
import hmac
import json
import socket
import time
from dataclasses import replace

import aiohttp

from followbot import earn_import
from followbot.platforms import NetworkError

from test_worker import env  # noqa: F401


async def test_signed_import_retries_the_default_network_after_vpn_failure(env, monkeypatch):
    db, worker, *_ = env
    key = "K" * 43
    monkeypatch.setenv("EARN_WINDOW_IMPORT_KEY", key)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    settings = replace(worker.settings, direct_fallback_on_vpn_failure=True)
    proxies = []

    class Adapter:
        def __init__(self, proxy):
            self.proxy = proxy

        async def verify(self):
            if self.proxy:
                raise NetworkError("VPN unavailable")
            return "tester"

        def export_cookies(self):
            return {"auth_token": "AT", "ct0": "CT"}

        async def aclose(self):
            pass

    def factory(platform, cookies, ua, proxy):
        proxies.append(proxy)
        return Adapter(proxy)

    monkeypatch.setattr(earn_import, "make_adapter", factory)
    runner = await earn_import.start_import_server(settings, db, worker.vault, worker)
    assert runner is not None
    body = json.dumps({
        "transferId": "11111111-1111-4111-8111-111111111111",
        "platform": "x", "username": "tester",
        "cookies": [{"name": "auth_token", "value": "AT", "domain": ".x.com"},
                    {"name": "ct0", "value": "CT", "domain": ".x.com"}],
    }).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(key.encode(), stamp.encode() + b"\n" + body, hashlib.sha256).hexdigest()
    headers = {"X-Earn-Timestamp": stamp, "X-Earn-Signature": signature,
               "Content-Type": "application/json"}
    try:
        async with aiohttp.ClientSession() as session:
            for _ in range(2):
                async with session.post(f"http://127.0.0.1:{port}/internal/earn-window/import",
                                        data=body, headers=headers) as response:
                    assert response.status == 200
                    assert (await response.json())["status"] == "accepted"
        assert proxies == ["http://vpn:8888", None]
        assert any(a.username == "tester" for a in await db.list_accounts("x"))
    finally:
        await runner.cleanup()
