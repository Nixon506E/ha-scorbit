import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import random
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import (
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_MACHINES,
    CONF_RETAIN_NAMES_FOREVER,
    DEFAULT_BASE_URL,
    DOMAIN,
    EVENT_MACHINES,
    EVENT_UPDATE,
    EVENT_NEW_HIGH_SCORE,
    MAX_HIGH_SCORES,
    PATH_CREATE_FEED,
    PATH_DELETE_FEED,
    PATH_HEARTBEAT,
    RETENTION_DAYS,
    STORAGE_KEY,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR, Platform.BUTTON]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Scorbit Real-Time Feed from a UI config entry."""
    hass.data.setdefault(DOMAIN, {})
    
    client = ScorbitDirectClient(
        hass=hass,
        entry=entry,
        api_key=entry.data[CONF_API_KEY],
        machines=entry.data.get(CONF_MACHINES),
        base_url=entry.data.get(CONF_BASE_URL, DEFAULT_BASE_URL).rstrip("/"),
    )
    await client.async_load_high_scores()
    hass.data[DOMAIN][entry.entry_id] = client
    
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    client.start()
    
    async def _on_options_updated(hass: HomeAssistant, updated_entry: ConfigEntry) -> None:
        client.apply_retention_policy()
        await client.async_save_high_scores()
        async_dispatcher_send(hass, client.update_signal)
    
    entry.async_on_unload(entry.add_update_listener(_on_options_updated))
    
    async def _on_stop(_event) -> None:
        await client.stop()
    
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop)
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry and delete its remote Scorbit feed."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    client: ScorbitDirectClient | None = hass.data[DOMAIN].pop(entry.entry_id, None)
    if client:
        await client.stop()
    return unload_ok


class ScorbitDirectClient:
    """Direct Python client for the Scorbit Real-Time Data Feed (SSE transport)."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api_key: str,
        machines: list[str] | None = None,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.entry_id = entry.entry_id
        self._api_key = api_key
        self._requested_machines = machines
        self._base_url = base_url
        
        self.status: str = "idle"
        self.machines: dict[str, dict] = {}
        self.high_scores: dict[str, list[dict[str, Any]]] = {}
        self._recorded_game_keys: dict[str, str] = {}
        self._store = Store[dict[str, Any]](
            hass, STORAGE_VERSION, f"{STORAGE_KEY}_{self.entry_id}"
        )
        
        self._feed_id: str | None = None
        self._feed_token: str | None = None
        self._connection_token: str | None = None
        self._subscription_token: str | None = None
        self._channel: str | None = None
        self._endpoint: str | None = None
        self._heartbeat_interval: float = 30.0
        
        self._stream_task: asyncio.Task | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._stopped = False

    @property
    def retain_names_forever(self) -> bool:
        return bool(self.entry.options.get(CONF_RETAIN_NAMES_FOREVER, False))

    @property
    def status_signal(self) -> str:
        return f"{DOMAIN}_{self.entry_id}_status"
    
    @property
    def update_signal(self) -> str:
        return f"{DOMAIN}_{self.entry_id}_state_updated"

    async def async_load_high_scores(self) -> None:
        """Load persisted high scores from Home Assistant storage."""
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            self.high_scores = stored.get("high_scores", {})
            self._recorded_game_keys = stored.get("recorded_game_keys", {})
            if self.apply_retention_policy():
                await self.async_save_high_scores()
    
    async def async_save_high_scores(self) -> None:
        """Save high scores to Home Assistant storage."""
        await self._store.async_save(
            {
                "high_scores": self.high_scores,
                "recorded_game_keys": self._recorded_game_keys,
            }
        )
    
    async def async_reset_high_scores(self, machine_uuid: str) -> None:
        """Clear saved high scores for a specific machine."""
        self.high_scores.pop(machine_uuid, None)
        self._recorded_game_keys.pop(machine_uuid, None)
        await self.async_save_high_scores()
        async_dispatcher_send(self.hass, self.update_signal)
    
    def apply_retention_policy(self) -> bool:
        """Expire player names older than 30 days unless retain_names_forever is True."""
        if self.retain_names_forever:
            return False
    
        cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
        changed = False
    
        for entries in self.high_scores.values():
            for item in entries:
                if not item.get("player_name") and not item.get("initials"):
                    continue
                achieved_str = item.get("achieved_at")
                if not achieved_str:
                    continue
                try:
                    achieved_dt = datetime.fromisoformat(
                        achieved_str.replace("Z", "+00:00")
                    )
                    if achieved_dt < cutoff:
                        item["player_name"] = "Player"
                        item["initials"] = None
                        item["username"] = None
                        changed = True
                except ValueError:
                    continue
    
        return changed
    
    def _record_completed_games(self, machines: dict[str, dict]) -> bool:
        """Check for finished games (game_ended=True), update high scores, and fire new #1 event."""
        changed = self.apply_retention_policy()
        now_iso = datetime.now(timezone.utc).isoformat()
        
        for uuid, machine in machines.items():
            if not machine.get("game_ended"):
                continue
        
            scores = machine.get("scores") or []
            if not scores:
                continue
        
            # Deduplicate identical game_ended updates using updated_at + score tuple
            score_sig = tuple(
                (s.get("position"), s.get("score"))
                for s in scores
                if isinstance(s, dict)
            )
            game_key = f"{machine.get('updated_at', '')}:{score_sig}"
            if self._recorded_game_keys.get(uuid) == game_key:
                continue
        
            self._recorded_game_keys[uuid] = game_key
            board = list(self.high_scores.get(uuid, []))
            previous_top = board[0] if board else None
            previous_top_score = int(previous_top["score"]) if previous_top else 0
        
            for entry in scores:
                if not isinstance(entry, dict):
                    continue
                raw_score = entry.get("score")
                if not isinstance(raw_score, (int, float)) or raw_score <= 0:
                    continue
        
                player = entry.get("player")
                if isinstance(player, dict):
                    p_name = (
                        player.get("display_name")
                        or player.get("username")
                        or player.get("initials")
                        or f"Player {entry.get('position', 1)}"
                    )
                    initials = player.get("initials")
                    username = player.get("username")
                else:
                    p_name = f"Player {entry.get('position', 1)}"
                    initials = None
                    username = None
        
                board.append(
                    {
                        "score": int(raw_score),
                        "player_name": p_name,
                        "initials": initials,
                        "username": username,
                        "is_nfc_verified": bool(entry.get("is_nfc_verified", False)),
                        "achieved_at": machine.get("updated_at") or now_iso,
                    }
                )
        
            board.sort(key=lambda x: x["score"], reverse=True)
            self.high_scores[uuid] = board[:MAX_HIGH_SCORES]
            changed = True
        
            # Fire scorbit_new_high_score if a new #1 Grand Champion score was set
            if board and board[0]["score"] > previous_top_score:
                new_top = board[0]
                self.hass.bus.async_fire(
                    EVENT_NEW_HIGH_SCORE,
                    {
                        "machine_uuid": uuid,
                        "game_name": machine.get("game_name"),
                        "score": new_top["score"],
                        "previous_score": previous_top_score,
                        "player_name": new_top["player_name"],
                        "initials": new_top.get("initials"),
                        "username": new_top.get("username"),
                        "is_nfc_verified": new_top.get("is_nfc_verified", False),
                        "achieved_at": new_top["achieved_at"],
                    },
                )
        
        return changed
    
        return changed

    def start(self) -> None:
        self._stopped = False
        self._stream_task = self.hass.async_create_background_task(
            self._run_lifecycle(), f"scorbit_feed_{self.entry_id}"
        )

    async def stop(self) -> None:
        """Disconnect SSE, cancel heartbeat, and delete the feed on Scorbit."""
        self._stopped = True
        self._set_status("stopped")
        
        if self._heartbeat_task:
            self._heartbeat_task.cancel()
        if self._stream_task:
            self._stream_task.cancel()
        
        if self._feed_id and self._feed_token:
            session = async_get_clientsession(self.hass)
            url = f"{self._base_url}{PATH_DELETE_FEED.format(feed_id=self._feed_id)}"
            try:
                async with session.delete(
                    url,
                    headers={"Authorization": f"Bearer {self._feed_token}"},
                    timeout=10,
                ) as resp:
                    _LOGGER.info(
                        "Deleted Scorbit feed %s (status %s)", self._feed_id, resp.status
                    )
            except Exception as err:
                _LOGGER.debug("Failed to delete Scorbit feed on exit: %s", err)

    def _set_status(self, new_status: str) -> None:
        if self.status != new_status:
            self.status = new_status
            async_dispatcher_send(self.hass, self.status_signal)

    async def _create_feed(self) -> bool:
        """Create a feed using the sb_live_ API key with SSE transport."""
        session = async_get_clientsession(self.hass)
        url = f"{self._base_url}{PATH_CREATE_FEED}"
        body: dict = {"transport": "sse"}
        if self._requested_machines:
            body["machines"] = self._requested_machines
        
        async with session.post(
            url,
            json=body,
            headers={"Authorization": f"Bearer {self._api_key}"},
            timeout=15,
        ) as resp:
            data = await resp.json()
            if resp.status != 201:
                _LOGGER.error("Scorbit feed creation failed (%s): %s", resp.status, data)
                return False
        
            self._feed_id = data.get("feed_id") or data.get("id")
            self._feed_token = data.get("feed_token")
            self._apply_token_payload(data)
            return True

    def _apply_token_payload(self, data: dict) -> None:
        """Extract Centrifugo tokens, channel, endpoint, and heartbeat interval."""
        src = data.get("tokens") or data.get("centrifugo") or data
        if not isinstance(src, dict):
            src = data
        
        if "connection_token" in src:
            self._connection_token = src["connection_token"]
        elif "token" in src:
            self._connection_token = src["token"]
        
        if "subscription_token" in src:
            self._subscription_token = src["subscription_token"]
        if "channel" in src:
            self._channel = src["channel"]
        elif "channel" in data:
            self._channel = data["channel"]
        if "endpoint" in src:
            self._endpoint = src["endpoint"]
        elif "endpoint" in data:
            self._endpoint = data["endpoint"]
        if "heartbeat_interval" in data:
            self._heartbeat_interval = float(data["heartbeat_interval"])
        elif "heartbeat_interval" in src:
            self._heartbeat_interval = float(src["heartbeat_interval"])

    async def _heartbeat_loop(self) -> None:
        """Refresh feed tokens at the server-dictated heartbeat_interval."""
        session = async_get_clientsession(self.hass)
        while not self._stopped and self._feed_id and self._feed_token:
            await asyncio.sleep(self._heartbeat_interval)
            url = f"{self._base_url}{PATH_HEARTBEAT.format(feed_id=self._feed_id)}"
            try:
                async with session.post(
                    url,
                    headers={"Authorization": f"Bearer {self._feed_token}"},
                    timeout=15,
                ) as resp:
                    if resp.status in (401, 403, 404):
                        _LOGGER.warning("Scorbit feed ended by server (%s)", resp.status)
                        self._set_status("ended")
                        if self._stream_task:
                            self._stream_task.cancel()
                        return
                    if resp.status == 200:
                        data = await resp.json()
                        self._apply_token_payload(data)
                        if self._stream_task:
                            self._stream_task.cancel()
            except asyncio.CancelledError:
                break
            except Exception as err:
                _LOGGER.debug("Scorbit heartbeat retryable error: %s", err)

    async def _run_lifecycle(self) -> None:
        """Main connection loop with exponential backoff."""
        backoff = 1.0
        while not self._stopped:
            self._set_status("connecting")
            if not self._feed_id:
                created = await self._create_feed()
                if not created:
                    await asyncio.sleep(min(30.0, backoff + random.uniform(0, 1)))
                    backoff = min(30.0, backoff * 2)
                    continue
                self._heartbeat_task = self.hass.async_create_background_task(
                    self._heartbeat_loop(), f"scorbit_heartbeat_{self.entry_id}"
                )
        
            try:
                await self._consume_centrifugo_sse()
                backoff = 1.0
            except asyncio.CancelledError:
                if self._stopped or self.status == "ended":
                    break
                continue
            except Exception as err:
                _LOGGER.warning("Scorbit SSE dropped (%s); reconnecting", err)
                self._set_status("reconnecting")
                await asyncio.sleep(min(30.0, backoff + random.uniform(0, 1)))
                backoff = min(30.0, backoff * 2)

    async def _consume_centrifugo_sse(self) -> None:
        """Connect to Centrifugo's unidirectional POST SSE endpoint."""
        if not self._endpoint or not self._connection_token:
            raise RuntimeError("Missing Centrifugo endpoint or token")
        
        session = async_get_clientsession(self.hass)
        connect_cmd: dict = {"connect": {"token": self._connection_token}}
        if self._channel:
            sub: dict = {"channel": self._channel}
            if self._subscription_token:
                sub["token"] = self._subscription_token
            connect_cmd["connect"]["subs"] = {self._channel: sub}
        
        async with session.post(
            self._endpoint,
            json=connect_cmd,
            headers={"Accept": "text/event-stream"},
            timeout=None,
        ) as resp:
            resp.raise_for_status()
            self._set_status("live")
        
            buffer = b""
            async for chunk in resp.content.iter_any():
                buffer += chunk
                while b"\n" in buffer:
                    raw_line, buffer = buffer.split(b"\n", 1)
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
        
                    data_str = line[5:].strip()
                    if data_str == "{}":
                        continue
        
                    self._handle_centrifugo_frame(data_str)

    @callback
    def _handle_centrifugo_frame(self, raw_json: str) -> None:
        try:
            msg = json.loads(raw_json)
        except json.JSONDecodeError:
            return
    
        if not isinstance(msg, dict):
            return
    
        # Collect all publication data objects from either:
        # 1) Initial connect snapshot: msg["connect"]["subs"][<channel>]["publications"][i]["data"]
        # 2) Live push publication:     msg["push"]["pub"]["data"] (or flat msg)
        publications: list[dict] = []
    
        connect_obj = msg.get("connect")
        if isinstance(connect_obj, dict):
            subs = connect_obj.get("subs")
            if isinstance(subs, dict):
                for sub_info in subs.values():
                    if isinstance(sub_info, dict):
                        for pub in sub_info.get("publications") or []:
                            if isinstance(pub, dict) and isinstance(pub.get("data"), dict):
                                publications.append(pub["data"])
    
        push_obj = msg.get("push")
        if isinstance(push_obj, dict):
            pub_obj = push_obj.get("pub")
            if isinstance(pub_obj, dict) and isinstance(pub_obj.get("data"), dict):
                publications.append(pub_obj["data"])
        elif "payload" in msg or "machines" in msg:
            publications.append(msg)
    
        for pub_data in publications:
            self._process_feed_publication(pub_data)
    
    @callback
    def _process_feed_publication(self, pub_data: dict) -> None:
        payload = pub_data.get("payload") if isinstance(pub_data.get("payload"), dict) else pub_data
        machines_list = payload.get("machines")
        if not isinstance(machines_list, list):
            return
    
        prev_uuids = set(self.machines.keys())
        new_machines = {
            m["machine_uuid"]: m
            for m in machines_list
            if isinstance(m, dict) and m.get("machine_uuid")
        }
        new_uuids = set(new_machines.keys())
    
        if prev_uuids != new_uuids:
            self.hass.bus.async_fire(
                EVENT_MACHINES,
                {
                    "added": list(new_uuids - prev_uuids),
                    "removed": list(prev_uuids - new_uuids),
                    "machines": list(new_uuids),
                },
            )
    
        self.machines = new_machines
        if self._record_completed_games(new_machines):
            self.hass.async_create_task(self.async_save_high_scores())
        
        async_dispatcher_send(self.hass, self.update_signal)
        self.hass.bus.async_fire(EVENT_UPDATE, payload)
