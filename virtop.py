#!/usr/bin/env python3
"""Run a view-only headless Hyprland display on the local network."""

import argparse
import contextlib
import fcntl
import http.client
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode

PORT = 8443
VNC_PORT = 5901
OUTPUT = "TAB-1"
NOVNC = Path("/usr/share/webapps/novnc")
SIDES = ("right", "left", "up", "down")
ROOT = Path(__file__).resolve().parent


def command(*args, check=True):
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=5).stdout


def lan():
    interface = os.environ.get("VIRTOP_IFACE") or os.environ.get("TAPTOP_IFACE")
    if not interface:
        routes = [route for route in json.loads(command("ip", "-j", "-4", "route", "show", "default"))
                  if route.get("dev") and not re.match(
                      r"^(lo$|docker|veth|virbr|br-|tun|tap|wg|tailscale|zt|vpn|ppp|mullvad|proton)", route["dev"])]
        best = min((route.get("metric", 0) for route in routes), default=None)
        names = {route["dev"] for route in routes if route.get("metric", 0) == best}
        if len(names) != 1:
            raise RuntimeError("Set VIRTOP_IFACE to your LAN interface.")
        interface, = names
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}", interface):
        raise RuntimeError("Invalid LAN interface name.")
    links = json.loads(command("ip", "-j", "-4", "addr", "show", "dev", interface))
    addresses = [ipaddress.IPv4Interface(f'{info["local"]}/{info["prefixlen"]}')
                 for link in links for info in link["addr_info"] if info["scope"] == "global"]
    if len(addresses) != 1 or not addresses[0].network.prefixlen:
        raise RuntimeError(f"Expected one LAN IPv4 address with a subnet on {interface}.")
    return interface, addresses[0]


def state_directory():
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    current, previous = base / "virtop", base / "taptop"
    return previous if previous.is_dir() and not current.exists() else current


def atomic_write(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(data)
    temporary.replace(path)


def process_start(pid):
    try:
        # The command name in proc may contain spaces and parentheses.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] in ("Z", "X") else fields[19]
    except (OSError, IndexError):
        return None


def identity(pid):
    return {"pid": pid, "start": process_start(pid)}


def alive(record):
    return record and record["start"] and process_start(record["pid"]) == record["start"]


def terminate(record):
    if alive(record):
        os.kill(record["pid"], signal.SIGTERM)
        for _ in range(40):
            if not alive(record):
                return
            time.sleep(.05)
        if alive(record):
            os.kill(record["pid"], signal.SIGKILL)


def monitors():
    result = json.loads(command("hyprctl", "monitors", "-j"))
    if not result:
        raise RuntimeError("No Hyprland outputs are available.")
    return result


def display_size(text):
    match = re.fullmatch(r"([0-9]{3,4})x([0-9]{3,4})", text)
    if not match:
        raise ValueError("Expected WIDTHxHEIGHT.")
    size = tuple(map(int, match.groups()))
    if any(not 320 <= value <= 4096 for value in size):
        raise ValueError("Dimensions must be between 320 and 4096 pixels.")
    return size


def send(handler, status, content, mime="application/json", headers=()):
    body = json.dumps(content).encode() if mime == "application/json" else content
    handler.send_response(status)
    handler.send_header("Content-Type", mime)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Referrer-Policy", "no-referrer")
    for key, value in headers:
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(body)


def read_body(handler):
    length = int(handler.headers.get("Content-Length", "0"))
    if not 0 < length <= 4096:
        raise ValueError("Invalid request length.")
    return handler.rfile.read(length)


def device_cookie(headers):
    entry = SimpleCookie(headers.get("Cookie", "")).get("virtop_device")
    return entry.value if entry else ""


def same_secret(left, right):
    return secrets.compare_digest(left.encode(), right.encode())


def serve_proxy(address, pem, tokens, panel, auth_file):
    import logging
    import multiprocessing
    from websockify.token_plugins import TokenFile
    from websockify.websocketproxy import ProxyRequestHandler, WebSocketProxy

    # websockify isolates stream targets in worker processes. This dedicated
    # proxy process starts no threads and keeps requests on the same origin.
    multiprocessing.set_start_method("fork")
    host = f"{address}:{PORT}"
    bridge_key = Path(auth_file).read_text()
    credentials = Path(tokens).with_name("stream.json")

    class Proxy(ProxyRequestHandler):
        def validate_connection(self):
            try:
                token, device = json.loads(credentials.read_text())
            except (OSError, ValueError):
                raise self.server.EClose("No active stream") from None
            if (self.headers.get("Host") != host or self.headers.get("Origin") != f"https://{host}"
                    or not same_secret(device_cookie(self.headers), device)
                    or not same_secret(self.path, f"/websockify?token={token}")):
                raise self.server.EClose("Unauthorized stream")
            super().validate_connection()

        def do_GET(self):
            if self.headers.get("Host") != host:
                self.send_error(403)
            elif self.path in ("/", "/hello.html"):
                send(self, 200, (ROOT / "hello.html").read_bytes(), "text/html; charset=utf-8")
            else:
                super().do_GET()

        def do_POST(self):
            if self.path not in ("/join", "/poll") or self.headers.get("Host") != host:
                return send(self, 403, {"error": "Forbidden."})
            if self.headers.get("Origin", f"https://{host}") != f"https://{host}":
                return send(self, 403, {"error": "Forbidden."})
            connection = http.client.HTTPConnection("127.0.0.1", int(panel), timeout=12)
            try:
                self.connection.settimeout(4)
                connection.request("POST", "/_client" + self.path, read_body(self),
                                   {"X-Virtop-Bridge": bridge_key, "Cookie": self.headers.get("Cookie", "")})
                response = connection.getresponse()
                cookie = response.getheader("Set-Cookie")
                send(self, response.status, json.loads(response.read()), headers=(("Set-Cookie", cookie),) if cookie else ())
            except (OSError, ValueError, http.client.HTTPException):
                send(self, 400, {"error": "Request failed."})
            finally:
                connection.close()

    logging.basicConfig(level=logging.INFO)
    WebSocketProxy(Proxy, listen_host=address, listen_port=PORT, web=str(NOVNC), cert=pem,
                   ssl_only=True, ssl_options=ssl.OP_ALL | ssl.OP_NO_COMPRESSION,
                   file_only=True, token_plugin=TokenFile(tokens)).start_server()


class Display:
    def __init__(self, size, side, workspace):
        self.width, self.height = size
        self.side = side
        self.workspace = workspace
        self.lua = "eval <code>" in command("hyprctl", "--help", check=False)

    def geometry_matches(self, snapshot):
        tablet = next((item for item in snapshot if item["name"] == OUTPUT), None)
        others = [item for item in snapshot if item["name"] != OUTPUT and item.get("mirrorOf") in (None, "", "none")]
        if not tablet or not others:
            return False
        axis = "x" if self.side in ("right", "left") else "y"
        positive = self.side in ("right", "down")
        edges = []
        for other in others:
            width_axis = (axis == "x") != bool(other.get("transform", 0) % 2)
            extent = other["width" if width_axis else "height"] / other["scale"]
            edges.append(other[axis] + (round(extent) if positive else 0))
        wanted = max(edges) if positive else min(edges) - (self.width if axis == "x" else self.height)
        return (tablet["width"], tablet["height"], tablet["scale"]) == (self.width, self.height, 1) and abs(
            tablet[axis] - wanted) <= 1

    def apply_rule(self):
        mode = f"{self.width}x{self.height}@60"
        if self.lua:
            command("hyprctl", "eval", f"hl.monitor({{output='{OUTPUT}', mode='{mode}', "
                    f"position='auto-{self.side}', scale=1}})")
        else:
            command("hyprctl", "keyword", "monitor", f"{OUTPUT},{mode},auto-{self.side},1")

    def create(self):
        if self.lua:
            command("hyprctl", "eval", f"virtop_ws=hl.workspace_rule({{workspace='{self.workspace}', "
                    f"monitor='{OUTPUT}', default=true}})")
        self.apply_rule()
        command("hyprctl", "output", "create", "headless", OUTPUT, check=False)
        for _ in range(20):
            snapshot = monitors()
            tablet = next((item for item in snapshot if item["name"] == OUTPUT), None)
            if self.geometry_matches(snapshot):
                if tablet["activeWorkspace"]["id"] == self.workspace:
                    return
                self.focus_workspace(snapshot)
            elif tablet:
                self.apply_rule()
            time.sleep(.25)
        raise RuntimeError(f"Could not confirm {OUTPUT} geometry and workspace.")

    def focus_workspace(self, snapshot):
        if self.lua:
            command("hyprctl", "eval", "local prev=hl.get_active_monitor(); "
                    f"hl.dispatch(hl.dsp.focus({{monitor='{OUTPUT}'}})); "
                    f"hl.dispatch(hl.dsp.focus({{workspace='{self.workspace}'}})); "
                    "if prev then hl.dispatch(hl.dsp.focus({monitor=prev.name})) end")
        else:
            previous = next(item["name"] for item in snapshot if item["focused"])
            command("hyprctl", "dispatch", "focusmonitor", OUTPUT)
            command("hyprctl", "dispatch", "workspace", str(self.workspace))
            command("hyprctl", "dispatch", "focusmonitor", previous)

    @staticmethod
    def remove(lua):
        if any(item["name"] == OUTPUT for item in monitors()):
            command("hyprctl", "output", "remove", OUTPUT, check=False)
            for _ in range(12):
                if all(item["name"] != OUTPUT for item in monitors()):
                    break
                time.sleep(.15)
            else:
                raise RuntimeError(f"Could not remove {OUTPUT}.")
        if lua:
            command("hyprctl", "eval", "if virtop_ws then virtop_ws:set_enabled(false); virtop_ws=nil end; "
                    "if taptop_ws then taptop_ws:set_enabled(false); taptop_ws=nil end")


class Pairing:
    def __init__(self, app, workspace):
        self.app, self.workspace = app, workspace
        self.secret = secrets.token_urlsafe(32)
        self.bridge = secrets.token_urlsafe(32)
        self.started = time.monotonic()
        self.invite_deadline = 0
        self.seen = False
        self.requests = {}
        self.lock = threading.Lock()

    def expire(self):
        now = time.monotonic()
        self.requests = {key: item for key, item in self.requests.items()
                         if item["status"] == "active" or item["deadline"] > now}

    def refresh_invite(self):
        now = time.monotonic()
        if now >= self.invite_deadline:
            self.invite = secrets.token_urlsafe(24)
            self.url = f"https://{self.app.address}:{PORT}/#join={self.invite}"
            self.qr = command("qrencode", "-t", "SVG", "-o", "-", self.url).split("<svg", 1)[1]
            self.invite_deadline = now + 600

    def panel_state(self):
        self.refresh_invite()
        devices = [{field: item[field] for field in ("id", "status", "name", "width", "height", "orientation")}
                   for item in self.requests.values() if item["status"] in ("pending", "active")]
        return {"url": self.url, "qr": "<svg" + self.qr, "devices": devices,
                "networkHint": not self.seen and time.monotonic() - self.started >= 60}

    def tablet(self, path, data, device):
        item = self.requests.get(device)
        if path == "/_client/poll":
            if not item:
                return 200, {"status": "expired"}, ()
            reply = {"status": item["status"]}
            if item["status"] == "active":
                reply["url"] = item["url"]
            return 200, reply, ()
        if item and item["status"] in ("pending", "active"):
            return 200, {"status": item["status"]}, ()
        if time.monotonic() >= self.invite_deadline or not same_secret(str(data.get("invite", "")), self.invite):
            return 403, {"status": "expired"}, ()
        self.seen = True
        if any(item["status"] in ("pending", "active") for item in self.requests.values()):
            return 409, {"status": "busy"}, ()
        ratio = float(data.get("dpr", 1))
        width, height = (max(320, min(4096, round(float(data[field]) * ratio))) for field in ("width", "height"))
        device = secrets.token_urlsafe(32)
        self.requests[device] = dict(id=secrets.token_urlsafe(12), status="pending", width=width, height=height,
                                     name=str(data.get("name", "Tablet browser"))[:180],
                                     orientation=str(data.get("orientation", ""))[:32],
                                     deadline=time.monotonic() + 180)
        cookie = f"virtop_device={device}; Secure; HttpOnly; SameSite=Strict; Path=/"
        return 200, {"status": "pending"}, (("Set-Cookie", cookie),)

    def change(self, path, data):
        if path == "/api/stop":
            self.app.done.set()
            return {}
        entry = next(((key, item) for key, item in self.requests.items() if item["id"] == data.get("id")), None)
        if not entry:
            raise ValueError("This device request has expired.")
        device, item = entry
        if path == "/api/deny" and item["status"] == "pending":
            item["status"] = "denied"
        elif path == "/api/disconnect" and item["status"] == "active":
            self.app.close_display()
            item["status"], item["deadline"] = "disconnected", time.monotonic() + 180
        elif path == "/api/allow" and item["status"] == "pending":
            size = display_size(f"{data.get('width')}x{data.get('height')}")
            side = data.get("position")
            if side not in SIDES:
                raise ValueError("Choose a valid position.")
            occupied = {ws["id"] for ws in json.loads(command("hyprctl", "workspaces", "-j"))}
            workspace = next((ws for ws in range(self.workspace, 1000000) if ws not in occupied), None)
            if workspace is None:
                raise ValueError("No dedicated workspace is available.")
            try:
                self.app.open_display(Display(size, side, workspace))
                token = secrets.token_urlsafe(32)
                item["url"] = self.app.stream(token)
                atomic_write(self.app.runtime / "stream.json", json.dumps([token, device]))
            except Exception:
                self.app.close_display()
                raise
            item.update(status="active", width=size[0], height=size[1])
        else:
            raise ValueError("This action is unavailable for the device.")
        return {}


def panel_server(pairing):
    class PanelHTTP(ThreadingHTTPServer):
        daemon_threads = False

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def log_message(self, *_):
            pass

        def dispatch(self, post):
            host = f"127.0.0.1:{self.server.server_port}"
            origin = self.headers.get("Origin")
            if self.headers.get("Host") != host or origin not in (None, f"http://{host}"):
                return send(self, 403, {"error": "Forbidden."})
            if not post and self.path == "/":
                return send(self, 200, (ROOT / "panel.html").read_bytes(), "text/html; charset=utf-8")
            client = self.path in ("/_client/join", "/_client/poll")
            if client:
                authorized = post and same_secret(self.headers.get("X-Virtop-Bridge", ""), pairing.bridge)
            else:
                authorized = same_secret(self.headers.get("Authorization", ""), "Bearer " + pairing.secret)
                authorized = authorized and (not post or origin == f"http://{host}")
            if not authorized:
                return send(self, 403, {"error": "Forbidden."})
            try:
                data = json.loads(read_body(self)) if post else {}
                if not isinstance(data, dict):
                    raise ValueError("Expected an object.")
                with pairing.lock:
                    pairing.expire()
                    if client:
                        status, result, headers = pairing.tablet(self.path, data, device_cookie(self.headers))
                    elif post:
                        status, result, headers = 200, pairing.change(self.path, data), ()
                    elif self.path == "/api/state":
                        status, result, headers = 200, pairing.panel_state(), ()
                    else:
                        status, result, headers = 404, {"error": "Page not found."}, ()
                send(self, status, result, headers=headers)
            except (ValueError, KeyError, TypeError, OverflowError) as error:
                send(self, 400, {"error": str(error)})
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                send(self, 500, {"error": str(error)})

        def do_GET(self):
            self.dispatch(False)

        def do_POST(self):
            self.dispatch(True)

    return PanelHTTP(("127.0.0.1", 0), Handler)


class Virtop:
    def __init__(self):
        self.state = state_directory()
        self.runtime = Path(os.environ["XDG_RUNTIME_DIR"]) / self.state.name
        self.runtime.mkdir(mode=0o700, exist_ok=True)
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.record_path = self.runtime / "session.json"
        self.tokens = self.runtime / "tokens"
        self.pem = self.state / "tls.pem"
        self.done = threading.Event()
        self.processes = {}
        self.record = {}

    def read_record(self):
        if self.record_path.exists():
            return json.loads(self.record_path.read_text())
        return {}

    def save_record(self):
        atomic_write(self.record_path, json.dumps(self.record))

    def locked(self, stack):
        lock = stack.enter_context((self.state / "m0.lock").open("a"))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Another virtop or M0 session is running.") from error

    def certificate(self, address):
        if self.pem.exists():
            return
        with tempfile.TemporaryDirectory(dir=self.state) as directory:
            cert, key = Path(directory) / "cert", Path(directory) / "key"
            command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                    "-subj", "/CN=virtop", "-addext", f"subjectAltName=IP:{address}",
                    "-keyout", str(key), "-out", str(cert))
            atomic_write(self.pem, cert.read_text() + key.read_text())

    def spawn(self, name, args):
        with (self.runtime / f"{name}.log").open("w") as log:
            process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self.processes[name] = process
        self.record[name] = identity(process.pid)
        self.save_record()

    def wait_ready(self, name, check):
        for _ in range(40):
            self.check_process(name)
            if check():
                return
            if self.done.wait(.1):
                raise RuntimeError("Startup interrupted.")
        raise RuntimeError(f"{name} did not become ready. See {self.runtime / (name + '.log')}.")

    def check_process(self, name):
        if self.processes[name].poll() is not None:
            raise RuntimeError(f"{name} stopped. See {self.runtime / (name + '.log')}.")

    def open_proxy(self, panel, bridge):
        atomic_write(self.tokens, "")
        auth_file = self.runtime / "bridge.key"
        atomic_write(auth_file, bridge)
        self.spawn("websockify", [sys.executable, __file__, "_proxy", self.address, str(self.pem),
                   str(self.tokens), str(panel), str(auth_file)])
        self.wait_ready("websockify", self.https_ready)

    def https_ready(self):
        context = ssl.create_default_context(cafile=self.pem)
        context.check_hostname = False
        connection = http.client.HTTPSConnection(self.address, PORT, timeout=.5, context=context)
        try:
            connection.request("HEAD", "/vnc.html")
            return connection.getresponse().status == 200
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()

    def open_display(self, display):
        if any(item["name"] == OUTPUT for item in monitors()):
            raise RuntimeError(f"{OUTPUT} already exists.")
        if any(item["id"] == display.workspace for item in json.loads(command("hyprctl", "workspaces", "-j"))):
            raise RuntimeError(f"Workspace {display.workspace} is already in use.")
        self.record["output"] = {"lua": display.lua}
        self.save_record()
        display.create()
        self.control = self.runtime / "wayvnc.sock"
        self.control.unlink(missing_ok=True)
        self.spawn("wayvnc", ["wayvnc", "--config=/dev/null", "--disable-input", "--disable-resizing",
                   "--render-cursor", "--max-fps=30", f"--output={OUTPUT}",
                   f"--socket={self.control}", f"127.0.0.1:{VNC_PORT}"])
        self.wait_ready("wayvnc", lambda: self.control.exists() and subprocess.run(
            ["wayvncctl", f"--socket={self.control}", "version"], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=1).returncode == 0)
        self.display = display

    def stream(self, token):
        atomic_write(self.tokens, f"{token}: 127.0.0.1:{VNC_PORT}\n")
        return "/vnc.html#" + urlencode(dict(autoconnect="true", view_only="true", resize="scale",
                                            quality=9, reconnect="true", path=f"websockify?token={token}"))

    def close_process(self, name):
        process = self.processes.pop(name, None)
        if process:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        else:
            terminate(self.record.get(name))
        self.record.pop(name, None)

    def close_display(self):
        (self.runtime / "stream.json").unlink(missing_ok=True)
        atomic_write(self.tokens, "")
        self.close_process("wayvnc")
        if self.record.get("output") is not None:
            Display.remove(self.record["output"]["lua"])
            self.record.pop("output")
        self.display = None
        (self.runtime / "wayvnc.sock").unlink(missing_ok=True)
        self.save_record()

    def close(self):
        if not self.record:
            return
        try:
            self.close_display()
        finally:
            self.close_process("websockify")
            for name in ("tokens", "bridge.key"):
                (self.runtime / name).unlink(missing_ok=True)
        self.record_path.unlink(missing_ok=True)

    def start(self, args):
        with contextlib.ExitStack() as stack:
            self.locked(stack)
            self.record = self.read_record()
            self.close()
            _, address = lan()
            self.address = str(address.ip)
            if not (NOVNC / "vnc.html").is_file():
                raise RuntimeError(f"Missing noVNC at {NOVNC}.")
            self.certificate(self.address)
            self.record = {"controller": identity(os.getpid()), "address": self.address}
            self.save_record()
            for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(signum, lambda *_: self.done.set())
            try:
                self.run(args)
            finally:
                self.close()

    def run(self, args):
        self.display = None
        pairing = Pairing(self, args.workspace)
        with panel_server(pairing) as server:
            self.open_proxy(server.server_port, pairing.bridge)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                last_link = None
                while not self.done.is_set():
                    with pairing.lock:
                        self.check_process("websockify")
                        pairing.refresh_invite()
                        if pairing.url != last_link:
                            qr = command("qrencode", "-t", "ANSIUTF8", pairing.url)
                            print(f"Scan with your tablet\n{qr}\nTablet link: {pairing.url}\n"
                                  f"Open http://127.0.0.1:{server.server_port}/#{pairing.secret}"
                                  " on this PC to approve.\nPress Ctrl+C to stop.", flush=True)
                            last_link = pairing.url
                        if self.display:
                            self.check_process("wayvnc")
                            if not self.display.geometry_matches(monitors()):
                                self.display.apply_rule()
                    self.done.wait(2)
            finally:
                server.shutdown()
                thread.join()

    def status(self):
        record = self.read_record()
        if alive(record.get("controller")):
            print(f"Running at https://{record['address']}:{PORT}")
        elif record:
            print("Stopped with recorded resources. Run cleanup.")
        else:
            print("Stopped.")

    def stop(self):
        record = self.read_record()
        if alive(record.get("controller")):
            os.kill(record["controller"]["pid"], signal.SIGTERM)
            for _ in range(200):
                if not alive(record["controller"]):
                    break
                time.sleep(.05)
            else:
                raise RuntimeError("The controller did not stop.")
        self.cleanup()

    def cleanup(self):
        with contextlib.ExitStack() as stack:
            self.locked(stack)
            self.record = self.read_record()
            self.close()


def main():
    if sys.argv[1:2] == ["_proxy"]:
        serve_proxy(*sys.argv[2:])
        return
    if sys.argv[1:] == ["_state"]:
        print(state_directory())
        return
    if sys.argv[1:] == ["_certificate"]:
        app = Virtop()
        with contextlib.ExitStack() as stack:
            app.locked(stack)
            app.certificate(str(lan()[1].ip))
        print(f"TLS certificate and key: {app.pem}")
        return
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("start", help="Start Virtop and show the QR code and control panel link.")
    start.add_argument("--workspace", type=int, default=901)
    actions.add_parser("status", help="Check if Virtop is running.")
    actions.add_parser("stop", help="Stop Virtop and remove its display.")
    actions.add_parser("cleanup", help="Remove resources left behind after a crash.")
    actions.add_parser("network", help="Show the selected LAN interface, IP and subnet.")
    actions.add_parser("setup", help="Install dependencies and configure Virtop.")
    args = parser.parse_args()
    if args.action == "network":
        interface, address = lan()
        print(interface, address, address.network)
    elif args.action == "setup":
        os.execv(ROOT / "setup.sh", ["setup.sh"])
    elif args.action == "start":
        if not 100 <= args.workspace <= 999999:
            parser.error("--workspace must be between 100 and 999999")
        Virtop().start(args)
    else:
        getattr(Virtop(), args.action)()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(f"virtop: {error}", file=sys.stderr)
        sys.exit(1)
