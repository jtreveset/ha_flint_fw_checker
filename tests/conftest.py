"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Generator
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.glinet_firmware_monitor.api import (
    FirmwareRelease,
    RouterInfo,
    select_latest_stable,
)

FIXTURES = Path(__file__).parent / "fixtures"

ROUTER_MAC = "94:83:c4:00:11:22"
ROUTER_URL = "http://192.168.8.1/rpc"


def load_cloud_fixture() -> dict[str, Any]:
    """Real (trimmed) response of GL.iNet's firmware API for mt6000."""
    return json.loads((FIXTURES / "cloud_mt6000.json").read_text())


def router_info(version: str = "4.11.4") -> RouterInfo:
    """Router info as a Flint 2 reports it."""
    return RouterInfo(
        model="mt6000", firmware_version=version, firmware_type="release1", mac=ROUTER_MAC
    )


def latest_release() -> FirmwareRelease:
    """Latest stable release from the fixture (4.11.5)."""
    return select_latest_stable(load_cloud_fixture(), "mt6000")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow loading custom integrations in all tests."""


@pytest.fixture
def mock_router() -> Generator[AsyncMock]:
    """Patch the router client used by setup and the config flow."""
    with patch(
        "custom_components.glinet_firmware_monitor.api.GlinetRouterClient.async_get_router_info",
        new_callable=AsyncMock,
        return_value=router_info(),
    ) as mock:
        yield mock


@pytest.fixture
def mock_cloud() -> Generator[AsyncMock]:
    """Patch the cloud lookup in both places it is imported."""
    mock = AsyncMock(return_value=latest_release())
    with (
        patch(
            "custom_components.glinet_firmware_monitor.coordinator.async_get_latest_stable",
            mock,
        ),
        patch(
            "custom_components.glinet_firmware_monitor.config_flow.async_get_latest_stable",
            mock,
        ),
    ):
        yield mock
