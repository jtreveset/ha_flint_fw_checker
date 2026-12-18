"""Minimal clients for the GL.iNet router API (v4) and GL.iNet's firmware cloud API.

This module deliberately does not depend on gli4py: the existing GL.iNet
integration pins an exact gli4py pre-release, and requiring a different
version here could break it. We only need three RPC calls (challenge,
login, system.get_info), so they are implemented directly on aiohttp.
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

# JSON-RPC error codes returned by GL.iNet firmware 4.x.
_ERR_NOT_LOGGED_IN = -1
_ERR_ACCESS_DENIED = -32000

_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")
_LEADING_VERSION_RE = re.compile(r"\d+(?:\.\d+)+")


class GlinetError(Exception):
    """Base error for this module."""


class CannotConnect(GlinetError):
    """The router or the cloud API could not be reached."""


class InvalidAuth(GlinetError):
    """The router rejected the credentials."""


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


def build_rpc_url(host: str) -> str:
    """Normalise user input (IP, hostname or URL) to the router's RPC endpoint.

    "192.168.8.1"              -> "http://192.168.8.1/rpc"
    "https://router.lan/"      -> "https://router.lan/rpc"
    "http://192.168.8.1/rpc"   -> unchanged
    """
    value = host.strip()
    if not value:
        raise ValueError("empty host")
    if "://" not in value:
        value = f"http://{value}"
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"invalid router address: {host!r}")
    path = parts.path.rstrip("/")
    if not path.endswith("/rpc"):
        path = f"{path}/rpc"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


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
    with the username and a one-time nonce.
    """
    # Imported lazily: passlib builds its handler registry on first import,
    # and this function always runs in an executor thread.
    from passlib.hash import md5_crypt, sha256_crypt, sha512_crypt  # noqa: PLC0415

    if alg == 1:
        crypted = md5_crypt.using(salt=salt).hash(password)
    elif alg == 5:
        crypted = sha256_crypt.using(salt=salt, rounds=5000).hash(password)
    elif alg == 6:
        crypted = sha512_crypt.using(salt=salt, rounds=5000).hash(password)
    else:
        raise InvalidResponse(f"router requested unsupported crypt algorithm {alg}")

    data = f"{username}:{crypted}:{nonce}".encode()
    if hash_method == "md5":
        return hashlib.md5(data).hexdigest()  # noqa: S324 - protocol-defined
    if hash_method == "sha256":
        return hashlib.sha256(data).hexdigest()
    if hash_method == "sha512":
        return hashlib.sha512(data).hexdigest()
    raise InvalidResponse(f"router requested unsupported hash method {hash_method}")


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
            async with self._session.post(self._url, json=payload, timeout=ROUTER_TIMEOUT) as resp:
                if resp.status >= 400:
                    raise CannotConnect(f"router returned HTTP {resp.status}")
                try:
                    body = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError) as err:
                    raise InvalidResponse(
                        "router did not return JSON; is this a GL.iNet router running firmware 4.x?"
                    ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(f"cannot reach router at {self._url}: {err}") from err

        if not isinstance(body, dict):
            raise InvalidResponse(f"unexpected JSON-RPC response: {body!r}")
        if "error" in body:
            error = body["error"] or {}
            code = error.get("code")
            message = error.get("message", "")
            if code in (_ERR_NOT_LOGGED_IN, _ERR_ACCESS_DENIED):
                raise InvalidAuth(f"{method}: {message or 'access denied'}")
            raise InvalidResponse(f"{method}: error {code} {message}".strip())
        if "result" not in body:
            raise InvalidResponse(f"unexpected JSON-RPC response: {body!r}")
        return body["result"]

    async def _login(self) -> str:
        challenge = await self._rpc("challenge", {"username": self._username})
        try:
            alg = int(challenge["alg"])
            salt = str(challenge["salt"])
            nonce = str(challenge["nonce"])
            hash_method = str(challenge.get("hash-method", "md5"))
        except (KeyError, TypeError, ValueError) as err:
            raise InvalidResponse(f"unexpected login challenge: {challenge!r}") from err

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
        if not sid:
            raise InvalidAuth("router did not return a session id")
        return str(sid)

    async def _logout(self, sid: str) -> None:
        # Sessions expire on their own; failing to log out is harmless.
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
            raise InvalidResponse(f"unexpected system info: {info!r}")
        model = info.get("model")
        version = info.get("firmware_version")
        if not model or not version:
            raise InvalidResponse("router did not report its model and firmware version")
        # Keep only the numeric part ("4.11.5"), matching the cloud API's format.
        # A suffix such as "-release1" would otherwise sort as a pre-release of
        # 4.11.5 and cause a false "update available".
        numeric = _LEADING_VERSION_RE.match(str(version).strip().lstrip("vV"))
        if not numeric:
            raise InvalidResponse(f"unrecognised firmware version {version!r}")
        mac = info.get("mac")
        firmware_type = info.get("firmware_type")
        return RouterInfo(
            model=str(model).strip().lower(),
            firmware_version=numeric.group(0),
            firmware_type=str(firmware_type) if firmware_type else None,
            mac=str(mac).lower() if mac else None,
        )


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def select_latest_stable(payload: Any, model: str) -> FirmwareRelease:
    """Pick the newest stable, non-partner firmware from a cloud API response.

    The API lists every build for the model: stable (``stage == "RELEASE"``),
    beta (``TESTING``), nightly (``SNAPSHOT``) and partner builds such as the
    ExpressVPN edition (``partner`` set). Only plain stable builds count.
    """
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise InvalidResponse(f"firmware API returned an error: {payload!r:.200}")
    entries = payload.get("info")
    if not isinstance(entries, list):
        raise InvalidResponse("firmware API response has no 'info' list")

    candidates: list[tuple[tuple[int, ...], int, dict[str, Any]]] = []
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
        candidates.append((_version_key(version.strip()), _compile_time(entry) or 0, entry))

    if not candidates:
        raise NoStableFirmware(f"no stable firmware listed for model {model!r}")

    # Highest version wins; for re-spins of the same version, the newest build.
    _, compile_time, best = max(candidates, key=lambda c: (c[0], c[1]))
    download = _first_download(best)
    return FirmwareRelease(
        version=best["version"].strip(),
        release_time=best.get("release_time"),
        release_notes=best.get("release_note") or None,
        download_url=download.get("link"),
        sha256=download.get("sha256"),
        compile_time=compile_time or None,
    )


def _first_download(entry: dict[str, Any]) -> dict[str, Any]:
    downloads = entry.get("download")
    if isinstance(downloads, dict):
        return downloads
    if isinstance(downloads, list):
        for item in downloads:
            if isinstance(item, dict):
                return item
    return {}


def _compile_time(entry: dict[str, Any]) -> int | None:
    value = _first_download(entry).get("compile_time")
    return value if isinstance(value, int) else None


async def async_get_latest_stable(session: aiohttp.ClientSession, model: str) -> FirmwareRelease:
    """Fetch the newest stable firmware for ``model`` from GL.iNet's cloud API."""
    try:
        async with session.get(
            CLOUD_API_URL, params={"model": model}, timeout=CLOUD_TIMEOUT
        ) as resp:
            if resp.status >= 400:
                raise CannotConnect(f"firmware API returned HTTP {resp.status}")
            try:
                payload = await resp.json(content_type=None)
            except (aiohttp.ContentTypeError, ValueError) as err:
                raise InvalidResponse("firmware API did not return JSON") from err
    except (aiohttp.ClientError, TimeoutError) as err:
        raise CannotConnect(f"cannot reach GL.iNet firmware API: {err}") from err
    return select_latest_stable(payload, model)
