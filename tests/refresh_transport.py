"""Exercise real aiohttp response loss against an isolated loopback server.

Run separately from unittest discovery, which intentionally stubs aiohttp.
Only synthetic credentials and 127.0.0.1 are used; no device commands exist.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import socket
import sys
import time
import types
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession, web

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "medusa_transport_probe"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT / "custom_components" / "medusa_protect")]
sys.modules[PACKAGE] = package
api = importlib.import_module(f"{PACKAGE}.api")
models = importlib.import_module(f"{PACKAGE}.models")
SCOPES = (
    "customer:profile:read",
    "customer:devices:read",
    "customer:consumption:read",
    "customer:valve:close",
)


def previous_tokens():
    return models.MedusaTokens(
        access_token="access-old",
        access_token_expires_at=time.time() - 10,
        refresh_token="refresh-old",
        refresh_token_expires_at=time.time() + 172800,
        session_id="session-test",
        customer_id="customer-test",
        scopes=SCOPES,
    )


async def exercise():
    rotations = 0
    requests = []
    cache = {}
    durable = {"tokens": previous_tokens(), "pending": None}
    dropped = False

    async def save_tokens(tokens):
        durable.update(tokens=tokens, pending=None)

    async def save_pending(attempt):
        durable.update(tokens=None, pending=attempt)

    async def capabilities(_request):
        return web.json_response(
            {
                "protocol": "medusa-ha-refresh-v1",
                "enabled": True,
                "recovery_window_seconds": 86400,
            }
        )

    async def recoverable(request):
        nonlocal rotations, dropped
        data = await request.json()
        identity = (request.headers["Idempotency-Key"], data["refresh_token"])
        requests.append(identity)
        assert durable["pending"] is not None, "Missing durable intent before POST"
        if identity not in cache:
            rotations += 1
            now = int(time.time())
            cache[identity] = {
                "protocol": "medusa-ha-refresh-v1",
                "token_type": "Bearer",
                "access_token": "access-new",
                "refresh_token": "refresh-new",
                "session_id": "session-test",
                "customer": {"id": "customer-test"},
                "scopes": list(SCOPES),
                "access_token_expires_in": 900,
                "refresh_token_expires_in": 172800,
                "access_token_expires_at": now + 900,
                "refresh_token_expires_at": now + 172800,
            }
        if not dropped:
            dropped = True
            # The server committed the rotation, but the client never receives
            # its HTTP response. A fresh request must recover this exact result.
            request.transport.close()
            return web.Response()
        return web.json_response(cache[identity])

    async def devices(request):
        assert request.headers["Authorization"] == "Bearer access-new"
        return web.json_response([])

    app = web.Application()
    app.router.add_get("/v1/auth/home-assistant/refresh-capabilities", capabilities)
    app.router.add_post("/v1/auth/home-assistant/refresh/recoverable", recoverable)
    app.router.add_get("/v1/home-assistant/devices", devices)
    runner = web.AppRunner(app)
    await runner.setup()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.setblocking(False)
    port = listener.getsockname()[1]
    site = web.SockSite(runner, listener)
    await site.start()
    try:
        async with ClientSession() as session:
            client = api.MedusaApiClient(
                session,
                base_url=f"http://127.0.0.1:{port}/v1",
                device_id="device-test",
                tokens=durable["tokens"],
                token_callback=save_tokens,
                refresh_attempt_callback=save_pending,
            )
            try:
                await client.async_get_devices()
            except api.MedusaConnectionError:
                pass
            else:
                raise AssertionError("Lost response was not reported")
            assert rotations == 1 and len(requests) == 1
            assert client.tokens is None and durable["pending"] is not None
            assert client.refresh_diagnostics["state"] == "retry_pending"
            attempt = durable["pending"]

            # Reconstruct the client as after process restart, without activating
            # any credential from the outstanding generation.
            restarted = api.MedusaApiClient(
                session,
                base_url=f"http://127.0.0.1:{port}/v1",
                device_id="device-test",
                pending_refresh=attempt,
                token_callback=save_tokens,
                refresh_attempt_callback=save_pending,
            )
            try:
                await restarted.async_get_devices()
            except api.MedusaConnectionError:
                pass
            else:
                raise AssertionError("Restart bypassed the saved recovery cooldown")
            assert rotations == 1 and len(requests) == 1

            # Time passes while Home Assistant is stopped. Recreating the
            # client must obey the saved UTC cooldown and then resume once.
            with patch.object(
                api.time, "time", return_value=attempt.retry_not_before + 1
            ):
                restarted = api.MedusaApiClient(
                    session,
                    base_url=f"http://127.0.0.1:{port}/v1",
                    device_id="device-test",
                    pending_refresh=attempt,
                    token_callback=save_tokens,
                    refresh_attempt_callback=save_pending,
                )
                assert await restarted.async_get_devices() == []
            assert rotations == 1 and len(requests) == 2
            assert requests[0] == requests[1]
            assert durable["pending"] is None
            assert durable["tokens"].refresh_token == "refresh-new"
            assert restarted.refresh_diagnostics["state"] == "idle"
    finally:
        await runner.cleanup()

    # A refused TCP connection proves that no HTTP request reached a server.
    # This legacy case may preserve the old generation for automatic retry.
    blocked = socket.socket()
    blocked.bind(("127.0.0.1", 0))
    blocked_port = blocked.getsockname()[1]
    original = previous_tokens()
    saved = []
    try:
        async with ClientSession() as session:
            legacy = api.MedusaApiClient(
                session,
                base_url=f"http://127.0.0.1:{blocked_port}/v1",
                device_id="device-test",
                tokens=original,
                token_callback=saved.append,
            )
            try:
                await legacy.async_get_devices()
            except api.MedusaConnectionError:
                pass
            else:
                raise AssertionError("TCP refusal was not reported")
            assert legacy.tokens == original and saved == [None, original]
            assert legacy.refresh_diagnostics["reason"] == "connection_not_sent"
    finally:
        blocked.close()

    print(
        json.dumps(
            {
                "lost_response_restart_recovered": True,
                "restart_preserved_cooldown": True,
                "refresh_posts": len(requests),
                "server_rotations": rotations,
                "legacy_connection_refusal_preserved_session": True,
                "device_commands": 0,
            }
        )
    )


if __name__ == "__main__":
    asyncio.run(exercise())
