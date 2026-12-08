"""Support for Scorbit sensors."""
from __future__ import annotations

from copy import deepcopy

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ScorbitDirectClient
from .const import DOMAIN

ONLINE_FEED_STATES = ("live", "connecting", "reconnecting")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Scorbit sensors from a config entry."""
    client: ScorbitDirectClient = hass.data[DOMAIN][entry.entry_id]
    tracked_uuids: set[str] = set()

    async_add_entities([ScorbitFeedStatusSensor(client)])

    @callback
    def _sync_machines() -> None:
        new_entities: list[SensorEntity] = []
        all_uuids = set(client.machines.keys()) | set(client.high_scores.keys())
        for uuid in all_uuids:
            if uuid not in tracked_uuids:
                tracked_uuids.add(uuid)
                machine = client.machines.get(uuid) or {
                    "game_name": client.machine_names.get(uuid, uuid[:6])
                }
                new_entities.append(ScorbitMachineStateSensor(client, uuid, machine))
                new_entities.append(ScorbitActiveBallSensor(client, uuid, machine))
                new_entities.append(ScorbitActiveModesSensor(client, uuid, machine))
                new_entities.append(ScorbitHighScoreSensor(client, uuid, machine))
                for pos in range(1, 5):
                    new_entities.append(
                        ScorbitPlayerScoreSensor(client, uuid, machine, pos)
                    )
        if new_entities:
            async_add_entities(new_entities)

    _sync_machines()
    entry.async_on_unload(
        async_dispatcher_connect(hass, client.update_signal, _sync_machines)
    )


def _get_active_score_entry(machine: dict) -> dict | None:
    """Return the score entry where ball_in_progress is True."""
    for entry in machine.get("scores", []):
        if entry.get("ball_in_progress"):
            return entry
    return None


def _format_player_name(player: dict | None, position: int) -> str:
    """Extract best display name for a player or fall back to Player N."""
    if not isinstance(player, dict):
        return f"Player {position}"
    return (
        player.get("display_name")
        or player.get("username")
        or player.get("initials")
        or f"Player {position}"
    )


class ScorbitFeedStatusSensor(SensorEntity):
    """Diagnostic sensor tracking the Scorbit feed connection state."""

    _attr_has_entity_name = True
    _attr_name = "Feed Status"
    _attr_icon = "mdi:broadcast"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, client: ScorbitDirectClient) -> None:
        self._client = client
        self._attr_unique_id = f"scorbit_{client.entry_id}_feed_status"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"feed_{client.entry_id}")},
            name=f"{client.entry.title} Feed",
            manufacturer="Scorbit",
            model="Real-Time Data Feed",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> str:
        return self._client.status

    async def async_added_to_hass(self) -> None:
        self.async_write_ha_state()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._client.status_signal, self.async_write_ha_state
            )
        )


class ScorbitBaseEntity(SensorEntity):
    """Base entity grouping sensors into a per-machine Home Assistant device."""

    _attr_has_entity_name = True

    def __init__(self, client: ScorbitDirectClient, uuid: str, initial_data: dict) -> None:
        self._client = client
        self._uuid = uuid
        game_name = (
            initial_data.get("game_name")
            or client.machine_names.get(uuid)
            or uuid[:6]
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, uuid)},
            name=f"{game_name} ({uuid[:6]})",
            manufacturer="Scorbit",
            model=game_name,
            via_device_id=client.service_device_id,
        )

    @property
    def available(self) -> bool:
        return (
            self._uuid in self._client.machines
            and self._client.status in ONLINE_FEED_STATES
        )

    async def async_added_to_hass(self) -> None:
        self.async_write_ha_state()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._client.update_signal, self.async_write_ha_state
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._client.status_signal, self.async_write_ha_state
            )
        )


class ScorbitMachineStateSensor(ScorbitBaseEntity):
    """Tracks whether a machine is actively playing or idle."""

    _attr_name = "Status"

    def __init__(self, client: ScorbitDirectClient, uuid: str, initial_data: dict) -> None:
        super().__init__(client, uuid, initial_data)
        self._attr_unique_id = f"scorbit_{uuid}_status"

    @property
    def icon(self) -> str:
        return "mdi:controller" if self.native_value == "playing" else "mdi:controller-off"

    @property
    def native_value(self) -> str:
        machine = self._client.machines.get(self._uuid, {})
        if machine.get("game_in_progress") and not machine.get("game_ended", False):
            return "playing"
        return "idle"

    @property
    def extra_state_attributes(self) -> dict:
        machine = self._client.machines.get(self._uuid, {})
        active = _get_active_score_entry(machine)
        return {
            "machine_uuid": self._uuid,
            "game_name": machine.get("game_name"),
            "game_in_progress": machine.get("game_in_progress"),
            "game_ended": machine.get("game_ended"),
            "active_player": (
                _format_player_name(active.get("player"), active.get("position", 1))
                if active
                else None
            ),
            "feed_status": self._client.status,
            "updated_at": machine.get("updated_at"),
            "attribution": "Powered by Scorbit",
        }


class ScorbitActiveBallSensor(ScorbitBaseEntity):
    """Tracks the current ball in play (Unavailable when idle)."""

    _attr_name = "Current Ball"
    _attr_icon = "mdi:billiards"

    def __init__(self, client: ScorbitDirectClient, uuid: str, initial_data: dict) -> None:
        super().__init__(client, uuid, initial_data)
        self._attr_unique_id = f"scorbit_{uuid}_ball"

    @property
    def available(self) -> bool:
        """Only mark available while a game is actively playing."""
        if not super().available:
            return False
        machine = self._client.machines.get(self._uuid, {})
        return bool(machine.get("game_in_progress") and not machine.get("game_ended", False))

    @property
    def native_value(self) -> int:
        machine = self._client.machines.get(self._uuid, {})
        active = _get_active_score_entry(machine)
        if active and active.get("ball") is not None:
            return int(active["ball"])
        return 0


class ScorbitActiveModesSensor(ScorbitBaseEntity):
    """Tracks active modes on the ball currently in progress (Unavailable when idle)."""

    _attr_name = "Active Modes"
    _attr_icon = "mdi:flare"

    def __init__(self, client: ScorbitDirectClient, uuid: str, initial_data: dict) -> None:
        super().__init__(client, uuid, initial_data)
        self._attr_unique_id = f"scorbit_{uuid}_modes"

    @property
    def available(self) -> bool:
        """Only mark available while a game is actively playing."""
        if not super().available:
            return False
        machine = self._client.machines.get(self._uuid, {})
        return bool(machine.get("game_in_progress") and not machine.get("game_ended", False))

    @property
    def native_value(self) -> str:
        machine = self._client.machines.get(self._uuid, {})
        active = _get_active_score_entry(machine)
        modes = active.get("modes", []) if active else []
        return ", ".join(modes) if modes else "None"

    @property
    def extra_state_attributes(self) -> dict:
        machine = self._client.machines.get(self._uuid, {})
        active = _get_active_score_entry(machine)
        return {"modes": active.get("modes", []) if active else []}


class ScorbitHighScoreSensor(ScorbitBaseEntity):
    """Tracks persisted high scores for a machine until manually reset."""

    _attr_name = "High Score"
    _attr_icon = "mdi:trophy"
    _attr_native_unit_of_measurement = "pts"

    def __init__(self, client: ScorbitDirectClient, uuid: str, initial_data: dict) -> None:
        super().__init__(client, uuid, initial_data)
        self._attr_unique_id = f"scorbit_{uuid}_high_score"

    @property
    def available(self) -> bool:
        """Persisted locally, so always remain available."""
        return True

    @property
    def native_value(self) -> int:
        board = self._client.high_scores.get(self._uuid, [])
        return int(board[0]["score"]) if board else 0

    @property
    def extra_state_attributes(self) -> dict:
        board = self._client.high_scores.get(self._uuid, [])
        top = board[0] if board else None
        return {
            "champion_name": top.get("player_name") if top else None,
            "champion_initials": top.get("initials") if top else None,
            "achieved_at": top.get("achieved_at") if top else None,
            "name_retention_mode": (
                "forever" if self._client.retain_names_forever else "30_days_rolling"
            ),
            "top_scores": deepcopy(board),
            "session_history": deepcopy(
                self._client.session_history.get(self._uuid, {})
            ),
        }


class ScorbitPlayerScoreSensor(ScorbitBaseEntity):
    """Tracks an individual player position's score (1-4)."""
    
    _attr_icon = "mdi:scoreboard"
    _attr_native_unit_of_measurement = "pts"
    
    def __init__(
        self, client: ScorbitDirectClient, uuid: str, initial_data: dict, position: int
    ) -> None:
        super().__init__(client, uuid, initial_data)
        self._position = position
        self._attr_unique_id = f"scorbit_{uuid}_p{position}_score"
    
    @property
    def name(self) -> str:
        """Return the registered player's name when active, otherwise 'Player N'."""
        if not self.available:
            return f"Player {self._position}"
        entry = self._get_entry()
        if not entry:
            return f"Player {self._position}"
        return _format_player_name(entry.get("player"), self._position)
    
    def _get_entry(self) -> dict | None:
        machine = self._client.machines.get(self._uuid, {})
        for entry in machine.get("scores", []):
            if entry.get("position") == self._position:
                return entry
        return None
    
    @property
    def available(self) -> bool:
        """Only mark available while a game is actively playing and this player slot exists."""
        if not super().available:
            return False
        machine = self._client.machines.get(self._uuid, {})
        if not machine.get("game_in_progress") or machine.get("game_ended", False):
            return False
        return self._get_entry() is not None
    
    @property
    def native_value(self) -> int:
        entry = self._get_entry()
        if entry and entry.get("score") is not None:
            return int(entry["score"])
        return 0
    
    @property
    def extra_state_attributes(self) -> dict:
        entry = self._get_entry()
        if not entry:
            return {"active_slot": False}
    
        player = entry.get("player")
        return {
            "active_slot": True,
            "player_name": _format_player_name(player, self._position),
            "username": player.get("username") if isinstance(player, dict) else None,
            "initials": player.get("initials") if isinstance(player, dict) else None,
            "entity_picture": player.get("avatar") if isinstance(player, dict) else None,
            "ball": entry.get("ball"),
            "ball_in_progress": entry.get("ball_in_progress", False),
            "modes": entry.get("modes", []),
            "is_nfc_verified": entry.get("is_nfc_verified", False),
            "tournament_id": entry.get("tournament_id"),
        }
