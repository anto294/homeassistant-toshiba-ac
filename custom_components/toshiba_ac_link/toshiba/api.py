"""HTTPS requests to the Toshiba cloud. Each call makes one request, and never retries."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import math
import re
import time
from typing import Any

import aiohttp

from .errors import (
    ToshibaAuthError,
    ToshibaBlockedError,
    ToshibaCommandError,
    ToshibaConnectionError,
)
from .guard import ALL_ACCOUNTS, ToshibaGuard
from .unit_details import UnitDetails, UnitIdentity

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://mobileapi.toshibahomeaccontrols.com"
LOGIN_PATH = "/api/Consumer/Login"
MAPPING_PATH = "/api/AC/GetConsumerACMapping"
CHANNEL_PATH = "/api/RealTime/GetWebPubSubToken"
COMMAND_PATH = "/api/IoTHub/SendCommand"
ENERGY_PATH = "/api/AC/GetGroupACEnergyConsumption"
ONLINE_PATH = "/api/AC/GetAllDeviceState"
UNIT_PATH = "/api/AC/GetCurrentACState"
EXTRA_PATHS = (ONLINE_PATH, UNIT_PATH)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10)
# Shorter for an extra, since a command may be waiting behind it
EXTRA_TIMEOUT = aiohttp.ClientTimeout(total=10, connect=5)
REQUEST_SPACING_S = 0.25

# The app's WAF rules reject a browser-like User-Agent on some endpoints
BASE_HEADERS = {"Content-Type": "application/json", "User-Agent": ""}

# The WAF answers with 403, and the rate limiter with 429
BLOCK_STATUSES = frozenset({403, 429})

# The rate limiter also words its refusal, in a body of its own shape, as in
# {"isSuccess": false, "message": "Too many requests. Try again in 60 seconds."}.
# It was seen with an older client, whose log did not keep the status.
RATE_LIMIT_MARKER = "too many requests"
_RETRY_IN = re.compile(r"try again in (\d+) second", re.IGNORECASE)


# ---------------------------
#   LoginResult
# ---------------------------
@dataclass(frozen=True)
class LoginResult:
    """What a login gives."""

    access_token: str
    token_type: str
    consumer_id: str


# ---------------------------
#   UnitInfo
# ---------------------------
@dataclass(frozen=True)
class UnitInfo:
    """One air conditioner of the account."""

    ac_id: str
    ac_unique_id: str
    name: str
    state: str
    firmware_version: str
    merit_feature: str
    ac_model_id: str
    details: UnitDetails


# ---------------------------
#   token_expiry
# ---------------------------
def token_expiry(token: str) -> float | None:
    """Return when an access token expires, or None if it does not say.

    The token is a JWT. Reading its payload needs no key, and nothing here
    relies on the signature: Toshiba checks that.
    """
    try:
        payload = token.split(".")[1]
        claims = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
        return float(claims["exp"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None


# ---------------------------
#   parse_units
# ---------------------------
def parse_units(groups: list[dict[str, Any]]) -> tuple[list[UnitInfo], int]:
    """Return the units in an answer of the mapping endpoint, and how many were skipped.

    One unit with unexpected data must not cost the others.
    """
    units: list[UnitInfo] = []
    skipped = 0
    for group in groups:
        try:
            group_units = list(group["ACList"])
        except (KeyError, TypeError):
            skipped += 1
            continue
        for unit in group_units:
            try:
                if not isinstance(unit["DeviceUniqueId"], str):
                    raise TypeError
                units.append(
                    UnitInfo(
                        unit["Id"],
                        unit["DeviceUniqueId"],
                        unit["Name"],
                        unit["ACStateData"],
                        unit["FirmwareVersion"],
                        unit["MeritFeature"],
                        unit["ACModelId"],
                        UnitDetails.from_unit(unit),
                    )
                )
            except (KeyError, TypeError):
                skipped += 1
    return units, skipped


# ---------------------------
#   _async_send
# ---------------------------
async def _async_send(
    session: aiohttp.ClientSession,
    method: str,
    path: str,
    headers: dict[str, str],
    limits: aiohttp.ClientTimeout = REQUEST_TIMEOUT,
    **kwargs: Any,
) -> tuple[int, str, str | None]:
    """Make the request, and return status, body and Retry-After."""
    try:
        async with session.request(
            method,
            BASE_URL + path,
            headers=headers,
            timeout=limits,
            **kwargs,
        ) as response:
            return (
                response.status,
                # Text that cannot be decoded is an answer that cannot be used
                await response.text(errors="replace"),
                response.headers.get("Retry-After"),
            )
    except (aiohttp.ClientError, TimeoutError) as ex:
        # The exception can hold the URL, and no secret, but it can be long
        raise ToshibaConnectionError(f"{path}: {type(ex).__name__}") from ex


# ---------------------------
#   _parse_retry_after
# ---------------------------
def _parse_retry_after(value: str | None) -> float | None:
    """Return seconds from a Retry-After header. Its date form is not worth handling."""
    try:
        wait = float(value) if value else None
    except ValueError:
        return None
    # "nan" is a float too, and would hide any other wait it is compared with
    return None if wait is None or math.isnan(wait) else wait


# ---------------------------
#   _rate_limit_wait
# ---------------------------
def _rate_limit_wait(
    status: int, text: str, retry_after: str | None
) -> tuple[bool, float | None]:
    """Return whether an answer is a block, and how long it asks to wait.

    A refusal that names the rate limit is a block whatever its status, even a 401
    or an answer to a login: a block ends by itself, while a rejected token or a
    failed login costs the account. An accepted answer is never read for the
    words, since a unit could have them in its name.

    The wait is the longer of the Retry-After header and the one in the words,
    for every block: a header of 0 must not shorten what the words ask.
    """
    if status == 200:
        try:
            body = json.loads(text)
        except ValueError:
            return False, None
        if not isinstance(body, dict) or body.get("IsSuccess") or body.get("isSuccess"):
            return False, None
        text = str(body.get("Message") or body.get("message") or "")
    if status not in BLOCK_STATUSES and RATE_LIMIT_MARKER not in text.lower():
        return False, None
    waits = [_parse_retry_after(retry_after)]
    if match := _RETRY_IN.search(text):
        waits.append(float(match.group(1)))
    return True, max((wait for wait in waits if wait is not None), default=None)


# ---------------------------
#   _is_refused
# ---------------------------
def _is_refused(status: int, text: str) -> bool:
    """Return whether an answer refuses what was asked, rather than failing at it."""
    if status != 200:
        # Toshiba's own failures, from 500, can pass
        return 400 <= status < 500
    try:
        body = json.loads(text)
    except ValueError:
        return False
    return isinstance(body, dict) and not body.get("IsSuccess")


# ---------------------------
#   _parse_body
# ---------------------------
def _parse_body(path: str, text: str) -> dict[str, Any]:
    """Return the JSON object of an answer."""
    try:
        body = json.loads(text)
    except ValueError as ex:
        raise ToshibaConnectionError(f"{path}: the answer is not JSON") from ex
    if not isinstance(body, dict):
        raise ToshibaConnectionError(f"{path}: unexpected answer")
    return body


# ---------------------------
#   _parse_online
# ---------------------------
def _parse_online(answer: Any) -> dict[str, bool]:
    """Return which units are connected, as far as an answer tells."""
    online = {
        unit["DeviceId"]: unit["ConnectionState"].lower() == "connected"
        for unit in (answer if isinstance(answer, list) else [])
        if isinstance(unit, dict)
        and isinstance(unit.get("DeviceId"), str)
        and isinstance(unit.get("ConnectionState"), str)
    }
    if not online:
        raise ToshibaConnectionError(f"{ONLINE_PATH}: unexpected answer")
    return online


# ---------------------------
#   _parse_identity
# ---------------------------
def _parse_identity(answer: Any) -> UnitIdentity:
    """Return the models and serial numbers, if an answer tells any.

    It also holds where the unit is, which nothing here keeps.
    """
    return UnitIdentity.from_unit(answer if isinstance(answer, dict) else {})


# ---------------------------
#   async_login
# ---------------------------
async def async_login(
    session: aiohttp.ClientSession,
    guard: ToshibaGuard,
    username: str,
    password: str,
    device_id: str,
) -> LoginResult:
    """Log in once. Only the form the user sends calls this, nothing automatic does."""
    guard.check_login(username)
    await guard.async_before_request()
    status, text, retry_after = await _async_send(
        session,
        "POST",
        LOGIN_PATH,
        {**BASE_HEADERS, "Device-ID": device_id},
        json={"Username": username, "Password": password},
    )

    blocked, asked = _rate_limit_wait(status, text, retry_after)
    if blocked:
        wait = await guard.async_record_block(asked)
        raise ToshibaBlockedError(f"Toshiba answered {status} to the login", wait)

    if status == 401:
        await guard.async_record_login(username, success=False)
        raise ToshibaAuthError("Toshiba rejected the login")

    if status != 200:
        # Any other refusal may count toward a lockout too. A 5xx is Toshiba's own
        # failure, and 403 and 429 were handled as blocks above.
        if 400 <= status < 500:
            await guard.async_record_login(username, success=False)
        raise ToshibaConnectionError(f"{LOGIN_PATH}: HTTP {status}")

    body = _parse_body(LOGIN_PATH, text)
    if not body.get("IsSuccess"):
        await guard.async_record_login(username, success=False)
        message = str(body.get("Message") or "")
        # A wrong password with a valid username has another StatusCode
        if body.get("StatusCode") == "InvalidUserNameorPassword" or any(
            marker in message.lower() for marker in ("password", "lock")
        ):
            raise ToshibaAuthError("Toshiba rejected the login")
        raise ToshibaConnectionError(f"{LOGIN_PATH}: {body.get('StatusCode')}")

    try:
        data = body["ResObj"]
        result = LoginResult(
            data["access_token"], data["token_type"], data["consumerId"]
        )
    except (KeyError, TypeError) as ex:
        raise ToshibaConnectionError(f"{LOGIN_PATH}: unexpected answer") from ex

    await guard.async_record_login(username, success=True)
    await guard.async_accept_token(result.access_token)
    await guard.async_record_success()
    return result


# ---------------------------
#   ToshibaApi
# ---------------------------
class ToshibaApi:
    """Requests of an account that is logged in."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        guard: ToshibaGuard,
        device_id: str,
        login: LoginResult,
    ) -> None:
        """Store the session of the account."""
        self._session = session
        self._guard = guard
        self._login = login
        self._headers = {
            **BASE_HEADERS,
            "Device-ID": device_id,
            "Authorization": f"{login.token_type} {login.access_token}",
        }
        self._spacing = asyncio.Lock()

    def check_token(self) -> None:
        """Raise if the token cannot work, without asking Toshiba."""
        if self._guard.is_token_rejected(self._login.access_token):
            raise ToshibaAuthError("Toshiba already rejected this token")
        expiry = token_expiry(self._login.access_token)
        if expiry is not None and expiry <= time.time():
            raise ToshibaAuthError("The token expired")

    @property
    def token_days_left(self) -> int | None:
        """Return the days until the token expires, or None if it does not say."""
        expiry = token_expiry(self._login.access_token)
        return None if expiry is None else round((expiry - time.time()) / 86400)

    async def _async_request(
        self, method: str, path: str, *, extra: bool = False, **kwargs: Any
    ) -> Any:
        """Make one request, and return the result object of its answer.

        _async_extra tells what an extra is.
        """
        account = self._login.consumer_id
        async with self._spacing:
            # Here, since the request before this one may have found the token rejected
            self.check_token()
            await self._guard.async_before_request()
            status, text, retry_after = await _async_send(
                self._session,
                method,
                path,
                self._headers,
                EXTRA_TIMEOUT if extra else REQUEST_TIMEOUT,
                **kwargs,
            )
            # What a refusal means holds before this awaits anything, so that neither
            # the next request nor a cancelled task can miss it
            blocked, asked = _rate_limit_wait(status, text, retry_after)
            wait = self._guard.record_block(asked) if blocked else 0
            if extra and blocked:
                # The other extra, or another account, could lead to the next block
                for extra_path in EXTRA_PATHS:
                    self._guard.refuse(ALL_ACCOUNTS, extra_path)
            elif extra and _is_refused(status, text):
                self._guard.refuse(account, path)
            elif status == 401 and not blocked:
                self._guard.reject_token(self._login.access_token)
            if blocked or _is_refused(status, text):
                await self._guard.async_save_now()
            await asyncio.sleep(REQUEST_SPACING_S)

        if blocked:
            raise ToshibaBlockedError(f"Toshiba answered {status}", wait)
        if status == 401 and not extra:
            raise ToshibaAuthError("Toshiba rejected the token")
        if status != 200:
            raise ToshibaConnectionError(f"{path}: HTTP {status}")

        body = _parse_body(path, text)
        if not body.get("IsSuccess"):
            raise ToshibaConnectionError(f"{path}: {body.get('StatusCode')}")
        await self._guard.async_record_success()
        return body.get("ResObj")

    async def _async_extra[T](
        self, method: str, path: str, parse: Callable[[Any], T], **kwargs: Any
    ) -> T:
        """Ask for something that nothing depends on, and return what its answer tells.

        Toshiba could refuse it to this client alone, which would say nothing about the
        token, so a refusal ends the requests for it and leaves the token. Only ask for
        one right after a request that Toshiba accepted, so that a token which stopped
        working is found there.
        """
        account = self._login.consumer_id
        try:
            told = parse(await self._async_request(method, path, extra=True, **kwargs))
        except ToshibaConnectionError as ex:
            self._guard.record_extra(account, path, str(ex))
            raise
        self._guard.record_extra(account, path, None)
        return told

    async def async_get_groups(self) -> list[dict[str, Any]]:
        """Return the groups of units, with the current state of each unit."""
        groups = await self._async_request(
            "GET", MAPPING_PATH, params={"consumerId": self._login.consumer_id}
        )
        if not isinstance(groups, list):
            raise ToshibaConnectionError(f"{MAPPING_PATH}: unexpected answer")
        return groups

    @property
    def tells_online(self) -> bool:
        """Return whether Toshiba may tell which units are connected."""
        return not self._guard.is_refused(self._login.consumer_id, ONLINE_PATH)

    async def async_get_online(self, unit_ids: list[str]) -> dict[str, bool]:
        """Return which units are connected to Toshiba, as far as it tells."""
        return await self._async_extra(
            "POST", ONLINE_PATH, _parse_online, json=unit_ids
        )

    @property
    def tells_identity(self) -> bool:
        """Return whether Toshiba may tell the model of a unit."""
        return not self._guard.is_refused(self._login.consumer_id, UNIT_PATH)

    async def async_get_identity(self, ac_id: str) -> UnitIdentity:
        """Return the models and serial numbers of a unit."""
        return await self._async_extra(
            "GET",
            UNIT_PATH,
            _parse_identity,
            params={"ACId": ac_id, "consumerId": self._login.consumer_id},
        )

    async def async_get_channel_url(self) -> str:
        """Return a new address for the realtime socket, good for one connection."""
        data = await self._async_request("POST", CHANNEL_PATH, json={})
        url = data.get("Url") if isinstance(data, dict) else None
        if not isinstance(url, str):
            raise ToshibaConnectionError(f"{CHANNEL_PATH}: unexpected answer")
        return url

    async def async_send_command(self, message: dict[str, Any]) -> None:
        """Hand a command to Toshiba. Sending twice would repeat it, so this never retries."""
        data = await self._async_request("POST", COMMAND_PATH, json=message)
        # Toshiba already accepted it, so an answer of another shape names no failure
        answer = data if isinstance(data, dict) else {}
        undelivered = sum(
            len(targets)
            for targets in (
                answer.get("FailedTargetIds"),
                answer.get("UnauthorizedTargetIds"),
            )
            if isinstance(targets, list)
        )
        if undelivered:
            raise ToshibaCommandError(
                f"Toshiba did not deliver the command to {undelivered} unit(s)"
            )

    async def async_get_energy(self, unit_ids: list[str]) -> dict[str, int]:
        """Return the watt-hours each unit used this year."""
        year = datetime.now().year
        answer = await self._async_request(
            "POST",
            ENERGY_PATH,
            json={
                "ACDeviceUniqueIdList": unit_ids,
                "FromUtcTime": str(year),
                "Timezone": "UTC",
                "ToUtcTime": str(year + 1),
                "Type": "EnergyYear",
            },
        )
        energy: dict[str, int] = {}
        for unit in answer or []:
            try:
                if unit["EnergyConsumption"]:
                    energy[unit["ACDeviceUniqueId"]] = sum(
                        int(item["Energy"]) for item in unit["EnergyConsumption"]
                    )
            except (KeyError, TypeError, ValueError):
                _LOGGER.debug("Skipping an unexpected energy answer")
        return energy
