# Toshiba AC Link for Home Assistant

[![GitHub release](https://img.shields.io/github/v/release/anto294/homeassistant-toshiba-ac?include_prereleases&style=plastic)](https://github.com/anto294/homeassistant-toshiba-ac/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/anto294/homeassistant-toshiba-ac/ci.yml?style=plastic)](https://github.com/anto294/homeassistant-toshiba-ac/actions)
![Downloads](https://img.shields.io/github/downloads/anto294/homeassistant-toshiba-ac/total?style=plastic)

**Website:** [drsprojects.app/toshiba-ac-link](https://drsprojects.app/toshiba-ac-link/) · **Docs:** [docs.drsprojects.app/toshiba-ac-link](https://docs.drsprojects.app/toshiba-ac-link/)

This integration lets you monitor and control Toshiba air conditioners with a Wi-Fi module or adapter from Home Assistant: mode, temperature, fan, vanes, power presets, comfort functions, temperatures and energy use. It uses the same cloud service and the same realtime channel as the current Toshiba app, with its own client and no other dependencies, and it is built to spare your Toshiba account, even if Home Assistant restarts again and again.

> [!NOTE]
> Toshiba AC Link started as a fork of [h4de5/home-assistant-toshiba_ac](https://github.com/h4de5/home-assistant-toshiba_ac), and includes work from [vmvelev/home-assistant-toshiba_ac](https://github.com/vmvelev/home-assistant-toshiba_ac). It is a separate integration with its own `toshiba_ac_link` domain, so please report problems [here](https://github.com/anto294/homeassistant-toshiba-ac/issues), not to those projects. See [Differences from those projects](#differences-from-those-projects).

## Contents

- [What you can do with it](#what-you-can-do-with-it)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Entities](#entities)
- [How it works](#how-it-works)
- [Protecting your account](#protecting-your-account)
- [Your data](#your-data)
- [Actions](#actions)
- [Automation examples](#automation-examples)
- [Supported devices](#supported-devices)
- [Tested units](#tested-units)
- [Known limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)
- [Removal](#removal)
- [Translations](#translations)
- [Migrating from another Toshiba integration](#migrating-from-another-toshiba-integration)
- [Differences from those projects](#differences-from-those-projects)
- [Documentation for developers](#documentation-for-developers)
- [Quality scale](#quality-scale)
- [Credits and license](#credits-and-license)

## What you can do with it

- **Automate comfort:** heat the living room before you get home, or turn everything off when the last person leaves.
- **Protect an empty home:** turn on the 8 °C mode from an automation when you leave for the winter. See [Tested units](#tested-units) for what was confirmed about this mode.
- **Keep nights quiet:** set the outdoor unit to silent mode at bedtime.
- **Follow energy use:** add each unit to the Energy dashboard, if the unit reports its consumption.

## Requirements

| Component | Minimum version |
|---|---|
| Home Assistant | 2026.11.0 |

You also need:

- A Toshiba unit that works with the Toshiba app, through a built-in Wi-Fi module or an adapter.
- The account you use in the app. Add new units in the app: this integration cannot do it.
- Internet access. The units only talk to the Toshiba cloud, so this integration cannot work on the local network alone.

## Installation

### Marketplace (recommended)

Since Home Assistant 2026.11, HACS is built into Home Assistant as the Marketplace. Toshiba AC Link is not listed in its catalog yet, so open it directly:

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=anto294&repository=homeassistant-toshiba-ac&category=integration)

Select **Install**, confirm, and restart Home Assistant if a repair asks you to.

### Manual

Download `toshiba_ac_link.zip` from the newest entry on the [releases page](https://github.com/anto294/homeassistant-toshiba-ac/releases), extract it into `config/custom_components/toshiba_ac_link/` and restart Home Assistant.

### Updating

The Marketplace offers a new version as an update under **Settings → Updates**. After you install it, restart Home Assistant. After a manual installation, replace the contents of the folder and restart.

## Configuration

Go to **Settings → Devices & services → Add integration** and search for **Toshiba AC Link**.

| Field | Description |
|---|---|
| Username | The account you use in the Toshiba app |
| Password | The password of that account |

Each account can be added once. There are no other options.

Your password is used for one login and is not stored. Toshiba's token lasts about two years. When it stops working, Home Assistant asks for the password under **Settings → Devices & services**.

To correct the username or password of an account, for example after you change them in the Toshiba app, select **Reconfigure** in the menu of the entry. That form logs in once for each time you send it, and it refuses a different account: to use another one, add it as a new entry.

The Toshiba app can stay in use at the same time. Enter the password with care, because the form allows 3 failed attempts per hour.

## Entities

Each unit becomes a device, with its model and serial number if Toshiba knows them. An entity only exists if the unit has the function.

| Entity | Type | Notes |
|---|---|---|
| *(device name)* | Climate | Mode, target temperature, fan, vertical swing, power preset. Horizontal swing on units with independent vanes |
| Indoor temperature | Sensor | Disabled at first on new units, because the climate entity shows the same value. To use it, select **Enable** in the settings of the entity |
| Outdoor temperature | Sensor | Unavailable while the outdoor unit reports nothing |
| Energy consumption | Sensor | In Wh since the start of the year. Works with the Energy dashboard |
| Indoor fan speed, indoor coil, outdoor coil, discharge and suction temperature, compressor frequency, compressor current | Sensor | Diagnostic, disabled at first. Not every unit sends them. See [Heartbeat values](#heartbeat-values) |
| Self cleaning | Binary sensor | On while the unit is cleaning itself, which can start when you turn it off after at least 30 minutes in cool or dry, and ends by itself. The climate entity shows off during this time, while the Toshiba app shows on. In the app, a second off stops the cleaning early. `climate.turn_off` sends the same command, but this has not been tried on a real unit |
| Connectivity | Binary sensor | Diagnostic. Whether the unit is connected to Toshiba through its Wi-Fi. Checked with each list of units, about every 30 minutes, and turned on sooner by what the unit sends. Unknown if Toshiba does not tell. A unit that is not connected keeps its last known values in the other entities, and commands do not reach it |
| Filter time left | Sensor | Diagnostic. The hours until the filter needs cleaning, 0 when it is due, and unknown while nothing counts them, which you start in the Toshiba app. Only on units that Toshiba lists as able to count them |
| Silent night mode | Binary sensor | Diagnostic, disabled at first. On while the schedule that keeps the outdoor unit quiet is running, which can limit other functions. Only on units whose list entry tells it |
| Problem | Binary sensor | Diagnostic. On when the unit reports a fault, with its code in the `error_code` attribute. Unknown while the unit does not tell. See [Problem codes](#problem-codes) |
| Outdoor unit silent mode | Select | Off, Silent 1, Silent 2 |
| Fireplace mode | Select | Off, Fireplace 1, Fireplace 2 |
| 8 °C mode | Switch | Frost protection, with a target of 5 to 13 °C, or to 16 °C on model 3 units. Turning it on sets the target to 8 °C. Turning it off goes back to the target from before Home Assistant turned it on, or to 20 °C if that is not known, such as after a restart or when it was turned on in the app. Commercial units have one target of their own for it, and go back to 18 °C instead of 20 °C |
| Air purifier | Switch | |
| ECO mode | Switch | |
| High power mode | Switch | |
| Wireless LED | Switch | Configuration entity, also works while the unit is off |

Outside the 8 °C mode, the target temperature goes from 17 to 30 °C, in whole degrees. Commercial units, models 5 to 7, have limits of their own for each mode, and one fixed target for frost protection. Their entity shows the widest limits, and a target that the mode does not allow becomes the nearest one that it does. Except for the wireless LED, switches and selects are unavailable when they do not apply, such as while the unit is off or in a mode that does not allow them. So on a unit that is off, most of them are unavailable, which is normal. Which functions a unit has comes from the data that Toshiba reports for it.

### Problem codes

The problem sensor turns on when a unit reports a fault, and its `error_code` attribute holds the code that the Toshiba app and the remote show. These are the codes of home units, as the app describes them:

| Code | Fault |
|---|---|
| 01 | Communication |
| 02 | Outdoor unit |
| 03 | Another fault, including the compressor |
| 04 | Signal between the indoor and the outdoor unit |
| 07 | Compressor case thermostat |
| 0C | Room temperature sensor |
| 0D, 0F | Sensors of the indoor heat exchanger |
| 11 | Indoor fan motor |
| 12 | Indoor circuit board |
| 14, 16 | Inverter |
| 17 | Current sensor |
| 18 | Sensor of the outdoor heat exchanger or of the suction pipe |
| 19 | Sensor of the discharge pipe |
| 1A | Outdoor fan motor |
| 1B | Outdoor temperature sensor |
| 1C | Compressor system, or another fault |
| 1D | Compressor that does not turn |
| 1E | Discharge pipe too hot |
| 1F | Compressor failure |
| 21 | High pressure |

A commercial unit shows a letter and a number, such as E01 or P19, which its service manual explains. For what to do about a code, ask a Toshiba service partner.

### Heartbeat values

Each unit sends a heartbeat now and then, about every 15 minutes on the units of the author. Besides the temperatures, it has fields for what the unit is really doing. On a unit that fills them, they help to spot one that reports heating or cooling but does not run: its fan and compressor stay at 0, and its coil stays at room temperature.

**Not every unit fills them.** The model 2 units in [Tested units](#tested-units) send no value for any of these while they are off, and one that was watched while heating sent none either, so their sensors stay unknown. To see what your unit sends, download the diagnostics while it runs: they hold the raw values of its last heartbeat, where -1 for a temperature and 255 for the others mean no value.

These sensors start disabled. To use one, select **Enable** in the settings of the entity.

| Sensor | Unit | Meaning |
|---|---|---|
| Indoor fan speed | rpm | The speed of the indoor fan. Toshiba sends tens of rpm, so the value is a guess from typical fans |
| Indoor coil temperature | °C | The heat exchanger of the indoor unit. Warm while heating, cold while cooling |
| Compressor frequency | Hz | 0 while the compressor is stopped |
| Compressor current | None | The value as Toshiba sends it. Its unit is unknown |
| Discharge temperature | °C | The refrigerant leaving the compressor |
| Suction temperature | °C | The refrigerant going back to the compressor |
| Outdoor coil temperature | °C | The heat exchanger of the outdoor unit |

Toshiba documents none of these. The meaning of the first five comes from another project, which compared units that were running, stopped and off. The texts of the Toshiba app name the temperature sensors, which confirms two of those and tells what the last two are. A sensor shows unknown until the first heartbeat after a start or after the connection to Toshiba was lost, since an older value could show a compressor that has stopped since, and while the unit sends no value for it. The author has not seen a unit that sends them yet, so if yours does, its diagnostics file is welcome in the [issues](https://github.com/anto294/homeassistant-toshiba-ac/issues).

An entity ID comes from the name of the unit in the app and the name of the entity in the language of your Home Assistant, and can start with the area of the unit. For example, the same switch can be `switch.living_room_eco_mode`, `switch.clima_soggiorno_modalita_eco` or `switch.soggiorno_clima_soggiorno_modalita_eco`. Check yours under **Settings → Devices & services**, also when you copy the examples below.

## How it works

Your units talk only to the Toshiba cloud. Home Assistant talks to it in two ways: HTTPS for requests and commands, and one WebSocket on Azure Web PubSub, on which the units publish their changes. Nothing is installed on the units, and no local connection is used.

| Data | How | When |
|---|---|---|
| State of the unit | Pushed by the Toshiba cloud | When it changes. A change made in the app can take a minute or two |
| State of all units, full refresh | One request | Every 30 minutes, and 5 minutes after a reconnection or a restart that reused a recent list |
| Which units are connected to Toshiba | One request for all of them | Right after each full refresh |
| Model and serial number of a unit | One request for each unit, at most 5 at a time | Once a month, after a full refresh |
| Energy consumption | One request, only if a unit reports it | Every hour |
| A command | One request, never repeated automatically | When you send it. The entity shows the new value as soon as Toshiba accepts it |
| Login | One request | Only when you send the setup, reauthentication or reconfiguration form |

If the WebSocket drops, the entities of that account become unavailable, and the integration reconnects by itself, waiting 5 seconds or more, and up to 15 minutes if it keeps failing.

## Protecting your account

Toshiba limits requests and locks accounts after failed logins, without saying where the limits are. This integration is built around that, although nothing can guarantee that Toshiba never blocks an account:

- It logs in only when you send a form, so a restart can never repeat a login.
- A restart reuses a recent list of units, so it costs one request, for opening the channel, or three after 15 minutes. After an hour, one more reads the energy if a unit reports it, and once a month one for each unit asks for its model. Running on for 5 minutes adds two more, to correct what it reused.
- A request for something extra, which nothing depends on, is not repeated for a week if Toshiba refuses it, or for a day if it keeps failing, and never costs you the login.
- If Toshiba answers 403 or 429, or says "Too many requests" in any refusal, all requests stop for at least 15 minutes, doubling up to a day, even across restarts. It does not ask for your password in that case, and the form does not count it as a wrong password.
- It stays below 120 requests per hour. Past that it sends nothing until the hour ends, and a command fails with an error, so a restart loop cannot go on sending.
- A token that Toshiba rejected is never sent again, and Home Assistant asks for the password.
- The form stops after 3 failed logins in an hour on one account.

These limits are saved on disk before each request, so restarting does not reset them. Automated tests count the requests that restart loops make. Still, avoid other Toshiba integrations on the same account, since their requests add up and this integration cannot limit them.

## Your data

- **Your password** goes to Toshiba once, when you send a form, and is not stored.
- **The token and your username** are stored in Home Assistant's configuration, like those of other integrations. Whoever can read your configuration folder or backups can use the token, so treat them as sensitive. Whether changing your Toshiba password cancels a token has not been tested.
- **Limits, the last list of units, and their models and serial numbers** are in a private file under `.storage/`.
- **Everything goes only to Toshiba and its Azure service.** This project collects nothing.
- **Diagnostics** leave out your account, tokens, and the IDs, names and serial numbers of your units, so you can attach them to an issue.

## Actions

| Action | Description |
|---|---|
| `toshiba_ac_link.reconnect` | Makes a new connection to the Toshiba cloud for all entries. A new unit appears by itself: use this to bring it sooner, if the last list of units is more than 15 minutes old |

All other control goes through the standard actions of the entities, such as `climate.set_temperature`.

## Automation examples

Turn on heating before you get home:

```yaml
automation:
  - alias: "Heat the living room on the way home"
    triggers:
      - trigger: state
        entity_id: person.me
        to: "home"
    actions:
      - action: climate.set_hvac_mode
        target:
          entity_id: climate.living_room
        data:
          hvac_mode: heat
      - action: climate.set_temperature
        target:
          entity_id: climate.living_room
        data:
          temperature: 21
```

Keep the outdoor unit quiet at night:

```yaml
automation:
  - alias: "Quiet outdoor unit at night"
    triggers:
      - trigger: time
        at: "22:30:00"
    actions:
      - action: select.select_option
        target:
          entity_id: select.living_room_outdoor_unit_silent_mode
        data:
          option: cdu_silent_1
```

## Supported devices

If your unit works with the [Toshiba Home AC Control](https://play.google.com/store/apps/details?id=com.toshibatctc.SmartAC) app, it has a good chance of working here. Users of the original project keep a [list of tested hardware](https://github.com/h4de5/home-assistant-toshiba_ac/issues/45).

> [!WARNING]
> **North American units do not work.** Toshiba sells them with a different app and system. [midea-ac-py](https://github.com/mill1000/midea-ac-py) may be able to control them.

## Tested units

Tested by the author on Home Assistant 2026.11 and 2026.12, on two accounts:

| Unit | Toshiba model data | Tried so far |
|---|---|---|
| RAS-B10N4KVSG-E, 5 units, firmware 5.0.00 | Model 2, features `2c00` | Reading, turning on in a mode with one command, turning off, temperature, fan while off, 8 °C mode, entering and leaving it, with targets of 8 to 13 °C, silent mode, choosing off on it while ECO or the 8 °C mode is active, leaving the 8 °C mode after another client turned it on, turning that mode on and off in the Toshiba app, which Home Assistant followed, all modes and fan speeds, vertical swing, power presets, ECO, high power, fireplace mode, wireless LED, the heartbeat sensors (unknown on these units, both off and heating), the connectivity and problem sensors on units that were connected and had no fault, reconnection, restart, the update from 0.3.0. For the functions from all modes on, the commands were accepted and the entities held the new values, and nobody watched the unit itself |
| Unknown model, 2 units, firmware 5.0.00 | Model 3, features `2c03` | Reading, the energy answer, turning on in a mode with one command, turning off, and the 8 °C mode, entering and leaving it, where the unit keeps its target at 16 °C or below, and fixed vertical swing positions 1 to 5, which the list of units confirmed. With the client alone, not yet in Home Assistant |

Results with other units are welcome in the [issues](https://github.com/anto294/homeassistant-toshiba-ac/issues). The diagnostics file shows the model data of each unit.

Automated tests cover the rest against a local stand-in for Toshiba, but these have not been tried on a real unit yet:

- Model 3 units inside Home Assistant, including their energy sensor. They were tried with the client alone.
- The air purifier, H.DA, and horizontal vanes, independent or not, which the tested units do not have.
- Toggling during self cleaning, and a unit joining or leaving the account.
- The heartbeat sensors on a unit that sends their values. The model 2 units above send none, neither off nor while heating, and cooling was not tried.
- Commercial units: light commercial, VRF and IMS, which are Toshiba's models 5 to 7. Their rules come from the code of the Toshiba app.
- The connectivity sensor when a unit loses its connection, and the problem sensor during a real fault.
- The filter time and silent night sensors, and the model and serial number of a unit. Toshiba tells none of these for the model 2 units above, which work without them.
- The self cleaning of a unit whose strong defrost is on.
- Whether a unit really heats in the 8 °C mode when the room falls below the target. This mode was confirmed through commands and the reported state, in rooms warmer than the target, where a unit has no reason to heat.
- How the integration handles a command that a unit never applies, a mode outside a unit's features, a value it does not know, and an answer with an unexpected shape. These could not be caused on purpose.

## Known limitations

- **It needs the cloud.** No internet or a Toshiba outage means no control. There is no local mode.
- **A command can get lost.** In our tests Toshiba accepted about 1 command in 15 that a unit then did not apply. The entity shows the command at once, and corrects itself after 2 minutes, with a warning in the log. It does not send the command again, so check that automations did what you meant if you see that warning.
- **Changes made in the app can arrive late.** They took a minute or two in our measurements. Commands from Home Assistant were confirmed in about a second.
- **Toshiba limits requests.** See [Protecting your account](#protecting-your-account).
- **New units can take a while.** A unit you add to the account appears by itself within about 30 minutes. The `reconnect` action can bring it sooner, if the last list of units is more than 15 minutes old.
- **Whole degrees only.** Toshiba's protocol has no half degrees.
- **Removed units take a while to go.** A unit you remove from the account disappears by itself when two lists of units in a row no longer show it, usually within an hour. To delete it sooner, call the `reconnect` action or restart, up to 15 minutes later, then select **Delete** on the page of that device. A unit that is still on the account cannot be deleted.
- **New units in the app only.** This integration cannot add units or change Wi-Fi settings.

## Troubleshooting

**Home Assistant asks for the password.**
Toshiba rejected the token, or the token expired. Send the current password once. Nothing is retried until you do.

**Setup keeps retrying after a restart.**
The Toshiba cloud may be unavailable, or may have asked to slow down, and then the integration waits by itself for 15 minutes or more. Restarting does not shorten this. Check that the app works in the meantime. **Download diagnostics** shows how long the wait is, under `blocked_for_s`.

**The form says "Too many attempts".**
Wait for an hour. This protects your account, because Toshiba counts failed logins toward a lockout.

**The form says "Invalid username or password".**
Check that you can log in to the app. Some users report problems with long passwords or special characters. The form allows 3 failed attempts per hour.

**Entities are unavailable just after setup.**
An outdoor temperature or a switch can stay unavailable while the unit is off, because it sends nothing. This is normal.

**All entities of the account are unavailable.**
The realtime channel is down, and it reconnects by itself. Check your internet connection and whether the app works. `connected` in **Download diagnostics** shows its state. Commands may still work meanwhile, but the values could be out of date.

**The energy sensor shows unknown.**
It updates once an hour, and only on units that report consumption.

To collect details, add this to `configuration.yaml` and restart:

```yaml
logger:
  default: warning
  logs:
    custom_components.toshiba_ac_link: debug
```

Then [open an issue](https://github.com/anto294/homeassistant-toshiba-ac/issues), with the file from **Download diagnostics** in the menu of the entry. That file does not contain your account, password or tokens, but debug logs can, so check them before you share them.

## Removal

1. In **Settings → Devices & services → Toshiba AC Link**, open the three-dot menu of the entry and select **Delete**. This also removes its devices and entities.
2. In **Settings → Marketplace**, open **Toshiba AC Link**, then three-dot menu → **Uninstall**, and confirm. After a manual installation, delete `config/custom_components/toshiba_ac_link/` instead.
3. Restart Home Assistant if a repair asks you to. After a manual installation, always restart it.

Remove automations, scripts and dashboards that use these entities yourself. Long-term statistics stay until you delete them in **Developer tools → Statistics**.

## Translations

The integration is available in English, German, Dutch and Italian. To add a language, copy `translations/en.json` to a new file named after the language code, and open a pull request. A test checks that each language has every text.

## Migrating from another Toshiba integration

Toshiba AC Link uses its own domain, so it installs next to `toshiba_ac` or `toshiba_ac_community` and does not take over their entries. Do not run them on the same account at once, because they add requests and logins that this integration cannot limit:

1. Note the entity IDs that your automations and dashboards use.
2. Delete the entry of the old integration, and uninstall it.
3. Install Toshiba AC Link and add your account.
4. Check your automations, scripts and dashboards, because what refers to the old integration can stop working:
   - Entity IDs can change. They are built from the name of each unit and the language of Home Assistant, and can start with the area of the unit. For example, `climate.clima_cucina` can become `climate.cucina_clima_cucina`, and `switch.clima_cucina_eco_mode` can become `switch.cucina_clima_cucina_modalita_eco`. To keep a dashboard or a script as it is, give the entity its old ID back in the settings of the entity.
   - Device actions, triggers and conditions refer to the old device, which no longer exists, so choose the new device in them. Home Assistant disables a script that has such an action, and reports it under **Settings → System → Repairs**.
   - The energy sensor is now called `..._energy_consumption`. On the original integration it was `..._power_consumption`.
   - The indoor temperature sensor starts disabled, because the climate entity shows the same value. If your automations or dashboards use it, enable it in the settings of the entity.
   - History stays with the old entities, because they belong to another integration.

## Differences from those projects

| | Toshiba AC Link | [h4de5](https://github.com/h4de5/home-assistant-toshiba_ac) | [vmvelev](https://github.com/vmvelev/home-assistant-toshiba_ac) |
|---|---|---|---|
| Domain | `toshiba_ac_link` | `toshiba_ac` | `toshiba_ac_community` |
| Connection to Toshiba | Own client, on the channel of the current app (Azure Web PubSub) | `toshiba-ac` library, on IoT Hub | `toshiba-ac-community` library, on IoT Hub |
| Limits that survive restarts, no stored password | Yes | No | No |
| Reauthentication | Yes | No | Yes |
| Indoor temperature, self cleaning, wireless LED, horizontal swing | Yes | No | Yes |
| Tests on a real Home Assistant, in CI | Yes | No | No |
| Minimum Home Assistant | 2026.11.0 | 2025.3.0 | 2025.3.0 |

## Documentation for developers

- [Architecture](docs/codebase-architecture.md)
- [Authentication](docs/authentication.md)

## Quality scale

Home Assistant grades the integrations in its core with the [Integration Quality Scale](https://contributors.home-assistant.io/core/quality-scale/). It does not review custom integrations, so Toshiba AC Link has no official tier. This project follows those rules as a goal, and this is its own assessment. [`quality_scale.yaml`](custom_components/toshiba_ac_link/quality_scale.yaml) holds the state of each rule.

| Tier | Rules | Met | Not applicable | Not met |
|---|---:|---:|---:|---:|
| Bronze | 20 | 17 | 3 | 0 |
| Silver | 10 | 9 | 1 | 0 |
| Gold | 21 | 18 | 3 | 0 |
| Platinum | 3 | 3 | 0 | 0 |

By this assessment, every rule of the four tiers is met or does not apply. That is not an official tier, which only an integration in core can get. The tests cover 99 percent of the code, and CI measures this on each run.

## Credits and license

Toshiba AC Link exists thanks to the work of these people and projects:

| Project | By | What this project owes it |
|---|---|---|
| [h4de5/home-assistant-toshiba_ac](https://github.com/h4de5/home-assistant-toshiba_ac) | h4de5 and [its contributors](https://github.com/h4de5/home-assistant-toshiba_ac/graphs/contributors), including Thibaut Etienne, Julie Koubova, Kamil Sroka, Andreas Pauschenwein, albaintor, Tom Lagodzinski and Sebastiaan Dammann | The original integration, which this project started as a fork of: its entities, forms and translations. GPL-3.0 |
| [vmvelev/home-assistant-toshiba_ac](https://github.com/vmvelev/home-assistant-toshiba_ac) | Venelin Velev | Reauthentication, stored tokens, indoor temperature, self cleaning, wireless LED, horizontal swing and many fixes. GPL-3.0 |
| [KaSroka/Toshiba-AC-control](https://github.com/KaSroka/Toshiba-AC-control) | Kamil Sroka | The original library, and the understanding of the protocol that all of these projects rest on. Apache-2.0 |
| [vmvelev/Toshiba-AC-control](https://github.com/vmvelev/Toshiba-AC-control) (`toshiba-ac-community`) | Venelin Velev | Its fork of that library. The decoding of the state and features of a unit in [`toshiba/`](custom_components/toshiba_ac_link/toshiba/) comes from it, and `device.py` is based on it. Apache-2.0, see [`NOTICE`](custom_components/toshiba_ac_link/toshiba/NOTICE). The meaning of the heartbeat values comes from [its pull request 21](https://github.com/vmvelev/Toshiba-AC-control/pull/21) by Ivan Srdić |
| [christoh/FroniusMonitor](https://github.com/christoh/FroniusMonitor) | christoh | Its public code shows how the current Toshiba channel works: the endpoints and message fields of Web PubSub and of commands. Only these facts were used, none of its code, which is under AGPL-3.0 |
| [marcel2215/homebridge-toshiba-plugin](https://github.com/marcel2215/homebridge-toshiba-plugin) | marcel2215 | The request that tells which units are connected to Toshiba. Only this fact was used. Apache-2.0 |

Thank you all. Thanks also to everyone who reported problems and tested units in those projects.

Toshiba AC Link is distributed under the [GNU General Public License v3.0](LICENSE), like the integrations it comes from. The files that come from the Apache-2.0 library keep their [license](custom_components/toshiba_ac_link/toshiba/LICENSE) and notices.

This is an independent project, not affiliated with or endorsed by Toshiba. Toshiba and other names are trademarks of their owners.
