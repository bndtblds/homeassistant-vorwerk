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

1. Open **HACS → Integrations**.
2. Search for **Vorwerk Kobold**. If two entries appear, select the one described as **Home Assistant cloud integration for Vorwerk Kobold VR200 and VR300 vacuums (domain: vorwerk)**.
3. Select **Download** and restart Home Assistant.
4. Open **Settings → Devices & services → Add integration**.
5. Search for **Vorwerk Kobold**.
6. Enter the email address used by the MyKobold app.
7. Enter the one-time code sent by Vorwerk.

The login uses the MyKobold account, not a Vorwerk online-shop account. Home Assistant creates one device for each robot assigned to the account. Robots are updated independently: reachable robots continue to work if another robot is offline. Unavailable robots are retried automatically and recover without reloading the integration.

## Features

| Feature | VR200 / VR300 | VR7 |
| --- | --- | --- |
| Vacuum status and availability | Yes | Yes, read-only |
| Battery sensor | Charge in percent | Charge in percent |
| Start/resume, pause, stop, return to base | Yes | No |
| Locate and spot cleaning | Yes | No |
| Custom cleaning and named zones | Yes, see below | No |
| Schedule switch | Enable or disable the robot's schedule | No |
| Map images | No | No |

VR200/VR300 status is polled once per minute. VR7 status, battery, and availability update through Companion WebSocket events; its entities are not polled by Home Assistant. The connection also uses regular status checks and reconnects automatically after temporary failures.

## Vacuum states and status

| State | Meaning |
| --- | --- |
| `cleaning` | Actively cleaning or exploring a map |
| `paused` | Cleaning or exploration is paused or suspended |
| `returning` | Returning to the base |
| `docked` | Docked or charging |
| `idle` | Stopped and not docked or charging |
| `error` | Robot error |

For VR200/VR300, the `status` attribute provides details such as the cleaning mode, action, and zone. Examples include `Turbo Suspended Cleaning` and `Eco Map cleaning Kitchen`. VR7 provides a basic status description.

## Custom cleaning

The `vorwerk.custom_cleaning` action starts a cleaning run with explicit settings on **VR200/VR300 only**.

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

Check whether the robot is online in the MyKobold app and whether Home Assistant has internet access. Temporary cloud failures can clear on a later update or reconnection. Relevant messages appear under **Settings → System → Logs** with logger `custom_components.vorwerk`.

### Named-zone cleaning fails

Verify that the map and named zone exist in the MyKobold app, use `category: 4`, and check the Home Assistant error for boundaries currently returned by the cloud. Zones that are not returned by the cloud cannot be used.

### Old entity names remain after an update

Home Assistant preserves customized names. Change the display name in the entity settings on the device page. Keep the entity ID unchanged to preserve references in automations, scripts, and dashboards. Reinstalling or removing the integration is not needed.

## Limitations

- The integration depends on the unofficial Vorwerk cloud interface and the `pybotvac` library. Cloud changes or outages can interrupt operation.
- On VR200/VR300, a normal start can use the mode selected by the robot or cloud. Use `vorwerk.custom_cleaning` to select Eco or Turbo explicitly.

## Updates and support

Install updates through HACS and restart Home Assistant when requested. See the [changelog](./CHANGELOG.md) before updating.

Before opening a [GitHub issue](https://github.com/bndtblds/homeassistant-vorwerk/issues), search existing reports and include the robot model, Home Assistant version, integration version, relevant logs, and the action that failed.

Before publishing logs, remove email addresses, passwords, one-time codes, access tokens, robot secrets, serial numbers, device IDs, and personal device or room names. Check URLs and response contents too, including messages from `pybotvac`. Logs are not guaranteed to be anonymous.

## Development and versioning

The integration uses calendar versions in `YYYY.M.N` format. `N` is the
release counter within the month, independent of the type of changes. Months
use no leading zero, for example `2026.9.1`. The `version`
field in `custom_components/vorwerk/manifest.json` is the single source of the
version; do not add runtime Git lookups or separate version files.

Development builds use
`YYYY.M.N-dev.D+sanitized.branch.name`. Use the actual Git branch name,
replace characters that are not valid in the version format with dots, and
increment `D` independently for every branch whenever a new test build is made.
For example, `feature/vr7-support` starts at
`2026.12.2-dev.1+feature.vr7-support`, while `fix/auth` starts at
`2026.12.2-dev.1+fix.auth`. Branch metadata uniquely identifies development
builds, but does not define an update order between branches. Only the
development number orders builds from the same branch.

Regular releases are created from `main` and use only `YYYY.M.N`, without a
development number or branch metadata. Before creating a release, update the
manifest and changelog, then use an exactly matching `vYYYY.M.N` tag. The
release workflow rejects development versions, leading-zero or out-of-range
months, and verifies the tag against the manifest before running tests, HACS
validation, Hassfest, and release creation.

## Credits and license

This integration is a maintained fork of [`trunneml/homeassistant-vorwerk`](https://github.com/trunneml/homeassistant-vorwerk), which was originally based on Home Assistant's Neato integration and adapted for the Vorwerk authentication flow.

VR7 discovery was developed with API research and collaboration from [`@jmzg93`](https://github.com/jmzg93), the original developer of the [`Kobold VR7 Home Assistant integration`](https://github.com/jmzg93/koboldVR7Integration).

The project is licensed under the [Apache License 2.0](./LICENSE).
