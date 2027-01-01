"""Unit tests for v6.2 upgrades: Codex effort discovery/fallback, default_effort persistence, and blocker auto-resolution."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "council" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from council_server import api, chat_engine, providers, settings_store, sse  # noqa: E402


class _V62TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="council-v6-2-test-")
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
            token="tok-v62",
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


class TestCodexEffortsAndDesktopFallback(_V62TestCase):
    def test_parse_codex_model_efforts_and_backward_compat(self) -> None:
        payload = {
            "data": [
                {
                    "id": "gpt-5.3-codex",
                    "displayName": "GPT-5.3 Codex",
                    "supportedReasoningEfforts": [
                        {"reasoningEffort": "Low"},
                        {"effort": "MEDIUM"},
                        {"reasoningEffort": "low"},
                        {"effort": "  XHigh  "},
                        {"reasoningEffort": "   "},
                        "invalid-entry",
                    ],
                    "defaultReasoningEffort": "Medium",
                },
                {
                    "model": "gpt-5.1-codex-mini",
                    "name": "GPT-5.1 Codex Mini",
                    "supportedReasoningEfforts": [
                        {"effort": "  "},
                        {},
                    ],
                    "defaultReasoningEffort": "LOW",
                },
                {
                    "id": "hidden-model",
                    "hidden": True,
                    "displayName": "Hidden Model",
                    "supportedReasoningEfforts": [{"reasoningEffort": "high"}],
                    "defaultReasoningEffort": "high",
                },
                {
                    "id": "   ",
                    "displayName": "Blank ID",
                    "supportedReasoningEfforts": [{"reasoningEffort": "medium"}],
                    "defaultReasoningEffort": "medium",
                },
                {
                    "id": "gpt-5.3-codex",
                    "displayName": "GPT-5.3 Codex",
                    "supportedReasoningEfforts": [
                        {"reasoningEffort": "low"},
                        {"reasoningEffort": "medium"},
                        {"effort": "xhigh"},
                    ],
                    "defaultReasoningEffort": "MEDIUM",
                },
                {
                    "id": "gpt-no-efforts",
                    "name": "No Efforts Model",
                },
            ]
        }

        parsed = providers._parse_codex_models(payload)
        self.assertIsInstance(parsed, tuple)
        self.assertEqual(len(parsed), 2)
        ids, labels = parsed
        self.assertEqual(ids, ["gpt-5.3-codex", "gpt-5.1-codex-mini", "gpt-no-efforts"])
        self.assertEqual(
            labels,
            {
                "gpt-5.3-codex": "GPT-5.3 Codex",
                "gpt-5.1-codex-mini": "GPT-5.1 Codex Mini",
                "gpt-no-efforts": "No Efforts Model",
            },
        )

        efforts_map, defaults_map = providers._parse_codex_model_efforts(payload)
        self.assertEqual(efforts_map, {"gpt-5.3-codex": ["low", "medium", "xhigh"]})
        self.assertNotIn("gpt-5.1-codex-mini", efforts_map)
        self.assertNotIn("gpt-no-efforts", efforts_map)
        self.assertNotIn("hidden-model", efforts_map)
        self.assertNotIn("", efforts_map)
        self.assertEqual(
            defaults_map,
            {
                "gpt-5.3-codex": "medium",
                "gpt-5.1-codex-mini": "low",
            },
        )

        # Fallback `models` key is also supported; invalid payloads yield empty dicts.
        eff_alt, def_alt = providers._parse_codex_model_efforts(
            {
                "models": [
                    {
                        "id": "gpt-alt",
                        "supportedReasoningEfforts": [{"effort": "High"}, {"reasoningEffort": "high"}],
                        "defaultReasoningEffort": "High",
                    }
                ]
            }
        )
        self.assertEqual(eff_alt, {"gpt-alt": ["high"]})
        self.assertEqual(def_alt, {"gpt-alt": "high"})
        self.assertEqual(providers._parse_codex_model_efforts({}), ({}, {}))
        self.assertEqual(providers._parse_codex_model_efforts({"data": "bad"}), ({}, {}))

    def test_codex_desktop_paths_fallback_in_resolve_cli_prefix(self) -> None:
        missing_first = self.tmp_path / "missing" / "codex.exe"
        existing_first = self.tmp_path / "desktop" / "codex.exe"
        existing_second = self.tmp_path / "standalone" / "codex.exe"
        existing_first.parent.mkdir(parents=True, exist_ok=True)
        existing_second.parent.mkdir(parents=True, exist_ok=True)
        existing_first.write_text("stub1", encoding="utf-8")
        existing_second.write_text("stub2", encoding="utf-8")

        with mock.patch.object(providers.shutil, "which", return_value=None):
            with mock.patch.object(
                providers,
                "_codex_desktop_paths",
                return_value=[missing_first, existing_first, existing_second],
            ):
                self.assertEqual(providers.resolve_cli_prefix("codex"), [str(existing_first)])

            with mock.patch.object(
                providers,
                "_codex_desktop_paths",
                return_value=[missing_first, self.tmp_path / "also-missing" / "codex.exe"],
            ):
                with self.assertRaises(providers.ProviderError):
                    providers.resolve_cli_prefix("codex")


class TestProviderDefaultEffortPersistence(_V62TestCase):
    def test_provider_registry_persists_default_effort_builtin_and_custom(self) -> None:
        store_path = self.home / "providers.json"
        reg = providers.ProviderRegistry(store_path=store_path)

        ready_probe = {
            "installed": True,
            "signed_in": True,
            "status_text": "Ready",
            "cli_path": "codex",
            "models": ["gpt-5.3-codex"],
            "model_labels": {"gpt-5.3-codex": "GPT-5.3 Codex"},
            "model_efforts": {"gpt-5.3-codex": ["low", "medium", "xhigh"]},
            "model_default_efforts": {"gpt-5.3-codex": "medium"},
            "configured_model": "gpt-5.3-codex",
            "auth_method": "chatgpt",
            "account_label": "user@example.com",
        }
        not_ready_probe = {
            **ready_probe,
            "signed_in": False,
            "status_text": "Not signed in",
        }

        with mock.patch.object(reg, "_probe_cli", return_value=ready_probe):
            updated = reg.update_provider("codex", {"default_effort": "XHigh"})
            self.assertEqual(updated["default_effort"], "xhigh")
            self.assertEqual(reg.get_provider_public("codex")["default_effort"], "xhigh")
            listed = next(p for p in reg.list_providers() if p["id"] == "codex")
            self.assertEqual(listed["default_effort"], "xhigh")
            self.assertEqual(reg.get_provider_internal("codex")["default_effort"], "xhigh")

            # Ready CLI provider exposes model_efforts and model_default_efforts.
            self.assertEqual(updated["model_efforts"], {"gpt-5.3-codex": ["low", "medium", "xhigh"]})
            self.assertEqual(updated["model_default_efforts"], {"gpt-5.3-codex": "medium"})

            # Custom openai_api provider persists default_effort across create, update, and reload.
            created = reg.create_provider({
                "id": "my-openai",
                "name": "My OpenAI",
                "kind": "openai_api",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-test-1234",
                "models": ["gpt-test"],
                "default_model": "gpt-test",
                "default_effort": "High",
            })
            self.assertEqual(created["default_effort"], "high")
            self.assertEqual(reg.get_provider_public("my-openai")["default_effort"], "high")
            self.assertEqual(reg.get_provider_internal("my-openai")["default_effort"], "high")

            upd_custom = reg.update_provider("my-openai", {"default_effort": "  MEDIUM "})
            self.assertEqual(upd_custom["default_effort"], "medium")
            self.assertEqual(reg.get_provider_public("my-openai")["default_effort"], "medium")
            self.assertEqual(
                next(p for p in reg.list_providers() if p["id"] == "my-openai")["default_effort"],
                "medium",
            )
            self.assertEqual(reg.get_provider_internal("my-openai")["default_effort"], "medium")

        # Reload registry from disk to verify persistence.
        reloaded = providers.ProviderRegistry(store_path=store_path)
        with mock.patch.object(reloaded, "_probe_cli", return_value=not_ready_probe):
            codex_pub = reloaded.get_provider_public("codex")
            self.assertEqual(codex_pub["default_effort"], "xhigh")
            self.assertEqual(reloaded.get_provider_internal("codex")["default_effort"], "xhigh")
            # Not-ready CLI provider hides model_efforts and model_default_efforts.
            self.assertEqual(codex_pub["model_efforts"], {})
            self.assertEqual(codex_pub["model_default_efforts"], {})
            self.assertEqual(reloaded.get_provider_public("my-openai")["default_effort"], "medium")
            self.assertEqual(reloaded.get_provider_internal("my-openai")["default_effort"], "medium")

        with mock.patch.object(reloaded, "_probe_cli", return_value={**not_ready_probe, "installed": False}):
            codex_missing = reloaded._public_view(reloaded.get_provider_internal("codex"))
            self.assertEqual(codex_missing["model_efforts"], {})
            self.assertEqual(codex_missing["model_default_efforts"], {})


class TestCheckRoomBlockersAndAutoResolution(_V62TestCase):
    def test_check_room_blockers_and_auto_resolution(self) -> None:
        outcome = {"mode": "auth_fail"}

        def runner(_prov, *, prompt, **_kw):
            if outcome["mode"] == "auth_fail":
                return {"ok": False, "text": "", "error": "HTTP 401: invalid api key", "usage": {}}
            if outcome["mode"] == "usage_limit":
                return {"ok": False, "text": "", "error": "HTTP 429: usage limit reached", "usage": {}}
            return {"ok": True, "text": "恢复完成并正常输出", "session_id": "sess-ok", "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=False)
        hdrs = {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-v62"}
        room = ctx.engine.create_room({
            "title": "Blocker Resolution",
            "routing_mode": "board",
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codex", "model": "gpt-5.3-codex", "is_lead": True, "read_only": True},
                {"name": "Bob", "handle": "bob", "driver_id": "codebuddy", "model": "glm-5.4", "read_only": True},
            ],
        })
        rid = room["id"]
        init_members = ctx.engine.get_room_detail(rid)["members"]
        alice_id = next(m["id"] for m in init_members if m["handle"] == "alice")
        bob_id = next(m["id"] for m in init_members if m["handle"] == "bob")

        # 1. Auth failure puts Alice into `failing` with an unresolved signal="health" message.
        ctx.engine._execute_board_member_turn(rid, alice_id)
        d_fail = self._wait_turns_empty(ctx.engine, rid)
        alice_fail = next(m for m in d_fail["members"] if m["id"] == alice_id)
        self.assertEqual(alice_fail["health_state"], "failing")
        health_alerts = [
            m for m in d_fail["messages"]
            if m.get("signal") == "health" and m.get("member_id") == alice_id
        ]
        self.assertTrue(health_alerts)
        alert_seq = health_alerts[-1]["seq"]
        self.assertNotIn(alert_seq, d_fail["room"]["resolved_blocker_seqs"])

        # 2. While provider is NOT signed in, check_room_blockers reports active blocker and keeps failing.
        with mock.patch.object(
            ctx.providers,
            "get_provider_public",
            return_value={"id": "codex", "installed": True, "signed_in": False, "models": ["gpt-5.3-codex"]},
        ):
            chk_blocked = ctx.engine.check_room_blockers(rid)
        self.assertTrue(chk_blocked["has_active_blockers"])
        self.assertEqual(chk_blocked["resolved_count"], 0)
        self.assertNotIn(alert_seq, chk_blocked["resolved_blocker_seqs"])
        self.assertTrue(any("@alice" in issue for issue in chk_blocked["active_issues"]))
        d_still = ctx.engine.get_room_detail(rid)
        self.assertEqual(next(m for m in d_still["members"] if m["id"] == alice_id)["health_state"], "failing")

        # 3. Once provider IS installed & signed in, POST /api/v2/rooms/<id>/check-blockers recovers Alice.
        with mock.patch.object(
            ctx.providers,
            "get_provider_public",
            return_value={"id": "codex", "installed": True, "signed_in": True, "models": ["gpt-5.3-codex"]},
        ):
            status, _ctype, chk_ok = api.dispatch_request(
                "POST", f"/api/v2/rooms/{rid}/check-blockers", {}, hdrs, b"{}", ctx,
            )
        self.assertEqual(status, 200)
        self.assertFalse(chk_ok["has_active_blockers"])
        self.assertGreaterEqual(chk_ok["resolved_count"], 1)
        self.assertIn(alert_seq, chk_ok["resolved_blocker_seqs"])
        d_rec = ctx.engine.get_room_detail(rid)
        self.assertEqual(next(m for m in d_rec["members"] if m["id"] == alice_id)["health_state"], "ok")

        # 4. Usage-limit cooldown stays active while remaining_percent <= 1.0, recovers once > 1.0.
        outcome["mode"] = "usage_limit"
        future_reset = time.time() + 1800.0
        with mock.patch.object(providers, "probe_usage_reset_timestamp", return_value=future_reset):
            ctx.engine._execute_board_member_turn(rid, alice_id)
        d_cd = self._wait_turns_empty(ctx.engine, rid)
        alice_cd = next(m for m in d_cd["members"] if m["id"] == alice_id)
        self.assertEqual(alice_cd["health_state"], "cooldown")
        self.assertEqual(alice_cd["last_error_kind"], "usage_limit")
        cd_alert_seq = [
            m["seq"] for m in d_cd["messages"]
            if m.get("signal") == "health" and m.get("member_id") == alice_id
        ][-1]
        self.assertNotIn(cd_alert_seq, d_cd["room"]["resolved_blocker_seqs"])

        with (
            mock.patch.object(
                ctx.providers,
                "get_provider_public",
                return_value={"id": "codex", "installed": True, "signed_in": True, "models": ["gpt-5.3-codex"]},
            ),
            mock.patch.object(
                ctx.providers,
                "get_provider_quota",
                return_value={"status": "ok", "windows": [{"remaining_percent": 0.5}]},
            ),
        ):
            chk_cd_active = ctx.engine.check_room_blockers(rid)
        self.assertTrue(chk_cd_active["has_active_blockers"])
        self.assertNotIn(cd_alert_seq, chk_cd_active["resolved_blocker_seqs"])
        self.assertEqual(
            next(m for m in ctx.engine.get_room_detail(rid)["members"] if m["id"] == alice_id)["health_state"],
            "cooldown",
        )

        with (
            mock.patch.object(
                ctx.providers,
                "get_provider_public",
                return_value={"id": "codex", "installed": True, "signed_in": True, "models": ["gpt-5.3-codex"]},
            ),
            mock.patch.object(
                ctx.providers,
                "get_provider_quota",
                return_value={"status": "ok", "windows": [{"remaining_percent": 25.0}]},
            ),
        ):
            chk_cd_rec = ctx.engine.check_room_blockers(rid)
        self.assertFalse(chk_cd_rec["has_active_blockers"])
        self.assertGreaterEqual(chk_cd_rec["resolved_count"], 1)
        self.assertIn(cd_alert_seq, chk_cd_rec["resolved_blocker_seqs"])
        self.assertEqual(
            next(m for m in ctx.engine.get_room_detail(rid)["members"] if m["id"] == alice_id)["health_state"],
            "ok",
        )

        # 5. Turn success automatically resolves prior "health" and "blocker" seqs for that member (up_to_seq = msg.seq - 1).
        with ctx.engine._get_room_lock(rid):
            data = ctx.engine._load_v2(rid)
            alice_health_msg = ctx.engine._append_message(
                data,
                role="system",
                kind="health",
                signal="health",
                channel="group",
                wake_member_ids=[],
                member_id=alice_id,
                member_name="Alice",
                text="@alice prior health issue",
            )
            alice_blocker_msg = ctx.engine._append_message(
                data,
                role="assistant",
                kind="message",
                signal="blocker",
                channel="group",
                wake_member_ids=[],
                member_id=alice_id,
                member_name="Alice",
                text="@alice prior blocker issue",
            )
            bob_blocker_msg = ctx.engine._append_message(
                data,
                role="assistant",
                kind="message",
                signal="blocker",
                channel="group",
                wake_member_ids=[],
                member_id=bob_id,
                member_name="Bob",
                text="@bob unrelated blocker",
            )
            ctx.engine._save_v2(rid, data)

        outcome["mode"] = "ok"
        ctx.engine._execute_board_member_turn(rid, alice_id)
        d_turn_ok = self._wait_turns_empty(ctx.engine, rid)
        resolved_after_ok = d_turn_ok["room"]["resolved_blocker_seqs"]
        self.assertIn(alice_health_msg["seq"], resolved_after_ok)
        self.assertIn(alice_blocker_msg["seq"], resolved_after_ok)
        self.assertNotIn(bob_blocker_msg["seq"], resolved_after_ok)

        # 6. switch_member_model resolves prior "health" seqs and sets health_resolved=True on the switch card.
        with ctx.engine._get_room_lock(rid):
            data = ctx.engine._load_v2(rid)
            pre_switch_health = ctx.engine._append_message(
                data,
                role="system",
                kind="health",
                signal="health",
                channel="group",
                wake_member_ids=[],
                member_id=alice_id,
                member_name="Alice",
                text="@alice needs switch",
            )
            ctx.engine._save_v2(rid, data)

        swap_res = ctx.engine.switch_member_model(
            rid,
            alice_id,
            {"driver_id": "codex", "model": "gpt-5.4-codex", "reason": "upgrade"},
        )
        self.assertFalse(swap_res["deferred"])
        d_swapped = ctx.engine.get_room_detail(rid)
        self.assertIn(pre_switch_health["seq"], d_swapped["room"]["resolved_blocker_seqs"])
        switch_cards = [
            m for m in d_swapped["messages"]
            if m.get("signal") == "health" and "平滑切换模型" in (m.get("text") or "")
        ]
        self.assertTrue(switch_cards)
        self.assertTrue(switch_cards[-1].get("health_resolved"))

        # 7. Legacy room_v2.json missing resolved_blocker_seqs loads cleanly and summarizes [].
        room_file = self.home / "rooms" / rid / "room_v2.json"
        raw_room = json.loads(room_file.read_text(encoding="utf-8"))
        raw_room.pop("resolved_blocker_seqs", None)
        room_file.write_text(json.dumps(raw_room, ensure_ascii=False), encoding="utf-8")

        loaded = ctx.engine._load_v2(rid)
        self.assertEqual(loaded["resolved_blocker_seqs"], [])
        self.assertEqual(ctx.engine._summarize_v2(loaded)["resolved_blocker_seqs"], [])
        listed_room = next(r for r in ctx.engine.list_rooms() if r["id"] == rid)
        self.assertEqual(listed_room["resolved_blocker_seqs"], [])


if __name__ == "__main__":
    unittest.main()
