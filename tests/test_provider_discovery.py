"""Unit tests for Milestone 1: provider discovery, quotas, settings, locks, and bug fixes."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
import urllib.error
import urllib.request

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "council" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import dialogue  # noqa: E402
from council_server import api, chat_engine, icon_service, providers, settings_store, sse, worktree_dag  # noqa: E402


class _IsolatedHomeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="council-m1-test-")
        self.tmp_path = Path(self._tmp.name)
        self.home = self.tmp_path / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self._env_patch = mock.patch.dict(os.environ, {"COUNCIL_HOME": str(self.home)}, clear=False)
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()

    def _wait_idle(self, eng: chat_engine.ChatEngine, room_id: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            detail = eng.get_room_detail(room_id)
            if not detail["active_turns"] and detail["room"]["status"] != "running":
                return detail
            time.sleep(0.05)
        self.fail(f"Room {room_id} did not become idle within {timeout}s")


class TestModelDiscoveryAndQuotas(_IsolatedHomeTestCase):
    def test_infer_model_family(self) -> None:
        cases = [
            ("codebuddy", "deepseek-v4-pro", "deepseek"),
            ("codebuddy", "glm-5.4", "glm"),
            ("codebuddy", "kimi-k3.1-pro", "kimi"),
            ("codebuddy", "minimax-m4", "minimax"),
            ("codebuddy", "hy4std", "hunyuan"),
            ("codebuddy", "hy3-turbo", "hunyuan"),
            ("custom", "qwen-max", "qwen"),
            ("codebuddy", "qwen4-max", "qwen"),
            ("codebuddy", "mimo-v2.6-pro", "xiaomi"),
            ("codebuddy", "step-5", "stepfun"),
            ("custom", "moonshot-v1-8k", "kimi"),
            ("custom", "grok-3", "xai"),
            ("gemini", "gemini-4-neon-xhigh", "gemini"),
            ("gemini", "neon-preview", "gemini"),
            ("claude", "claude-sonnet-4", "claude"),
            ("codex", "gpt-5.1-codex", "openai"),
            ("custom", "o3-mini", "openai"),
            ("agy", None, "gemini"),
            ("antigravity", "", "gemini"),
            ("codex", None, "openai"),
            ("claude", None, "claude"),
        ]
        for drv, mod, expected in cases:
            with self.subTest(driver=drv, model=mod):
                self.assertEqual(providers.infer_model_family(drv, mod), expected)

    def test_agy_model_and_usage_parsers(self) -> None:
        raw = "\n".join([
            "Fetching models...",
            "Available models:",
            "Listing models...",
            "gemini-4-neon-xhigh  Gemini 4 Neon (XHigh)",
            "gemini-2.5-flash     Gemini 2.5 Flash",
            "default              Default Model",
        ])
        ids, labels = providers._parse_agy_models(raw)
        self.assertEqual(ids, ["gemini-4-neon-xhigh", "gemini-2.5-flash"])
        self.assertEqual(labels["gemini-4-neon-xhigh"], "Gemini 4 Neon (XHigh)")
        self.assertEqual(
            providers._normalize_agy_configured_model("Gemini 4 Neon (XHigh)", ids),
            "gemini-4-neon-xhigh",
        )
        self.assertEqual(
            providers._normalize_agy_configured_model("gemini-2.5-flash", ids),
            "gemini-2.5-flash",
        )
        self.assertIsNone(providers._normalize_agy_configured_model("Missing Model", ids))

        usage_payload = {
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"window": "5h", "remaining_fraction": 0.725, "reset_time": "2027-01-01T05:00:00Z"},
                                {"window": "weekly", "remaining_fraction": 0.5, "disabled": True},
                            ],
                        }
                    ]
                }
            }
        }
        quota = providers._parse_agy_usage(json.dumps(usage_payload))
        self.assertEqual(quota["status"], "ok")
        self.assertEqual(len(quota["windows"]), 1)
        win = quota["windows"][0]
        self.assertEqual(win["minutes"], 300)
        self.assertAlmostEqual(win["remaining_percent"], 72.5, places=2)
        self.assertEqual(win["resets_at"], "2027-01-01T05:00:00Z")

    def test_codex_and_claude_parsers_and_mocked_rpc(self) -> None:
        codex_models_res = {
            "data": [
                {"id": "gpt-5-codex", "displayName": "GPT-5 Codex"},
                {"model": "o4-mini", "name": "o4 Mini"},
            ]
        }
        c_ids, c_labels = providers._parse_codex_models(codex_models_res)
        self.assertEqual(c_ids, ["gpt-5-codex", "o4-mini"])
        self.assertEqual(c_labels["gpt-5-codex"], "GPT-5 Codex")

        rl_res = {
            "rateLimits": {
                "planType": "plus",
                "primary": {"usedPercent": 25.0, "windowDurationMins": 300, "resetsAt": 1798761600},
                "secondary": {"usedPercent": 100.0, "windowDurationMins": 10080, "resetsAt": 1799366400},
            },
            "rateLimitsByLimitId": {},
        }
        quota = providers._parse_codex_rate_limits(rl_res)
        self.assertEqual(quota["status"], "ok")
        self.assertEqual(quota["plan"], "Plus")
        self.assertEqual(len(quota["windows"]), 2)
        self.assertAlmostEqual(quota["windows"][0]["remaining_percent"], 75.0, places=2)
        self.assertAlmostEqual(quota["windows"][1]["remaining_percent"], 0.0, places=2)
        self.assertTrue(quota["windows"][0]["resets_at"].endswith("Z"))

        cl_ids, cl_labels = providers._parse_claude_models({
            "models": [
                {"value": "default", "displayName": "Default"},
                {"value": "claude-sonnet-4", "displayName": "Sonnet 4"},
            ]
        })
        self.assertEqual(cl_ids, ["claude-sonnet-4"])
        self.assertEqual(cl_labels["claude-sonnet-4"], "Sonnet 4")

        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
        with mock.patch.object(providers, "resolve_cli_prefix", return_value=["codex"]), mock.patch.object(
            providers, "_codex_rpc", return_value={"result": rl_res}
        ):
            fetched = reg.get_provider_quota("codex", force=True)
        self.assertEqual(fetched["status"], "ok")
        self.assertEqual(fetched["provider_id"], "codex")

    def test_codebuddy_help_model_parser_and_discovery(self) -> None:
        help_text = "\n".join([
            "Usage: codebuddy [options] [prompt]",
            "  --model <model>   Model for the current session. Please provide the model ID.",
            "                    Currently supported: (deepseek-v4-pro, deepseek-v4.1-flash,",
            "                    glm-5.4, glm-5.3, glm-5.3-flash, glm-5.3-flashx, glm-5.2,",
            "                    kimi-k3.2-flash, kimi-k3.1-pro, kimi-k3.1-pro-highspeed,",
            "                    kimi-k3-2, kimi-k2.8-preview, qwen4-max, minimax-m4,",
            "                    minimax-m4-highspeed, minimax-m3.1-flash, minimax-m3-pay,",
            "                    mimo-v2.6-pro, hy4std, hy4.1-flash, hy4.1-flash-paid,",
            "                    step-5, space-bunny, , deepseek-v4-pro, qwen4-max)",
            "  --fallback-model <model>  Fallback model. Currently supported: (should-ignore)",
        ])
        parsed = providers._parse_codebuddy_help_models(help_text)
        self.assertEqual(len(parsed), 23)
        self.assertEqual(parsed, providers.CODEBUDDY_MODELS)
        for expected_id in ("qwen4-max", "kimi-k3.2-flash", "minimax-m4-highspeed", "hy4.1-flash", "mimo-v2.6-pro"):
            self.assertIn(expected_id, parsed)

        # Does not bleed across to a later option when --model lacks "Currently supported:".
        no_list_help = (
            "  --model <model>  Model ID\n"
            "  --other <val>    Other option. Currently supported: (wrong-model)\n"
        )
        self.assertEqual(providers._parse_codebuddy_help_models(no_list_help), [])

        fake_home = self.tmp_path / "cb-home"
        cb_dir = fake_home / ".codebuddy"
        cb_dir.mkdir(parents=True)
        (cb_dir / "settings.json").write_text(json.dumps({"model": "kimi-k3.2-flash"}), encoding="utf-8")

        def fake_help_run(cmd, **kw):
            self.assertEqual(cmd, ["codebuddy", "--help"])
            return subprocess.CompletedProcess(cmd, 0, help_text.encode("utf-8"), b"")

        with mock.patch.object(Path, "home", return_value=fake_home), mock.patch(
            "subprocess.run", side_effect=fake_help_run
        ):
            disc = providers._discover_codebuddy_models(["codebuddy"])
        self.assertEqual(disc["models"], providers.CODEBUDDY_MODELS)
        self.assertEqual(disc["model_labels"], {})
        self.assertEqual(disc["configured_model"], "kimi-k3.2-flash")

        # Fallback to stderr only when stdout is empty.
        def fake_stderr_run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, b"   ", help_text.encode("utf-8"))

        with mock.patch.object(Path, "home", return_value=fake_home), mock.patch(
            "subprocess.run", side_effect=fake_stderr_run
        ):
            disc_err = providers._discover_codebuddy_models(["codebuddy"])
        self.assertEqual(disc_err["models"], providers.CODEBUDDY_MODELS)
        self.assertEqual(disc_err["configured_model"], "kimi-k3.2-flash")

        # Broken settings.json is ignored safely without failing discovery.
        (cb_dir / "settings.json").write_text("{not-json", encoding="utf-8")
        with mock.patch.object(Path, "home", return_value=fake_home), mock.patch(
            "subprocess.run", side_effect=fake_help_run
        ):
            disc_bad = providers._discover_codebuddy_models(["codebuddy"])
        self.assertEqual(disc_bad["models"], providers.CODEBUDDY_MODELS)
        self.assertIsNone(disc_bad["configured_model"])

        # _probe_cli populates codebuddy models and configured_model when signed in.
        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")

        def fake_probe_run(cmd, **kw):
            if cmd == ["codebuddy", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"2.189.0\n", b"")
            if cmd == ["codebuddy", "--help"]:
                return subprocess.CompletedProcess(cmd, 0, help_text.encode("utf-8"), b"")
            raise AssertionError(f"Unexpected cmd: {cmd}")

        (cb_dir / "settings.json").write_text(json.dumps({"model": "qwen4-max"}), encoding="utf-8")
        with mock.patch.object(providers, "resolve_cli_prefix", return_value=["codebuddy"]), mock.patch.object(
            Path, "home", return_value=fake_home
        ), mock.patch("subprocess.run", side_effect=fake_probe_run):
            probe = reg._probe_cli("codebuddy", force=True)
        self.assertTrue(probe["signed_in"])
        self.assertEqual(probe["models"], providers.CODEBUDDY_MODELS)
        self.assertEqual(probe["configured_model"], "qwen4-max")

    def test_fetch_api_models_redacts_key_and_update_provider_no_deadlock(self) -> None:
        secret = "sk-m1-secret-12345"

        class ModelsHandler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/v1/models":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "zeta"}, {"id": "alpha"}, {"id": "zeta"}]}).encode())
                else:
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(f"unauthorized {secret}".encode())

        srv = ThreadingHTTPServer(("127.0.0.1", 0), ModelsHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
            reg.create_provider({
                "id": "custom-m1",
                "kind": "openai_api",
                "name": "Custom M1",
                "config": {"base_url": f"http://127.0.0.1:{port}/v1", "api_key": secret},
            })
            # Regression: update_provider must NEVER deadlock when refreshing _public_view.
            with mock.patch("shutil.which", return_value=None):
                updated_builtin = reg.update_provider("claude", {"enabled": True, "default_model": "claude-sonnet-4"})
                self.assertTrue(updated_builtin["enabled"])
                updated_custom = reg.update_provider("custom-m1", {"name": "Custom M1 v2"})
                self.assertEqual(updated_custom["name"], "Custom M1 v2")

            fetched = reg.fetch_api_models("custom-m1")
            self.assertEqual(fetched, {"ok": True, "models": ["alpha", "zeta"]})

            with self.assertRaises(providers.ProviderError) as ctx:
                reg.fetch_api_models(base_url=f"http://127.0.0.1:{port}/bad", api_key=secret)
            self.assertNotIn(secret, str(ctx.exception))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_codex_api_key_login_completes_without_leaking_key(self) -> None:
        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
        events: list[str] = []

        def fake_run(cmd, **kw):
            self.assertEqual(cmd, ["codex", "login", "--with-api-key"])
            self.assertEqual(kw["input"], b"sk-login-secret\n")
            return subprocess.CompletedProcess(cmd, 0, b"ok", b"")

        with mock.patch.object(providers, "resolve_cli_prefix", return_value=["codex"]), mock.patch(
            "subprocess.run", side_effect=fake_run
        ):
            res = reg.start_provider_login("codex", api_key="sk-login-secret", on_complete=events.append)
        self.assertEqual(res["status"], "completed")
        self.assertEqual(events, ["codex"])
        self.assertNotIn("sk-login-secret", json.dumps(reg.get_login_status("codex")))


class TestSettingsLocksEngineAndFixes(_IsolatedHomeTestCase):
    def test_settings_store_isolation_and_recent_workspaces_cap(self) -> None:
        store = settings_store.SettingsStore()
        self.assertEqual(store.default_projects_root().resolve(), (self.home / "projects").resolve())

        updated = store.update_settings({"desktop_notifications": {"health": False}})
        self.assertFalse(updated["desktop_notifications"]["health"])
        self.assertTrue(updated["desktop_notifications"]["enabled"])

        for i in range(15):
            ws = self.tmp_path / f"ws-{i}"
            ws.mkdir()
            store.record_recent_workspace(ws, is_git=(i % 2 == 0))
        recents = store.get_settings()["recent_workspaces"]
        self.assertEqual(len(recents), 12)
        self.assertEqual(recents[0]["name"], "ws-14")
        # Re-recording an existing workspace moves it to the front without duplicating.
        store.record_recent_workspace(self.tmp_path / "ws-5", is_git=True)
        recents2 = store.get_settings()["recent_workspaces"]
        self.assertEqual(len(recents2), 12)
        self.assertEqual(recents2[0]["name"], "ws-5")

    def test_lock_hash_and_bidirectional_payload_compatibility(self) -> None:
        ws = self.tmp_path / "lock-ws"
        ws.mkdir()
        p_dag = worktree_dag._canonical_lock_path(ws)
        p_dlg = dialogue.canonical_workspace_lock_path(ws)
        self.assertEqual(p_dag, p_dlg)
        self.assertEqual(len(p_dag.stem), 24)

        # Space-separated legacy payload written by old version must block dialogue.py.
        p_dag.parent.mkdir(parents=True, exist_ok=True)
        p_dag.write_text(f"{os.getpid()} legacy-room\n", encoding="utf-8")
        with self.assertRaises(dialogue.DialogueError):
            dialogue.acquire_workspace_locks(self.home / "rooms" / "r1", ws)

        # Newline-separated payload written by dialogue.py must block worktree_dag.workspace_lock.
        p_dag.write_text(f"{os.getpid()}\nroom-a\n{ws}\n", encoding="utf-8")
        with self.assertRaises(worktree_dag.WorktreeError):
            with worktree_dag.workspace_lock(ws, room_id="room-b", timeout=0.0):
                pass
        p_dag.unlink(missing_ok=True)

    def test_update_member_invalidates_session_and_git_init_and_memory(self) -> None:
        seen_prompts: list[str] = []

        def runner(prov, *, prompt, **_kw):
            seen_prompts.append(prompt)
            return {"ok": True, "text": "ok\nSTATUS: DONE", "session_id": "s-old", "usage": {}}

        plain_ws = self.tmp_path / "plain-dir"
        plain_ws.mkdir()
        (plain_ws / "hello.txt").write_text("hi\n", encoding="utf-8")

        ctx = api.build_context(rooms_root=self.home / "rooms", token="tok-m1", turn_runner=runner)
        room = ctx.engine.create_room({
            "title": "Non-Git Room",
            "workspace": str(plain_ws),
            "members": [{"name": "Alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True}],
        })
        rid = room["id"]
        self.assertFalse(room["workspace_is_git"])
        self.assertFalse(room["auto_created_workspace"])

        # Seed session_id via a turn, then update model -> session_id/session_cwd/last_seen_seq must clear.
        ctx.engine.post_message(rid, {"text": "first turn"})
        detail = self._wait_idle(ctx.engine, rid)
        mid = detail["members"][0]["id"]
        self.assertEqual(detail["members"][0]["session_id"], "s-old")

        patched_member = ctx.engine.update_member(rid, mid, {"model": "glm-5.4"})
        self.assertIsNone(patched_member["session_id"])
        self.assertIsNone(patched_member["session_cwd"])
        self.assertEqual(patched_member["last_seen_seq"], 0)

        # Memory PUT/GET + prompt injection.
        hdrs = {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-m1"}
        st, _, saved = api.dispatch_request(
            "PUT", f"/api/v2/rooms/{rid}/memory", {}, hdrs,
            json.dumps({"content": "MEMORY_FACT_ALPHA=42"}).encode(), ctx,
        )
        self.assertEqual(st, 200)
        self.assertTrue(saved["exists"])
        ctx.engine.post_message(rid, {"text": "check memory"})
        self._wait_idle(ctx.engine, rid)
        self.assertIn("MEMORY_FACT_ALPHA=42", seen_prompts[-1])

        # git-init upgrades non-git directory safely.
        st, _, git_res = api.dispatch_request("POST", f"/api/v2/rooms/{rid}/git-init", {}, hdrs, b"{}", ctx)
        self.assertEqual(st, 200)
        self.assertTrue(git_res["initialized"])
        self.assertTrue(git_res["room"]["workspace_is_git"])
        self.assertTrue(worktree_dag.is_git_repo_with_head(plain_ws))

    def test_async_challenge_scrubs_brands_and_isolates_channel(self) -> None:
        captured: dict[str, str] = {}

        def runner(prov, *, prompt, **_kw):
            if "independently evaluate" in prompt.lower() or "tiebreak" in prompt.lower():
                captured["challenge_prompt"] = prompt
                return {"ok": True, "text": "CHECK\nLooks solid but check edge cases.", "usage": {}}
            return {"ok": True, "text": "I am Alice using DeepSeek-V4-Pro on CodeBuddy and @Bob agrees.", "usage": {}}

        ctx = api.build_context(rooms_root=self.home / "rooms", token="tok-ch", turn_runner=runner)
        room = ctx.engine.create_room({
            "title": "Blind Check",
            "members": [
                {"name": "Alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True},
                {"name": "Bob", "driver_id": "gemini", "model": "gemini-4-neon-xhigh"},
            ],
        })
        rid = room["id"]
        # Inject a DM message with a secret sentinel that must NOT leak into group challenge context.
        with ctx.engine._get_room_lock(rid):
            data = ctx.engine._load_v2(rid)
            ctx.engine._append_message(data, role="assistant", text="DM_ONLY_SECRET_999", channel="dm:step-1:a-b", member_name="Alice", status="done")
            ctx.engine._save_v2(rid, data)

        ctx.engine.post_message(rid, {"text": "group question"})
        detail = self._wait_idle(ctx.engine, rid)
        target_seq = next(m["seq"] for m in detail["messages"] if m["role"] == "assistant" and m.get("channel") == "group")

        st, _, res = api.dispatch_request(
            "POST",
            f"/api/v2/rooms/{rid}/challenge",
            {},
            {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-ch"},
            json.dumps({"message_seq": target_seq, "concern": "Check Alice/DeepSeek bias", "reviewer_driver_id": "codebuddy"}).encode(),
            ctx,
        )
        self.assertEqual(st, 202)
        self.assertEqual(res["status"], "running")

        detail_after = self._wait_idle(ctx.engine, rid)
        ch_msgs = [m for m in detail_after["messages"] if m["role"] == "challenge"]
        self.assertEqual(len(ch_msgs), 1)
        self.assertEqual(ch_msgs[0]["assessment"], "check")
        cp = captured["challenge_prompt"]
        self.assertNotIn("DM_ONLY_SECRET_999", cp)
        for leak in ("DeepSeek-V4-Pro", "CodeBuddy", "Alice", "@Bob"):
            self.assertNotIn(leak.lower(), cp.lower())

    def test_step_upsert_and_finalize_running_steps_handles_zero_id(self) -> None:
        steps: list[dict] = []
        providers._upsert_step(steps, {"id": "0", "tool": "read_file", "text": "brief.md", "state": "run"})
        providers._upsert_step(steps, {"id": "0", "tool": "read_file", "text": "read_file", "state": "ok"})
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["state"], "ok")
        self.assertEqual(steps[0]["text"], "brief.md")

        providers._upsert_step(steps, {"id": "1", "tool": "search", "text": "q", "state": "run"})
        providers._finalize_running_steps(steps, ok=True)
        self.assertEqual(steps[1]["state"], "ok")

        providers._upsert_step(steps, {"id": "2", "tool": "cmd", "text": "bad", "state": "run", "status": "running"})
        providers._finalize_running_steps(steps, ok=False)
        self.assertEqual(steps[2]["state"], "no")
        self.assertEqual(steps[2]["status"], "error")

    def test_strict_scanned_only_cli_exposure(self) -> None:
        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")

        # 1) codebuddy/opencode not installed -> models == [] and models_scanned is False.
        with mock.patch("shutil.which", return_value=None), mock.patch.object(
            providers, "_opencode_desktop_paths", return_value=[]
        ):
            provs = {p["id"]: p for p in reg.list_providers(refresh=True)}
        self.assertEqual(provs["codebuddy"]["models"], [])
        self.assertFalse(provs["codebuddy"]["models_scanned"])
        self.assertEqual(provs["opencode"]["models"], [])
        self.assertFalse(provs["opencode"]["models_scanned"])

        # 2) codebuddy installed + signed in, empty --help -> models == [] and models_scanned is False.
        #    opencode installed + signed out -> models == [] and models_scanned is False.
        #    gemini installed + scan error (not signed out) -> status_text reports "Scan failed: ...".
        #    claude / codex signed out -> models == [] and models_scanned is False.
        def fake_resolve(pid: str, override: str | None = None) -> list[str]:
            return [pid]

        def fake_run(cmd, **kw):
            exe = cmd[0]
            if cmd == ["codebuddy", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"2.189.0\n", b"")
            if cmd == ["codebuddy", "--help"]:
                return subprocess.CompletedProcess(cmd, 0, b"Usage: codebuddy\n", b"")
            if cmd == ["opencode", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"opencode v2.7.0\n", b"")
            if cmd == ["opencode", "auth", "list"]:
                return subprocess.CompletedProcess(cmd, 0, b"No credentials configured\n", b"")
            if cmd == ["opencode", "models"]:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd == ["gemini", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"1.0.0\n", b"")
            if cmd == ["gemini", "models"]:
                return subprocess.CompletedProcess(cmd, 1, b"", b"boom upstream error")
            if cmd == ["claude", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"1.0.0\n", b"")
            if cmd == ["claude", "auth", "status"]:
                return subprocess.CompletedProcess(cmd, 0, b'{"loggedIn": false}', b"")
            if cmd == ["codex", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"1.0.0\n", b"")
            if cmd == ["codex", "login", "status"]:
                return subprocess.CompletedProcess(cmd, 1, b"", b"not logged in")
            raise AssertionError(f"Unexpected cmd for {exe}: {cmd}")

        with mock.patch.object(providers, "resolve_cli_prefix", side_effect=fake_resolve), mock.patch(
            "subprocess.run", side_effect=fake_run
        ):
            provs = {p["id"]: p for p in reg.list_providers(refresh=True)}

        self.assertEqual(provs["codebuddy"]["models"], [])
        self.assertFalse(provs["codebuddy"]["models_scanned"])
        self.assertEqual(provs["opencode"]["models"], [])
        self.assertFalse(provs["opencode"]["models_scanned"])
        self.assertFalse(provs["opencode"]["signed_in"])
        self.assertEqual(provs["gemini"]["models"], [])
        self.assertFalse(provs["gemini"]["models_scanned"])
        self.assertIn("Scan failed: boom upstream error", provs["gemini"]["status_text"])
        self.assertEqual(provs["claude"]["models"], [])
        self.assertFalse(provs["claude"]["models_scanned"])
        self.assertEqual(provs["codex"]["models"], [])
        self.assertFalse(provs["codex"]["models_scanned"])

        # 3) Cold cache with refresh=False still parallelizes and only exposes scanned models.
        reg2 = providers.ProviderRegistry(store_path=self.home / "providers-cold.json")
        cb_help = (
            "  --model <model>  Model ID\n"
            "                   Currently supported: (only-live-model)\n"
        )

        def fake_run_live(cmd, **kw):
            if cmd == ["codebuddy", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"2.189.0\n", b"")
            if cmd == ["codebuddy", "--help"]:
                return subprocess.CompletedProcess(cmd, 0, cb_help.encode("utf-8"), b"")
            if cmd == ["opencode", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"opencode v2.7.0\n", b"")
            if cmd == ["opencode", "auth", "list"]:
                return subprocess.CompletedProcess(cmd, 0, b"OpenCode        Personal        stored\n", b"")
            if cmd == ["opencode", "models"]:
                return subprocess.CompletedProcess(cmd, 0, b"opencode-go/deepseek-v4.1-flash\n", b"")
            if cmd == ["gemini", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"1.0.0\n", b"")
            if cmd == ["gemini", "models"]:
                return subprocess.CompletedProcess(cmd, 1, b"", b"Please sign in first")
            if cmd == ["claude", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"1.0.0\n", b"")
            if cmd == ["claude", "auth", "status"]:
                return subprocess.CompletedProcess(cmd, 0, b'{"loggedIn": false}', b"")
            if cmd == ["codex", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"1.0.0\n", b"")
            if cmd == ["codex", "login", "status"]:
                return subprocess.CompletedProcess(cmd, 1, b"", b"not logged in")
            raise AssertionError(f"Unexpected cmd: {cmd}")

        with mock.patch.object(providers, "resolve_cli_prefix", side_effect=fake_resolve), mock.patch(
            "subprocess.run", side_effect=fake_run_live
        ):
            provs_live = {p["id"]: p for p in reg2.list_providers(refresh=False)}

        self.assertEqual(provs_live["codebuddy"]["models"], ["only-live-model"])
        self.assertTrue(provs_live["codebuddy"]["models_scanned"])
        self.assertEqual(provs_live["opencode"]["models"], ["opencode-go/deepseek-v4.1-flash"])
        self.assertTrue(provs_live["opencode"]["models_scanned"])
        self.assertTrue(provs_live["opencode"]["signed_in"])
        self.assertFalse(provs_live["gemini"]["signed_in"])
        self.assertEqual(provs_live["gemini"]["models"], [])
        self.assertFalse(provs_live["gemini"]["models_scanned"])

    def test_default_members_uses_only_ready_scanned_providers(self) -> None:
        fake_providers = [
            {
                "id": "codebuddy",
                "name": "CodeBuddy",
                "enabled": True,
                "installed": True,
                "signed_in": True,
                "default_model": "missing-default",
                "models": ["alpha-1", "beta-2"],
                "model_labels": {"alpha-1": "Alpha One"},
            },
            {
                "id": "gemini",
                "name": "Google Antigravity",
                "enabled": True,
                "installed": True,
                "signed_in": False,
                "default_model": "gemini-4-neon",
                "models": ["gemini-4-neon"],
                "model_labels": {},
            },
            {
                "id": "claude",
                "name": "Claude Code",
                "enabled": False,
                "installed": True,
                "signed_in": True,
                "default_model": "claude-sonnet-4",
                "models": ["claude-sonnet-4"],
                "model_labels": {},
            },
            {
                "id": "codex",
                "name": "Codex",
                "enabled": True,
                "installed": True,
                "signed_in": True,
                "default_model": "gpt-5-codex",
                "models": [],
                "model_labels": {},
            },
            {
                "id": "custom-ready",
                "name": "Custom Ready",
                "enabled": True,
                "installed": True,
                "signed_in": True,
                "default_model": "m-two",
                "models": ["m-one", "m-two"],
                "model_labels": {},
            },
            {
                "id": "third-ready",
                "name": "Third Ready",
                "enabled": True,
                "installed": True,
                "signed_in": True,
                "default_model": "t-one",
                "models": ["t-one"],
                "model_labels": {},
            },
        ]
        ctx = api.build_context(rooms_root=self.home / "rooms", token="tok-def")
        with mock.patch.object(ctx.providers, "list_providers", return_value=fake_providers):
            members = ctx.engine._default_members()

        self.assertEqual(len(members), 2)
        self.assertEqual(members[0]["driver_id"], "codebuddy")
        self.assertEqual(members[0]["model"], "alpha-1")
        self.assertEqual(members[0]["name"], "Alpha One")
        self.assertTrue(members[0]["is_lead"])
        self.assertEqual(members[1]["driver_id"], "custom-ready")
        self.assertEqual(members[1]["model"], "m-two")
        self.assertEqual(members[1]["name"], "m-two")
        self.assertFalse(members[1]["is_lead"])


class TestIconServiceAndRoutes(_IsolatedHomeTestCase):
    def test_icon_sanitization_theming_manifest_and_refresh(self) -> None:
        calls: list[str] = []
        state = {"missing_available": False}
        dirty_svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)" viewBox="0 0 24 24">'
            b'<script>alert(2)</script><script src="evil.js"/>'
            b'<foreignObject width="10" height="10"><div>xss</div></foreignObject>'
            b'<a href="javascript:alert(3)" xlink:href="JAVASCRIPT:alert(4)" onclick=bad()>'
            b'<path fill="currentColor" d="M0 0h24v24H0z"/></a></svg>'
        )
        manifest_json = json.dumps({
            "files": [
                {"path": "/icons/futureai-color.svg"},
                {"path": "/icons/other.txt"},
            ]
        }).encode("utf-8")

        def fake_fetch(url: str, timeout: float) -> bytes:
            calls.append(url)
            if url == icon_service._MANIFEST_URL:
                return manifest_json
            if "openai.svg" in url:
                return dirty_svg
            if "models.dev/logos/xiaomi.svg" in url:
                return b'<svg viewBox="0 0 24 24"><path fill="currentColor" d="M1 1h2v2H1z"/></svg>'
            if "futureai-color.svg" in url:
                return b'<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="currentColor"/></svg>'
            if "newbrand.svg" in url and state["missing_available"]:
                return b'<svg viewBox="0 0 24 24"><rect width="24" height="24" fill="currentColor"/></svg>'
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        svc = icon_service.IconService(cache_dir=self.home / "icon-cache", fetch_bytes=fake_fetch)

        # Invalid slugs rejected without outbound calls.
        for bad in ("../openai", "OpenAI", "foo/bar", "a.svg", "", "-leading"):
            self.assertIsNone(svc.get_icon_svg(bad))
        self.assertEqual(calls, [])

        # Sanitization + dark/light theming + disk cache.
        dark = svc.get_icon_svg("openai", theme="dark")
        self.assertIsNotNone(dark)
        dark_text = dark.decode("utf-8")
        self.assertNotIn("<script", dark_text.lower())
        self.assertNotIn("<foreignobject", dark_text.lower())
        self.assertNotIn("onload=", dark_text.lower())
        self.assertNotIn("onclick=", dark_text.lower())
        self.assertNotIn("javascript:", dark_text.lower())
        self.assertIn("#e6edf3", dark_text)
        self.assertNotIn("currentColor", dark_text)

        cached_file = self.home / "icon-cache" / "svgs" / "openai.svg"
        self.assertTrue(cached_file.is_file())
        fetch_count_after_first = len(calls)

        light = svc.get_icon_svg("openai", theme="light")
        self.assertIsNotNone(light)
        self.assertIn("#18181b", light.decode("utf-8"))
        self.assertEqual(len(calls), fetch_count_after_first)

        # xiaomi special orange tinting.
        xm_light = svc.get_icon_svg("xiaomi", theme="light")
        xm_dark = svc.get_icon_svg("xiaomi", theme="dark")
        self.assertIsNotNone(xm_light)
        self.assertIsNotNone(xm_dark)
        self.assertIn("#ff6900", xm_light.decode("utf-8"))
        self.assertIn("#ff6900", xm_dark.decode("utf-8"))

        # Dynamic unmapped slug resolved via mocked manifest.
        fut = svc.get_icon_svg("futureai", theme="dark")
        self.assertIsNotNone(fut)
        self.assertIn("#e6edf3", fut.decode("utf-8"))
        self.assertTrue((self.home / "icon-cache" / "manifest.json").is_file())

        # Concurrent requests for same uncached slug issue only 1 outbound fetch.
        concurrent_calls = 0
        concurrent_lock = threading.Lock()

        def slow_fetch(url: str, timeout: float) -> bytes:
            nonlocal concurrent_calls
            with concurrent_lock:
                concurrent_calls += 1
            time.sleep(0.05)
            return b'<svg viewBox="0 0 24 24"><path fill="currentColor" d="M0 0h1v1z"/></svg>'

        svc_conc = icon_service.IconService(cache_dir=self.home / "icon-conc", fetch_bytes=slow_fetch)
        results: list[bytes | None] = []
        threads = [threading.Thread(target=lambda: results.append(svc_conc.get_icon_svg("anthropic"))) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(concurrent_calls, 1)
        self.assertTrue(all(r is not None for r in results))

        # HTTP routes + token check + negative cache cleared by POST /api/v2/icons/refresh + response headers.
        ctx = api.build_context(rooms_root=self.home / "rooms", token="tok-icons")
        ctx.icons = svc

        hdrs_no_tok = {"Host": "127.0.0.1:5880"}
        hdrs_tok = {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-icons"}

        # Negative cache behavior on missing icon.
        st_404, _, _ = api.dispatch_request("GET", "/api/v2/icons/newbrand.svg", {}, hdrs_no_tok, b"", ctx)
        self.assertEqual(st_404, 404)
        state["missing_available"] = True
        st_cached_404, _, _ = api.dispatch_request("GET", "/api/v2/icons/newbrand.svg", {}, hdrs_no_tok, b"", ctx)
        self.assertEqual(st_cached_404, 404)

        # POST /api/v2/icons/refresh requires token.
        st_403, _, _ = api.dispatch_request("POST", "/api/v2/icons/refresh", {}, hdrs_no_tok, b"{}", ctx)
        self.assertEqual(st_403, 403)
        st_ref, _, ref_body = api.dispatch_request("POST", "/api/v2/icons/refresh", {}, hdrs_tok, b"{}", ctx)
        self.assertEqual(st_ref, 200)
        self.assertTrue(ref_body["ok"])
        self.assertEqual(ref_body["manifest_count"], 1)
        self.assertFalse(ref_body["async"])

        # After refresh cleared negative cache, newbrand resolves.
        st_200, ctype, svg_out = api.dispatch_request(
            "GET", "/api/v2/icons/newbrand.svg", {"theme": ["dark"]}, hdrs_no_tok, b"", ctx
        )
        self.assertEqual(st_200, 200)
        self.assertTrue(ctype.startswith("image/svg+xml"))
        self.assertIn("#e6edf3", svg_out.decode("utf-8"))

        # GET /api/v2/providers?refresh=1 invokes icons.refresh_cache(async_manifest=True).
        with mock.patch.object(ctx.icons, "refresh_cache") as mock_refresh, mock.patch.object(
            ctx.providers, "list_providers", return_value=[]
        ):
            st_prov, _, _ = api.dispatch_request(
                "GET", "/api/v2/providers", {"refresh": ["1"]}, hdrs_no_tok, b"", ctx
            )
        self.assertEqual(st_prov, 200)
        mock_refresh.assert_called_once_with(async_manifest=True)

        # Live HTTP handler headers: CSP sandbox + Cache-Control public, max-age=300 on SVG.
        httpd = api.create_server("127.0.0.1", 0, ctx, serve_spa_root=False)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v2/icons/openai.svg?theme=dark", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Security-Policy"), "sandbox")
                self.assertEqual(resp.headers.get("Cache-Control"), "public, max-age=300")
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertTrue(resp.headers.get("Content-Type", "").startswith("image/svg+xml"))
                self.assertIn("#e6edf3", resp.read().decode("utf-8"))
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v2/health", timeout=5) as resp_h:
                self.assertEqual(resp_h.status, 200)
                self.assertEqual(resp_h.headers.get("Cache-Control"), "no-store")
                self.assertIsNone(resp_h.headers.get("Content-Security-Policy"))
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
