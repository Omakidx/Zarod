"""Authenticated, idempotent session import from Earn Window.

Only the owner-configured sender can call this endpoint. Cookie values are never logged or
included in a response. The endpoint is disabled unless its shared key is configured.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import time

from aiohttp import web

from .cookies import CookieError, parse_cookie_export
from .network_fallback import network_adapter
from .platforms import ActionBlocked, RateLimited, SessionExpired, TransientError, make_adapter
from .worker import ProxyMissing, pick_location, proxy_url, vault_context

ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", re.I)
MAX_BODY = 128 * 1024


async def start_import_server(settings, db, vault, worker):
    key = os.environ.get("EARN_WINDOW_IMPORT_KEY", "")
    port = os.environ.get("PORT") or os.environ.get("EARN_WINDOW_IMPORT_PORT")
    if not port and not key:
        return None
    if not port or not port.isdecimal() or not 1 <= int(port) <= 65535 or \
            (key and (len(key) < 43 or not key.isascii())):
        raise ValueError("Invalid Earn Window import configuration")
    secret = key.encode("ascii")
    await db.conn.execute("""CREATE TABLE IF NOT EXISTS earn_window_imports (
        transfer_id TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT NOT NULL,
        platform TEXT NOT NULL, username TEXT, created_at REAL NOT NULL)""")
    await db.conn.commit()
    lock = asyncio.Lock()

    async def receive(request):
        if not key:
            return web.json_response({"status": "unavailable"}, status=503)
        if request.content_length is None or request.content_length > MAX_BODY:
            return web.json_response({"status": "invalid"}, status=413)
        body = await request.read()
        if len(body) > MAX_BODY:
            return web.json_response({"status": "invalid"}, status=413)
        stamp = request.headers.get("X-Earn-Timestamp", "")
        signature = request.headers.get("X-Earn-Signature", "")
        if not stamp.isascii() or not stamp.isdecimal() or len(stamp)>12 or \
                abs(time.time() - int(stamp)) > 120 or not re.fullmatch(r"[0-9a-f]{64}", signature):
            return web.json_response({"status": "unauthorized"}, status=401)
        expected = hmac.new(secret, stamp.encode() + b"\n" + body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return web.json_response({"status": "unauthorized"}, status=401)
        try:
            data = json.loads(body)
            transfer_id = data["transferId"]
            platform = data["platform"]
            expected_username = data["username"]
            raw = data["cookies"]
            if not isinstance(transfer_id, str) or not ID.fullmatch(transfer_id):
                raise ValueError()
            if platform not in ("x", "instagram") or not isinstance(expected_username, str) or not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", expected_username):
                raise ValueError()
            if not isinstance(raw, (list, dict)):
                raise ValueError()
            cookies = parse_cookie_export(json.dumps(raw), platform)
        except (KeyError, TypeError, ValueError, CookieError):
            return web.json_response({"status": "invalid"}, status=400)
        digest = hashlib.sha256(body).hexdigest()
        async with lock:
            old = await db.conn.execute_fetchall("SELECT digest,result,username FROM earn_window_imports WHERE transfer_id=?", (transfer_id,))
            if old:
                if old[0][0] != digest:
                    return web.json_response({"status": "conflict"}, status=409)
                return web.json_response({"status": old[0][1], "username": old[0][2]})
            try:
                location = pick_location(settings, await db.list_accounts())
                adapter = network_adapter(make_adapter, platform, cookies, settings.user_agent_for(platform),
                                          proxy_url(settings, location), settings.direct_fallback_on_vpn_failure)
                try:
                    # The VPN and the one direct retry can each use the platform's 20 s timeout.
                    username = await asyncio.wait_for(adapter.verify(), 40)
                    cookies = adapter.export_cookies() or cookies
                finally:
                    await adapter.aclose()
            except (TransientError, RateLimited, ProxyMissing, TimeoutError):
                return web.json_response({"status": "retry"}, status=503)
            except (SessionExpired, ActionBlocked):
                result, username = "rejected", None
            else:
                if username.casefold() != expected_username.casefold():
                    result, username = "rejected", None
                else:
                    await db.upsert_account(platform, username,
                        vault.encrypt(vault_context(platform, username), cookies),
                        settings.user_agent_for(platform), location)
                    worker.wake()
                    result = "accepted"
            await db.conn.execute("INSERT INTO earn_window_imports VALUES (?,?,?,?,?,?)",
                (transfer_id, digest, result, platform, username, time.time()))
            await db.conn.commit()
            return web.json_response({"status": result, "username": username})

    app = web.Application(client_max_size=MAX_BODY)
    app.router.add_post("/internal/earn-window/import", receive)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(port))
    await site.start()
    return runner

