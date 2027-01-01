"""Council v4.0.0 multi-agent control server (Python 3.10+ stdlib only)."""
from __future__ import annotations

VERSION = "4.0.0"

__all__ = [
    "VERSION",
    "ServerContext",
    "create_server",
    "dispatch_request",
    "mount_handler",
]


def __getattr__(name: str):
    if name in ("ServerContext", "create_server", "dispatch_request", "mount_handler"):
        from . import api

        return getattr(api, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
