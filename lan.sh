# Shared LAN selection for M0 and the firewall script.
port=8443

taptop_lan() {
    local routes
    iface=${TAPTOP_IFACE:-}
    if [[ -z $iface ]]; then
        routes=$(ip -j -4 route show default) || die "Cannot read routes. Run on the host desktop."
        iface=$(jq -er '
            [.[] | select(.dev and (.dev | test("^(lo$|docker|veth|virbr|br-|tun|tap|wg|tailscale|zt|vpn|ppp|mullvad|proton)") | not))]
            | sort_by(.metric // 0) | group_by(.metric // 0) | first | map(.dev) | unique
            | select(length == 1) | first' <<<"$routes") || die "Set TAPTOP_IFACE to your LAN interface."
    fi
    [[ $iface =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}$ ]] || die "Invalid LAN interface name."
    cidr=$(ip -j -4 addr show dev "$iface" | jq -er '
        [.[].addr_info[] | select(.scope == "global") | "\(.local)/\(.prefixlen)"]
        | select(length == 1) | first') || die "Expected one LAN IPv4 address on $iface."
    lan=${cidr%/*}
    subnet=$(python3 -c '
import ipaddress, sys
network = ipaddress.IPv4Interface(sys.argv[1]).network
if not network.prefixlen:
    sys.exit("A LAN subnet must have a nonzero prefix length.")
print(network)
' "$cidr") || die "Cannot derive the LAN subnet."
}
