"""Generate the baseline from the unmodified upstream gateway, offline only.

Usage: python -B tests/upstream_contract.py /absolute/verified/upstream
The source checkout must be the verified 184aeb5 revision (checked by caller).
"""
import asyncio
import json
from pathlib import Path
import sys


def deny(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto', 'socket.bind'):
        raise AssertionError('Network prohibited during upstream contract extraction')


sys.addaudithook(deny)
sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
from hevy_mcp import server
from mcp.server import MCPServer
# The base list method bypasses optional external Apple discovery, retaining all
# original registered Tool objects and their original handler signatures.
tools = asyncio.run(MCPServer.list_tools(server.mcp))
print(json.dumps([t.model_dump(by_alias=True, exclude_none=True) for t in tools],
                 indent=2, sort_keys=True))
