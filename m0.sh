#!/usr/bin/env bash
# One foreground session for testing the browser-to-monitor path.
set -euo pipefail
umask 077

die() { echo "tabscreen: $*" >&2; exit 1; }
root=$(cd -- "$(dirname -- "$0")" && pwd)
port=8443
rfb=5901
ws=${TABSCREEN_WORKSPACE:-901}
mode=${TABSCREEN_MODE:-1920x1080}
webroot=/usr/share/webapps/novnc
[[ ${1:-start} == start || ${1:-} == network ]] || die "Usage: $0 [network|start]"
[[ $ws =~ ^[1-9][0-9]{2,5}$ ]] || die "Choose a workspace from 100 to 999999"
[[ $mode =~ ^[1-9][0-9]{2,3}x[1-9][0-9]{2,3}$ ]] || die "Expected WIDTHxHEIGHT"

iface=${TABSCREEN_IFACE:-}
if [[ -z $iface ]]; then
    routes=$(ip -j -4 route show default) || die "Cannot read routes. Run on the host desktop."
    iface=$(jq -er '
        [.[] | select(.dev and (.dev | test("^(lo$|docker|veth|virbr|br-|tun|tap|wg|tailscale|zt|vpn|ppp|mullvad|proton)") | not))]
        | sort_by(.metric // 0) | group_by(.metric // 0) | first | map(.dev) | unique
        | select(length == 1) | first' <<<"$routes") || die "Set TABSCREEN_IFACE to your LAN interface."
fi
cidr=$(ip -j -4 addr show dev "$iface" | jq -er '
    [.[].addr_info[] | select(.scope == "global") | "\(.local)/\(.prefixlen)"]
    | select(length == 1) | first') || die "Expected one LAN IPv4 address on $iface"
lan=${cidr%/*}
subnet=$(python3 -c 'import ipaddress,sys; print(ipaddress.IPv4Interface(sys.argv[1]).network)' "$cidr")
if [[ ${1:-} == network ]]; then
    echo "LAN: $iface ($cidr), network $subnet"
    echo "Review UFW status and the scoped rule on the host:"
    echo "sudo ufw status verbose"
    printf 'sudo ufw allow in on %q from %q to %q port %s proto tcp\n' "$iface" "$subnet" "$lan" "$port"
    exit
fi

monitors() { hyprctl monitors -j | jq -ce 'select(type == "array" and length > 0)'; }
before=$(monitors) || die "Cannot read monitors. Run inside the Hyprland session."
jq -e 'all(.[]; .name != "TAB-1")' <<<"$before" >/dev/null || die "TAB-1 is already in use."
hyprctl workspaces -j | jq -e --argjson ws "$ws" 'all(.[]; .id != $ws)' >/dev/null ||
    die "Workspace $ws is in use or unreadable. Choose another TABSCREEN_WORKSPACE."
[[ -r $webroot/vnc.html ]] || die "Missing $webroot/vnc.html"

state=${XDG_STATE_HOME:-$HOME/.local/state}/tabscreen
mkdir -p -- "$state"
exec 9>"$state/m0.lock"
flock -n 9 || die "M0 is already running."
run=$(mktemp -d "${XDG_RUNTIME_DIR:?Run inside the desktop session}/tabscreen-m0.XXXXXX")
vpid='' proxy='' created=false lua=false
cleanup() {
    trap - EXIT
    trap '' INT TERM HUP
    set +e
    : > "$run/tokens"
    # Stop the backend first so active proxy workers receive EOF.
    for pid in "$vpid" "$proxy"; do
        if [[ -n $pid ]]; then kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; fi
    done
    if $created; then
        hyprctl output remove TAB-1 >/dev/null
        monitors | jq -e 'all(.[]; .name != "TAB-1")' >/dev/null || echo "Check TAB-1 removal with hyprctl monitors -j." >&2
    fi
    if $lua; then
        hyprctl eval 'if tabscreen_m0_ws then tabscreen_m0_ws:set_enabled(false); tabscreen_m0_ws=nil end' >/dev/null
    fi
    rm -rf -- "$run"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

pem=$state/tls.pem
if [[ ! -e $pem ]]; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj /CN=tabscreen \
        -addext "subjectAltName=IP:$lan" -keyout "$run/key" -out "$run/cert" 2>/dev/null
    tmp=$(mktemp "$state/.pem.XXXXXX")
    cat "$run/cert" "$run/key" > "$tmp"
    mv -- "$tmp" "$pem"
fi

# Some hyprctl releases print valid help with exit status 1.
help=$(hyprctl --help 2>&1 || :)
if [[ $help == *'eval <code>'* ]]; then lua=true; fi
monitor_rule() {
    if $lua; then
        hyprctl eval "hl.monitor({output='TAB-1', mode='${mode}@60', position='auto-right', scale=1})"
    else
        hyprctl keyword monitor "TAB-1,${mode}@60,auto-right,1"
    fi
}
correct_geometry() {
    jq -e --arg mode "$mode" '
        def logical_width: (if (.transform % 2) == 1 then .height else .width end) / .scale | round;
        (map(select(.name != "TAB-1") | .x + logical_width) | max) as $edge
        | any(.[]; .name == "TAB-1" and "\(.width)x\(.height)" == $mode
            and .scale == 1 and ((.x - $edge) | fabs) <= 1)' >/dev/null
}
ensure_workspace() {
    if jq -e --argjson ws "$ws" 'any(.[]; .name=="TAB-1" and .activeWorkspace.id==$ws)' <<<"$1" >/dev/null; then return; fi
    if $lua; then
        hyprctl eval "local prev=hl.get_active_monitor(); hl.dispatch(hl.dsp.focus({monitor='TAB-1'})); hl.dispatch(hl.dsp.focus({workspace='$ws'})); if prev then hl.dispatch(hl.dsp.focus({monitor=prev.name})) end" >/dev/null
    else
        local prev
        prev=$(jq -er '.[] | select(.focused) | .name' <<<"$1")
        hyprctl dispatch focusmonitor TAB-1 >/dev/null
        hyprctl dispatch workspace "$ws" >/dev/null
        hyprctl dispatch focusmonitor "$prev" >/dev/null
    fi
}
if $lua; then
    hyprctl eval "tabscreen_m0_ws=hl.workspace_rule({workspace='$ws', monitor='TAB-1', default=true})" >/dev/null
fi
monitor_rule >/dev/null
created=true
hyprctl output create headless TAB-1 || :
for ((i=0; i<20; i++)); do
    snapshot=$(monitors)
    if jq -e 'any(.[]; .name=="TAB-1")' <<<"$snapshot" >/dev/null; then
        if correct_geometry <<<"$snapshot"; then
            ensure_workspace "$snapshot"
            snapshot=$(monitors)
            if jq -e --argjson ws "$ws" 'any(.[]; .name=="TAB-1" and .activeWorkspace.id==$ws)' <<<"$snapshot" >/dev/null; then break; fi
        else
            monitor_rule >/dev/null
        fi
    fi
    sleep .25
done
((i < 20)) || die "Could not confirm TAB-1 ($mode, auto-right, workspace $ws)."

token=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
printf '%s: 127.0.0.1:%s\n' "$token" "$rfb" > "$run/tokens"
wayvnc --config=/dev/null --disable-input --disable-resizing --render-cursor --max-fps=30 \
    --output=TAB-1 --socket="$run/control" "127.0.0.1:$rfb" 9>&- &
vpid=$!
for ((i=0; i<30; i++)); do
    kill -0 "$vpid" 2>/dev/null || die "wayvnc stopped."
    if ss -H -4 -lntp "sport = :$rfb" | awk -v p="pid=$vpid," -v addr="127.0.0.1:$rfb" \
            '$4 == addr && index($0,p) {found=1} END {exit !found}' &&
            wayvncctl --socket="$run/control" version >/dev/null 2>&1; then break; fi
    sleep .1
done
((i < 30)) || die "Could not confirm the wayvnc loopback listener."
websockify --ssl-only --cert="$pem" --web="$webroot" --file-only \
    --token-plugin=TokenFile --token-source="$run/tokens" "$lan:$port" >"$run/proxy.log" 2>&1 9>&- &
proxy=$!
for ((i=0; i<40; i++)); do
    if ! kill -0 "$proxy" 2>/dev/null; then cat "$run/proxy.log" >&2; die "websockify stopped."; fi
    if curl --noproxy '*' -kfsS --max-time 1 -o /dev/null "https://$lan:$port/vnc.html" 2>/dev/null; then break; fi
    sleep .1
done
if ((i == 40)); then cat "$run/proxy.log" >&2; die "noVNC did not answer over HTTPS."; fi
python3 "$root/tests/probe.py" "$lan" "$port" "$pem" "$run/tokens"

url="https://$lan:$port/vnc.html#autoconnect=true&view_only=true&resize=scale&quality=9&reconnect=true&path=websockify%3Ftoken%3D$token"
printf '%s' "$url" | qrencode -t SVG -o "$run/join.svg"
printf '%s' "$url" | qrencode -t ANSIUTF8
printf '\n%s\nQR image: %s/join.svg\nMove a window to TAB-1. Ctrl+C stops the session.\n' "$url" "$run"
# After ten minutes, reject new handshakes while the existing stream continues.
deadline=$((SECONDS + 600))
while kill -0 "$vpid" "$proxy" 2>/dev/null; do
    sleep 2
    if ((SECONDS >= deadline)) && [[ -s $run/tokens ]]; then : > "$run/tokens"; fi
    snapshot=$(monitors)
    jq -e 'any(.[]; .name=="TAB-1")' <<<"$snapshot" >/dev/null || die "TAB-1 disappeared."
    if ! correct_geometry <<<"$snapshot"; then
        monitor_rule >/dev/null
        sleep .25
        monitors | correct_geometry || die "Could not restore TAB-1 geometry."
    fi
done
die "A streaming process exited."
