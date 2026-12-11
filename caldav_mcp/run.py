"""Validate options and networking before exposing the internal listener."""
import os
from contextlib import suppress
import uvicorn
from settings import SettingsError, load_settings
from security import NetworkError, PORT, require_internal_network
from app import build_app
from addon_logs import AddonLogs, emit_safely, quiet_frameworks


def configure_logging():
    quiet_frameworks()


def main():
    os.umask(0o077)
    configure_logging()
    try:
        logs = AddonLogs()
    except Exception:
        # No fallback to central HAOS logs: the add-on owns its diagnostics.
        return 1
    stage = 'options'
    try:
        emit_safely(logs, 'debug', 'Add-oninstellingen controleren.')
        token, env, level = load_settings()
        logs.set_level(level)
        emit_safely(logs, 'debug', 'Add-oninstellingen gecontroleerd.')
        stage = 'network'
        emit_safely(logs, 'debug', 'Intern HAOS-netwerk controleren.')
        hostname = require_internal_network()
        stage = 'application'
        # HAOS options replace every CalDAV field; inherited values cannot fill gaps.
        os.environ.update(env)
        application, _ = build_app(token, hostname, logs)
    except (SettingsError, NetworkError) as error:
        emit_safely(logs, 'error', f'CalDAV MCP startup refused [{stage}]: {error}')
        with suppress(Exception):
            logs.close()
        return 1
    except Exception:
        emit_safely(logs, 'error', f'CalDAV MCP startup refused [{stage}]: unexpected error.')
        with suppress(Exception):
            logs.close()
        return 1
    emit_safely(logs, 'info', 'CalDav MCP gestart; interne MCP-poort 8765 beschikbaar.')
    # SDK validation errors can include event arguments. Only provider-approved
    # diagnostic logging remains; never emit framework traceback/request payloads.
    try:
        uvicorn.run(application, host='0.0.0.0', port=PORT, workers=1, proxy_headers=False,
                    access_log=False, log_config=None, log_level=None, limit_concurrency=16,
                    timeout_keep_alive=5, timeout_graceful_shutdown=30)
    except Exception:
        emit_safely(logs, 'error', 'HTTP-server kon niet worden uitgevoerd.')
        return 1
    finally:
        with suppress(Exception):
            logs.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
