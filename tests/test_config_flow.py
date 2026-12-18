"""Tests for the config, reauth and options flows."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

import custom_components.glinet_firmware_monitor as integration
from custom_components.glinet_firmware_monitor.api import (
    CannotConnect,
    InvalidAuth,
    InvalidResponse,
    LoginBlocked,
    NoStableFirmware,
    SessionError,
)
from custom_components.glinet_firmware_monitor.const import (
    CONF_SCAN_INTERVAL_HOURS,
    DOMAIN,
)

from .conftest import ROUTER_MAC, ROUTER_URL, router_info

USER_INPUT = {CONF_HOST: "192.168.8.1", CONF_USERNAME: "root", CONF_PASSWORD: "pw"}
ENTRY_DATA = {
    CONF_URL: ROUTER_URL,
    CONF_USERNAME: "root",
    CONF_PASSWORD: "pw",
    CONF_VERIFY_SSL: False,
}


def _entry(**kwargs) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN, unique_id=ROUTER_MAC, title="Flint 2", data=dict(ENTRY_DATA), **kwargs
    )


@pytest.fixture
def setup_spy() -> Generator[AsyncMock]:
    """Count how often the entry is set up (i.e. loaded or reloaded)."""
    with patch.object(
        integration, "async_setup_entry", AsyncMock(wraps=integration.async_setup_entry)
    ) as spy:
        yield spy


async def test_user_flow(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Flint 2"
    assert result["data"] == ENTRY_DATA
    assert result["result"].unique_id == ROUTER_MAC
    # Validated against the cloud with the model the router reported
    # (and once more when the new entry is set up).
    assert mock_cloud.await_args_list[0].args[1] == "mt6000"


async def test_user_flow_verify_ssl(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "https://192.168.8.1", CONF_VERIFY_SSL: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == "https://192.168.8.1/rpc"
    assert result["data"][CONF_VERIFY_SSL] is True


async def test_user_flow_without_mac_has_no_unique_id(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    mock_router.return_value = replace(router_info(), mac=None)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    # No unique id: an address can change, so it can't be a permanent identity.
    assert result["result"].unique_id is None
    assert result["result"].data[CONF_URL] == ROUTER_URL


@pytest.mark.parametrize(
    ("router_error", "cloud_error", "expected"),
    [
        (InvalidAuth("nope"), None, "invalid_auth"),
        (LoginBlocked("too many"), None, "login_blocked"),
        (CannotConnect("down"), None, "cannot_connect"),
        (InvalidResponse("html"), None, "invalid_response"),
        (SessionError("denied"), None, "invalid_response"),
        (RuntimeError("boom"), None, "unknown"),
        (None, CannotConnect("no internet"), "cloud_unreachable"),
        (None, NoStableFirmware("bogus"), "unsupported_model"),
        (None, InvalidResponse("garbage"), "cloud_invalid_response"),
        (None, RuntimeError("boom"), "unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
    router_error: Exception | None,
    cloud_error: Exception | None,
    expected: str,
) -> None:
    mock_router.side_effect = router_error
    mock_cloud.side_effect = cloud_error
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}

    # The user can recover once the problem is fixed.
    mock_router.side_effect = None
    mock_cloud.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("host", ["ftp://router", "root:pw@192.168.8.1", "192.168.8.1:abc"])
async def test_user_flow_invalid_host(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock, host: str
) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: host}
    )
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    mock_router.assert_not_awaited()


async def test_user_flow_already_configured_changes_nothing(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """Adding the same router via another address must not rewrite the entry."""
    entry = _entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "10.0.0.1", CONF_PASSWORD: "other"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert dict(entry.data) == ENTRY_DATA
    mock_cloud.assert_not_awaited()


async def test_reauth_flow_reloads_once(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock, setup_spy: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert setup_spy.await_count == 1

    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    mock_router.side_effect = InvalidAuth("still wrong")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "bad"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    mock_router.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new"
    assert setup_spy.await_count == 2  # exactly one reload


async def test_reauth_does_not_need_the_cloud(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    mock_cloud.side_effect = CannotConnect("GL.iNet down")
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new"


async def test_reauth_rejects_different_router(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    mock_router.return_value = replace(router_info(), mac="94:83:c4:99:99:99")
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_router"
    assert entry.data[CONF_PASSWORD] == "pw"


async def test_reauth_rejects_router_without_mac(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    mock_router.return_value = replace(router_info(), mac=None)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_verify_router"
    assert entry.data[CONF_PASSWORD] == "pw"


async def test_options_flow_applies_live_without_reload(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock, setup_spy: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL_HOURS: 12}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_SCAN_INTERVAL_HOURS: 12}
    assert entry.runtime_data.update_interval.total_seconds() == 12 * 3600
    assert setup_spy.await_count == 1


RECONFIGURE_INPUT = {
    CONF_HOST: "https://10.0.0.1",
    CONF_USERNAME: "root",
    CONF_PASSWORD: "new",
    CONF_VERIFY_SSL: True,
}


async def test_reconfigure_flow(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock, setup_spy: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert setup_spy.await_count == 1

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    # Prefilled with the current settings, never with the password.
    defaults = {
        str(key): key.default() for key in result["data_schema"].schema if callable(key.default)
    }
    assert defaults == {
        CONF_HOST: "http://192.168.8.1",
        CONF_USERNAME: "root",
        CONF_VERIFY_SSL: False,
    }

    mock_router.reset_mock()
    with patch(
        "custom_components.glinet_firmware_monitor.config_flow.create_router_client",
        wraps=integration.create_router_client,
    ) as create_client:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], RECONFIGURE_INPUT
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # Validated against the new address with the new settings.
    assert create_client.call_args_list[0].args[1:] == (
        "https://10.0.0.1/rpc",
        "root",
        "new",
        True,
    )
    assert dict(entry.data) == {
        CONF_URL: "https://10.0.0.1/rpc",
        CONF_USERNAME: "root",
        CONF_PASSWORD: "new",
        CONF_VERIFY_SSL: True,
    }
    assert entry.unique_id == ROUTER_MAC  # identity (and entity ids) unchanged
    assert setup_spy.await_count == 2  # exactly one reload


async def test_reconfigure_empty_password_keeps_current(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    user_input = {k: v for k, v in RECONFIGURE_INPUT.items() if k != CONF_PASSWORD}
    with patch(
        "custom_components.glinet_firmware_monitor.config_flow.create_router_client",
        wraps=integration.create_router_client,
    ) as create_client:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert create_client.call_args_list[0].args[3] == "pw"
    assert entry.data[CONF_PASSWORD] == "pw"
    assert entry.data[CONF_URL] == "https://10.0.0.1/rpc"


async def test_reconfigure_does_not_need_the_cloud(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    mock_cloud.side_effect = CannotConnect("GL.iNet down")
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], RECONFIGURE_INPUT)
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_URL] == "https://10.0.0.1/rpc"


@pytest.mark.parametrize(
    ("router_result", "expected"),
    [
        (InvalidAuth("nope"), "invalid_auth"),
        (LoginBlocked("too many"), "login_blocked"),
        (CannotConnect("down"), "cannot_connect"),
        (InvalidResponse("html"), "invalid_response"),
        (RuntimeError("boom"), "unknown"),
        (replace(router_info(), mac="94:83:c4:99:99:99"), "wrong_router"),
        (replace(router_info(), mac=None), "cannot_verify_router"),
    ],
)
async def test_reconfigure_errors_keep_entry(
    hass: HomeAssistant,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
    router_result: Exception | object,
    expected: str,
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    if isinstance(router_result, Exception):
        mock_router.side_effect = router_result
    else:
        mock_router.return_value = router_result
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], RECONFIGURE_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}
    assert dict(entry.data) == ENTRY_DATA
    # The form keeps what the user typed, except the password.
    defaults = {
        str(key): key.default() for key in result["data_schema"].schema if callable(key.default)
    }
    assert defaults == {CONF_HOST: "https://10.0.0.1", CONF_USERNAME: "root", CONF_VERIFY_SSL: True}

    # The user can correct the address.
    mock_router.side_effect = None
    mock_router.return_value = router_info()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], RECONFIGURE_INPUT)
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"


async def test_reconfigure_invalid_host(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**RECONFIGURE_INPUT, CONF_HOST: "root:pw@10.0.0.1"}
    )
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    mock_router.assert_not_awaited()
    assert dict(entry.data) == ENTRY_DATA


OTHER_MAC = "94:83:c4:99:99:99"
NEW_URL = "https://10.0.0.1/rpc"


def _no_mac_entry(url: str = ROUTER_URL) -> MockConfigEntry:
    """An entry for a router that doesn't report a MAC."""
    return MockConfigEntry(
        domain=DOMAIN, unique_id=None, title="Flint 2", data={**ENTRY_DATA, CONF_URL: url}
    )


async def _add(hass: HomeAssistant, host: str) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: host}
    )
    await hass.async_block_till_done()
    return result


async def _reconfigure(hass: HomeAssistant, entry: MockConfigEntry, host: str) -> dict:
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**RECONFIGURE_INPUT, CONF_HOST: host}
    )
    await hass.async_block_till_done()
    return result


@pytest.mark.parametrize(
    ("existing", "reported_mac", "host"),
    [
        # A router without a MAC is identified by its address, in any spelling.
        (_no_mac_entry, None, "HTTP://192.168.8.1:80/"),
        # A router that now reports a MAC, at the address of an entry without one.
        (_no_mac_entry, ROUTER_MAC, "192.168.8.1"),
        # A router without a MAC, at the address of an entry keyed by MAC.
        (_entry, None, "192.168.8.1"),
    ],
)
async def test_user_flow_already_configured_by_address(
    hass: HomeAssistant,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
    existing,
    reported_mac: str | None,
    host: str,
) -> None:
    existing().add_to_hass(hass)
    mock_router.return_value = replace(router_info(), mac=reported_mac)
    result = await _add(hass, host)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_other_router_at_stale_address(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """A different router (by MAC) may be added where a stale entry points."""
    _entry().add_to_hass(hass)
    mock_router.return_value = replace(router_info(), mac=OTHER_MAC)
    result = await _add(hass, "192.168.8.1")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == OTHER_MAC


async def test_reconfigure_entry_without_mac_then_add(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """After moving, the new address is taken and the old one is free."""
    entry = _no_mac_entry()
    entry.add_to_hass(hass)
    mock_router.return_value = replace(router_info(), mac=None)

    result = await _reconfigure(hass, entry, "https://10.0.0.1")
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_URL] == NEW_URL
    assert entry.unique_id is None

    result = await _add(hass, "https://10.0.0.1:443")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    result = await _add(hass, "192.168.8.1")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == ROUTER_URL


@pytest.mark.parametrize(
    ("other", "reported_mac"),
    [
        # Another entry without a MAC currently points at the target address
        # (it moved there; its original address doesn't matter).
        (lambda: _no_mac_entry(NEW_URL), None),
        # The router now reports the MAC of another entry.
        (lambda: _entry(), ROUTER_MAC),
    ],
)
async def test_reconfigure_entry_without_mac_rejects_duplicate(
    hass: HomeAssistant,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
    other,
    reported_mac: str | None,
) -> None:
    entry = _no_mac_entry("http://192.168.1.1/rpc")
    entry.add_to_hass(hass)
    other().add_to_hass(hass)
    mock_router.return_value = replace(router_info(), mac=reported_mac)
    result = await _reconfigure(hass, entry, "https://10.0.0.1")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_URL] == "http://192.168.1.1/rpc"


async def test_reconfigure_entry_onto_moved_entry_address(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """The check uses where entries point now, not where they started."""
    first = _no_mac_entry()
    first.add_to_hass(hass)
    second = _no_mac_entry("http://192.168.1.1/rpc")
    second.add_to_hass(hass)
    mock_router.return_value = replace(router_info(), mac=None)

    assert (await _reconfigure(hass, first, "https://10.0.0.1"))["reason"] == (
        "reconfigure_successful"
    )
    assert (await _reconfigure(hass, second, "https://10.0.0.1"))["reason"] == (
        "already_configured"
    )
    # The address the first entry left is free.
    assert (await _reconfigure(hass, second, "192.168.8.1"))["reason"] == ("reconfigure_successful")


async def test_reconfigure_swapped_routers(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """Two routers that swapped addresses can both be fixed."""
    first = _entry()  # ROUTER_MAC at 192.168.8.1
    first.add_to_hass(hass)
    second = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OTHER_MAC,
        title="Flint 2",
        data={**ENTRY_DATA, CONF_URL: NEW_URL},
    )
    second.add_to_hass(hass)

    mock_router.return_value = router_info()  # ROUTER_MAC now answers at 10.0.0.1
    assert (await _reconfigure(hass, first, "https://10.0.0.1"))["reason"] == (
        "reconfigure_successful"
    )
    mock_router.return_value = replace(router_info(), mac=OTHER_MAC)
    assert (await _reconfigure(hass, second, "192.168.8.1"))["reason"] == ("reconfigure_successful")
    assert first.data[CONF_URL] == NEW_URL
    assert second.data[CONF_URL] == ROUTER_URL


async def test_reconfigure_prefill_keeps_explicit_path(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    entry = _no_mac_entry("http://router.lan/rpc/rpc")
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    defaults = {
        str(key): key.default() for key in result["data_schema"].schema if callable(key.default)
    }
    assert defaults[CONF_HOST] == "http://router.lan/rpc/rpc"


async def test_reconfigure_onto_address_of_entry_without_mac(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """Like adding: a MAC-keyed entry can't move onto a MAC-less entry's address."""
    entry = _entry()
    entry.add_to_hass(hass)
    _no_mac_entry(NEW_URL).add_to_hass(hass)
    result = await _reconfigure(hass, entry, "https://10.0.0.1")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_URL] == ROUTER_URL


async def test_user_flow_retry_without_mac_clears_earlier_mac(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """A failed attempt on a router with a MAC must not label a later one."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    mock_cloud.side_effect = CannotConnect("no internet")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "cloud_unreachable"}

    mock_cloud.side_effect = None
    mock_router.return_value = replace(router_info(), mac=None)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "10.0.0.1"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None
    assert result["data"][CONF_URL] == "http://10.0.0.1/rpc"


@pytest.mark.parametrize("reported_mac", [None, ROUTER_MAC])
async def test_user_flow_rechecks_after_cloud_validation(
    hass: HomeAssistant,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
    reported_mac: str | None,
) -> None:
    """An entry for the router that appears during the cloud check wins."""
    mock_router.return_value = replace(router_info(), mac=reported_mac)
    cloud_started = asyncio.Event()
    release_cloud = asyncio.Event()
    cloud_result = mock_cloud.return_value

    async def slow_cloud(*args):
        cloud_started.set()
        await release_cloud.wait()
        return cloud_result

    mock_cloud.side_effect = slow_cloud
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    pending = hass.async_create_task(
        hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    )
    await cloud_started.wait()

    # Meanwhile another flow creates (or Reconfigure moves) an entry here.
    if reported_mac is None:
        _no_mac_entry().add_to_hass(hass)
    else:
        _entry().add_to_hass(hass)
    release_cloud.set()

    result = await pending
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
