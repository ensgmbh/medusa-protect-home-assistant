"""Unit tests for the asynchronous customer-scoped Medusa API client."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import time
import traceback
import types
import unittest
from collections import deque
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

INTEGRATION_PATH = Path(__file__).parents[1] / "custom_components" / "medusa_protect"


class StubClientError(Exception):
    """Minimal aiohttp client error used by the module under test."""


aiohttp = types.ModuleType("aiohttp")
aiohttp.ClientError = StubClientError
aiohttp.ClientResponse = object
aiohttp.ClientSession = object
aiohttp = sys.modules.setdefault("aiohttp", aiohttp)


class StubClientTimeout:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


if not hasattr(aiohttp, "ClientTimeout"):
    aiohttp.ClientTimeout = StubClientTimeout
if not hasattr(aiohttp, "ClientConnectorError"):
    aiohttp.ClientConnectorError = type(
        "ClientConnectorError", (aiohttp.ClientError,), {}
    )
if not hasattr(aiohttp, "ConnectionTimeoutError"):
    aiohttp.ConnectionTimeoutError = type(
        "ConnectionTimeoutError", (aiohttp.ClientError, TimeoutError), {}
    )
if not hasattr(aiohttp, "ClientConnectorCertificateError"):
    aiohttp.ClientConnectorCertificateError = type(
        "ClientConnectorCertificateError", (aiohttp.ClientConnectorError,), {}
    )

custom_components = sys.modules.setdefault(
    "custom_components", types.ModuleType("custom_components")
)
custom_components.__path__ = [str(INTEGRATION_PATH.parent)]
integration_package = types.ModuleType("custom_components.medusa_protect")
integration_package.__path__ = [str(INTEGRATION_PATH)]
sys.modules["custom_components.medusa_protect"] = integration_package

api = importlib.import_module("custom_components.medusa_protect.api")
models = importlib.import_module("custom_components.medusa_protect.models")


class FakeResponse:
    """Async response context manager with a JSON or text payload."""

    def __init__(
        self,
        status: int,
        text: str = "{}",
        headers: dict[str, str] | None = None,
    ):
        self.status = status
        self._text = text
        self.headers = headers or {}

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        return None


class DelayedResponse(FakeResponse):
    """Pause reading a response until a concurrency test releases it."""

    def __init__(
        self,
        status: int,
        text: str,
        *,
        entered: asyncio.Event,
        release: asyncio.Event,
    ) -> None:
        super().__init__(status, text)
        self._entered = entered
        self._release = release

    async def text(self) -> str:
        self._entered.set()
        await self._release.wait()
        return await super().text()


class FakeSession:
    """Record requests and return queued fake responses."""

    def __init__(self, *responses: FakeResponse):
        self.responses = deque(responses)
        self.calls: list[dict[str, object]] = []

    def request(self, method: str, url: str, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            raise AssertionError("Unexpected HTTP request")
        return self.responses.popleft()


def token_payload(**updates):
    """Documented HA token response with test-only credentials."""

    payload = {
        "access_token": "access-new",
        "access_token_expires_in": 900,
        "refresh_token": "refresh-new",
        "refresh_token_expires_in": 2592000,
        "token_type": "Bearer",
        "session_id": "session-1",
        "customer": {"id": "customer-1"},
        "scopes": [
            "customer:profile:read",
            "customer:devices:read",
            "customer:consumption:read",
            "customer:valve:close",
        ],
    }
    payload.update(updates)
    return payload


def token_response(**updates) -> FakeResponse:
    return FakeResponse(200, json.dumps(token_payload(**updates)))


def active_tokens(access_token="access-old", refresh_token="refresh-old"):
    return models.MedusaTokens(
        access_token=access_token,
        access_token_expires_at=time.time() + 900,
        refresh_token=refresh_token,
        session_id="session-1",
        customer_id="customer-1",
        refresh_token_expires_at=time.time() + 2592000,
    )


def expired_tokens(**updates):
    return replace(active_tokens(), access_token_expires_at=0, **updates)


class AuthenticationTests(unittest.IsolatedAsyncioTestCase):
    """Verify login, refresh and the single unauthorized retry."""

    async def test_login_uses_restricted_ha_contract_and_saves_tokens(self) -> None:
        session = FakeSession(token_response())
        callback = AsyncMock()
        client = api.MedusaApiClient(
            session,
            base_url="https://core.example.test/v1/",
            device_id="ha-installation-1",
            token_callback=callback,
        )

        tokens = await client.async_login(" USER@EXAMPLE.TEST ", "secret-value")

        self.assertEqual(tokens.access_token, "access-new")
        self.assertEqual(tokens.refresh_token, "refresh-new")
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0]["method"], "POST")
        self.assertEqual(
            session.calls[0]["url"],
            "https://core.example.test/v1/auth/home-assistant/login",
        )
        self.assertEqual(
            session.calls[0]["json"],
            {
                "email": "user@example.test",
                "password": "secret-value",
            },
        )
        self.assertEqual(
            session.calls[0]["headers"]["x-medusa-client"], "home-assistant"
        )
        self.assertNotIn("Authorization", session.calls[0]["headers"])
        self.assertFalse(session.calls[0]["allow_redirects"])
        callback.assert_awaited_once_with(tokens)

    async def test_refresh_rotates_pair_and_persists_disconnected_first(self) -> None:
        session = FakeSession(token_response())
        callback = AsyncMock()
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=expired_tokens(),
            token_callback=callback,
        )

        tokens = await client.async_refresh_tokens()

        self.assertEqual(tokens.refresh_token, "refresh-new")
        self.assertEqual(tokens.session_id, "session-1")
        self.assertEqual(tokens.customer_id, "customer-1")
        self.assertEqual(callback.await_args_list[0].args, (None,))
        self.assertEqual(callback.await_args_list[1].args, (tokens,))
        self.assertEqual(
            session.calls[0]["url"], f"{api.API_BASE_URL}/auth/home-assistant/refresh"
        )
        self.assertEqual(session.calls[0]["json"], {"refresh_token": "refresh-old"})
        self.assertNotIn("Authorization", session.calls[0]["headers"])
        self.assertFalse(session.calls[0]["allow_redirects"])

    async def test_refresh_without_refresh_token_fails_before_http(self) -> None:
        session = FakeSession()
        callback = AsyncMock()
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=expired_tokens(refresh_token=None),
            token_callback=callback,
        )

        with self.assertRaises(api.MedusaAuthenticationError):
            await client.async_refresh_tokens()

        self.assertEqual(session.calls, [])
        self.assertIsNone(client.tokens)
        callback.assert_awaited_once_with(None)

    async def test_unknown_or_invalid_refresh_outcome_requires_login(self) -> None:
        invalid_responses = [
            FakeResponse(401, '{"message":"secret-echo"}'),
            FakeResponse(403, '{"message":"secret-echo"}'),
            FakeResponse(429, '{"message":"secret-echo"}', {"Retry-After": "45"}),
            FakeResponse(500, '{"message":"secret-echo"}'),
            FakeResponse(200, "not-json"),
            token_response(refresh_token=None),
            token_response(refresh_token="refresh-old"),
            token_response(access_token="access-old"),
            token_response(customer={"id": "forged-customer"}),
            token_response(session_id="forged-session"),
        ]
        for response in invalid_responses:
            with self.subTest(response=response._text):
                session = FakeSession(response)
                callback = AsyncMock()
                client = api.MedusaApiClient(
                    session,
                    device_id="ha-installation-1",
                    tokens=expired_tokens(),
                    token_callback=callback,
                )
                with self.assertRaises(api.MedusaAuthenticationError):
                    await client.async_refresh_tokens()
                with self.assertRaises(api.MedusaAuthenticationError):
                    await client.async_get_devices()
                self.assertIsNone(client.tokens)
                self.assertEqual(len(session.calls), 1)
                callback.assert_awaited_once_with(None)

    async def test_parallel_refresh_timeout_invalidates_once_before_post(self) -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        stored = {"tokens": expired_tokens()}
        clears = []

        async def save(tokens):
            stored["tokens"] = tokens
            clears.append(tokens)

        class TimeoutResponse(FakeResponse):
            async def text(self):
                self_outer.assertIsNone(stored["tokens"])
                entered.set()
                await release.wait()
                raise TimeoutError("secret-echo")

        self_outer = self
        session = FakeSession(TimeoutResponse(200))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=stored["tokens"],
            token_callback=save,
        )
        first = asyncio.create_task(client.async_get_devices())
        await entered.wait()
        second = asyncio.create_task(client.async_get_devices())
        await asyncio.sleep(0)
        release.set()
        outcomes = await asyncio.gather(first, second, return_exceptions=True)
        self.assertTrue(
            all(isinstance(item, api.MedusaAuthenticationError) for item in outcomes)
        )
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(clears, [None])
        restarted = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=stored["tokens"],
        )
        with self.assertRaises(api.MedusaAuthenticationError):
            await restarted.async_get_devices()
        self.assertEqual(len(session.calls), 1)

    async def test_storage_failure_does_not_release_new_tokens(self) -> None:
        stored = {"tokens": expired_tokens()}
        callback_values = []

        async def save(tokens):
            callback_values.append(tokens)
            stored["tokens"] = tokens
            if tokens is not None:
                raise OSError("secret-echo")

        session = FakeSession(token_response())
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=stored["tokens"],
            token_callback=save,
        )
        with self.assertRaises(api.MedusaAuthenticationError) as raised:
            await client.async_refresh_tokens()
        self.assertNotIn(
            "secret-echo", "".join(traceback.format_exception(raised.exception))
        )
        self.assertIsNone(client.tokens)
        self.assertIsNone(stored["tokens"])
        self.assertEqual(len(callback_values), 3)
        self.assertIsNone(callback_values[-1])
        with self.assertRaises(api.MedusaAuthenticationError):
            await client.async_get_devices()
        self.assertEqual(len(session.calls), 1)

    async def test_failed_storage_invalidation_blocks_refresh_post(self) -> None:
        callback = AsyncMock(side_effect=OSError("secret-echo"))
        session = FakeSession()
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=expired_tokens(),
            token_callback=callback,
        )
        with self.assertRaises(api.MedusaAuthenticationError):
            await client.async_refresh_tokens()
        self.assertIsNone(client.tokens)
        self.assertEqual(session.calls, [])

    async def test_inflight_read_waits_for_successful_rotation(self) -> None:
        read_entered, read_release = asyncio.Event(), asyncio.Event()
        refresh_entered, refresh_release = asyncio.Event(), asyncio.Event()
        session = FakeSession(
            DelayedResponse(
                200,
                '{"id":"device-1"}',
                entered=read_entered,
                release=read_release,
            ),
            DelayedResponse(
                200,
                json.dumps(token_payload()),
                entered=refresh_entered,
                release=refresh_release,
            ),
            FakeResponse(200, "[]"),
        )
        client = api.MedusaApiClient(
            session, device_id="installation-1", tokens=active_tokens()
        )
        reading = asyncio.create_task(client.async_get_device("device-1"))
        await read_entered.wait()
        client._tokens = replace(client.tokens, access_token_expires_at=0)
        refreshing = asyncio.create_task(client.async_get_devices())
        await refresh_entered.wait()
        read_release.set()
        await asyncio.sleep(0)
        self.assertFalse(reading.done())
        refresh_release.set()
        device, devices = await asyncio.gather(reading, refreshing)
        self.assertEqual(device.device_id, "device-1")
        self.assertEqual(devices, [])
        self.assertEqual(len(session.calls), 3)

    async def test_get_retries_once_after_401_with_refreshed_token(self) -> None:
        session = FakeSession(
            FakeResponse(401, '{"message":"expired"}'),
            token_response(),
            FakeResponse(200, '{"id":"device-1","is_offline":false}'),
        )
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        device = await client.async_get_device("device-1")

        self.assertEqual(device.device_id, "device-1")
        device_calls = [
            call for call in session.calls if call["url"].endswith("/device-1")
        ]
        self.assertEqual(len(device_calls), 2)
        self.assertEqual(
            device_calls[0]["headers"]["Authorization"], "Bearer access-old"
        )
        self.assertEqual(
            device_calls[1]["headers"]["Authorization"], "Bearer access-new"
        )
        self.assertEqual(
            [call["url"] for call in session.calls].count(
                f"{api.API_BASE_URL}/auth/home-assistant/refresh"
            ),
            1,
        )

    async def test_second_401_is_not_retried_again(self) -> None:
        session = FakeSession(
            FakeResponse(401, '{"message":"expired"}'),
            token_response(),
            FakeResponse(401, '{"message":"still expired"}'),
        )
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaAuthenticationError, "HTTP 401"):
            await client.async_get_device("device-1")

        self.assertEqual(len(session.calls), 3)

    async def test_delayed_parallel_401_uses_one_refresh(self) -> None:
        first_entered = asyncio.Event()
        first_release = asyncio.Event()
        second_entered = asyncio.Event()
        second_release = asyncio.Event()
        session = FakeSession(
            DelayedResponse(
                401,
                '{"message":"expired"}',
                entered=first_entered,
                release=first_release,
            ),
            DelayedResponse(
                401,
                '{"message":"expired"}',
                entered=second_entered,
                release=second_release,
            ),
            token_response(),
            FakeResponse(200, '{"id":"device-1","is_offline":false}'),
            FakeResponse(200, '{"id":"device-2","is_offline":false}'),
        )
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        first = asyncio.create_task(client.async_get_device("device-1"))
        await first_entered.wait()
        second = asyncio.create_task(client.async_get_device("device-2"))
        await second_entered.wait()

        first_release.set()
        self.assertEqual((await first).device_id, "device-1")
        second_release.set()
        self.assertEqual((await second).device_id, "device-2")

        refresh_calls = [
            call
            for call in session.calls
            if call["url"] == f"{api.API_BASE_URL}/auth/home-assistant/refresh"
        ]
        self.assertEqual(len(refresh_calls), 1)
        retried_device_calls = [
            call
            for call in session.calls
            if "/home-assistant/devices/device-" in call["url"]
            and call["headers"]["Authorization"] == "Bearer access-new"
        ]
        self.assertEqual(len(retried_device_calls), 2)

    async def test_login_never_forwards_credentials_through_redirect(self) -> None:
        session = FakeSession(
            FakeResponse(
                307,
                '{"message":"moved"}',
                headers={"Location": "https://other.example.test/login"},
            )
        )
        client = api.MedusaApiClient(session, device_id="ha-installation-1")

        with self.assertRaisesRegex(api.MedusaApiError, "unexpected redirect"):
            await client.async_login("user@example.test", "secret-value")

        self.assertEqual(len(session.calls), 1)
        self.assertFalse(session.calls[0]["allow_redirects"])

    async def test_invalid_auth_metadata_and_token_lifetimes_are_rejected(self) -> None:
        changes = [
            {"access_token": " "},
            {"access_token": "token\r\ninjected-header"},
            {"refresh_token": "unexpected whitespace"},
            {"refresh_token": None},
            {"session_id": ""},
            {"customer": {}},
            {"token_type": "Basic"},
            {"scopes": ["admin"]},
            {"scopes": token_payload()["scopes"] + ["view_devices_all"]},
            {"scopes": token_payload()["scopes"] + ["customer:valve:close"]},
            {"scopes": [{"customer:profile:read": True}]},
        ]
        for key in ("access_token_expires_in", "refresh_token_expires_in"):
            for value in (
                True,
                "900",
                "not-a-number",
                float("nan"),
                float("inf"),
                0,
                -1,
            ):
                changes.append({key: value})
        for change in changes:
            with self.subTest(change=change):
                with self.assertRaises(api.MedusaAuthenticationError):
                    api.MedusaApiClient._parse_tokens(token_payload(**change))


class CustomerDeviceTests(unittest.IsolatedAsyncioTestCase):
    """Verify customer-scoped discovery and response parsing."""

    async def test_customer_profile_must_match_login_customer(self) -> None:
        session = FakeSession(FakeResponse(200, '{"id":"different-customer"}'))
        callback = AsyncMock()
        client = api.MedusaApiClient(
            session,
            device_id="installation-1",
            tokens=active_tokens(),
            token_callback=callback,
        )
        with self.assertRaisesRegex(api.MedusaAuthenticationError, "did not match"):
            await client.async_get_customer()
        self.assertIsNone(client.tokens)
        callback.assert_awaited_once_with(None)

    async def test_detail_identity_must_match_requested_device(self) -> None:
        session = FakeSession(FakeResponse(200, '{"id":"different-device"}'))
        client = api.MedusaApiClient(
            session, device_id="installation-1", tokens=active_tokens()
        )
        with self.assertRaisesRegex(api.MedusaApiError, "invalid device detail"):
            await client.async_get_device("device-1")

    async def test_device_discovery_uses_restricted_ha_path(self) -> None:
        session = FakeSession(
            FakeResponse(
                200,
                '[{"id":"device-1","is_offline":false},{"title":"missing id"}]',
            )
        )
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        devices = await client.async_get_devices()

        self.assertEqual([device.device_id for device in devices], ["device-1"])
        self.assertEqual(
            session.calls[0]["url"], f"{api.API_BASE_URL}/home-assistant/devices"
        )

    async def test_customer_identity_uses_authenticated_customer_scope(self) -> None:
        session = FakeSession(
            FakeResponse(
                200,
                '{"id":"customer-1","name":"Example","email":"a@example.test"}',
            )
        )
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        customer = await client.async_get_customer()

        self.assertEqual(customer.customer_id, "customer-1")
        self.assertEqual(customer.email, "a@example.test")
        self.assertEqual(
            session.calls[0]["url"], f"{api.API_BASE_URL}/home-assistant/profile"
        )

    async def test_authenticated_read_without_tokens_fails_before_http(self) -> None:
        session = FakeSession()
        client = api.MedusaApiClient(session, device_id="ha-installation-1")

        with self.assertRaisesRegex(api.MedusaAuthenticationError, "not authenticated"):
            await client.async_get_devices()

        self.assertEqual(session.calls, [])

    async def test_direct_empty_list_is_a_valid_device_response(self) -> None:
        session = FakeSession(FakeResponse(200, "[]"))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        self.assertEqual(await client.async_get_devices(), [])

    async def test_scalar_device_response_is_rejected(self) -> None:
        session = FakeSession(FakeResponse(200, '"not-a-list"'))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaApiError, "invalid device list"):
            await client.async_get_devices()

    async def test_unknown_device_list_schema_is_rejected(self) -> None:
        session = FakeSession(FakeResponse(200, '{"data":{"items":[]}}'))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaApiError, "invalid device list"):
            await client.async_get_devices()

    async def test_all_malformed_devices_are_rejected(self) -> None:
        session = FakeSession(FakeResponse(200, '[{"title":"missing id"}]'))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaApiError, "no valid devices"):
            await client.async_get_devices()

    async def test_malformed_device_detail_is_wrapped_as_api_error(self) -> None:
        session = FakeSession(FakeResponse(200, '{"title":"missing id"}'))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaApiError, "invalid device detail"):
            await client.async_get_device("device-1")

    async def test_consumption_request_and_parser(self) -> None:
        session = FakeSession(
            FakeResponse(200, '[{"timestamp":1788904800,"cold":10,"hot":2.5}]')
        )
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )
        local_timezone = ZoneInfo("Europe/Vienna")
        start = datetime(2026, 9, 9, tzinfo=local_timezone)
        end = datetime(2026, 9, 10, tzinfo=local_timezone)

        consumption = await client.async_get_consumption(
            "device-1",
            start=start,
            end=end,
            timezone_name="Europe/Vienna",
            local_timezone=local_timezone,
        )

        self.assertEqual(consumption[0].total_liters, 12.5)
        self.assertEqual(consumption[0].day, start.date())
        self.assertEqual(
            session.calls[0]["url"],
            f"{api.API_BASE_URL}/home-assistant/devices/device-1/consumption",
        )
        self.assertEqual(
            session.calls[0]["params"],
            {
                "from": "1788904800",
                "to": "1788991200",
                "truncate": "day",
                "timezone": "Europe/Vienna",
            },
        )

    async def test_consumption_rejects_naive_datetime_before_http(self) -> None:
        session = FakeSession()
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            await client.async_get_consumption(
                "device-1",
                start=datetime(2026, 9, 9),
                end=datetime(2026, 9, 10, tzinfo=timezone.utc),
                timezone_name="Europe/Vienna",
                local_timezone=timezone.utc,
            )

        self.assertEqual(session.calls, [])

    async def test_unknown_consumption_schema_is_not_reported_as_zero(self) -> None:
        session = FakeSession(FakeResponse(200, '{"data":{"total":12.5}}'))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )
        start = datetime(2026, 9, 9, tzinfo=timezone.utc)
        end = datetime(2026, 9, 10, tzinfo=timezone.utc)

        with self.assertRaisesRegex(api.MedusaApiError, "invalid consumption"):
            await client.async_get_consumption(
                "device-1",
                start=start,
                end=end,
                timezone_name="Europe/Vienna",
                local_timezone=timezone.utc,
            )

    async def test_malformed_consumption_item_is_not_silently_skipped(self) -> None:
        session = FakeSession(
            FakeResponse(200, '[{"timestamp":1788904800,"amount":12.5}]')
        )
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )
        start = datetime(2026, 9, 9, tzinfo=timezone.utc)
        end = datetime(2026, 9, 10, tzinfo=timezone.utc)

        with self.assertRaisesRegex(api.MedusaApiError, "malformed consumption"):
            await client.async_get_consumption(
                "device-1",
                start=start,
                end=end,
                timezone_name="Europe/Vienna",
                local_timezone=timezone.utc,
            )


class HourlyConsumptionTests(unittest.IsolatedAsyncioTestCase):
    """Hourly reads use only customer scope and never invent coverage metadata."""

    start = datetime(2026, 9, 9, 9, tzinfo=timezone.utc)
    end = datetime(2026, 9, 9, 10, tzinfo=timezone.utc)

    def bucket(self, **changes):
        return {
            "timestamp": int(self.start.timestamp()),
            "interval_end": int(self.end.timestamp()),
            "cold": 120,
            "hot": 0,
            "cold_complete": True,
            "hot_complete": True,
            "cold_state": "known",
            "hot_state": "known",
            "telemetry_state": "current",
            "data_updated_at": "2026-09-09T10:03:00Z",
            "allocation_method": "linear_between_meter_observations",
            **changes,
        }

    def client(self, payload, *, status=200):
        session = FakeSession(FakeResponse(status, json.dumps(payload)))
        client = api.MedusaApiClient(
            session, device_id="installation-1", tokens=active_tokens()
        )
        return client, session

    async def test_exact_hour_is_requested_in_utc_and_complete_zero_is_valid(self):
        client, session = self.client([self.bucket(cold=0)])
        result = await client.async_get_hourly_consumption(
            "device-1", start=self.start, end=self.end
        )
        self.assertEqual(result[0].total_liters, 0)
        self.assertEqual(result[0].average_liters_per_minute, 0)
        self.assertEqual(len(session.calls), 1)
        call = session.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(
            call["url"],
            f"{api.API_BASE_URL}/home-assistant/devices/device-1/consumption",
        )
        self.assertEqual(
            call["params"],
            {
                "from": str(int(self.start.timestamp())),
                "to": str(int(self.end.timestamp())),
                "truncate": "hour",
                "timezone": "UTC",
            },
        )

    async def test_empty_legacy_or_partial_response_has_no_hourly_value(self):
        for payload in (
            [],
            [{"timestamp": int(self.start.timestamp()), "cold": 120, "hot": 0}],
            [self.bucket(hot_complete=False)],
            [self.bucket(cold_state="unknown")],
        ):
            with self.subTest(payload=payload):
                client, session = self.client(payload)
                self.assertEqual(
                    await client.async_get_hourly_consumption(
                        "device-1", start=self.start, end=self.end
                    ),
                    [],
                )
                self.assertEqual(len(session.calls), 1)

    async def test_invalid_hourly_response_remains_an_error_not_zero(self):
        for payload in (
            "not-a-list",
            {"data": {"total": 120}},
            [self.bucket(cold=True)],
            [self.bucket(cold=-1)],
            [self.bucket(), self.bucket()],
            [self.bucket(interval_end=int(self.end.timestamp()) + 1)],
        ):
            with self.subTest(payload=payload):
                client, session = self.client(payload)
                with self.assertRaises(api.MedusaApiError):
                    await client.async_get_hourly_consumption(
                        "device-1", start=self.start, end=self.end
                    )
                self.assertEqual(len(session.calls), 1)

    async def test_invalid_interval_is_rejected_before_http(self):
        for start, end in (
            (self.start.replace(tzinfo=None), self.end),
            (self.start, self.end.replace(hour=11)),
            (self.end, self.start),
        ):
            with self.subTest(start=start, end=end):
                client, session = self.client([])
                with self.assertRaises(ValueError):
                    await client.async_get_hourly_consumption(
                        "device-1", start=start, end=end
                    )
                self.assertEqual(session.calls, [])

    async def test_access_error_is_not_converted_to_missing_coverage(self):
        client, session = self.client({}, status=403)
        with self.assertRaises(api.MedusaForbiddenError):
            await client.async_get_hourly_consumption(
                "device-1", start=self.start, end=self.end
            )
        self.assertEqual(len(session.calls), 1)

    async def test_device_detail_keeps_the_explicit_resettable_counter(self):
        observed = datetime.now(timezone.utc) - timedelta(minutes=1)
        client, _session = self.client(
            {
                "id": "device-1",
                "telemetry_state": "current",
                "total_volume_liters": 1200.5,
                "total_volume_at": observed.isoformat(),
                "total_volume_semantics": "resettable_meter",
                "total_volume_state": "current",
                "total_volume_epoch": "11111111-1111-4111-8111-111111111111",
            }
        )
        device = await client.async_get_device("device-1")
        self.assertEqual(device.total_volume_liters, 1200.5)
        self.assertEqual(
            device.total_volume_at,
            observed,
        )


class SessionRevokeTests(unittest.IsolatedAsyncioTestCase):
    """Verify removal uses only the dedicated HA session endpoint."""

    async def test_revoke_expects_204_and_clears_local_tokens(self):
        session = FakeSession(FakeResponse(204, ""))
        callback = AsyncMock()
        client = api.MedusaApiClient(
            session,
            device_id="installation-1",
            tokens=active_tokens(),
            token_callback=callback,
        )
        await client.async_revoke_session()
        self.assertEqual(
            session.calls[0]["url"], f"{api.API_BASE_URL}/auth/home-assistant/revoke"
        )
        self.assertEqual(session.calls[0]["method"], "POST")
        self.assertIsNone(session.calls[0]["json"])
        self.assertFalse(session.calls[0]["allow_redirects"])
        self.assertIsNone(client.tokens)
        callback.assert_awaited_once_with(None)

    async def test_revoke_refreshes_expired_token_before_post(self):
        session = FakeSession(token_response(), FakeResponse(204, ""))
        client = api.MedusaApiClient(
            session, device_id="installation-1", tokens=expired_tokens()
        )
        await client.async_revoke_session()
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(
            session.calls[1]["headers"]["Authorization"], "Bearer access-new"
        )
        self.assertIsNone(client.tokens)

    async def test_failed_revoke_clears_locally_and_never_retries_post(self):
        for status in (200, 401, 403, 429, 500):
            with self.subTest(status=status):
                session = FakeSession(FakeResponse(status))
                callback = AsyncMock()
                client = api.MedusaApiClient(
                    session,
                    device_id="installation-1",
                    tokens=active_tokens(),
                    token_callback=callback,
                )
                with self.assertRaises(api.MedusaApiError):
                    await client.async_revoke_session()
                self.assertEqual(len(session.calls), 1)
                self.assertIsNone(client.tokens)
                callback.assert_awaited_once_with(None)


class ValveCommandTests(unittest.IsolatedAsyncioTestCase):
    """Close once, recover by reading, and never infer physical confirmation."""

    device_id = "11111111-1111-4111-8111-111111111111"
    command_id = "22222222-2222-4222-8222-222222222222"
    idempotency_key = "33333333-3333-4333-8333-333333333333"

    async def test_bound_recovery_rejects_terminal_timestamp_after_last_update(self):
        payload = self.payload(state="unknown", terminal_at="2026-10-22T11:00:00.000Z")
        session = FakeSession(FakeResponse(200, json.dumps(payload)))
        client = api.MedusaApiClient(
            session,
            base_url=api.API_ENVIRONMENTS["development"],
            device_id="installation-1",
            tokens=active_tokens(),
        )
        with self.assertRaises(api.MedusaApiError) as raised:
            await client.async_get_command_by_key(
                self.device_id,
                idempotency_key=self.idempotency_key,
                expected_customer_id="customer-1",
                expected_environment="development",
            )
        self.assertEqual(
            api.command_diagnostic(raised.exception), ("command_response_invalid", 200)
        )
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0]["method"], "GET")

    async def test_bound_recovery_preserves_identity_and_key_across_401_refresh(self):
        session = FakeSession(
            FakeResponse(401),
            token_response(),
            FakeResponse(200, json.dumps(self.payload())),
        )
        client = api.MedusaApiClient(
            session,
            base_url=api.API_ENVIRONMENTS["development"],
            device_id="installation-1",
            tokens=active_tokens(),
        )
        result = await client.async_get_command_by_key(
            self.device_id,
            idempotency_key=self.idempotency_key,
            expected_customer_id="customer-1",
            expected_environment="development",
        )
        self.assertEqual(result.command_id, self.command_id)
        self.assertEqual(
            [call["method"] for call in session.calls], ["GET", "POST", "GET"]
        )
        self.assertTrue(
            session.calls[1]["url"].endswith("/auth/home-assistant/refresh")
        )
        self.assertEqual(session.calls[0]["url"], session.calls[2]["url"])
        for index in (0, 2):
            self.assertEqual(
                session.calls[index]["headers"]["Idempotency-Key"], self.idempotency_key
            )

    async def test_bound_recovery_rejects_wrong_identity_before_any_request(self):
        for customer_id, environment in (
            ("other", "development"),
            (None, "development"),
            ("customer-1", None),
            ("customer-1", "production"),
        ):
            with self.subTest(customer_id=customer_id, environment=environment):
                session = FakeSession()
                client = api.MedusaApiClient(
                    session,
                    base_url=api.API_ENVIRONMENTS["development"],
                    device_id="installation-1",
                    tokens=active_tokens(),
                )
                with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
                    await client.async_get_command(
                        self.command_id,
                        device_id=self.device_id,
                        expected_customer_id=customer_id,
                        expected_environment=environment,
                    )
                self.assertEqual(
                    raised.exception.diagnostic_code, "recovery_identity_mismatch"
                )
                self.assertEqual(session.calls, [])

    async def test_recovery_rejects_account_swap_during_get_or_before_401_retry(self):
        for status in (200, 401):
            with self.subTest(status=status):
                entered, release = asyncio.Event(), asyncio.Event()
                response = DelayedResponse(
                    status, json.dumps(self.payload()), entered=entered, release=release
                )
                session = FakeSession(response)
                client = api.MedusaApiClient(
                    session,
                    base_url=api.API_ENVIRONMENTS["development"],
                    device_id="installation-1",
                    tokens=active_tokens(),
                )
                task = asyncio.create_task(
                    client.async_get_command_by_key(
                        self.device_id,
                        idempotency_key=self.idempotency_key,
                        expected_customer_id="customer-1",
                        expected_environment="development",
                    )
                )
                await asyncio.wait_for(entered.wait(), 1)
                client._tokens = replace(active_tokens(), customer_id="other-customer")
                release.set()
                with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
                    await task
                self.assertEqual(
                    raised.exception.diagnostic_code, "recovery_identity_mismatch"
                )
                self.assertEqual(len(session.calls), 1)
                self.assertEqual(session.calls[0]["method"], "GET")

    def payload(self, **updates):
        payload = {
            "command_id": self.command_id,
            "correlation_id": self.command_id,
            "device_id": self.device_id,
            "state": "queued",
            "created_at": "2026-10-22T10:00:00.000Z",
            "updated_at": "2026-10-22T10:00:00.000Z",
            "delivered_at": None,
            "confirmed_at": None,
            "terminal_at": None,
        }
        payload.update(updates)
        return payload

    def client(self, session, *, tokens=None):
        return api.MedusaApiClient(
            session,
            base_url="https://core.example.test/v1",
            device_id="installation-1",
            tokens=active_tokens() if tokens is None else tokens,
        )

    async def test_close_posts_empty_body_once_with_uuid_and_requires_202(self):
        session = FakeSession(FakeResponse(202, json.dumps(self.payload())))
        result = await self.client(session).async_close_valve(
            self.device_id, idempotency_key=self.idempotency_key
        )
        self.assertEqual(result.command_id, self.command_id)
        self.assertEqual(result.state, "queued")
        self.assertFalse(result.is_confirmed)
        self.assertEqual(len(session.calls), 1)
        call = session.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(
            call["url"],
            f"https://core.example.test/v1/home-assistant/devices/{self.device_id}/valve/close",
        )
        self.assertEqual(call["json"], {})
        self.assertEqual(call["headers"]["Idempotency-Key"], self.idempotency_key)
        self.assertEqual(call["headers"]["x-medusa-client"], "home-assistant")
        self.assertEqual(call["headers"]["Authorization"], "Bearer access-old")
        self.assertFalse(call["allow_redirects"])

    async def test_close_http_errors_and_wrong_success_status_never_retry(self):
        for status in (200, 204, 301, 307, 400, 401, 403, 404, 409, 422, 500, 503):
            with self.subTest(status=status):
                session = FakeSession(
                    FakeResponse(status, '{"message":"secret-echo access-old"}')
                )
                client = self.client(session)
                with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
                    await client.async_close_valve(
                        self.device_id, idempotency_key=self.idempotency_key
                    )
                self.assertEqual(len(session.calls), 1)
                self.assertFalse(raised.exception.rate_limited)
                expected = {
                    401: "authentication_required",
                    403: "access_denied",
                    500: "server_error",
                    503: "server_error",
                }.get(status, "unexpected_http_status")
                self.assertEqual(
                    api.command_diagnostic(raised.exception), (expected, status)
                )
                rendered = "".join(traceback.format_exception(raised.exception))
                self.assertNotIn("secret-echo", rendered)
                self.assertNotIn("access-old", rendered)
                if status == 401:
                    self.assertIsNone(client.tokens)

    async def test_close_rate_limit_retains_cooldown_without_replaying(self):
        session = FakeSession(FakeResponse(429, "{}", {"Retry-After": "43"}))
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
            await self.client(session).async_close_valve(
                self.device_id, idempotency_key=self.idempotency_key
            )
        self.assertTrue(raised.exception.rate_limited)
        self.assertEqual(raised.exception.retry_after, 43)
        self.assertEqual(
            api.command_diagnostic(raised.exception), ("rate_limited", 429)
        )
        self.assertEqual(len(session.calls), 1)

    async def test_close_transport_failure_never_retries_or_exposes_raw_error(self):
        class FailingResponse(FakeResponse):
            def __init__(self, error):
                super().__init__(202)
                self.error = error

            async def text(self):
                raise self.error

        for error in (
            TimeoutError("secret-echo"),
            api.ClientError("secret-echo"),
            OSError("secret-echo"),
            UnicodeDecodeError("utf8", b"secret-echo\xff", 0, 1, "secret-echo"),
        ):
            with self.subTest(error=type(error).__name__):
                session = FakeSession(FailingResponse(error))
                with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
                    await self.client(session).async_close_valve(
                        self.device_id, idempotency_key=self.idempotency_key
                    )
                self.assertEqual(len(session.calls), 1)
                expected = (
                    ("command_response_invalid", 202)
                    if isinstance(error, UnicodeDecodeError)
                    else ("transport_error", None)
                )
                self.assertEqual(api.command_diagnostic(raised.exception), expected)
                self.assertNotIn(
                    "secret-echo", "".join(traceback.format_exception(raised.exception))
                )

    async def test_close_cancellation_propagates_without_a_second_request(self):
        class CancelledResponse(FakeResponse):
            async def text(self):
                raise asyncio.CancelledError

        session = FakeSession(CancelledResponse(202))
        with self.assertRaises(asyncio.CancelledError):
            await self.client(session).async_close_valve(
                self.device_id, idempotency_key=self.idempotency_key
            )
        self.assertEqual(len(session.calls), 1)

    async def test_close_rejects_missing_unknown_or_mismatched_command_response(self):
        for payload in (
            {},
            [],
            {"data": self.payload()},
            self.payload(device_id=self.command_id),
            self.payload(state="done"),
            self.payload(state="confirmed"),
            self.payload(confirmed_at="secret-echo"),
        ):
            with self.subTest(payload=payload):
                session = FakeSession(FakeResponse(202, json.dumps(payload)))
                with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
                    await self.client(session).async_close_valve(
                        self.device_id, idempotency_key=self.idempotency_key
                    )
                self.assertEqual(len(session.calls), 1)
                self.assertEqual(
                    api.command_diagnostic(raised.exception),
                    ("command_response_invalid", 202),
                )

    async def test_both_lookups_reject_invalid_records_without_exposing_payload(self):
        for by_key in (False, True):
            for payload in (
                {},
                [],
                {"data": self.payload()},
                self.payload(extra="secret-echo"),
                self.payload(device_id=self.command_id),
                self.payload(state="secret-echo"),
                self.payload(confirmed_at="secret-echo"),
            ):
                with self.subTest(by_key=by_key, payload=payload):
                    session = FakeSession(FakeResponse(200, json.dumps(payload)))
                    client = self.client(session)
                    with self.assertRaises(api.MedusaApiError) as raised:
                        if by_key:
                            await client.async_get_command_by_key(
                                self.device_id, idempotency_key=self.idempotency_key
                            )
                        else:
                            await client.async_get_command(
                                self.command_id, device_id=self.device_id
                            )
                    self.assertEqual(
                        api.command_diagnostic(raised.exception),
                        ("command_response_invalid", 200),
                    )
                    self.assertEqual(
                        [call["method"] for call in session.calls], ["GET"]
                    )
                    rendered = "".join(traceback.format_exception(raised.exception))
                    for secret in (
                        "secret-echo",
                        self.device_id,
                        self.command_id,
                        self.idempotency_key,
                    ):
                        self.assertNotIn(secret, rendered)

    async def test_unreadable_lookup_response_is_invalid_even_after_auth_refresh(self):
        class InvalidTextResponse(FakeResponse):
            async def text(self):
                raise UnicodeDecodeError(
                    "utf8", b"secret-echo\xff", 0, 1, "secret-echo"
                )

        for by_key in (False, True):
            with self.subTest(by_key=by_key):
                session = FakeSession(
                    FakeResponse(401), token_response(), InvalidTextResponse(200)
                )
                client = self.client(session)
                with self.assertRaises(api.MedusaApiError) as raised:
                    if by_key:
                        await client.async_get_command_by_key(
                            self.device_id, idempotency_key=self.idempotency_key
                        )
                    else:
                        await client.async_get_command(
                            self.command_id, device_id=self.device_id
                        )
                self.assertEqual(
                    api.command_diagnostic(raised.exception),
                    ("command_response_invalid", 200),
                )
                self.assertEqual(
                    [call["method"] for call in session.calls], ["GET", "POST", "GET"]
                )
                self.assertTrue(
                    session.calls[1]["url"].endswith("/auth/home-assistant/refresh")
                )
                self.assertNotIn(
                    "secret-echo", "".join(traceback.format_exception(raised.exception))
                )

    async def test_success_status_with_invalid_json_is_a_command_response_error(self):
        for action in ("close", "command", "by_key"):
            with self.subTest(action=action):
                status = 202 if action == "close" else 200
                session = FakeSession(FakeResponse(status, "secret-echo not JSON"))
                client = self.client(session)
                with self.assertRaises(api.MedusaApiError) as raised:
                    if action == "close":
                        await client.async_close_valve(
                            self.device_id, idempotency_key=self.idempotency_key
                        )
                    elif action == "command":
                        await client.async_get_command(
                            self.command_id, device_id=self.device_id
                        )
                    else:
                        await client.async_get_command_by_key(
                            self.device_id, idempotency_key=self.idempotency_key
                        )
                self.assertEqual(
                    api.command_diagnostic(raised.exception),
                    ("command_response_invalid", status),
                )
                self.assertEqual(len(session.calls), 1)
                self.assertNotIn(
                    "secret-echo", "".join(traceback.format_exception(raised.exception))
                )

    async def test_session_change_after_close_preserves_unknown_outcome_and_safe_code(
        self,
    ):
        payload = self.payload()

        class SessionChangingResponse(FakeResponse):
            async def text(self):
                client._tokens = replace(active_tokens(), session_id="other-session")
                return json.dumps(payload)

        session = FakeSession(SessionChangingResponse(202))
        client = self.client(session)
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
            await client.async_close_valve(
                self.device_id, idempotency_key=self.idempotency_key
            )
        self.assertEqual(
            api.command_diagnostic(raised.exception), ("session_mismatch", 202)
        )
        self.assertEqual(len(session.calls), 1)

    async def test_close_refreshes_before_sending_but_never_replays_close(self):
        session = FakeSession(
            token_response(), FakeResponse(202, json.dumps(self.payload()))
        )
        await self.client(session, tokens=expired_tokens()).async_close_valve(
            self.device_id, idempotency_key=self.idempotency_key
        )
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(
            session.calls[0]["url"].endswith("/auth/home-assistant/refresh")
        )
        self.assertNotIn("Idempotency-Key", session.calls[0]["headers"])
        self.assertEqual(
            session.calls[1]["headers"]["Authorization"], "Bearer access-new"
        )

    async def test_failed_auth_preflight_does_not_submit_a_close(self):
        session = FakeSession(FakeResponse(401))
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await self.client(session, tokens=expired_tokens()).async_close_valve(
                self.device_id, idempotency_key=self.idempotency_key
            )
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(
            session.calls[0]["url"].endswith("/auth/home-assistant/refresh")
        )

    async def test_get_status_requires_same_device_and_command(self):
        for updates in (
            {"device_id": self.command_id},
            {"command_id": self.device_id},
            {"state": "confirmed"},
        ):
            with self.subTest(updates=updates):
                session = FakeSession(
                    FakeResponse(200, json.dumps(self.payload(**updates)))
                )
                with self.assertRaisesRegex(api.MedusaApiError, "invalid command"):
                    await self.client(session).async_get_command(
                        self.command_id, device_id=self.device_id
                    )
                self.assertEqual([call["method"] for call in session.calls], ["GET"])

    async def test_get_status_accepts_explicit_timestamped_confirmation(self):
        payload = self.payload(
            state="confirmed",
            updated_at="2026-10-22T10:00:10.000Z",
            confirmed_at="2026-10-22T10:00:09.000Z",
            terminal_at="2026-10-22T10:00:09.000Z",
        )
        session = FakeSession(FakeResponse(200, json.dumps(payload)))
        result = await self.client(session).async_get_command(
            self.command_id, device_id=self.device_id
        )
        self.assertTrue(result.is_confirmed)
        self.assertEqual(
            session.calls[0]["url"],
            f"https://core.example.test/v1/home-assistant/commands/{self.command_id}",
        )
        self.assertNotIn("Idempotency-Key", session.calls[0]["headers"])

    async def test_lookup_by_key_preserves_header_through_single_401_refresh(self):
        session = FakeSession(
            FakeResponse(401),
            token_response(),
            FakeResponse(200, json.dumps(self.payload())),
        )
        result = await self.client(session).async_get_command_by_key(
            self.device_id, idempotency_key=self.idempotency_key
        )
        self.assertEqual(result.command_id, self.command_id)
        self.assertEqual(
            [call["method"] for call in session.calls], ["GET", "POST", "GET"]
        )
        for index in (0, 2):
            call = session.calls[index]
            self.assertEqual(call["headers"]["Idempotency-Key"], self.idempotency_key)
            self.assertEqual(
                call["url"],
                f"https://core.example.test/v1/home-assistant/devices/{self.device_id}/commands/by-idempotency-key",
            )
            self.assertIsNone(call["json"])
        self.assertNotIn("Idempotency-Key", session.calls[1]["headers"])

    async def test_lookup_404_is_distinct_even_after_refresh_and_never_creates(self):
        for refreshed in (False, True):
            with self.subTest(refreshed=refreshed):
                responses = [FakeResponse(404, '{"message":"secret-echo"}')]
                if refreshed:
                    responses = [FakeResponse(401), token_response(), *responses]
                session = FakeSession(*responses)
                with self.assertRaises(api.MedusaCommandNotFoundError) as raised:
                    await self.client(session).async_get_command_by_key(
                        self.device_id, idempotency_key=self.idempotency_key
                    )
                self.assertNotIn("secret-echo", str(raised.exception))
                self.assertEqual(
                    api.command_diagnostic(raised.exception), ("command_not_found", 404)
                )
                self.assertFalse(
                    any("valve/close" in call["url"] for call in session.calls)
                )
                self.assertEqual(len(session.calls), 3 if refreshed else 1)

    async def test_command_lookups_preserve_auth_and_rate_limit_errors(self):
        session = FakeSession(FakeResponse(429, "{}", {"Retry-After": "55"}))
        with self.assertRaises(api.MedusaRateLimitError) as raised:
            await self.client(session).async_get_command(
                self.command_id, device_id=self.device_id
            )
        self.assertEqual(raised.exception.retry_after, 55)
        self.assertEqual(
            api.command_diagnostic(raised.exception), ("rate_limited", 429)
        )
        self.assertEqual(len(session.calls), 1)

        session = FakeSession(FakeResponse(401), token_response(), FakeResponse(401))
        with self.assertRaises(api.MedusaAuthenticationError) as raised:
            await self.client(session).async_get_command_by_key(
                self.device_id, idempotency_key=self.idempotency_key
            )
        self.assertEqual(
            [call["method"] for call in session.calls], ["GET", "POST", "GET"]
        )
        self.assertEqual(
            api.command_diagnostic(raised.exception), ("authentication_required", 401)
        )

    async def test_invalid_idempotency_key_is_rejected_before_auth_or_network(self):
        for key in (
            "",
            "not-a-uuid",
            self.idempotency_key + "\r\nAuthorization: secret",
            None,
        ):
            with self.subTest(key=key):
                session = FakeSession()
                client = self.client(session, tokens=expired_tokens())
                for action in (
                    client.async_close_valve,
                    client.async_get_command_by_key,
                ):
                    with self.assertRaisesRegex(api.MedusaApiError, "idempotency key"):
                        await action(self.device_id, idempotency_key=key)
                self.assertEqual(session.calls, [])

    async def test_extra_headers_cannot_replace_authorization_or_client(self):
        for headers in (
            {"Authorization": "Bearer attacker"},
            {"x-medusa-client": "mobile"},
            {
                "Idempotency-Key": self.idempotency_key,
                "Authorization": "Bearer attacker",
            },
        ):
            session = FakeSession()
            with self.assertRaisesRegex(api.MedusaApiError, "Unsupported"):
                await self.client(session)._request(
                    "GET", "/home-assistant/profile", extra_headers=headers
                )
            self.assertEqual(session.calls, [])

    async def test_public_client_has_no_generic_command_and_open_fails_closed(self):
        client = api.MedusaApiClient(FakeSession(), device_id="installation-1")
        self.assertFalse(hasattr(client, "async_set_valve"))
        with self.assertRaises(api.MedusaForbiddenError):
            await client.async_open_valve(
                self.device_id, idempotency_key=self.idempotency_key
            )

    def test_scopes_accept_exact_legacy_or_new_contract_only(self):
        original = token_payload()["scopes"]
        for scopes in (original, [*original, "customer:valve:open"]):
            tokens = api.MedusaApiClient._parse_tokens(token_payload(scopes=scopes))
            self.assertEqual(tokens.scopes, tuple(scopes))
        for scopes in (
            ["customer:valve:open"],
            [*original, "admin"],
            [*original, "customer:valve:open", "customer:valve:open"],
        ):
            with self.assertRaises(api.MedusaAuthenticationError):
                api.MedusaApiClient._parse_tokens(token_payload(scopes=scopes))

    async def test_open_requires_known_environment_and_separate_scope_and_posts_once(
        self,
    ):
        token = replace(
            active_tokens(),
            scopes=tuple(token_payload()["scopes"] + ["customer:valve:open"]),
        )
        for url, tokens, allowed in (
            (api.API_ENVIRONMENTS["development"], token, True),
            (api.API_BASE_URL, token, True),
            (api.API_BASE_URL, active_tokens(), False),
            (api.API_BASE_URL + "/other", token, False),
            (api.API_ENVIRONMENTS["development"] + "/other", token, False),
            (api.API_ENVIRONMENTS["development"], active_tokens(), False),
        ):
            with self.subTest(url=url, allowed=allowed):
                session = FakeSession(FakeResponse(202, json.dumps(self.payload())))
                client = api.MedusaApiClient(
                    session, base_url=url, device_id="installation-1", tokens=tokens
                )
                self.assertEqual(client.can_open_valve, allowed)
                if not allowed:
                    with self.assertRaises(api.MedusaForbiddenError):
                        await client.async_open_valve(
                            self.device_id, idempotency_key=self.idempotency_key
                        )
                    self.assertEqual(session.calls, [])
                    continue
                result = await client.async_open_valve(
                    self.device_id, idempotency_key=self.idempotency_key
                )
                self.assertEqual(result.state, "queued")
                self.assertEqual(len(session.calls), 1)
                self.assertEqual(session.calls[0]["method"], "POST")
                self.assertTrue(session.calls[0]["url"].endswith("/valve/open"))
                self.assertEqual(session.calls[0]["json"], {})
                self.assertEqual(
                    session.calls[0]["headers"]["Idempotency-Key"], self.idempotency_key
                )

    async def test_open_errors_never_retry_and_scope_loss_before_dispatch_blocks(self):
        token = replace(
            active_tokens(),
            scopes=tuple(token_payload()["scopes"] + ["customer:valve:open"]),
        )
        for status in (200, 400, 401, 403, 409, 429, 500, 202):
            with self.subTest(status=status):
                session = FakeSession(FakeResponse(status, "{}"))
                client = api.MedusaApiClient(
                    session,
                    base_url=api.API_ENVIRONMENTS["production"],
                    device_id="installation-1",
                    tokens=token,
                )
                with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
                    await client.async_open_valve(
                        self.device_id, idempotency_key=self.idempotency_key
                    )
                self.assertEqual(len(session.calls), 1)
        session = FakeSession(token_response())
        client = api.MedusaApiClient(
            session,
            base_url=api.API_ENVIRONMENTS["production"],
            device_id="installation-1",
            tokens=replace(token, access_token_expires_at=0),
        )
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await client.async_open_valve(
                self.device_id, idempotency_key=self.idempotency_key
            )
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0]["url"].endswith("/refresh"))

    async def test_cancelling_open_during_auth_refresh_never_dispatches_valve_post(
        self,
    ):
        entered, release = asyncio.Event(), asyncio.Event()
        scopes = token_payload()["scopes"] + ["customer:valve:open"]
        response = DelayedResponse(
            200,
            json.dumps(token_payload(scopes=scopes)),
            entered=entered,
            release=release,
        )
        session = FakeSession(response)
        client = api.MedusaApiClient(
            session,
            base_url=api.API_ENVIRONMENTS["production"],
            device_id="installation-1",
            tokens=replace(expired_tokens(), scopes=tuple(scopes)),
        )
        task = asyncio.create_task(
            client.async_open_valve(
                self.device_id, idempotency_key=self.idempotency_key
            )
        )
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIsNone(client.tokens)
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0]["url"].endswith("/refresh"))


class CommandDiagnosticTests(unittest.TestCase):
    """Diagnostic metadata never serializes arbitrary values or exception text."""

    def test_fixed_type_classification_never_uses_error_text(self):
        for error, expected in (
            (api.MedusaApiError("access-old"), "outcome_unknown"),
            (ValueError("access-old"), "outcome_unknown"),
            (api.MedusaCommandNotFoundError("access-old"), "command_not_found"),
            (api.MedusaAuthenticationError("access-old"), "authentication_required"),
            (api.MedusaForbiddenError("access-old"), "access_denied"),
            (api.MedusaRateLimitError("access-old"), "rate_limited"),
            (
                api.MedusaCommandOutcomeUnknownError("access-old", rate_limited=True),
                "rate_limited",
            ),
            (api.MedusaServerError("access-old"), "server_error"),
            (api.MedusaConnectionError("access-old"), "transport_error"),
            (TimeoutError("access-old"), "transport_error"),
            (api.ClientError("access-old"), "transport_error"),
            (OSError("access-old"), "transport_error"),
        ):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(api.command_diagnostic(error), (expected, None))

    def test_invalid_metadata_is_not_retained_or_returned(self):
        for invalid in ("secret-echo", ["access_denied"], True, None, {}, 404):
            with self.subTest(code=invalid):
                error = api.MedusaApiError("private", diagnostic_code=invalid)
                self.assertEqual(error.diagnostic_code, "outcome_unknown")
                self.assertEqual(
                    api.command_diagnostic(error), ("outcome_unknown", None)
                )
        for invalid in ("403", "secret-echo", True, False, 99, 600, 403.0, [], {}):
            with self.subTest(status=invalid):
                error = api.MedusaApiError("private", http_status=invalid)
                self.assertIsNone(error.http_status)
                self.assertEqual(
                    api.command_diagnostic(error), ("outcome_unknown", None)
                )
        error.diagnostic_code = "access-old"
        error.http_status = "refresh-old"
        self.assertEqual(api.command_diagnostic(error), ("outcome_unknown", None))

    def test_only_fixed_codes_and_numeric_status_are_returned(self):
        for code in (
            "command_response_invalid",
            "command_not_found",
            "authentication_required",
            "access_denied",
            "rate_limited",
            "transport_error",
            "server_error",
            "unexpected_http_status",
            "session_mismatch",
            "journal_unavailable",
            "outcome_unknown",
        ):
            with self.subTest(code=code):
                error = api.MedusaApiError(
                    "secret-echo", diagnostic_code=code, http_status=403
                )
                self.assertEqual(api.command_diagnostic(error), (code, 403))


class HttpFailureTests(unittest.IsolatedAsyncioTestCase):
    """Verify status, transport and rate-limit failures retain safe semantics."""

    async def test_response_decoding_errors_are_redacted_and_preserve_status(self):
        class InvalidTextResponse(FakeResponse):
            async def text(self):
                raise UnicodeDecodeError(
                    "utf-8", b"secret-echo\xff", 0, 1, "secret-echo"
                )

        for status, error in (
            (200, api.MedusaApiError),
            (403, api.MedusaForbiddenError),
            (429, api.MedusaRateLimitError),
        ):
            with self.subTest(status=status):
                session = FakeSession(InvalidTextResponse(status))
                client = api.MedusaApiClient(
                    session, device_id="installation-1", tokens=active_tokens()
                )
                with self.assertRaises(error) as raised:
                    await client.async_get_devices()
                rendered = "".join(traceback.format_exception(raised.exception))
                self.assertNotIn("secret-echo", rendered)
                self.assertNotIn("UnicodeDecodeError", rendered)
                self.assertEqual(len(session.calls), 1)

    async def test_unreadable_refresh_response_requires_login_without_retry(self):
        class InvalidCharsetResponse(FakeResponse):
            async def text(self):
                raise LookupError("secret-echo-invalid-charset")

        session = FakeSession(InvalidCharsetResponse(200))
        callback = AsyncMock()
        client = api.MedusaApiClient(
            session,
            device_id="installation-1",
            tokens=expired_tokens(),
            token_callback=callback,
        )
        with self.assertRaises(api.MedusaAuthenticationError) as raised:
            await client.async_get_devices()
        self.assertNotIn(
            "secret-echo", "".join(traceback.format_exception(raised.exception))
        )
        self.assertIsNone(client.tokens)
        callback.assert_awaited_once_with(None)
        self.assertEqual(len(session.calls), 1)

    async def test_error_bodies_and_redirects_cannot_leak_credentials(self):
        for status in (400, 403, 429, 500, 307):
            for body in (
                '{"message":"access-old refresh-old secret-password"}',
                "access-old refresh-old secret-password",
            ):
                with self.subTest(status=status, body=body):
                    session = FakeSession(FakeResponse(status, body))
                    client = api.MedusaApiClient(
                        session, device_id="installation-1", tokens=active_tokens()
                    )
                    with self.assertRaises(api.MedusaApiError) as raised:
                        await client.async_get_devices()
                    text = "".join(traceback.format_exception(raised.exception))
                    for secret in ("access-old", "refresh-old", "secret-password"):
                        self.assertNotIn(secret, text)
                    self.assertEqual(len(session.calls), 1)
                    self.assertFalse(session.calls[0]["allow_redirects"])

    async def test_read_rate_limit_keeps_retry_after_and_does_not_retry(self):
        session = FakeSession(
            FakeResponse(429, '{"message":"secret-echo"}', {"Retry-After": "43"})
        )
        client = api.MedusaApiClient(
            session, device_id="installation-1", tokens=active_tokens()
        )
        with self.assertRaises(api.MedusaRateLimitError) as raised:
            await client.async_get_devices()
        self.assertEqual(raised.exception.retry_after, 43)
        self.assertEqual(len(session.calls), 1)

    async def test_forbidden_customer_resource_is_distinct(self) -> None:
        session = FakeSession(FakeResponse(403, '{"detail":"not your device"}'))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaForbiddenError, "HTTP 403"):
            await client.async_get_device("device-1")

    async def test_generic_client_error_uses_http_status_fallback(self) -> None:
        session = FakeSession(FakeResponse(422, "{}"))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaApiError, "HTTP 422"):
            await client.async_get_device("device-1")

    async def test_plain_text_error_body_is_not_exposed(self) -> None:
        session = FakeSession(FakeResponse(400, "invalid request body"))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaApiError, "HTTP 400"):
            await client.async_get_device("device-1")

    async def test_empty_success_body_does_not_become_a_device_list(self) -> None:
        session = FakeSession(FakeResponse(200, ""))
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaApiError, "invalid device list"):
            await client.async_get_devices()

    async def test_transport_error_is_wrapped_without_retry(self) -> None:
        class FailingSession:
            calls = 0

            def request(self, *_args, **_kwargs):
                self.calls += 1
                raise StubClientError("connection dropped")

        session = FailingSession()
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=active_tokens(),
        )

        with self.assertRaisesRegex(api.MedusaConnectionError, "unavailable"):
            await client.async_get_device("device-1")

        self.assertEqual(session.calls, 1)

    def test_retry_after_supports_missing_integer_date_and_invalid_values(self) -> None:
        self.assertIsNone(api.MedusaApiClient._retry_after(FakeResponse(429)))
        self.assertEqual(
            api.MedusaApiClient._retry_after(
                FakeResponse(429, headers={"Retry-After": "-5"})
            ),
            0,
        )
        self.assertGreater(
            api.MedusaApiClient._retry_after(
                FakeResponse(
                    429,
                    headers={"Retry-After": "Wed, 09 Sep 2099 12:00:00 GMT"},
                )
            ),
            0,
        )
        self.assertIsNone(
            api.MedusaApiClient._retry_after(
                FakeResponse(429, headers={"Retry-After": "not-a-date"})
            )
        )


def capability_response(**updates):
    payload = {
        "protocol": "medusa-ha-refresh-v1",
        "enabled": True,
        "recovery_window_seconds": 86400,
    }
    payload.update(updates)
    return FakeResponse(200, json.dumps(payload))


def recovery_payload(**updates):
    payload = token_payload(
        protocol="medusa-ha-refresh-v1",
        access_token_expires_at=int(time.time()) + 900,
        refresh_token_expires_at=int(time.time()) + 2592000,
    )
    payload.update(updates)
    return payload


def recovery_response(**updates):
    return FakeResponse(200, json.dumps(recovery_payload(**updates)))


def pending_attempt(**updates):
    now = time.time()
    fields = {
        "tokens": expired_tokens(),
        "idempotency_key": "11111111-1111-4111-8111-111111111111",
        "started_at": now - 1,
        "recovery_expires_at": now + 86399,
    }
    fields.update(updates)
    return api.MedusaRefreshAttempt(**fields)


@contextmanager
def after_refresh_backoff(seconds=301):
    wall = time.time() + seconds
    monotonic = time.monotonic() + seconds
    with (
        patch.object(api.time, "time", return_value=wall),
        patch.object(api.time, "monotonic", return_value=monotonic),
    ):
        yield


class FailingReadResponse(FakeResponse):
    async def text(self):
        raise TimeoutError("secret-echo")


class ConnectorFailureResponse(FakeResponse):
    def __init__(self, error):
        super().__init__(200)
        self.error = error

    async def __aenter__(self):
        raise self.error


class RefreshRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """Recover exactly one durable transaction, without replaying valve commands."""

    def client(self, session, **kwargs):
        kwargs.setdefault("tokens", expired_tokens())
        kwargs.setdefault("token_callback", AsyncMock())
        kwargs.setdefault("refresh_attempt_callback", AsyncMock())
        return api.MedusaApiClient(session, device_id="ha-installation-1", **kwargs)

    async def test_capability_failure_never_falls_back_to_legacy_post(self):
        for response in (
            FakeResponse(503),
            FakeResponse(429, headers={"Retry-After": "45"}),
            FailingReadResponse(200),
            FakeResponse(401),
        ):
            with self.subTest(status=response.status):
                session = FakeSession(response)
                client = self.client(session)
                previous = client.tokens
                with self.assertRaises(api.MedusaConnectionError):
                    await client.async_refresh_tokens()
                self.assertIs(client.tokens, previous)
                self.assertIsNone(client._pending_refresh)
                with self.assertRaises(api.MedusaConnectionError):
                    await client.async_refresh_tokens()
                self.assertEqual(len(session.calls), 1)
                self.assertEqual(session.calls[0]["method"], "GET")
                self.assertNotIn("Authorization", session.calls[0]["headers"])
                self.assertEqual(
                    client.refresh_diagnostics["reason"], "capability_unavailable"
                )

    async def test_only_explicit_capability_absence_uses_legacy(self):
        for response in (FakeResponse(404), capability_response(enabled=False)):
            session = FakeSession(response, token_response())
            persist = AsyncMock()
            client = self.client(session, refresh_attempt_callback=persist)
            result = await client.async_refresh_tokens()
            self.assertEqual(result.access_token, "access-new")
            self.assertTrue(session.calls[1]["url"].endswith("/refresh"))
            self.assertNotIn("Idempotency-Key", session.calls[1]["headers"])
            persist.assert_not_called()

    async def test_malformed_capability_is_not_downgraded(self):
        for updates in (
            {"enabled": 1},
            {"protocol": "other"},
            {"recovery_window_seconds": 86401},
            {"recovery_window_seconds": True},
            {"recovery_window_seconds": None},
        ):
            with self.subTest(updates=updates):
                session = FakeSession(capability_response(**updates))
                client = self.client(session)
                with self.assertRaises(api.MedusaConnectionError):
                    await client.async_refresh_tokens()
                self.assertEqual(len(session.calls), 1)
                self.assertEqual(
                    client.refresh_diagnostics["reason"], "capability_invalid"
                )

    async def test_pending_is_durable_before_post_and_pair_is_committed(self):
        persisted = []
        committed = []

        class CheckResponse(FakeResponse):
            async def __aenter__(inner):
                self.assertEqual(len(persisted), 1)
                self.assertIsNone(client.tokens)
                self.assertEqual(committed, [])
                return inner

        async def persist(attempt):
            persisted.append(attempt)

        async def commit(tokens):
            committed.append(tokens)

        payload = recovery_payload()
        session = FakeSession(
            capability_response(), CheckResponse(200, json.dumps(payload))
        )
        client = self.client(
            session, token_callback=commit, refresh_attempt_callback=persist
        )
        result = await client.async_refresh_tokens()
        self.assertEqual(committed, [result])
        self.assertEqual(
            result.access_token_expires_at, payload["access_token_expires_at"]
        )
        self.assertIsNone(client._pending_refresh)
        call = session.calls[1]
        self.assertTrue(call["url"].endswith("/refresh/recoverable"))
        self.assertEqual(
            call["headers"]["Idempotency-Key"], persisted[0].idempotency_key
        )
        self.assertEqual(call["json"], {"refresh_token": "refresh-old"})
        self.assertFalse(call["allow_redirects"])
        self.assertLess(call["timeout"].connect, client._request_timeout)
        self.assertEqual(client.refresh_diagnostics["state"], "idle")

    async def test_lost_response_reuses_exact_key_after_backoff(self):
        session = FakeSession(
            capability_response(), FailingReadResponse(200), recovery_response()
        )
        persist = AsyncMock()
        commit = AsyncMock()
        client = self.client(
            session, token_callback=commit, refresh_attempt_callback=persist
        )
        with self.assertRaises(api.MedusaConnectionError) as raised:
            await client.async_refresh_tokens()
        self.assertNotIn(
            "secret-echo", "".join(traceback.format_exception(raised.exception))
        )
        self.assertIsNone(client.tokens)
        self.assertIsNotNone(client._pending_refresh)
        commit.assert_not_called()
        for _ in range(3):
            with self.assertRaises(api.MedusaConnectionError):
                await client.async_refresh_tokens()
        self.assertEqual(len(session.calls), 2)
        with after_refresh_backoff():
            result = await client.async_refresh_tokens()
        self.assertEqual(result.access_token, "access-new")
        self.assertEqual(session.calls[1]["json"], session.calls[2]["json"])
        self.assertEqual(session.calls[1]["headers"], session.calls[2]["headers"])
        self.assertEqual(persist.await_count, 2)
        self.assertEqual(
            persist.await_args_list[0].args[0].idempotency_key,
            persist.await_args_list[1].args[0].idempotency_key,
        )
        commit.assert_awaited_once()

    async def test_restart_pending_takes_priority_over_capability_or_active_tokens(
        self,
    ):
        attempt = pending_attempt()
        session = FakeSession(recovery_response())
        persist = AsyncMock()
        client = self.client(
            session,
            tokens=active_tokens(),
            pending_refresh=attempt,
            refresh_attempt_callback=persist,
        )
        self.assertIsNone(client.tokens)
        await client.async_refresh_tokens()
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0]["url"].endswith("/refresh/recoverable"))
        self.assertEqual(
            session.calls[0]["headers"]["Idempotency-Key"], attempt.idempotency_key
        )
        persist.assert_not_called()

    async def test_recoverable_server_rate_and_corrupt_response_keep_pending(self):
        cases = (
            (FakeResponse(503), "server_error"),
            (FakeResponse(429, headers={"Retry-After": "80"}), "rate_limited"),
            (FakeResponse(404), "unexpected_http_status"),
            (FakeResponse(200, "not-json"), "invalid_token_response"),
            (recovery_response(protocol="other"), "invalid_token_response"),
            (
                recovery_response(customer={"id": "another-customer"}),
                "invalid_rotation",
            ),
            (recovery_response(session_id="another-session"), "invalid_rotation"),
            (recovery_response(refresh_token="refresh-old"), "invalid_rotation"),
        )
        for response, reason in cases:
            with self.subTest(reason=reason, status=response.status):
                attempt = pending_attempt()
                commit = AsyncMock()
                session = FakeSession(response)
                client = self.client(
                    session, pending_refresh=attempt, token_callback=commit
                )
                with self.assertRaises(api.MedusaConnectionError):
                    await client.async_refresh_tokens()
                self.assertEqual(
                    client._pending_refresh.idempotency_key, attempt.idempotency_key
                )
                self.assertEqual(client._pending_refresh.tokens, attempt.tokens)
                self.assertIsNone(client.tokens)
                commit.assert_not_called()
                self.assertEqual(client.refresh_diagnostics["reason"], reason)
                if response.status == 429:
                    self.assertGreaterEqual(
                        client.refresh_diagnostics["retry_after"], 79
                    )
                self.assertEqual(len(session.calls), 1)

    async def test_rejected_recovery_requires_durable_reauthentication(self):
        for status in (401, 403):
            commit = AsyncMock()
            session = FakeSession(FakeResponse(status, '{"message":"secret-echo"}'))
            client = self.client(
                session, pending_refresh=pending_attempt(), token_callback=commit
            )
            with self.assertRaises(api.MedusaAuthenticationError):
                await client.async_refresh_tokens()
            commit.assert_awaited_once_with(None)
            self.assertIsNone(client._pending_refresh)
            self.assertEqual(client.refresh_diagnostics["state"], "reauth_required")
            self.assertEqual(client.refresh_diagnostics["http_status"], status)
            self.assertEqual(len(session.calls), 1)

    async def test_expired_or_extended_pending_never_sends(self):
        now = time.time()
        for attempt in (
            pending_attempt(started_at=now - 3, recovery_expires_at=now - 1),
            pending_attempt(started_at=now - 1, recovery_expires_at=now + 86401),
            pending_attempt(idempotency_key="not-a-uuid"),
            pending_attempt(
                recovery_expires_at=now + 100,
                tokens=replace(expired_tokens(), refresh_token_expires_at=now + 50),
            ),
        ):
            commit = AsyncMock()
            session = FakeSession()
            client = self.client(
                session, pending_refresh=attempt, token_callback=commit
            )
            with self.assertRaises(api.MedusaAuthenticationError):
                await client.async_refresh_tokens()
            self.assertEqual(session.calls, [])
            commit.assert_awaited_once_with(None)

    async def test_cancelled_refresh_retains_durable_attempt(self):
        entered, release = asyncio.Event(), asyncio.Event()
        response = DelayedResponse(
            200, json.dumps(recovery_payload()), entered=entered, release=release
        )
        session = FakeSession(capability_response(), response)
        commit = AsyncMock()
        client = self.client(session, token_callback=commit)
        task = asyncio.create_task(client.async_refresh_tokens())
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        attempt = client._pending_refresh
        self.assertIsNotNone(attempt)
        self.assertIsNone(client.tokens)
        commit.assert_not_called()
        restarted_session = FakeSession(recovery_response())
        restarted = self.client(restarted_session, pending_refresh=attempt)
        with self.assertRaises(api.MedusaConnectionError):
            await restarted.async_refresh_tokens()
        self.assertEqual(restarted_session.calls, [])
        with after_refresh_backoff():
            await restarted.async_refresh_tokens()
        self.assertEqual(
            session.calls[1]["headers"], restarted_session.calls[0]["headers"]
        )

    async def test_retry_after_survives_restart_without_a_new_key_or_early_request(
        self,
    ):
        persisted = []

        async def persist(attempt):
            persisted.append(attempt)

        first_session = FakeSession(
            capability_response(), FakeResponse(429, headers={"Retry-After": "300"})
        )
        first = self.client(first_session, refresh_attempt_callback=persist)
        with self.assertRaises(api.MedusaConnectionError):
            await first.async_refresh_tokens()
        attempt = persisted[-1]
        self.assertGreaterEqual(attempt.retry_not_before, time.time() + 299)
        second_session = FakeSession(recovery_response())
        second = self.client(second_session, pending_refresh=attempt)
        with self.assertRaises(api.MedusaConnectionError):
            await second.async_refresh_tokens()
        self.assertEqual(second_session.calls, [])
        with after_refresh_backoff(301):
            await second.async_refresh_tokens()
        self.assertEqual(
            first_session.calls[1]["headers"], second_session.calls[0]["headers"]
        )
        self.assertEqual(
            first_session.calls[1]["json"], second_session.calls[0]["json"]
        )

    async def test_failed_cooldown_write_blocks_http_until_persisted(self):
        persist = AsyncMock(side_effect=[OSError("secret-echo"), None])
        first_attempt = pending_attempt()
        session = FakeSession(
            FakeResponse(429, headers={"Retry-After": "90"}), recovery_response()
        )
        client = self.client(
            session, pending_refresh=first_attempt, refresh_attempt_callback=persist
        )
        with self.assertRaises(api.MedusaConnectionError):
            await client.async_refresh_tokens()
        updated = client._pending_refresh
        self.assertGreater(updated.retry_not_before, time.time())
        with self.assertRaises(api.MedusaConnectionError):
            await client.async_refresh_tokens()
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(persist.await_args_list[0].args, (updated,))
        self.assertEqual(persist.await_args_list[1].args, (updated,))
        with after_refresh_backoff():
            await client.async_refresh_tokens()
        self.assertEqual(session.calls[0]["headers"], session.calls[1]["headers"])

    async def test_unconfirmed_local_commit_is_recoverable_without_tombstone(self):
        response = recovery_payload()
        commit = AsyncMock(side_effect=[OSError("secret-echo"), None])
        attempt = pending_attempt()
        session = FakeSession(
            FakeResponse(200, json.dumps(response)),
        )
        client = self.client(session, pending_refresh=attempt, token_callback=commit)
        with self.assertRaises(api.MedusaConnectionError):
            await client.async_refresh_tokens()
        self.assertIs(client._pending_refresh, attempt)
        self.assertIsNone(client.tokens)
        self.assertEqual(client.refresh_diagnostics["reason"], "storage_unavailable")
        client._refresh_retry_at = 0
        await client.async_refresh_tokens()
        self.assertEqual(commit.await_args_list[0].args, commit.await_args_list[1].args)
        self.assertTrue(
            all(call.args[0] is not None for call in commit.await_args_list)
        )
        self.assertEqual(len(session.calls), 1)

    async def test_old_inflight_read_during_pending_recovery_is_temporary_not_reauth(
        self,
    ):
        entered, release = asyncio.Event(), asyncio.Event()
        session = FakeSession(
            DelayedResponse(
                200,
                '{"id":"device-1","is_offline":false}',
                entered=entered,
                release=release,
            ),
            capability_response(),
            FailingReadResponse(200),
        )
        client = self.client(session, tokens=active_tokens())
        reading = asyncio.create_task(client.async_get_device("device-1"))
        await entered.wait()
        client._tokens = replace(client.tokens, access_token_expires_at=0)
        with self.assertRaises(api.MedusaConnectionError):
            await client.async_refresh_tokens()
        release.set()
        with self.assertRaises(api.MedusaConnectionError):
            await reading
        self.assertIsNotNone(client._pending_refresh)
        self.assertEqual(client.refresh_diagnostics["state"], "retry_pending")
        self.assertEqual(len(session.calls), 3)

    async def test_pending_write_failure_never_dispatches_until_verified(self):
        persist = AsyncMock(side_effect=[OSError("secret-echo"), None])
        session = FakeSession(capability_response(), recovery_response())
        client = self.client(session, refresh_attempt_callback=persist)
        with self.assertRaises(api.MedusaConnectionError):
            await client.async_refresh_tokens()
        self.assertEqual(len(session.calls), 1)
        attempt = client._pending_refresh
        client._refresh_retry_at = 0
        await client.async_refresh_tokens()
        self.assertEqual(persist.await_args_list[0].args, (attempt,))
        self.assertEqual(persist.await_args_list[1].args, (attempt,))
        self.assertEqual(len(session.calls), 2)

    async def test_parallel_callers_share_one_rotation(self):
        entered, release = asyncio.Event(), asyncio.Event()
        session = FakeSession(
            capability_response(),
            DelayedResponse(
                200, json.dumps(recovery_payload()), entered=entered, release=release
            ),
        )
        client = self.client(session)
        first = asyncio.create_task(client.async_refresh_tokens())
        await entered.wait()
        second = asyncio.create_task(client.async_refresh_tokens())
        await asyncio.sleep(0)
        release.set()
        a, b = await asyncio.gather(first, second)
        self.assertEqual(a, b)
        self.assertEqual(len(session.calls), 2)

    async def test_expired_access_replay_is_committed_without_extension_then_rotated_once(
        self,
    ):
        expiry = int(time.time()) - 100
        first = recovery_payload(
            access_token_expires_at=expiry, access_token_expires_in=0
        )
        second = recovery_payload(
            access_token="access-next", refresh_token="refresh-next"
        )
        session = FakeSession(
            FakeResponse(200, json.dumps(first)),
            FakeResponse(200, json.dumps(second)),
            FakeResponse(200, "[]"),
        )
        commit = AsyncMock()
        persist = AsyncMock()
        client = self.client(
            session,
            pending_refresh=pending_attempt(),
            token_callback=commit,
            refresh_attempt_callback=persist,
        )
        self.assertEqual(await client.async_get_devices(), [])
        self.assertEqual(
            commit.await_args_list[0].args[0].access_token_expires_at, expiry
        )
        self.assertEqual(commit.await_args_list[1].args[0].access_token, "access-next")
        self.assertEqual(session.calls[0]["json"], {"refresh_token": "refresh-old"})
        self.assertEqual(session.calls[1]["json"], {"refresh_token": "refresh-new"})
        self.assertNotEqual(
            session.calls[0]["headers"]["Idempotency-Key"],
            session.calls[1]["headers"]["Idempotency-Key"],
        )
        self.assertEqual(
            session.calls[2]["headers"]["Authorization"], "Bearer access-next"
        )
        persist.assert_awaited_once()

    async def test_two_expired_responses_never_loop_or_send_customer_request(self):
        expiry = int(time.time()) - 100
        session = FakeSession(
            recovery_response(access_token_expires_at=expiry),
            recovery_response(
                access_token="access-next",
                refresh_token="refresh-next",
                access_token_expires_at=expiry,
            ),
        )
        client = self.client(session, pending_refresh=pending_attempt())
        with self.assertRaises(api.MedusaConnectionError):
            await client.async_get_devices()
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(
            all(call["url"].endswith("/refresh/recoverable") for call in session.calls)
        )
        self.assertEqual(client.tokens.access_token_expires_at, expiry)
        self.assertEqual(client.refresh_diagnostics["reason"], "access_expired")

    async def test_close_after_recovery_is_sent_once_and_401_never_replayed(self):
        session = FakeSession(recovery_response(), FakeResponse(401))
        client = self.client(session, pending_refresh=pending_attempt())
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await client.async_close_valve(
                "22222222-2222-4222-8222-222222222222",
                idempotency_key="33333333-3333-4333-8333-333333333333",
            )
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(
            sum(call["url"].endswith("/valve/close") for call in session.calls), 1
        )

    async def test_pending_failure_during_close_never_sends_valve_post(self):
        session = FakeSession(FailingReadResponse(200))
        client = self.client(session, pending_refresh=pending_attempt())
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await client.async_close_valve(
                "22222222-2222-4222-8222-222222222222",
                idempotency_key="33333333-3333-4333-8333-333333333333",
            )
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0]["url"].endswith("/refresh/recoverable"))

    async def test_legacy_only_proven_unsent_errors_restore_credentials(self):
        key = types.SimpleNamespace(host="core.example.test", port=443, ssl=True)
        errors = (
            aiohttp.ClientConnectorError(key, OSError("secret-echo")),
            aiohttp.ConnectionTimeoutError("secret-echo"),
        )
        for error in errors:
            session = FakeSession(ConnectorFailureResponse(error), token_response())
            commit = AsyncMock()
            previous = expired_tokens()
            client = api.MedusaApiClient(
                session,
                device_id="ha-installation-1",
                tokens=previous,
                token_callback=commit,
            )
            with self.assertRaises(api.MedusaConnectionError):
                await client.async_refresh_tokens()
            self.assertIs(client.tokens, previous)
            self.assertEqual(
                [call.args[0] for call in commit.await_args_list], [None, previous]
            )
            with self.assertRaises(api.MedusaConnectionError):
                await client.async_refresh_tokens()
            self.assertEqual(len(session.calls), 1)
            client._refresh_retry_at = 0
            await client.async_refresh_tokens()
            self.assertEqual(client.tokens.access_token, "access-new")

    async def test_legacy_tls_failure_is_not_classified_as_retryable_connector_error(
        self,
    ):
        key = types.SimpleNamespace(host="core.example.test", port=443, ssl=True)
        error = aiohttp.ClientConnectorCertificateError(key, ValueError("secret-echo"))
        client = api.MedusaApiClient(
            FakeSession(ConnectorFailureResponse(error)),
            device_id="ha-installation-1",
            tokens=expired_tokens(),
            token_callback=AsyncMock(),
        )
        with self.assertRaises(api.MedusaAuthenticationError):
            await client.async_refresh_tokens()
        self.assertIsNone(client.tokens)
        self.assertEqual(client.refresh_diagnostics["reason"], "tls_error")

    async def test_connector_named_failure_after_response_started_is_not_safe_to_replay(
        self,
    ):
        class LateFailureResponse(FakeResponse):
            async def text(inner):
                raise aiohttp.ConnectionTimeoutError("secret-echo")

        session = FakeSession(LateFailureResponse(200))
        commit = AsyncMock()
        client = api.MedusaApiClient(
            session,
            device_id="ha-installation-1",
            tokens=expired_tokens(),
            token_callback=commit,
        )
        with self.assertRaises(api.MedusaAuthenticationError):
            await client.async_refresh_tokens()
        self.assertIsNone(client.tokens)
        commit.assert_awaited_once_with(None)
        self.assertEqual(len(session.calls), 1)

    async def test_open_refresh_scope_loss_prevents_any_valve_request(self):
        scopes = tuple(token_payload()["scopes"] + ["customer:valve:open"])
        session = FakeSession(capability_response(), recovery_response())
        client = self.client(session, tokens=replace(expired_tokens(), scopes=scopes))
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await client.async_open_valve(
                "22222222-2222-4222-8222-222222222222",
                idempotency_key="33333333-3333-4333-8333-333333333333",
            )
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(
            all("/auth/home-assistant/" in call["url"] for call in session.calls)
        )

    async def test_open_post_after_recovery_is_never_replayed_on_401(self):
        scopes = tuple(token_payload()["scopes"] + ["customer:valve:open"])
        session = FakeSession(
            capability_response(),
            recovery_response(scopes=list(scopes)),
            FakeResponse(401),
        )
        client = self.client(session, tokens=replace(expired_tokens(), scopes=scopes))
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await client.async_open_valve(
                "22222222-2222-4222-8222-222222222222",
                idempotency_key="33333333-3333-4333-8333-333333333333",
            )
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(
            sum(call["url"].endswith("/valve/open") for call in session.calls), 1
        )

    async def test_diagnostics_contain_no_recovery_identifiers_or_raw_errors(self):
        attempt = pending_attempt()
        client = self.client(
            FakeSession(FakeResponse(503, '{"message":"secret-echo"}')),
            pending_refresh=attempt,
        )
        with self.assertRaises(api.MedusaConnectionError):
            await client.async_refresh_tokens()
        rendered = json.dumps(client.refresh_diagnostics)
        for secret in (
            "secret-echo",
            "access-old",
            "refresh-old",
            "session-1",
            "customer-1",
            attempt.idempotency_key,
        ):
            self.assertNotIn(secret, rendered)
        self.assertEqual(
            set(client.refresh_diagnostics),
            {"state", "reason", "http_status", "retry_after"},
        )


if __name__ == "__main__":
    unittest.main()
