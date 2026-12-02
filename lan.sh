# Share the Python LAN selection with the two shell scripts.
port=8443

taptop_lan() {
    local selection
    selection=$(python3 "$root/taptop.py" network) || die "Cannot select the LAN."
    read -r iface cidr subnet <<<"$selection"
    lan=${cidr%/*}
}
