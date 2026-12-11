"""Run the mock suite without permitting IP connections, DNS or datagrams.

From health_mcp: python -m tests.run_offline
Uses only unittest from the standard library and the existing locked dependencies.
"""
from contextlib import ExitStack
import unittest
import sys

def audit(event, args):
    if event in ("socket.connect", "socket.bind", "socket.getaddrinfo", "socket.sendto"):
        deny_network()

from unittest.mock import patch


def deny_network(*args, **kwargs):
    raise AssertionError('Offline tests must not use real network connections.')


def main():
    sys.addaudithook(audit)
    with ExitStack() as stack:
        for target in ('socket.create_connection', 'socket.getaddrinfo',
                       'socket.socket.connect', 'socket.socket.connect_ex',
                       'socket.socket.sendto', 'socket.socket.bind', 'socket.socket.listen'):
            stack.enter_context(patch(target, side_effect=deny_network))
        suite = unittest.defaultTestLoader.discover('tests', top_level_dir='.')
        import logging
        logging.getLogger().handlers = [logging.NullHandler()]
        result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
