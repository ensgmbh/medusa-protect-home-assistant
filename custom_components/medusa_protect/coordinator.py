"""Shared Medusa Protect account data coordinator."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Coroutine
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    MedusaApiClient,
    MedusaApiError,
    MedusaAuthenticationError,
    MedusaCommandOutcomeUnknownError,
    MedusaConnectionError,
    MedusaForbiddenError,
    MedusaRateLimitError,
    command_diagnostic,
)
from .close_controller import MedusaCloseController
from .command_models import MedusaCommand
from .command_store import MedusaCommandStore, MedusaCommandStoreError
from .const import (
    API_ENVIRONMENTS,
    CONF_ALLOWED_CLOSE_DEVICE_IDS,
    CONF_ALLOWED_OPEN_DEVICE_IDS,
    CONF_CONSUMPTION_INTERVAL,
    CONF_CUSTOMER_ID,
    CONF_ENVIRONMENT,
    DEFAULT_CONSUMPTION_INTERVAL,
    DEFAULT_RATE_LIMIT_BACKOFF,
    DEFAULT_REQUEST_TIMEOUT,
    NAME,
)
from .consumption_store import ConsumptionStoreError, MedusaConsumptionStore
from .models import (
    HourlyConsumption,
    MedusaData,
    MedusaDevice,
    allowed_close_device_ids,
    allowed_open_device_ids,
)

_LOGGER = logging.getLogger(__name__)
_ResultT = TypeVar("_ResultT")
_CLOSE_FOLLOWUP_SECONDS = 60
_CLOSE_POLL_SECONDS = 3
_DEVICE_READ_MIN_SECONDS = 60
_CONSUMPTION_MIN_SECONDS = 1800
_CONSUMPTION_BUDGET_SECONDS = 3600
_CONSUMPTION_REQUEST_BUDGET = 4


async def _gather_cancel_on_error(
    *coroutines: Coroutine[Any, Any, _ResultT],
) -> list[_ResultT]:
    """Gather concurrent reads and cancel siblings as soon as one fails."""

    tasks = [asyncio.create_task(coroutine) for coroutine in coroutines]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


class MedusaDataUpdateCoordinator(DataUpdateCoordinator[MedusaData]):
    """Fetch all customer devices once and share data across entities."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: MedusaApiClient,
        *,
        update_interval: timedelta,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=NAME,
            update_interval=update_interval,
            always_update=False,
        )
        self.client = client
        self._entry = entry
        self._consumption_cache: dict[str, float] = {}
        self._hourly_consumption_cache: dict[str, HourlyConsumption] = {}
        self._consumption_requests: dict[str, list[float]] = {}
        self._consumption_limited_until: dict[str, float] = {}
        self._consumption_store: MedusaConsumptionStore | None = None
        self._consumption_store_failed = False
        self._total_volume_baselines: dict[
            tuple[str, str], tuple[float, datetime, str]
        ] = {}
        self._total_volume_retired_epochs: dict[tuple[str, str], set[str]] = {}
        self._total_volume_serials: dict[str, str] = {}
        self._total_volume_identity_conflicts: set[str] = set()
        self._consumption_attempted_at = 0.0
        self._known_day: str | None = None
        self._published_consumption_day: str | None = None
        self._rate_limited_until = 0.0
        self._api_lock = asyncio.Lock()
        self._close_inflight: set[str] = set()
        self._close_requests: dict[str, asyncio.Task] = {}
        self._close_followups: dict[str, asyncio.Task] = {}
        self._close_progress: dict[str, str] = {}
        self._close_diagnostics: dict[str, tuple[str, int | None]] = {}
        self._open_progress: dict[str, str] = {}
        self._open_diagnostics: dict[str, tuple[str, int | None]] = {}
        self._active_actions: dict[str, str] = {}
        self._device_read_at: dict[str, float] = {}
        self._closing = False
        self._close_store_failed = False
        self._close_controller: MedusaCloseController | None = None
        entry_data = getattr(entry, "data", {})
        entry_id = getattr(entry, "entry_id", None)
        customer_id = entry_data.get(CONF_CUSTOMER_ID)
        environment = entry_data.get(CONF_ENVIRONMENT)
        if (
            isinstance(entry_id, str)
            and entry_id
            and isinstance(customer_id, str)
            and customer_id
            and isinstance(environment, str)
            and environment in API_ENVIRONMENTS
        ):
            try:
                self._consumption_store = MedusaConsumptionStore(
                    hass, entry_id, customer_id=customer_id, environment=environment
                )
            except Exception:
                self._consumption_store_failed = True
                _LOGGER.warning("Consumption quota storage is unavailable")
            try:
                store = MedusaCommandStore(
                    hass, entry_id, customer_id=customer_id, environment=environment
                )
                self._close_controller = MedusaCloseController(client, store)
            except Exception:
                self._close_store_failed = True
                _LOGGER.warning("Shutoff history is unavailable; close is disabled")

    async def _async_update_data(self) -> MedusaData:
        async with self._api_lock:
            try:
                self._raise_if_rate_limited()
                listed_devices = await self.client.async_get_devices()
                devices = await self._async_enrich_devices(listed_devices)
                consumption = await self._async_update_consumption(devices)
                await self._async_reconcile_pending_commands(devices)
                result = MedusaData(
                    devices={device.device_id: device for device in devices},
                    today_consumption=consumption,
                    hourly_consumption=self._current_hourly_consumption(
                        self._hourly_consumption_cache,
                        {device.device_id for device in devices},
                    ),
                    fresh_device_ids=frozenset(device.device_id for device in devices),
                )
                self._published_consumption_day = self._known_day
                return result
            except MedusaAuthenticationError as err:
                raise ConfigEntryAuthFailed from err
            except MedusaRateLimitError as err:
                self._remember_rate_limit(err)
                detail = "Medusa request limit reached"
                if err.retry_after:
                    detail = f"{detail}; retry after {err.retry_after} seconds"
                raise UpdateFailed(detail) from err
            except MedusaConnectionError as err:
                raise UpdateFailed("Medusa Core is currently unavailable") from err
            except Exception as err:
                raise UpdateFailed("Unexpected Medusa response") from err

    def is_device_data_fresh(self, device_id: str) -> bool:
        """Return whether this device was present in a successful fresh read."""

        data = self.data
        return bool(
            self.last_update_success
            and data is not None
            and device_id in data.fresh_device_ids
        )

    async def async_refresh_device(self, device_id: str) -> MedusaDevice:
        """Refresh one device for command confirmation without a full account poll."""

        async with self._api_lock:
            self._raise_if_rate_limited()
            try:
                self._device_read_at[device_id] = time.monotonic()
                fresh = await self.client.async_get_device(device_id)
            except MedusaRateLimitError as err:
                self._remember_rate_limit(err)
                raise

            if fresh.device_id != device_id:
                raise MedusaApiError(
                    "Medusa returned a different device during command confirmation"
                )
            current_data = self.data
            if current_data is None:
                raise MedusaApiError("Medusa device data is not initialized")
            updated_data = self._targeted_update_data(current_data, fresh)
            self.async_set_updated_data(updated_data)
            # Command confirmation must use only the fresh raw response. The UI
            # may retain static identity metadata, but no cached operational
            # field may claim that a physical state was confirmed.
            return fresh

    @property
    def close_enabled(self) -> bool:
        """Report whether any device was selected and the journal is usable."""

        return (
            bool(
                allowed_close_device_ids(
                    self._entry.options.get(CONF_ALLOWED_CLOSE_DEVICE_IDS)
                )
            )
            and self._close_controller is not None
            and not self._close_store_failed
        )

    def is_close_enabled_for(self, device_id: str) -> bool:
        """Require explicit permission for this currently owned, freshly read device."""

        return bool(
            not self._closing
            and self.close_enabled
            and device_id
            in allowed_close_device_ids(
                self._entry.options.get(CONF_ALLOWED_CLOSE_DEVICE_IDS)
            )
            and self.data is not None
            and device_id in self.data.devices
            and self.data.devices[device_id].device_id == device_id
            and self.is_device_data_fresh(device_id)
        )

    def close_command_state(self, device_id: str) -> str:
        """Expose local request progress separately from physical valve position."""

        return self._close_progress.get(device_id, self.close_journal_state(device_id))

    def is_open_enabled_for(self, device_id: str) -> bool:
        """Opening requires an independent device opt-in and actual token scope."""
        return bool(
            not self._closing
            and getattr(self._entry, "data", {}).get(CONF_ENVIRONMENT)
            in API_ENVIRONMENTS
            and getattr(self.client, "can_open_valve", False) is True
            and device_id
            in allowed_open_device_ids(
                self._entry.options.get(CONF_ALLOWED_OPEN_DEVICE_IDS)
            )
            and self._close_controller is not None
            and not self._close_store_failed
            and self.data is not None
            and device_id in self.data.devices
            and self.data.devices[device_id].device_id == device_id
            and self.is_device_data_fresh(device_id)
        )

    def valve_action_available(self, device_id: str) -> bool:
        """One common lock and unresolved journal blocks both directions."""
        return bool(
            not self._closing
            and not self._close_store_failed
            and self._close_controller is not None
            and device_id not in self._close_inflight
            and device_id not in self._close_followups
            and self._close_controller.state(device_id)
            in {"idle", "confirmed", "rejected"}
        )

    def _journal_action(self, device_id: str) -> str:
        action = getattr(self._close_controller, "action", None)
        return action(device_id) if callable(action) else "close"

    def _progress_for(self, action: str) -> dict[str, str]:
        return self._open_progress if action == "open" else self._close_progress

    def _diagnostics_for(self, action: str) -> dict[str, tuple[str, int | None]]:
        return self._open_diagnostics if action == "open" else self._close_diagnostics

    def open_command_state(self, device_id: str) -> str:
        return self._open_progress.get(device_id, self.open_journal_state(device_id))

    def open_journal_state(self, device_id: str) -> str:
        return self._journal_state(device_id, "open")

    def open_diagnostic(self, device_id: str) -> tuple[str | None, int | None]:
        return self._open_diagnostics.get(device_id, (None, None))

    def close_journal_state(self, device_id: str) -> str:
        """Historical backend outcome, never a claim about current valve position."""

        return self._journal_state(device_id, "close")

    def _journal_state(self, device_id: str, action: str) -> str:
        if self._close_store_failed:
            return "unknown"
        if self._close_controller is None:
            return "idle"
        if self._journal_action(device_id) != action:
            return "idle"
        return self._close_controller.state(device_id)

    def close_diagnostic(self, device_id: str) -> tuple[str | None, int | None]:
        return self._close_diagnostics.get(device_id, (None, None))

    def _close_error(
        self, device_id: str, error: Exception, action: str = "close"
    ) -> None:
        diagnostic = (
            ("journal_unavailable", None)
            if isinstance(error, MedusaCommandStoreError)
            else command_diagnostic(error)
        )
        diagnostics = self._diagnostics_for(action)
        if diagnostic != diagnostics.get(device_id):
            _LOGGER.warning("Valve read/confirmation: %s (HTTP %s)", *diagnostic)
        diagnostics[device_id] = diagnostic
        self._notify_command_state()

    async def async_shutdown(self) -> None:
        """Cancel bounded reads on unload; never replay or remove a journal."""

        self._closing = True
        tasks = set(self._close_followups.values()) | set(self._close_requests.values())
        tasks.discard(asyncio.current_task())
        for device_id in self._close_followups.keys() | self._close_requests.keys():
            self._progress_for(self._active_actions.get(device_id, "close"))[
                device_id
            ] = "unconfirmed"
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._close_followups.clear()

    async def async_resume_after_failed_unload(self) -> None:
        """Keep a still-loaded integration usable without replaying old work."""

        self._closing = False
        self._notify_command_state()

    def _notify_command_state(self) -> None:
        """Notify even when only the journal changed and telemetry stayed equal."""

        notify = getattr(self, "async_update_listeners", None)
        if callable(notify):
            notify()

    def _block_close_storage(self) -> None:
        if not self._close_store_failed:
            _LOGGER.warning("Shutoff history is unavailable; close is disabled")
        self._close_store_failed = True
        self._notify_command_state()

    async def _async_load_close_history(self) -> bool:
        if self._close_controller is None or self._close_store_failed:
            return False
        try:
            await self._close_controller.async_load()
            return True
        except Exception:
            # Telemetry must still be usable when a local journal needs repair.
            self._block_close_storage()
            return False

    async def _async_reconcile_pending_commands(
        self, devices: list[MedusaDevice]
    ) -> None:
        """Read pending outcomes for currently owned devices; never replay a POST."""

        if not await self._async_load_close_history():
            return
        assert self._close_controller is not None
        for device in devices:
            if device.device_id in self._close_followups:
                continue  # The bounded task already reads this same journal.
            state = self._close_controller.state(device.device_id)
            action = self._journal_action(device.device_id)
            if state in {"idle", "confirmed", "rejected"}:
                self._update_reconciled_progress(device, None)
                continue
            try:
                self._raise_if_rate_limited()
                command = await self._close_controller.async_reconcile(device.device_id)
                if command is not None and command.device_id != device.device_id:
                    raise MedusaCommandOutcomeUnknownError(
                        "Shutoff identity could not be confirmed",
                        diagnostic_code="command_response_invalid",
                    )
                self._update_reconciled_progress(device, command)
            except MedusaCommandStoreError as err:
                self._close_error(device.device_id, err, action)
                self._block_close_storage()
                break
            except MedusaRateLimitError as err:
                self._close_error(device.device_id, err, action)
                self._remember_rate_limit(err)
                break
            except MedusaAuthenticationError as err:
                self._close_error(device.device_id, err, action)
                raise
            except MedusaApiError as err:
                # Lookup/session uncertainty remains in the journal for review.
                self._close_error(device.device_id, err, action)
            finally:
                self._notify_command_state()

    def _update_reconciled_progress(
        self, device: MedusaDevice, command: MedusaCommand | None
    ) -> None:
        """Later ordinary reads may resolve a timed-out local progress overlay."""

        action = self._journal_action(device.device_id)
        progress = self._progress_for(action)
        state = (
            command.state
            if command is not None
            else self._journal_state(device.device_id, action)
        )
        if state == "rejected":
            progress[device.device_id] = "rejected"
        else:
            requested_at = self._confirmed_request_time(
                device.device_id, command, action
            )
            if requested_at is not None and self._position_confirms_close(
                device, requested_at, action
            ):
                progress[device.device_id] = "confirmed"
                self._diagnostics_for(action).pop(device.device_id, None)

    def _require_close_permission(self, device_id: str) -> None:
        self._require_action_permission(device_id, "close")

    def _require_action_permission(self, device_id: str, action: str) -> None:
        permitted = (
            self.is_open_enabled_for(device_id)
            if action == "open"
            else self.is_close_enabled_for(device_id)
        )
        if not permitted:
            raise MedusaForbiddenError("Valve closing is not enabled for this device")
        if (
            self.data is None
            or device_id not in self.data.devices
            or not self.is_device_data_fresh(device_id)
        ):
            raise MedusaForbiddenError("Read this customer's device before closing")

    async def _async_read_close_device(self, device_id: str) -> MedusaDevice:
        """Called with the API lock held; never accept another device or cache."""

        self._device_read_at[device_id] = time.monotonic()
        fresh = await self.client.async_get_device(device_id)
        if fresh.device_id != device_id:
            raise MedusaApiError("Medusa returned a different device during shutoff")
        if self.data is None or device_id not in self.data.devices:
            raise MedusaForbiddenError("Device is not in this customer's current list")
        self.async_set_updated_data(self._targeted_update_data(self.data, fresh))
        return fresh

    @staticmethod
    def _close_state_is_current(device: MedusaDevice) -> bool:
        return (
            device.connectivity is True
            and device.connectivity_state == "online"
            and device.telemetry_state == "fresh"
            and device.valve_state in {"open", "closed"}
        )

    def _followup_owns_device(self, device_id: str) -> bool:
        return bool(
            not self._closing
            and self.data is not None
            and device_id in self.data.devices
            and self.data.devices[device_id].device_id == device_id
            and self.is_device_data_fresh(device_id)
            and not self._close_store_failed
        )

    def _start_close_followup(
        self,
        device_id: str,
        command: MedusaCommand | None = None,
        action: str = "close",
    ) -> None:
        """Start one finite GET-only task; startup never calls this method."""

        if self._closing or device_id in self._close_followups:
            return
        if self._journal_action(device_id) != action:
            self._progress_for(action)[device_id] = "unconfirmed"
            self._notify_command_state()
            return
        self._active_actions[device_id] = action
        self._progress_for(action)[device_id] = "checking"
        self._notify_command_state()
        self._close_followups[device_id] = asyncio.create_task(
            self._async_follow_close(device_id, command, action)
        )

    @staticmethod
    def _position_confirms_close(
        device: MedusaDevice, requested_at: datetime, action: str = "close"
    ) -> bool:
        """A post-request observation, not command acceptance, proves position."""

        observed = device.valve_state_updated_at
        return bool(
            MedusaDataUpdateCoordinator._close_state_is_current(device)
            and device.valve_state == ("open" if action == "open" else "closed")
            and isinstance(observed, datetime)
            and observed.tzinfo is not None
            and requested_at <= observed <= datetime.now(timezone.utc)
        )

    def _confirmed_request_time(
        self, device_id: str, command: MedusaCommand | None, action: str = "close"
    ) -> datetime | None:
        if self._journal_action(device_id) != action:
            return None
        if command is not None and command.is_confirmed:
            return command.created_at
        if self._journal_state(device_id, action) != "confirmed":
            return None
        records = getattr(self._close_controller, "records", {})
        raw = records.get(device_id, {}).get("requested_at")
        try:
            value = datetime.fromisoformat(raw)
            return value if value.tzinfo is not None else None
        except (TypeError, ValueError):
            return None

    async def _async_verify_close_position(
        self,
        device_id: str,
        requested_at: datetime,
        started: float,
        action: str = "close",
    ) -> bool:
        # Command polling has its own 60 s limit. A confirmation at second 59
        # may still use the one detail read due at second 60, with its normal
        # request timeout. Never hold the account lock during the waiting time.
        latest_start = started + _CLOSE_FOLLOWUP_SECONDS
        async with asyncio.timeout(
            max(0, latest_start - time.monotonic()) + DEFAULT_REQUEST_TIMEOUT
        ):
            while self._followup_owns_device(device_id):
                now = time.monotonic()
                due = (
                    self._device_read_at.get(device_id, now) + _DEVICE_READ_MIN_SECONDS
                )
                if due > latest_start:
                    # Another normal poll may already have supplied the needed
                    # post-request observation. Do not spend another quota slot.
                    return self._position_confirms_close(
                        self.data.devices[device_id], requested_at, action
                    )
                if due > now:
                    await asyncio.sleep(due - now)
                async with self._api_lock:
                    if not self._followup_owns_device(device_id):
                        return False
                    self._raise_if_rate_limited()
                    # Recheck after waiting for other account reads.
                    if (
                        time.monotonic()
                        < self._device_read_at.get(device_id, 0)
                        + _DEVICE_READ_MIN_SECONDS
                    ):
                        continue
                    actual = await self._async_read_close_device(device_id)
                    return self._position_confirms_close(actual, requested_at, action)
        return False

    async def _async_follow_close(
        self, device_id: str, command: MedusaCommand | None, action: str = "close"
    ) -> None:
        started = time.monotonic()
        requested_at = self._confirmed_request_time(device_id, command, action)
        progress = self._progress_for(action)
        try:
            if requested_at is None:
                async with asyncio.timeout(_CLOSE_FOLLOWUP_SECONDS):
                    while time.monotonic() - started < _CLOSE_FOLLOWUP_SECONDS:
                        await asyncio.sleep(_CLOSE_POLL_SECONDS)
                        if time.monotonic() - started >= _CLOSE_FOLLOWUP_SECONDS:
                            break
                        async with self._api_lock:
                            if not self._followup_owns_device(device_id):
                                break
                            if self._journal_action(device_id) != action:
                                break
                            self._raise_if_rate_limited()
                            assert self._close_controller is not None
                            try:
                                command = await self._close_controller.async_reconcile(
                                    device_id
                                )
                            except MedusaApiError as err:
                                self._close_error(device_id, err, action)
                                code, _status = command_diagnostic(err)
                                if code in {"command_not_found", "outcome_unknown"}:
                                    continue
                                raise
                            if command is not None and command.device_id != device_id:
                                raise MedusaCommandOutcomeUnknownError(
                                    "Shutoff identity could not be confirmed",
                                    diagnostic_code="command_response_invalid",
                                )
                            if command is not None and command.state == "rejected":
                                progress[device_id] = "rejected"
                                return
                            requested_at = self._confirmed_request_time(
                                device_id, command, action
                            )
                            if requested_at is not None:
                                break
                            if self._journal_state(device_id, action) == "idle":
                                break
            if requested_at is not None and await self._async_verify_close_position(
                device_id, requested_at, started, action
            ):
                progress[device_id] = "confirmed"
                self._diagnostics_for(action).pop(device_id, None)
            else:
                progress[device_id] = "unconfirmed"
        except MedusaCommandStoreError as err:
            self._block_close_storage()
            self._close_error(device_id, err, action)
            progress[device_id] = "unconfirmed"
        except MedusaRateLimitError as err:
            self._remember_rate_limit(err)
            self._close_error(device_id, err, action)
            progress[device_id] = "unconfirmed"
        except asyncio.CancelledError:
            progress[device_id] = "unconfirmed"
            raise
        except TimeoutError:
            progress[device_id] = "unconfirmed"
        except Exception as err:
            self._close_error(device_id, err, action)
            progress[device_id] = "unconfirmed"
        finally:
            self._close_followups.pop(device_id, None)
            self._active_actions.pop(device_id, None)
            self._notify_command_state()

    async def async_close_valve(self, device_id: str) -> MedusaCommand | None:
        return await self._async_valve_action(device_id, "close")

    async def async_open_valve(self, device_id: str) -> MedusaCommand | None:
        return await self._async_valve_action(device_id, "open")

    async def _async_valve_action(
        self, device_id: str, action: str
    ) -> MedusaCommand | None:
        """Submit at most once; follow progress only with bounded background reads."""

        if action not in {"close", "open"}:
            raise MedusaForbiddenError("Invalid valve direction")
        if device_id in self._close_inflight or device_id in self._close_followups:
            raise MedusaCommandOutcomeUnknownError("A shutoff is already in progress")
        self._require_action_permission(device_id, action)
        self._close_inflight.add(device_id)
        self._active_actions[device_id] = action
        if task := asyncio.current_task():
            self._close_requests[device_id] = task
        progress = self._progress_for(action)
        progress[device_id] = "requesting"
        self._diagnostics_for(action).pop(device_id, None)
        self._notify_command_state()
        try:
            async with self._api_lock:
                self._require_action_permission(device_id, action)
                self._raise_if_rate_limited()
                if not await self._async_load_close_history():
                    raise MedusaCommandStoreError("Shutoff history needs review")
                fresh = await self._async_read_close_device(device_id)
                self._require_action_permission(device_id, action)
                if not self._close_state_is_current(fresh):
                    raise MedusaForbiddenError("Current device state is not confirmed")
                if action == "open" and fresh.leak_detected is not False:
                    raise MedusaForbiddenError(
                        "Opening requires a current no-leak observation"
                    )
                if fresh.valve_state == ("open" if action == "open" else "closed"):
                    progress.pop(device_id, None)
                    return None
                assert self._close_controller is not None
                submit = (
                    self._close_controller.async_open
                    if action == "open"
                    else self._close_controller.async_close
                )
                command = await submit(device_id, poll_attempts=0)
                if command.device_id != device_id:
                    raise MedusaCommandOutcomeUnknownError(
                        "Shutoff identity could not be confirmed",
                        diagnostic_code="command_response_invalid",
                    )
                if command.state == "rejected":
                    progress[device_id] = "rejected"
                    raise MedusaApiError("Medusa rejected the shutoff")
                self._start_close_followup(device_id, command, action)
                return command
        except MedusaCommandStoreError as err:
            self._block_close_storage()
            self._close_error(device_id, err, action)
            progress[device_id] = "unconfirmed"
            raise MedusaCommandOutcomeUnknownError(
                "Shutoff history needs review", diagnostic_code="journal_unavailable"
            ) from None
        except MedusaCommandOutcomeUnknownError as err:
            self._close_error(device_id, err, action)
            if err.rate_limited:
                self._remember_rate_limit(
                    MedusaRateLimitError(
                        "Shutoff rate limit reached", retry_after=err.retry_after
                    )
                )
            self._start_close_followup(device_id, action=action)
            return None
        except MedusaRateLimitError as err:
            self._remember_rate_limit(err)
            self._close_error(device_id, err, action)
            progress[device_id] = "unconfirmed"
            raise
        except asyncio.CancelledError:
            progress[device_id] = "unconfirmed"
            raise
        except MedusaApiError as err:
            self._close_error(device_id, err, action)
            if progress.get(device_id) != "rejected":
                progress[device_id] = "unconfirmed"
            raise
        finally:
            self._close_inflight.discard(device_id)
            self._close_requests.pop(device_id, None)
            if device_id not in self._close_followups:
                self._active_actions.pop(device_id, None)
            self._notify_command_state()

    async def _async_enrich_devices(
        self, listed_devices: list[MedusaDevice]
    ) -> list[MedusaDevice]:
        """Use detail data when available without failing the whole account."""

        semaphore = asyncio.Semaphore(4)

        async def detail_or_listed(device: MedusaDevice) -> MedusaDevice:
            async with semaphore:
                try:
                    self._device_read_at[device.device_id] = time.monotonic()
                    detailed = await self.client.async_get_device(device.device_id)
                    if detailed.device_id != device.device_id:
                        _LOGGER.warning(
                            "Ignored one mismatched Medusa device detail response"
                        )
                        return self._unknown_device(device)
                    return self._guard_total_volume(
                        self._merge_device(device, detailed)
                    )
                except MedusaAuthenticationError:
                    raise
                except MedusaRateLimitError:
                    raise
                except Exception as err:  # One device must not hide all other devices.
                    _LOGGER.debug(
                        "Device detail unavailable for one customer device (%s)",
                        type(err).__name__,
                    )
                    return self._unknown_device(device)

        return await _gather_cancel_on_error(
            *(detail_or_listed(item) for item in listed_devices)
        )

    async def _async_update_consumption(
        self, devices: list[MedusaDevice]
    ) -> dict[str, float]:
        """Share the endpoint quota between local-day and completed-hour reads."""

        timezone_name = self.hass.config.time_zone
        local_timezone = dt_util.get_default_time_zone()
        now = datetime.now(local_timezone)
        today = now.date().isoformat()
        active_ids = {device.device_id for device in devices}
        if self._known_day != today:
            self._consumption_cache.clear()
            self._known_day = today
        self._consumption_cache = {
            key: value
            for key, value in self._consumption_cache.items()
            if key in active_ids
        }
        # Expire the previous hour even when the next network batch is not due.
        # A local day/hour change must never reset either request budget.
        self._hourly_consumption_cache = self._current_hourly_consumption(
            self._hourly_consumption_cache, active_ids
        )
        interval = max(
            _CONSUMPTION_MIN_SECONDS,
            int(
                self._entry.options.get(
                    CONF_CONSUMPTION_INTERVAL, DEFAULT_CONSUMPTION_INTERVAL
                )
            ),
        )
        is_due = (
            self._consumption_attempted_at == 0.0
            or time.monotonic() - self._consumption_attempted_at >= interval
        )
        if not is_due:
            return dict(self._consumption_cache)

        # Count a batch before reads begin, including authentication, throttling
        # and cancellation failures; a short cooldown cannot cause rapid retries.
        self._consumption_attempted_at = time.monotonic()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        hour_start, hour_end = self._completed_hour()
        semaphore = asyncio.Semaphore(4)
        get_hourly = getattr(self.client, "async_get_hourly_consumption", None)

        async def get_today(device_id: str) -> None:
            if not await self._async_reserve_consumption_request(device_id):
                return
            try:
                points = await self.client.async_get_consumption(
                    device_id,
                    start=start,
                    end=now,
                    timezone_name=timezone_name,
                    local_timezone=local_timezone,
                    truncate="day",
                )
                current = next(
                    (point for point in points if point.day == now.date()), None
                )
                if points and current is None:
                    raise MedusaApiError(
                        "Medusa consumption did not include the requested local day"
                    )
                if current is None:
                    self._consumption_cache.pop(device_id, None)
                else:
                    self._consumption_cache[device_id] = current.total_liters
            except MedusaAuthenticationError:
                raise
            except MedusaRateLimitError as err:
                await self._async_remember_consumption_limit(device_id, err)
            except Exception as err:
                self._consumption_cache.pop(device_id, None)
                _LOGGER.debug(
                    "Consumption unavailable for one customer device (%s)",
                    type(err).__name__,
                )

        async def get_completed_hour(device_id: str) -> None:
            if not callable(get_hourly):
                self._hourly_consumption_cache.pop(device_id, None)
                return
            if not await self._async_reserve_consumption_request(device_id):
                return
            try:
                points = await get_hourly(device_id, start=hour_start, end=hour_end)
                if not points:
                    self._hourly_consumption_cache.pop(device_id, None)
                    return
                if (
                    len(points) != 1
                    or not isinstance(points[0], HourlyConsumption)
                    or points[0].start != hour_start
                    or points[0].end != hour_end
                ):
                    raise MedusaApiError(
                        "Medusa consumption did not match the requested completed hour"
                    )
                self._hourly_consumption_cache[device_id] = points[0]
            except MedusaAuthenticationError:
                raise
            except MedusaRateLimitError as err:
                await self._async_remember_consumption_limit(device_id, err)
            except Exception as err:
                self._hourly_consumption_cache.pop(device_id, None)
                _LOGGER.debug(
                    "Hourly consumption unavailable for one customer device (%s)",
                    type(err).__name__,
                )

        async def get_for_device(device: MedusaDevice) -> None:
            async with semaphore:
                await get_today(device.device_id)
                await get_completed_hour(device.device_id)

        await _gather_cancel_on_error(*(get_for_device(device) for device in devices))
        self._hourly_consumption_cache = self._current_hourly_consumption(
            self._hourly_consumption_cache, active_ids
        )
        return dict(self._consumption_cache)

    async def _async_reserve_consumption_request(self, device_id: str) -> bool:
        """Scope quota failures to optional consumption, not device monitoring."""
        if (
            self._consumption_store_failed
            or time.monotonic() < self._consumption_limited_until.get(device_id, 0)
        ):
            return False
        if not self._reserve_consumption_request(device_id):
            return False
        if self._consumption_store is not None:
            try:
                return await self._consumption_store.async_reserve(
                    device_id, datetime.now(timezone.utc).timestamp()
                )
            except ConsumptionStoreError:
                self._consumption_store_failed = True
                self._consumption_cache.clear()
                self._hourly_consumption_cache.clear()
                _LOGGER.warning("Consumption quota storage is unavailable")
                return False
        return True

    async def _async_remember_consumption_limit(
        self, device_id: str, error: MedusaRateLimitError
    ) -> None:
        delay = max(
            1,
            DEFAULT_RATE_LIMIT_BACKOFF
            if error.retry_after is None
            else error.retry_after,
        )
        self._consumption_limited_until[device_id] = max(
            self._consumption_limited_until.get(device_id, 0), time.monotonic() + delay
        )
        self._consumption_cache.pop(device_id, None)
        self._hourly_consumption_cache.pop(device_id, None)
        if self._consumption_store is not None:
            try:
                await self._consumption_store.async_block(
                    device_id, datetime.now(timezone.utc).timestamp() + delay
                )
            except ConsumptionStoreError:
                self._consumption_store_failed = True
                _LOGGER.warning("Consumption quota storage is unavailable")

    def _reserve_consumption_request(self, device_id: str) -> bool:
        """Account for every attempted consumption call in a rolling hour."""

        now = time.monotonic()
        recent = [
            attempted
            for attempted in self._consumption_requests.get(device_id, [])
            if now - attempted < _CONSUMPTION_BUDGET_SECONDS
        ]
        self._consumption_requests[device_id] = recent
        if len(recent) >= _CONSUMPTION_REQUEST_BUDGET:
            return False
        recent.append(now)
        return True

    @staticmethod
    def _completed_hour() -> tuple[datetime, datetime]:
        """Use absolute UTC hours, including local daylight-saving transitions."""

        end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        return end - timedelta(hours=1), end

    @classmethod
    def _current_hourly_consumption(
        cls, values: dict[str, HourlyConsumption], active_ids: set[str]
    ) -> dict[str, HourlyConsumption]:
        start, end = cls._completed_hour()
        return {
            device_id: value
            for device_id, value in values.items()
            if device_id in active_ids and value.start == start and value.end == end
        }

    def _raise_if_rate_limited(self) -> None:
        remaining = self._rate_limited_until - time.monotonic()
        if remaining > 0:
            raise MedusaRateLimitError(
                "Medusa request limit cooldown is active",
                retry_after=math.ceil(remaining),
            )

    def _remember_rate_limit(self, error: MedusaRateLimitError) -> None:
        delay = (
            DEFAULT_RATE_LIMIT_BACKOFF
            if error.retry_after is None
            else error.retry_after
        )
        self._rate_limited_until = max(
            self._rate_limited_until, time.monotonic() + max(delay, 1)
        )

    def _targeted_update_data(
        self, current_data: MedusaData, fresh: MedusaDevice
    ) -> MedusaData:
        """Build a targeted snapshot without reviving stale operational data."""

        current = current_data.devices.get(fresh.device_id)
        visible = fresh
        if current is not None:
            visible = self._merge_static_identity(current, fresh)
        visible = self._guard_total_volume(visible)
        devices = dict(current_data.devices)
        devices[fresh.device_id] = visible

        today = datetime.now(dt_util.get_default_time_zone()).date().isoformat()
        if self._published_consumption_day == today:
            consumption = dict(current_data.today_consumption)
        else:
            consumption = {}
        # The newly published mapping now represents this local day, even when
        # its value is unknown and therefore intentionally absent.
        self._published_consumption_day = today
        fresh_device_ids = (
            set(current_data.fresh_device_ids) if self.last_update_success else set()
        )
        fresh_device_ids.add(fresh.device_id)
        return MedusaData(
            devices=devices,
            today_consumption=consumption,
            hourly_consumption=self._current_hourly_consumption(
                current_data.hourly_consumption, set(devices)
            ),
            fresh_device_ids=frozenset(fresh_device_ids),
        )

    def _guard_total_volume(self, device: MedusaDevice) -> MedusaDevice:
        """Accept a reset only with a new explicit epoch and observed boundary."""

        known_serial = self._total_volume_serials.get(device.device_id)
        if (
            known_serial is not None
            and device.serial_number is not None
            and device.serial_number != known_serial
        ):
            # The HA statistics entity is keyed by Core device ID. A replacement
            # serial under that same ID cannot become a new counter baseline.
            self._total_volume_identity_conflicts.add(device.device_id)
        if device.device_id in self._total_volume_identity_conflicts:
            return replace(device, total_volume_liters=None, total_volume_at=None)
        serial = device.serial_number or known_serial
        identity = ("serial", serial) if serial else ("device", device.device_id)
        if serial:
            self._total_volume_serials[device.device_id] = serial
            # A serial learned later must not discard the earlier device baseline.
            fallback = self._total_volume_baselines.get(("device", device.device_id))
            if (
                known_serial is None
                and identity not in self._total_volume_baselines
                and fallback is not None
            ):
                self._total_volume_baselines[identity] = fallback
                self._total_volume_retired_epochs[identity] = (
                    self._total_volume_retired_epochs.get(
                        ("device", device.device_id), set()
                    )
                )
        value, observed_at = device.total_volume_liters, device.total_volume_at
        epoch = device.total_volume_epoch
        if value is None or observed_at is None or epoch is None:
            return replace(device, total_volume_liters=None, total_volume_at=None)
        previous = self._total_volume_baselines.get(identity)
        if previous is not None:
            previous_value, previous_at, previous_epoch = previous
            reset_at = device.total_volume_reset_observed_at
            epoch_changed = epoch != previous_epoch
            retired = self._total_volume_retired_epochs.setdefault(identity, set())
            if (
                observed_at < previous_at
                or (observed_at == previous_at and value != previous_value)
                or (not epoch_changed and value < previous_value)
                or epoch in retired
                or (
                    epoch_changed
                    and (reset_at is None or not previous_at < reset_at <= observed_at)
                )
            ):
                return replace(device, total_volume_liters=None, total_volume_at=None)
            if epoch_changed:
                retired.add(previous_epoch)
        self._total_volume_baselines[identity] = (value, observed_at, epoch)
        # Keep baselines on missing/removed-device snapshots: neither a transient
        # listing omission nor reappearance may make a lower counter trustworthy.
        # Core owns durable epoch continuity. Raw values do not create usage
        # statistics: an observed decrease is not proof of a physical reset to 0.
        return device

    @staticmethod
    def _merge_static_identity(
        cached: MedusaDevice, fresh: MedusaDevice
    ) -> MedusaDevice:
        """Retain only static identity fields missing from a targeted response."""

        name = fresh.name
        if name == "Medusa Protect" and cached.name != "Medusa Protect":
            name = cached.name
        return replace(
            fresh,
            name=name,
            serial_number=fresh.serial_number or cached.serial_number,
            water_type=fresh.water_type or cached.water_type,
            firmware_version=fresh.firmware_version or cached.firmware_version,
            hardware_version=fresh.hardware_version or cached.hardware_version,
        )

    @staticmethod
    def _unknown_device(device: MedusaDevice) -> MedusaDevice:
        """Keep identity, never claim current telemetry after a failed detail read."""

        return MedusaDevice(
            device_id=device.device_id,
            name=device.name,
            serial_number=device.serial_number,
        )

    @staticmethod
    def _merge_device(listed: MedusaDevice, detailed: MedusaDevice) -> MedusaDevice:
        """A newer unknown operational value must replace an earlier known value."""

        return MedusaDataUpdateCoordinator._merge_static_identity(listed, detailed)
