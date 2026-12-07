"""Validate options and networking before exposing the internal listener."""
import logging
import os
import sys
import uvicorn
from settings import SettingsError, load_settings
from security import NetworkError, PORT, require_internal_network
from app import build_app


def configure_logging():
    # SDK errors and transport diagnostics may contain caller-controlled fields.
    # Stop propagation for the entire SDK namespace, including future children.
    logger = logging.getLogger('mcp')
    logger.handlers = [logging.NullHandler()]
    logger.propagate = False
    logger.setLevel(logging.CRITICAL + 1)


def main():
    os.umask(0o077)
    configure_logging()
    stage = 'options'
    try:
        token, env = load_settings()
        stage = 'network'
        hostname = require_internal_network()
        stage = 'application'
        # HAOS options replace every CalDAV field; inherited values cannot fill gaps.
        os.environ.update(env)
        application, _ = build_app(token, hostname)
    except (SettingsError, NetworkError) as error:
        print(f'CalDAV MCP startup refused [{stage}]: {error}', file=sys.stderr)
        return 1
    except Exception:
        print(f'CalDAV MCP startup refused [{stage}]: unexpected error.', file=sys.stderr)
        return 1
    print('CalDAV MCP startup checks passed; opening internal HTTP port 8765.', flush=True)
    # SDK validation errors can include event arguments. Only provider-approved
    # diagnostic logging remains; never emit framework traceback/request payloads.
    uvicorn.run(application, host='0.0.0.0', port=PORT, workers=1, proxy_headers=False,
                access_log=False, log_level='warning', limit_concurrency=16,
                timeout_keep_alive=5, timeout_graceful_shutdown=30)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
