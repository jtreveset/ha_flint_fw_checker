# Home Assistant Flint Firmware checker

A Home Assistant custom integration that watches for new **stable** firmware for your
**GL.iNet Flint 2 (GL-MT6000)** router and lets you get notified when one is released.

It was built for the Flint 2, but it works with any GL.iNet router running firmware **4.x**
(Flint, Flint 3, Beryl AX, Slate AX, Brume 2, …), because it asks the router for its model.

> **Read-only.** The integration never installs firmware and never changes router settings.
> You still upgrade from the router's own admin panel, when it suits you.

Integration domain: `glinet_firmware_monitor` · Shown in Home Assistant as **GL.iNet Firmware Monitor**

---

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Entities](#entities)
- [Getting notified](#getting-notified)
- [Updating and uninstalling](#updating-and-uninstalling)
- [Troubleshooting](#troubleshooting)
- [Privacy and security](#privacy-and-security)
- [Design notes](#design-notes)
- [Development](#development)
- [License](#license)

## Features

- Detects new **stable** GL.iNet firmware for your router model. Beta, nightly and partner builds
  (for example the ExpressVPN edition) are ignored.
- Native Home Assistant **update entity**: it appears under **Settings → Updates**, shows the
  release notes, links to GL.iNet's download page, and lets you **Skip** a version.
- Diagnostic sensors for the installed version, the latest stable version (with download URL and
  SHA-256) and the time of the last successful check.
- Checks once a day by default (configurable from 1 to 168 hours).
- Change the router's address, password or certificate setting with **Reconfigure**, without
  removing the integration.
- **Fails safe.** If the router or GL.iNet's server can't be reached, the entities become
  *unavailable* instead of claiming you're up to date. After a failed scheduled check it retries
  every hour until one succeeds.
- Set up entirely from the UI. If the router password changes, Home Assistant asks you for the new
  one.
- Independent of, and compatible with, the
  [GL.iNet integration by HarvsG](https://github.com/HarvsG/ha-glinet4-integration).

## How it works

```text
┌──────────────────────┐   local JSON-RPC (login, system.get_info)   ┌──────────────┐
│                      │ ──────────────────────────────────────────▶ │ GL.iNet      │
│   Home Assistant     │ ◀─── model "mt6000", firmware "4.11.4" ──── │ router       │
│   glinet_firmware_   │                                             └──────────────┘
│   monitor            │   HTTPS GET ?model=mt6000                   ┌──────────────┐
│                      │ ──────────────────────────────────────────▶ │ GL.iNet      │
│                      │ ◀─── list of builds (stable/beta/...) ───── │ firmware API │
└──────────────────────┘                                             └──────────────┘
          │
          ▼  compare versions numerically (4.11.5 > 4.11.4)
   update.flint_2_firmware = on
```

1. **Installed firmware.** The integration logs in to the router's local API, the same one the
   web admin panel uses, and reads the model id and installed firmware version. Then it logs out.
2. **Latest stable firmware.** It queries GL.iNet's public firmware API,
   `https://firmware-api.gl-inet.com/cloud-api/model/info?model=<model>`, and keeps only entries
   marked `RELEASE` that are not partner builds. If GL.iNet re-publishes the same version with a
   newer build, it takes the newest build.
3. **Compare.** Versions are compared numerically, so `4.11.0` is newer than `4.9.1`. If you run a
   beta that is newer than the latest stable release, no update is reported. Trailing zeros don't
   matter (`4.11.5` equals `4.11.5.0`), and beta builds are ignored even when they share a version
   number with a stable release.

## Requirements

- Home Assistant **2025.2** or newer. Any install type works: Home Assistant OS, Container/Docker
  (including on a NAS), Supervised or Core.
- A GL.iNet router on firmware **4.x**, reachable from Home Assistant.
- The router's admin password. The username is `root`.
- Internet access from Home Assistant, to reach `firmware-api.gl-inet.com`.

## Installation

### Option A: HACS

HACS can only add repositories it can read. While this repository is private, use
[Option B](#option-b-manual-copy).

1. In HACS, open the menu **⋮ → Custom repositories**.
2. Add `https://github.com/jtreveset/ha_flint_fw_checker` with type **Integration**.
3. Search for **GL.iNet Firmware Monitor**, install it, and restart Home Assistant.

### Option B: Manual copy

Copy the folder `custom_components/glinet_firmware_monitor/` from this repository into the
`custom_components/` folder of your Home Assistant configuration directory. Create
`custom_components/` if it doesn't exist. Then restart Home Assistant.

The result should look like this:

```text
<config>/
└── custom_components/
    └── glinet_firmware_monitor/
        ├── __init__.py
        ├── api.py
        ├── brand/
        │   ├── dark_icon.png
        │   ├── dark_icon@2x.png
        │   ├── icon.png
        │   └── icon@2x.png
        ├── config_flow.py
        ├── const.py
        ├── coordinator.py
        ├── entity.py
        ├── icons.json
        ├── manifest.json
        ├── sensor.py
        ├── update.py
        └── translations/
            └── en.json
```

#### Running Home Assistant in Docker (for example on a NAS)

The configuration directory is the host folder you mounted at `/config` in the container. For
example, with Docker Compose:

```yaml
services:
  homeassistant:
    image: ghcr.io/home-assistant/home-assistant:stable
    volumes:
      - /volume1/docker/homeassistant:/config   # <- this host folder is <config>
```

Copy the integration into that host folder, using your NAS file manager, `scp`, or from a shell
on the NAS:

```bash
git clone https://github.com/jtreveset/ha_flint_fw_checker.git
mkdir -p /volume1/docker/homeassistant/custom_components
cp -r ha_flint_fw_checker/custom_components/glinet_firmware_monitor \
      /volume1/docker/homeassistant/custom_components/
docker restart homeassistant
```

You don't need to rebuild the image. On first start, Home Assistant installs the integration's
single Python dependency (`libpass`) from PyPI. In the Docker image it goes into the container's
own Python environment, not into `/config`, so after you pull a new image Home Assistant
reinstalls it on the next start. That start needs internet access.

## Configuration

1. Go to **Settings → Devices & services → Add integration**.
2. Search for **GL.iNet Firmware Monitor**.
3. Fill in:

   | Field | Example | Notes |
   | --- | --- | --- |
   | Router address | `192.168.8.1` | IP, hostname or URL (`https://192.168.8.1` also works). The `/rpc` path is added for you. |
   | Username | `root` | GL.iNet's admin user is always `root`. |
   | Admin password | | The password you use for the router's web admin panel. |
   | Verify the router's HTTPS certificate | off | Leave off for GL.iNet's default self-signed certificate. Turn on only if your router has a certificate Home Assistant trusts. Ignored for `http://` addresses. |

Before creating the entry, setup checks that it can log in. It also checks that the router isn't
already configured, and that GL.iNet publishes stable firmware for your model. The entry is
identified by the router's MAC address. If the router doesn't report a MAC, it is told apart from
other entries only by its current address.

If the router redirects `http://` to `https://`, enter the `https://` address. The integration
never follows redirects (see [Privacy and security](#privacy-and-security)).

### Options

Open the integration's entry and click **Configure** to change the **check interval**. It defaults
to 24 hours and can be set from 1 to 168 hours. The change applies immediately, without
reloading the integration. Checking more often than daily isn't useful, since GL.iNet releases
stable firmware every few weeks.

### Changing the address, password or certificate setting

If the router's address changes, or you want to change the username, the password or the HTTPS
certificate check, open the integration's entry and choose **⋮ → Reconfigure**. The form shows
the current settings; leave the password empty to keep the current one. Your entities, their
history and your automations are kept.

Reconfigure logs in to the router at the new address and only accepts the same router (same MAC
address). To monitor a different router, add it as a new entry. For a router that doesn't report
a MAC this can't be checked. Like adding a router, Reconfigure refuses a router that another entry
already covers: one with the same MAC, or one without a MAC at the same address. Like
re-authentication, it doesn't contact GL.iNet's firmware server, so a GL.iNet outage
doesn't block it.

## Entities

The device is named after the router model (*Flint 2* for a GL-MT6000), which gives these
entity ids:

| Entity | State | Attributes |
| --- | --- | --- |
| `update.flint_2_firmware` | `on` = newer stable firmware available, `off` = up to date | `installed_version`, `latest_version`, `release_url`, `skipped_version`, … Release notes are shown in the update dialog. |
| `sensor.flint_2_installed_firmware` *(diagnostic)* | e.g. `4.11.4` | `firmware_type` |
| `sensor.flint_2_latest_stable_firmware` *(diagnostic)* | e.g. `4.11.5` | `release_time`, `download_url`, `sha256` |
| `sensor.flint_2_last_firmware_check` *(diagnostic)* | timestamp of the last successful check | |

If a check fails, all of them become `unavailable` until the next successful check. The same
happens if a *different* router now answers at the configured address, for example after a
DHCP change, or a router that doesn't report its MAC address. The entities don't show another
device's firmware. Use **Reconfigure** to enter the router's current address. This check needs
the MAC address, so it only applies to entries identified by MAC, which is the normal case.
Entries for a router that never reported a MAC can't be verified.

The entities use Home Assistant's built-in icons, including a router icon for the firmware
update entity. The integration ships its own icon in `brand/`: original artwork in GL.iNet's
colours (a four-antenna router with an update arrow, not GL.iNet's logo), with a lighter
variant for dark themes. Home Assistant 2026.3 and later show it on the integration page.
Older versions only take logos from Home Assistant's
[brands repository](https://github.com/home-assistant/brands), which has none for this
integration, so the integration page shows a generic placeholder. The firmware entity
deliberately doesn't use the brand icon: its update arrow would suggest an update is waiting
even when the firmware is up to date.

Your entity ids may differ, for example if you renamed the device. Look them up under
**Settings → Devices & services → GL.iNet Firmware Monitor**.

If you also use the HarvsG GL.iNet integration and both see the same router MAC address, Home
Assistant shows these entities on the same device.

## Getting notified

Even without an automation, Home Assistant lists pending updates under **Settings → Updates**. To
get a push notification on your phone, the robust approach remembers which version you were
last told about. You then get one notification per new release, including across Home
Assistant restarts and outages. The exceptions: if sending the notification fails, it's retried
on a later trigger. A release that is superseded by a newer one while Home Assistant is down is
skipped; you're told about the newer one.

1. Create a text helper: **Settings → Devices & services → Helpers → Create helper → Text**,
   named `Flint 2 last notified firmware`. This creates
   `input_text.flint_2_last_notified_firmware`.
2. Add this automation (**Settings → Automations → Create → Edit in YAML**):

```yaml
alias: Flint 2 - stable firmware available
triggers:
  # The update turns on...
  - trigger: state
    entity_id: update.flint_2_firmware
    to: "on"
  # ...or an even newer release appears while one is already pending.
  - trigger: state
    entity_id: update.flint_2_firmware
    attribute: latest_version
  # ...plus a daily catch-up, e.g. for an update already pending when you created this.
  - trigger: time
    at: "10:00:00"
# The checks are actions, not top-level conditions: with `mode: queued`, runs execute one at a
# time, so when one event matches two triggers the second run sees the saved version and stops.
actions:
  - variables:
      version: "{{ state_attr('update.flint_2_firmware', 'latest_version') }}"
  - condition: state
    entity_id: update.flint_2_firmware
    state: "on"
  # Only once per version (survives restarts and outages).
  - condition: template
    value_template: "{{ version != states('input_text.flint_2_last_notified_firmware') }}"
  - action: notify.mobile_app_your_phone   # or notify.notify
    data:
      title: GL.iNet firmware update
      message: >
        Flint 2 stable firmware {{ version }} is available
        (installed: {{ state_attr('update.flint_2_firmware', 'installed_version') }}).
      data:
        url: "{{ state_attr('update.flint_2_firmware', 'release_url') }}"
  - action: input_text.set_value
    target:
      entity_id: input_text.flint_2_last_notified_firmware
    data:
      value: "{{ version }}"
mode: queued
```

How it behaves:

| Situation | Notified? |
| --- | --- |
| A new stable release comes out | Yes, once |
| An update is already pending when you install the integration | Yes, as soon as the first check reports it |
| An update is already pending when you create the automation | Yes, at the next 10:00 at the latest |
| The release is found on the first successful check after an outage | Yes |
| An even newer release comes out before you upgraded | Yes, for the newer version |
| Home Assistant restarts while an update is pending | No (already notified) |
| You **Skip** the version in the update dialog | No more notifications until a newer version |

If you'd rather see it in the Home Assistant UI, replace the notify action with:

```yaml
  - action: persistent_notification.create
    data:
      notification_id: flint2_firmware
      title: GL.iNet firmware update
      message: >
        Stable firmware {{ version }} is available.
```

## Updating and uninstalling

- **Update:** with HACS, install the new version when HACS offers it and restart. With a manual
  install, replace the `glinet_firmware_monitor` folder and restart.
- **Uninstall:** delete the integration entry under **Settings → Devices & services**, then
  remove it in HACS (or delete `custom_components/glinet_firmware_monitor/`) and restart.

## Troubleshooting

| Message during setup | What to check |
| --- | --- |
| *Cannot reach the router* | Is the address right, and can the Home Assistant host reach it? In Docker, make sure the container can reach your LAN (with `network_mode: host` or a bridge that routes to it). |
| *The router rejected the username or password* | Use `root` and the admin panel password. |
| *The router is temporarily blocking logins* | Too many failed logins (from anywhere, not only Home Assistant). GL.iNet blocks logins for about 5 minutes; wait and try again. |
| *The device did not answer like a GL.iNet router on firmware 4.x* | The address points at something else, or the router runs firmware 3.x, which isn't supported. |
| *GL.iNet's firmware server could not be reached* | Home Assistant has no internet access, or DNS/firewall blocks `firmware-api.gl-inet.com`. |
| *GL.iNet's firmware server sent an unexpected response* | GL.iNet's API changed or had a temporary problem. Try again later; if it persists, open an issue. |
| *GL.iNet publishes no stable firmware for this router model* | GL.iNet's API doesn't list stable builds for your model id. Please open an issue with the model shown in your router's admin panel. |
| *A different router now answers at the configured address* (re-authentication) | The address now leads to another device. Use **⋮ → Reconfigure** on the entry to enter the router's current address. |
| *A different router answers at this address* (reconfigure) | The address you entered leads to another router. Enter the address of the router this entry belongs to, or add the other router as a new entry. |

If entities are **unavailable**, the last check failed, and the log says why. After a failed
scheduled check the integration retries every hour. Two exceptions:

- If the very first check when Home Assistant starts fails, Home Assistant retries setting up the
  integration on its own schedule.
- If the router rejects the password **3 times without a successful check in between** (with the
  hourly retry, this takes at least two hours), or when Home Assistant starts, polling stops and
  Home Assistant shows a *re-authentication* prompt under **Settings → Devices & services**.
  Other failures in between, such as the router being unreachable, neither count nor reset the
  tally. A single rejection only
  triggers a retry, because GL.iNet occasionally rejects a correct password. It doesn't retry
  further, because GL.iNet blocks clients after repeated failed logins.

To see more detail, enable debug logging, either from the integration page (**⋮ → Enable debug
logging**) or in `configuration.yaml`:

```yaml
logger:
  default: warning
  logs:
    custom_components.glinet_firmware_monitor: debug
```

Each check then logs the model, the installed version and the latest stable version.

## Privacy and security

- The only request that leaves your network goes to GL.iNet's public firmware API and contains
  just your model id (for example `mt6000`). No serial number, MAC address or credentials are
  sent to GL.iNet.
- Your router password is stored in Home Assistant's config entry storage, like any other
  integration's credentials. The password itself is never transmitted. Only a hash for the
  router's challenge-response login is sent, and only to your router.
- GL.iNet routers use a self-signed HTTPS certificate, so certificate verification for the router
  connection is **off by default**. Turn on *Verify the router's HTTPS certificate* if yours has
  a trusted certificate. The connection to GL.iNet's API is always verified.
- With `http://`, or `https://` without verification, someone who can intercept traffic on your
  network could impersonate the router or read the exchange:
  - A captured challenge response can be used to try to guess the password offline, so a weak
    router password is at risk.
  - The session id is a full **router-admin** session while it lasts, not a read-only one, even
    though this integration only reads.

  Use a strong router password and a network you trust, as you would for the router's own web
  admin panel. Where possible, use `https://` with a certificate Home Assistant can verify, and
  turn on verification.
- The integration never follows HTTP redirects, from the router or from GL.iNet's API. A
  redirect can't send the login or session to another server.
- The integration only reads. It calls no endpoint that changes router state, apart from logging
  its own session out.

## Design notes

- **Why not gli4py?** The HarvsG integration pins an exact pre-release of `gli4py` (and of its
  dependency `uplink`). If this integration required a different version, installing both could
  break one of them. The three router calls needed here are small enough to implement directly.
  The only dependency, `libpass`, uses the same version range gli4py does.
- **Why an update entity instead of a binary sensor?** Home Assistant has a dedicated entity type
  for "a newer version is available". It gives the same on/off state for automations, plus
  release notes, Skip and the Settings → Updates listing, at no extra cost.
- **Same-version re-spins.** GL.iNet sometimes re-publishes a version with a new build (for
  example `4.11.3` *release1* → *release2*). Only version numbers are compared, so a re-spin
  doesn't trigger a notification.
- **Betas of the same version.** If you run a beta (for example `4.11.5` *testing*) and GL.iNet
  later publishes the stable `4.11.5`, the versions are equal, so no update is reported. The
  router's build type isn't compared, because GL.iNet doesn't document its values.
- **One comparison rule.** The same numeric rule (trailing zeros ignored) picks the latest cloud
  release and decides whether the update entity is on, so they can't disagree. Both versions are
  also reported in one canonical form (`4.11.5.0` → `4.11.5`, `4.11` → `4.11.0`). So equal
  versions are equal strings, and Home Assistant's *Skip* and the notification helper can't be
  fooled by formatting.
- **Router identity.** Entries are identified by the router's MAC address. Every check,
  re-authentication and reconfiguration requires the router at the address to report that same
  MAC. A different MAC, or none at all, is rejected. Only entries for a router that never
  reported a MAC can't be verified. Such entries have no fixed identity (their entities are keyed
  by the entry, so an address change keeps them). Adding or reconfiguring onto an address another
  entry currently uses is refused, so the same router isn't monitored twice.
- **Not affiliated with GL.iNet.** The router's local API v4 isn't publicly documented by GL.iNet.
  This integration uses the same calls as the open-source projects above. A future firmware could
  change them.

## Development

Requires Python 3.13.

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements_test.txt ruff   # latest tested Home Assistant
.venv/bin/pytest                    # run the test suite
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

Project layout:

```text
custom_components/glinet_firmware_monitor/
  api.py           router JSON-RPC client + GL.iNet cloud API parser (no Home Assistant imports)
  coordinator.py   polling, retry interval, error -> unavailable / reauth mapping
  config_flow.py   setup, re-authentication, reconfigure and options flows
  update.py        the firmware update entity
  sensor.py        diagnostic sensors
  entity.py        shared device info
  icons.json       entity icons
  brand/           integration icon, light and dark (256 px and 512 px), drawn by
                   scripts/draw_brand_icon.py
scripts/
  draw_brand_icon.py   regenerates brand/ (needs Pillow, which Home Assistant installs)
tests/
  fixtures/cloud_mt6000.json   trimmed real response of GL.iNet's firmware API
  test_api.py                  parser, login hash, fake-router client tests
  test_config_flow.py          config / reauth / reconfigure / options flows
  test_init.py                 setup, entity states, failure and retry behaviour
```

To test against the oldest supported Home Assistant, use `requirements_test_min.txt` in a
separate virtualenv. CI runs both.

The tests use
[pytest-homeassistant-custom-component](https://github.com/MatthewFlamm/pytest-homeassistant-custom-component),
so they run without a real router or Home Assistant install.

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs these GitHub Actions jobs:
ruff lint/format, pytest on the oldest supported (2025.2.0) and latest tested Home Assistant,
and Home Assistant's `hassfest` validation. They run on every push to
the default branch and on every pull request that targets it. The workflow can also be started
by hand from the **Actions** tab.

To try changes in a real Home Assistant instance, copy or symlink
`custom_components/glinet_firmware_monitor` into that instance's `custom_components/` folder and
restart it.

## License

[Apache License 2.0](LICENSE)
