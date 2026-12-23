#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
[[ "$(id -u)" == 0 && "$(hostname -s)" == milos-shed ]]
root="$(dirname -- "$(realpath -- "$0")")"
receiver=/usr/local/libexec/pc-mcp-shed-suspend.py
route=/usr/local/libexec/pc-mcp-pi4-shed-route
unit=pc-mcp-shed-suspend.service
work=/run/pc-mcp-shed-work

if [[ "$#" == 2 && "$1" == authorize-key ]]; then
    [[ -f "$route" && ! -L "$route" && "$(stat -c '%u:%a' "$route")" == 0:755 ]]
    grep -qF 'shed-manual-capabilities' "$route"
    sh -n "$root/shed-forced-route.sh"
    backup="$(mktemp -d /var/backups/pc-mcp-pi4-sleep-route.XXXXXXXX)"
    cp -- "$route" "$backup/shed-forced-route.sh"
    next="$(mktemp /usr/local/libexec/.pc-mcp-pi4-sleep-route.XXXXXXXX)"
    install -m 0755 "$root/shed-forced-route.sh" "$next"
    mv -T -- "$next" "$route"
    if ! runuser -u deluka -- /usr/bin/python3 -I "$root/authorize-lab-key.py" "$2"; then
        next="$(mktemp /usr/local/libexec/.pc-mcp-pi4-sleep-route.XXXXXXXX)"
        install -m 0755 "$backup/shed-forced-route.sh" "$next"
        mv -T -- "$next" "$route"
        exit 1
    fi
    printf 'Terugvalkopie van de Pi 4-wrapper: %s\n' "$backup"
    exit 0
fi

if [[ "$#" == 2 && ("$1" == manual || "$1" == automatic) ]]; then
    flag="/etc/pc-mcp-pi4-$1-sleep"
    [[ ! -L "$flag" ]]
    grep -qF 'shed-manual-capabilities' "$route"
    case "$2" in
        on)
            temporary="$(mktemp /etc/.pc-mcp-pi4-sleep.XXXXXXXX)"
            printf 'enabled\n' > "$temporary"
            chmod 0644 "$temporary"
            mv -T -- "$temporary" "$flag" ;;
        off)
            if [[ -e "$flag" ]]; then unlink -- "$flag"; fi ;;
        *) exit 64 ;;
    esac
    printf 'Pi 4 Shed-slaap (%s): %s\n' "$1" "$2"
    exit 0
fi

[[ "$#" == 0 && "$(stat -c '%u:%a:%F' "$work")" == 0:755:directory ]]
[[ -f "$work/interlock" && ! -L "$work/interlock" && "$(stat -c '%u:%a' "$work/interlock")" == 0:644 ]]
[[ -f "$receiver" && ! -L "$receiver" && "$(stat -c '%u:%a' "$receiver")" == 0:755 ]]
[[ -f "$route" && ! -L "$route" && "$(stat -c '%u:%a' "$route")" == 0:755 ]]
[[ ! -e /etc/pc-mcp-pi4-manual-sleep && ! -L /etc/pc-mcp-pi4-manual-sleep ]]
[[ ! -e /etc/pc-mcp-pi4-automatic-sleep && ! -L /etc/pc-mcp-pi4-automatic-sleep ]]
systemctl is-active --quiet pc-mcp-shed-suspend.socket
systemctl is-active --quiet pc-mcp-shed-work.service
exec 9<"$work/interlock"
flock -xn 9

backup="$(mktemp -d /var/backups/pc-mcp-pi4-sleep.XXXXXXXX)"
cp -- "$receiver" "$backup/shed-suspend.py"
cp -- "$route" "$backup/shed-forced-route.sh"
cp -- "$root/shed-suspend.py" "$backup/next-receiver.py"
cp -- "$root/shed-forced-route.sh" "$backup/next-route.sh"
python3 -m py_compile "$backup/next-receiver.py"
sh -n "$backup/next-route.sh"

replace() {
    local temporary
    temporary="$(mktemp /usr/local/libexec/.pc-mcp-pi4.XXXXXXXX)"
    install -m 0755 "$1" "$temporary"
    mv -T -- "$temporary" "$2"
}

restore_on_error() {
    local result=$?
    if (( result )); then
        replace "$backup/shed-suspend.py" "$receiver"
        replace "$backup/shed-forced-route.sh" "$route"
        systemctl try-restart "$unit"
    fi
}
trap restore_on_error EXIT
replace "$backup/next-receiver.py" "$receiver"
replace "$backup/next-route.sh" "$route"
systemctl try-restart "$unit"
printf 'Pi 4-ontvanger bijgewerkt. Terugvalkopie: %s\n' "$backup"
