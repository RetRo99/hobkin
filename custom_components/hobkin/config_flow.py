from __future__ import annotations

from typing import Any

import voluptuous as vol
from aiohttp import ClientError

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_ADDRESS, DEFAULT_ADDRESS, DOMAIN, UNAUTHORIZED


class HobkinFlow(ConfigFlow, domain=DOMAIN):
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        address = (user_input or {}).get(CONF_ADDRESS, DEFAULT_ADDRESS).strip()
        if user_input is not None:
            if await self._is_hobkin(address):
                return self.async_create_entry(title="Hobkin", data={CONF_ADDRESS: address})
            errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="user", errors=errors, data_schema=vol.Schema({vol.Required(CONF_ADDRESS, default=address): str}))

    async def _is_hobkin(self, address: str) -> bool:
        """The add-on turns away a caller without a token in its own way."""
        try:
            async with async_get_clientsession(self.hass).ws_connect(f"ws://{address}/") as ws:
                await ws.receive(10)
                return ws.close_code == UNAUTHORIZED
        except (ClientError, OSError, TimeoutError, ValueError):
            return False
