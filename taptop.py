#!/usr/bin/env python3
"""Run a view-only headless Hyprland display on the local network."""

import argparse
import contextlib
import fcntl
import http.client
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
    interface = os.environ.get("TAPTOP_IFACE")
    if not interface:
        routes = [route for route in json.loads(command("ip", "-j", "-4", "route", "show", "default"))
                  if route.get("dev") and not re.match(
                      r"^(lo$|docker|veth|virbr|br-|tun|tap|wg|tailscale|zt|vpn|ppp|mullvad|proton)", route["dev"])]
        best = min((route.get("metric", 0) for route in routes), default=None)
        names = {route["dev"] for route in routes if route.get("metric", 0) == best}
        if len(names) != 1:
            raise RuntimeError("Set TAPTOP_IFACE to your LAN interface.")
        interface, = names
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}", interface):
        raise RuntimeError("Invalid LAN interface name.")
    links = json.loads(command("ip", "-j", "-4", "addr", "show", "dev", interface))
    addresses = [ipaddress.IPv4Interface(f'{info["local"]}/{info["prefixlen"]}')
                 for link in links for info in link["addr_info"] if info["scope"] == "global"]
    if len(addresses) != 1 or not addresses[0].network.prefixlen:
        raise RuntimeError(f"Expected one LAN IPv4 address with a subnet on {interface}.")
    return interface, addresses[0]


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
            command("hyprctl", "eval", f"taptop_ws=hl.workspace_rule({{workspace='{self.workspace}', "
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
            command("hyprctl", "eval", "if taptop_ws then taptop_ws:set_enabled(false); taptop_ws=nil end")


class Taptop:
    def __init__(self):
        self.runtime = Path(os.environ["XDG_RUNTIME_DIR"]) / "taptop"
        self.state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "taptop"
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
            raise RuntimeError("Another taptop or M0 session is running.") from error

    def certificate(self, address):
        if self.pem.exists():
            return
        with tempfile.TemporaryDirectory(dir=self.state) as directory:
            cert, key = Path(directory) / "cert", Path(directory) / "key"
            command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                    "-subj", "/CN=taptop", "-addext", f"subjectAltName=IP:{address}",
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

    def open_proxy(self):
        atomic_write(self.tokens, "")
        self.spawn("websockify", ["websockify", "--ssl-only", f"--cert={self.pem}",
                   f"--web={NOVNC}", "--file-only", "--token-plugin=TokenFile",
                   f"--token-source={self.tokens}", f"{self.address}:{PORT}"])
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

    def close(self):
        if not self.record:
            return
        atomic_write(self.tokens, "")
        for name in ("wayvnc", "websockify"):
            if name in self.processes:
                process = self.processes.pop(name)
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            else:
                terminate(self.record.get(name))
        if self.record.get("output") is not None:
            Display.remove(self.record["output"]["lua"])
        self.tokens.unlink(missing_ok=True)
        (self.runtime / "wayvnc.sock").unlink(missing_ok=True)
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
        self.open_display(Display(args.size, args.position, args.workspace))
        self.open_proxy()
        url = f"https://{self.address}:{PORT}" + self.stream(secrets.token_urlsafe(32))
        print(f"{url}\nMove a window to {OUTPUT}. Press Ctrl+C to stop.", flush=True)
        deadline = time.monotonic() + 600
        while not self.done.wait(2):
            self.check_process("websockify")
            self.check_process("wayvnc")
            if time.monotonic() >= deadline and self.tokens.stat().st_size:
                atomic_write(self.tokens, "")
            if not self.display.geometry_matches(monitors()):
                self.display.apply_rule()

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
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("start")
    start.add_argument("--size", type=display_size, default="1920x1080")
    start.add_argument("--position", choices=SIDES, default="right")
    start.add_argument("--workspace", type=int, default=901)
    for name in ("stop", "status", "cleanup", "network"):
        actions.add_parser(name)
    args = parser.parse_args()
    if args.action == "network":
        interface, address = lan()
        print(interface, address, address.network)
    elif args.action == "start":
        if not 100 <= args.workspace <= 999999:
            parser.error("--workspace must be between 100 and 999999")
        Taptop().start(args)
    else:
        getattr(Taptop(), args.action)()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(f"taptop: {error}", file=sys.stderr)
        sys.exit(1)
