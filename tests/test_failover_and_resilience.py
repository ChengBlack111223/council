"""Unit tests for Milestone 4: error classification, retries, circuit breaker, auto-recovery, and smooth model hot-swap."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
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

from council_server import api, chat_engine, providers, settings_store, sse  # noqa: E402


class _M4TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="council-m4-test-")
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
            token="tok-m4",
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
            if not eng.coordinator.is_director_busy(room_id) and not eng.coordinator.has_in_flight(room_id):
                detail = eng.get_room_detail(room_id)
                if (
                    not detail["active_turns"]
                    and not eng.coordinator.is_director_busy(room_id)
                    and not eng.coordinator.has_in_flight(room_id)
                ):
                    return detail
            time.sleep(0.03)
        self.fail(f"Room {room_id} still has active turns after {timeout}s")


class TestErrorClassificationAndRetries(unittest.TestCase):
    def test_classify_all_seven_causes_and_reset_parsing(self) -> None:
        future_dt = (datetime.now(timezone.utc) + timedelta(minutes=25)).replace(microsecond=0)
        future_iso = future_dt.isoformat().replace("+00:00", "Z")

        # 1. usage_limit with ISO8601 reset timestamp + HTTP 429 extraction
        r_ul = providers.classify_provider_error("codex", f"HTTP 429: rate limit exceeded, resets at {future_iso}")
        self.assertEqual(r_ul["cause"], "usage_limit")
        self.assertFalse(r_ul["retryable"])
        self.assertIsNotNone(r_ul["resets_at"])
        self.assertAlmostEqual(r_ul["resets_at"], future_dt.timestamp(), delta=2.0)

        # usage_limit with relative duration phrase
        before = time.time()
        r_rel = providers.classify_provider_error("claude", "Too many requests. Please try again in 5 minutes.")
        self.assertEqual(r_rel["cause"], "usage_limit")
        self.assertFalse(r_rel["retryable"])
        self.assertIsNotNone(r_rel["resets_at"])
        self.assertGreater(r_rel["resets_at"], before + 250)
        self.assertLess(r_rel["resets_at"], before + 360)

        # 2. auth
        r_auth = providers.classify_provider_error("gemini", "HTTP 401: Please sign in again")
        self.assertEqual(r_auth["cause"], "auth")
        self.assertFalse(r_auth["retryable"])

        # 3. overloaded
        r_ov = providers.classify_provider_error("claude", "HTTP 529: overloaded")
        self.assertEqual(r_ov["cause"], "overloaded")
        self.assertTrue(r_ov["retryable"])

        # 4. network
        r_net = providers.classify_provider_error("codebuddy", "Connection failed: timed out")
        self.assertEqual(r_net["cause"], "network")
        self.assertTrue(r_net["retryable"])

        # 5. context_full
        r_ctx = providers.classify_provider_error("codex", "context_length_exceeded: maximum context length reached")
        self.assertEqual(r_ctx["cause"], "context_full")
        self.assertFalse(r_ctx["retryable"])

        # 6. model_unavailable
        r_mod = providers.classify_provider_error("codebuddy", "model_not_found: unknown model foo-bar")
        self.assertEqual(r_mod["cause"], "model_unavailable")
        self.assertFalse(r_mod["retryable"])

        # 7. cli_error fallback
        r_cli = providers.classify_provider_error("custom", "weird unexpected exit code 7")
        self.assertEqual(r_cli["cause"], "cli_error")
        self.assertFalse(r_cli["retryable"])
        self.assertLessEqual(len(r_cli["summary"]), 160)

    def test_probe_usage_reset_timestamp_prioritizes_exhausted_window(self) -> None:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        exhausted_iso = (now + timedelta(minutes=40)).isoformat().replace("+00:00", "Z")
        plenty_iso = (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
        fake_reg = mock.Mock()
        fake_reg.get_provider_quota.return_value = {
            "status": "ok",
            "windows": [
                {"remaining_percent": 75.0, "resets_at": plenty_iso},
                {"remaining_percent": 0.5, "resets_at": exhausted_iso},
            ],
        }
        ts = providers.probe_usage_reset_timestamp(fake_reg, "codex")
        self.assertIsNotNone(ts)
        self.assertAlmostEqual(ts, (now + timedelta(minutes=40)).timestamp(), delta=2.0)

    def test_run_provider_turn_retries_transient_and_respects_cancel(self) -> None:
        prov = {"id": "openai-compat", "kind": "openai_api", "default_model": "gpt-test", "config": {}}
        attempts = {"n": 0}

        def flaky_once(*_a, **_kw):
            attempts["n"] += 1
            if attempts["n"] < 3:
                return {"ok": False, "text": "", "error": "HTTP 503: service unavailable"}
            return {"ok": True, "text": "recovered", "error": None}

        with mock.patch.object(providers, "_TRANSIENT_RETRY_DELAYS", (0.01, 0.01)):
            with mock.patch.object(providers, "_run_provider_turn_once", side_effect=flaky_once):
                res = providers.run_provider_turn(prov, prompt="hi")
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "recovered")
        self.assertEqual(attempts["n"], 3)

        # Non-retryable error fails fast on 1st attempt with error_classification attached.
        attempts["n"] = 0

        def auth_fail(*_a, **_kw):
            attempts["n"] += 1
            return {"ok": False, "text": "", "error": "HTTP 401: invalid api key"}

        with mock.patch.object(providers, "_TRANSIENT_RETRY_DELAYS", (0.01, 0.01)):
            with mock.patch.object(providers, "_run_provider_turn_once", side_effect=auth_fail):
                res = providers.run_provider_turn(prov, prompt="hi")
        self.assertFalse(res["ok"])
        self.assertEqual(attempts["n"], 1)
        self.assertEqual(res["error_classification"]["cause"], "auth")

        # Partial streamed output is NEVER retried (avoids duplicating partial output).
        attempts["n"] = 0

        def partial_fail(*_a, **_kw):
            attempts["n"] += 1
            return {"ok": False, "text": "partial chunk", "error": "Connection reset"}

        with mock.patch.object(providers, "_TRANSIENT_RETRY_DELAYS", (0.01, 0.01)):
            with mock.patch.object(providers, "_run_provider_turn_once", side_effect=partial_fail):
                res = providers.run_provider_turn(prov, prompt="hi")
        self.assertFalse(res["ok"])
        self.assertEqual(attempts["n"], 1)
        self.assertEqual(res["error_classification"]["cause"], "network")

        # Cancellation during retry backoff raises TurnCancelled promptly.
        token = providers.TurnCancelToken()

        def cancel_soon() -> None:
            time.sleep(0.05)
            token.cancel("user stopped")

        t = threading.Thread(target=cancel_soon, daemon=True)
        t.start()
        t0 = time.monotonic()
        with mock.patch.object(providers, "_TRANSIENT_RETRY_DELAYS", (5.0, 10.0)):
            with mock.patch.object(
                providers,
                "_run_provider_turn_once",
                return_value={"ok": False, "text": "", "error": "HTTP 503: overloaded"},
            ):
                with self.assertRaises(providers.TurnCancelled):
                    providers.run_provider_turn(prov, prompt="hi", cancel_token=token)
        self.assertLess(time.monotonic() - t0, 1.0)
        t.join(timeout=1.0)


class TestCircuitBreakerAndHotSwap(_M4TestCase):
    def test_usage_limit_cooldown_skip_and_auto_recovery(self) -> None:
        calls: list[str] = []
        mode = {"fail": True}

        def runner(prov, *, prompt, **_kw):
            calls.append(prompt[:40])
            if mode["fail"]:
                return {
                    "ok": False,
                    "text": "",
                    "error": "HTTP 429: usage limit reached",
                    "usage": {},
                }
            return {"ok": True, "text": "恢复后正常输出", "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=False)
        room = ctx.engine.create_room({
            "title": "Cooldown Demo",
            "routing_mode": "board",
            "presence_dispatch": "lead",
            "members": [
                {"name": "Bob", "handle": "bob", "driver_id": "codebuddy", "model": "glm-5.4", "is_lead": True, "read_only": True},
            ],
        })
        rid = room["id"]
        bob_id = ctx.engine.get_room_detail(rid)["members"][0]["id"]
        ctx.engine.control_unattended(rid, {"action": "start", "time_limit_minutes": 60, "checkin_interval_minutes": 30})
        orig_next_ck = ctx.engine.get_room_detail(rid)["unattended"]["next_checkin_at"]

        future_reset = time.time() + 1800.0
        with mock.patch.object(providers, "probe_usage_reset_timestamp", return_value=future_reset):
            ctx.engine.post_message(rid, {"text": "@bob 第一轮"})
            ctx.engine.coordinator.sweep_once(rid)
            detail = self._wait_turns_empty(ctx.engine, rid)

        bob = detail["members"][0]
        self.assertEqual(bob["health_state"], "cooldown")
        self.assertEqual(bob["last_error_kind"], "usage_limit")
        self.assertAlmostEqual(bob["cooldown_until"], future_reset, delta=2.0)

        health_cards = [m for m in detail["messages"] if m.get("kind") == "health" and m.get("signal") == "health"]
        self.assertTrue(health_cards)
        self.assertEqual(health_cards[-1].get("wake_member_ids"), [])

        # Director check-in was pulled earlier (~15s instead of 30m).
        new_next_ck = detail["unattended"]["next_checkin_at"]
        self.assertLess(new_next_ck, orig_next_ck - 1000)

        # While in cooldown, coordinator skips waking Bob.
        n_before = len(calls)
        ctx.engine.post_message(rid, {"text": "@bob 冷却期内呼叫"})
        ctx.engine.coordinator.sweep_once(rid)
        time.sleep(0.1)
        self.assertEqual(len(calls), n_before)

        # Expire cooldown_until -> coordinator auto-recovers Bob and emits recovery health card.
        mode["fail"] = False
        with ctx.engine._get_room_lock(rid):
            data = ctx.engine._load_v2(rid)
            data["members"][0]["cooldown_until"] = time.time() - 1.0
            ctx.engine._save_v2(rid, data)
        ctx.engine.coordinator.sweep_once(rid)
        detail_rec = self._wait_turns_empty(ctx.engine, rid)
        bob_rec = detail_rec["members"][0]
        self.assertEqual(bob_rec["health_state"], "ok")
        self.assertIsNone(bob_rec["cooldown_until"])
        self.assertEqual(bob_rec["consecutive_failures"], 0)
        rec_cards = [m for m in detail_rec["messages"] if m.get("kind") == "health" and "自动恢复在线" in (m.get("text") or "")]
        self.assertTrue(rec_cards)
        # Bob also got woken for the pending message after recovery.
        self.assertGreater(len(calls), n_before)

    def test_consecutive_failures_trip_failing_and_context_full_clears_session(self) -> None:
        fail_msg = {"err": "weird crash exit 1"}

        def runner(prov, *, prompt, **_kw):
            return {"ok": False, "text": "", "error": fail_msg["err"], "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=False)
        room = ctx.engine.create_room({
            "title": "Failing Demo",
            "routing_mode": "board",
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": True},
            ],
        })
        rid = room["id"]
        alice_id = ctx.engine.get_room_detail(rid)["members"][0]["id"]

        # 1st cli_error stays ok with consecutive_failures == 1
        ctx.engine._execute_board_member_turn(rid, alice_id)
        d1 = self._wait_turns_empty(ctx.engine, rid)
        self.assertEqual(d1["members"][0]["consecutive_failures"], 1)
        self.assertEqual(d1["members"][0]["health_state"], "ok")

        # 2nd cli_error trips failing
        ctx.engine._execute_board_member_turn(rid, alice_id)
        d2 = self._wait_turns_empty(ctx.engine, rid)
        self.assertEqual(d2["members"][0]["consecutive_failures"], 2)
        self.assertEqual(d2["members"][0]["health_state"], "failing")

        # Reset health & seed session_id, then trigger context_full -> immediate failing + session cleared.
        with ctx.engine._get_room_lock(rid):
            data = ctx.engine._load_v2(rid)
            data["members"][0]["health_state"] = "ok"
            data["members"][0]["consecutive_failures"] = 0
            data["members"][0]["session_id"] = "sess-123"
            data["members"][0]["session_cwd"] = str(Path(data["workspace"]))
            ctx.engine._save_v2(rid, data)
        fail_msg["err"] = "context_length_exceeded: prompt is too long"
        ctx.engine._execute_board_member_turn(rid, alice_id)
        d3 = self._wait_turns_empty(ctx.engine, rid)
        self.assertEqual(d3["members"][0]["health_state"], "failing")
        self.assertEqual(d3["members"][0]["last_error_kind"], "context_full")
        with ctx.engine._get_room_lock(rid):
            raw_m = ctx.engine._load_v2(rid)["members"][0]
            self.assertIsNone(raw_m.get("session_id"))

    def test_smooth_hot_swap_idle_busy_defer_and_director_action(self) -> None:
        gate = threading.Event()
        entered = threading.Event()
        mode = {"block_turn": False, "director_swap": False}

        def runner(prov, *, prompt, **_kw):
            if mode["block_turn"] and "Director Check-In" not in prompt:
                entered.set()
                gate.wait(timeout=5.0)
                return {"ok": True, "text": "阻塞回合已完成", "session_id": "old-sess", "usage": {}}
            if mode["director_swap"] and prompt.startswith("## Director Check-In"):
                mode["director_swap"] = False
                return {
                    "ok": True,
                    "text": "主管决定换模型。\n```council-action\n"
                    + json.dumps({
                        "swap_model": {
                            "member": "@alice",
                            "driver_id": "codebuddy",
                            "model": "kimi-k2.5",
                            "reason": "quota failover",
                        }
                    }, ensure_ascii=False)
                    + "\n```",
                    "usage": {},
                }
            return {"ok": True, "text": "普通输出记录", "session_id": "sess-init", "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=False)
        hdrs = {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-m4"}
        room = ctx.engine.create_room({
            "title": "HotSwap Demo",
            "task": "实现热切换并保持上下文连续性",
            "routing_mode": "board",
            "members": [
                {"name": "Lead", "handle": "lead", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": True},
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "model": "glm-5.4", "read_only": True},
            ],
        })
        rid = room["id"]
        alice_id = next(m["id"] for m in ctx.engine.get_room_detail(rid)["members"] if m["handle"] == "alice")

        # Seed Alice with a turn (creates session_id + private log) and simulate failing state + worktree_branch.
        ctx.engine.post_message(rid, {"text": "@alice 初始化任务"})
        ctx.engine.coordinator.sweep_once(rid)
        self._wait_turns_empty(ctx.engine, rid)
        with ctx.engine._get_room_lock(rid):
            data = ctx.engine._load_v2(rid)
            am = next(m for m in data["members"] if m["id"] == alice_id)
            am["health_state"] = "failing"
            am["consecutive_failures"] = 3
            am["worktree_branch"] = "council/wt-alice"
            ctx.engine._save_v2(rid, data)

        # 1. Idle smooth hot-swap via REST API.
        st, _, res = api.dispatch_request(
            "POST", f"/api/v2/rooms/{rid}/members/{alice_id}/switch-model", {}, hdrs,
            json.dumps({"driver_id": "codebuddy", "model": "deepseek-v4-pro", "reason": "manual failover"}).encode(), ctx,
        )
        self.assertEqual(st, 200)
        self.assertFalse(res["deferred"])
        with ctx.engine._get_room_lock(rid):
            am = next(m for m in ctx.engine._load_v2(rid)["members"] if m["id"] == alice_id)
            self.assertEqual(am["model"], "deepseek-v4-pro")
            self.assertEqual(am["handle"], "alice")
            self.assertEqual(am["worktree_branch"], "council/wt-alice")
            self.assertIsNone(am["session_id"])
            self.assertEqual(am["health_state"], "ok")
            self.assertEqual(am["consecutive_failures"], 0)
            self.assertFalse(am["catchup_delivered"])
            digest = am["catchup_digest"]
            self.assertTrue(digest)
            self.assertLessEqual(len(digest), 12000)
            self.assertIn("实现热切换并保持上下文连续性", digest)
            self.assertIn("普通输出记录", digest)

        # 2. Busy swap with interrupt=False defers into pending_model_switch and auto-applies when turn completes.
        mode["block_turn"] = True
        worker = threading.Thread(target=ctx.engine._execute_board_member_turn, args=(rid, alice_id), daemon=True)
        worker.start()
        self.assertTrue(entered.wait(timeout=3.0))

        st2, _, res2 = api.dispatch_request(
            "POST", f"/api/v2/rooms/{rid}/members/{alice_id}/switch-model", {}, hdrs,
            json.dumps({"driver_id": "codebuddy", "model": "glm-5.4"}).encode(), ctx,
        )
        self.assertEqual(st2, 200)
        self.assertTrue(res2["deferred"])
        self.assertEqual(res2["member"]["pending_model_switch"]["model"], "glm-5.4")

        gate.set()
        worker.join(timeout=5.0)
        detail_after = self._wait_turns_empty(ctx.engine, rid)
        alice_after = next(m for m in detail_after["members"] if m["id"] == alice_id)
        self.assertEqual(alice_after["model"], "glm-5.4")
        self.assertIsNone(alice_after.get("pending_model_switch"))

        # 3. Director swap_model action triggers switch_member_model automatically.
        mode["block_turn"] = False
        mode["director_swap"] = True
        ctx.engine._execute_director_checkin(rid, trigger="health failover", manual=True)
        detail_dir = self._wait_turns_empty(ctx.engine, rid)
        alice_dir = next(m for m in detail_dir["members"] if m["id"] == alice_id)
        self.assertEqual(alice_dir["model"], "kimi-k2.5")


if __name__ == "__main__":
    unittest.main()
