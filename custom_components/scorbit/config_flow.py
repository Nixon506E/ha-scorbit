"""Config flow for Scorbit integration."""
from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_API_KEY,
    CONF_MACHINES,
    CONF_SAVE_SESSION_GRAPHS,
    CONF_SESSION_CLEAR_MINUTES,
    CONF_RETAIN_NAMES_FOREVER,
    DEFAULT_BASE_URL,
    DEFAULT_SESSION_CLEAR_MINUTES,
    DOMAIN,
    PATH_LIST_MACHINES,
)

_LOGGER = logging.getLogger(__name__)


class ScorbitConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Scorbit."""

    VERSION = 1

    def __init__(self) -> None:
        self._api_key: str = ""
        self._discovered_machines: list[dict[str, Any]] = []
        self._scope_type: str = "unknown"

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> ScorbitOptionsFlow:
        """Return the options flow handler."""
        return ScorbitOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Step 1: Enter and validate the sb_live_ API key."""
        errors: dict[str, str] = {}

        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()

            if not api_key.startswith("sb_live_"):
                errors["base"] = "invalid_api_key_format"
            else:
                await self.async_set_unique_id(api_key[:20])
                self._abort_if_unique_id_configured()

                session = async_get_clientsession(self.hass)
                url = f"{DEFAULT_BASE_URL}{PATH_LIST_MACHINES}"
                try:
                    async with session.get(
                        url,
                        headers={"Authorization": f"Bearer {api_key}"},
                        timeout=15,
                    ) as resp:
                        if resp.status in (401, 403):
                            errors["base"] = "invalid_auth"
                        elif resp.status != 200:
                            _LOGGER.warning(
                                "Scorbit listMachines returned HTTP %s", resp.status
                            )
                            errors["base"] = "cannot_connect"
                        else:
                            data = await resp.json()
                            self._api_key = api_key
                            self._scope_type = data.get("scope_type", "scope")
                            self._discovered_machines = data.get("machines", [])
                            return await self.async_step_machines()
                except (aiohttp.ClientError, TimeoutError):
                    errors["base"] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Unexpected error during Scorbit config flow")
                    errors["base"] = "unknown"

        schema = vol.Schema(
            {
                vol.Required(CONF_API_KEY): str,
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
        )

    def _build_entry_title(self, selected_uuids: list[str]) -> str:
        """Build a human-friendly integration/device title from the key scope."""
        active_machines = (
            [m for m in self._discovered_machines if m.get("uuid") in selected_uuids]
            if selected_uuids
            else self._discovered_machines
        )
    
        # 1. Single machine (either machine-scoped key or 1 machine selected)
        if len(active_machines) == 1:
            game = active_machines[0].get("game_name")
            if game:
                return game
    
        # 2. Venue-scoped key or all active machines belong to a single venue
        venue_names = sorted(
            {
                (m.get("venue") or {}).get("name")
                for m in active_machines
                if isinstance(m.get("venue"), dict) and (m.get("venue") or {}).get("name")
            }
        )
        if len(venue_names) == 1:
            return venue_names[0]
        if len(venue_names) > 1:
            return f"{venue_names[0]} (+{len(venue_names) - 1} venues)"
    
        # 3. Fallback when venue metadata is absent
        if selected_uuids:
            return f"Scorbit Feed ({len(selected_uuids)} machines)"
        return f"Scorbit Feed ({self._scope_type})"
    
    async def async_step_machines(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Step 2: Optionally narrow the feed to specific machines."""
        errors: dict[str, str] = {}
    
        if user_input is not None:
            selected: list[str] = user_input.get(CONF_MACHINES) or []
            if len(selected) > 50:
                errors["base"] = "scope_too_large"
            elif not selected and len(self._discovered_machines) > 50:
                errors["base"] = "scope_too_large"
            else:
                title = self._build_entry_title(selected)
                entry_data: dict[str, Any] = {
                    CONF_API_KEY: self._api_key,
                }
                if selected:
                    entry_data[CONF_MACHINES] = selected
    
                return self.async_create_entry(
                    title=title,
                    data=entry_data,
                    options={CONF_RETAIN_NAMES_FOREVER: False},
                )
    
        options: list[SelectOptionDict] = []
        for m in self._discovered_machines:
            uuid = m.get("uuid")
            if not uuid:
                continue
            game = m.get("game_name", "Unknown Game")
            venue = (m.get("venue") or {}).get("name", "")
            label = f"{game} — {venue} ({uuid[:8]})" if venue else f"{game} ({uuid[:8]})"
            options.append(SelectOptionDict(value=uuid, label=label))
    
        schema = vol.Schema(
            {
                vol.Optional(CONF_MACHINES, default=[]): SelectSelector(
                    SelectSelectorConfig(
                        options=options,
                        multiple=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
    
        return self.async_show_form(
            step_id="machines",
            data_schema=schema,
            errors=errors,
        )


class ScorbitOptionsFlow(config_entries.OptionsFlow):
    """Handle options for Scorbit."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage high score name retention options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_RETAIN_NAMES_FOREVER,
                    default=self._config_entry.options.get(
                        CONF_RETAIN_NAMES_FOREVER, False
                    ),
                ): bool,
                vol.Optional(
                    CONF_SAVE_SESSION_GRAPHS,
                    default=self._config_entry.options.get(
                        CONF_SAVE_SESSION_GRAPHS, True
                    ),
                ): bool,
                vol.Optional(
                    CONF_SESSION_CLEAR_MINUTES,
                    default=self._config_entry.options.get(
                        CONF_SESSION_CLEAR_MINUTES,
                        DEFAULT_SESSION_CLEAR_MINUTES,
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=1440)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

