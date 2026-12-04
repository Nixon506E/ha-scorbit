"""Support for Scorbit buttons."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ScorbitDirectClient
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Scorbit button entities."""
    client: ScorbitDirectClient = hass.data[DOMAIN][entry.entry_id]
    tracked_uuids: set[str] = set()

    @callback
    def _sync_machines() -> None:
        new_entities: list[ButtonEntity] = []
        for uuid, machine in client.machines.items():
            if uuid not in tracked_uuids:
                tracked_uuids.add(uuid)
                new_entities.append(ScorbitResetHighScoresButton(client, uuid, machine))
        if new_entities:
            async_add_entities(new_entities)

    _sync_machines()
    entry.async_on_unload(
        async_dispatcher_connect(hass, client.update_signal, _sync_machines)
    )


class ScorbitResetHighScoresButton(ButtonEntity):
    """Button to clear persisted high scores for a specific machine."""

    _attr_has_entity_name = True
    _attr_name = "Reset High Scores"
    _attr_icon = "mdi:trophy-broken"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, client: ScorbitDirectClient, uuid: str, initial_data: dict
    ) -> None:
        self._client = client
        self._uuid = uuid
        game_name = initial_data.get("game_name", uuid[:6])
        self._attr_unique_id = f"scorbit_{uuid}_reset_high_scores"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, uuid)},
            name=f"{game_name} ({uuid[:6]})",
            manufacturer="Scorbit",
            model=game_name,
            via_device_id=client.service_device_id,
        )

    async def async_press(self) -> None:
        """Clear saved high scores when pressed."""
        await self._client.async_reset_high_scores(self._uuid)
