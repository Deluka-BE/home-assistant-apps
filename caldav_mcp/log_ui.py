"""Supervisor-ingress-only viewer; never shares the MCP Bearer token."""
import asyncio
import hmac
import json
from pathlib import Path
import re
import secrets

from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from addon_logs import LEVELS

PAGE_PATH = Path(__file__).with_name('logs.html')


class LogUI:
    def __init__(self, logs):
        self.logs = logs
        self.csrf = secrets.token_urlsafe(32)
        self.app = Starlette(routes=[
            Route('/', self.index, methods=['GET']),
            Route('/api/logs', self.snapshot, methods=['GET']),
            Route('/api/logs/clear', self.clear, methods=['POST']),
            Route('/api/log-level', self.set_level, methods=['POST']),
        ])

    async def index(self, request):
        nonce = secrets.token_urlsafe(24)
        page = PAGE_PATH.read_text().replace('__NONCE__', nonce).replace('__CSRF__', self.csrf)
        return HTMLResponse(page, headers={
            'Content-Security-Policy': "default-src 'none'; "
                f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                "connect-src 'self'; base-uri 'none'; frame-ancestors 'self'",
        })

    async def snapshot(self, request):
        level = request.query_params.get('level', 'debug')
        if level not in LEVELS:
            return JSONResponse({'error': 'Ongeldig logniveau.'}, status_code=400)
        return JSONResponse(await asyncio.to_thread(self.logs.snapshot, level))

    def _may_write(self, request):
        tokens = request.headers.getlist('x-caldav-csrf')
        return len(tokens) == 1 and hmac.compare_digest(
            tokens[0].encode('utf-8'), self.csrf.encode('ascii'))

    async def clear(self, request):
        if not self._may_write(request):
            return Response(status_code=403)
        generation = await asyncio.to_thread(self.logs.clear)
        return JSONResponse({'cleared': True, 'generation': generation})

    async def set_level(self, request):
        if not self._may_write(request):
            return Response(status_code=403)
        if request.headers.get('content-type', '').split(';')[0] != 'application/json':
            return Response(status_code=415)
        body = bytearray()
        async for part in request.stream():
            if len(body) + len(part) > 1024:
                return Response(status_code=413)
            body.extend(part)
        try:
            value = json.loads(body)
            if not isinstance(value, dict) or set(value) != {'level'} or value['level'] not in LEVELS:
                raise ValueError()
            self.logs.set_level(value['level'])
        except (ValueError, TypeError):
            return JSONResponse({'error': 'Ongeldig logniveau.'}, status_code=400)
        return JSONResponse({'active_level': value['level']})

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'lifespan':
            return await self.app(scope, receive, send)
        if scope['type'] == 'websocket':
            return await send({'type': 'websocket.close', 'code': 1008})
        client = scope.get('client')
        ingress_paths = [v for k, v in scope.get('headers', []) if k.lower() == b'x-ingress-path']
        if (scope['type'] != 'http' or not client or client[0] != '172.30.32.2'
                or len(ingress_paths) != 1 or not re.fullmatch(
                    rb'/api/hassio_ingress/[A-Za-z0-9_-]+/?', ingress_paths[0])):
            return await Response(status_code=403)(scope, receive, send)

        async def secured_send(message):
            if message['type'] == 'http.response.start':
                message['headers'] = [*message.get('headers', []),
                    (b'cache-control', b'no-store'), (b'x-content-type-options', b'nosniff'),
                    (b'referrer-policy', b'no-referrer')]
            await send(message)

        return await self.app(scope, receive, secured_send)
