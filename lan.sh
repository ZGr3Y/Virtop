# Share the Python LAN selection with the two shell scripts.
port=8443

virtop_lan() {
    local selection
    selection=$(python3 "$root/virtop.py" network) || die "Cannot select the LAN."
    read -r iface cidr subnet <<<"$selection"
    lan=${cidr%/*}
}
