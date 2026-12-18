# Home Assistant Flint Firmware checker

A small Home Assistant custom integration (`glinet_firmware_monitor`) that tells you when GL.iNet
publishes a new **stable** firmware for your router, so you can be notified. It was built for the
**Flint 2 (GL-MT6000)**, but it works with any GL.iNet router running firmware 4.x.

It **never installs anything** and never changes router settings. It only reads.

## How it works

Once a day (configurable):

1. It logs in to the router's local API (JSON-RPC, firmware 4.x) and reads the **installed**
   firmware version and the model id (`mt6000` for the Flint 2).
2. It asks GL.iNet's firmware API
   (`https://firmware-api.gl-inet.com/cloud-api/model/info?model=mt6000`) for the list of builds and
   picks the newest **stable** one. Beta (`TESTING`), nightly (`SNAPSHOT`) and partner builds
   (for example the ExpressVPN edition) are ignored.
3. It compares the two versions numerically (so `4.11.0` is newer than `4.9.1`).

If either step fails, the entities become **unavailable**. They never falsely report "up to date".
After a failure it retries every hour until a check succeeds, then goes back to the normal interval.

## Entities

For a Flint 2 the device is called *Flint 2*, and you get:

| Entity | What it is |
| --- | --- |
| `update.flint_2_firmware` | **On** when a newer stable firmware exists. Has `installed_version`, `latest_version`, release notes and a link to GL.iNet's download page. It also shows up under **Settings → Updates**. |
| `sensor.flint_2_installed_firmware` | Installed version (diagnostic) |
| `sensor.flint_2_latest_stable_firmware` | Latest stable version, with `release_time`, `download_url` and `sha256` attributes (diagnostic) |
| `sensor.flint_2_last_firmware_check` | When the last successful check ran (diagnostic) |

The firmware entity uses Home Assistant's built-in *update* entity type instead of a custom binary
sensor. You get the standard on/off state, release notes in the UI, and **Skip** for versions you don't
want, at no extra cost. Install is not supported; upgrade from the router's admin panel.

## Installation

Requires Home Assistant 2025.2 or newer. Works with any install type, including Docker on a NAS.

### HACS (recommended)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/jtreveset/ha_flint_fw_checker`,
   type **Integration**.
2. Install **GL.iNet Firmware Monitor** and restart Home Assistant.

### Manual (Docker / NAS)

Copy `custom_components/glinet_firmware_monitor/` into the `custom_components` folder of your Home
Assistant config directory (the folder mounted as `/config` in the container), so you end up with:

```text
<config>/custom_components/glinet_firmware_monitor/manifest.json
<config>/custom_components/glinet_firmware_monitor/__init__.py
...
```

Then restart the container (for example `docker restart homeassistant`). No image rebuild is
needed. On first start Home Assistant installs the single dependency (`libpass`) by itself.

## Configuration

**Settings → Devices & services → Add integration → GL.iNet Firmware Monitor**, then enter:

- **Router address**: `192.168.8.1` (default), a hostname, or a full URL such as
  `https://192.168.8.1`. The `/rpc` path is added for you.
- **Username**: `root`
- **Admin password**: the password you use for the router's web admin panel.

Setup checks the login and checks that GL.iNet publishes stable firmware for your model before
creating the entry.

To change how often it checks (default 24 h, 1–168 h), open the integration → **Configure**.

If you change the router password, Home Assistant shows a *re-authentication* prompt instead of
retrying the old password. GL.iNet routers lock out clients after repeated failed logins.

## Notification automation

```yaml
alias: Flint 2 - stable firmware available
triggers:
  - trigger: state
    entity_id: update.flint_2_firmware
    to: "on"
    # Don't re-notify after every Home Assistant restart.
    not_from: ["unavailable", "unknown"]
actions:
  - action: notify.notify   # or notify.mobile_app_<your_phone>
    data:
      title: GL.iNet firmware update
      message: >
        Flint 2 stable firmware {{ state_attr('update.flint_2_firmware', 'latest_version') }}
        is available (installed: {{ state_attr('update.flint_2_firmware', 'installed_version') }}).
mode: single
```

If an update is already pending when you first install the integration, this automation won't fire
for it (the entity starts from `unknown`). It will still show in **Settings → Updates**.

Your entity ids may differ if the device got a different name. Check them under
**Settings → Devices & services → GL.iNet Firmware Monitor**.

## Notes

- **Independent of the GL.iNet integration** ([HarvsG/ha-glinet4-integration](https://github.com/HarvsG/ha-glinet4-integration)).
  It does not use `gli4py` on purpose. That integration pins an exact pre-release of `gli4py` (and
  `uplink`), and requiring another version here could break it. The three API calls needed (challenge,
  login, `system.get_info`) are implemented directly. The only shared dependency is `libpass`, with a
  compatible version range. If both integrations report the same router MAC, Home Assistant shows the
  firmware entities on the same device.
- HTTPS to the router is accepted with its self-signed certificate. That relaxation applies only to
  the local router connection; the GL.iNet cloud API is verified normally.
- GL.iNet sometimes re-publishes a version with a new build (e.g. `4.11.3` *release1* →
  *release2*). The comparison uses version numbers only, so such re-spins don't trigger a
  notification.

## Development

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/pytest
```

Tests cover the cloud parser (against a captured real API response), the login hash (against an
OpenSSL reference vector and a fake router), the config, re-auth and options flows, and the
polling/failure behaviour.
