# Architecture

How the Toshiba AC Link integration talks to Toshiba.

## Entity platforms

| Platform | Entities |
|----------|----------|
| `climate` | Thermostat: HVAC mode, temperature, fan mode, swing, power preset |
| `binary_sensor` | Self cleaning, problem with its code, connectivity of the unit, silent night, disabled by default |
| `select` | Outdoor unit silent mode, fireplace mode |
| `sensor` | Indoor temperature, disabled by default on new units, outdoor temperature, energy consumption, filter time, and seven diagnostic values of the heartbeat, disabled by default |
| `switch` | 8 °C mode, air purifier, ECO mode, high power mode, wireless LED |

Entities are created per device and only for features the model actually
supports. A device without energy monitoring gets no energy sensor.

## Transports

| Transport | Purpose | Direction |
|-----------|---------|-----------|
| HTTPS | Login, list of units, socket address, commands, energy, connection and models of the units | Request and response |
| Azure Web PubSub, over one WebSocket | What the units publish | Push |

The list of units gives the full state at the start, and every 30 minutes as a safety
net. Commands and pushes also correct the saved list, so a restart shows them at once. A start
that reused a saved list asks again after 5 minutes, because the socket misses what
changes while it is closed. The socket brings changes in between.

```mermaid
flowchart LR
    UI["Home Assistant UI"] --> E["Entities"]
    E --> D["ToshibaAcDevice"]
    D --> M["ToshibaAcDeviceManager"]
    M --> A["ToshibaApi"]
    A --> G["ToshibaGuard, on disk"]
    A -->|"HTTPS"| API["mobileapi<br/>toshibahomeaccontrols.com"]
    M --> R["ToshibaRealtime"]
    R -->|"WebSocket"| WPS["Azure Web PubSub"]
    API --> AC["AC unit"]
    AC --> WPS
```

## Units that join or leave

Each list of units is compared with what is loaded. A unit that is new and can be read
reloads the entry. A unit that two lists in a row leave out loses its device, entities and
what the user set on them, so an empty list or one with an unreadable unit decides nothing.
The registry also tells about a unit that left while Home Assistant was stopped.

## Realtime messages

Each frame is a Web PubSub message from the group of one unit, with this in `data`:

| Field | Meaning |
|-------|---------|
| `sourceId` | The `DeviceUniqueId` of the unit |
| `cmd` | `CMD_FCU_FROM_AC` for a state, `CMD_HEARTBEAT` for temperatures |
| `messageId` | A counter of the unit, or `MB_...` when it repeats a client's command |
| `payload` | `{"data": "<hex state>"}`, or one hex byte per heartbeat value. According to the app, a state can also hold `silentNightStatus`, or that alone: a byte of flags, with bit 0 for a schedule that is set and bit 1 for one that is on now, and its two hours |

A state is either full, or partial with `ff` in the fields that did not change, so it is
always merged. Measured on two accounts:

- A socket stayed open and kept receiving after its 15-minute token expired. The token
  only opens the connection. Longer than 20 minutes is untested, and the client simply
  reconnects if the server closes.
- A socket address works for one connection. A second one gets HTTP 401, even before the
  address expires, so addresses are never reused.
- Heartbeats are irregular: 6 in 20 minutes across 5 units. They say nothing about
  availability, so a ping checks the socket instead.
- A command from this client was echoed within a second, and reached another client in
  about a second. Changes made in the app arrived 90 to 100 seconds after the time in
  their own messages, four times. The cause of the difference is unknown. A command updates the state as soon as Toshiba accepts
  it, and a slow answer from the unit must never lead to a repeat.
- In the 8 °C mode the wire value is the target plus 16. A model 3 unit held it at 32, or
  16 °C, when sent more, so its limit is 16 although the app's code suggests 30. Model 2
  accepted 10 and 13 °C, and 14 and 16 °C from a client outside Home Assistant, whose limit
  for this model stays at 13. Entering and leaving this mode does not
  change the wire value by itself, so 13 °C would become 29 °C. So `send_state_to_ac` sends
  a target with both: 8 °C, and then the earlier target or 20 °C. The earlier target is
  kept in memory for one visit to the mode, and is dropped once the state shows that the
  mode ended, by a command or from the app. A command that fails keeps it. The Toshiba app
  sends its own targets: on a model 2 unit, once, 5 °C when entering, shown the same in the
  app and here, and 22 °C when leaving, with the unit staying on in heat. Whether a unit
  really heats in this mode was not seen, since the room was warmer than the target.
- A unit can start self cleaning when it is turned off after at least 30 minutes in cool or
  dry, as reported by a user. During the cleaning it reports ON, and the Toshiba app shows
  on. The cleaning ends by itself, and in the app a second off ends it sooner.
- Commands sent about 300 ms apart got their echoes after the next command had already
  updated the state, so an entity showed the older value for a fraction of a second, and
  settled on the last one. The list of units confirmed the end state.
- Of about 30 accepted commands, two on one unit in a row got no echo, and the unit did not
  apply them, although Toshiba answered `Success`. The same sequence worked when repeated.
  The entity shows a command at once, so without an echo after 2 minutes a warning is
  logged and the list corrects the state. The command is never repeated.
- A unit reports its swing byte by itself when it turns on and off, with messages that do
  not carry the `MB_` id of a client.
- The app and another client can be connected to one account at the same time.
- The timestamps of a unit's own messages are about an hour ahead, and off by tens of
  seconds per unit. Do not use them.

### Heartbeats

A heartbeat has one hex byte per field, signed for the fields whose name holds `Temp`,
with the encoding of the temperatures of the state: 126 is -1 °C, and 127, -128 and -1
mean no data. In the other fields 254 and 255 mean no data. Besides `iTemp` and `oTemp`,
`toshiba/heartbeat.py` keeps these. The meaning of the first five comes from
[vmvelev/Toshiba-AC-control#21](https://github.com/vmvelev/Toshiba-AC-control/pull/21) and
was not measured here:

| Field | Meaning |
|-------|---------|
| `fcuFanRpm` | Indoor fan speed, apparently in tens of rpm |
| `fcuTcTemp` | Indoor coil temperature |
| `cduCompHz` | Compressor frequency, in Hz |
| `cduIac` | Compressor current, of unknown unit |
| `cduTdTemp` | Discharge temperature |
| `cduTsTemp` | Suction temperature |
| `cduTeTemp` | Outdoor coil temperature |

The texts about faults in the app 6.13.0 name the sensors TC, TCj, TD, TS and TE. That
confirms `fcuTcTemp` and `cduTdTemp`, and tells what the last two are. The app ignores `CMD_HEARTBEAT`, so it says nothing about the
scale of the fan speed or the unit of the current.

Measured on 5 model 2 units that were off, and on one of them while it was heating:
every heartbeat held all twelve fields, with no data in each of the ten besides `iTemp`
and `oTemp`, and each unit sent one about every 15 minutes. For the unit that was
heating, this comes from one raw heartbeat, seven minutes after it was turned on, and
from the history of the sensors of the first five fields, which stayed unknown through
two earlier heating runs, of two and three hours. So on these units the sensors have no
value, at least while off or heating. Cooling is still unmeasured, and so is what other
models send.

The others (`fcuTcjTemp`, `cduFanRpm`, `cduPmvPulse`) only
reach the diagnostics. The device keeps the last heartbeat until the channel is lost,
since nothing can ask for a fresh one after a reconnection, and `on_heartbeat_callback`
fires for every heartbeat with a value, while `on_state_changed_callback` only fires when
`iTemp` or `oTemp` change.

## The state and the merit string

Read from the code of the app 6.13.0. What was measured on units agrees with it, except that
a Daiseikai 10 has H.DA without the bit for it, so that is also learned from what a unit
reports. A state
has 28 bytes, 22 in the app 6.12.2, and a unit can send fewer. The client reads the first
19, and sends 22. In a command, `ff` leaves a field alone.

| Byte | Field | Notes |
|------|-------|-------|
| 0 to 7 | Status, mode, target, fan, swing, power selection, merits, air purifier | The merits share byte 6: B in the high half, A in the low one |
| 8, 9 | Indoor and outdoor temperature | |
| 10 | Fault code | `00` and `fe` mean none, and so does `ff` in a whole state, as the list holds |
| 11 to 13, 17, 18 | Timer: kind, hours and minutes, and the UTC time it was set | Not used here |
| 14 | Self cleaning and defrost | Bits: `10` with data about the cleaning, `08` cleaning, `01` strong defrost, `02` defrost on demand |
| 15, 16 | Wireless LED, schedule | The schedule is not used here |
| 19 to 21 | Smart sensing, direction of the air, motion tracking | Settings, not readings. Not used here |
| 22 | High byte of the fault code on commercial units | `00` in every code that the app knows |
| 23 to 27 | Dust level, PM2.5, PM10 and CO2, commercial units only | Not used here |

The swing byte holds one of the presets, a fixed horizontal position (`61` to `65`), or
both vanes: `80`, plus 8 times the horizontal position, plus the vertical one, where 0 is
none, 1 to 5 are fixed and 6 swings.

The merit string has four hex digits, 16 bits, the highest first:

| Bits | Home units, models 1 to 3 | Commercial units, models 5 to 7 |
|------|---------------------------|---------------------------------|
| 15 to 10 | Floor, horizontal vane, silent mode, air purifier, fireplace, 8 °C | Not used |
| 9, 8 | Modes: `01` only heat, `10` all but heat, others all | Bit 8: frost protection |
| 7 to 5 | Heat quantity, strong defrost, vanes that move apart | Air purifier, not used, energy |
| 4 to 2 | Heat map, smart sensing, H.DA | Not used |
| 1, 0 | Fixed vertical positions, energy | Power selection, five fan speeds |

Model 1 has only the basic functions, and models 1 and 2 no energy, no fixed positions and no
vanes that move apart, whatever their bits say. Those vanes also need `FixGrillSupport` in
the list of units, unless the unit reported them.

Commercial units are light commercial, VRF and IMS units. Their modes are in `OpeMode`
(bit 0 fan, 1 cool, 2 dry, 3 heat, 5 auto), their limits in fields such as `Cool_temp_min`,
and `FlapSetting` is `00` without vanes. Their frost protection has one target,
`Frost_protect_temp`, sent as it is, while the home units add 16 to theirs. Without that
field it is not offered. Leaving it without a known earlier target sends 18 °C, not 20.

A list can lack one of these fields for once, so what an earlier one told still counts, until
the next start. The modes and the vanes that a later list tells wait for that start too, since
the entities are made for them.

Measured on 5 home units of model 2, the list also has `AdapterType`, `Cdu`, `CreatedDate`,
`Description`, `Fcu`, `FirmwareCode`, `FunctionSettingsSupport`, `ModeValues` and
`VersionInfo`. There `Fcu` and `Cdu` name no model and no serial number,
`FunctionSettingsSupport` sets neither `FixGrillSupport` nor `FilterCleaningSupport`, and
`FilterCleaning` and `SilentNight` are missing or empty. The diagnostics file shows the names
of the fields that hold something, for the units of others.

## Component files

| File | Role |
|------|------|
| `__init__.py` | Config entry setup, error classification, the reconnect action |
| `config_flow.py` | The forms, the only place that logs in |
| `const.py` | Domain |
| `climate.py` | Climate entity |
| `binary_sensor.py` | Binary sensor entities |
| `sensor.py` | Sensor entities |
| `select.py` | Select entities |
| `switch.py` | Switch entities |
| `entity.py` | Shared base entity |
| `device_info.py` | The device of a unit in Home Assistant |
| `entity_description.py` | Shared helpers of the enum descriptions |
| `feature_list.py` | Enum name helpers |
| `diagnostics.py` | Troubleshooting download |
| `toshiba/guard.py` | Limits and reusable answers, on disk |
| `toshiba/api.py` | One HTTPS request per call |
| `toshiba/realtime.py` | The socket, with its reconnection |
| `toshiba/manager.py` | The account: units, channel, periodic requests |
| `toshiba/device.py` | One unit, the interface that entities use |
| `toshiba/heartbeat.py` | The diagnostic values of a heartbeat |
| `toshiba/unit_details.py` | The optional fields of a unit in the list of units |
| `toshiba/fcu_state.py`, `features.py`, `properties.py` | Decoding of the state and the features, from `toshiba-ac-community` under Apache-2.0 (see `toshiba/NOTICE`) |

See [`authentication.md`](authentication.md) for the requests and for what protects the
account.

## Entity availability

An entity is available while the socket is open. Commands use HTTPS and do not depend on
it, but without the socket the state could be out of date. It also depends on the unit:

* **Model capabilities.** Whether fireplace mode, 8 °C heating and similar functions
  exist at all depends on the unit, so entities for what it lacks are not created.
* **Mode.** Some switches and selects are unavailable when they do not apply, such as
  while the unit is off.

Whether the unit itself is connected to Toshiba changes nothing here, and only shows in the
connectivity sensor. Only Toshiba can tell that a unit is gone. Its answer counts for 100
minutes, enough for three lists of units, and after that the sensor is unknown. Meanwhile a
message from a unit shows it as connected again, except in the first 2 minutes, since a
message can be older than the answer.

## Error handling

An error that reaches a user is a `HomeAssistantError` or one of its subclasses, with a
translation key from the `exceptions` section of `strings.json`. `translation_of` in
`toshiba/errors.py` picks the key for an error of the client, whose own text stays in
English for the log and never becomes a placeholder.

| Condition | Result |
|-----------|--------|
| Network error, timeout, server error | Setup retry with a growing wait |
| Blocked by Toshiba, or over the request budget | Setup retry after the remaining wait |
| Token rejected or expired | Reauthentication, see [`authentication.md`](authentication.md#setup-failures) |
| Socket lost | Entities unavailable, reconnection by itself with growing waits |

## Reporting problems

Include the diagnostics download from the integration page. It contains the
device state and the request counters, with the account and credentials redacted.
