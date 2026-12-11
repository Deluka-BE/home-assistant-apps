"""Extract exact contracts from only the unmodified upstream LoopData module."""
import importlib
import json
import os
from pathlib import Path
import sys
import types
from unittest.mock import patch
import asyncio
from mcp.server import MCPServer


def deny(event, args):
    if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo', 'socket.sendto'):
        raise AssertionError('Network prohibited during contract extraction')


sys.addaudithook(deny)
source = Path(sys.argv[1])/'hevy_mcp/providers/loopdata'
package = types.ModuleType('upstream_loopdata')
package.__path__ = [str(source)]
sys.modules['upstream_loopdata'] = package
module = importlib.import_module('upstream_loopdata.tools')
# Synthetic configuration only. Registration never connects to MariaDB.
env = {'LOOPDATA_ENABLED':'true', 'LOOPDATA_HOST':'synthetic.invalid',
       'LOOPDATA_PORT':'3306', 'LOOPDATA_USERNAME':'synthetic-reader',
       'LOOPDATA_PASSWORD':'synthetic-only-password', 'LOOPDATA_TIMEOUT':'10',
       'LOOPDATA_TLS_MODE':'verify', 'LOOPDATA_CA_FILE':''}
server = MCPServer('upstream-reference')
with patch.dict(os.environ, env, clear=True):
    module.register(server)
print(json.dumps([t.model_dump(by_alias=True, exclude_none=True)
                  for t in asyncio.run(server.list_tools())], indent=2, sort_keys=True))
