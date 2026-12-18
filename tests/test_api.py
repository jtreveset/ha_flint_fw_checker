"""Tests for the router and cloud API clients (no Home Assistant involved)."""

from __future__ import annotations

import copy
import hashlib
from typing import Any

from aiohttp import ClientSession, web
from passlib.hash import md5_crypt
import pytest

from custom_components.glinet_firmware_monitor.api import (
    GlinetRouterClient,
    InvalidAuth,
    InvalidResponse,
    NoStableFirmware,
    build_rpc_url,
    compute_login_hash,
    select_latest_stable,
)

from .conftest import load_cloud_fixture


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.168.8.1", "http://192.168.8.1/rpc"),
        (" 192.168.8.1/ ", "http://192.168.8.1/rpc"),
        ("http://192.168.8.1", "http://192.168.8.1/rpc"),
        ("http://192.168.8.1/rpc", "http://192.168.8.1/rpc"),
        ("https://router.lan/", "https://router.lan/rpc"),
        ("router.lan:8080", "http://router.lan:8080/rpc"),
    ],
)
def test_build_rpc_url(value: str, expected: str) -> None:
    assert build_rpc_url(value) == expected


@pytest.mark.parametrize("value", ["", "   ", "ftp://router", "http://"])
def test_build_rpc_url_invalid(value: str) -> None:
    with pytest.raises(ValueError):
        build_rpc_url(value)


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


def test_select_latest_stable_unknown_model() -> None:
    with pytest.raises(NoStableFirmware):
        select_latest_stable({"code": 0, "info": [], "msg": ""}, "bogus")


@pytest.mark.parametrize("payload", [None, [], {"code": 1, "msg": "x"}, {"code": 0}])
def test_select_latest_stable_bad_payload(payload: Any) -> None:
    with pytest.raises(InvalidResponse):
        select_latest_stable(payload, "mt6000")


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


def test_login_hash_unsupported_alg() -> None:
    with pytest.raises(InvalidResponse):
        compute_login_hash(username="root", password="x", alg=2, salt="s", nonce="n")


class FakeRouter:
    """Speaks just enough of GL.iNet's JSON-RPC API v4."""

    SALT = "abcdefgh"
    NONCE = "f00dfeed"
    SID = "session-123"

    def __init__(self, password: str, firmware_version: str = "4.11.4") -> None:
        self.crypted = md5_crypt.using(salt=self.SALT).hash(password)
        self.firmware_version = firmware_version
        self.calls: list[str] = []
        self.logged_out = False

    async def handle(self, request: web.Request) -> web.Response:
        body = await request.json()
        method, params = body["method"], body["params"]
        self.calls.append(method)
        if method == "challenge":
            return self._ok(
                {"alg": 1, "salt": self.SALT, "nonce": self.NONCE, "hash-method": "md5"}
            )
        if method == "login":
            expected = hashlib.md5(
                f"{params['username']}:{self.crypted}:{self.NONCE}".encode()
            ).hexdigest()
            if params["hash"] != expected:
                return self._err(-32000, "Access denied")
            return self._ok({"sid": self.SID, "username": "root"})
        if method == "call":
            if params[0] != self.SID:
                return self._err(-1, "Access denied")
            assert params[1:3] == ["system", "get_info"]
            return self._ok(
                {
                    "model": "mt6000",
                    "firmware_version": self.firmware_version,
                    "firmware_type": "release1",
                    "mac": "94:83:C4:00:11:22",
                    "hardware_version": "1.0",
                }
            )
        if method == "logout":
            self.logged_out = params["sid"] == self.SID
            return self._ok({})
        return self._err(-32601, "Method not found")

    @staticmethod
    def _ok(result: Any) -> web.Response:
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": result})

    @staticmethod
    def _err(code: int, message: str) -> web.Response:
        return web.json_response(
            {"jsonrpc": "2.0", "id": 1, "error": {"code": code, "message": message}}
        )


async def _start(aiohttp_server: Any, router: FakeRouter) -> str:
    app = web.Application()
    app.router.add_post("/rpc", router.handle)
    server = await aiohttp_server(app)
    return str(server.make_url("/rpc"))


async def test_router_client_reads_info(aiohttp_server: Any, socket_enabled: None) -> None:
    router = FakeRouter("example")
    url = await _start(aiohttp_server, router)
    async with ClientSession() as session:
        info = await GlinetRouterClient(session, url, "root", "example").async_get_router_info()
    assert info.model == "mt6000"
    assert info.firmware_version == "4.11.4"
    assert info.mac == "94:83:c4:00:11:22"
    assert router.calls == ["challenge", "login", "call", "logout"]
    assert router.logged_out


@pytest.mark.parametrize(
    ("reported", "expected"),
    [("4.11.5", "4.11.5"), ("4.11.5-release1", "4.11.5"), ("v4.8.3", "4.8.3")],
)
async def test_router_client_normalises_version(
    aiohttp_server: Any, socket_enabled: None, reported: str, expected: str
) -> None:
    url = await _start(aiohttp_server, FakeRouter("pw", firmware_version=reported))
    async with ClientSession() as session:
        info = await GlinetRouterClient(session, url, "root", "pw").async_get_router_info()
    assert info.firmware_version == expected


async def test_router_client_rejects_non_json(aiohttp_server: Any, socket_enabled: None) -> None:
    async def not_a_router(_: web.Request) -> web.Response:
        return web.Response(text="<html>not a router</html>")

    app = web.Application()
    app.router.add_post("/rpc", not_a_router)
    server = await aiohttp_server(app)
    async with ClientSession() as session:
        client = GlinetRouterClient(session, str(server.make_url("/rpc")), "root", "pw")
        with pytest.raises(InvalidResponse):
            await client.async_get_router_info()


async def test_router_client_wrong_password(aiohttp_server: Any, socket_enabled: None) -> None:
    router = FakeRouter("example")
    url = await _start(aiohttp_server, router)
    async with ClientSession() as session:
        with pytest.raises(InvalidAuth):
            await GlinetRouterClient(session, url, "root", "wrong").async_get_router_info()
