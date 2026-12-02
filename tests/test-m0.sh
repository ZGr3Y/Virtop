#!/usr/bin/env bash
# Run the foreground controller against disposable PATH fakes.
set -euo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
export fixture
fixture=$(mktemp -d)
controller=''
cleanup() {
    if [[ -n $controller ]]; then kill "$controller" 2>/dev/null || :; wait "$controller" 2>/dev/null || :; fi
    rm -rf -- "$fixture"
}
trap cleanup EXIT
cd "$fixture"
export XDG_RUNTIME_DIR="$fixture/run" XDG_STATE_HOME="$fixture/state"
unset VIRTOP_IFACE VIRTOP_MODE VIRTOP_WORKSPACE
mkdir -p bin run tests
cp "$repo"/{m0,lan,firewall,setup}.sh "$repo"/{virtop.py,hello.html,panel.html} .
export PATH="$fixture/bin:$PATH"

cat > bin/double <<'FAKE'
#!/usr/bin/env bash
set -eu
cd "$fixture"
name=${0##*/}
printf '%s %s\n' "$name" "$*" >> calls
case "$name" in
ip)
    if [[ $* == *"route show default" ]]; then
        echo '[{"dev":"docker0","metric":1},{"dev":"wlan0","metric":10}]'
    elif [[ $* == *"dev wlan0" ]]; then
        echo '[{"addr_info":[{"scope":"global","local":"192.0.2.33","prefixlen":27}]}]'
    else
        [[ $* == *"dev eno1" ]]
        echo '[{"addr_info":[{"scope":"global","local":"198.51.100.34","prefixlen":24}]}]'
    fi ;;
hyprctl)
    case "$*" in
    'monitors -j')
        laptop='{"name":"eDP-1","width":2256,"height":1504,"x":0,"y":0,"scale":1.25,"transform":0,"focused":true}'
        if [[ -e created ]]; then
            read -r width height side < geometry
            x=0 y=0
            case "$side" in
                right) x=1805 ;;
                left) x=$((-width)) ;;
                down) y=1203 ;;
                up) y=$((-height)) ;;
            esac
            [[ ! -e drift ]] || width=1024
            ws=901; [[ ! -e wrongws ]] || ws=2
            echo "[$laptop,{\"name\":\"TAB-1\",\"width\":$width,\"height\":$height,\"x\":$x,\"y\":$y,\"scale\":1,\"transform\":0,\"activeWorkspace\":{\"id\":$ws}}]"
        else echo "[$laptop]"; fi ;;
    'workspaces -j') echo '[]' ;;
    '--help') [[ -e legacy ]] && echo 'keyword' || echo 'eval <code>'; exit 1 ;;
    'output create headless TAB-1') touch created drift wrongws ;;
    'output remove TAB-1') rm created ;;
    eval*hl.monitor*|keyword\ monitor*)
        [[ $* =~ ([0-9]+)x([0-9]+)@60.*auto-(right|left|up|down) ]]
        printf '%s %s %s\n' "${BASH_REMATCH[@]:1}" > geometry
        rm -f drift ;;
    eval*hl.dsp.focus*|'dispatch workspace 901') rm -f wrongws ;;
    esac ;;
wayvnc|websockify)
    if [[ ${1:-} == --help ]]; then echo '--disable-input'; exit; fi
    echo "$$" > "$name.pid"
    for arg in "$@"; do
        if [[ $arg == --socket=* ]]; then touch "${arg#--socket=}"; fi
    done
    # Use exec so the recorded PID is the long-running process.
    exec sleep 90 ;;
ss)
    echo "LISTEN 0 1 127.0.0.1:5901 0.0.0.0:* users:((wayvnc,pid=$(cat wayvnc.pid),fd=6))" ;;
wayvncctl|curl) exit 0 ;;
sudo) [[ $1 == ufw || $1 == pacman || $1 == systemctl ]] ;;
pacman|yay) exit 0 ;;
systemctl) exit 1 ;;
grep)
    case "${*: -1}" in
        /etc/default/ufw) exit 0 ;;
        /etc/ufw/ufw.conf) exit 1 ;;
        *) exec /usr/bin/grep "$@" ;;
    esac ;;
esac
FAKE
chmod +x bin/double
for cmd in ip hyprctl wayvnc websockify ss wayvncctl curl sudo pacman yay systemctl grep; do ln -s double "bin/$cmd"; done

# Exercise websockify's installed token validation without any network listener.
cat > tests/probe.py <<'PY'
import sys
from pathlib import Path
from types import SimpleNamespace

from websockify.token_plugins import TokenFile
from websockify.websocketproxy import ProxyRequestHandler

host, port, pem, tokens = sys.argv[1:]
assert (host, port) == ("192.0.2.33", "8443")
token = Path(tokens).read_text().partition(":")[0]
assert len(token) >= 32
handler = object.__new__(ProxyRequestHandler)
handler.server = SimpleNamespace(token_plugin=TokenFile(tokens), EClose=ValueError)
handler.host_token = False
for path in ("/websockify", "/websockify?token=wrong"):
    handler.path = path
    try:
        handler.validate_connection()
    except ValueError:
        pass
    else:
        raise AssertionError("Allowed unauthorized request")
handler.path = "/websockify?token=" + token
handler.validate_connection()
assert (handler.server.target_host, handler.server.target_port) == ("127.0.0.1", "5901")
PY

./m0.sh network > wifi
VIRTOP_IFACE=eno1 ./m0.sh network > ethernet
rg -Fqx 'LAN: wlan0 (192.0.2.33/27), network 192.0.2.32/27' wifi
rg -Fqx 'LAN: eno1 (198.51.100.34/24), network 198.51.100.0/24' ethernet
if ./firewall.sh <<< n > rejected; then exit 1; fi
! rg -q '^sudo ' calls || exit 1
[[ ! -e state/virtop/firewall.rule ]]
./firewall.sh <<< y > allowed
wifi_rule='allow in on wlan0 from 192.0.2.32/27 to 192.0.2.33 port 8443 proto tcp comment virtop'
ethernet_rule='allow in on eno1 from 198.51.100.0/24 to 198.51.100.34 port 8443 proto tcp comment virtop'
rg -Fqx "  sudo ufw $wifi_rule" rejected
rg -Fqx "sudo ufw $wifi_rule" calls
: > calls
VIRTOP_IFACE=eno1 ./firewall.sh <<< y > switched
[[ $(rg '^sudo ' calls) == "sudo ufw delete $wifi_rule"$'\n'"sudo ufw $ethernet_rule" ]]
: > calls
VIRTOP_IFACE=eno1 ./firewall.sh <<< y > repeated
[[ $(rg '^sudo ' calls) == "sudo ufw $ethernet_rule" ]]
: > calls
./firewall.sh remove <<< y > removed
rg -Fqx "sudo ufw delete $ethernet_rule" calls
[[ ! -e state/virtop/firewall.rule ]]
for backend in lua legacy; do
    if [[ $backend == legacy ]]; then touch legacy; fi
    : > calls
    ./m0.sh > output 2> errors &
    controller=$!
    for ((i=0; i<100; i++)); do
        if ! kill -0 "$controller" 2>/dev/null; then cat errors >&2; exit 1; fi
        rg -q 'Ctrl\+C stops' output && break
        sleep .1
    done
    ((i < 100)) || { cat errors >&2; exit 1; }
    [[ -s $(echo run/*/join.svg) ]]
    rg -q 'wayvnc --config=/dev/null --disable-input --disable-resizing --render-cursor --max-fps=30 --output=TAB-1 --socket=.* 127\.0\.0\.1:5901$' calls
    rg -q 'websockify --ssl-only .*--token-plugin=TokenFile .* 192\.0\.2\.33:8443$' calls
    if [[ $backend == lua ]]; then rg -q "position='auto-right'" calls
    else rg -q 'keyword monitor TAB-1,1920x1080@60,auto-right,1' calls; fi
    touch drift
    for ((i=0; i<50; i++)); do [[ -e drift ]] || break; sleep .1; done
    [[ ! -e drift ]]
    kill -TERM "$controller"
    code=0; wait "$controller" || code=$?
    controller=''
    [[ $code == 143 && ! -e created ]]
    for child in wayvnc websockify; do ! kill -0 "$(cat "$child.pid")" 2>/dev/null || exit 1; done
    [[ -z $(ls -A run) ]]
    fingerprint=$(openssl x509 -noout -fingerprint -sha256 -in state/virtop/tls.pem)
    if [[ $backend == lua ]]; then first=$fingerprint; else [[ $first == "$fingerprint" ]]; fi
done
echo 'PASS: network, firewall review and replacement, Lua and legacy commands, token validation, mode restoration, cleanup, persistent TLS.'
if [[ ${VIRTOP_TEST_PYTHON:-} == 1 ]]; then
    rm legacy
    : > calls
    cp "$repo/tests/test_pairing.py" .
    PYTHONDONTWRITEBYTECODE=1 python3 test_pairing.py
    PYTHONDONTWRITEBYTECODE=1 python3 test_pairing.py start > output 2> errors &
    controller=$!
    for ((i=0; i<100; i++)); do
        if ! kill -0 "$controller" 2>/dev/null; then cat errors >&2; exit 1; fi
        rg -q 'Open http://127\.0\.0\.1:' output && break
        sleep .1
    done
    ((i < 100)) || { cat errors >&2; exit 1; }
    rg -Fq '▀' output
    rg -q '^Tablet link: https://192\.0\.2\.33:8443/#join=[A-Za-z0-9_-]+$' output
    ./virtop.py status | rg -q 'Running at https://192\.0\.2\.33:8443'
    [[ ! -e created && ! -s run/virtop/tokens ]]
    ./virtop.py stop
    wait "$controller"
    controller=''
    ./virtop.py status | rg -qx 'Stopped.'
    [[ ! -e created && ! -e run/virtop/tokens && ! -e run/virtop/session.json ]]
    echo 'PASS: Python start, status and stop without creating a display before consent.'

    : > calls
    if ./setup.sh <<< n > setup-refusal; then exit 1; fi
    ! rg -q '^(sudo|yay) ' calls || exit 1
    mkdir setup-runtime
    XDG_STATE_HOME="$fixture/setup-state" XDG_RUNTIME_DIR="$fixture/setup-runtime" \
        ./virtop.py setup <<< $'y\ny\ny\ny\ny' > setup-output 2> setup-errors || { cat setup-errors >&2; exit 1; }
    rg -Fxq 'sudo pacman -S --needed base-devel python iproute2 util-linux openssl qrencode wayvnc ufw curl jq' calls
    rg -Fxq 'yay -S --needed websockify novnc' calls
    rg -Fxq 'sudo ufw enable' calls
    rg -Fxq 'sudo systemctl enable --now ufw' calls
    rg -Fxq "sudo ufw $wifi_rule" calls
    [[ -s setup-state/virtop/tls.pem ]]
    rg -Fxq 'Start Virtop with ./virtop.py start' setup-output

    mkdir -p legacy-state/taptop legacy-runtime
    cp setup-state/virtop/tls.pem legacy-state/taptop/
    printf 'wlan0 192.0.2.33 192.0.2.32/27\n' > legacy-state/taptop/firewall.rule
    : > calls
    XDG_STATE_HOME="$fixture/legacy-state" XDG_RUNTIME_DIR="$fixture/legacy-runtime" ./virtop.py _certificate
    cmp setup-state/virtop/tls.pem legacy-state/taptop/tls.pem
    XDG_STATE_HOME="$fixture/legacy-state" VIRTOP_IFACE=eno1 ./firewall.sh <<< y > migrated
    rg -Fxq "sudo ufw delete ${wifi_rule%virtop}taptop" calls
    rg -Fxq "sudo ufw $ethernet_rule" calls
    [[ ! -e legacy-state/virtop ]]
    echo 'PASS: clean setup, explicit approval and reuse of the previous certificate and firewall record.'
fi
