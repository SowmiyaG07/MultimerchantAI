"""
Local development server that also works while the SonicWall VPN is on.

Why: the SonicWall Global VPN Client blocks IPv4 loopback (127.0.0.1)
on this laptop. On Windows, Python's asyncio creates every event loop
with socket.socketpair(), which uses 127.0.0.1 by default - so with the
VPN connected, uvicorn (and any async code) hangs before it even starts,
and http://127.0.0.1:8000/docs cannot be opened. IPv6 loopback (::1) is
not blocked, so this script makes socketpair() use ::1 and serves the
app on ::1.

    python -m app.dev_server               -> open http://[::1]:8000/docs
    python -m app.dev_server 8015          -> another port
    python -m app.dev_server --no-reload   -> for the VS Code debugger
                                              ("Debug FastAPI" in launch.json)

Always ONE worker process: with several (WEB_CONCURRENCY in .env), the
requests run in child processes the debugger is not attached to, so
breakpoints never stop.

Development only. Production starts uvicorn directly (see README) and
needs none of this.
"""
import socket
import sys

_original_socketpair = socket.socketpair


def _ipv6_socketpair(family=None, type=socket.SOCK_STREAM, proto=0):
    # Only the default (no family given) changes; explicit callers keep theirs.
    if family is None:
        family = socket.AF_INET6
    return _original_socketpair(family, type, proto)


# At import time on purpose: with --reload, uvicorn starts the server in a
# new process that imports this module again, so the patch applies there too.
if sys.platform == "win32" and socket.has_ipv6:
    socket.socketpair = _ipv6_socketpair


if __name__ == "__main__":
    import uvicorn

    args = sys.argv[1:]
    reload = "--no-reload" not in args
    ports = [arg for arg in args if arg.isdigit()]
    port = int(ports[0]) if ports else 8000

    print(f"Open http://[::1]:{port}/docs  (works with or without the VPN)")
    uvicorn.run(
        "app.api.main:app",
        host="::1",
        port=port,
        reload=reload,
        reload_dirs=["app"] if reload else None,
        workers=1,
    )
