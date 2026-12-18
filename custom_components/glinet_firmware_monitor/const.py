"""Constants for the GL.iNet Firmware Monitor integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "glinet_firmware_monitor"

CONF_SCAN_INTERVAL_HOURS: Final = "scan_interval_hours"

DEFAULT_HOST: Final = "192.168.8.1"
DEFAULT_USERNAME: Final = "root"
# GL.iNet routers use a self-signed certificate for HTTPS.
DEFAULT_VERIFY_SSL: Final = False
DEFAULT_SCAN_INTERVAL_HOURS: Final = 24
MIN_SCAN_INTERVAL_HOURS: Final = 1
MAX_SCAN_INTERVAL_HOURS: Final = 168

# After a failed check, retry sooner than the normal interval so a short
# outage of the router or of GL.iNet's cloud does not delay detection by a day.
RETRY_INTERVAL: Final = timedelta(hours=1)
# Rejected logins (while polling, without a successful router read in between)
# before asking for the password.
MAX_CONSECUTIVE_AUTH_FAILURES: Final = 3

MANUFACTURER: Final = "GL.iNet"

# Friendly names for common GL.iNet models, keyed by the model id the router
# reports (which is also the key used by GL.iNet's firmware API).
MODEL_NAMES: Final[dict[str, str]] = {
    "mt6000": "Flint 2",
    "ax1800": "Flint",
    "be9300": "Flint 3",
    "mt3000": "Beryl AX",
    "axt1800": "Slate AX",
    "mt2500": "Brume 2",
}


def model_display_name(model: str) -> str:
    """Return a friendly name for a router model id."""
    return MODEL_NAMES.get(model, f"GL.iNet {model.upper()}")


def firmware_download_page(model: str) -> str:
    """Return GL.iNet's stable firmware download page for a model."""
    return f"https://dl.gl-inet.com/router/{model}/stable"
