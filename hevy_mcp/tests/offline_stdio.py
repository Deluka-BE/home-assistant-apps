"""Mock stdio integration child with its own immutable network audit hook."""
import runpy
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
def deny(event, args):
    if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo', 'socket.sendto'):
        raise AssertionError('Network prohibited in mock stdio child')
sys.addaudithook(deny)
runpy.run_module('hevy_mcp.server', run_name='__main__')
