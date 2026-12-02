# Virtop

Use a tablet or phone as a view-only extended display for Omarchy. Scan a QR
code in the device's browser, approve it on the PC, and move a window onto
the new monitor. The current preview supports one device.

## Set up on Omarchy

Fork this repository on GitHub, then run these commands on the other PC.
Replace `YOUR_GITHUB_USER` with the account that owns your fork.

```bash
git clone https://github.com/YOUR_GITHUB_USER/Virtop.git
cd Virtop
./setup.sh
```

Run setup from your Hyprland terminal as your regular user. It shows the
command before installing packages or changing the firewall and waits for
confirmation. It installs the Arch packages with `pacman` and uses Omarchy's
`yay` for noVNC and websockify from the AUR. It creates a private self-signed
certificate and configures a UFW rule for TCP 8443 limited to the selected LAN
interface, local IPv4 address and subnet. Package installation requires
internet access. Virtop streams directly over the local network once running.

Setup expects UFW's default incoming policy to deny traffic, as on Omarchy's
default install. On a PC with custom firewall rules, check for existing rules
that give TCP 8443 broader access. `./virtop.py setup` runs the same setup.

## Connect a tablet

1. Run `./virtop.py start` on the PC.
2. Scan the terminal QR with the tablet. Accept the self-signed certificate
   when prompted. If the camera cannot read the QR, open the tablet URL
   printed under it.
3. On the PC, open the full `http://127.0.0.1:…` link printed in the terminal,
   including the fragment after `#`. Review the detected display size, choose
   where to place the monitor and select **Allow**. The tablet opens the
   noVNC viewer automatically.
4. Move a window past the chosen edge of your PC display. Use the PC mouse and
   keyboard to work on that window. Virtop blocks input from the tablet.
5. Use **Disconnect** in the panel to remove the virtual display. Press Ctrl+C
   in the terminal or select **Stop Virtop** to end the service.

When changing networks, stop Virtop, run `./firewall.sh` to replace the saved
rule, then start Virtop and scan the new QR. If Ethernet and Wi-Fi offer
ambiguous routes, set `VIRTOP_IFACE` to the LAN interface before running both
scripts. For example, `export VIRTOP_IFACE=wlo1` selects `wlo1`.

## Commands

| Command | Use |
| --- | --- |
| `./setup.sh` | Install dependencies and set up this PC. |
| `./virtop.py start` | Show the QR and start accepting requests. |
| `./virtop.py status` | Check whether Virtop is running. |
| `./virtop.py stop` | Stop Virtop from another terminal. |
| `./virtop.py cleanup` | Remove resources recorded by a stopped or crashed run. |
| `./virtop.py network` | Show the selected network without changing the firewall. |
| `./firewall.sh` | Review and apply the scoped rule for the current network. |
| `./firewall.sh remove` | Review and remove the saved firewall rule. |

Use `./virtop.py start --workspace 950` to choose where Virtop starts looking
for an unused dedicated workspace. The default is 901.

## How it works

Virtop creates a headless output named `TAB-1` at runtime through Hyprland.
wayvnc captures it at up to 30 FPS and listens on loopback. websockify serves
the viewer over HTTPS and requires a stream token and the approved
browser's cookie. The PC control panel has its own secret and listens on
loopback. An invitation expires after ten minutes, and an unapproved request
expires after three. The approved browser can reconnect after standby until
you disconnect it.

Fresh installs store the TLS certificate and firewall record under
`${XDG_STATE_HOME:-~/.local/state}/virtop/`. Existing installations under
the previous project name continue using their saved certificate and rule.
Virtop applies monitor rules at runtime through `hyprctl`. Its scripts do
not edit Hyprland configuration files.

## Troubleshooting

- If the tablet times out before a certificate prompt, check that it can
  reach the network reported by `./virtop.py network`. Some university and
  guest Wi-Fi networks block communication between devices. A different LAN
  or a phone hotspot can help if it allows clients to reach one another.
- If the PC panel says its link is incomplete, reopen the full address
  from the active terminal. The token after `#` changes on restart.
- If the tablet displays noVNC but the stream does not open, check the
  terminal and the logs under `$XDG_RUNTIME_DIR/virtop/`.
- Use `./m0.sh` for a manual streaming test on a network you trust. It creates
  the display immediately and treats possession of a short-lived link as
  authorization for that test.

The local baseline is Omarchy 4.5, Hyprland 0.56, wayvnc 0.10.2,
websockify 0.13 and noVNC 1.7. Multiple simultaneous displays are outside this
preview. Lid close, PC idle, lock and screensaver behavior still need testing.

## Development checks

With the dependencies installed, run `./tests/test-virtop.sh` using
`ripgrep`. It exercises the CLI, network selection, firewall command
generation, pairing, token validation and display cleanup. The test scripts
use simulated tools for system changes. A real setup and browser check on
the target Omarchy machine is the final verification.

MIT license. See [LICENSE](LICENSE).
