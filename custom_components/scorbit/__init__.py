"""The Scorbit integration."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import random
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store

from .const import (
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_MACHINES,
    CONF_SESSION_CLEAR_MINUTES,
    CONF_RETAIN_NAMES_FOREVER,
    DEFAULT_BASE_URL,
    DEFAULT_SESSION_CLEAR_MINUTES,
    DOMAIN,
    ERROR_RECOVERY_INTERVAL,
    EVENT_MACHINES,
    EVENT_NEW_HIGH_SCORE,
    EVENT_UPDATE,
    MAX_CONSECUTIVE_FAILURES,
    MAX_HIGH_SCORES,
    PATH_CREATE_FEED,
    PATH_DELETE_FEED,
    PATH_HEARTBEAT,
    PATH_LIST_MACHINES,
    RETENTION_DAYS,
    STORAGE_KEY,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR, Platform.BUTTON, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Scorbit from a UI config entry."""
    hass.data.setdefault(DOMAIN, {})
    
    client = ScorbitDirectClient(
        hass=hass,
        entry=entry,
        api_key=entry.data[CONF_API_KEY],
        machines=entry.data.get(CONF_MACHINES),
        base_url=entry.data.get(CONF_BASE_URL, DEFAULT_BASE_URL).rstrip("/"),
    )
    await client.async_load_high_scores()
    await client.async_refresh_machine_metadata()
    hass.data[DOMAIN][entry.entry_id] = client
    
    device_registry = dr.async_get(hass)
    service_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"feed_{entry.entry_id}")},
        name=f"{entry.title} Feed",
        manufacturer="Scorbit",
        model="Real-Time Data Feed",
        entry_type=dr.DeviceEntryType.SERVICE,
    )
    client.service_device_id = service_device.id
    
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    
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
    
    
async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow manual deletion of stale Scorbit devices from the UI."""
    return True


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
        self.machine_names: dict[str, str] = {}
        self.session_history: dict[str, dict[str, Any]] = {}
        self._session_clear_unsubs: dict[str, Any] = {}
        self.service_device_id: str | None = None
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
        self._consecutive_failures: int = 0
        self._stopped = False
    
    @property
    def retain_names_forever(self) -> bool:
        return bool(self.entry.options.get(CONF_RETAIN_NAMES_FOREVER, False))
    
    @property
    def session_clear_seconds(self) -> int:
        minutes = int(
            self.entry.options.get(
                CONF_SESSION_CLEAR_MINUTES, DEFAULT_SESSION_CLEAR_MINUTES
            )
        )
        return max(0, minutes) * 60
    
    @property
    def status_signal(self) -> str:
        return f"{DOMAIN}_{self.entry_id}_status"
    
    @property
    def update_signal(self) -> str:
        return f"{DOMAIN}_{self.entry_id}_state_updated"
    
    async def async_refresh_machine_metadata(self) -> None:
        """Fetch and cache game_name for all machines from Scorbit's REST API."""
        session = async_get_clientsession(self.hass)
        url = f"{self._base_url}{PATH_LIST_MACHINES}"
        try:
            async with session.get(
                url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=15,
            ) as resp:
                if resp.status != 200:
                    return
                payload = await resp.json()
        except Exception as err:
            _LOGGER.debug("Failed to fetch machine metadata: %s", err)
            return
        
        machines = (
            payload
            if isinstance(payload, list)
            else payload.get("results") or payload.get("machines") or []
        )
        
        changed = False
        for item in machines:
            if not isinstance(item, dict):
                continue
            uuid = item.get("machine_uuid") or item.get("uuid") or item.get("id")
            g_name = item.get("game_name") or item.get("name")
            if (
                isinstance(uuid, str)
                and uuid
                and isinstance(g_name, str)
                and g_name
                and self.machine_names.get(uuid) != g_name
            ):
                self.machine_names[uuid] = g_name
                changed = True
        
        if changed:
            await self.async_save_high_scores()
    
    async def async_load_high_scores(self) -> None:
        """Load persisted high scores and machine names from Home Assistant storage."""
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            self.high_scores = stored.get("high_scores", {})
            self.machine_names = stored.get("machine_names", {})
            self._recorded_game_keys = stored.get("recorded_game_keys", {})
            if self.apply_retention_policy():
                await self.async_save_high_scores()
    
    async def async_save_high_scores(self) -> None:
        """Save high scores and machine names to Home Assistant storage."""
        await self._store.async_save(
            {
                "high_scores": self.high_scores,
                "machine_names": self.machine_names,
                "recorded_game_keys": self._recorded_game_keys,
            }
        )
    
    async def async_reset_high_scores(self, machine_uuid: str) -> None:
        """Clear saved high scores for a specific machine."""
        self.high_scores.pop(machine_uuid, None)
        self._recorded_game_keys.pop(machine_uuid, None)
        await self.async_save_high_scores()
        async_dispatcher_send(self.hass, self.update_signal)
    
    def _update_session_history(self, new_machines: dict[str, dict]) -> None:
        """Record timestamped score, ball, and mode transitions for the current/last game."""
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        
        for uuid, machine in new_machines.items():
            prev_machine = self.machines.get(uuid, {})
            was_playing = bool(
                prev_machine.get("game_in_progress")
                and not prev_machine.get("game_ended", False)
            )
            is_playing = bool(
                machine.get("game_in_progress")
                and not machine.get("game_ended", False)
            )
        
            # Reset session history when a new game starts
            if is_playing and not was_playing:
                self._cancel_session_clear(uuid)
                self.session_history[uuid] = {
                    "game_name": machine.get("game_name"),
                    "started_at": now_ms,
                    "points": [],
                }
        
            if not is_playing and not was_playing:
                continue
        
            session = self.session_history.setdefault(
                uuid,
                {
                    "game_name": machine.get("game_name"),
                    "started_at": now_ms,
                    "points": [],
                },
            )
        
            scores_map: dict[str, int] = {}
            player_names: dict[str, str] = {}
            active_ball = 0
            active_player: str | None = None
            active_modes: list[str] = []
        
            for entry in machine.get("scores", []):
                if not isinstance(entry, dict):
                    continue
                pos = str(entry.get("position", 1))
                scores_map[pos] = int(entry.get("score") or 0)
                player = entry.get("player")
                if isinstance(player, dict):
                    player_names[pos] = (
                        player.get("display_name")
                        or player.get("username")
                        or player.get("initials")
                        or f"Player {pos}"
                    )
                else:
                    player_names[pos] = f"Player {pos}"
        
                if entry.get("ball_in_progress"):
                    active_ball = int(entry.get("ball") or 0)
                    active_player = pos
                    active_modes = list(entry.get("modes") or [])
        
            session["player_names"] = player_names
            points: list[dict[str, Any]] = session["points"]
            last = points[-1] if points else None
        
            # Only append when telemetry changes or the game ends.
            if (
                last is None
                or last["scores"] != scores_map
                or last["ball"] != active_ball
                or last.get("active_player") != active_player
                or last["modes"] != active_modes
                or not is_playing
            ):
                if len(points) >= 300:
                    points.pop(1)
                points.append(
                    {
                        "t": now_ms,
                        "ball": active_ball,
                        "active_player": active_player,
                        "modes": active_modes,
                        "scores": scores_map,
                    }
              )
          
            if was_playing and not is_playing:
                self._schedule_session_clear(uuid)
    
    def apply_retention_policy(self) -> bool:
        """Expire player names older than 30 days unless retain_names_forever is True."""
        if self.retain_names_forever:
            return False
    
        cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
        changed = False
        
        for entries in self.high_scores.values():
            for item in entries:
                achieved_str = item.get("achieved_at")
                if not achieved_str:
                    continue
                try:
                    achieved_dt = datetime.fromisoformat(
                        achieved_str.replace("Z", "+00:00")
                    )
                    if achieved_dt < cutoff:
                        if item.get("player_name") != "Player" or item.get("initials"):
                            item["player_name"] = "Player"
                            item["initials"] = None
                            item["username"] = None
                            changed = True
                        if item.pop("session", None) is not None:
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
    
            session_snapshot = self._compact_session_snapshot(uuid)
            
            for entry in scores:
                if not isinstance(entry, dict):
                    continue
                raw_score = entry.get("score")
                if not isinstance(raw_score, (int, float)) or raw_score <= 0:
                    continue
            
                pos_str = str(entry.get("position", 1))
                player = entry.get("player")
                if isinstance(player, dict):
                    p_name = (
                        player.get("display_name")
                        or player.get("username")
                        or player.get("initials")
                        or f"Player {pos_str}"
                    )
                    initials = player.get("initials")
                    username = player.get("username")
                else:
                    p_name = f"Player {pos_str}"
                    initials = None
                    username = None
            
                board.append(
                    {
                        "score": int(raw_score),
                        "player_name": p_name,
                        "player_position": pos_str,
                        "initials": initials,
                        "username": username,
                        "is_nfc_verified": bool(entry.get("is_nfc_verified", False)),
                        "achieved_at": machine.get("updated_at") or now_iso,
                        "session": session_snapshot,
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

    def _compact_session_snapshot(self, uuid: str) -> dict[str, Any] | None:
        """Return a downsampled history preserving ball, player, and mode transitions."""
        raw = self.session_history.get(uuid)
        if not isinstance(raw, dict):
            return None
        pts = raw.get("points") or []
        if len(pts) < 2:
            return None
        
        max_pts = 150
        if len(pts) <= max_pts:
            sampled = list(pts)
        else:
            must_keep: set[int] = {0, len(pts) - 1}
            for idx in range(1, len(pts)):
                if (
                    pts[idx].get("ball") != pts[idx - 1].get("ball")
                    or pts[idx].get("active_player") != pts[idx - 1].get("active_player")
                    or pts[idx].get("modes") != pts[idx - 1].get("modes")
                ):
                    must_keep.add(idx)
        
            remaining = max_pts - len(must_keep)
            if remaining > 0:
                step = (len(pts) - 1) / float(remaining + 1)
                for i in range(1, remaining + 1):
                    must_keep.add(round(i * step))
        
            sampled = [pts[idx] for idx in sorted(must_keep)]
        
        return {
            "game_name": raw.get("game_name"),
            "started_at": raw.get("started_at"),
            "player_names": dict(raw.get("player_names") or {}),
            "points": sampled,
        }

    def _cancel_session_clear(self, uuid: str) -> None:
         unsub = self._session_clear_unsubs.pop(uuid, None)
         if unsub:
             unsub()
    
    def _schedule_session_clear(self, uuid: str) -> None:
        self._cancel_session_clear(uuid)
        delay = self.session_clear_seconds
        if delay <= 0:
            return
        
        @callback
        def _clear_now(_now) -> None:
            self._session_clear_unsubs.pop(uuid, None)
            if self.session_history.pop(uuid, None) is not None:
                async_dispatcher_send(self.hass, self.update_signal)
        
        self._session_clear_unsubs[uuid] = async_call_later(
            self.hass, delay, _clear_now
        )

    def start(self) -> None:
        self._stopped = False
        self._consecutive_failures = 0
        self._stream_task = self.hass.async_create_background_task(
            self._run_lifecycle(), f"scorbit_feed_{self.entry_id}"
        )
    
    async def stop(self) -> None:
        """Disconnect SSE, cancel heartbeat and timers, and delete the feed on Scorbit."""
        self._stopped = True
        self._set_status("stopped")
        
        for unsub in self._session_clear_unsubs.values():
            unsub()
        self._session_clear_unsubs.clear()
        
        if self._heartbeat_task and not self._heartbeat_task.done():
            self._heartbeat_task.cancel()
        if self._stream_task and not self._stream_task.done():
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
        
        self._feed_id = None
        self._feed_token = None
        self._endpoint = None
        self._connection_token = None
    
    def _set_status(self, new_status: str) -> None:
        if self.status != new_status:
            self.status = new_status
            async_dispatcher_send(self.hass, self.status_signal)
    
    async def _create_feed(self) -> bool:
        """Create a feed using the sb_live_ API key with SSE transport."""
        session = async_get_clientsession(self.hass)
        url = f"{self._base_url}{PATH_CREATE_FEED}"
        body: dict[str, Any] = {"transport": "sse"}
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
    
            if not self._endpoint or not self._connection_token:
                _LOGGER.error(
                    "Scorbit createFeed response missing endpoint/token. Keys present: %s",
                    list(data.keys()),
                )
                return False
    
            return True
    
    def _apply_token_payload(self, data: dict) -> None:
        """Extract Centrifugo tokens, channel, endpoint, and heartbeat interval."""
        sources = [data] + [v for v in data.values() if isinstance(v, dict)]
    
        for src in sources:
            for key in ("connection_token", "client_token", "token", "jwt"):
                if isinstance(src.get(key), str) and src[key]:
                    self._connection_token = src[key]
                    break
    
            for key in ("subscription_token", "sub_token", "channel_token"):
                if isinstance(src.get(key), str) and src[key]:
                    self._subscription_token = src[key]
                    break
    
            if isinstance(src.get("channel"), str) and src["channel"]:
                self._channel = src["channel"]
    
            for key in ("sse_endpoint", "endpoint", "sse_url", "stream_url", "url"):
                val = src.get(key)
                if isinstance(val, str) and val.startswith(
                    ("http://", "https://", "ws://", "wss://")
                ):
                    self._endpoint = val
                    break
    
            if "heartbeat_interval" in src and src["heartbeat_interval"] is not None:
                self._heartbeat_interval = float(src["heartbeat_interval"])
    
    async def _heartbeat_loop(self) -> None:
        """Refresh feed tokens at the server-dictated heartbeat_interval."""
        session = async_get_clientsession(self.hass)
        consecutive_hb_failures = 0
    
        while not self._stopped and self._feed_id and self._feed_token:
            await asyncio.sleep(self._heartbeat_interval)
            url = f"{self._base_url}{PATH_HEARTBEAT.format(feed_id=self._feed_id)}"
            try:
                async with session.post(
                    url,
                    headers={"Authorization": f"Bearer {self._feed_token}"},
                    timeout=15,
                ) as resp:
                    if resp.status in (401, 403):
                        _LOGGER.error(
                            "Scorbit feed authorization rejected (%s); entering error state",
                            resp.status,
                        )
                        self._set_status("error")
                        if self._stream_task:
                            self._stream_task.cancel()
                        return
                    if resp.status == 404:
                        _LOGGER.warning(
                            "Scorbit feed %s expired on server (404); recreating feed",
                            self._feed_id,
                        )
                        self._feed_id = None
                        self._feed_token = None
                        if self._stream_task:
                            self._stream_task.cancel()
                        return
                    if resp.status == 200:
                        consecutive_hb_failures = 0
                        data = await resp.json()
                        self._apply_token_payload(data)
                        if self._stream_task:
                            self._stream_task.cancel()
                        continue
    
                    consecutive_hb_failures += 1
                    _LOGGER.warning(
                        "Scorbit heartbeat failed with HTTP %s (%d/%d)",
                        resp.status,
                        consecutive_hb_failures,
                        MAX_CONSECUTIVE_FAILURES,
                    )
            except asyncio.CancelledError:
                break
            except Exception as err:
                consecutive_hb_failures += 1
                _LOGGER.warning(
                    "Scorbit heartbeat error (%s) (%d/%d)",
                    err,
                    consecutive_hb_failures,
                    MAX_CONSECUTIVE_FAILURES,
                )
    
            if consecutive_hb_failures >= MAX_CONSECUTIVE_FAILURES:
                _LOGGER.error(
                    "Scorbit heartbeat failed %d consecutive times; entering error state",
                    MAX_CONSECUTIVE_FAILURES,
                )
                self._set_status("error")
                if self._stream_task:
                    self._stream_task.cancel()
                return
    
    async def _wait_for_internet_recovery(self) -> bool:
        """Poll Scorbit's lightweight machines endpoint every 60s until reachable again."""
        session = async_get_clientsession(self.hass)
        url = f"{self._base_url}{PATH_LIST_MACHINES}"
    
        while not self._stopped:
            await asyncio.sleep(ERROR_RECOVERY_INTERVAL)
            if self._stopped:
                return False
            try:
                async with session.get(
                    url,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    timeout=10,
                ) as resp:
                    if resp.status == 200:
                        _LOGGER.info(
                            "Scorbit API is reachable again; recovering from error state"
                        )
                        self._consecutive_failures = 0
                        self._feed_id = None
                        self._feed_token = None
                        return True
                    if resp.status in (401, 403):
                        _LOGGER.error(
                            "Scorbit API key rejected during recovery check (%s)",
                            resp.status,
                        )
            except asyncio.CancelledError:
                return False
            except Exception:
                continue
        return False

    async def _run_lifecycle(self) -> None:
        """Main connection loop with bounded retries and automatic outage recovery."""
        backoff = 1.0
        self._consecutive_failures = 0
    
        while not self._stopped:
            if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                _LOGGER.error(
                    "Scorbit feed reached max retries (%d); entering error state until connection recovers",
                    MAX_CONSECUTIVE_FAILURES,
                )
                self._set_status("error")
                if self._heartbeat_task and not self._heartbeat_task.done():
                    self._heartbeat_task.cancel()
                if not await self._wait_for_internet_recovery():
                    break
                backoff = 1.0
    
            self._set_status("connecting" if not self._feed_id else "reconnecting")
    
            if not self._feed_id:
                created = await self._create_feed()
                if not created:
                    self._consecutive_failures += 1
                    _LOGGER.warning(
                        "Scorbit feed creation attempt %d/%d failed",
                        self._consecutive_failures,
                        MAX_CONSECUTIVE_FAILURES,
                    )
                    if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                        continue
                    await asyncio.sleep(min(30.0, backoff + random.uniform(0, 1)))
                    backoff = min(30.0, backoff * 2)
                    continue
    
                if self._heartbeat_task and not self._heartbeat_task.done():
                    self._heartbeat_task.cancel()
                self._heartbeat_task = self.hass.async_create_background_task(
                    self._heartbeat_loop(), f"scorbit_heartbeat_{self.entry_id}"
                )
    
            try:
                await self._consume_centrifugo_sse()
                self._consecutive_failures += 1
                await asyncio.sleep(min(30.0, backoff + random.uniform(0, 1)))
                backoff = min(30.0, backoff * 2)
            except asyncio.CancelledError:
                if self._stopped or self.status == "ended":
                    break
                task = asyncio.current_task()
                if task is not None:
                    task.uncancel()
                if self.status == "error":
                    self._consecutive_failures = MAX_CONSECUTIVE_FAILURES
                    continue
                self._consecutive_failures = 0
                backoff = 1.0
                continue
            except Exception as err:
                self._consecutive_failures += 1
                _LOGGER.warning(
                    "Scorbit SSE dropped (%s) (%d/%d); reconnecting",
                    err,
                    self._consecutive_failures,
                    MAX_CONSECUTIVE_FAILURES,
                )
                self._set_status("reconnecting")
                if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    continue
                await asyncio.sleep(min(30.0, backoff + random.uniform(0, 1)))
                backoff = min(30.0, backoff * 2)
    
    async def _consume_centrifugo_sse(self) -> None:
        """Connect to Centrifugo's unidirectional POST SSE endpoint."""
        if not self._endpoint or not self._connection_token:
            raise RuntimeError("Missing Centrifugo endpoint or token")
    
        session = async_get_clientsession(self.hass)
        connect_cmd: dict[str, Any] = {"token": self._connection_token}
        if self._channel:
            sub: dict[str, Any] = {}
            if self._subscription_token:
                sub["token"] = self._subscription_token
            connect_cmd["subs"] = {self._channel: sub}
    
        async with session.post(
            self._endpoint,
            json=connect_cmd,
            headers={"Accept": "text/event-stream"},
            timeout=None,
        ) as resp:
            resp.raise_for_status()
            self._set_status("live")
            _LOGGER.info("Scorbit SSE stream is live for feed %s", self._feed_id)
    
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
    
        self._consecutive_failures = 0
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
    
        top_pub = msg.get("pub")
        if isinstance(top_pub, dict) and isinstance(top_pub.get("data"), dict):
            publications.append(top_pub["data"])
    
        push_obj = msg.get("push")
        if isinstance(push_obj, dict):
            pub_obj = push_obj.get("pub")
            if isinstance(pub_obj, dict) and isinstance(pub_obj.get("data"), dict):
                publications.append(pub_obj["data"])
        elif not connect_obj and not top_pub and ("payload" in msg or "machines" in msg):
            publications.append(msg)
    
        for pub_data in publications:
            self._process_feed_publication(pub_data)
    
    @callback
    def _process_feed_publication(self, pub_data: dict) -> None:
        payload = (
            pub_data.get("payload")
            if isinstance(pub_data.get("payload"), dict)
            else pub_data
        )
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
    
        self._update_session_history(new_machines)
        self.machines = new_machines
        names_updated = False
        for uuid, machine in new_machines.items():
            g_name = machine.get("game_name")
            if isinstance(g_name, str) and g_name and self.machine_names.get(uuid) != g_name:
                self.machine_names[uuid] = g_name
                names_updated = True
        
        if self._record_completed_games(new_machines) or names_updated:
            self.hass.async_create_task(self.async_save_high_scores())
        
        async_dispatcher_send(self.hass, self.update_signal)
        self.hass.bus.async_fire(EVENT_UPDATE, payload)
