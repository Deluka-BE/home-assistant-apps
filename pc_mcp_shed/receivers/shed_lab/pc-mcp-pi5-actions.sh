#!/bin/bash
set -euo pipefail
case "${SSH_ORIGINAL_COMMAND-}" in
  shed-work-status)
    SSH_ORIGINAL_COMMAND=report exec /usr/bin/python3 -I /usr/local/libexec/pc-mcp-shed-suspend.py ;;
  shed-manual-capabilities|shed-manual-sleep)
    SSH_ORIGINAL_COMMAND=${SSH_ORIGINAL_COMMAND#shed-} exec /usr/bin/python3 -I /usr/local/libexec/pc-mcp-shed-suspend.py ;;
  shed-guided-sleep-capabilities)
    SSH_ORIGINAL_COMMAND=guided-capabilities exec /usr/bin/python3 -I /usr/local/libexec/pc-mcp-shed-suspend.py ;;
  status|poweroff-check) ;;
  poweroff)
    if /usr/bin/pgrep -x restic >/dev/null || /usr/bin/pgrep -x rclone >/dev/null; then
      exit 42
    fi ;;
  *) exit 126 ;;
esac
exec /home/deluka/.ssh/pc-mcp-pi4-status
