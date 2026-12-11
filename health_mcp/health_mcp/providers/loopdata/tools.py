import os
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from .provider import Settings, Reader, LoopdataError


def call(method, *args):
    try:
        settings = Settings.from_env(os.environ)
        if settings is None:
            raise LoopdataError('loopdata_disabled')
        return getattr(Reader(settings), method)(*args)
    except LoopdataError as error:
        raise ToolError(str(error)) from None
    except Exception:
        raise ToolError('loopdata_read_failed') from None


def loopdata_list_running_sessions(start_date: str, end_date: str, limit: int = 20, cursor: str | None = None) -> dict:
    """READ ONLY: Apple Health runs within Brussels local dates [start_date,end_date). Limit 1–100; continue cursor with identical dates. No raw workout JSON."""
    return call('list', start_date, end_date, limit, cursor)


def loopdata_get_running_session(workout_id: str) -> dict:
    """READ ONLY: exact workout ID. Bounded summary, km splits, minute HR/recovery and steps/distance/energy series. Explicit units/origins; inspect coverage omitted counts. No personal metadata or raw JSON."""
    return call('get', workout_id)


def register(mcp):
    if Settings.from_env(os.environ) is None:
        return
    for handler in (loopdata_list_running_sessions, loopdata_get_running_session):
        if mcp._tool_manager.get_tool(handler.__name__) is None:
            mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True))(handler)
