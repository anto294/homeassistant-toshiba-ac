"""A local stand-in for the Toshiba cloud, which counts every request it receives."""

from __future__ import annotations

import asyncio
import base64
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
import time
from typing import Any
from unittest.mock import patch

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.toshiba_ac_link.const import DOMAIN

UNIT_ID = "11111111-1111-1111-1111-111111111111"
OTHER_UNIT_ID = "22222222-2222-2222-2222-222222222222"
UNIT_STATE = "3144114131640010171bfe0b00001002000000"
RUNNING_STATE = "3042124131640010171bfe0b00001002000000"


# ---------------------------
#   make_jwt
# ---------------------------
def make_jwt(lifetime_s: float = 730 * 86400) -> str:
    """Return a token shaped like Toshiba's, which expires after the given time."""

    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    claims = {"exp": time.time() + lifetime_s}
    return f"{part({'alg': 'none'})}.{part(claims)}.signature"


# ---------------------------
#   FakeToshiba
# ---------------------------
class FakeToshiba:
    """Answer as Toshiba does, unless a test sets a status for an endpoint."""

    def __init__(self) -> None:
        """Start with nothing received."""
        self.requests: Counter[str] = Counter()
        self.statuses: dict[str, int] = {}
        self.headers: dict[str, str] = {}
        self.bodies: dict[str, str] = {}
        self.commands: list[dict[str, Any]] = []
        self.command_answer: Any = {"Status": "Success"}
        self.passwords: list[str] = []
        self.good_password = "secret"
        self.consumer_id = "consumer-1"
        self.token = make_jwt()
        self.units: list[dict[str, Any]] = [self.unit()]
        self.other_groups: list[Any] = []
        self.sockets: list[web.WebSocketResponse] = []
        self.refuse_sockets = False
        self.channel_tokens: set[str] = set()
        self.bad_channel_answers: list[Any] = []
        self.raw_answers: dict[str, str] = {}
        self.echo_commands = False
        self.offline: set[str] = set()
        self.online_delay_s: float = 0
        self.asked_online: list[list[str]] = []
        self.asked_units: list[str] = []
        self.failing_units: set[str] = set()
        self.refused_units: set[str] = set()
        self.identities: dict[str, dict[str, Any]] = {}
        self.base_url = ""

    @staticmethod
    def unit(model: str = "2", merit: str = "2c00") -> dict[str, Any]:
        """Return a unit as the mapping endpoint lists it."""
        return {
            "Id": "ac-id",
            "DeviceUniqueId": UNIT_ID,
            "Name": "Living room",
            "ACStateData": UNIT_STATE,
            "FirmwareVersion": "5.0.00",
            "MeritFeature": merit,
            "ACModelId": model,
        }

    @property
    def total(self) -> int:
        """Return the number of requests of all kinds, sockets excluded."""
        return sum(self.requests.values())

    def _refusal(self, name: str) -> web.Response | None:
        """Count a request, and return the configured refusal."""
        self.requests[name] += 1
        if status := self.statuses.get(name):
            return web.Response(
                status=status, headers=self.headers, text=self.bodies.get(name)
            )
        if name in self.raw_answers:
            return web.Response(
                text=self.raw_answers[name], content_type="application/json"
            )
        return None

    @staticmethod
    def _answer(result: Any) -> web.Response:
        """Return Toshiba's envelope."""
        return web.json_response(
            {"IsSuccess": True, "StatusCode": "Success", "ResObj": result}
        )

    async def login(self, request: web.Request) -> web.Response:
        """Handle a login."""
        if refusal := self._refusal("login"):
            return refusal
        body = await request.json()
        self.passwords.append(body["Password"])
        if body["Password"] != self.good_password:
            return web.json_response(
                {
                    "IsSuccess": False,
                    "StatusCode": "Failed",
                    "Message": "Wrong password",
                }
            )
        return self._answer(
            {
                "access_token": self.token,
                "token_type": "Bearer",
                "consumerId": self.consumer_id,
            }
        )

    async def mapping(self, _request: web.Request) -> web.Response:
        """Handle the list of units."""
        return self._refusal("mapping") or self._answer(
            [{"ACList": self.units}, *self.other_groups]
        )

    async def online(self, request: web.Request) -> web.Response:
        """Tell which of the given units are connected."""
        await asyncio.sleep(self.online_delay_s)
        self.asked_online.append(await request.json())
        return self._refusal("online") or self._answer(
            [
                {
                    "DeviceId": unit_id,
                    "ConnectionState": (
                        "Disconnected" if unit_id in self.offline else "Connected"
                    ),
                }
                for unit_id in await request.json()
            ]
        )

    async def unit_state(self, request: web.Request) -> web.Response:
        """Tell the models of one unit, next to where it is, as Toshiba does."""
        self.asked_units.append(request.query["ACId"])
        if request.query["ACId"] in self.failing_units:
            return web.Response(status=500)
        if request.query["ACId"] in self.refused_units:
            return web.Response(status=404)
        return self._refusal("unit") or self._answer(
            {
                "ACId": request.query["ACId"],
                "Lat": 45.4642,
                "Long": 9.19,
                **self.identities.get(
                    request.query["ACId"], {"Cdu": None, "Fcu": None}
                ),
            }
        )

    async def channel(self, _request: web.Request) -> web.Response:
        """Hand out a socket address with Toshiba's date format."""
        if refusal := self._refusal("channel"):
            return refusal
        if self.bad_channel_answers:
            return self._answer(self.bad_channel_answers.pop(0))
        expires = datetime.now(UTC) + timedelta(minutes=15)
        token = f"secret-url-{self.requests['channel']}"
        self.channel_tokens.add(token)
        return self._answer(
            {
                "Url": f"{self.base_url.replace('http', 'ws')}/socket?token={token}",
                "ExpiresAt": expires.isoformat().replace("+00:00", "1+00:00"),
                "Groups": [UNIT_ID],
            }
        )

    async def command(self, request: web.Request) -> web.Response:
        """Handle a command."""
        if refusal := self._refusal("command"):
            return refusal
        command = await request.json()
        self.commands.append(command)
        if self.echo_commands:
            await self.publish(
                "CMD_FCU_FROM_AC", command["payload"], command["messageId"]
            )
        return self._answer(self.command_answer)

    async def energy(self, _request: web.Request) -> web.Response:
        """Handle the energy of a year."""
        return self._refusal("energy") or self._answer(
            [
                {
                    "ACDeviceUniqueId": UNIT_ID,
                    "EnergyConsumption": [{"Energy": "1500"}, {"Energy": "500"}],
                }
            ]
        )

    async def socket(self, request: web.Request) -> web.StreamResponse:
        """Hold a realtime socket."""
        # An address works once, as on the real service
        token = request.query.get("token")
        if self.refuse_sockets or token not in self.channel_tokens:
            return web.Response(status=401)
        self.channel_tokens.remove(token)
        socket = web.WebSocketResponse(protocols=("json.webpubsub.azure.v1",))
        await socket.prepare(request)
        self.sockets.append(socket)
        await socket.send_json(
            {"type": "system", "event": "connected", "connectionId": "c"}
        )
        async for message in socket:
            if message.type is WSMsgType.ERROR:
                break
        return socket

    async def publish(
        self, cmd: str, payload: dict[str, Any], message_id: str = "0000000117"
    ) -> None:
        """Send a message of the unit, shaped as captured from the real channel."""
        await self.sockets[-1].send_json(
            {
                "type": "message",
                "from": "group",
                "fromUserId": None,
                "group": UNIT_ID,
                "dataType": "json",
                "data": {
                    "sourceId": UNIT_ID,
                    "messageId": message_id,
                    "cmd": cmd,
                    "timeStamp": "006aef17ba",
                    "payload": payload,
                },
            }
        )


# ---------------------------
#   add_real_entry
# ---------------------------
async def add_real_entry(
    hass: HomeAssistant, *, wait_for_extras: bool = True
) -> ConfigEntry:
    """Add an account through the real form, with the real client.

    The extras come in the background, so a test that counts requests waits for them.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "user@example.com", "password": "secret"}
    )
    await hass.async_block_till_done()
    assert result["type"] == "create_entry", result
    entry: ConfigEntry = result["result"]
    if wait_for_extras and entry.state is ConfigEntryState.LOADED:
        await extras_done(entry)
    return entry


# ---------------------------
#   extras_done
# ---------------------------
async def extras_done(entry: ConfigEntry) -> None:
    """Wait for the extras, unless the channel is closed or a block holds them up."""
    manager = entry.runtime_data
    extras = [
        task for task in manager._tasks if task.get_name() == "toshiba_ac_link extras"
    ]
    await wait_until(
        lambda: (
            all(task.done() for task in extras)
            or not manager.connected
            or bool(manager._guard._data.get("block_count"))
        )
    )


# ---------------------------
#   wait_until
# ---------------------------
async def wait_until(condition: Callable[[], bool], timeout: float = 3) -> None:
    """Wait for something that happens on a real socket."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


# ---------------------------
#   run_fake_toshiba
# ---------------------------
@asynccontextmanager
async def run_fake_toshiba() -> AsyncIterator[FakeToshiba]:
    """Serve a FakeToshiba on a local port, with the client pointed at it."""
    fake = FakeToshiba()
    app = web.Application()
    app.router.add_post("/api/Consumer/Login", fake.login)
    app.router.add_get("/api/AC/GetConsumerACMapping", fake.mapping)
    app.router.add_post("/api/AC/GetAllDeviceState", fake.online)
    app.router.add_get("/api/AC/GetCurrentACState", fake.unit_state)
    app.router.add_post("/api/RealTime/GetWebPubSubToken", fake.channel)
    app.router.add_post("/api/IoTHub/SendCommand", fake.command)
    app.router.add_post("/api/AC/GetGroupACEnergyConsumption", fake.energy)
    app.router.add_get("/socket", fake.socket)
    server = TestServer(app)
    await server.start_server()
    fake.base_url = str(server.make_url("")).rstrip("/")
    try:
        with (
            patch(
                "custom_components.toshiba_ac_link.toshiba.api.BASE_URL",
                fake.base_url,
            ),
            patch(
                "custom_components.toshiba_ac_link.toshiba.api.REQUEST_SPACING_S",
                0,
            ),
        ):
            yield fake
    finally:
        for socket in fake.sockets:
            await socket.close()
        await server.close()
