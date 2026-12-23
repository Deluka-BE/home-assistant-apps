#!/bin/sh
set -eu
[ "$#" -eq 1 ] || exit 64
case "$1" in
    readonly|readonly-sleep) legacy=/usr/local/libexec/pc-mcp-pi4-alpha13-vm-readonly ;;
    status) legacy=/usr/local/libexec/pc-mcp-pi4-alpha13-vm-status ;;
    *) exit 64 ;;
esac
case "${SSH_ORIGINAL_COMMAND-}" in
    shed-work-status)
        SSH_ORIGINAL_COMMAND=report exec /usr/bin/python3 -I /usr/local/libexec/pc-mcp-shed-suspend.py ;;
    shed-guided-sleep-capabilities)
        SSH_ORIGINAL_COMMAND=guided-capabilities exec /usr/bin/python3 -I /usr/local/libexec/pc-mcp-shed-suspend.py ;;
    shed-guided-sleep)
        SSH_ORIGINAL_COMMAND=guided-sleep exec /usr/bin/python3 -I /usr/local/libexec/pc-mcp-shed-suspend.py ;;
    shed-manual-capabilities|shed-manual-sleep|shed-automatic-capabilities|shed-automatic-sleep)
        case "$1" in status|readonly-sleep) ;; *) exit 64 ;; esac
        SSH_ORIGINAL_COMMAND=${SSH_ORIGINAL_COMMAND#shed-} exec /usr/bin/python3 -I /usr/local/libexec/pc-mcp-shed-suspend.py ;;
    *)
        exec "$legacy" ;;
esac
