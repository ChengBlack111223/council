"""Unit tests for Milestone 3: unattended mode, Director check-ins, Question Dock, persistent worktrees, and cross-family review."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "council" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from council_server import api, chat_engine, providers, questions, roster, settings_store, sse, worktree_dag  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    kw: dict = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace", "check": True}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return subprocess.run(["git", "-C", str(repo), *args], **kw).stdout.strip()


def _init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "test@example.com")
    (path / "app.py").write_text("base = 1\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return _git(path, "rev-parse", "HEAD")


class _M3TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="council-m3-test-")
        self.tmp_path = Path(self._tmp.name)
        self.home = self.tmp_path / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self._env_patch = mock.patch.dict(os.environ, {"COUNCIL_HOME": str(self.home)}, clear=False)
        self._env_patch.start()
        self._engines: list[chat_engine.ChatEngine] = []

    def tearDown(self) -> None:
        for eng in self._engines:
            try:
                eng.shutdown()
            except Exception:
                pass
        self._env_patch.stop()
        self._tmp.cleanup()

    def _make_ctx(self, runner, *, start_coordinator: bool = False) -> api.ServerContext:
        hub = sse.EventHub()
        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
        settings = settings_store.SettingsStore(store_path=self.home / "settings.json")
        eng = chat_engine.ChatEngine(
            rooms_root=self.home / "rooms",
            provider_registry=reg,
            settings_store=settings,
            event_hub=hub,
            turn_runner=runner,
            start_coordinator=start_coordinator,
        )
        self._engines.append(eng)
        return api.ServerContext(
            token="tok-m3",
            rooms_root=self.home / "rooms",
            providers=reg,
            settings=settings,
            hub=hub,
            engine=eng,
            dist_dir=None,
        )

    def _wait_turns_empty(self, eng: chat_engine.ChatEngine, room_id: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if eng.coordinator.is_director_busy(room_id) or eng.coordinator.has_in_flight(room_id):
                time.sleep(0.04)
                continue
            detail = eng.get_room_detail(room_id)
            if (
                not detail["active_turns"]
                and not eng.coordinator.is_director_busy(room_id)
                and not eng.coordinator.has_in_flight(room_id)
            ):
                return detail
            time.sleep(0.04)
        self.fail(f"Room {room_id} still has active turns after {timeout}s")


class TestQuestionsAndCrossFamily(_M3TestCase):
    def test_questions_triage_dedupe_and_operator_wakes(self) -> None:
        room: dict = {}
        q1, sim1 = questions.create_question(
            room,
            asker_kind="member",
            asker_member_id="m-a",
            title="是否保留兼容旧令牌格式?",
            body="检测到两种历史令牌格式",
            options=["向后兼容", "强制重登"],
            fallback_action="先按向后兼容推进",
        )
        self.assertEqual(q1["id"], "q1")
        self.assertEqual(q1["audience"], "director")
        self.assertEqual(sim1, [])

        q2, sim2 = questions.create_question(
            room,
            asker_kind="member",
            asker_member_id="m-b",
            title="是否保留兼容旧令牌格式?",
            body="同样遇到历史令牌格式兼容问题",
            fallback_action="先等待决定",
        )
        self.assertEqual(q2["id"], "q2")
        self.assertTrue(any(s["id"] == "q1" for s in sim2))

        questions.triage_question(room, "q2", action="dedupe", merge_into_id="q1")
        self.assertEqual(questions.find_question(room, "q2")["status"], "dismissed")
        self.assertIn("m-b", questions.find_question(room, "q1")["subscriber_member_ids"])

        questions.triage_question(room, "q1", action="escalate", director_note="涉及安全策略请拍板")
        self.assertEqual(questions.open_questions(room, audience="operator")[0]["id"], "q1")

        questions.answer_as_operator(room, "q1", answer_options=["向后兼容"], answer_text="补充单测")
        wakes = questions.collect_undelivered_wakes(room)
        self.assertEqual(set(wakes.keys()), {"m-a", "m-b"})
        self.assertIn("向后兼容", questions.format_answer_summary(wakes["m-a"][0]))
        questions.mark_delivered(room, "q1", "m-a")
        self.assertEqual(set(questions.collect_undelivered_wakes(room).keys()), {"m-b"})

    def test_cross_family_reviewer_distinguishes_codebuddy_models(self) -> None:
        members = [
            roster.make_member(name="Author", handle="author", driver_id="codebuddy", model="deepseek-v4-pro"),
            roster.make_member(name="SameFam", handle="same", driver_id="codebuddy", model="deepseek-v4.1-flash"),
            roster.make_member(name="GlmRev", handle="glm", driver_id="codebuddy", model="glm-5.4"),
            roster.make_member(name="BusyRev", handle="busy", driver_id="gemini", model="gemini-4-neon-xhigh"),
        ]
        members[1]["review_count"] = 0
        members[2]["review_count"] = 1
        members[3]["review_count"] = 0
        author_id = members[0]["id"]
        busy_id = members[3]["id"]
        chosen = chat_engine.pick_cross_family_reviewer(members, author_id, {busy_id})
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["handle"], "glm")


class TestUnattendedAndMemberWorktrees(_M3TestCase):
    def test_unattended_controls_director_steer_scorecard_and_memory_writeback(self) -> None:
        calls: list[dict] = []

        def runner(prov, *, prompt, system_prompt, **_kw):
            calls.append({"prompt": prompt, "sys": system_prompt})
            if prompt.startswith("## Director Check-In") and ("final swarm scorecard" in prompt.lower() or "time_limit" in prompt.lower() or "wrap-up" in prompt.lower()):
                return {
                    "ok": True,
                    "text": "最终验收成绩单：已完成核心模块。\n```council-action\n"
                    + json.dumps({"complete": {"summary": "v5 core done", "memory_notes": "记住：默认走 board 模式"}}, ensure_ascii=False)
                    + "\n```",
                    "usage": {},
                }
            if prompt.startswith("## Director Check-In"):
                return {
                    "ok": True,
                    "text": "巡检报告（仅在主管频道可见）。\n```council-action\n"
                    + json.dumps({
                        "steer": {"body": "请 @bob 加速收尾", "summary": "纠偏", "notify_all": False, "targets": ["@bob"]},
                        "triage_questions": [{"id": "q1", "action": "escalate", "director_note": "请人类确认"}],
                    }, ensure_ascii=False)
                    + "\n```",
                    "usage": {},
                }
            return {
                "ok": True,
                "text": "Bob 执行中。\n```council-action\n"
                + json.dumps({"ask": {"title": "是否上线?", "body": "已完成自测", "options": ["是", "否"], "fallback": "暂不发布"}}, ensure_ascii=False)
                + "\n```",
                "usage": {},
            }

        ctx = self._make_ctx(runner, start_coordinator=False)
        hdrs = {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-m3"}
        room = ctx.engine.create_room({
            "title": "Unattended Demo",
            "routing_mode": "board",
            "presence_dispatch": "lead",
            "members": [
                {"name": "Lead", "handle": "lead", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": True},
                {"name": "Bob", "handle": "bob", "driver_id": "codebuddy", "model": "glm-5.4", "read_only": True},
            ],
        })
        rid = room["id"]
        ws = Path(room["workspace"])

        # Start unattended with time limit only (no spend limit) + verify SwarmDock aliases extend/add_minutes & pause/resume_checkin.
        st, _, res = api.dispatch_request(
            "POST", f"/api/v2/rooms/{rid}/unattended", {}, hdrs,
            json.dumps({"action": "start", "time_limit_minutes": 60, "checkin_interval_minutes": 15}).encode(), ctx,
        )
        self.assertEqual(st, 200)
        end1 = res["unattended"]["ends_at"]
        self.assertIsNotNone(end1)

        st, _, res_ext = api.dispatch_request(
            "POST", f"/api/v2/rooms/{rid}/unattended", {}, hdrs,
            json.dumps({"action": "extend", "add_minutes": 60}).encode(), ctx,
        )
        self.assertEqual(st, 200)
        self.assertGreater(res_ext["unattended"]["ends_at"] - end1, 3500)

        st, _, res_pc = api.dispatch_request(
            "POST", f"/api/v2/rooms/{rid}/unattended", {}, hdrs,
            json.dumps({"action": "pause_checkin"}).encode(), ctx,
        )
        self.assertEqual(st, 200)
        self.assertTrue(res_pc["unattended"]["checkin_paused"])

        st, _, res_rc = api.dispatch_request(
            "POST", f"/api/v2/rooms/{rid}/unattended", {}, hdrs,
            json.dumps({"action": "resume_checkin"}).encode(), ctx,
        )
        self.assertEqual(st, 200)
        self.assertFalse(res_rc["unattended"]["checkin_paused"])

        # Bob asks a non-blocking question -> q1 created for director.
        ctx.engine.post_message(rid, {"text": "@bob 开始核查"})
        ctx.engine.coordinator.sweep_once(rid)
        detail = self._wait_turns_empty(ctx.engine, rid)
        self.assertEqual(len(detail["questions"]), 1)
        self.assertEqual(detail["questions"][0]["id"], "q1")
        self.assertEqual(detail["questions"][0]["audience"], "director")

        # Director check-in posts live STEER on main group board & escalates q1 to operator.
        ctx.engine._execute_director_checkin(rid, trigger="manual test", manual=True)
        detail = self._wait_turns_empty(ctx.engine, rid)
        steer_msgs = [m for m in detail["messages"] if m.get("signal") == "steer" and m.get("channel") == "group"]
        self.assertEqual(len(steer_msgs), 1)
        self.assertIn("加速收尾", steer_msgs[0]["text"])
        self.assertEqual(detail["questions"][0]["audience"], "operator")
        self.assertEqual(detail["room"]["open_operator_questions"], 1)

        # Operator answers q1 via REST endpoint.
        st, _, ans_res = api.dispatch_request(
            "POST", f"/api/v2/rooms/{rid}/questions/q1/answer", {}, hdrs,
            json.dumps({"answer_options": ["是"], "answer_text": "立即发布"}).encode(), ctx,
        )
        self.assertEqual(st, 200)
        self.assertEqual(ans_res["question"]["status"], "answered")

        # Force ends_at into the past -> coordinator triggers wrap-up Scorecard & writes .council/memory.md.
        with ctx.engine._get_room_lock(rid):
            data = ctx.engine._load_v2(rid)
            data["unattended"]["ends_at"] = time.time() - 5
            ctx.engine._save_v2(rid, data)
        ctx.engine.coordinator.sweep_once(rid)
        detail_end = self._wait_turns_empty(ctx.engine, rid)
        scorecards = [m for m in detail_end["messages"] if m.get("kind") == "scorecard"]
        self.assertEqual(len(scorecards), 1)
        self.assertEqual(detail_end["unattended"]["status"], "completed")
        mem_text = (ws / ".council" / "memory.md").read_text(encoding="utf-8")
        self.assertIn("记住：默认走 board 模式", mem_text)

    def test_persistent_member_worktree_diff_merge_and_backup_checkpoint(self) -> None:
        repo = self.tmp_path / "wt-repo"
        _init_repo(repo)

        def writer_runner(prov, *, prompt, cli_cwd=None, workspace=None, **_kw):
            target_dir = Path(cli_cwd or workspace)
            if "alice" in prompt.lower() or "feature_a" in prompt.lower():
                (target_dir / "feature_a.py").write_text("a = 10\n", encoding="utf-8")
                return {"ok": True, "text": "Alice 写入了 feature_a.py", "usage": {}}
            (target_dir / "feature_b.py").write_text("b = 20\n", encoding="utf-8")
            return {"ok": True, "text": "Bob 写入了 feature_b.py", "usage": {}}

        ctx = self._make_ctx(writer_runner, start_coordinator=False)
        hdrs = {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-m3"}
        room = ctx.engine.create_room({
            "title": "Worktree Room",
            "routing_mode": "board",
            "workspace": str(repo),
            "use_worktree": True,
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": False},
                {"name": "Bob", "handle": "bob", "driver_id": "codebuddy", "model": "glm-5.4", "read_only": False},
            ],
        })
        rid = room["id"]
        members = {m["handle"]: m["id"] for m in ctx.engine.get_room_detail(rid)["members"]}
        alice_id, bob_id = members["alice"], members["bob"]

        ctx.engine.post_message(rid, {"text": "@alice 实现 feature_a"})
        ctx.engine.post_message(rid, {"text": "@bob 实现 feature_b"})
        ctx.engine.coordinator.sweep_once(rid)
        detail = self._wait_turns_empty(ctx.engine, rid)

        # Both members wrote into their own persistent worktrees — main repo stays untouched!
        self.assertFalse((repo / "feature_a.py").exists())
        self.assertFalse((repo / "feature_b.py").exists())
        alice_m = next(m for m in detail["members"] if m["id"] == alice_id)
        bob_m = next(m for m in detail["members"] if m["id"] == bob_id)
        self.assertTrue(alice_m["worktree_branch"])
        self.assertTrue(bob_m["worktree_branch"])

        # Diff member branch shows feature_a.py with commits_ahead >= 1.
        st, _, diff_res = api.dispatch_request("GET", f"/api/v2/rooms/{rid}/diff", {"scope": [f"member:{alice_id}"]}, hdrs, None, ctx)
        self.assertEqual(st, 200)
        self.assertGreaterEqual(diff_res["commits_ahead"], 1)
        self.assertTrue(any(f["path"] == "feature_a.py" for f in diff_res["files"]))

        # Merge Alice's worktree -> creates backup checkpoint + lands feature_a.py in main repo!
        st, _, merge_res = api.dispatch_request(
            "POST", f"/api/v2/rooms/{rid}/worktree/merge", {}, hdrs,
            json.dumps({"member_id": alice_id}).encode(), ctx,
        )
        self.assertEqual(st, 200)
        self.assertTrue(merge_res["ok"])
        self.assertTrue((repo / "feature_a.py").is_file())
        self.assertTrue(ctx.engine.list_checkpoints(rid))

        # Persistent worktree directory stays alive after merge.
        self.assertTrue(Path(alice_m["worktree_path"]).is_dir())


class TestQueueHealthAndCompareWorkspaces(_M3TestCase):
    def _events(self, ctx: api.ServerContext, room_id: str, event_type: str | None = None) -> list[dict]:
        buf = list(ctx.hub._room_buffers.get(room_id) or [])
        if event_type is None:
            return buf
        return [ev for ev in buf if ev.get("type") == event_type]

    def _wait_compare_done(self, eng: chat_engine.ChatEngine, room_id: str, expected_assistant_msgs: int, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            detail = eng.get_room_detail(room_id)
            assistant_msgs = [m for m in detail["messages"] if m.get("role") == "assistant"]
            if len(assistant_msgs) >= expected_assistant_msgs and not detail["active_turns"] and detail["room"]["status"] != "running":
                return detail
            time.sleep(0.04)
        self.fail(f"Compare room {room_id} did not finish {expected_assistant_msgs} replies within {timeout}s")

    def test_non_git_same_room_writable_turns_queue_without_timeout_or_health_penalty(self) -> None:
        ws = self.tmp_path / "plain-queue-ws"
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "app.py").write_text("v = 0\n", encoding="utf-8")

        state_lock = threading.Lock()
        in_flight = 0
        max_in_flight = 0
        first_entered = threading.Event()
        second_seen = []

        def runner(prov, *, prompt, cli_cwd=None, workspace=None, **_kw):
            nonlocal in_flight, max_in_flight
            with state_lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                order = len(second_seen) + 1
                second_seen.append(order)
            if order == 1:
                first_entered.set()
                time.sleep(0.25)
            else:
                time.sleep(0.05)
            target = Path(cli_cwd or workspace)
            (target / f"out_{order}.txt").write_text(f"ok-{order}\n", encoding="utf-8")
            with state_lock:
                in_flight -= 1
            return {"ok": True, "text": f"done {order}", "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=False)
        room = ctx.engine.create_room({
            "title": "Queue NonGit Room",
            "routing_mode": "board",
            "workspace": str(ws),
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": False},
                {"name": "Bob", "handle": "bob", "driver_id": "codebuddy", "model": "glm-5.4", "read_only": False},
            ],
        })
        rid = room["id"]
        detail0 = ctx.engine.get_room_detail(rid)
        alice = next(m for m in detail0["members"] if m["handle"] == "alice")
        bob = next(m for m in detail0["members"] if m["handle"] == "bob")

        results: dict[str, dict] = {}
        t1 = threading.Thread(target=lambda: results.setdefault("alice", ctx.engine._execute_member_turn(rid, alice, channel="group")))
        t2 = threading.Thread(target=lambda: results.setdefault("bob", ctx.engine._execute_member_turn(rid, bob, channel="group")))
        t1.start()
        self.assertTrue(first_entered.wait(timeout=5.0))
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)

        self.assertEqual(max_in_flight, 1)
        self.assertTrue(results["alice"]["ok"])
        self.assertTrue(results["bob"]["ok"])

        detail = ctx.engine.get_room_detail(rid)
        for m in detail["members"]:
            self.assertEqual(m.get("health_state", "ok"), "ok")
            self.assertEqual(int(m.get("consecutive_failures") or 0), 0)
        failed_msgs = [m for m in detail["messages"] if m.get("status") == "failed"]
        self.assertEqual(failed_msgs, [])

        step_events = self._events(ctx, rid, "turn_step")
        self.assertTrue(any((ev.get("data") or {}).get("step", {}).get("id") == "ws-queue" for ev in step_events))

    def test_non_git_queued_turn_cancels_promptly_without_health_penalty(self) -> None:
        ws = self.tmp_path / "plain-cancel-ws"
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "app.py").write_text("v = 0\n", encoding="utf-8")

        alice_entered = threading.Event()
        alice_release = threading.Event()
        bob_ran = threading.Event()

        def runner(prov, *, prompt, **_kw):
            if "alice" in prompt.lower() or not alice_entered.is_set():
                alice_entered.set()
                alice_release.wait(timeout=5.0)
                return {"ok": True, "text": "alice done", "usage": {}}
            bob_ran.set()
            return {"ok": True, "text": "bob should not run", "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=False)
        room = ctx.engine.create_room({
            "title": "Queue Cancel Room",
            "routing_mode": "board",
            "workspace": str(ws),
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": False},
                {"name": "Bob", "handle": "bob", "driver_id": "codebuddy", "model": "glm-5.4", "read_only": False},
            ],
        })
        rid = room["id"]
        detail0 = ctx.engine.get_room_detail(rid)
        alice = next(m for m in detail0["members"] if m["handle"] == "alice")
        bob = next(m for m in detail0["members"] if m["handle"] == "bob")

        results: dict[str, dict] = {}
        t1 = threading.Thread(target=lambda: results.setdefault("alice", ctx.engine._execute_member_turn(rid, alice, channel="group")))
        t2 = threading.Thread(target=lambda: results.setdefault("bob", ctx.engine._execute_member_turn(rid, bob, channel="group")))
        t1.start()
        self.assertTrue(alice_entered.wait(timeout=5.0))
        t2.start()

        # Wait until Bob emits the workspace_queue waiting step.
        deadline = time.monotonic() + 5.0
        bob_queued = False
        while time.monotonic() < deadline:
            step_events = self._events(ctx, rid, "turn_step")
            if any(
                (ev.get("data") or {}).get("member_id") == bob["id"]
                and (ev.get("data") or {}).get("step", {}).get("id") == "ws-queue"
                for ev in step_events
            ):
                bob_queued = True
                break
            time.sleep(0.02)
        self.assertTrue(bob_queued, "Bob never entered workspace_queue wait state")

        t0 = time.monotonic()
        stopped = ctx.engine.stop_turns(rid, bob["id"])
        self.assertEqual(stopped, 1)
        t2.join(timeout=2.0)
        elapsed = time.monotonic() - t0
        self.assertFalse(t2.is_alive(), "Queued Bob turn did not cancel promptly")
        self.assertLess(elapsed, 2.0)
        self.assertFalse(bob_ran.is_set())
        self.assertTrue(results["bob"].get("cancelled"))

        alice_release.set()
        t1.join(timeout=5.0)
        self.assertTrue(results["alice"]["ok"])

        detail = ctx.engine.get_room_detail(rid)
        bob_after = next(m for m in detail["members"] if m["id"] == bob["id"])
        self.assertEqual(bob_after.get("health_state", "ok"), "ok")
        self.assertEqual(int(bob_after.get("consecutive_failures") or 0), 0)
        self.assertEqual([m for m in detail["messages"] if m.get("status") == "failed"], [])
        self.assertTrue(any((ev.get("data") or {}).get("member_id") == bob["id"] for ev in self._events(ctx, rid, "turn_cancelled")))

    def test_workspace_lock_error_does_not_trip_health_circuit_breaker(self) -> None:
        ws = self.tmp_path / "lock-err-ws"
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")

        # Verify workspace_lock itself raises typed WorkspaceLockTimeout on alive contention.
        with worktree_dag.workspace_lock(ws, room_id="other-room", timeout=0.0):
            with self.assertRaises(worktree_dag.WorkspaceLockTimeout):
                with worktree_dag.workspace_lock(ws, room_id="test-room", timeout=0.0):
                    pass

        ctx = self._make_ctx(lambda *a, **kw: {"ok": True, "text": "unused", "usage": {}}, start_coordinator=False)
        room = ctx.engine.create_room({
            "title": "Lock Error Room",
            "routing_mode": "board",
            "workspace": str(ws),
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": False},
            ],
        })
        rid = room["id"]
        alice = ctx.engine.get_room_detail(rid)["members"][0]

        def always_timeout(*_a, **_kw):
            raise worktree_dag.WorkspaceLockTimeout(f"Workspace {ws} is currently locked by room 'other' (pid {os.getpid()}).")

        # Trigger twice (normal failures >= 2 would trip circuit breaker into 'failing').
        with mock.patch.object(worktree_dag, "workspace_lock", side_effect=always_timeout):
            r1 = ctx.engine._execute_member_turn(rid, alice, channel="group")
            r2 = ctx.engine._execute_member_turn(rid, alice, channel="group")

        self.assertFalse(r1["ok"])
        self.assertFalse(r2["ok"])
        detail = ctx.engine.get_room_detail(rid)
        alice_after = detail["members"][0]
        self.assertEqual(alice_after.get("health_state", "ok"), "ok")
        self.assertEqual(int(alice_after.get("consecutive_failures") or 0), 0)
        self.assertIsNone(alice_after.get("last_error_kind"))
        failed_msgs = [m for m in detail["messages"] if m.get("status") == "failed"]
        self.assertEqual(len(failed_msgs), 2)

    def test_reset_health_via_update_member(self) -> None:
        ctx = self._make_ctx(lambda *a, **kw: {"ok": True, "text": "ok", "usage": {}}, start_coordinator=False)
        room = ctx.engine.create_room({
            "title": "Health Reset Room",
            "routing_mode": "board",
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True},
                {"name": "Bob", "handle": "bob", "driver_id": "codebuddy", "model": "glm-5.4"},
            ],
        })
        rid = room["id"]
        detail0 = ctx.engine.get_room_detail(rid)
        alice_id = next(m["id"] for m in detail0["members"] if m["handle"] == "alice")
        bob_id = next(m["id"] for m in detail0["members"] if m["handle"] == "bob")

        with ctx.engine._get_room_lock(rid):
            data = ctx.engine._load_v2(rid)
            for m in data["members"]:
                m["health_state"] = "failing"
                m["cooldown_until"] = time.time() + 600
                m["consecutive_failures"] = 3
                m["last_error_kind"] = "cli_error"
            ctx.engine._save_v2(rid, data)

        snap_a = ctx.engine.update_member(rid, alice_id, {"reset_health": True})
        snap_b = ctx.engine.update_member(rid, bob_id, {"health_state": "ok"})

        for snap in (snap_a, snap_b):
            self.assertEqual(snap["health_state"], "ok")
            self.assertIsNone(snap["cooldown_until"])
            self.assertEqual(snap["consecutive_failures"], 0)
            self.assertIsNone(snap["last_error_kind"])

        ev_ids = {(ev.get("data") or {}).get("member_id") for ev in self._events(ctx, rid, "member_status_updated")}
        self.assertEqual(ev_ids, {alice_id, bob_id})

    def test_compare_mode_isolated_copies_non_git_concurrent_and_diff(self) -> None:
        ws = self.tmp_path / "plain-compare-ws"
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "app.py").write_text("base = 1\n", encoding="utf-8")
        nm = ws / "node_modules"
        nm.mkdir()
        (nm / "skip.js").write_text("module.exports = 1;\n", encoding="utf-8")

        barrier = threading.Barrier(2, timeout=5.0)
        seen: dict[str, dict] = {}
        seen_lock = threading.Lock()

        def runner(prov, *, prompt, system_prompt, cli_cwd=None, workspace=None, read_only=False, **_kw):
            target = Path(cli_cwd or workspace)
            if not read_only:
                barrier.wait()
                is_gpt = "GPT-6.3-Astra-High" in system_prompt
                tag = "gpt" if is_gpt else "deepseek"
                (target / "app.py").write_text(f"base = 1\nwinner = '{tag}'\n", encoding="utf-8")
                (target / f"{tag}.txt").write_text(f"from {tag}\n", encoding="utf-8")
                with seen_lock:
                    seen[tag] = {"cwd": target, "sys": system_prompt, "read_only": read_only}
                return {"ok": True, "text": f"{tag} edited", "usage": {}}
            with seen_lock:
                seen.setdefault("ro", {"cwd": target, "read_only": read_only})
            return {"ok": True, "text": "read-only reply", "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=False)
        room = ctx.engine.create_room({
            "title": "Compare Plain Room",
            "routing_mode": "compare",
            "workspace": str(ws),
            "members": [
                {"name": "GPT-6.3-Astra-High", "handle": "gpt", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "read_only": False},
                {"name": "DeepSeek-V4.1-Flash-High", "handle": "deepseek", "driver_id": "codebuddy", "model": "glm-5.4", "read_only": False},
            ],
        })
        rid = room["id"]
        self.assertTrue(room["use_worktree"], "compare rooms should default use_worktree=True")

        ctx.engine.post_message(rid, {"text": "实现一个版本"})
        detail = self._wait_compare_done(ctx.engine, rid, 2)

        # Wait for routing thread to settle completely.
        self.assertEqual(set(seen.keys()), {"gpt", "deepseek"})
        self.assertEqual((ws / "app.py").read_text(encoding="utf-8"), "base = 1\n")
        self.assertFalse((ws / "gpt.txt").exists())
        self.assertFalse((ws / "deepseek.txt").exists())

        for tag, dir_label in (("gpt", "GPT-6.3-Astra-High"), ("deepseek", "DeepSeek-V4.1-Flash-High")):
            cwd = seen[tag]["cwd"]
            self.assertEqual(cwd, (ws / "council-compare" / rid / dir_label).resolve())
            self.assertFalse((cwd / "node_modules").exists())
            self.assertIn(str(cwd), seen[tag]["sys"])

        gpt_m = next(m for m in detail["members"] if m["name"] == "GPT-6.3-Astra-High")
        ds_m = next(m for m in detail["members"] if m["name"] == "DeepSeek-V4.1-Flash-High")
        self.assertEqual(gpt_m["compare_dir"], str(seen["gpt"]["cwd"]))
        self.assertEqual(ds_m["compare_dir"], str(seen["deepseek"]["cwd"]))

        gpt_diff = ctx.engine.get_diff(rid, f"member:{gpt_m['id']}")
        ds_diff = ctx.engine.get_diff(rid, f"member:{ds_m['id']}")
        self.assertTrue(any(f["path"] == "gpt.txt" for f in gpt_diff["files"]))
        self.assertFalse(any(f["path"] == "deepseek.txt" for f in gpt_diff["files"]))
        self.assertTrue(any(f["path"] == "deepseek.txt" for f in ds_diff["files"]))
        self.assertFalse(any(f["path"] == "gpt.txt" for f in ds_diff["files"]))

        # Verify explicit use_worktree=False forces read_only=True in compare mode.
        seen.clear()
        ro_room = ctx.engine.create_room({
            "title": "Compare ReadOnly Room",
            "routing_mode": "compare",
            "workspace": str(ws),
            "use_worktree": False,
            "members": [
                {"name": "GPT-6.3-Astra-High", "handle": "gpt", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "read_only": False},
            ],
        })
        ctx.engine.post_message(ro_room["id"], {"text": "只读对比"})
        self._wait_compare_done(ctx.engine, ro_room["id"], 1)
        self.assertTrue(seen["ro"]["read_only"])

    def test_compare_mode_isolated_worktrees_git_concurrent_clean_status(self) -> None:
        repo = self.tmp_path / "concil测试"
        _init_repo(repo)

        barrier = threading.Barrier(2, timeout=5.0)
        seen: dict[str, dict] = {}
        seen_lock = threading.Lock()

        def runner(prov, *, prompt, system_prompt, cli_cwd=None, workspace=None, **_kw):
            target = Path(cli_cwd or workspace)
            barrier.wait()
            tag = "ds" if "DeepSeek-V4.1-Flash-High" in system_prompt else "qwen"
            (target / "app.py").write_text(f"base = 1\nchoice = '{tag}'\n", encoding="utf-8")
            with seen_lock:
                seen[tag] = {"cwd": target, "sys": system_prompt}
            return {"ok": True, "text": f"{tag} committed", "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=False)
        room = ctx.engine.create_room({
            "title": "Compare Git Room",
            "routing_mode": "compare",
            "workspace": str(repo),
            "members": [
                {"name": "DeepSeek-V4.1-Flash-High", "handle": "ds", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "read_only": False},
                {"name": "通义千问-测试", "handle": "qwen", "driver_id": "codebuddy", "model": "glm-5.4", "read_only": False},
            ],
        })
        rid = room["id"]
        self.assertTrue(room["use_worktree"])

        ctx.engine.post_message(rid, {"text": "并发修改 app.py"})
        detail = self._wait_compare_done(ctx.engine, rid, 2)

        self.assertEqual(set(seen.keys()), {"ds", "qwen"})
        self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "base = 1\n")
        self.assertEqual(_git(repo, "status", "--porcelain"), "")
        self.assertFalse((repo / ".gitignore").exists())

        exclude_file = repo / ".git" / "info" / "exclude"
        self.assertIn("council-compare/", exclude_file.read_text(encoding="utf-8"))

        ds_m = next(m for m in detail["members"] if m["name"] == "DeepSeek-V4.1-Flash-High")
        qwen_m = next(m for m in detail["members"] if m["name"] == "通义千问-测试")
        self.assertTrue(ds_m["worktree_branch"].startswith("council/compare-"))
        self.assertTrue(qwen_m["worktree_branch"].startswith("council/compare-"))
        self.assertTrue(ds_m["worktree_branch"].isascii())
        self.assertTrue(qwen_m["worktree_branch"].isascii())
        self.assertEqual(Path(ds_m["compare_dir"]).resolve(), (repo / "council-compare" / rid / "DeepSeek-V4.1-Flash-High").resolve())
        self.assertEqual(Path(qwen_m["compare_dir"]).resolve(), (repo / "council-compare" / rid / "通义千问-测试").resolve())

        ds_diff = ctx.engine.get_diff(rid, f"member:{ds_m['id']}")
        qwen_diff = ctx.engine.get_diff(rid, f"member:{qwen_m['id']}")
        self.assertGreaterEqual(ds_diff["commits_ahead"], 1)
        self.assertGreaterEqual(qwen_diff["commits_ahead"], 1)
        self.assertTrue(any(f["path"] == "app.py" and "choice = 'ds'" in f["patch"] for f in ds_diff["files"]))
        self.assertTrue(any(f["path"] == "app.py" and "choice = 'qwen'" in f["patch"] for f in qwen_diff["files"]))


class TestRoomPinning(_M3TestCase):
    def test_room_pin_persistence_and_pin_first_sorting(self) -> None:
        ctx = self._make_ctx(lambda *a, **kw: {"ok": True, "text": "ok", "usage": {}}, start_coordinator=False)
        r1 = ctx.engine.create_room({"title": "Older Room", "routing_mode": "board"})
        time.sleep(0.02)
        r2 = ctx.engine.create_room({"title": "Newer Room", "routing_mode": "board"})
        self.assertGreater(r2["updated_at"], r1["updated_at"])
        self.assertEqual([r["id"] for r in ctx.engine.list_rooms()], [r2["id"], r1["id"]])

        orig_r1_updated = r1["updated_at"]
        pinned_r1 = ctx.engine.update_room(r1["id"], {"pinned": True})
        self.assertTrue(pinned_r1["pinned"])
        self.assertIsNotNone(pinned_r1["pinned_at"])
        self.assertGreater(pinned_r1["pinned_at"], 0)
        self.assertEqual(pinned_r1["updated_at"], orig_r1_updated)

        rooms_after_pin = ctx.engine.list_rooms()
        self.assertEqual([r["id"] for r in rooms_after_pin], [r1["id"], r2["id"]])
        self.assertTrue(rooms_after_pin[0]["pinned"])
        self.assertGreater(rooms_after_pin[0]["pinned_at"], 0)
        self.assertEqual(rooms_after_pin[0]["updated_at"], orig_r1_updated)

        unpinned_r1 = ctx.engine.update_room(r1["id"], {"pinned": False})
        self.assertFalse(unpinned_r1["pinned"])
        self.assertIsNone(unpinned_r1["pinned_at"])
        self.assertEqual(unpinned_r1["updated_at"], orig_r1_updated)

        rooms_after_unpin = ctx.engine.list_rooms()
        self.assertEqual([r["id"] for r in rooms_after_unpin], [r2["id"], r1["id"]])
        self.assertFalse(rooms_after_unpin[1]["pinned"])
        self.assertIsNone(rooms_after_unpin[1]["pinned_at"])
        self.assertEqual(rooms_after_unpin[1]["updated_at"], orig_r1_updated)


if __name__ == "__main__":
    unittest.main()
