# Authentication and requests

How this integration authenticates against Toshiba's servers, and every request it
makes. The first goal of this design is that no restart, however often it happens, can
harm the account.

Toshiba's real limits are unknown. Its web application firewall (WAF) limits requests,
and failed logins count toward an account lockout. So nothing here can promise that an
account never gets blocked. It keeps the requests few, and stops at the first sign of
trouble.

## Credentials

| Credential | Obtained from | Sent to | Stored |
|------------|---------------|---------|--------|
| Username and password | The form | `POST /api/Consumer/Login` | Username only, in the entry |
| Access token, a JWT that lasts about two years | The login | Every HTTPS request | In the entry |
| Socket address, with its own token, good for one connection | `POST /api/RealTime/GetWebPubSubToken` | Azure Web PubSub | Nowhere |

**The password is not stored.** It has no use after the login, and what is not stored
cannot be retried. When a token stops working, Home Assistant asks for the password.

**The token is not renewed.** The app 6.13.0 reads a refresh token from the login, and
uses it after a 401. The path of that request is not public, and this client does not
guess at requests, so it keeps no refresh token. The diagnostics show how many days the
access token has left, which would tell if Toshiba made it shorter.

Three forms log in, once for each time the user sends them: setup, reauthentication, and
reconfiguration. The last two keep the stored `device_id`. Reconfiguration can change the
username, so it compares the `consumerId` of the answer with the entry, and drops the
answer and its token if they differ.

```mermaid
sequenceDiagram
    autonumber
    participant F as Form
    participant HA as Home Assistant
    participant REST as Toshiba REST API
    participant WPS as Azure Web PubSub
    participant AC as AC unit

    F->>REST: POST /api/Consumer/Login, only when the user sends the form
    REST-->>HA: access_token, token_type, consumerId

    Note over HA: Each start: the token is checked without a request

    opt no list of units from the last 15 minutes
        HA->>REST: GET /api/AC/GetConsumerACMapping
        REST-->>HA: units, with the state of each
    end
    HA->>REST: POST /api/RealTime/GetWebPubSubToken
    REST-->>HA: Url, ExpiresAt, Groups
    HA->>WPS: WebSocket, subprotocol json.webpubsub.azure.v1
    opt the list is new
        HA->>REST: POST /api/AC/GetAllDeviceState
        REST-->>HA: which units are connected
    end
    AC-->>WPS: state and heartbeats
    WPS-->>HA: CMD_FCU_FROM_AC, CMD_HEARTBEAT

    loop on every user command
        HA->>REST: POST /api/IoTHub/SendCommand
        REST->>AC: CMD_FCU_TO_AC
    end
```

## Requests

| Endpoint | Method | When |
|----------|--------|------|
| `/api/Consumer/Login` | POST | When the user sends a form, and never otherwise |
| `/api/AC/GetConsumerACMapping` | GET | At a start without a recent list, 5 minutes after a start that reused one, about every 30 minutes, 5 minutes after a reconnection, and 2 minutes after a command with no echo |
| `/api/RealTime/GetWebPubSubToken` | POST | Each time the socket opens, since an address works for one connection |
| `/api/IoTHub/SendCommand` | POST | Once per command |
| `/api/AC/GetGroupACEnergyConsumption` | POST | At most hourly, only if a unit reports energy |
| `/api/AC/GetCurrentACState` | GET | An extra, once a month for each unit, for its model and serial number, unless the list tells them, or a day later if there was no answer. At most 5 after each list of units |
| `/api/AC/GetAllDeviceState` | POST | An extra, after each new list of units, to tell which units are connected to Toshiba. One request covers all |

All requests carry a `Device-ID` header, from the device id in the entry, and an empty
`User-Agent`. The client never repeats a request: a failure waits for the next turn.
The Home Assistant core does retry a setup that failed, with growing waits of up to 10
minutes, or the longer `retry_after` that a block sets. Every such attempt still passes
the limits below.

The login, the list of units and the socket were confirmed on two real accounts, and
commands on real units of models 2 and 3. The command endpoint was found through
[`christoh/FroniusMonitor`](https://github.com/christoh/FroniusMonitor). Its answer has
`Status`, `FailedTargetIds` and `UnauthorizedTargetIds`, and the unit's echo carries the
`messageId` of the command.

An extra is a request that nothing depends on. It waits until the realtime channel is
open, so that a refusal cannot keep it closed, and a start does not wait for it. The
endpoint that tells which units are connected was found through
[`marcel2215/homebridge-toshiba-plugin`](https://github.com/marcel2215/homebridge-toshiba-plugin),
and the app 6.13.0 makes the same request. The one for the model of a unit comes from
[`KaSroka/Toshiba-AC-control`](https://github.com/KaSroka/Toshiba-AC-control).

Toshiba accepted both from this client on a real account with 5 units of model 2. The first
told all of them as connected, which they were. The second answered for each, without a
model or a serial number. Toshiba could still refuse them to another account, or later, so a
refusal must cost as little as it can. The diagnostics file shows how the last failure of
each was worded, except a block, which has values of its own there.

## What protects the account

`toshiba/guard.py` keeps these on disk, and saves them before the request is sent. A
restart starts with what it knew, so restarting cannot reset them.

| Situation | Reaction |
|-----------|----------|
| More than 120 requests in an hour | No request until the hour ends |
| HTTP 403 or 429 | No request at all for 15 minutes, doubling up to a day, or longer if `Retry-After` or a "Try again in N seconds" in the answer says so, whichever is longer. Setup waits with `retry_after`, and asks for no password |
| A refusal of any status that says "Too many requests", as `{"isSuccess": false, "message": "Too many requests. Try again in 60 seconds."}` | The same as a 429, with the longer of the wait in the message and `Retry-After`. It comes before a 401, so the token stays, and on a form it is not a failed login. An accepted answer is never read for these words |
| HTTP 401 | The token is never sent again, and Home Assistant asks for the password |
| A token that says it expired | The same, without a request |
| An extra refused with any HTTP 4xx, or with an answer that is not a success | It is not asked for again for 7 days, for that account, and no other extra follows until the next list. A 403 or 429 also stops everything, as above, and both extras of all accounts for the 7 days. A 401 does not reject the token, because Toshiba accepted it for the list a moment earlier, and the next list shows if it stopped working |
| An extra that fails in another way, such as a timeout, an HTTP 5xx or an answer about the connections that names no unit | No other extra follows until the next list. After 3 failures in a row it is not asked for again for a day, for that account, and then one more failure is enough for the next day |
| 3 failed logins in an hour on one account | The form says to try later, and sends nothing |
| A restart | Reuses a list of units up to 15 minutes old and an energy reading up to an hour old, so it costs one request for the socket address, or three after 15 minutes. If it keeps running for 5 minutes, two more requests correct the reused list. The models of the units add one request for each unit, once a month, on top of a new list |
| A unit joins the account | The next list shows it, and a reload adds it, for one request. A unit that cannot be read causes no reload |
| A unit leaves the account | Two lists in a row must leave it out, not empty and with every unit readable. Then its device goes, and a reload costs one request |

`tests/test_account_safety.py` proves these against a local server that counts requests.
Keep it passing, and extend it with any new request.

## Setup failures

| Failure | Reported as |
|---------|-------------|
| Login rejected, on the form | "Invalid username or password" |
| Limit reached or blocked, on the form | "Too many attempts" |
| Anything else, on the form | "Failed to connect" |
| Another account, on the reconfiguration form | "This is a different Toshiba account", and the entry stays as it was |
| Token rejected or expired | Reauthentication |
| Blocked, or over budget | Retry after the remaining wait |
| Network, timeout, other HTTP errors | Retry with the normal growing wait |
