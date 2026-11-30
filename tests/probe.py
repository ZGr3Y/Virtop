"""Check the actual TLS/WebSocket listener before advertising its URL."""

import base64
import secrets
import socket
import ssl
import sys
from http.client import RemoteDisconnected, parse_headers
from pathlib import Path


def probe(host, port, context, path, *, allowed):
    key = base64.b64encode(secrets.token_bytes(16)).decode()
    request = (
        f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
        f"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: binary\r\n\r\n"
    )
    with socket.create_connection((host, port), timeout=4) as tcp:
        with context.wrap_socket(tcp, server_hostname=host) as tls, tls.makefile("rb") as reply:
            tls.sendall(request.encode("ascii"))
            try:
                status = reply.readline(1024).split()
            except (ConnectionResetError, RemoteDisconnected):
                status = []
            if not allowed:
                if not status or (len(status) >= 2 and status[1] in (b"400", b"401", b"403", b"404")):
                    return
                raise RuntimeError("Proxy did not reject an unauthorized handshake")
            if len(status) < 2 or status[1] != b"101":
                raise RuntimeError("Expected a WebSocket upgrade for the valid token")
            parse_headers(reply)
            # TCP may deliver the 12-byte greeting to the proxy in several reads.
            greeting = bytearray()
            while len(greeting) < 12:
                header = reply.read(2)
                if len(header) != 2 or header[0] != 0x82 or not 1 <= header[1] <= 12 - len(greeting):
                    break
                payload = reply.read(header[1])
                if len(payload) != header[1]:
                    break
                greeting.extend(payload)
            if len(greeting) != 12 or not greeting.startswith(b"RFB 003.") or not greeting.endswith(b"\n"):
                raise RuntimeError("No VNC protocol greeting from the approved backend")


def main():
    host, port, pem, tokens = sys.argv[1:]
    context = ssl.create_default_context(cafile=pem)
    # Pin trust to the persistent local certificate, even after a DHCP IP change.
    context.check_hostname = False
    token = Path(tokens).read_text().partition(":")[0]
    probe(host, int(port), context, "/websockify", allowed=False)
    probe(host, int(port), context, "/websockify?token=invalid", allowed=False)
    probe(host, int(port), context, f"/websockify?token={token}", allowed=True)
    print("Verified WSS: missing and invalid tokens rejected, valid token received RFB.")


if __name__ == "__main__":
    main()
