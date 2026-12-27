"""Lets paired phones reach the Hobkin add-on through Home Assistant's own remote access."""
from __future__ import annotations

import asyncio
import logging

from aiohttp import ClientError, ClientWebSocketResponse, WSMsgType, web

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.ban import process_wrong_login
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_ADDRESS, DOMAIN, UNAUTHORIZED

_LOGGER = logging.getLogger(__name__)
MAX_PHONES = 10
MAX_FROM_PHONE = 64 * 1024  # a microphone frame is about 1 kB
MAX_FROM_HOME = 1024 * 1024
FIRST_ANSWER_S = 10
PING_S = 20  # shorter than the idle limit of common proxies


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if (relay := hass.data.get(DOMAIN)) is None:
        relay = hass.data[DOMAIN] = Relay()
        hass.http.register_view(relay)  # Home Assistant cannot take a view away again; without an address it answers 404
    relay.address = entry.data[CONF_ADDRESS]
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    relay: Relay = hass.data[DOMAIN]
    relay.address = None
    for ws in list(relay.open):
        await ws.close()
    return True


class Relay(HomeAssistantView):
    """
    Open to the internet, so it does one thing: it asks the add-on whether it knows the phone's token, and only
    then passes messages on. Pairing is not offered here; that works at home only.
    """

    url = "/api/hobkin/ws"
    name = "api:hobkin:ws"
    requires_auth = False

    def __init__(self) -> None:
        self.address: str | None = None
        self.open: set[ClientWebSocketResponse] = set()
        self.asking = 0

    async def get(self, request: web.Request) -> web.StreamResponse:
        if self.address is None:
            return web.Response(status=404)
        token = request.headers.get("Authorization", "")
        if not token.startswith("Bearer ") or not web.WebSocketResponse().can_prepare(request):
            return web.Response(status=401)
        if len(self.open) + self.asking >= MAX_PHONES:
            return web.Response(status=503)
        self.asking += 1
        try:
            addon = await async_get_clientsession(request.app["hass"]).ws_connect(
                f"ws://{self.address}/", headers={"Authorization": token}, heartbeat=PING_S, max_msg_size=MAX_FROM_HOME)
        except (ClientError, OSError, TimeoutError) as err:
            _LOGGER.warning("The Hobkin add-on does not answer at %s: %r", self.address, err)
            return web.Response(status=502)
        finally:
            self.asking -= 1
        self.open.add(addon)
        try:
            return await self._serve(request, addon)
        finally:
            self.open.discard(addon)
            await addon.close()

    async def _serve(self, request: web.Request, addon: ClientWebSocketResponse) -> web.StreamResponse:
        try:
            first = await addon.receive(FIRST_ANSWER_S)
        except TimeoutError:
            return web.Response(status=502)
        if first.type is not WSMsgType.TEXT:
            if addon.close_code == UNAUTHORIZED:
                await process_wrong_login(request)
                return web.Response(status=401)
            return web.Response(status=502)
        phone = web.WebSocketResponse(heartbeat=PING_S, max_msg_size=MAX_FROM_PHONE)
        await phone.prepare(request)
        await phone.send_str(first.data)
        ways = [asyncio.ensure_future(_pass_on(phone, addon)), asyncio.ensure_future(_pass_on(addon, phone))]
        try:
            await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for way in ways:
                way.cancel()
            await asyncio.gather(*ways, return_exceptions=True)
        await phone.close(code=UNAUTHORIZED if addon.close_code == UNAUTHORIZED else 1000)
        return phone


async def _pass_on(source, target) -> None:
    async for msg in source:
        if msg.type is WSMsgType.TEXT:
            await target.send_str(msg.data)
        elif msg.type is WSMsgType.BINARY:
            await target.send_bytes(msg.data)
