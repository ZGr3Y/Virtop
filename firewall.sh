#!/usr/bin/env bash
# Replace the saved virtop UFW rule after an explicit confirmation.
set -euo pipefail
umask 077

die() { echo "virtop: $*" >&2; exit 1; }
root=$(cd -- "$(dirname -- "$0")" && pwd)
source "$root/lan.sh"
action=${1:-apply}
[[ $# -le 1 && ( $action == apply || $action == remove ) ]] || die "Usage: $0 [apply|remove]"
(( EUID != 0 )) || die "Run this script as your regular user."

state=$(python3 "$root/virtop.py" _state)
rule_file=$state/firewall.rule
mkdir -p -- "$state"
exec 9>"$state/firewall.lock"
flock -n 9 || die "Another firewall update is running."

previous=''
if [[ -f $rule_file ]]; then
    read -r old_iface old_lan old_subnet old_comment < "$rule_file" || die "Cannot read the saved firewall rule."
    previous="$old_iface $old_lan $old_subnet"
    old_comment=${old_comment:-${state##*/}}
fi

remove=()
add=()
current=''
rule_comment=virtop
if [[ $action == apply ]]; then
    virtop_lan
    current="$iface $lan $subnet"
    if [[ $previous == "$current" ]]; then rule_comment=$old_comment; fi
    echo "LAN: $iface ($cidr), network $subnet"
    add=(sudo ufw allow in on "$iface" from "$subnet" to "$lan" port "$port" proto tcp comment "$rule_comment")
fi
if [[ -n $previous && $previous != "$current" ]]; then
    remove=(sudo ufw delete allow in on "$old_iface" from "$old_subnet" to "$old_lan" port "$port" proto tcp comment "$old_comment")
fi
if (( ! ${#remove[@]} && ! ${#add[@]} )); then
    echo "No firewall rule managed by virtop."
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
    printf '%s %s\n' "$current" "$rule_comment" > "$pending"
    mv -- "$pending" "$rule_file"
    "${add[@]}"
fi
