"""Tests for the router and cloud API clients (no Home Assistant involved)."""

from __future__ import annotations

from collections.abc import Callable
import copy
import hashlib
import shutil
import subprocess
from typing import Any

from aiohttp import ClientSession, web
from passlib.hash import md5_crypt
import pytest

from custom_components.glinet_firmware_monitor.api import (
    CannotConnect,
    GlinetRouterClient,
    InvalidAuth,
    InvalidResponse,
    LoginBlocked,
    NoStableFirmware,
    SessionError,
    build_rpc_url,
    canonical_version,
    compute_login_hash,
    normalize_mac,
    select_latest_stable,
    version_key,
)

from .conftest import load_cloud_fixture

# --- URL / MAC / version helpers -------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.168.8.1", "http://192.168.8.1/rpc"),
        (" 192.168.8.1/ ", "http://192.168.8.1/rpc"),
        ("http://192.168.8.1", "http://192.168.8.1/rpc"),
        ("http://192.168.8.1/rpc", "http://192.168.8.1/rpc"),
        ("https://router.lan/", "https://router.lan/rpc"),
        ("router.lan:8080", "http://router.lan:8080/rpc"),
        ("[fd00::1]", "http://[fd00::1]/rpc"),
        ("https://[fd00::1]:8443/", "https://[fd00::1]:8443/rpc"),
        # Canonical: case-insensitive scheme and host, default ports dropped.
        ("HTTP://Router.LAN:80/", "http://router.lan/rpc"),
        ("https://192.168.8.1:443", "https://192.168.8.1/rpc"),
        ("https://192.168.8.1:80", "https://192.168.8.1:80/rpc"),
        ("http://[FD00::1]:80", "http://[fd00::1]/rpc"),
        # An explicit path is kept, so the stored URL round-trips unchanged.
        ("http://router.lan/rpc/rpc", "http://router.lan/rpc/rpc"),
    ],
)
def test_build_rpc_url(value: str, expected: str) -> None:
    assert build_rpc_url(value) == expected
    assert build_rpc_url(expected) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "ftp://router",
        "http://",
        "root:secret@192.168.8.1",  # credentials would become HTTP basic auth
        "http://user@192.168.8.1",
        "192.168.8.1:abc",  # non-numeric port
        "192.168.8.1:99999",  # out-of-range port
        "router lan",  # whitespace in host
        "http://192.168.8.1/?x=1",
        "fd00::1",  # IPv6 without brackets
    ],
)
def test_build_rpc_url_invalid(value: str) -> None:
    with pytest.raises(ValueError):
        build_rpc_url(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("94:83:C4:00:11:22", "94:83:c4:00:11:22"),
        ("94-83-c4-00-11-22", "94:83:c4:00:11:22"),
        ("9483C4001122", "94:83:c4:00:11:22"),
        ("http://192.168.8.1/rpc", None),
        ("94:83:c4:00:11", None),
        ("94:83:c4:00:11:zz", None),
        (None, None),
        (1234, None),
    ],
)
def test_normalize_mac(value: Any, expected: str | None) -> None:
    assert normalize_mac(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("4.11.5", "4.11.5"),
        ("4.11.5.0", "4.11.5"),
        ("4.11.0", "4.11.0"),
        ("4.11", "4.11.0"),
        ("4.11.0.0", "4.11.0"),
        ("4.11.5.0.1", "4.11.5.0.1"),
    ],
)
def test_canonical_version(value: str, expected: str) -> None:
    assert canonical_version(value) == expected


def test_version_key_ignores_trailing_zeros() -> None:
    assert version_key("4.11.5") == version_key("4.11.5.0")
    assert version_key("4.11.0") > version_key("4.9.1")
    assert version_key("4.11.0") == version_key("4.11")


# --- cloud response parsing -------------------------------------------------


def test_select_latest_stable_real_response() -> None:
    """Ignores beta, snapshot and ExpressVPN builds; picks 4.11.5 stable."""
    release = select_latest_stable(load_cloud_fixture(), "mt6000")
    assert release.version == "4.11.5"
    assert release.download_url == (
        "https://fw.gl-inet.com/firmware/mt6000/release/"
        "mt6000-4.11.5_release1-1229-1216-1797424394.bin"
    )
    assert release.compile_time == 1797424394
    assert release.release_notes and "<h1>V4.11.5</h1>" in release.release_notes


def test_select_latest_stable_ignores_newer_non_stable() -> None:
    payload = load_cloud_fixture()
    newer = copy.deepcopy(payload["info"][0])
    newer.update(version="4.12.0", stage="TESTING")
    partner = copy.deepcopy(payload["info"][0])
    partner.update(version="4.12.1", stage="RELEASE", partner="ExpressVPN")
    payload["info"] += [newer, partner]
    assert select_latest_stable(payload, "mt6000").version == "4.11.5"


def test_select_latest_stable_compares_numerically() -> None:
    """4.11.0 must beat 4.9.1 (string comparison would get this wrong)."""
    payload = load_cloud_fixture()
    payload["info"] = [
        e for e in payload["info"] if e["version"] == "4.11.0" and e["stage"] == "RELEASE"
    ]
    old = copy.deepcopy(payload["info"][0])
    old["version"] = "4.9.1"
    payload["info"].append(old)
    assert select_latest_stable(payload, "mt6000").version == "4.11.0"


def test_select_latest_stable_prefers_newest_respin() -> None:
    payload = load_cloud_fixture()
    respin = copy.deepcopy(payload["info"][0])
    respin["download"][0].update(compile_time=1797999999, link="https://example/respin.bin")
    payload["info"].append(respin)
    assert select_latest_stable(payload, "mt6000").download_url == "https://example/respin.bin"


def test_select_latest_stable_zero_padded_version_uses_build_time() -> None:
    """'4.11.5.0' is the same version as '4.11.5'; the newer build wins."""
    payload = load_cloud_fixture()
    padded = copy.deepcopy(payload["info"][0])
    padded["version"] = "4.11.5.0"
    padded["download"][0].update(compile_time=1797999999, link="https://example/new.bin")
    payload["info"].append(padded)
    release = select_latest_stable(payload, "mt6000")
    # Reported in canonical form, so it still equals the router's "4.11.5".
    assert release.version == "4.11.5"
    assert release.download_url == "https://example/new.bin"


def test_select_latest_stable_skips_absurd_versions() -> None:
    """A huge numeric component must be ignored, not crash int()."""
    payload = load_cloud_fixture()
    bogus = copy.deepcopy(payload["info"][0])
    bogus["version"] = "4." + "9" * 5000
    payload["info"].append(bogus)
    assert select_latest_stable(payload, "mt6000").version == "4.11.5"


def test_select_latest_stable_multiple_downloads() -> None:
    payload = load_cloud_fixture()
    entry = payload["info"][0]
    newest = dict(entry["download"][0], compile_time=1797999999, link="https://example/b.bin")
    entry["download"] = [entry["download"][0], newest]
    release = select_latest_stable(payload, "mt6000")
    assert (release.download_url, release.compile_time) == ("https://example/b.bin", 1797999999)


def test_select_latest_stable_wrong_metadata_types() -> None:
    payload = load_cloud_fixture()
    entry = payload["info"][0]
    entry.update(release_time=123, release_note=["x"])
    entry["download"] = [{"compile_time": "soon", "link": 5, "sha256": None}]
    release = select_latest_stable(payload, "mt6000")
    assert release.version == "4.11.5"
    assert (release.release_time, release.release_notes) == (None, None)
    assert (release.download_url, release.sha256, release.compile_time) == (None, None, None)


def test_select_latest_stable_unknown_model() -> None:
    with pytest.raises(NoStableFirmware):
        select_latest_stable({"code": 0, "info": [], "msg": ""}, "bogus")


@pytest.mark.parametrize("payload", [None, [], {"code": 1, "msg": "x"}, {"code": 0}])
def test_select_latest_stable_bad_payload(payload: Any) -> None:
    with pytest.raises(InvalidResponse):
        select_latest_stable(payload, "mt6000")


# --- login hash -------------------------------------------------------------


@pytest.mark.parametrize("hash_method", ["md5", "sha256", "sha512"])
def test_login_hash_composition(hash_method: str) -> None:
    """hash = H("<user>:<crypt(password, salt)>:<nonce>"), as GL.iNet API v4 expects."""
    crypted = md5_crypt.using(salt="abcdefgh").hash("example")
    expected = hashlib.new(hash_method, f"root:{crypted}:nonce123".encode()).hexdigest()
    assert (
        compute_login_hash(
            username="root",
            password="example",
            alg=1,
            salt="abcdefgh",
            nonce="nonce123",
            hash_method=hash_method,
        )
        == expected
    )


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_login_hash_matches_openssl_md5_crypt() -> None:
    """md5-crypt cross-checked against an independent implementation (OpenSSL)."""
    crypted = subprocess.run(
        ["openssl", "passwd", "-1", "-salt", "abcdefgh", "example"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert crypted.startswith("$1$abcdefgh$")
    expected = hashlib.md5(f"root:{crypted}:nonce123".encode()).hexdigest()
    assert (
        compute_login_hash(
            username="root", password="example", alg=1, salt="abcdefgh", nonce="nonce123"
        )
        == expected
    )


def _openssl_crypt(flag: str, salt: str, password: str) -> str | None:
    if shutil.which("openssl") is None:
        return None
    proc = subprocess.run(
        ["openssl", "passwd", flag, "-salt", salt, password],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.startswith("$") else None


@pytest.mark.parametrize(("alg", "flag"), [(5, "-5"), (6, "-6")])
@pytest.mark.parametrize("hash_method", ["md5", "sha256"])
def test_login_hash_matches_openssl_sha_crypt(alg: int, flag: str, hash_method: str) -> None:
    """SHA-256/512-crypt (rounds=5000, the default) cross-checked against OpenSSL."""
    crypted = _openssl_crypt(flag, "abcdefgh", "example")
    if crypted is None:
        pytest.skip(f"this openssl has no 'passwd {flag}'")
    assert crypted.startswith(f"${alg}$abcdefgh$")
    expected = hashlib.new(hash_method, f"root:{crypted}:nonce123".encode()).hexdigest()
    assert (
        compute_login_hash(
            username="root",
            password="example",
            alg=alg,
            salt="abcdefgh",
            nonce="nonce123",
            hash_method=hash_method,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("alg", "salt", "hash_method"),
    [(2, "abcdefgh", "md5"), (1, "bad$salt", "md5"), (1, "abcdefgh", "sha1")],
)
def test_login_hash_rejects_bad_challenge(alg: int, salt: str, hash_method: str) -> None:
    with pytest.raises(InvalidResponse):
        compute_login_hash(
            username="root", password="x", alg=alg, salt=salt, nonce="n", hash_method=hash_method
        )


# --- router client against a fake router -----------------------------------

Handler = Callable[[Any], web.Response]


class FakeRouter:
    """Speaks just enough of GL.iNet's JSON-RPC API v4.

    ``overrides`` maps an RPC method to a function returning the response,
    to simulate misbehaving routers.
    """

    SALT = "abcdefgh"
    NONCE = "f00dfeed"
    SID = "session-123"

    def __init__(
        self,
        password: str,
        firmware_version: str = "4.11.4",
        model: str = "mt6000",
        overrides: dict[str, Handler] | None = None,
    ) -> None:
        self.crypted = md5_crypt.using(salt=self.SALT).hash(password)
        self.firmware_version = firmware_version
        self.model = model
        self.overrides = overrides or {}
        self.calls: list[str] = []
        self.logged_out = False

    async def handle(self, request: web.Request) -> web.Response:
        body = await request.json()
        method, params = body["method"], body["params"]
        self.calls.append(method)
        if method in self.overrides:
            return self.overrides[method](params)
        if method == "challenge":
            return ok({"alg": 1, "salt": self.SALT, "nonce": self.NONCE, "hash-method": "md5"})
        if method == "login":
            expected = hashlib.md5(
                f"{params['username']}:{self.crypted}:{self.NONCE}".encode()
            ).hexdigest()
            if params["hash"] != expected:
                return err(-32000, "Access denied")
            return ok({"sid": self.SID, "username": "root"})
        if method == "call":
            if params[0] != self.SID:
                return err(-1, "Access denied")
            assert params[1:3] == ["system", "get_info"]
            return ok(
                {
                    "model": self.model,
                    "firmware_version": self.firmware_version,
                    "firmware_type": "release1",
                    "mac": "94:83:C4:00:11:22",
                    "hardware_version": "1.0",
                }
            )
        if method == "logout":
            self.logged_out = params["sid"] == self.SID
            return ok({})
        return err(-32601, "Method not found")


def ok(result: Any) -> web.Response:
    return web.json_response({"jsonrpc": "2.0", "id": 1, "result": result})


def err(code: int, message: str) -> web.Response:
    return web.json_response(
        {"jsonrpc": "2.0", "id": 1, "error": {"code": code, "message": message}}
    )


async def _start(aiohttp_server: Any, router: FakeRouter) -> str:
    app = web.Application()
    app.router.add_post("/rpc", router.handle)
    server = await aiohttp_server(app)
    return str(server.make_url("/rpc"))


async def _info(url: str, password: str = "example") -> Any:
    async with ClientSession() as session:
        return await GlinetRouterClient(session, url, "root", password).async_get_router_info()


async def test_router_client_reads_info(aiohttp_server: Any, socket_enabled: None) -> None:
    router = FakeRouter("example")
    info = await _info(await _start(aiohttp_server, router))
    assert info.model == "mt6000"
    assert info.firmware_version == "4.11.4"
    assert info.mac == "94:83:c4:00:11:22"
    assert router.calls == ["challenge", "login", "call", "logout"]
    assert router.logged_out


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        ("4.11.5", "4.11.5"),
        ("4.11.5-release1", "4.11.5"),
        ("4.11.5.beta", "4.11.5"),
        ("v4.8.3", "4.8.3"),
        ("4.11.5.0", "4.11.5"),
    ],
)
async def test_router_client_normalises_version(
    aiohttp_server: Any, socket_enabled: None, reported: str, expected: str
) -> None:
    url = await _start(aiohttp_server, FakeRouter("example", firmware_version=reported))
    assert (await _info(url)).firmware_version == expected


@pytest.mark.parametrize("model", ["../etc", "MT 6000", ""])
async def test_router_client_rejects_odd_model(
    aiohttp_server: Any, socket_enabled: None, model: str
) -> None:
    url = await _start(aiohttp_server, FakeRouter("example", model=model))
    with pytest.raises(InvalidResponse):
        await _info(url)


async def test_router_client_wrong_password(aiohttp_server: Any, socket_enabled: None) -> None:
    url = await _start(aiohttp_server, FakeRouter("example"))
    with pytest.raises(InvalidAuth):
        await _info(url, password="wrong")


async def test_router_client_login_blocked(aiohttp_server: Any, socket_enabled: None) -> None:
    """-32003: too many failed logins. Not a credential error, not a bad response."""
    router = FakeRouter(
        "example",
        overrides={
            "login": lambda _: err(
                -32003, "Login failed too many times, please try again in 5 minutes"
            )
        },
    )
    with pytest.raises(LoginBlocked):
        await _info(await _start(aiohttp_server, router))


async def test_router_client_session_rejected_after_login(
    aiohttp_server: Any, socket_enabled: None
) -> None:
    """A rejected call after a good login is a session problem, not bad credentials."""
    router = FakeRouter("example", overrides={"call": lambda _: err(-1, "Access denied")})
    with pytest.raises(SessionError):
        await _info(await _start(aiohttp_server, router))
    assert router.calls[-1] == "logout"


@pytest.mark.parametrize(
    ("method", "response"),
    [
        ("challenge", lambda _: ok("not-a-dict")),
        ("challenge", lambda _: ok({"alg": 1, "salt": "bad$salt", "nonce": "n"})),
        ("challenge", lambda _: ok({"alg": "x", "salt": "abcdefgh", "nonce": "n"})),
        ("challenge", lambda _: web.json_response({"jsonrpc": "2.0", "error": "boom"})),
        ("login", lambda _: ok({"username": "root"})),  # success without a session id
        ("login", lambda _: ok(None)),
        ("call", lambda _: ok(["not", "a", "dict"])),
        ("call", lambda _: ok({"model": "mt6000"})),
        ("call", lambda _: ok({"model": "mt6000", "firmware_version": "unknown"})),
        ("call", lambda _: ok({"model": "mt6000", "firmware_version": "4." + "1" * 5000})),
        ("call", lambda _: web.json_response({"jsonrpc": "2.0", "error": {"code": [1]}})),
        ("challenge", lambda _: web.json_response({"jsonrpc": "2.0", "error": {"code": {}}})),
    ],
)
async def test_router_client_malformed_responses(
    aiohttp_server: Any, socket_enabled: None, method: str, response: Handler
) -> None:
    router = FakeRouter("example", overrides={method: response})
    with pytest.raises(InvalidResponse):
        await _info(await _start(aiohttp_server, router))


@pytest.mark.parametrize(
    "error",
    ["x", {"code": [1], "message": "list code"}, {"code": {"a": 1}}, {"code": True}],
)
async def test_router_client_malformed_logout_does_not_mask_result(
    aiohttp_server: Any, socket_enabled: None, error: Any
) -> None:
    router = FakeRouter(
        "example",
        overrides={"logout": lambda _: web.json_response({"jsonrpc": "2.0", "error": error})},
    )
    info = await _info(await _start(aiohttp_server, router))
    assert info.firmware_version == "4.11.4"


async def test_router_client_rejects_non_json(aiohttp_server: Any, socket_enabled: None) -> None:
    async def not_a_router(_: web.Request) -> web.Response:
        return web.Response(text="<html>not a router</html>")

    app = web.Application()
    app.router.add_post("/rpc", not_a_router)
    server = await aiohttp_server(app)
    with pytest.raises(InvalidResponse):
        await _info(str(server.make_url("/rpc")))


async def test_router_client_does_not_follow_redirects(
    aiohttp_server: Any, socket_enabled: None
) -> None:
    """A 307 must not re-send the login request (and hash) elsewhere."""
    hits: list[str] = []

    async def redirect(_: web.Request) -> web.Response:
        raise web.HTTPTemporaryRedirect("/elsewhere")

    async def elsewhere(request: web.Request) -> web.Response:
        hits.append(await request.text())
        return ok({})

    app = web.Application()
    app.router.add_post("/rpc", redirect)
    app.router.add_post("/elsewhere", elsewhere)
    server = await aiohttp_server(app)
    with pytest.raises(CannotConnect, match="redirect"):
        await _info(str(server.make_url("/rpc")))
    assert hits == []
