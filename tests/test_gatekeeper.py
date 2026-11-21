import asyncio
import json

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.services.browser.gatekeeper import Gatekeeper
from src.services.browser.ws_protocol import BUSY_ERROR_NAME, BUSY_MESSAGE


def run(coro):
    return asyncio.run(coro)


async def _receive_json(ws, timeout=2.0):
    msg = await asyncio.wait_for(ws.receive(), timeout)
    assert msg.type is web.WSMsgType.TEXT, msg
    return json.loads(msg.data)


async def _wait_for(predicate, timeout=2.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition was not met in time")
        await asyncio.sleep(0.01)


def _browser_create(guid="b1"):
    # Playwright sends the child guid inside params, not on the parent's frame.
    return {
        "guid": "",
        "method": "__create__",
        "params": {"guid": guid, "type": "Browser", "initializer": {}},
    }


def _context_create(parent, guid):
    return {
        "guid": parent,
        "method": "__create__",
        "params": {"guid": guid, "type": "BrowserContext", "initializer": {}},
    }


class FakeUpstream:
    """A WebSocket server that scripts the frames the gatekeeper relays."""

    def __init__(self, frames_before=(), frames_after=(), binary=None, hangup_after_frame=False):
        self.frames_before = list(frames_before)
        self.frames_after = list(frames_after)
        self.binary = binary
        self.hangup_after_frame = hangup_after_frame
        self.texts = []
        self.binaries = []
        self._sent_after = False

    async def handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        for frame in self.frames_before:
            await ws.send_json(frame)
        if self.binary is not None:
            await ws.send_bytes(self.binary)
        async for msg in ws:
            if msg.type is web.WSMsgType.TEXT:
                try:
                    frame = json.loads(msg.data)
                except ValueError:
                    continue
                self.texts.append(frame)
                if self.hangup_after_frame:
                    # Simulate the runner crashing mid-session: drop the
                    # upstream socket once a client frame arrives.
                    return ws
                if self.frames_after and not self._sent_after:
                    self._sent_after = True
                    for response in self.frames_after:
                        await ws.send_json(response)
            elif msg.type is web.WSMsgType.BINARY:
                self.binaries.append(msg.data)
        return ws


async def _start(gk, name, upstream_app):
    up_srv = TestServer(upstream_app)
    await up_srv.start_server()
    gk.register(name, f"ws://127.0.0.1:{up_srv.port}/")
    cli = TestClient(TestServer(gk.build_app()))
    await cli.start_server()
    return up_srv, cli


def test_public_path_routes_to_registered_upstream():
    async def scenario():
        async def upstream(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json(
                {"guid": "b1", "method": "__create__", "params": {"type": "Browser"}}
            )
            async for _msg in ws:
                pass
            return ws

        up = web.Application()
        up.router.add_get("/", upstream)
        up_srv = TestServer(up)
        await up_srv.start_server()

        gk = Gatekeeper(public_token="tok")
        gk.register("alice", f"ws://127.0.0.1:{up_srv.port}/")
        app = gk.build_app()
        cli = TestClient(TestServer(app))
        await cli.start_server()

        ws = await cli.ws_connect("/p/alice?token=tok")
        first = await ws.receive_json()
        assert first["method"] == "__create__"
        assert gk.is_locked("alice") is True
        await ws.close()
        await cli.close()
        await up_srv.close()

    run(scenario())


def test_wrong_token_is_401():
    async def scenario():
        gk = Gatekeeper(public_token="tok")
        cli = TestClient(TestServer(gk.build_app()))
        await cli.start_server()
        resp = await cli.get("/p/alice?token=bad")
        assert resp.status == 401
        await cli.close()

    run(scenario())


def test_unknown_profile_is_404():
    async def scenario():
        gk = Gatekeeper(public_token="tok")
        cli = TestClient(TestServer(gk.build_app()))
        await cli.start_server()
        resp = await cli.get("/p/nobody?token=tok")
        assert resp.status == 404
        await cli.close()

    run(scenario())


def test_non_ascii_token_is_401_not_500():
    async def scenario():
        gk = Gatekeeper(public_token="tok")
        cli = TestClient(TestServer(gk.build_app()))
        await cli.start_server()
        resp = await cli.get("/p/alice?token=caf%C3%A9")
        assert resp.status == 401
        await cli.close()

    run(scenario())


def test_initialize_is_relayed_before_the_browser_guid_is_known():
    async def scenario():
        up = FakeUpstream(frames_after=[_browser_create("b1"), {"id": 0, "result": {}}])
        up_app = web.Application()
        up_app.router.add_get("/", up.handler)
        gk = Gatekeeper(public_token="tok")
        up_srv, cli = await _start(gk, "alice", up_app)
        ws = await cli.ws_connect("/p/alice?token=tok")

        await ws.send_json({"id": 0, "method": "initialize", "params": {}})
        created = await _receive_json(ws)
        assert created["params"]["guid"] == "b1"
        assert (await _receive_json(ws))["id"] == 0
        assert up.texts[0]["method"] == "initialize"

        await ws.close()
        await cli.close()
        await up_srv.close()

    run(scenario())


def test_context_creation_on_browser_is_rejected_with_a_paired_error():
    async def scenario():
        up = FakeUpstream(
            frames_after=[
                _browser_create("b1"),
                _context_create("b1", "c1"),
                {"id": 0, "result": {}},
            ]
        )
        up_app = web.Application()
        up_app.router.add_get("/", up.handler)
        gk = Gatekeeper(public_token="tok")
        up_srv, cli = await _start(gk, "alice", up_app)
        ws = await cli.ws_connect("/p/alice?token=tok")

        await ws.send_json({"id": 0, "method": "initialize", "params": {}})
        await _receive_json(ws)  # Browser __create__
        await _receive_json(ws)  # BrowserContext __create__
        await _receive_json(ws)  # initialize response

        await ws.send_json({"id": 7, "guid": "b1", "method": "newPage", "params": {}})
        error = await _receive_json(ws)
        assert error == {
            "id": 7,
            "error": {"error": {"message": BUSY_MESSAGE, "name": BUSY_ERROR_NAME, "stack": ""}},
        }
        await asyncio.sleep(0.05)
        assert not any(frame.get("id") == 7 for frame in up.texts)

        await ws.close()
        await cli.close()
        await up_srv.close()

    run(scenario())


def test_browser_close_is_forged_locally_and_closes_only_that_client():
    async def scenario():
        up = FakeUpstream(frames_before=[_browser_create("b1")])
        up_app = web.Application()
        up_app.router.add_get("/", up.handler)
        gk = Gatekeeper(public_token="tok")
        up_srv, cli = await _start(gk, "alice", up_app)
        ws = await cli.ws_connect("/p/alice?token=tok")
        await _receive_json(ws)  # Browser __create__

        await ws.send_json({"id": 9, "guid": "b1", "method": "close"})
        assert await _receive_json(ws) == {"id": 9, "result": {}}
        msg = await asyncio.wait_for(ws.receive(), 2)
        assert msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.CLOSED)
        await _wait_for(lambda: gk.external_count("alice") == 0)
        assert not any(frame.get("id") == 9 for frame in up.texts)

        await cli.close()
        await up_srv.close()

    run(scenario())


def test_context_guid_in_initialize_response_is_learned():
    async def scenario():
        up = FakeUpstream(
            frames_after=[
                _browser_create("b1"),
                {"id": 0, "result": {"contexts": [{"guid": "ctx-from-response"}]}},
            ]
        )
        up_app = web.Application()
        up_app.router.add_get("/", up.handler)
        gk = Gatekeeper(public_token="tok")
        up_srv, cli = await _start(gk, "alice", up_app)
        ws = await cli.ws_connect("/p/alice?token=tok")

        await ws.send_json({"id": 0, "method": "initialize", "params": {}})
        await _receive_json(ws)  # Browser __create__
        await _receive_json(ws)  # initialize response

        await ws.send_json({"id": 3, "guid": "ctx-from-response", "method": "close"})
        error = await _receive_json(ws)
        assert error["id"] == 3
        assert error["error"]["error"]["name"] == BUSY_ERROR_NAME

        await ws.close()
        await cli.close()
        await up_srv.close()

    run(scenario())


def test_external_count_tracks_each_client_and_releases_on_disconnect():
    async def scenario():
        up = FakeUpstream(frames_before=[_browser_create("b1")])
        up_app = web.Application()
        up_app.router.add_get("/", up.handler)
        gk = Gatekeeper(public_token="tok")
        up_srv, cli = await _start(gk, "alice", up_app)

        first = await cli.ws_connect("/p/alice?token=tok")
        await _receive_json(first)
        second = await cli.ws_connect("/p/alice?token=tok")
        await _receive_json(second)
        assert gk.external_count("alice") == 2
        assert gk.is_locked("alice") is True

        await second.close()
        await _wait_for(lambda: gk.external_count("alice") == 1)
        assert gk.is_locked("alice") is True

        await first.close()
        await _wait_for(lambda: gk.external_count("alice") == 0)
        assert gk.is_locked("alice") is False

        await cli.close()
        await up_srv.close()

    run(scenario())


def test_unregister_closes_downstream_and_removes_the_route():
    async def scenario():
        up = FakeUpstream(frames_before=[_browser_create("b1")])
        up_app = web.Application()
        up_app.router.add_get("/", up.handler)
        gk = Gatekeeper(public_token="tok")
        up_srv, cli = await _start(gk, "alice", up_app)
        ws = await cli.ws_connect("/p/alice?token=tok")
        await _receive_json(ws)

        gk.unregister("alice")
        msg = await asyncio.wait_for(ws.receive(), 2)
        assert msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.CLOSED)
        await _wait_for(lambda: gk.external_count("alice") == 0)
        assert gk.is_locked("alice") is False

        resp = await cli.get("/p/alice?token=tok")
        assert resp.status == 404

        await cli.close()
        await up_srv.close()

    run(scenario())


def test_binary_frames_pass_through_both_ways():
    async def scenario():
        up = FakeUpstream(frames_before=[_browser_create("b1")], binary=b"\x01\x02\x03")
        up_app = web.Application()
        up_app.router.add_get("/", up.handler)
        gk = Gatekeeper(public_token="tok")
        up_srv, cli = await _start(gk, "alice", up_app)
        ws = await cli.ws_connect("/p/alice?token=tok")

        first = await asyncio.wait_for(ws.receive(), 2)
        assert first.type is web.WSMsgType.TEXT  # Browser __create__
        second = await asyncio.wait_for(ws.receive(), 2)
        assert second.type is web.WSMsgType.BINARY
        assert second.data == b"\x01\x02\x03"

        await ws.send_bytes(b"\xfe\xff")
        await _wait_for(lambda: up.binaries == [b"\xfe\xff"])

        await ws.close()
        await cli.close()
        await up_srv.close()

    run(scenario())


def test_start_serves_traffic_and_stop_closes_the_listener():
    async def scenario():
        gk = Gatekeeper(public_token="tok")
        await gk.start("127.0.0.1", 0)
        port = gk.bound_port
        assert port > 0

        target = f"http://127.0.0.1:{port}/p/nobody?token=tok"
        async with aiohttp.ClientSession() as session, session.get(target) as resp:
            assert resp.status == 404

        await gk.stop()
        with pytest.raises(aiohttp.ClientError):
            async with aiohttp.ClientSession() as session:
                await session.get(f"http://127.0.0.1:{port}/p/nobody?token=tok")

    run(scenario())


def test_upstream_disconnect_closes_clients_and_releases_lock():
    async def scenario():
        up = FakeUpstream(frames_before=[_browser_create("b1")], hangup_after_frame=True)
        up_app = web.Application()
        up_app.router.add_get("/", up.handler)
        gk = Gatekeeper(public_token="tok")
        up_srv, cli = await _start(gk, "alice", up_app)

        first = await cli.ws_connect("/p/alice?token=tok")
        await _receive_json(first)  # Browser __create__
        second = await cli.ws_connect("/p/alice?token=tok")
        await _receive_json(second)
        assert gk.external_count("alice") == 2
        assert gk.is_locked("alice") is True

        # A benign frame: relaying it makes the scripted upstream drop its
        # socket, which is how a crashed runner shows up here.
        await first.send_json({"id": 100, "guid": "b1", "method": "ping", "params": {}})

        for ws in (first, second):
            msg = await asyncio.wait_for(ws.receive(), 2)
            assert msg.type is web.WSMsgType.CLOSE, msg
        await _wait_for(lambda: gk.external_count("alice") == 0)
        assert gk.is_locked("alice") is False

        await cli.close()
        await up_srv.close()

    run(scenario())
