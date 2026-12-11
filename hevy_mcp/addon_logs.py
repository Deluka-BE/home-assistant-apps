"""Private add-on logs. No stdout, request arguments, event data or credentials."""
import asyncio
from contextlib import suppress
from datetime import datetime
import logging
from pathlib import Path
import os
import sqlite3
import threading
import time
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LEVELS = {'debug': 10, 'info': 20, 'warn': 30, 'error': 40}
RETENTION_SECONDS = 10 * 24 * 60 * 60
MAX_RECORDS = 20000
LOG_PATH = Path('/data/hevy_logs/logs.sqlite3')
TOOL_NAMES = frozenset(['hevy_list_routines', 'hevy_get_routine', 'hevy_get_named_routines', 'hevy_preview_full_sync', 'hevy_apply_full_sync', 'hevy_update_routine', 'hevy_list_workouts', 'hevy_get_workouts_by_date', 'hevy_get_workout', 'hevy_get_exercise_history', 'hevy_create_workout', 'hevy_search_exercises', 'hevy_get_exercise_template', 'hevy_create_routine', 'hevy_update_workout', 'hevy_get_personal_records', 'hevy_get_exercise_stats', 'hevy_clone_routine', 'hevy_create_routine_from_workout'])


class AddonLogs:
    def __init__(self, path=LOG_PATH, level='info', clock=time.time):
        if not isinstance(level, str) or level not in LEVELS:
            raise ValueError('Unknown log level.')
        self.path = Path(path)
        self.clock = clock
        self.lock = threading.RLock()
        self.level = level
        self.generation = uuid4().hex
        try:
            self.zone = ZoneInfo(os.environ.get('TZ', 'UTC'))
        except (ValueError, ZoneInfoNotFoundError):
            self.zone = ZoneInfo('UTC')
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.parent.is_symlink():
            raise OSError('Log directory must not be a symlink.')
        os.chmod(self.path.parent, 0o700)
        if self.path.is_symlink():
            raise OSError('Log database must not be a symlink.')
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        os.chmod(self.path, 0o600)
        self.db.execute('PRAGMA secure_delete=ON')
        self.db.execute('CREATE TABLE IF NOT EXISTS logs '
                        '(id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, '
                        'level INTEGER NOT NULL, message TEXT NOT NULL)')
        self.db.execute('CREATE INDEX IF NOT EXISTS logs_created ON logs(created)')
        self.db.commit()
        self.purge()

    def purge(self):
        with self.lock:
            self.db.execute('DELETE FROM logs WHERE created <= ?',
                            (self.clock() - RETENTION_SECONDS,))
            self.db.execute('DELETE FROM logs WHERE id NOT IN '
                            '(SELECT id FROM logs ORDER BY id DESC LIMIT ?)', (MAX_RECORDS,))
            self.db.commit()

    def emit(self, level, message):
        """Only call with fixed messages and bounded, non-private numeric metadata."""
        if level not in LEVELS or LEVELS[level] < LEVELS[self.level]:
            return
        message = ''.join(c if c.isprintable() else ' ' for c in message)[:500]
        with self.lock:
            self.db.execute('INSERT INTO logs(created, level, message) VALUES (?, ?, ?)',
                            (self.clock(), LEVELS[level], message))
            self.purge()

    def set_level(self, level):
        if level not in LEVELS:
            raise ValueError('Unknown log level.')
        with self.lock:
            self.level = level

    def snapshot(self, level='debug'):
        if level not in LEVELS:
            raise ValueError('Unknown log level.')
        with self.lock:
            self.purge()
            rows = self.db.execute('SELECT id, created, level, message FROM logs '
                                   'WHERE level >= ? ORDER BY id DESC LIMIT 500',
                                   (LEVELS[level],)).fetchall()
            names = {v: k.upper() for k, v in LEVELS.items()}
            records = [{'id': row[0],
                        'timestamp': datetime.fromtimestamp(row[1], self.zone).isoformat(
                            sep=' ', timespec='seconds'),
                        'level': names[row[2]], 'message': row[3]} for row in reversed(rows)]
            return {'records': records, 'generation': self.generation,
                    'active_level': self.level, 'retention_days': 10,
                    'max_records': MAX_RECORDS, 'view_limit': 500,
                    'timezone': str(self.zone)}

    def clear(self):
        with self.lock:
            self.db.execute('DELETE FROM logs')
            self.db.commit()
            self.db.execute('VACUUM')
            self.generation = uuid4().hex
            return self.generation

    def close(self):
        with self.lock:
            self.db.close()


def quiet_frameworks():
    # Never turn on raw SDK/HTTP/provider logs, even in DEBUG. They can contain
    # passwords, authorization headers and workout contents.
    root = logging.getLogger()
    root.handlers = [logging.NullHandler()]
    root.setLevel(logging.CRITICAL + 1)
    for name in ('mcp', 'uvicorn', 'uvicorn.error', 'uvicorn.access', 'httpx2',
                 'httpcore2'):
        logger = logging.getLogger(name)
        logger.handlers = [logging.NullHandler()]
        logger.propagate = False
        logger.setLevel(logging.CRITICAL + 1)


def observe_tools(mcp, logs):
    """Observe dispatch without changing tool metadata, validation or execution."""
    original = mcp._tool_manager.call_tool

    async def call_tool(name, arguments, context, convert_result=False):
        from mcp.server.mcpserver.exceptions import ToolError
        from mcp.server.mcpserver.tools.base import UnexpectedToolError
        label = name if name in TOOL_NAMES else 'unknown_tool'
        emit_safely(logs, 'debug', f'{label}: gestart.')
        started = time.monotonic()
        try:
            result = await original(name, arguments, context, convert_result)
        except UnexpectedToolError:
            emit_safely(logs, 'error', f'{label}: onverwachte interne fout.')
            raise
        except ToolError:
            # Validation and upstream messages may include caller data. Keep only
            # a fixed category; the original exception still reaches MCP unchanged.
            emit_safely(logs, 'warn', f'{label}: bewerking geweigerd of niet bevestigd.')
            raise
        except Exception:
            emit_safely(logs, 'error', f'{label}: onverwachte interne fout.')
            raise
        elapsed = max(0, int((time.monotonic() - started) * 1000))
        emit_safely(logs, 'info', f'{label}: voltooid in {elapsed} ms.')
        return result

    mcp._tool_manager.call_tool = call_tool


def emit_safely(logs, level, message):
    # A full disk or unavailable log database must not change Hevy results,
    # particularly after a successful write. Never fall back to central logs.
    with suppress(Exception):
        logs.emit(level, message)


class LoggedApplication:
    def __init__(self, mcp_app, log_app, logs):
        self.mcp_app, self.log_app, self.logs = mcp_app, log_app, logs

    async def _purge_periodically(self):
        while True:
            await asyncio.sleep(60)
            with suppress(Exception):
                await asyncio.to_thread(self.logs.purge)

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'lifespan':
            task = asyncio.create_task(self._purge_periodically())
            try:
                return await self.mcp_app(scope, receive, send)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                emit_safely(self.logs, 'info', 'Hevy MCP gestopt.')
        if scope['type'] == 'http' and scope['path'] in (
                '/', '/api/logs', '/api/logs/clear', '/api/log-level'):
            return await self.log_app(scope, receive, send)
        async def observed_send(message):
            if (scope['type'] == 'http' and message['type'] == 'http.response.start'
                    and message['status'] >= 400):
                emit_safely(self.logs, 'error' if message['status'] >= 500 else 'warn',
                            f'MCP HTTP-verzoek geweigerd (status {message["status"]}).')
            await send(message)

        return await self.mcp_app(scope, receive, observed_send)
