"""Tests for setup, entities and the polling behaviour."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    MAJOR_VERSION,
    MINOR_VERSION,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.glinet_firmware_monitor.api import (
    CannotConnect,
    InvalidAuth,
    SessionError,
)
from custom_components.glinet_firmware_monitor.const import DOMAIN

from .conftest import ROUTER_MAC, ROUTER_URL, router_info

UPDATE = "update.flint_2_firmware"
INSTALLED = "sensor.flint_2_installed_firmware"
LATEST = "sensor.flint_2_latest_stable_firmware"
LAST_CHECK = "sensor.flint_2_last_firmware_check"


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ROUTER_MAC,
        title="Flint 2",
        data={CONF_URL: ROUTER_URL, CONF_USERNAME: "root", CONF_PASSWORD: "pw"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_setup_update_available(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED

    state = hass.states.get(UPDATE)
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "4.11.4"
    assert state.attributes["latest_version"] == "4.11.5"
    assert state.attributes["release_url"] == "https://dl.gl-inet.com/router/mt6000/stable"
    assert state.attributes["device_class"] == "firmware"
    if (MAJOR_VERSION, MINOR_VERSION) >= (2026, 3):
        # Served locally from the integration's brand/ folder.
        assert state.attributes["entity_picture"] == f"/api/brands/integration/{DOMAIN}/icon.png"
    else:
        # No brands.home-assistant.io picture (there is none for this
        # integration), so the frontend shows the icon from icons.json.
        assert "entity_picture" not in state.attributes

    assert hass.states.get(INSTALLED).state == "4.11.4"
    latest = hass.states.get(LATEST)
    assert latest.state == "4.11.5"
    assert latest.attributes["download_url"].endswith("1797424394.bin")
    assert hass.states.get(LAST_CHECK).state != STATE_UNAVAILABLE

    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, ROUTER_MAC)})
    assert device.name == "Flint 2"
    assert device.model == "MT6000"
    assert (dr.CONNECTION_NETWORK_MAC, ROUTER_MAC) in device.connections
    # No sw_version: it would go stale and could clobber another integration's.
    assert device.sw_version is None

    # Diagnostic entities have the right category.
    ent_reg = er.async_get(hass)
    assert ent_reg.async_get(INSTALLED).entity_category == "diagnostic"


async def test_release_notes(
    hass: HomeAssistant, hass_ws_client, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    await _setup(hass)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "update/release_notes", ATTR_ENTITY_ID: UPDATE})
    result = await client.receive_json()
    assert result["success"]
    assert "<h1>V4.11.5</h1>" in result["result"]


async def test_setup_up_to_date(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    mock_router.return_value = router_info("4.11.5")
    await _setup(hass)
    assert hass.states.get(UPDATE).state == STATE_OFF


async def test_setup_router_on_beta_newer_than_stable(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    mock_router.return_value = router_info("4.12.0")
    await _setup(hass)
    assert hass.states.get(UPDATE).state == STATE_OFF


async def test_setup_retries_when_router_down(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    mock_router.side_effect = CannotConnect("down")
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_auth_failure_starts_reauth(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    mock_router.side_effect = InvalidAuth("bad password")
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_failure_marks_unavailable_and_retries_hourly(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
) -> None:
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    assert coordinator.update_interval == timedelta(hours=24)

    # Next daily check fails at GL.iNet's end: entity becomes unavailable
    # (not "off"), and the next attempt is in an hour, not a day.
    mock_cloud.side_effect = CannotConnect("cloud down")
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE).state == STATE_UNAVAILABLE
    assert coordinator.update_interval == timedelta(hours=1)

    # It recovers an hour later and goes back to the daily schedule.
    mock_cloud.side_effect = None
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE).state == STATE_ON
    assert coordinator.update_interval == timedelta(hours=24)


async def test_new_release_turns_update_on(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
) -> None:
    mock_router.return_value = router_info("4.11.5")
    await _setup(hass)
    assert hass.states.get(UPDATE).state == STATE_OFF

    mock_cloud.return_value = replace(mock_cloud.return_value, version="4.11.6")
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(UPDATE)
    assert state.state == STATE_ON
    assert state.attributes["latest_version"] == "4.11.6"


async def test_unload(hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock) -> None:
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_zero_padded_version_is_not_an_update(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    mock_router.return_value = router_info("4.11.5.0")
    await _setup(hass)
    assert hass.states.get(UPDATE).state == STATE_OFF


async def test_different_router_at_address_goes_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
) -> None:
    """If DHCP/DNS now points at another GL.iNet device, don't report its firmware."""
    entry = await _setup(hass)
    mock_router.return_value = replace(router_info("4.11.5"), mac="94:83:c4:99:99:99")
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE).state == STATE_UNAVAILABLE
    assert entry.runtime_data.update_interval == timedelta(hours=1)
    assert entry.state is ConfigEntryState.LOADED


async def test_session_error_retries_without_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
) -> None:
    """A rejected call after a good login must not ask for the password again."""
    entry = await _setup(hass)
    mock_router.side_effect = SessionError("call: Access denied (-1)")
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE).state == STATE_UNAVAILABLE
    assert entry.runtime_data.update_interval == timedelta(hours=1)
    assert not hass.config_entries.flow.async_progress()


async def test_polling_asks_for_password_after_repeated_rejections(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
) -> None:
    """One rejected login (GL.iNet does that spuriously) must not prompt for the password."""
    entry = await _setup(hass)

    async def tick(hours: int) -> None:
        freezer.tick(timedelta(hours=hours))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    mock_router.side_effect = InvalidAuth("Access denied")
    await tick(24)
    await tick(1)
    assert hass.states.get(UPDATE).state == STATE_UNAVAILABLE
    assert not hass.config_entries.flow.async_progress()

    # A success resets the count.
    mock_router.side_effect = None
    await tick(1)
    assert hass.states.get(UPDATE).state == STATE_ON

    mock_router.side_effect = InvalidAuth("Access denied")
    await tick(24)
    await tick(1)
    assert not hass.config_entries.flow.async_progress()
    await tick(1)
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]
    assert entry.state is ConfigEntryState.LOADED


async def test_router_without_mac_goes_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
) -> None:
    """A MAC-keyed entry must not accept a router that can't be identified."""
    await _setup(hass)
    mock_router.return_value = replace(router_info(), mac=None)
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE).state == STATE_UNAVAILABLE


async def test_skip_survives_equivalent_version_formatting(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_router: AsyncMock,
    mock_cloud: AsyncMock,
) -> None:
    """Skipping 4.11.5 stays skipped if GL.iNet later lists it as 4.11.5.0."""
    from custom_components.glinet_firmware_monitor.api import canonical_version  # noqa: PLC0415

    await _setup(hass)
    await hass.services.async_call("update", "skip", {ATTR_ENTITY_ID: UPDATE}, blocking=True)
    assert hass.states.get(UPDATE).state == STATE_OFF

    # The api layer canonicalises versions; the entity sees the same string.
    mock_cloud.return_value = replace(
        mock_cloud.return_value, version=canonical_version("4.11.5.0")
    )
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE).state == STATE_OFF


async def test_entry_without_mac_keeps_entities_across_reconfigure(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """Without a MAC, entities and the device are keyed by the entry id."""
    mock_router.return_value = replace(router_info(), mac=None)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=None,
        title="Flint 2",
        data={CONF_URL: ROUTER_URL, CONF_USERNAME: "root", CONF_PASSWORD: "pw"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(UPDATE).state == STATE_ON
    registry_entry = er.async_get(hass).async_get(UPDATE)
    assert registry_entry.unique_id == f"{entry.entry_id}_firmware"
    assert dr.async_get(hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "10.0.0.1", CONF_USERNAME: "root", "verify_ssl": False},
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_URL] == "http://10.0.0.1/rpc"
    # Same entity (and history), now reading from the new address.
    assert er.async_get(hass).async_get(UPDATE).id == registry_entry.id
    assert hass.states.get(UPDATE).state == STATE_ON


async def test_icons_are_loaded(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """icons.json is valid and provides the icons the frontend shows."""
    from homeassistant.helpers.icon import async_get_icons  # noqa: PLC0415

    await _setup(hass)
    icons = (await async_get_icons(hass, "entity", integrations=[DOMAIN]))[DOMAIN]
    assert icons["update"]["firmware"]["default"] == "mdi:router-wireless"
    assert icons["sensor"]["installed_firmware"]["default"] == "mdi:chip"


def test_brand_icons() -> None:
    """The integration's own icons, as Home Assistant 2026.3+ expects them."""
    from pathlib import Path  # noqa: PLC0415

    from PIL import Image  # noqa: PLC0415

    brand = Path(__file__).parents[1] / "custom_components" / DOMAIN / "brand"
    for prefix in ("", "dark_"):
        for name, size in ((f"{prefix}icon.png", 256), (f"{prefix}icon@2x.png", 512)):
            with Image.open(brand / name) as image:
                assert image.format == "PNG"
                assert image.size == (size, size)
                assert image.mode == "RGBA"
                # A transparent background around opaque artwork.
                assert image.getextrema()[3] == (0, 255)


async def test_update_picture_uses_local_brand_when_served(
    hass: HomeAssistant, mock_router: AsyncMock, mock_cloud: AsyncMock
) -> None:
    """From HA 2026.3 the update entity keeps Home Assistant's brand picture."""
    with patch("custom_components.glinet_firmware_monitor.update._LOCAL_BRANDS_VERSION", (0, 0)):
        await _setup(hass)
    picture = hass.states.get(UPDATE).attributes["entity_picture"]
    # Whatever Home Assistant's default is (on 2026.3+ the local brand/ icon).
    assert picture.endswith(f"/{DOMAIN}/icon.png")
