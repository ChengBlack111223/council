"""Thread-safe Server-Sent Events (SSE) hub with replay buffer and heartbeats."""
from __future__ import annotations

from collections import deque
import json
import queue
import threading
import time
from typing import Any

EVENT_TYPES = (
    "connected",
    "room_updated",
    "member_joined",
    "member_updated",
    "member_kicked",
    "message_created",
    "turn_started",
    "turn_delta",
    "turn_step",
    "turn_usage",
    "turn_completed",
    "turn_failed",
    "turn_cancelled",
    "approval_required",
    "worktree_progress",
    "worktree_conflict",
    "checkpoint_created",
    "diff_updated",
    "provider_updated",
    "board_signal",
    "member_status_updated",
    "unattended_updated",
    "question_updated",
    "scorecard_created",
)

DEFAULT_BUFFER_SIZE = 500
DEFAULT_HEARTBEAT_SECONDS = 15.0


def format_sse(event_id: int | str, event_type: str, data: dict[str, Any]) -> bytes:
    """Serialize one SSE frame with id, event type, and compact JSON data."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    frame = f"id: {event_id}\nevent: {event_type}\ndata: {payload}\n\n"
    return frame.encode("utf-8")


class _Subscriber:
    __slots__ = ("room", "q", "closed")

    def __init__(self, room: str, maxsize: int = 256) -> None:
        self.room = room
        self.q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=maxsize)
        self.closed = False


class EventHub:
    """In-memory pub/sub hub supporting per-room and wildcard ('*') SSE streams."""

    def __init__(self, buffer_size: int = DEFAULT_BUFFER_SIZE) -> None:
        self._lock = threading.Lock()
        self._next_id = 1
        self._buffer_size = max(16, int(buffer_size))
        self._global_buffer: deque[dict[str, Any]] = deque(maxlen=self._buffer_size * 2)
        self._room_buffers: dict[str, deque[dict[str, Any]]] = {}
        self._subscribers: set[_Subscriber] = set()
        self._closed = False

    def publish(self, event_type: str, room_id: str | None, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Publish an event to room subscribers and '*' wildcard subscribers."""
        payload = dict(data or {})
        if room_id is not None:
            payload.setdefault("room_id", room_id)
        payload.setdefault("ts", time.time())
        with self._lock:
            event_id = self._next_id
            self._next_id += 1
            record = {
                "id": event_id,
                "type": event_type,
                "room": room_id or "*",
                "data": payload,
            }
            self._global_buffer.append(record)
            if room_id and room_id != "*":
                buf = self._room_buffers.get(room_id)
                if buf is None:
                    buf = deque(maxlen=self._buffer_size)
                    self._room_buffers[room_id] = buf
                buf.append(record)
            targets = [
                sub for sub in self._subscribers
                if not sub.closed and (sub.room == "*" or (room_id is not None and sub.room == room_id))
            ]
        for sub in targets:
            try:
                sub.q.put_nowait(record)
            except queue.Full:
                # Drop oldest frame to keep slow consumers from blocking writers.
                try:
                    sub.q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    sub.q.put_nowait(record)
                except queue.Full:
                    pass
        return record

    def subscribe(self, room: str = "*", since: int = 0) -> tuple[_Subscriber, list[dict[str, Any]]]:
        """Register a subscriber and return any buffered events with id > since."""
        room_key = (room or "*").strip() or "*"
        sub = _Subscriber(room_key)
        with self._lock:
            if self._closed:
                sub.closed = True
                return sub, []
            source = self._global_buffer if room_key == "*" else self._room_buffers.get(room_key, ())
            replay = [ev for ev in source if ev["id"] > since] if since >= 0 else []
            # If since == 0, don't flood a newly connected client with old history unless explicitly requested > 0.
            if since == 0:
                replay = []
            self._subscribers.add(sub)
            return sub, replay

    def unsubscribe(self, sub: _Subscriber) -> None:
        with self._lock:
            sub.closed = True
            self._subscribers.discard(sub)

    def current_id(self) -> int:
        with self._lock:
            return self._next_id - 1

    def clear_room(self, room_id: str) -> None:
        with self._lock:
            self._room_buffers.pop(room_id, None)

    def close_all(self) -> None:
        """Signal all active SSE stream loops to terminate cleanly."""
        with self._lock:
            self._closed = True
            subs = list(self._subscribers)
            self._subscribers.clear()
        for sub in subs:
            sub.closed = True
            try:
                sub.q.put_nowait(None)
            except queue.Full:
                try:
                    sub.q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    sub.q.put_nowait(None)
                except queue.Full:
                    pass

    def stream(
        self,
        wfile,
        room: str = "*",
        since: int = 0,
        heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
        max_seconds: float | None = None,
    ) -> None:
        """Stream SSE frames to a writable binary file-like object until disconnect/close."""
        sub, replay = self.subscribe(room=room, since=since)
        started = time.monotonic()
        try:
            connected_data = {
                "room": room or "*",
                "last_event_id": self.current_id(),
                "ts": time.time(),
            }
            wfile.write(format_sse(self.current_id(), "connected", connected_data))
            wfile.flush()
            for ev in replay:
                wfile.write(format_sse(ev["id"], ev["type"], ev["data"]))
            if replay:
                wfile.flush()
            while not sub.closed:
                if max_seconds is not None and (time.monotonic() - started) >= max_seconds:
                    break
                timeout = heartbeat_seconds
                if max_seconds is not None:
                    timeout = min(timeout, max(0.05, max_seconds - (time.monotonic() - started)))
                try:
                    ev = sub.q.get(timeout=timeout)
                except queue.Empty:
                    wfile.write(b": heartbeat\n\n")
                    wfile.flush()
                    continue
                if ev is None:
                    break
                wfile.write(format_sse(ev["id"], ev["type"], ev["data"]))
                wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, ValueError):
            pass
        finally:
            self.unsubscribe(sub)
