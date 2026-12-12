# Vorwerk Kobold for Home Assistant

[![HACS Default](https://img.shields.io/badge/HACS-Default-orange.svg)](https://www.hacs.xyz/)

Connect Vorwerk Kobold VR200, VR300, and VR7 robot vacuums to Home Assistant through the Vorwerk cloud account used by the MyKobold app. VR7 support currently provides status and battery information.

## Requirements

- Home Assistant 2026.2.0 or newer
- HACS
- A MyKobold account with a VR200, VR300, or VR7
- Internet access from Home Assistant

Local-only control is not supported.

## Installation and setup

The integration is included in the default HACS store and does not need to be added as a custom repository.

> [!IMPORTANT]
> HACS can show two integrations named **Vorwerk Kobold**. Select the entry described as **Home Assistant cloud integration for Vorwerk Kobold VR200 and VR300 vacuums (domain: vorwerk)**.

1. Open **HACS → Integrations**.
2. Search for **Vorwerk Kobold** and select the entry whose description explicitly mentions **VR200 and VR300**.
3. Select **Download** and restart Home Assistant.
4. Open **Settings → Devices & services → Add integration**.
5. Search for **Vorwerk Kobold**.
6. Enter the email address used by the MyKobold app.
7. Enter the one-time code sent by Vorwerk.

The login uses the MyKobold account, not a Vorwerk online-shop account. Home Assistant creates one device for each robot assigned to the account. Robots are updated independently: reachable robots continue to work if another robot is offline. Unavailable robots are retried automatically and recover without reloading the integration.

The same login also checks Vorwerk's Orbital device list for VR7 robots. Each VR7 uses its own Companion status connection, so one unavailable robot does not affect the others. Connections recover automatically after temporary failures. Existing installations without a VR7 continue to load without another login. Discovering a newly added VR7 requires adding the integration again during this test phase.

## Entities

| Entity | Purpose |
| --- | --- |
| Vacuum | VR200/VR300 control and status; read-only status for VR7 |
| Battery sensor | Battery charge in percent |
| Schedule switch | Enable or disable the VR200/VR300 schedule stored on the robot |

## Vacuum states and status

| State | Meaning |
| --- | --- |
| `cleaning` | Actively cleaning or exploring a map |
| `paused` | Cleaning or exploration is paused or suspended |
| `returning` | Returning to the base |
| `docked` | Docked or charging |
| `idle` | Stopped and not docked or charging |
| `error` | Robot error |

The `status` attribute provides additional Vorwerk-specific details such as the cleaning mode, action, and zone. Examples include `Turbo Suspended Cleaning` and `Eco Map cleaning Kitchen`.

## Custom cleaning

The `vorwerk.custom_cleaning` action starts a cleaning run with explicit settings.

| Parameter | Values | Default |
| --- | --- | --- |
| `mode` | `1` Eco, `2` Turbo | `2` |
| `navigation` | `1` Normal, `2` Extra care, `3` Deep | `1` |
| `category` | `2` No persistent map, `4` Use persistent map | `4` |
| `zone` | Optional zone name or unique part of it | None |

```yaml
action: vorwerk.custom_cleaning
target:
  entity_id: vacuum.upstairs
data:
  mode: 2
  navigation: 1
  category: 4
  zone: Kitchen
```

Zone matching is case-insensitive. Named zones only work when the robot has a persistent map and the Vorwerk cloud returns its boundaries. Home Assistant reports the available zones when possible if a name cannot be resolved.

## Troubleshooting

### The integration is missing after download

Restart Home Assistant. If it is still missing under **Add integration**, redownload `bndtblds/homeassistant-vorwerk` in HACS and restart again.

### Login fails or no code arrives

Use the email address from the MyKobold app, check the spam folder, and request a new code. Only the most recent code may be valid.

Automatic reauthentication is not available. If saved credentials are rejected, remove the integration under **Settings → Devices & services** and add it again. Entity IDs can change during setup, so review affected automations, scripts, and dashboards afterward.

### The robot is unavailable

Check whether the robot is online in the MyKobold app and whether Home Assistant has internet access. The integration updates once per minute, so temporary cloud failures can clear on a later update. Relevant messages appear under **Settings → System → Logs** with logger `custom_components.vorwerk`.

### Named-zone cleaning fails

Verify that the map and named zone exist in the MyKobold app, use `category: 4`, and check the Home Assistant error for boundaries currently returned by the cloud. Zones that are not returned by the cloud cannot be used.

### Old entity names remain after an update

Home Assistant preserves entity registry customizations. Rename the entities on the device page, or remove and add the integration again to recreate the current default names.

## Limitations

- The integration depends on the unofficial Vorwerk cloud interface and the `pybotvac` library. Cloud changes or outages can interrupt operation.
- Map images and map sensor entities are not provided.
- VR7 control, maps, and zones are not provided yet.
- A normal start can use the mode selected by the robot or cloud. Use `vorwerk.custom_cleaning` to select Eco or Turbo explicitly.

## Updates and support

Install updates through HACS and restart Home Assistant when requested. See the [changelog](./CHANGELOG.md) before updating.

Before opening a [GitHub issue](https://github.com/bndtblds/homeassistant-vorwerk/issues), search existing reports and include the robot model, Home Assistant version, integration version, relevant logs, and the action that failed. Never publish account credentials, one-time codes, or robot secrets.

## Credits and license

This integration is a maintained fork of [`trunneml/homeassistant-vorwerk`](https://github.com/trunneml/homeassistant-vorwerk), which was originally based on Home Assistant's Neato integration and adapted for the Vorwerk authentication flow.

VR7 discovery was developed with API research and collaboration from [`@jmzg93`](https://github.com/jmzg93), the original developer of the [`Kobold VR7 Home Assistant integration`](https://github.com/jmzg93/koboldVR7Integration).

The project is licensed under the [Apache License 2.0](./LICENSE).
