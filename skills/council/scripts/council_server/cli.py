#!/usr/bin/env python3
"""Standalone CLI entry point for Council v4 control server (for Electron & browser)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import threading
import time
import webbrowser

# Allow direct execution (`python .../council_server/cli.py`) as well as `python -m council_server.cli`.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from council_server.api import build_context, create_server
    from council_server.worktree_dag import pid_alive
else:
    from .api import build_context, create_server
    from .worktree_dag import pid_alive


def start_parent_watchdog(parent_pid: int, on_parent_dead, *, interval: float = 1.0, stop_event: threading.Event | None = None) -> threading.Thread:
    """Poll parent PID and trigger graceful shutdown if the parent process dies."""
    def _watch() -> None:
        while stop_event is None or not stop_event.is_set():
            if not pid_alive(parent_pid):
                on_parent_dead()
                return
            if stop_event is not None:
                stop_event.wait(interval)
            else:
                time.sleep(interval)

    t = threading.Thread(target=_watch, name="council-parent-watchdog", daemon=True)
    t.start()
    return t


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_dist = Path(__file__).resolve().parent.parent / "watch" / "dist"
    ap = argparse.ArgumentParser(description="Run the Council v4 local control server.")
    ap.add_argument("--port", type=int, default=5880, help="Port on 127.0.0.1 (default: 5880; 0 picks ephemeral port).")
    ap.add_argument("--token", default="", help="Auth token for X-Council-Token / ?token= (default: random).")
    ap.add_argument("--parent-pid", type=int, default=0, help="Parent PID watchdog: exit cleanly when parent dies.")
    ap.add_argument("--root", default="", help="Rooms root directory (default: ~/.council/rooms).")
    ap.add_argument("--dist", default=str(default_dist), help="Built SPA dist directory.")
    ap.add_argument("--no-open", action="store_true", help="Do not open a browser window automatically.")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    token = args.token.strip() or secrets.token_urlsafe(24)
    rooms_root = Path(args.root).resolve() if args.root else None
    dist_dir = Path(args.dist).resolve() if args.dist else None

    ctx = build_context(rooms_root=rooms_root, token=token, dist_dir=dist_dir)
    httpd = create_server("127.0.0.1", args.port, ctx, serve_spa_root=True)
    bound_port = httpd.server_address[1]
    url = f"http://127.0.0.1:{bound_port}/"

    shutdown_once = threading.Event()

    def graceful_shutdown(*_args) -> None:
        if shutdown_once.is_set():
            return
        shutdown_once.set()
        ctx.engine.shutdown()
        ctx.shutdown_event.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, graceful_shutdown)
            except (ValueError, OSError):
                pass

    if args.parent_pid and args.parent_pid > 1:
        start_parent_watchdog(args.parent_pid, graceful_shutdown, stop_event=ctx.shutdown_event)

    # First stdout line is machine-readable JSON for Electron launcher parsing.
    print(json.dumps({
        "ok": True,
        "port": bound_port,
        "url": url,
        "token": token,
        "pid": os.getpid(),
    }), flush=True)

    if not args.no_open:
        threading.Timer(0.4, webbrowser.open, [url]).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        graceful_shutdown()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
