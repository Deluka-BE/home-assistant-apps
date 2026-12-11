"""Bootstrap diagnostics survive missing dependencies and private log failures."""
import os
import sys


STAGES = frozenset({'bootstrap', 'imports', 'logs', 'options', 'network', 'application', 'http'})


def diagnostic(stage, code):
    # Only caller-selected constants reach the console, never exception contents.
    if stage not in STAGES or code not in {'failed', 'ready', 'stopped'}:
        stage, code = 'bootstrap', 'failed'
    print(f'HEVY_MCP stage={stage} code={code}', file=sys.stderr, flush=True)


async def serve_application(application, listener, logs):
    import uvicorn
    from addon_logs import emit_safely

    class BoundServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            # Uvicorn sets started only after ASGI lifespan AND create_server.
            if self.started:
                diagnostic('http', 'ready')
                emit_safely(logs, 'info', 'Hevy MCP gestart; interne MCP-poort 8765 beschikbaar.')

    server = BoundServer(uvicorn.Config(
        application, host='0.0.0.0', port=8765, workers=1, proxy_headers=False,
        access_log=False, ws='none', log_config=None, log_level=None, limit_concurrency=16,
        timeout_keep_alive=5, timeout_graceful_shutdown=30))
    await server.serve(sockets=[listener])
    if not server.started:
        raise RuntimeError('server_not_started')


def main():
    stage, logs, listener = 'bootstrap', None, None
    result = 1
    try:
        os.umask(0o077)
        stage = 'imports'
        import asyncio
        import socket
        from settings import load_settings
        from security import PORT, require_internal_network
        from app import build_app
        from addon_logs import AddonLogs, emit_safely, quiet_frameworks
        quiet_frameworks()
        stage = 'logs'
        logs = AddonLogs()
        stage = 'options'
        token, env, level = load_settings()
        logs.set_level(level)
        # Never inherit mock mode/file or a stale key in the HAOS entry point.
        os.environ.pop('HEVY_MOCK', None)
        os.environ.pop('HEVY_MOCK_FILE', None)
        os.environ.update(env)
        stage = 'network'
        hostname = require_internal_network()
        stage = 'application'
        application, _ = build_app(token, hostname, logs)
        stage = 'http'
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('0.0.0.0', PORT))
        listener.listen(128)
        listener.setblocking(False)
        asyncio.run(serve_application(application, listener, logs))
        result = 0
    except BaseException:
        # Includes import failures, Uvicorn SystemExit and cancelled startup.
        diagnostic(stage, 'failed')
        if logs is not None:
            try:
                logs.emit('error', f'HEVY_MCP stage={stage} code=failed')
            except BaseException:
                pass
    finally:
        if listener is not None:
            try:
                listener.close()
            except BaseException:
                diagnostic('http', 'failed')
                result = 1
        if logs is not None:
            try:
                logs.close()
            except BaseException:
                diagnostic('logs', 'failed')
                result = 1
    if result == 0:
        diagnostic('http', 'stopped')
    return result


if __name__ == '__main__':
    raise SystemExit(main())
