#!/usr/bin/env bash
# Install Virtop dependencies and prepare a scoped firewall rule on Omarchy.
set -euo pipefail

die() { echo "virtop: $*" >&2; exit 1; }
root=$(cd -- "$(dirname -- "$0")" && pwd)
(( EUID != 0 )) || die "Run setup as your regular user."
command -v pacman >/dev/null || die "This setup targets Omarchy and Arch Linux."
command -v yay >/dev/null || die "Install yay, the AUR helper shipped with Omarchy, and retry."

confirm() {
    printf '%q' "$1"
    printf ' %q' "${@:2}"
    printf '\n'
    read -r -p "Run this command? [y/N] " answer || exit 1
    [[ $answer == y || $answer == Y ]] || exit 1
    "$@"
}

confirm sudo pacman -S --needed base-devel python iproute2 util-linux openssl qrencode wayvnc ufw curl jq
confirm yay -S --needed websockify novnc

wayvnc_help=$(wayvnc --help)
[[ $wayvnc_help == *--disable-input* ]] || die "wayvnc needs server-side input blocking."
[[ -r /usr/share/webapps/novnc/vnc.html ]] || die "Cannot find the Arch noVNC files."
python3 -c 'from websockify.websocketproxy import WebSocketProxy' || die "websockify could not be imported."
grep -Eq '^DEFAULT_INPUT_POLICY="?DROP"?$' /etc/default/ufw ||
    die "Set UFW's default incoming policy to deny before opening access to Virtop."

python3 "$root/virtop.py" _certificate
if ! grep -qi '^ENABLED=yes$' /etc/ufw/ufw.conf; then
    confirm sudo ufw enable
fi
if ! systemctl is-enabled --quiet ufw || ! systemctl is-active --quiet ufw; then
    confirm sudo systemctl enable --now ufw
fi
"$root/firewall.sh"
echo "Start Virtop with ./virtop.py start"
