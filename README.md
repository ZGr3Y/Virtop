# taptop

Use a tablet browser as a view-only extended display for Hyprland over the LAN.
M2 supports one headless output with wayvnc, websockify and noVNC. The PC
approves the device and chooses its display size and position.

## Try M2 on the MatePad

1. Apply the firewall rule with `./firewall.sh` if you have switched networks.
   Run `./taptop.py start` in the Hyprland terminal.
2. Scan the QR code in the terminal with the tablet and accept the self-signed
   certificate. The terminal prints the tablet link below the code.
3. Open the full `http://127.0.0.1:…` address printed by taptop in the PC
   browser. The panel also shows the QR. Review the detected size, choose
   **Left** and click **Allow**.
4. Move a window over the left edge of the laptop display. Check the image,
   the cursor and input blocking. Put the tablet to sleep, then wake it and
   check that it resumes the stream without a new approval.
5. Click **Disconnect** to remove the display. Scan again and use **Decline**
   to check that the tablet displays the result and no monitor is created.
   Use **Stop all** or press Ctrl+C in the terminal to exit.

The invitation rotates every ten minutes. Unapproved requests expire after
three minutes. The browser's stream token and HTTPS cookie remain valid for
the approved session so noVNC can reconnect after standby. Disconnecting
revokes the token and stops the stream. The panel listens on a loopback port
selected at start, and its URL includes the session's control secret.

`./taptop.py status` reports whether the service is running.
`./taptop.py stop` stops it and `./taptop.py cleanup` removes its recorded
resources after a stopped run. `--workspace` sets the starting number for a
dedicated workspace (901 by default).

## Manual M0 fallback

1. In the laptop's Hyprland terminal, run `./firewall.sh`. With UFW active
   and incoming traffic denied by default, this allows TCP 8443 from the
   detected subnet on the selected interface and IP. Review the printed
   commands and confirm with `y`. After changing networks, run it again to
   replace the previous taptop rule. For ambiguous routes use
   `export TAPTOP_IFACE=wlo1`, substituting the actual interface. To inspect
   the detected network, run `./m0.sh network`.
2. Run `./m0.sh`. It places a 1920×1080 monitor named TAB-1 to the right,
   uses workspace 901, and prints a terminal QR, an SVG path and the HTTPS
   URL. For another size or workspace, run e.g.
   `TAPTOP_MODE=2200x1440 TAPTOP_WORKSPACE=902 ./m0.sh`.
   If the laptop's IP changes during a session, stop M0, run
   `./firewall.sh`, restart M0 and scan the new QR.
3. Scan the QR and accept the self-signed certificate. Drag a window across
   the laptop's right edge. Verify that it appears on the tablet, the pointer
   follows the laptop mouse, and tapping the window on the tablet has no effect.
4. Press Ctrl+C in the terminal. Verify TAB-1 disappears and the window
   returns to a laptop workspace. Record the browser version and any error
   visible on either screen. Use `./firewall.sh remove` to remove the managed
   firewall rule. If you added a taptop rule by hand before using the script,
   delete it once with `sudo ufw delete` followed by the original rule arguments.

The private M0 link accepts new connections for ten minutes. A connected viewer
can keep watching until the process stops. Anyone with the link and network
access can join during this manual test. M0 has no identity or consent page.
If the tablet cannot load the page, check the IP, Wi-Fi client isolation and UFW.
If noVNC loads but fails to connect, rescan a fresh link after restarting M0.

Dependencies are Bash, Hyprland, wayvnc, websockify, noVNC, qrencode, OpenSSL,
jq, Python 3, curl, iproute2 and flock. This Arch package of noVNC installs its
static files at `/usr/share/webapps/novnc`. All assets are served locally.
The per-user TLS certificate and key share one private PEM under
`${XDG_STATE_HOME:-~/.local/state}/taptop/`. Port 5901 is loopback-only.
Temporary tokens, logs and the QR live under `$XDG_RUNTIME_DIR` and are
removed on normal exit. The script only issues runtime Hyprland commands.

## Verification

`./tests/test-m0.sh` runs offline using PATH fakes for the compositor,
listeners, network tools and sudo. It also uses the installed TokenFile
validator, OpenSSL and qrencode. It requires ripgrep.
`./tests/test-taptop.sh` also exercises the Python request handlers, consent,
positioning, stream authorization, disconnection and the network hint.

M0 checks monitor geometry and workspace, the wayvnc listener,
HTTPS page availability and three live WebSocket handshakes. A valid token
must return the VNC server greeting. Missing and unknown tokens must fail.
M2 checks monitor geometry, workspace and backend readiness on approval.

Known caveats / to test: MatePad browser compatibility, visible cursor,
window placement after detaching, and behavior during lid close, idle,
lock and screensaver. Multi-device support and an orphan sweep are scheduled
for M3.
