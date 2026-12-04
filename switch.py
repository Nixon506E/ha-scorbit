"""Support for Scorbit switches."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import ScorbitDirectClient
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the single Scorbit feed connection switch."""
    client: ScorbitDirectClient = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([ScorbitFeedSwitch(client)])


class ScorbitFeedSwitch(RestoreEntity, SwitchEntity):
    """Switch to connect or disconnect the live Scorbit data feed."""

    _attr_has_entity_name = True
    _attr_name = "Feed Connection"
    _attr_icon = "mdi:broadcast"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, client: ScorbitDirectClient) -> None:
        self._client = client
        self._attr_unique_id = f"scorbit_{client.entry_id}_feed_switch"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"feed_{client.entry_id}")},
            name=f"{client.entry.title} Feed",
            manufacturer="Scorbit",
            model="Real-Time Data Feed",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def is_on(self) -> bool:
        return self._client.status not in ("idle", "stopped", "ended")
    
    async def async_turn_on(self, **kwargs) -> None:
        if not self.is_on:
            self._client.start()
    
    async def async_turn_off(self, **kwargs) -> None:
        if self.is_on:
            await self._client.stop()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state != "off":
            self._client.start()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._client.status_signal, self.async_write_ha_state
            )
        )
