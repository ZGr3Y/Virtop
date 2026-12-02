# taptop

Use a tablet browser as a view-only extended display for Hyprland over the LAN.
M0 is a foreground test of one headless output with wayvnc, websockify and
noVNC. Starting it on the PC and giving the tablet the private link authorizes
this test stream. The per-device consent panel comes in M2.

## Try M0 on the MatePad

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

The launch checks monitor geometry and workspace, the wayvnc listener,
HTTPS page availability and three live WebSocket handshakes. A valid token
must return the VNC server greeting. Missing and unknown tokens must fail.
A passing launch still needs a visual check on the tablet.

Known caveats / to test: MatePad browser compatibility, visible cursor,
window placement after detaching, and behavior during lid close, idle,
lock and screensaver. SIGKILL recovery and persistent consent across long
standby periods are scheduled for later milestones.

## Python CLI preview

Run `./taptop.py start` after applying the firewall rule. It prints a private
URL for a single view-only display. Set its geometry with `--size` and
`--position`. Use `./taptop.py status` or `./taptop.py stop` from another
terminal and `./taptop.py cleanup` for resources recorded by a stopped run.
`./tests/test-taptop.sh` exercises the CLI with the same simulated tools.
