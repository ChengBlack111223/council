"""Unit tests for Milestone 2: board protocol, dual-cursor async coordinator, logs, read tracking, and templates."""
from __future__ import annotations

import json
import os
from pathlib import Path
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

from council_server import api, board_protocol, chat_engine, providers, roster, settings_store, sse  # noqa: E402


class _BoardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="council-m2-test-")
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

    def _make_ctx(self, runner, *, start_coordinator: bool = True) -> api.ServerContext:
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
            token="tok-m2",
            rooms_root=self.home / "rooms",
            providers=reg,
            settings=settings,
            hub=hub,
            engine=eng,
            dist_dir=None,
        )

    def _wait_idle(self, eng: chat_engine.ChatEngine, room_id: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            detail = eng.get_room_detail(room_id)
            if not detail["active_turns"] and detail["room"]["status"] != "running":
                return detail
            time.sleep(0.04)
        self.fail(f"Room {room_id} did not become idle within {timeout}s")


class TestBoardProtocolAndRoster(_BoardTestCase):
    def test_handles_operator_mention_and_backfill(self) -> None:
        used: set[str] = set()
        h1 = roster.make_handle("前端工程师", "codebuddy", "deepseek-v4-pro", used)
        used.add(h1)
        h2 = roster.make_handle("前端工程师", "codebuddy", "deepseek-v4-pro", used)
        self.assertNotEqual(h1, h2)
        self.assertLessEqual(len(h1), 24)
        self.assertLessEqual(len(h2), 24)
        self.assertTrue(roster.make_handle("operator", "codebuddy").endswith("-1"))

        legacy_members = [
            {"id": "m-1", "name": "Alice", "driver_id": "codebuddy", "last_seen_seq": 5, "joined_seq": 1},
            {"id": "m-2", "name": "Bob", "driver_id": "gemini", "joined_seq": 2},
        ]
        roster.ensure_member_board_fields(legacy_members)
        self.assertEqual(legacy_members[0]["last_read_seq"], 5)
        self.assertEqual(legacy_members[0]["last_woken_seq"], 5)
        self.assertEqual(legacy_members[0]["health_state"], "ok")
        self.assertEqual(legacy_members[1]["last_read_seq"], 2)
        self.assertTrue(legacy_members[0]["handle"])

        self.assertTrue(roster.detect_operator_mention("请 @operator 确认方案"))
        self.assertTrue(roster.detect_operator_mention("麻烦 @我 看下"))
        self.assertFalse(roster.detect_operator_mention("email alice@operator.com"))
        self.assertFalse(roster.detect_operator_mention("hello @username"))

    def test_parse_board_reply_valid_malformed_and_director_gating(self) -> None:
        long_status = "x" * 200
        raw = (
            "已完成核心实现，请 @bob 帮忙审查。\n\n"
            "```council-action\n"
            + json.dumps({
                "status_line": f"  已完成   单测 {long_status}",
                "reply_to_seq": 12,
                "signal": "breakthrough",
                "ask": {"title": "是否迁移旧格式?", "body": "检测到两种格式", "fallback": "先兼容"},
                "steer": {"body": "全员注意", "notify_all": True},
                "complete": {"summary": "done"},
            }, ensure_ascii=False)
            + "\n```\n"
        )
        member_parsed = board_protocol.parse_board_reply(raw, is_director=False)
        self.assertEqual(member_parsed["body"], "已完成核心实现，请 @bob 帮忙审查。")
        self.assertEqual(len(member_parsed["status_line"]), 140)
        self.assertEqual(member_parsed["reply_to_seq"], 12)
        self.assertEqual(member_parsed["signal"], "milestone")
        self.assertEqual(member_parsed["ask"]["title"], "是否迁移旧格式?")
        self.assertIsNone(member_parsed["steer"])
        self.assertIsNone(member_parsed["complete"])

        director_parsed = board_protocol.parse_board_reply(raw, is_director=True)
        self.assertEqual(director_parsed["steer"]["body"], "全员注意")
        self.assertEqual(director_parsed["complete"]["summary"], "done")

        # Malformed JSON never throws and preserves readable body.
        bad = "正常正文\n```council-action\n{bad json\n```"
        bad_parsed = board_protocol.parse_board_reply(bad)
        self.assertEqual(bad_parsed["body"], "正常正文")
        self.assertIsNone(bad_parsed["raw_action"])

        # Legacy STATUS / NEXT fallback works cleanly.
        legacy = "分析完毕。\nNEXT: @bob\nSTATUS: DONE"
        leg_parsed = board_protocol.parse_board_reply(legacy)
        self.assertEqual(leg_parsed["body"], "分析完毕。")
        self.assertEqual(leg_parsed["status_tag"], "DONE")
        self.assertTrue(leg_parsed["next_targets"])

    def test_build_board_context_guarantees_human_message_and_hides_peer_tools(self) -> None:
        m1 = roster.make_member(name="Alice", handle="alice", driver_id="codebuddy", is_lead=True, catchup_budget_chars=500)
        m2 = roster.make_member(name="Bob", handle="bob", driver_id="gemini", catchup_budget_chars=500)
        room = {
            "id": "r1",
            "title": "Board Demo",
            "task": "Ship v5",
            "members": [m1, m2],
            "messages": [
                {"seq": 1, "role": "human", "channel": "group", "text": "HUMAN_CRITICAL_REQUIREMENT_888"},
                {
                    "seq": 2,
                    "role": "assistant",
                    "channel": "group",
                    "member_id": m2["id"],
                    "member_name": "Bob",
                    "text": "PEER_BOARD_SUMMARY " + ("y" * 1200),
                    "steps": [{"tool": "bash", "command": "SECRET_TOOL_STEP_999"}],
                    "thinking": "SECRET_THINKING_999",
                },
                {
                    "seq": 3,
                    "role": "assistant",
                    "channel": "group",
                    "member_id": m2["id"],
                    "member_name": "Bob",
                    "text": "NEWEST_PEER_NOTE",
                    "steps": [{"tool": "read", "path": "ANOTHER_TOOL_LEAK"}],
                },
            ],
        }
        prompt = board_protocol.build_board_context(room, m1, wake_reason="test")
        self.assertIn("HUMAN_CRITICAL_REQUIREMENT_888", prompt)
        self.assertIn("NEWEST_PEER_NOTE", prompt)
        self.assertNotIn("SECRET_TOOL_STEP_999", prompt)
        self.assertNotIn("SECRET_THINKING_999", prompt)
        self.assertNotIn("ANOTHER_TOOL_LEAK", prompt)


class TestBoardCoordinatorLogsReadAndTemplates(_BoardTestCase):
    def test_dual_cursor_batching_silent_post_no_self_wake_and_logs(self) -> None:
        calls: list[tuple[str, str]] = []
        bob_started = threading.Event()
        bob_release = threading.Event()
        lock = threading.Lock()

        def runner(prov, *, prompt, system_prompt, **_kw):
            name = system_prompt.split(" participating")[0].replace("You are ", "").strip()
            with lock:
                calls.append((name, prompt))
                n = len(calls)
            if name == "Bob" and n == 1:
                bob_started.set()
                bob_release.wait(timeout=5.0)
                return {
                    "ok": True,
                    "text": "Bob 完成了初步分析（不 @ 任何人）。\n```council-action\n{\"status_line\": \"Bob 分析中\", \"signal\": \"milestone\"}\n```",
                    "thinking": "BOB_PRIVATE_THINKING",
                    "steps": [{"id": "s1", "kind": "read", "path": "app.py", "status": "done"}],
                    "usage": {"input_tokens": 100, "output_tokens": 50},
                }
            if name == "Bob" and n >= 2:
                return {"ok": True, "text": "Bob 合并回应两条提及。", "usage": {}}
            return {"ok": True, "text": "Alice 静默进展更新。", "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=False)
        room = ctx.engine.create_room({
            "title": "Async Batch",
            "routing_mode": "board",
            "presence_dispatch": "lead",
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "is_lead": True},
                {"name": "Bob", "handle": "bob", "driver_id": "codebuddy"},
            ],
        })
        rid = room["id"]
        members = {m["name"]: m["id"] for m in ctx.engine.get_room_detail(rid)["members"]}
        alice_id, bob_id = members["Alice"], members["Bob"]

        # Silent post (no @mention) + system card (wake_member_ids=[]) wake nobody!
        with ctx.engine._get_room_lock(rid):
            data = ctx.engine._load_v2(rid)
            ctx.engine._append_message(
                data,
                role="assistant",
                member_id=alice_id,
                member_name="Alice",
                text="普通进展，不吵任何人",
                wake_member_ids=[],
                status="done",
            )
            ctx.engine._append_message(
                data,
                role="system",
                kind="notice",
                text="系统卡片展示 @alice @bob 但不应唤醒",
                wake_member_ids=[],
            )
            ctx.engine._save_v2(rid, data)
        dispatched_none = ctx.engine.coordinator.sweep_once(rid)
        self.assertEqual(dispatched_none, [])

        # Human wakes Bob -> Bob blocks mid-turn while 2 more @bob messages arrive.
        ctx.engine.post_message(rid, {"text": "@bob 开始第一步"})
        self.assertTrue(ctx.engine.coordinator.sweep_once(rid))
        self.assertTrue(bob_started.wait(timeout=3.0))

        # Two mentions queued while Bob is busy must be batched into ONE wake!
        ctx.engine.post_message(rid, {"text": "@bob 补充需求一"})
        ctx.engine.post_message(rid, {"text": "@bob 补充需求二"})
        self.assertEqual(ctx.engine.coordinator.sweep_once(rid), [])

        bob_release.set()
        # Wait for Bob's first turn to exit before running second sweep.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if not ctx.engine.get_room_detail(rid)["active_turns"]:
                break
            time.sleep(0.03)
        dispatched_second = ctx.engine.coordinator.sweep_once(rid)
        self.assertEqual(dispatched_second, [(rid, bob_id)])
        # Wait for Bob's second turn to exit, then run one sweep (since start_coordinator=False) to transition status->idle.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if not ctx.engine.get_room_detail(rid)["active_turns"]:
                break
            time.sleep(0.03)
        ctx.engine.coordinator.sweep_once(rid)
        detail = self._wait_idle(ctx.engine, rid)

        bob_calls = [p for n, p in calls if n == "Bob"]
        self.assertEqual(len(bob_calls), 2)
        self.assertIn("补充需求一", bob_calls[1])
        self.assertIn("补充需求二", bob_calls[1])

        # Verify private JSONL log API captured thinking + tool steps without leaking into board body!
        hdrs = {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-m2"}
        st, _, log_res = api.dispatch_request("GET", f"/api/v2/rooms/{rid}/members/{bob_id}/logs", {"limit": ["10"]}, hdrs, None, ctx)
        self.assertEqual(st, 200)
        self.assertEqual(len(log_res["logs"]), 2)
        self.assertEqual(log_res["logs"][0]["thinking"], "BOB_PRIVATE_THINKING")
        self.assertEqual(log_res["logs"][0]["steps"][0]["path"], "app.py")

        # Verify milestone signal & status_line persisted on Bob's turn.
        bob_member = next(m for m in detail["members"] if m["id"] == bob_id)
        self.assertEqual(bob_member["status_line"], "Bob 分析中")
        bob_msg = next(m for m in detail["messages"] if m.get("member_id") == bob_id)
        self.assertEqual(bob_msg["signal"], "milestone")
        self.assertEqual(bob_msg["wake_member_ids"], [])

        # Verify POST /read monotonically updates user_last_read_seq clamped to next_seq - 1.
        st, _, read_res = api.dispatch_request(
            "POST", f"/api/v2/rooms/{rid}/read", {}, hdrs,
            json.dumps({"last_read_seq": 9999}).encode(), ctx,
        )
        self.assertEqual(st, 200)
        max_seq = max(m["seq"] for m in detail["messages"])
        self.assertEqual(read_res["user_last_read_seq"], max_seq)

    def test_templates_crud_and_hop_limit_pause(self) -> None:
        hdrs = {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-m2"}

        def ping_pong_runner(prov, *, prompt, system_prompt, **_kw):
            name = system_prompt.split(" participating")[0].replace("You are ", "").strip()
            target = "@bob" if name == "Alice" else "@alice"
            return {"ok": True, "text": f"交接给 {target}", "usage": {}}

        ctx = self._make_ctx(ping_pong_runner, start_coordinator=False)
        ctx.engine.coordinator._member_cooldown_sec = 0.0
        ctx.engine.coordinator._max_presence_hops = 3

        # 3 built-in templates protected from delete; custom template CRUD works.
        st, _, tpls = api.dispatch_request("GET", "/api/v2/templates", {}, hdrs, None, ctx)
        self.assertEqual(st, 200)
        self.assertGreaterEqual(len(tpls["templates"]), 3)
        st_del_bi, _, _ = api.dispatch_request("DELETE", "/api/v2/templates/tpl-fullstack", {}, hdrs, None, ctx)
        self.assertEqual(st_del_bi, 400)

        st_create, _, created = api.dispatch_request(
            "POST", "/api/v2/templates", {}, hdrs,
            json.dumps({
                "name": "自定义测试队",
                "description": "测试用",
                "routing_mode": "board",
                "presence_dispatch": "lead",
                "members": [{"name": "A", "driver_preference": "codebuddy", "is_lead": True}],
            }).encode(),
            ctx,
        )
        self.assertEqual(st_create, 201)
        tid = created["template"]["id"]
        st_del, _, _ = api.dispatch_request("DELETE", f"/api/v2/templates/{tid}", {}, hdrs, None, ctx)
        self.assertEqual(st_del, 200)

        # Hop limit stops infinite @Alice <-> @Bob loop and emits exactly one hop_limit system card.
        room = ctx.engine.create_room({
            "title": "PingPong",
            "routing_mode": "board",
            "presence_dispatch": "lead",
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "is_lead": True},
                {"name": "Bob", "handle": "bob", "driver_id": "codebuddy"},
            ],
        })
        rid = room["id"]
        ctx.engine.post_message(rid, {"text": "开始互评"})
        for _ in range(10):
            ctx.engine.coordinator.sweep_once(rid)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and ctx.engine.get_room_detail(rid)["active_turns"]:
                time.sleep(0.03)
        detail = ctx.engine.get_room_detail(rid)
        hop_msgs = [m for m in detail["messages"] if m.get("kind") == "hop_limit"]
        self.assertEqual(len(hop_msgs), 1)
        self.assertEqual(hop_msgs[0]["wake_member_ids"], [])
        self.assertEqual(detail["room"]["status"], "idle")

        # Presence dispatch switches cleanly between lead and roundtable.
        ctx.engine.update_room(rid, {"presence_dispatch": "roundtable"})
        self.assertEqual(ctx.engine.get_room_detail(rid)["room"]["presence_dispatch"], "roundtable")


if __name__ == "__main__":
    unittest.main()
