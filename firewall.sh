#!/usr/bin/env bash
# Replace the saved taptop UFW rule after an explicit confirmation.
set -euo pipefail
umask 077

die() { echo "taptop: $*" >&2; exit 1; }
root=$(cd -- "$(dirname -- "$0")" && pwd)
source "$root/lan.sh"
action=${1:-apply}
[[ $# -le 1 && ( $action == apply || $action == remove ) ]] || die "Usage: $0 [apply|remove]"
(( EUID != 0 )) || die "Run this script as your regular user."

state=${XDG_STATE_HOME:-$HOME/.local/state}/taptop
rule_file=$state/firewall.rule
mkdir -p -- "$state"
exec 9>"$state/firewall.lock"
flock -n 9 || die "Another firewall update is running."

previous=''
if [[ -f $rule_file ]]; then
    read -r old_iface old_lan old_subnet < "$rule_file" || die "Cannot read the saved firewall rule."
    previous="$old_iface $old_lan $old_subnet"
fi

remove=()
add=()
current=''
if [[ $action == apply ]]; then
    taptop_lan
    current="$iface $lan $subnet"
    echo "LAN: $iface ($cidr), network $subnet"
    add=(sudo ufw allow in on "$iface" from "$subnet" to "$lan" port "$port" proto tcp comment taptop)
fi
if [[ -n $previous && $previous != "$current" ]]; then
    remove=(sudo ufw delete allow in on "$old_iface" from "$old_subnet" to "$old_lan" port "$port" proto tcp comment taptop)
fi
if (( ! ${#remove[@]} && ! ${#add[@]} )); then
    echo "No firewall rule managed by taptop."
    exit
fi

show() {
    printf ' '
    printf ' %q' "$@"
    printf '\n'
}
if (( ${#remove[@]} )); then show "${remove[@]}"; fi
if (( ${#add[@]} )); then show "${add[@]}"; fi
read -r -p "Run the commands above? [y/N] " answer || exit 1
[[ $answer == y || $answer == Y ]] || exit 1

if (( ${#remove[@]} )); then
    "${remove[@]}"
    rm -- "$rule_file"
fi
if (( ${#add[@]} )); then
    # Save the exact rule first so an interrupted run can still undo it.
    pending=$(mktemp "$state/.firewall.XXXXXX")
    trap 'rm -f -- "$pending"' EXIT
    printf '%s\n' "$current" > "$pending"
    mv -- "$pending" "$rule_file"
    "${add[@]}"
fi
