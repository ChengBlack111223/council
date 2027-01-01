"""Event-driven presence coordinator for Council v5.0 board rooms (pure stdlib)."""
from __future__ import annotations

import threading
import time
from typing import Any

from . import questions
from . import roster

HOP_LIMIT_MESSAGE = "已达到连续互 @ 轮次上限，暂停等待你的下一步指示。"
_STAGED_PAUSED_PHASES = frozenset(("awaiting_approval", "conflict", "handoff", "review"))
_IDLE_CHECKIN_SEC = 180.0


class BoardCoordinator:
    """Wakes eligible board-mode members safely from persisted wake_member_ids."""

    def __init__(
        self,
        engine: Any,
        *,
        heartbeat_sec: float = 3.0,
        member_cooldown_sec: float = 2.0,
        max_presence_hops: int = 8,
    ) -> None:
        self._engine = engine
        self._heartbeat_sec = max(0.05, float(heartbeat_sec))
        self._member_cooldown_sec = max(0.0, float(member_cooldown_sec))
        self._max_presence_hops = max(1, int(max_presence_hops))
        self._lock = threading.RLock()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active_rooms: set[str] = set()
        self._member_last_wake: dict[tuple[str, str], float] = {}
        self._presence_hops: dict[str, int] = {}
        self._in_flight: set[tuple[str, str]] = set()
        self._hop_limit_emitted: set[str] = set()
        self._cooldown_deadlines: dict[str, float] = {}
        self._checkin_deadlines: dict[str, float] = {}
        self._recovery_deadlines: dict[str, float] = {}
        self._director_busy: dict[str, int] = {}
        self._wrapup_triggered: set[str] = set()
        self._last_activity: dict[str, float] = {}

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            t = threading.Thread(target=self._loop, name="council-board-coordinator", daemon=True)
            self._thread = t
            t.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.1, float(timeout)))
        with self._lock:
            self._active_rooms.clear()
            self._in_flight.clear()
            self._cooldown_deadlines.clear()
            self._checkin_deadlines.clear()
            self._recovery_deadlines.clear()
            self._director_busy.clear()
            self._wrapup_triggered.clear()
            self._last_activity.clear()

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._thread is not None and self._thread.is_alive())

    def try_claim_director(self, room_id: str) -> bool:
        with self._lock:
            if self._director_busy.get(room_id, 0) > 0:
                return False
            self._director_busy[room_id] = 1
            return True

    def acquire_director(self, room_id: str) -> None:
        with self._lock:
            self._director_busy[room_id] = self._director_busy.get(room_id, 0) + 1

    def release_director(self, room_id: str) -> None:
        with self._lock:
            rem = self._director_busy.get(room_id, 0) - 1
            if rem <= 0:
                self._director_busy.pop(room_id, None)
            else:
                self._director_busy[room_id] = rem

    def is_director_busy(self, room_id: str) -> bool:
        with self._lock:
            return self._director_busy.get(room_id, 0) > 0

    def has_in_flight(self, room_id: str) -> bool:
        with self._lock:
            return any(r == room_id for r, _m in self._in_flight)

    def is_member_in_flight(self, room_id: str, member_id: str) -> bool:
        with self._lock:
            return (room_id, member_id) in self._in_flight

    def reset_wrapup(self, room_id: str) -> None:
        with self._lock:
            self._wrapup_triggered.discard(room_id)
            self._last_activity[room_id] = time.time()

    def pull_checkin_earlier(self, room_id: str, delay_sec: float, cooldown_sec: float = 0.0) -> bool:
        """Schedule the next Director check-in earlier if unattended mode is running and unpaused."""
        now_wall = time.time()
        with self._engine._get_room_lock(room_id):
            try:
                room = self._engine._load_v2(room_id)
            except Exception:
                return False
            u = room.get("unattended") or {}
            if not (u.get("enabled") and u.get("status") == "running" and not u.get("checkin_paused")):
                return False
            target = now_wall + max(0.0, float(delay_sec))
            last_at = u.get("last_checkin_at")
            if last_at is not None and cooldown_sec > 0:
                target = max(target, float(last_at) + float(cooldown_sec))
            cur_next = u.get("next_checkin_at")
            if cur_next is not None and float(cur_next) <= target:
                return False
            u["next_checkin_at"] = target
            self._engine._save_v2(room_id, room)
        with self._lock:
            self._active_rooms.add(room_id)
            self._checkin_deadlines[room_id] = target
        self._wake_event.set()
        return True

    def notify(self, room_id: str | None = None) -> None:
        if room_id:
            with self._lock:
                self._active_rooms.add(room_id)
        self._wake_event.set()

    def untrack_room(self, room_id: str) -> None:
        with self._lock:
            self._active_rooms.discard(room_id)
            self._presence_hops.pop(room_id, None)
            self._hop_limit_emitted.discard(room_id)
            self._cooldown_deadlines.pop(room_id, None)
            self._checkin_deadlines.pop(room_id, None)
            self._recovery_deadlines.pop(room_id, None)
            self._director_busy.pop(room_id, None)
            self._wrapup_triggered.discard(room_id)
            self._last_activity.pop(room_id, None)
            for key in [k for k in self._member_last_wake if k[0] == room_id]:
                self._member_last_wake.pop(key, None)
            for key in [k for k in self._in_flight if k[0] == room_id]:
                self._in_flight.discard(key)

    def reset_presence_hops(self, room_id: str) -> None:
        with self._lock:
            self._presence_hops[room_id] = 0
            self._hop_limit_emitted.discard(room_id)

    def _next_wait_timeout(self) -> float:
        now_mono = time.monotonic()
        now_wall = time.time()
        rems: list[float] = []
        with self._lock:
            if self._cooldown_deadlines:
                rems.append(min(self._cooldown_deadlines.values()) - now_mono)
            if self._checkin_deadlines:
                rems.append(min(self._checkin_deadlines.values()) - now_wall)
            if self._recovery_deadlines:
                rems.append(min(self._recovery_deadlines.values()) - now_wall)
        if not rems:
            return self._heartbeat_sec
        rem = min(rems)
        if rem <= 0:
            return 0.05
        return min(self._heartbeat_sec, max(0.05, rem))

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            wait_sec = self._next_wait_timeout()
            self._wake_event.wait(timeout=wait_sec)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            try:
                self.sweep_once()
            except Exception:
                # Never let a transient error kill the coordinator loop.
                continue

    def sweep_once(self, room_id: str | None = None) -> list[tuple[str, str]]:
        """Run one deterministic wake sweep and return dispatched (room_id, member_id) pairs."""
        if getattr(self._engine, "_shutting_down", False):
            return []
        if room_id is not None:
            room_ids = [room_id]
        else:
            with self._lock:
                room_ids = sorted(self._active_rooms)

        dispatched_pairs: list[tuple[str, str]] = []
        for rid in room_ids:
            if getattr(self._engine, "_shutting_down", False):
                break
            dispatched_pairs.extend(self._sweep_room(rid))
        return dispatched_pairs

    def _sweep_room(self, rid: str) -> list[tuple[str, str]]:
        try:
            folder = self._engine._room_dir(rid)
        except Exception:
            self.untrack_room(rid)
            return []
        if not folder.is_dir() or not self._engine._is_v2_room(folder):
            self.untrack_room(rid)
            return []

        # Strict lock order: read engine._lock state BEFORE acquiring room_lock.
        with self._engine._lock:
            active_ids = set((self._engine._active_turns.get(rid) or {}).keys())
            stop_ev = self._engine._stop_events.get(rid)
            if stop_ev is None:
                stop_ev = threading.Event()
                self._engine._stop_events[rid] = stop_ev

        with self._lock:
            in_flight_ids = {m for r, m in self._in_flight if r == rid}
            director_busy = self._director_busy.get(rid, 0) > 0
            wrapup_already = rid in self._wrapup_triggered
        busy_ids = active_ids | in_flight_ids

        dispatches: list[tuple[str, list[dict[str, Any]]]] = []
        q_dispatches: list[tuple[str, str]] = []
        pending_swaps: list[str] = []
        recovery_messages: list[dict[str, Any]] = []
        recovery_statuses: list[dict[str, Any]] = []
        spawn_checkin: tuple[str, str | None] | None = None
        room_summary: dict[str, Any] | None = None
        hop_limit_msg: dict[str, Any] | None = None
        status_changed = False
        now = time.monotonic()
        now_wall = time.time()
        earliest_cooldown: float | None = None
        earliest_recovery: float | None = None

        if busy_ids:
            with self._lock:
                self._last_activity[rid] = now_wall

        with self._engine._get_room_lock(rid):
            try:
                room = self._engine._load_v2(rid)
            except Exception:
                self.untrack_room(rid)
                return []
            members = room.get("members") or []
            roster.ensure_member_board_fields(members)
            questions.ensure_questions_fields(room)
            unattended = room.get("unattended") or {}
            u_running = bool(unattended.get("enabled") and unattended.get("status") == "running")

            if room.get("routing_mode") != "board" and not u_running:
                with self._lock:
                    self._active_rooms.discard(rid)
                    self._cooldown_deadlines.pop(rid, None)
                    self._checkin_deadlines.pop(rid, None)
                    self._recovery_deadlines.pop(rid, None)
                return []

            if room.get("workflow") == "staged" and room.get("phase") in _STAGED_PAUSED_PHASES:
                with self._lock:
                    self._active_rooms.discard(rid)
                    self._cooldown_deadlines.pop(rid, None)
                    self._checkin_deadlines.pop(rid, None)
                    self._recovery_deadlines.pop(rid, None)
                return []

            if stop_ev.is_set():
                if not busy_ids:
                    if room.get("status") == "running":
                        room["status"] = "idle"
                        self._engine._save_v2(rid, room)
                        room_summary = self._engine._summarize_v2(room)
                        status_changed = True
                    with self._lock:
                        self._active_rooms.discard(rid)
                        self._cooldown_deadlines.pop(rid, None)
                        self._checkin_deadlines.pop(rid, None)
                        self._recovery_deadlines.pop(rid, None)
                if status_changed and room_summary is not None:
                    # Emit outside room_lock below.
                    pass
                else:
                    return []
            else:
                changed = False
                blocked_by_hop_cap = False
                blocked_by_cooldown = False
                messages = room.get("messages") or []

                ends_at = unattended.get("ends_at")
                time_limit_hit = bool(u_running and ends_at is not None and now_wall >= float(ends_at))

                if time_limit_hit:
                    # Hard stop: do not dispatch new member wakes; run Director wrap-up once.
                    if not director_busy and not wrapup_already:
                        with self._lock:
                            self._wrapup_triggered.add(rid)
                            self._director_busy[rid] = 1
                            self._active_rooms.add(rid)
                            self._checkin_deadlines.pop(rid, None)
                        spawn_checkin = ("Time limit reached", "time_limit")
                    else:
                        with self._lock:
                            self._active_rooms.add(rid)
                            self._checkin_deadlines.pop(rid, None)
                else:
                    # 0. Auto-recover cooled-down members & collect deferred model swaps for idle members.
                    for m in roster.active_members(members):
                        mid = m["id"]
                        if (m.get("health_state") or "ok") == "cooldown" and m.get("cooldown_until") is not None:
                            try:
                                cd_until = float(m["cooldown_until"])
                            except (TypeError, ValueError):
                                cd_until = 0.0
                            if now_wall >= cd_until:
                                m["health_state"] = "ok"
                                m["cooldown_until"] = None
                                m["consecutive_failures"] = 0
                                m["last_error_kind"] = None
                                resolved_seqs = {
                                    int(x)
                                    for x in (room.get("resolved_blocker_seqs") or [])
                                    if isinstance(x, int) and not isinstance(x, bool) and x > 0
                                }
                                for prev_msg in messages:
                                    if not isinstance(prev_msg, dict):
                                        continue
                                    p_seq = prev_msg.get("seq")
                                    if (
                                        isinstance(p_seq, int)
                                        and not isinstance(p_seq, bool)
                                        and p_seq > 0
                                        and str(prev_msg.get("signal") or "").strip().lower() == "health"
                                        and prev_msg.get("member_id") == mid
                                    ):
                                        resolved_seqs.add(int(p_seq))
                                room["resolved_blocker_seqs"] = sorted(resolved_seqs)
                                handle = str(m.get("handle") or m.get("name") or mid)
                                rec_msg = self._engine._append_message(
                                    room,
                                    role="system",
                                    kind="health",
                                    signal="health",
                                    channel="group",
                                    wake_member_ids=[],
                                    member_id=mid,
                                    member_name=m.get("name") or handle,
                                    text=f"@{handle} 冷却结束，已自动恢复在线。",
                                )
                                rec_msg["health_resolved"] = True
                                recovery_messages.append(rec_msg)
                                recovery_statuses.append({
                                    "member_id": mid,
                                    "health_state": "ok",
                                    "cooldown_until": None,
                                    "consecutive_failures": 0,
                                    "last_error_kind": None,
                                    "pending_model_switch": m.get("pending_model_switch"),
                                })
                                changed = True
                            else:
                                if earliest_recovery is None or cd_until < earliest_recovery:
                                    earliest_recovery = cd_until
                        if m.get("pending_model_switch") and mid not in busy_ids:
                            pending_swaps.append(mid)

                    # 1. Deliver answered questions to idle healthy askers without touching last_woken_seq.
                    undelivered = questions.collect_undelivered_wakes(room)
                    for q_mid, q_list in undelivered.items():
                        qm = roster.find_member(members, q_mid)
                        if (
                            not qm
                            or qm.get("removed")
                            or qm.get("muted")
                            or (qm.get("health_state") or "ok") != "ok"
                            or q_mid in busy_ids
                            or q_mid in pending_swaps
                        ):
                            continue
                        lines = ["## Answered Questions"]
                        for q in q_list:
                            questions.mark_delivered(room, q["id"], q_mid)
                            q_title = str(q.get("title") or q["id"]).strip()
                            lines.append(f"- **{q_title}** (`{q['id']}`): {questions.format_answer_summary(q)}")
                        q_dispatches.append((q_mid, "\n".join(lines)))
                        busy_ids.add(q_mid)
                        changed = True
                        with self._lock:
                            self._in_flight.add((rid, q_mid))
                            self._last_activity[rid] = now_wall

                    # 2. Normal pending mention wakes.
                    for m in roster.routable_members(members):
                        mid = m["id"]
                        if (m.get("health_state") or "ok") != "ok":
                            continue
                        if mid in busy_ids or mid in pending_swaps:
                            continue
                        watermark = max(int(m.get("last_read_seq") or 0), int(m.get("last_woken_seq") or 0))
                        pending = [
                            dict(msg)
                            for msg in messages
                            if int(msg.get("seq") or 0) > watermark
                            and mid in (msg.get("wake_member_ids") or [])
                            and msg.get("member_id") != mid
                        ]
                        if not pending:
                            continue

                        all_peer = all(p.get("role") != "human" for p in pending)
                        if all_peer:
                            with self._lock:
                                hops = self._presence_hops.get(rid, 0)
                                last_wake = self._member_last_wake.get((rid, mid))
                            if not u_running and hops >= self._max_presence_hops:
                                blocked_by_hop_cap = True
                                continue
                            if last_wake is not None and self._member_cooldown_sec > 0:
                                elapsed = now - last_wake
                                if elapsed < self._member_cooldown_sec:
                                    blocked_by_cooldown = True
                                    ready_at = last_wake + self._member_cooldown_sec
                                    if earliest_cooldown is None or ready_at < earliest_cooldown:
                                        earliest_cooldown = ready_at
                                    continue

                        m["last_woken_seq"] = int(pending[-1]["seq"])
                        changed = True
                        with self._lock:
                            self._member_last_wake[(rid, mid)] = now
                            self._in_flight.add((rid, mid))
                            self._last_activity[rid] = now_wall
                            if all_peer:
                                self._presence_hops[rid] = self._presence_hops.get(rid, 0) + 1
                        dispatches.append((mid, pending))

                    # 3. Director check-in trigger when unattended is running and unpaused.
                    if u_running and not unattended.get("checkin_paused"):
                        interval = max(1, int(unattended.get("checkin_interval_sec") or 900))
                        next_ck = unattended.get("next_checkin_at")
                        with self._lock:
                            tracked_act = float(self._last_activity.get(rid) or 0.0)
                        base_act = max(
                            tracked_act,
                            float(unattended.get("last_checkin_at") or 0.0),
                            float(unattended.get("started_at") or 0.0),
                        )
                        if base_act <= 0.0:
                            base_act = now_wall
                            with self._lock:
                                self._last_activity[rid] = base_act
                        all_idle_no_pending = (
                            not busy_ids
                            and not dispatches
                            and not q_dispatches
                            and not blocked_by_cooldown
                        )
                        due_by_timer = next_ck is not None and now_wall >= float(next_ck)
                        due_by_idle = all_idle_no_pending and (now_wall - base_act) > _IDLE_CHECKIN_SEC
                        if not director_busy and (due_by_timer or due_by_idle):
                            unattended["last_checkin_at"] = now_wall
                            unattended["next_checkin_at"] = now_wall + interval
                            changed = True
                            spawn_checkin = ("scheduled" if due_by_timer else "idle_stall", None)
                            with self._lock:
                                self._director_busy[rid] = 1
                                self._last_activity[rid] = now_wall
                        next_deadlines: list[float] = []
                        if unattended.get("next_checkin_at") is not None:
                            next_deadlines.append(float(unattended["next_checkin_at"]))
                        if ends_at is not None:
                            next_deadlines.append(float(ends_at))
                        if all_idle_no_pending and not spawn_checkin:
                            next_deadlines.append(base_act + _IDLE_CHECKIN_SEC + 0.5)
                        with self._lock:
                            if next_deadlines:
                                self._checkin_deadlines[rid] = min(next_deadlines)
                            else:
                                self._checkin_deadlines.pop(rid, None)
                    elif u_running and ends_at is not None:
                        with self._lock:
                            self._checkin_deadlines[rid] = float(ends_at)
                    else:
                        with self._lock:
                            self._checkin_deadlines.pop(rid, None)

                if dispatches or q_dispatches:
                    if room.get("status") != "running":
                        room["status"] = "running"
                        status_changed = True
                    changed = True
                    with self._lock:
                        self._active_rooms.add(rid)
                        if earliest_cooldown is not None:
                            self._cooldown_deadlines[rid] = earliest_cooldown
                        else:
                            self._cooldown_deadlines.pop(rid, None)
                elif not busy_ids:
                    if blocked_by_cooldown and earliest_cooldown is not None:
                        with self._lock:
                            self._active_rooms.add(rid)
                            self._cooldown_deadlines[rid] = earliest_cooldown
                    elif blocked_by_hop_cap and not u_running:
                        with self._lock:
                            self._cooldown_deadlines.pop(rid, None)
                            self._active_rooms.discard(rid)
                            should_emit = rid not in self._hop_limit_emitted
                            if should_emit:
                                self._hop_limit_emitted.add(rid)
                        if should_emit:
                            hop_limit_msg = self._engine._append_message(
                                room,
                                role="system",
                                kind="hop_limit",
                                text=HOP_LIMIT_MESSAGE,
                                channel="group",
                                wake_member_ids=[],
                            )
                            changed = True
                        if room.get("status") == "running":
                            room["status"] = "idle"
                            status_changed = True
                            changed = True
                    else:
                        if room.get("status") == "running":
                            room["status"] = "idle"
                            status_changed = True
                            changed = True
                        with self._lock:
                            self._cooldown_deadlines.pop(rid, None)
                            if u_running:
                                self._active_rooms.add(rid)
                            else:
                                self._active_rooms.discard(rid)
                                self._checkin_deadlines.pop(rid, None)
                else:
                    # Active turns are still running; keep room tracked until they finish.
                    with self._lock:
                        self._active_rooms.add(rid)
                        if blocked_by_cooldown and earliest_cooldown is not None:
                            self._cooldown_deadlines[rid] = earliest_cooldown
                        else:
                            self._cooldown_deadlines.pop(rid, None)

                with self._lock:
                    if earliest_recovery is not None:
                        self._recovery_deadlines[rid] = earliest_recovery
                        self._active_rooms.add(rid)
                    else:
                        self._recovery_deadlines.pop(rid, None)

                if changed:
                    self._engine._save_v2(rid, room)
                    if status_changed or hop_limit_msg is not None:
                        room_summary = self._engine._summarize_v2(room)

        # Side effects strictly outside room_lock.
        for rec_msg in recovery_messages:
            self._engine._emit("message_created", rid, {"message": rec_msg})
            self._engine._emit(
                "board_signal",
                rid,
                {
                    "seq": rec_msg["seq"],
                    "signal": "health",
                    "member_id": rec_msg.get("member_id"),
                    "text": str(rec_msg.get("text") or "")[:240],
                },
            )
        for rec_status in recovery_statuses:
            self._engine._emit("member_status_updated", rid, rec_status)
        if hop_limit_msg is not None:
            self._engine._emit("message_created", rid, {"message": hop_limit_msg})
        if status_changed and room_summary is not None:
            self._engine._emit("room_updated", rid, {"room": room_summary})
        for sw_mid in pending_swaps:
            try:
                self._engine._apply_pending_model_switch(rid, sw_mid)
            except Exception:
                pass

        dispatched_pairs: list[tuple[str, str]] = []
        for mid, extra_ctx in q_dispatches:
            def _run_q(r_id: str = rid, m_id: str = mid, ctx: str = extra_ctx) -> None:
                try:
                    self._engine._execute_board_member_turn(
                        r_id,
                        m_id,
                        extra_context=ctx,
                        wake_reason="question_answered",
                    )
                finally:
                    with self._lock:
                        self._in_flight.discard((r_id, m_id))
                    self.notify(r_id)

            try:
                self._engine._spawn_room_task(rid, _run_q)
                dispatched_pairs.append((rid, mid))
            except Exception:
                with self._lock:
                    self._in_flight.discard((rid, mid))

        for mid, pending in dispatches:
            def _run(r_id: str = rid, m_id: str = mid, pm: list[dict[str, Any]] = pending) -> None:
                try:
                    self._engine._execute_board_member_turn(r_id, m_id, pending_mentions=pm)
                finally:
                    with self._lock:
                        self._in_flight.discard((r_id, m_id))
                    self.notify(r_id)

            try:
                self._engine._spawn_room_task(rid, _run)
                dispatched_pairs.append((rid, mid))
            except Exception:
                with self._lock:
                    self._in_flight.discard((rid, mid))

        if spawn_checkin is not None:
            trig, wur = spawn_checkin

            def _run_dir(r_id: str = rid, t_str: str = trig, w_reason: str | None = wur) -> None:
                try:
                    self._engine._execute_director_checkin(
                        r_id,
                        trigger=t_str,
                        wrap_up_reason=w_reason,
                        _director_claimed=True,
                    )
                finally:
                    self.notify(r_id)

            try:
                self._engine._spawn_room_task(rid, _run_dir)
                dispatched_pairs.append((rid, "director"))
            except Exception:
                self.release_director(rid)
        return dispatched_pairs
