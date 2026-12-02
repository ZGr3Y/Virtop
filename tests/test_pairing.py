"""Drive the real request handlers and controller with fake hardware and sockets."""

import io
import json
import multiprocessing
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import virtop


class FakePanel:
    def __init__(self, address, handler):
        assert address == ("127.0.0.1", 0)
        self.server_port = 8765
        self.handler = handler
        self.closed = threading.Event()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.shutdown()

    def serve_forever(self):
        self.closed.wait()

    def shutdown(self):
        self.closed.set()


class PairingTest(unittest.TestCase):
    def setUp(self):
        self.app = virtop.Virtop()
        self.app.address = "192.0.2.33"
        self.app.record = {"controller": virtop.identity(1)}
        self.pairing = virtop.Pairing(self.app, 901)
        with patch.object(virtop, "ThreadingHTTPServer", FakePanel):
            self.server = virtop.panel_server(self.pairing)
        self.host = "127.0.0.1:8765"
        self.headers = {"Host": self.host, "Origin": "http://" + self.host,
                        "Authorization": "Bearer " + self.pairing.secret}
        self.bridge = {"Host": self.host, "X-Virtop-Bridge": self.pairing.bridge}

    def tearDown(self):
        self.app.close()

    def request(self, path, data=None, headers=None):
        output = {}
        payload = json.dumps(data).encode() if data is not None else b""
        handler = object.__new__(self.server.handler)
        handler.server, handler.path = self.server, path
        handler.headers = dict(self.headers if headers is None else headers)
        handler.headers["Content-Length"] = str(len(payload))
        handler.rfile, handler.wfile = io.BytesIO(payload), io.BytesIO()
        handler.send_response = lambda status: output.update(status=status)
        handler.send_header = lambda key, value: output.update({key: value})
        handler.end_headers = lambda: None
        handler.dispatch(data is not None)
        return output, json.loads(handler.wfile.getvalue())

    def join(self):
        self.pairing.refresh_invite()
        terminal_url = self.pairing.url
        invite = terminal_url.partition("#join=")[2]
        meta, response = self.request("/_client/join", {
            "invite": invite, "width": 1100, "height": 720, "dpr": 2, "orientation": "landscape",
            "name": "Tablet browser",
        }, self.bridge)
        self.assertEqual(response["status"], "pending")
        browser = dict(self.bridge, Cookie=meta["Set-Cookie"].split(";", 1)[0])
        meta, state = self.request("/api/state")
        self.assertEqual(meta["status"], 200)
        self.assertEqual(state["url"], terminal_url)
        self.assertRegex(state["qr"], "^<svg")
        return browser, state["devices"][0]

    def test_consent_reconnect_disconnect_and_token_checks(self):
        browser, device = self.join()
        self.assertEqual((device["width"], device["height"]), (2200, 1440))
        self.assertFalse(Path("created").exists())
        self.assertEqual(self.request("/_client/poll", {}, browser)[1], {"status": "pending"})

        meta, _ = self.request("/api/allow", dict(id=device["id"], width=1920, height=1080, position="left"))
        self.assertEqual(meta["status"], 200)
        virtual = next(output for output in virtop.monitors() if output["name"] == "TAB-1")
        self.assertEqual((virtual["width"], virtual["height"], virtual["x"]), (1920, 1080, -1920))
        reply = self.request("/_client/poll", {}, browser)[1]
        self.assertIn("view_only=true", reply["url"])
        self.assertIn("reconnect=true", reply["url"])
        with patch.object(virtop.time, "monotonic", return_value=time.monotonic() + 3600):
            self.assertEqual(self.request("/_client/poll", {}, browser)[1], reply)
        self.assertEqual(self.request("/_client/poll", {}, self.bridge)[1]["status"], "expired")

        text = Path("calls").read_text()
        self.assertIn("--disable-input --disable-resizing --render-cursor --max-fps=30", text)
        self.assertIn("127.0.0.1:5901", text)
        self.assertIn("position='auto-left'", text)
        self.check_proxy_access(browser["Cookie"])
        self.assertEqual(self.request("/api/disconnect", {"id": device["id"]})[0]["status"], 200)
        self.assertEqual(self.request("/_client/poll", {}, browser)[1]["status"], "disconnected")
        self.assertFalse(Path("created").exists())
        self.assertFalse(self.app.tokens.read_text())

    def check_proxy_access(self, cookie):
        from websockify.websocketproxy import WebSocketProxy

        captured = {}

        def proxy(handler, **options):
            captured.update(handler=handler, **options)
            return SimpleNamespace(start_server=lambda: None)

        bridge = self.app.runtime / "bridge.key"
        bridge.write_text(self.pairing.bridge)
        with patch.object(multiprocessing, "set_start_method"), patch(
            "websockify.websocketproxy.WebSocketProxy", side_effect=proxy
        ):
            virtop.serve_proxy(self.app.address, str(self.app.pem), str(self.app.tokens), "8765", str(bridge))
        self.assertTrue(captured["ssl_only"])
        self.assertEqual(captured["listen_host"], "192.0.2.33")
        handler = object.__new__(captured["handler"])
        handler.server = SimpleNamespace(EClose=WebSocketProxy.EClose, token_plugin=captured["token_plugin"])
        handler.host_token = False
        headers = {"Host": "192.0.2.33:8443", "Origin": "https://192.0.2.33:8443", "Cookie": cookie}
        token = self.app.tokens.read_text().partition(":")[0]
        path = "/websockify?token=" + token
        for request_path, request_headers in (
            ("/websockify", headers), ("/websockify?token=wrong", headers),
            (path, dict(headers, Cookie="virtop_device=another")),
            (path, dict(headers, Origin="https://other.invalid")),
        ):
            handler.path, handler.headers = request_path, request_headers
            with self.assertRaises(WebSocketProxy.EClose):
                handler.validate_connection()
        handler.path, handler.headers = path, headers
        handler.validate_connection()
        self.assertEqual((handler.server.target_host, handler.server.target_port), ("127.0.0.1", "5901"))

    def test_rejection_panel_security_expiry_and_network_hint(self):
        now = time.monotonic()
        with patch.object(virtop.time, "monotonic", return_value=now + 61):
            self.assertTrue(self.request("/api/state")[1]["networkHint"])
        browser, device = self.join()
        self.assertFalse(self.request("/api/state")[1]["networkHint"])
        for headers in (dict(self.headers, Host="evil.invalid"), dict(self.headers, Origin="http://evil.invalid"),
                        dict(self.headers, Authorization="Bearer wrong"), {"Host": self.host},
                        {"Host": self.host, "Authorization": self.headers["Authorization"]}):
            self.assertEqual(self.request("/api/deny", {"id": device["id"]}, headers)[0]["status"], 403)
        self.assertEqual(self.request("/_client/poll", {}, self.headers)[0]["status"], 403)
        self.assertEqual(self.request("/api/deny", {"id": device["id"]})[0]["status"], 200)
        self.assertEqual(self.request("/_client/poll", {}, browser)[1]["status"], "denied")
        self.assertFalse(Path("created").exists())
        invite = self.pairing.invite
        with patch.object(virtop.time, "monotonic", return_value=now + 661):
            self.assertEqual(self.request("/_client/join", {"invite": invite}, self.bridge)[1]["status"], "expired")
            self.assertNotEqual(self.request("/api/state")[1]["url"].partition("#join=")[2], invite)


if __name__ == "__main__":
    if sys.argv[1:] == ["start"]:
        def open_proxy(app, *_):
            virtop.atomic_write(app.tokens, "")
            app.spawn("websockify", ["websockify"])

        with patch.object(virtop, "ThreadingHTTPServer", FakePanel), patch.object(virtop.Virtop, "open_proxy", open_proxy):
            sys.argv = ["virtop.py", "start"]
            virtop.main()
    else:
        unittest.main()
