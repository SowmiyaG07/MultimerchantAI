"""
Developer-PC fix for the SonicWall VPN (NOT for the server).

Install (once per virtual environment):
    copy tools\\sitecustomize.py .venv\\Lib\\site-packages\\sitecustomize.py
Python then loads it automatically at every start in that .venv.

Why: with the SonicWall Global VPN Client connected, every IPv4
loopback CONNECTION (127.0.0.1) is blocked; IPv6 loopback (::1) works.
That broke two things:
  1. asyncio on Windows creates each event loop with socket.socketpair()
     over 127.0.0.1, so uvicorn, the tests and any async code hung.
  2. The VS Code debugger (debugpy) connects its adapter, launcher and
     the debugged program over 127.0.0.1, so F5 hung.
When - and only when - 127.0.0.1 connections are blocked, this file
makes both use ::1 instead. With the VPN off it changes nothing.

Cost: one local connection test at start-up (about 1 ms with the VPN
off, at most 0.3 s with it on).
"""
import socket
import sys

_TEST_TIMEOUT_SECONDS = 0.3


def _ipv4_loopback_blocked() -> bool:
    server = client = None
    try:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client.settimeout(_TEST_TIMEOUT_SECONDS)
        client.connect(server.getsockname())
        return False
    except OSError:
        return True
    finally:
        for sock in (client, server):
            if sock is not None:
                sock.close()


def _use_ipv6_socketpair() -> None:
    original = socket.socketpair

    def socketpair(family=None, type=socket.SOCK_STREAM, proto=0):
        # Only the default changes; callers that name a family keep it.
        if family is None:
            family = socket.AF_INET6
        return original(family, type, proto)

    socket.socketpair = socketpair


def _debugpy_uses_ipv6() -> None:
    """Patch debugpy.common.sockets.get_default_localhost() when it loads."""
    import importlib.abc
    import importlib.util

    target = "debugpy.common.sockets"

    class _Finder(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target_module=None):
            if fullname != target:
                return None
            sys.meta_path.remove(self)          # find the real module normally
            try:
                spec = importlib.util.find_spec(fullname)
            finally:
                sys.meta_path.insert(0, self)
            if spec is None or spec.loader is None:
                return spec
            original_exec = spec.loader.exec_module

            def exec_module(module):
                original_exec(module)
                module.get_default_localhost = lambda: "::1"

            spec.loader.exec_module = exec_module
            return spec

    sys.meta_path.insert(0, _Finder())


if sys.platform == "win32" and socket.has_ipv6 and _ipv4_loopback_blocked():
    _use_ipv6_socketpair()
    _debugpy_uses_ipv6()
