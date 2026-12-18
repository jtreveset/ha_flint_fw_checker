"""Minimal clients for the GL.iNet router API (v4) and GL.iNet's firmware cloud API.

This module deliberately does not depend on gli4py: the existing GL.iNet
integration pins an exact gli4py pre-release, and requiring a different
version here could break it. We only need four RPC calls (challenge, login,
system.get_info, logout), so they are implemented directly on aiohttp.

It has no Home Assistant imports so it can be tested on its own.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import hashlib
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp

CLOUD_API_URL = "https://firmware-api.gl-inet.com/cloud-api/model/info"
STABLE_STAGE = "RELEASE"

ROUTER_TIMEOUT = aiohttp.ClientTimeout(total=15)
CLOUD_TIMEOUT = aiohttp.ClientTimeout(total=30)

# JSON-RPC error codes returned by GL.iNet firmware 4.x. Both mean "access
# denied": during challenge/login that is a credential problem, afterwards it
# is a session/permission problem.
_ACCESS_DENIED_CODES = frozenset({-1, -32000})
# "Login failed too many times, please try again in 5 minutes" (same code as
# gli4py's LockoutError).
_LOCKED_OUT_CODE = -32003
_LOGIN_METHODS = frozenset({"challenge", "login"})

# Version components are bounded (1-6 digits) so int() can never be handed an
# absurdly long number.
_VERSION_RE = re.compile(r"^\d{1,6}(?:\.\d{1,6})*$")
_LEADING_VERSION_RE = re.compile(r"\d{1,6}(?:\.\d{1,6})+(?!\.?\d)")
_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_MAX_MESSAGE = 120


class GlinetError(Exception):
    """Base error for this module."""


class CannotConnect(GlinetError):
    """The router or the cloud API could not be reached."""


class InvalidAuth(GlinetError):
    """The router rejected the credentials during login."""


class LoginBlocked(GlinetError):
    """The router temporarily refuses logins after too many failed attempts."""


class SessionError(GlinetError):
    """The router rejected a call after a successful login (transient)."""


class InvalidResponse(GlinetError):
    """A response did not look like what we expect."""


class NoStableFirmware(InvalidResponse):
    """GL.iNet's firmware API lists no stable firmware for the model."""


@dataclass(frozen=True, slots=True)
class RouterInfo:
    """Information reported by the router itself."""

    model: str
    firmware_version: str
    firmware_type: str | None
    mac: str | None


@dataclass(frozen=True, slots=True)
class FirmwareRelease:
    """A stable firmware release published by GL.iNet."""

    version: str
    release_time: str | None
    release_notes: str | None
    download_url: str | None
    sha256: str | None
    compile_time: int | None


def canonical_version(version: str) -> str:
    """Canonical text form of a numeric version: at least three components,
    no trailing zero components beyond the third.

    "4.11.5.0" -> "4.11.5", "4.11" -> "4.11.0", "4.11.0" -> "4.11.0". Both the
    installed and the latest version are reported in this form, so equal
    versions are also equal strings (which Home Assistant's "skip" and
    string-based automations rely on).
    """
    parts = [int(part) for part in version.split(".")]
    while len(parts) > 3 and parts[-1] == 0:
        parts.pop()
    parts += [0] * (3 - len(parts))
    return ".".join(str(part) for part in parts)


def version_key(version: str) -> tuple[int, ...]:
    """Comparison key for a numeric firmware version.

    Trailing zero components are ignored, so "4.11.5" == "4.11.5.0". Used both
    to pick the latest cloud release and by the update entity, so the two
    always agree.
    """
    parts = [int(part) for part in version.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def normalize_mac(value: Any) -> str | None:
    """Return a MAC as lower-case aa:bb:cc:dd:ee:ff, or None if it isn't one."""
    if not isinstance(value, str):
        return None
    digits = re.sub(r"[^0-9a-fA-F]", "", value)
    if len(digits) != 12 or len(re.sub(r"[:\-.\s]", "", value)) != 12:
        return None
    digits = digits.lower()
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


_DEFAULT_PORTS = {"http": 80, "https": 443}


def build_rpc_url(host: str) -> str:
    """Normalise user input (IP, hostname or URL) to the router's RPC endpoint.

    "192.168.8.1"              -> "http://192.168.8.1/rpc"
    "https://router.lan/"      -> "https://router.lan/rpc"
    "http://[fd00::1]:8080"    -> "http://[fd00::1]:8080/rpc"
    "HTTP://Router.LAN:80"     -> "http://router.lan/rpc"

    The result is canonical (lower-case scheme and host, no default port), so
    two spellings of the same address compare equal.

    Raises ValueError for anything that is not a plain http(s) address,
    including embedded credentials (user:pass@host) and invalid ports.
    """
    value = host.strip()
    if not value or any(ch.isspace() for ch in value):
        raise ValueError("invalid router address")
    if "://" not in value:
        value = f"http://{value}"
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("invalid router address")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("credentials in the address are not allowed")
    if parts.query or parts.fragment:
        raise ValueError("query strings are not allowed")
    port = parts.port  # raises ValueError for a non-numeric or out-of-range port
    host = parts.hostname  # lower-cased, without IPv6 brackets
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != _DEFAULT_PORTS[parts.scheme]:
        netloc = f"{netloc}:{port}"
    path = parts.path.rstrip("/")
    if not path.endswith("/rpc"):
        path = f"{path}/rpc"
    return urlunsplit((parts.scheme, netloc, path, "", ""))


def compute_login_hash(
    *,
    username: str,
    password: str,
    alg: int,
    salt: str,
    nonce: str,
    hash_method: str = "md5",
) -> str:
    """Compute the login hash expected by GL.iNet's API v4.

    The router hands out the salt and algorithm of the stored Unix crypt
    password; the client re-derives that crypt string and hashes it together
    with the username and a one-time nonce. The password itself never leaves
    Home Assistant.
    """
    # Imported lazily: passlib builds its handler registry on first import,
    # and this function always runs in an executor thread.
    from passlib.hash import md5_crypt, sha256_crypt, sha512_crypt  # noqa: PLC0415

    try:
        if alg == 1:
            crypted = md5_crypt.using(salt=salt).hash(password)
        elif alg == 5:
            crypted = sha256_crypt.using(salt=salt, rounds=5000).hash(password)
        elif alg == 6:
            crypted = sha512_crypt.using(salt=salt, rounds=5000).hash(password)
        else:
            raise InvalidResponse(f"router requested unsupported crypt algorithm {alg}")
    except (ValueError, TypeError) as err:
        raise InvalidResponse("router sent an unusable login salt") from err

    data = f"{username}:{crypted}:{nonce}".encode()
    if hash_method == "md5":
        return hashlib.md5(data).hexdigest()  # noqa: S324 - protocol-defined
    if hash_method == "sha256":
        return hashlib.sha256(data).hexdigest()
    if hash_method == "sha512":
        return hashlib.sha512(data).hexdigest()
    raise InvalidResponse("router requested an unsupported hash method")


def _short(value: Any) -> str:
    text = str(value)
    return text if len(text) <= _MAX_MESSAGE else f"{text[:_MAX_MESSAGE]}…"


class GlinetRouterClient:
    """Read-only client for a GL.iNet router running firmware 4.x."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        username: str,
        password: str,
    ) -> None:
        """Initialise the client. ``url`` is the full RPC endpoint."""
        self._session = session
        self._url = url
        self._username = username
        self._password = password

    async def _rpc(self, method: str, params: Any) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        try:
            # Never follow redirects: a 307/308 would re-send the login hash or
            # session id to wherever the redirect points.
            async with self._session.post(
                self._url, json=payload, timeout=ROUTER_TIMEOUT, allow_redirects=False
            ) as resp:
                if 300 <= resp.status < 400:
                    raise CannotConnect(
                        f"router answered with a redirect (HTTP {resp.status}); "
                        "enter the address it redirects to (e.g. https://…)"
                    )
                if not 200 <= resp.status < 300:
                    raise CannotConnect(f"router returned HTTP {resp.status}")
                try:
                    body = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError) as err:
                    raise InvalidResponse(
                        "router did not return JSON; is this a GL.iNet router running firmware 4.x?"
                    ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(f"cannot reach router: {_short(err)}") from err

        if not isinstance(body, dict):
            raise InvalidResponse(f"{method}: response is not a JSON-RPC object")
        if "error" in body:
            error = body["error"]
            if not isinstance(error, dict):
                raise InvalidResponse(f"{method}: malformed JSON-RPC error")
            raw_code = error.get("code")
            code = raw_code if type(raw_code) is int else None
            message = _short(error.get("message") or "")
            if code == _LOCKED_OUT_CODE and method in _LOGIN_METHODS:
                raise LoginBlocked(f"{method}: {message or 'too many failed logins'}")
            if code in _ACCESS_DENIED_CODES:
                if method in _LOGIN_METHODS:
                    raise InvalidAuth(f"{method}: {message or 'access denied'}")
                raise SessionError(f"{method}: {message or 'access denied'} ({code})")
            raise InvalidResponse(f"{method}: error {_short(raw_code)} {message}".strip())
        if "result" not in body:
            raise InvalidResponse(f"{method}: response has no result")
        return body["result"]

    async def _login(self) -> str:
        challenge = await self._rpc("challenge", {"username": self._username})
        if not isinstance(challenge, dict):
            raise InvalidResponse("malformed login challenge")
        try:
            alg = int(challenge["alg"])
            salt = challenge["salt"]
            nonce = challenge["nonce"]
            hash_method = challenge.get("hash-method", "md5")
        except (KeyError, TypeError, ValueError) as err:
            raise InvalidResponse("malformed login challenge") from err
        if not all(isinstance(v, str) and v for v in (salt, nonce, hash_method)):
            raise InvalidResponse("malformed login challenge")

        login_hash = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: compute_login_hash(
                username=self._username,
                password=self._password,
                alg=alg,
                salt=salt,
                nonce=nonce,
                hash_method=hash_method,
            ),
        )
        result = await self._rpc("login", {"username": self._username, "hash": login_hash})
        sid = result.get("sid") if isinstance(result, dict) else None
        if not isinstance(sid, str) or not sid:
            raise InvalidResponse("router accepted the login but returned no session")
        return sid

    async def _logout(self, sid: str) -> None:
        # Sessions expire on their own; failing to log out is harmless and
        # must not mask the result (or the real error) of the call itself.
        with contextlib.suppress(GlinetError):
            await self._rpc("logout", {"sid": sid})

    async def async_get_router_info(self) -> RouterInfo:
        """Log in, read system information and log out again."""
        sid = await self._login()
        try:
            info = await self._rpc("call", [sid, "system", "get_info"])
        finally:
            await self._logout(sid)

        if not isinstance(info, dict):
            raise InvalidResponse("malformed system info")
        model = info.get("model")
        version = info.get("firmware_version")
        if not isinstance(model, str) or not isinstance(version, str):
            raise InvalidResponse("router did not report its model and firmware version")
        model = model.strip().lower()
        if not _MODEL_RE.match(model):
            raise InvalidResponse(f"unrecognised router model {_short(model)!r}")
        # Keep only the numeric part ("4.11.5"), matching the cloud API's format.
        # A suffix such as "-release1" would otherwise sort as a pre-release of
        # 4.11.5 and cause a false "update available".
        numeric = _LEADING_VERSION_RE.match(version.strip().lstrip("vV"))
        if not numeric:
            raise InvalidResponse(f"unrecognised firmware version {_short(version)!r}")
        firmware_type = info.get("firmware_type")
        return RouterInfo(
            model=model,
            firmware_version=canonical_version(numeric.group(0)),
            firmware_type=firmware_type if isinstance(firmware_type, str) else None,
            mac=normalize_mac(info.get("mac")),
        )


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _best_download(entry: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """The newest download of a release entry, with its compile time (0 if unknown)."""
    downloads = entry.get("download")
    if isinstance(downloads, dict):
        downloads = [downloads]
    if not isinstance(downloads, list):
        return {}, 0
    best: tuple[dict[str, Any], int] = ({}, 0)
    for item in downloads:
        if not isinstance(item, dict):
            continue
        ctime = item.get("compile_time")
        ctime = ctime if isinstance(ctime, int) and not isinstance(ctime, bool) else 0
        if not best[0] or ctime > best[1]:
            best = (item, ctime)
    return best


def select_latest_stable(payload: Any, model: str) -> FirmwareRelease:
    """Pick the newest stable, non-partner firmware from a cloud API response.

    The API lists every build for the model: stable (``stage == "RELEASE"``),
    beta (``TESTING``), nightly (``SNAPSHOT``) and partner builds such as the
    ExpressVPN edition (``partner`` set). Only plain stable builds count, so a
    beta with the same or a higher version number never triggers an update.
    """
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise InvalidResponse("firmware API returned an error")
    entries = payload.get("info")
    if not isinstance(entries, list):
        raise InvalidResponse("firmware API response has no 'info' list")

    candidates: list[tuple[tuple[int, ...], int, dict[str, Any], dict[str, Any]]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("stage") != STABLE_STAGE or entry.get("partner"):
            continue
        if entry.get("model") not in (None, model):
            continue
        version = entry.get("version")
        if not isinstance(version, str) or not _VERSION_RE.match(version.strip()):
            continue
        download, ctime = _best_download(entry)
        candidates.append((version_key(version.strip()), ctime, entry, download))

    if not candidates:
        raise NoStableFirmware(f"no stable firmware listed for model {model!r}")

    # Highest version wins; for re-spins of the same version, the newest build.
    _, compile_time, best, download = max(candidates, key=lambda c: (c[0], c[1]))
    return FirmwareRelease(
        version=canonical_version(best["version"].strip()),
        release_time=_str_or_none(best.get("release_time")),
        release_notes=_str_or_none(best.get("release_note")),
        download_url=_str_or_none(download.get("link")),
        sha256=_str_or_none(download.get("sha256")),
        compile_time=compile_time or None,
    )


async def async_get_latest_stable(session: aiohttp.ClientSession, model: str) -> FirmwareRelease:
    """Fetch the newest stable firmware for ``model`` from GL.iNet's cloud API."""
    try:
        async with session.get(
            CLOUD_API_URL,
            params={"model": model},
            timeout=CLOUD_TIMEOUT,
            allow_redirects=False,
        ) as resp:
            if not 200 <= resp.status < 300:
                raise CannotConnect(f"firmware API returned HTTP {resp.status}")
            try:
                payload = await resp.json(content_type=None)
            except (aiohttp.ContentTypeError, ValueError) as err:
                raise InvalidResponse("firmware API did not return JSON") from err
    except (aiohttp.ClientError, TimeoutError) as err:
        raise CannotConnect(f"cannot reach GL.iNet firmware API: {_short(err)}") from err
    return select_latest_stable(payload, model)
