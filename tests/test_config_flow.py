"""Tests for the config, reauth and options flows."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.glinet_firmware_monitor.api import (
    CannotConnect,
    InvalidAuth,
    InvalidResponse,
    NoStableFirmware,
)
from custom_components.glinet_firmware_monitor.const import (
    CONF_SCAN_INTERVAL_HOURS,
    DOMAIN,
)

from .conftest import ROUTER_MAC, ROUTER_URL

USER_INPUT = {CONF_HOST: "192.168.8.1", CONF_USERNAME: "root", CONF_PASSWORD: "pw"}


def _entry(**kwargs) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=ROUTER_MAC,
        title="Flint 2",
        data={CONF_URL: ROUTER_URL, CONF_USERNAME: "root", CONF_PASSWORD: "pw"},
        **kwargs,
    )


async def test_user_flow(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Flint 2"
    assert result["data"] == {CONF_URL: ROUTER_URL, CONF_USERNAME: "root", CONF_PASSWORD: "pw"}
    assert result["result"].unique_id == ROUTER_MAC
    # Validated against the cloud with the model the router reported
    # (and once more when the new entry is set up).
    assert mock_cloud.await_args_list[0].args[1] == "mt6000"


@pytest.mark.parametrize(
    ("router_error", "cloud_error", "expected"),
    [
        (InvalidAuth("nope"), None, "invalid_auth"),
        (CannotConnect("down"), None, "cannot_connect"),
        (InvalidResponse("html"), None, "invalid_response"),
        (RuntimeError("boom"), None, "unknown"),
        (None, CannotConnect("no internet"), "cloud_unreachable"),
        (None, NoStableFirmware("bogus"), "unsupported_model"),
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


async def test_user_flow_invalid_host(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "ftp://router"}
    )
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    mock_router.assert_not_awaited()


async def test_user_flow_already_configured(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    _entry().add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_flow(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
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


async def test_options_flow(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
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
