"""Comprehensive test suite for council_server (Python 3.10+ stdlib only)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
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

from council_server import api, chat_engine, checkpoints, cli, providers, roster, sse, worktree_dag  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    kw: dict = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace", "check": True}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return subprocess.run(["git", "-C", str(repo), *args], **kw).stdout.strip()


def _init_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "app.py").write_text("line1\nline2\n", encoding="utf-8")
    (path / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return _git(path, "rev-parse", "HEAD")


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict | None = None,
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        finally:
            exc.close()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


class CouncilHomeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="council-srv-test-")
        self.tmp_path = Path(self._tmp.name)
        self.home = self.tmp_path / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self._env_patch = mock.patch.dict(os.environ, {"COUNCIL_HOME": str(self.home)}, clear=False)
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()


class TestProvidersAndCodeBuddy(CouncilHomeTestCase):
    def test_providers_crud_no_raw_key_leak_and_presets(self) -> None:
        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")

        # Built-ins include codebuddy, gemini, codex, claude; claude default_hidden=True.
        with mock.patch("shutil.which", return_value=None), \
                mock.patch.object(providers, "_codex_desktop_paths", return_value=[]), \
                mock.patch.object(providers, "_opencode_desktop_paths", return_value=[]):
            provs = {p["id"]: p for p in reg.list_providers(refresh=True)}
        self.assertIn("codebuddy", provs)
        self.assertIn("gemini", provs)
        self.assertIn("codex", provs)
        self.assertIn("claude", provs)
        self.assertTrue(provs["claude"]["default_hidden"])
        self.assertFalse(provs["claude"]["enabled"])
        self.assertFalse(provs["codex"]["installed"])
        self.assertFalse(provs["codex"]["signed_in"])
        self.assertEqual(provs["codex"]["status_text"], "Not installed")

        # Toggle built-in enabled/default_model, and refuse delete.
        updated_claude = reg.update_provider("claude", {"enabled": True, "default_model": "sonnet"})
        self.assertTrue(updated_claude["enabled"])
        self.assertEqual(updated_claude["default_model"], "sonnet")
        with self.assertRaises(providers.ProviderError):
            reg.delete_provider("codebuddy")

        # Create custom OpenAI provider with secret key -> never leak raw key!
        secret_key = "sk-super-secret-value-9876"
        created = reg.create_provider({
            "id": "my-openai",
            "kind": "openai_api",
            "name": "My OpenAI",
            "default_model": "gpt-test",
            "models": ["gpt-test", "gpt-fast"],
            "config": {
                "base_url": "https://api.example.com/v1",
                "api_key": secret_key,
                "extra_headers": {"X-Auth-Custom": "hide-me", "X-Team": "alpha"},
            },
        })
        self.assertNotIn(secret_key, json.dumps(created))
        self.assertTrue(created["config"]["api_key_set"])
        self.assertEqual(created["config"]["api_key_suffix"], "9876")
        self.assertEqual(created["config"]["extra_headers"]["X-Auth-Custom"], "****")
        self.assertEqual(created["config"]["extra_headers"]["X-Team"], "alpha")

        # PATCH omitting or passing blank api_key preserves existing key.
        patched = reg.update_provider("my-openai", {"name": "My OpenAI v2", "config": {"api_key": ""}})
        self.assertEqual(patched["name"], "My OpenAI v2")
        self.assertTrue(patched["config"]["api_key_set"])
        self.assertEqual(patched["config"]["api_key_suffix"], "9876")
        self.assertEqual(reg.get_provider_internal("my-openai")["config"]["api_key"], secret_key)

        # GET list and presets never leak raw key, and presets include curated + custom.
        all_provs = reg.list_providers()
        self.assertNotIn(secret_key, json.dumps(all_provs))
        presets = reg.list_presets()
        preset_names = [p["name"] for p in presets]
        for expected in (
            "CodeBuddy · DeepSeek V4 Pro",
            "CodeBuddy · GLM 5.4",
            "CodeBuddy · Kimi K3.1 Pro",
            "CodeBuddy · MiniMax M4",
            "CodeBuddy · Hy4 Standard",
            "Antigravity (Gemini)",
            "Codex",
            "My OpenAI v2",
        ):
            self.assertIn(expected, preset_names)

        # Explicit clear_api_key wipes the secret.
        cleared = reg.update_provider("my-openai", {"clear_api_key": True})
        self.assertFalse(cleared["config"]["api_key_set"])
        self.assertIsNone(cleared["config"]["api_key_suffix"])

        # Custom CLI provider CRUD + delete.
        reg.create_provider({
            "id": "my-cli",
            "kind": "custom_cli",
            "name": "Local CLI",
            "config": {"cli_path": sys.executable, "args_template": ["-c", "print('hi')"]},
        })
        reg.delete_provider("my-cli")
        reg.delete_provider("my-openai")
        self.assertIsNone(reg.get_provider_public("my-openai"))

    def test_codebuddy_readonly_defense_in_depth_and_stream_parsing(self) -> None:
        settings_path = self.tmp_path / "cb-settings.json"
        providers.write_codebuddy_settings(settings_path, read_only=True)
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertTrue(settings["disableAllHooks"])
        self.assertEqual(
            settings["permissions"]["deny"],
            ["Write(*)", "Edit(*)", "Bash(*)", "PowerShell(*)", "NotebookEdit(*)"],
        )

        argv = providers.build_codebuddy_args(
            read_only=True,
            settings_path=settings_path,
            model="deepseek-v4-pro",
            session_id="sess-1",
            include_partial=True,
        )
        for flag in (
            "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--model", "deepseek-v4-pro", "--resume", "sess-1",
            "--tools", providers.CODEBUDDY_READONLY_TOOLS,
            "--disallowedTools", providers.CODEBUDDY_DISALLOWED_TOOLS,
            "--strict-mcp-config", "--setting-sources", "",
            "--permission-mode", "dontAsk", "--settings", str(settings_path),
        ):
            self.assertIn(flag, argv)

        # Windows shim resolution resolves directly to ["node", ".../bin/codebuddy"], never cmd.exe.
        npm_dir = self.tmp_path / "npm"
        shim = npm_dir / "codebuddy.cmd"
        entry = npm_dir / "node_modules" / "@tencent-ai" / "codebuddy-code" / "bin" / "codebuddy"
        entry.parent.mkdir(parents=True, exist_ok=True)
        shim.write_text("@echo off\n", encoding="utf-8")
        entry.write_text("// codebuddy\n", encoding="utf-8")
        with mock.patch.object(providers, "WINDOWS", True), mock.patch("shutil.which", return_value="C:\\Program Files\\nodejs\\node.exe"):
            resolved = providers.resolve_cli_prefix("codebuddy", override=str(shim))
            self.assertEqual(resolved, ["C:\\Program Files\\nodejs\\node.exe", str(entry)])
            self.assertNotIn("cmd", resolved[0].lower())

        # Stream-json parsing handles init, stream_event, assistant (without duplicating text), usage_update, result.
        deltas: list[tuple[str, str]] = []
        steps: list[dict] = []
        usages: list[dict] = []
        state = {"session_id": None, "model": None, "text_chunks": [], "steps": [], "usage": {}, "result_text": "", "error": None}
        events = [
            {"type": "system", "subtype": "init", "session_id": "cb-123", "model": "deepseek-v4-pro", "tools": ["Write", "Read"]},
            {"type": "stream_event", "event": {"delta": {"type": "thinking_delta", "thinking": "Plan... "}}},
            {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "Hello "}}},
            {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "world"}}},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "Plan... "},
                        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "app.py"}},
                        {"type": "text", "text": "Hello world"},
                    ]
                },
            },
            {
                "type": "system",
                "subtype": "usage_update",
                "_meta": {
                    "codebuddy.ai/contextUsed": 6252,
                    "codebuddy.ai/sessionCost": {"total": {"credits": 1.08, "usage": {"inputTokens": 5740, "outputTokens": 47}}},
                },
            },
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "Hello world",
                "session_id": "cb-123",
                "duration_ms": 1400,
                "usage": {"input_tokens": 5740, "output_tokens": 47},
                "modelUsage": {"deepseek-v4-pro": {"contextWindow": 1000000, "maxOutputTokens": 128000}},
            },
        ]
        for ev in events:
            providers.parse_codebuddy_event(
                ev, state,
                on_delta=lambda k, c: deltas.append((k, c)),
                on_step=steps.append,
                on_usage=usages.append,
            )
        self.assertEqual(state["session_id"], "cb-123")
        self.assertEqual("".join(state["text_chunks"]), "Hello world")
        self.assertEqual([c for k, c in deltas if k == "text"], ["Hello ", "world"])
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["tool"], "Read")
        self.assertEqual(state["usage"]["context_used"], 6252)
        self.assertEqual(state["usage"]["credits"], 1.08)
        self.assertEqual(state["usage"]["context_window"], 1000000)


class TestOpenAIStreamingToolLoop(CouncilHomeTestCase):
    def test_openai_sse_streaming_and_readonly_tool_loop(self) -> None:
        ws = self.tmp_path / "ws"
        ws.mkdir()
        (ws / "hello.txt").write_text("SECRET_MARKER_42\n", encoding="utf-8")
        seen_bodies: list[dict] = []

        class FakeOpenAIHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen_bodies.append(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                tool_msgs = [m for m in body["messages"] if m.get("role") == "tool"]
                if not tool_msgs and body.get("tools"):
                    # Emit streamed tool call for read_file + traversal attempt.
                    chunks = [
                        {"model": "fake-gpt", "choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "read_file", "arguments": '{"path": "he'}}]}}]},
                        {"model": "fake-gpt", "choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'llo.txt"}'}}]}}]},
                        {"model": "fake-gpt", "choices": [{"delta": {"tool_calls": [{"index": 1, "id": "c2", "function": {"name": "read_file", "arguments": '{"path": "../outside.txt"}'}}]}}]},
                    ]
                elif tool_msgs:
                    # Verify tool output returned real content and blocked traversal.
                    assert "SECRET_MARKER_42" in tool_msgs[0]["content"]
                    assert "error" in tool_msgs[1]["content"].lower()
                    chunks = [
                        {"model": "fake-gpt", "choices": [{"delta": {"content": "Found "}}]},
                        {"model": "fake-gpt", "choices": [{"delta": {"content": "marker 42"}}]},
                        {"model": "fake-gpt", "usage": {"prompt_tokens": 25, "completion_tokens": 7}, "choices": []},
                    ]
                else:
                    chunks = [
                        {"model": "fake-gpt", "choices": [{"delta": {"content": "OK"}}]},
                    ]
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAIHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
            reg.create_provider({
                "id": "fake-oai",
                "kind": "openai_api",
                "name": "Fake OAI",
                "default_model": "fake-gpt",
                "config": {"base_url": f"http://127.0.0.1:{port}/v1", "api_key": "sk-test-1234"},
            })
            deltas: list[str] = []
            steps: list[dict] = []
            res = providers.run_provider_turn(
                reg.get_provider_internal("fake-oai"),
                prompt="Check hello.txt",
                workspace=ws,
                read_only=True,
                on_delta=lambda k, c: deltas.append(c) if k == "text" else None,
                on_step=steps.append,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["text"], "Found marker 42")
            self.assertEqual(deltas, ["Found ", "marker 42"])
            self.assertEqual(res["usage"]["input_tokens"], 25)
            self.assertEqual(res["usage"]["output_tokens"], 7)
            self.assertGreaterEqual(len(steps), 2)

            # Test non-destructive /test ping.
            test_res = reg.test_provider("fake-oai")
            self.assertTrue(test_res["ok"])
            self.assertEqual(test_res["reply"], "OK")
        finally:
            srv.shutdown()
            srv.server_close()


class TestRosterRoutingAndStaged(CouncilHomeTestCase):
    def _make_engine(self, turn_runner):
        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
        hub = sse.EventHub()
        eng = chat_engine.ChatEngine(
            rooms_root=self.home / "rooms",
            provider_registry=reg,
            event_hub=hub,
            turn_runner=turn_runner,
        )
        return eng, hub

    def _wait_idle(self, eng: chat_engine.ChatEngine, room_id: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            detail = eng.get_room_detail(room_id)
            if not detail["active_turns"] and detail["room"]["status"] != "running":
                return detail
            time.sleep(0.03)
        return eng.get_room_detail(room_id)

    def test_dynamic_invite_catchup_and_kick_kills_live_turn_and_flags_handoff(self) -> None:
        started = threading.Event()
        cancelled_seen = threading.Event()

        def fake_runner(prov, *, prompt, cancel_token=None, **_kw):
            started.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if cancel_token and cancel_token.is_cancelled:
                    cancelled_seen.set()
                    raise providers.TurnCancelled(cancel_token.reason)
                time.sleep(0.02)
            return {"ok": True, "text": "Finished", "usage": {}}

        eng, hub = self._make_engine(fake_runner)
        room = eng.create_room({
            "title": "Roster Room",
            "task": "Important opening architecture decision ABC123",
            "members": [
                {"name": "Alpha", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True},
                {"name": "Beta", "driver_id": "codebuddy", "model": "glm-5.4"},
            ],
        })
        rid = room["id"]
        # Seed a pending handoff referencing Alpha.
        alpha = eng.get_room_detail(rid)["members"][0]
        eng.approve_room(rid, {
            "action": "edit_handoffs",
            "handoffs": [{"from": alpha["id"], "to": "Beta", "title": "Build X"}],
        })

        # Invite latecomer Gamma with tight catch-up budget.
        joined = eng.add_member(rid, {
            "name": "Gamma",
            "driver_id": "codebuddy",
            "model": "kimi-k3.1-pro",
            "catchup_budget_chars": 600,
        })
        self.assertIn("ABC123", joined["member"]["catchup_digest"])
        self.assertLessEqual(len(joined["member"]["catchup_digest"]), 600)

        # Launch turn for Alpha, wait until running, then kick Alpha.
        sub, _ = hub.subscribe(rid, since=0)
        eng.post_message(rid, {"text": "@Alpha please work slowly"})
        self.assertTrue(started.wait(timeout=3.0))
        kick = eng.kick_member(rid, alpha["id"])
        self.assertTrue(kick["ok"])
        self.assertTrue(kick["cancelled_turn"])
        self.assertEqual(kick["affected_handoffs"], [1])
        self.assertTrue(cancelled_seen.wait(timeout=3.0))

        detail = self._wait_idle(eng, rid)
        # Historical member stays in members list with removed=True.
        alpha_after = next(m for m in detail["members"] if m["id"] == alpha["id"])
        self.assertTrue(alpha_after["removed"])
        self.assertTrue(detail["handoffs"][0]["member_removed"])
        self.assertTrue(detail["handoffs"][0]["needs_reassignment"])
        hub.unsubscribe(sub)

    def test_routing_mention_lead_delegation_and_parallel_roundtable(self) -> None:
        calls: list[str] = []
        barrier = threading.Barrier(2, timeout=3.0)

        def fake_runner(prov, *, prompt, system_prompt, **_kw):
            name = system_prompt.split(" participating")[0].replace("You are ", "").strip()
            calls.append(name)
            if "LeadDelegate" in name and "delegate-now" in prompt:
                return {"ok": True, "text": "Delegating to @Worker now.", "usage": {"input_tokens": 5, "output_tokens": 3}}
            if "RT-" in name:
                barrier.wait()  # Proves concurrent thread execution!
                return {"ok": True, "text": f"Reply from {name}", "usage": {}}
            return {"ok": True, "text": f"Done by {name}", "usage": {}}

        eng, _ = self._make_engine(fake_runner)
        # mention_or_lead
        r1 = eng.create_room({
            "title": "Mention Room",
            "routing_mode": "mention_or_lead",
            "members": [
                {"name": "LeadDelegate", "driver_id": "codebuddy", "is_lead": True},
                {"name": "Worker", "driver_id": "codebuddy"},
            ],
        })
        eng.post_message(r1["id"], {"text": "@Worker handle this"})
        self._wait_idle(eng, r1["id"])
        self.assertEqual(calls, ["Worker"])

        calls.clear()
        eng.post_message(r1["id"], {"text": "delegate-now"})
        self._wait_idle(eng, r1["id"])
        self.assertEqual(calls, ["LeadDelegate", "Worker"])

        # parallel_roundtable concurrent threads verified via Barrier(2)
        calls.clear()
        r2 = eng.create_room({
            "title": "Roundtable",
            "routing_mode": "parallel_roundtable",
            "members": [
                {"name": "RT-One", "driver_id": "codebuddy"},
                {"name": "RT-Two", "driver_id": "codebuddy"},
            ],
        })
        eng.post_message(r2["id"], {"text": "Thoughts?"})
        detail = self._wait_idle(eng, r2["id"])
        self.assertCountEqual(calls, ["RT-One", "RT-Two"])
        self.assertEqual(len([m for m in detail["messages"] if m["role"] == "assistant"]), 2)

    def test_staged_discuss_approval_revise_fix_review_excludes_plan_and_challenge(self) -> None:
        ws = self.tmp_path / "staged-ws"
        ws.mkdir()
        (ws / "main.py").write_text("x = 1\n", encoding="utf-8")
        review_prompts: list[str] = []

        def fake_runner(prov, *, prompt, system_prompt, workspace=None, read_only=True, **_kw):
            if "Phase 1 (Read-Only Discussion)" in prompt:
                return {
                    "ok": True,
                    "text": (
                        "Drafting plan.\n"
                        "````council-file:COUNCIL_PLAN.md\n# Big Plan\nPLAN_UNIQUE_SENTINEL\n````\n"
                        "````council-handoff\n"
                        '[{"from": "Planner", "to": "Builder", "title": "Update main", "goal": "Change x to 2"}]\n'
                        "````"
                    ),
                    "usage": {},
                }
            if "Handoff Step" in prompt and workspace and not read_only:
                (workspace / "main.py").write_text("x = 2\n", encoding="utf-8")
                return {"ok": True, "text": "Updated main.py", "usage": {}}
            if "Phase 3 (Cold Read-Only Group Review)" in prompt:
                review_prompts.append(prompt)
                return {"ok": True, "text": "Looks clean.", "usage": {}}
            if "speaker-blind" in system_prompt.lower() or "TIEBREAK" in prompt:
                return {"ok": True, "text": "CHECK\nVerify x=2 has tests.", "usage": {}}
            return {"ok": True, "text": "ok", "usage": {}}

        eng, _ = self._make_engine(fake_runner)
        room = eng.create_room({
            "title": "Staged Room",
            "task": "Update x to 2 safely",
            "workspace": str(ws),
            "routing_mode": "staged",
            "members": [
                {"name": "Planner", "driver_id": "codebuddy", "is_lead": True},
                {"name": "Builder", "driver_id": "codebuddy"},
            ],
        })
        rid = room["id"]
        eng.post_message(rid, {"text": "Start Phase 1"})
        detail = self._wait_idle(eng, rid)
        self.assertEqual(detail["workflow_state"]["phase"], "awaiting_approval")
        self.assertTrue((ws / "COUNCIL_PLAN.md").is_file())
        self.assertEqual(len(detail["handoffs"]), 1)

        # Revise returns to awaiting_approval
        eng.approve_room(rid, {"action": "revise", "message": "Clarify acceptance"})
        time.sleep(0.05)
        detail = self._wait_idle(eng, rid)
        self.assertEqual(detail["workflow_state"]["phase"], "awaiting_approval")

        # Approve executes Phase 2 + Phase 3 cold review excluding COUNCIL_PLAN.md
        eng.approve_room(rid, {"action": "approve", "parallel_worktrees": False})
        time.sleep(0.05)
        detail = self._wait_idle(eng, rid)
        self.assertEqual(detail["workflow_state"]["phase"], "done")
        self.assertTrue(review_prompts)
        self.assertNotIn("PLAN_UNIQUE_SENTINEL", review_prompts[0])
        self.assertIn("x = 2", review_prompts[0])

        # Fix launches targeted step + auto re-review
        prev_reviews = len(review_prompts)
        eng.fix_room(rid, {"handoffs": [{"from": "Planner", "to": "Builder", "title": "Follow-up fix"}]})
        time.sleep(0.05)
        detail = self._wait_idle(eng, rid)
        self.assertEqual(detail["workflow_state"]["phase"], "done")
        self.assertGreater(len(review_prompts), prev_reviews)

        # Challenge runs asynchronously and emits a speaker-blind check message
        assistant_seq = next(m["seq"] for m in detail["messages"] if m["role"] == "assistant")
        ch_job = eng.challenge_message(rid, {"message_seq": assistant_seq, "concern": "Missing tests?", "reviewer_driver_id": "codebuddy"})
        self.assertTrue(ch_job["ok"])
        self.assertEqual(ch_job["status"], "running")
        detail = self._wait_idle(eng, rid)
        ch_msg = next(m for m in detail["messages"] if m["role"] == "challenge")
        self.assertEqual(ch_msg["role"], "challenge")
        self.assertEqual(ch_msg["assessment"], "check")


class TestGitCheckpointsAndWorktreeDag(CouncilHomeTestCase):
    def test_hidden_ref_checkpoints_preserve_head_and_restore_with_backup(self) -> None:
        repo = self.tmp_path / "repo"
        init_head = _init_git_repo(repo)
        room_dir = self.home / "rooms" / "cp-room"
        room_dir.mkdir(parents=True)

        (repo / "app.py").write_text("v1\n", encoding="utf-8")
        (repo / "notes.txt").write_text("keep-me\n", encoding="utf-8")
        cp = checkpoints.create_checkpoint(repo, room_dir, "cp-room", message="Snapshot v1")
        self.assertTrue(cp["ref"].startswith("refs/council/checkpoints/cp-room/"))
        self.assertEqual(_git(repo, "rev-parse", "HEAD"), init_head)
        self.assertEqual(_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertEqual(_git(repo, "diff", "--cached", "--name-only"), "")

        # Mutate tracked file + add extra untracked file
        (repo / "app.py").write_text("v2-broken\n", encoding="utf-8")
        (repo / "extra.tmp").write_text("delete-on-restore\n", encoding="utf-8")
        res = checkpoints.restore_checkpoint(repo, room_dir, "cp-room", cp["id"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["backup_checkpoint"]["kind"], "safety_backup")
        self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "v1\n")
        self.assertEqual((repo / "notes.txt").read_text(encoding="utf-8"), "keep-me\n")
        self.assertFalse((repo / "extra.tmp").exists())
        self.assertEqual(_git(repo, "rev-parse", "HEAD"), init_head)

    def test_parallel_dag_worktrees_automerge_conflict_resolve_and_serial_fallback(self) -> None:
        # DAG cycle detection
        with self.assertRaises(worktree_dag.WorktreeError):
            worktree_dag.build_dag_waves([
                {"index": 1, "depends_on": [2]},
                {"index": 2, "depends_on": [1]},
            ])

        # Non-git serial fallback
        plain = self.tmp_path / "plain"
        plain.mkdir()
        events: list[tuple[str, dict]] = []
        ex_plain = worktree_dag.WorktreeDagExecutor(room_id="plain-r", workspace=plain, emit=lambda t, d: events.append((t, d)))
        out_plain = ex_plain.execute([{"index": 1, "title": "s1"}], lambda step, ws: {"ok": True})
        self.assertEqual(out_plain["mode"], "serial")
        self.assertTrue(any(d.get("mode") == "serial_fallback" for t, d in events if t == "worktree_progress"))

        # Parallel non-conflicting auto-merge
        repo = self.tmp_path / "dag-repo"
        _init_git_repo(repo)
        events.clear()
        ex = worktree_dag.WorktreeDagExecutor(room_id="dag-ok", workspace=repo, emit=lambda t, d: events.append((t, d)))
        steps = [
            {"index": 1, "title": "add a", "depends_on": []},
            {"index": 2, "title": "add b", "depends_on": []},
            {"index": 3, "title": "combine", "depends_on": [1, 2]},
        ]

        def run_ok(step, wt_path):
            if step["index"] == 1:
                (wt_path / "a.txt").write_text("from-1\n", encoding="utf-8")
            elif step["index"] == 2:
                (wt_path / "b.txt").write_text("from-2\n", encoding="utf-8")
            else:
                (wt_path / "c.txt").write_text(
                    (wt_path / "a.txt").read_text(encoding="utf-8") + (wt_path / "b.txt").read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
            return {"ok": True, "step_index": step["index"]}

        out_ok = ex.execute(steps, run_ok)
        self.assertEqual(out_ok["mode"], "worktree_dag")
        self.assertEqual(out_ok["conflicts"], [])
        self.assertEqual((repo / "a.txt").read_text(encoding="utf-8"), "from-1\n")
        self.assertEqual((repo / "b.txt").read_text(encoding="utf-8"), "from-2\n")
        self.assertEqual((repo / "c.txt").read_text(encoding="utf-8"), "from-1\nfrom-2\n")

        # Conflicting parallel edits -> detect without clobbering, then resolve via theirs & abort.
        repo2 = self.tmp_path / "dag-conflict"
        _init_git_repo(repo2)
        ex2 = worktree_dag.WorktreeDagExecutor(room_id="dag-cf", workspace=repo2, emit=lambda t, d: events.append((t, d)))
        csteps = [
            {"index": 1, "title": "edit 1", "depends_on": []},
            {"index": 2, "title": "edit 2", "depends_on": []},
        ]

        def run_conflict(step, wt_path):
            (wt_path / "app.py").write_text(f"from-step-{step['index']}\n", encoding="utf-8")
            return {"ok": True, "step_index": step["index"]}

        out_cf = ex2.execute(csteps, run_conflict)
        self.assertEqual(len(out_cf["conflicts"]), 1)
        self.assertIn("app.py", out_cf["conflicts"][0]["files"])
        res_cf = worktree_dag.resolve_worktree_conflict(repo2, 2, "theirs", out_cf["conflicts"])
        self.assertTrue(res_cf["ok"])
        self.assertEqual((repo2 / "app.py").read_text(encoding="utf-8"), "from-step-2\n")

        # Cross-room canonical workspace lock blocks concurrent acquisition.
        with worktree_dag.workspace_lock(repo2, room_id="room-a", timeout=0):
            with self.assertRaises(worktree_dag.WorktreeError):
                with worktree_dag.workspace_lock(repo2, room_id="room-b", timeout=0):
                    pass


class TestHttpRestSseSecurityAndCli(CouncilHomeTestCase):
    def test_rest_security_sse_files_diff_legacy_and_spa(self) -> None:
        ws = self.tmp_path / "ws"
        _init_git_repo(ws)
        dist = self.tmp_path / "dist"
        dist.mkdir()
        (dist / "index.html").write_text("<html><head></head><body>Council SPA</body></html>", encoding="utf-8")

        # Seed a legacy room to verify read compatibility.
        legacy_dir = self.home / "rooms" / "legacy-chat"
        legacy_dir.mkdir(parents=True)
        (legacy_dir / "room.json").write_text(json.dumps({"name": "Legacy Room", "host": "codex"}), encoding="utf-8")
        (legacy_dir / "dialogue.json").write_text(json.dumps({
            "room": "legacy-chat",
            "workflow": "staged",
            "phase": "discuss",
            "status": "idle",
            "task": "Old task",
            "seats": ["gemini", "codex"],
            "events": [{"seq": 1, "type": "human_note", "text": "hello legacy", "at": 100}],
        }), encoding="utf-8")

        ctx = api.build_context(rooms_root=self.home / "rooms", token="tok-secret", dist_dir=dist)
        httpd = api.create_server("127.0.0.1", 0, ctx, serve_spa_root=True)
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            # Health
            code, health = _http_json(f"{base}/api/v2/health")
            self.assertEqual(code, 200)
            self.assertTrue(health["ok"])
            self.assertEqual(health["version"], "4.0.0")

            # Host & Origin checks (dispatch_request)
            st, _, _ = api.dispatch_request("GET", "/api/v2/health", {}, {"Host": "evil.com"}, b"", ctx)
            self.assertEqual(st, 403)
            st, _, _ = api.dispatch_request("GET", "/api/v2/health", {}, {"Host": "127.0.0.1.evil.com"}, b"", ctx)
            self.assertEqual(st, 403)
            st, _, _ = api.dispatch_request("GET", "/api/v2/health", {}, {"Host": "[::1]:5880", "Origin": "file://"}, b"", ctx)
            self.assertEqual(st, 200)
            st, _, _ = api.dispatch_request("GET", "/api/v2/health", {}, {"Host": "localhost:5880", "Origin": ""}, b"", ctx)
            self.assertEqual(st, 200)
            st, _, _ = api.dispatch_request("GET", "/api/v2/health", {}, {"Host": "localhost:5880", "Origin": "null"}, b"", ctx)
            self.assertEqual(st, 200)
            st, _, _ = api.dispatch_request("GET", "/api/v2/health", {}, {"Host": "localhost:5880", "Origin": "https://evil.example"}, b"", ctx)
            self.assertEqual(st, 403)

            # CSRF enforced on mutating routes
            code, _ = _http_json(f"{base}/api/v2/rooms", method="POST", body={"title": "NoToken"})
            self.assertEqual(code, 403)

            tok_headers = {"X-Council-Token": "tok-secret"}
            # Legacy room visible and read-only
            code, rooms_resp = _http_json(f"{base}/api/v2/rooms")
            self.assertEqual(code, 200)
            leg = next(r for r in rooms_resp["rooms"] if r["id"] == "legacy-chat")
            self.assertTrue(leg["legacy"])
            code, leg_detail = _http_json(f"{base}/api/v2/rooms/legacy-chat")
            self.assertEqual(code, 200)
            self.assertTrue(any("Old task" in m["text"] for m in leg_detail["messages"]))
            code, _ = _http_json(f"{base}/api/v2/rooms/legacy-chat", method="PATCH", headers=tok_headers, body={"title": "No"})
            self.assertEqual(code, 409)

            # Create v2 room & test files + traversal rejection + plan + diff
            code, created = _http_json(
                f"{base}/api/v2/rooms",
                method="POST",
                headers=tok_headers,
                body={"title": "HTTP Room", "workspace": str(ws), "members": []},
            )
            self.assertEqual(code, 201)
            rid = created["room"]["id"]

            code, dir_resp = _http_json(f"{base}/api/v2/rooms/{rid}/files")
            self.assertEqual(code, 200)
            self.assertEqual(dir_resp["kind"], "dir")
            code, file_resp = _http_json(f"{base}/api/v2/rooms/{rid}/files?path=app.py")
            self.assertEqual(code, 200)
            self.assertIn("line1", file_resp["content"])
            code, _ = _http_json(f"{base}/api/v2/rooms/{rid}/files?path=../secret.txt")
            self.assertEqual(code, 403)

            # PUT plan & verify diff scopes
            code, plan_res = _http_json(f"{base}/api/v2/rooms/{rid}/plan", method="PUT", headers=tok_headers, body={"content": "# My Plan\n"})
            self.assertEqual(code, 200)
            self.assertEqual((ws / "COUNCIL_PLAN.md").read_text(encoding="utf-8"), "# My Plan\n")

            (ws / "app.py").write_text("line1\nline2-changed\n", encoding="utf-8")
            code, diff_cum = _http_json(f"{base}/api/v2/rooms/{rid}/diff?scope=cumulative")
            self.assertEqual(code, 200)
            self.assertTrue(any(f["path"] == "app.py" for f in diff_cum["files"]))
            code, diff_unc = _http_json(f"{base}/api/v2/rooms/{rid}/diff?scope=uncommitted")
            self.assertEqual(code, 200)
            self.assertGreater(diff_unc["total_additions"], 0)
            code, diff_turn = _http_json(f"{base}/api/v2/rooms/{rid}/diff?scope=turn:99")
            self.assertEqual(code, 200)
            self.assertEqual(diff_turn["files"], [])
            code, diff_step = _http_json(f"{base}/api/v2/rooms/{rid}/diff?scope=step:99")
            self.assertEqual(code, 200)
            self.assertEqual(diff_step["files"], [])

            # SSE rejects bad token, streams connected + live event on valid token
            try:
                urllib.request.urlopen(f"{base}/api/v2/events?room={rid}&token=bad", timeout=3)
                self.fail("Expected 403 on bad SSE token")
            except urllib.error.HTTPError as exc:
                try:
                    self.assertEqual(exc.code, 403)
                finally:
                    exc.close()

            def trigger_event():
                time.sleep(0.15)
                _http_json(f"{base}/api/v2/rooms/{rid}/messages", method="POST", headers=tok_headers, body={"text": "ping", "trigger": False})

            threading.Thread(target=trigger_event, daemon=True).start()
            with urllib.request.urlopen(f"{base}/api/v2/events?room=*&token=tok-secret", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                buf = b""
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and b"event: message_created" not in buf:
                    line = resp.readline()
                    if not line:
                        break
                    buf += line
            text = buf.decode("utf-8")
            self.assertIn("event: connected", text)
            self.assertIn("event: message_created", text)

            # SPA serving + fallback + token injection
            with urllib.request.urlopen(f"{base}/app/rooms/abc", timeout=5) as resp:
                html = resp.read().decode("utf-8")
            self.assertIn("Council SPA", html)
            self.assertIn("window.__COUNCIL_TOKEN__", html)
        finally:
            ctx.engine.shutdown()
            httpd.shutdown()
            httpd.server_close()

    def test_parent_pid_watchdog_and_cli_startup_json(self) -> None:
        # Watchdog triggers cleanly when parent PID is not alive.
        fired = threading.Event()
        with mock.patch.object(cli, "pid_alive", return_value=False):
            t = cli.start_parent_watchdog(999999, fired.set, interval=0.05)
            self.assertTrue(fired.wait(timeout=2.0))
            t.join(timeout=1.0)

        # CLI startup prints one JSON line with ok/port/url/token/pid and exits on /shutdown.
        cli_script = SCRIPTS_DIR / "council_server" / "cli.py"
        env = {**os.environ, "COUNCIL_HOME": str(self.home)}
        kw: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True, "env": env}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        proc = subprocess.Popen(
            [sys.executable, str(cli_script), "--port", "0", "--no-open", "--root", str(self.home / "rooms")],
            **kw,
        )
        try:
            line = proc.stdout.readline().strip()
            info = json.loads(line)
            self.assertTrue(info["ok"])
            self.assertIsInstance(info["port"], int)
            self.assertEqual(info["url"], f"http://127.0.0.1:{info['port']}/")
            self.assertTrue(info["token"])
            self.assertEqual(info["pid"], proc.pid)
            code, res = _http_json(
                f"{info['url']}api/v2/shutdown",
                method="POST",
                headers={"X-Council-Token": info["token"]},
            )
            self.assertEqual(code, 200)
            self.assertTrue(res["ok"])
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()


class TestGate2Regressions(CouncilHomeTestCase):
    def test_gate2_contract_and_security_regressions(self) -> None:
        # 1. read_only_tools bool normalization on create & update (no TypeError / no re-enable on False).
        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
        p_false = reg.create_provider({
            "id": "oai-notools",
            "kind": "openai_api",
            "name": "No Tools",
            "config": {"base_url": "https://example.com/v1", "api_key": "sk-123456", "read_only_tools": False},
        })
        self.assertEqual(p_false["config"]["read_only_tools"], [])
        p_true = reg.update_provider("oai-notools", {"config": {"read_only_tools": True}})
        self.assertEqual(p_true["config"]["read_only_tools"], ["read_file", "list_dir", "search_text"])
        p_off = reg.update_provider("oai-notools", {"config": {"read_only_tools": False}})
        self.assertEqual(p_off["config"]["read_only_tools"], [])

        p_cli = reg.create_provider({
            "id": "cli-bool",
            "kind": "custom_cli",
            "name": "CLI Bool",
            "config": {"cli_path": sys.executable, "args_template": ["-V"], "read_only_tools": True},
        })
        self.assertEqual(p_cli["config"]["read_only_tools"], ["read_file", "list_dir", "search_text"])
        p_cli_off = reg.update_provider("cli-bool", {"config": {"read_only_tools": False}})
        self.assertEqual(p_cli_off["config"]["read_only_tools"], [])

        # 2. deliverables string normalization, 3. attachments & line_comments in prompt + empty text allowed,
        # 4. active_turns live stream buffers in get_room_detail, 6. ts, last_message_preview, use_worktree, member usage.
        streaming_gate = threading.Event()
        release_gate = threading.Event()
        seen_prompts: list[str] = []

        def fake_runner(prov, *, prompt, on_delta=None, on_step=None, on_usage=None, **_kw):
            seen_prompts.append(prompt)
            if on_delta:
                on_delta("thinking", "Analyzing...")
                on_delta("text", "Partial reply ")
            if on_step:
                on_step({"id": "s1", "tool": "Read", "kind": "read", "text": "app.py", "state": "run"})
            if on_usage:
                on_usage({"input_tokens": 11, "output_tokens": 4})
            streaming_gate.set()
            release_gate.wait(timeout=5.0)
            return {
                "ok": True,
                "text": "Partial reply done",
                "usage": {"input_tokens": 11, "output_tokens": 4, "credits": 0.5, "context_used": 100},
            }

        hub = sse.EventHub()
        eng = chat_engine.ChatEngine(
            rooms_root=self.home / "rooms",
            provider_registry=reg,
            event_hub=hub,
            turn_runner=fake_runner,
        )
        room = eng.create_room({
            "title": "Gate2 Room",
            "use_worktree": True,
            "members": [{"name": "Coder", "driver_id": "codebuddy", "is_lead": True}],
        })
        rid = room["id"]
        self.assertTrue(room["use_worktree"])
        eng.approve_room(rid, {
            "action": "edit_handoffs",
            "handoffs": [{"from": "Coder", "to": "Coder", "title": "Ship", "deliverables": "foo.py, bar.py\nbaz.py"}],
        })
        self.assertEqual(eng.get_room_detail(rid)["handoffs"][0]["deliverables"], ["foo.py", "bar.py", "baz.py"])

        # Empty text accepted when attachments/line_comments are present.
        posted = eng.post_message(rid, {
            "text": "",
            "attachments": [{"path": "src/app.py", "label": "App"}],
            "line_comments": [{"file": "src/app.py", "start_line": 10, "end_line": 12, "comment": "Fix boundary"}],
        })
        self.assertTrue(posted["triggered"])
        self.assertIn("ts", posted["message"])
        self.assertEqual(posted["message"]["ts"], posted["message"]["at"])
        self.assertTrue(streaming_gate.wait(timeout=3.0))

        # Live active_turns preserves text/thinking/steps/usage across get_room_detail!
        live_detail = eng.get_room_detail(rid)
        self.assertEqual(len(live_detail["active_turns"]), 1)
        at = live_detail["active_turns"][0]
        self.assertEqual(at["text"], "Partial reply ")
        self.assertEqual(at["thinking"], "Analyzing...")
        self.assertEqual(len(at["steps"]), 1)
        self.assertEqual(at["usage"]["input_tokens"], 11)

        release_gate.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            detail = eng.get_room_detail(rid)
            if not detail["active_turns"] and detail["room"]["status"] != "running":
                break
            time.sleep(0.02)
        self.assertIn("src/app.py", seen_prompts[0])
        self.assertIn("src/app.py:10-12: Fix boundary", seen_prompts[0])
        self.assertIn("Partial reply done", detail["room"]["last_message_preview"])
        self.assertEqual(detail["members"][0]["usage"]["input_tokens"], 11)
        self.assertEqual(detail["members"][0]["usage"]["output_tokens"], 4)
        self.assertEqual(detail["members"][0]["usage"]["credits"], 0.5)
        self.assertEqual(detail["members"][0]["usage"]["context_used"], 100)

        # 5. restore_checkpoint rejects traversal / invalid ref characters before invoking git.
        repo = self.tmp_path / "cp-sec-repo"
        _init_git_repo(repo)
        room_dir = self.home / "rooms" / rid
        for bad_cp in ("../../heads/main", "bad$ref", "foo..bar", ""):
            with self.assertRaises(checkpoints.CheckpointError):
                checkpoints.restore_checkpoint(repo, room_dir, rid, bad_cp)
        ctx = api.build_context(rooms_root=self.home / "rooms", token="t-sec")
        sec_room = ctx.engine.create_room({"title": "SecCP", "workspace": str(repo), "members": []})
        st, _, body = api.dispatch_request(
            "POST",
            f"/api/v2/rooms/{sec_room['id']}/checkpoints/bad%24ref/restore",
            {},
            {"Host": "127.0.0.1:5880", "X-Council-Token": "t-sec"},
            b"{}",
            ctx,
        )
        self.assertEqual(st, 400)
        self.assertIn("Invalid checkpoint id", body["error"])

        # 6b. worktree_dag sets step["branch"] and conflict["message"] alongside worktree_branch / detail.
        ex = worktree_dag.WorktreeDagExecutor(room_id="g2-wt", workspace=repo, emit=lambda _t, _d: None)
        csteps = [{"index": 1, "title": "e1"}, {"index": 2, "title": "e2"}]
        out = ex.execute(csteps, lambda s, wt: (wt / "app.py").write_text(f"step-{s['index']}\n", encoding="utf-8") and {"ok": True} or {"ok": True})
        self.assertEqual(csteps[0]["branch"], csteps[0]["worktree_branch"])
        self.assertEqual(len(out["conflicts"]), 1)
        self.assertEqual(out["conflicts"][0]["message"], out["conflicts"][0]["detail"])
        worktree_dag.resolve_worktree_conflict(repo, 2, "abort", out["conflicts"])


class TestGroupDiscussionAndMentions(CouncilHomeTestCase):
    def _wait_idle(self, eng: chat_engine.ChatEngine, room_id: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            detail = eng.get_room_detail(room_id)
            if not detail["active_turns"] and detail["room"]["status"] != "running":
                return detail
            time.sleep(0.02)
        return eng.get_room_detail(room_id)

    def test_resolve_mentions_no_shared_prefix_crossfire_and_unicode_all(self) -> None:
        members = [
            roster.make_member(name="CodeBuddy · DeepSeek V4 Pro", driver_id="codebuddy", model="deepseek-v4-pro"),
            roster.make_member(name="CodeBuddy · GLM 5.4", driver_id="codebuddy", model="glm-5.4"),
            roster.make_member(name="Antigravity (Gemini)", driver_id="gemini", model=""),
        ]
        # Exact full name must ONLY wake GLM 5.4, never DeepSeek V4 Pro!
        targets, saw = roster.resolve_mentions("请 @CodeBuddy · GLM 5.4 看看这个", None, members)
        self.assertTrue(saw)
        self.assertEqual([m["name"] for m in targets], ["CodeBuddy · GLM 5.4"])

        # Shared prefix / driver_id ("@codebuddy") must NOT fan out across both CodeBuddy members.
        targets_cb, saw_cb = roster.resolve_mentions("@codebuddy help", None, members)
        self.assertFalse(saw_cb)
        self.assertEqual(targets_cb, [])

        # Unique model alias still resolves cleanly.
        targets_mod, saw_mod = roster.resolve_mentions("@deepseek-v4-pro check", None, members)
        self.assertTrue(saw_mod)
        self.assertEqual([m["name"] for m in targets_mod], ["CodeBuddy · DeepSeek V4 Pro"])

        # @所有人 wakes every active non-muted member.
        targets_all, saw_all = roster.resolve_mentions("@所有人 大家怎么看？", None, members)
        self.assertTrue(saw_all)
        self.assertEqual(len(targets_all), 3)

    def test_group_discussion_sequential_convergence_stripping_and_continue_endpoint(self) -> None:
        prompts_seen: list[tuple[str, str]] = []
        turn_counter = {"n": 0}

        def fake_runner(prov, *, prompt, system_prompt, **_kw):
            name = system_prompt.split(" participating")[0].replace("You are ", "").strip()
            prompts_seen.append((name, prompt))
            turn_counter["n"] += 1
            n = turn_counter["n"]
            if n == 1:
                return {"ok": True, "text": "观点A：我建议先做方案甲。\nNEXT: @Beta\nSTATUS: CONTINUE", "usage": {}}
            if n == 2:
                return {"ok": True, "text": "回应 @Alpha：方案甲不错，但我担心性能。\nSTATUS: DONE", "usage": {}}
            if n == 3:
                return {"ok": True, "text": "同意，那我们收敛。\nSTATUS: DONE", "usage": {}}
            return {"ok": True, "text": f"补充发言 {n}。\nSTATUS: DONE", "usage": {}}

        ctx = api.build_context(rooms_root=self.home / "rooms", token="tok-gd", turn_runner=fake_runner)
        # Default routing_mode is now board (presence_dispatch="lead"); pass roundtable explicitly to test round-robin convergence.
        room = ctx.engine.create_room({
            "title": "微信群讨论",
            "presence_dispatch": "roundtable",
            "members": [
                {"name": "Alpha", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True},
                {"name": "Beta", "driver_id": "codebuddy", "model": "glm-5.4"},
            ],
        })
        rid = room["id"]
        self.assertEqual(room["routing_mode"], "board")
        self.assertEqual(room["presence_dispatch"], "roundtable")
        self.assertEqual(room["discussion_rounds"], 2)

        ctx.engine.post_message(rid, {"text": "讨论下缓存方案"})
        detail = self._wait_idle(ctx.engine, rid)

        # Agent 2 must have seen Agent 1's reply AND roster section!
        self.assertEqual(prompts_seen[0][0], "Alpha")
        self.assertIn("## 群聊成员", prompts_seen[0][1])
        self.assertEqual(prompts_seen[1][0], "Beta")
        self.assertIn("观点A：我建议先做方案甲。", prompts_seen[1][1])

        # Early convergence stopped after 3 turns (Alpha CONTINUE, Beta DONE, Alpha DONE) instead of 4!
        assistant_msgs = [m for m in detail["messages"] if m["role"] == "assistant"]
        self.assertEqual(len(assistant_msgs), 3)
        # Control lines stripped cleanly from stored display text!
        for m in assistant_msgs:
            self.assertNotIn("STATUS:", m["text"])
            self.assertNotIn("NEXT:", m["text"])
        self.assertEqual(assistant_msgs[0]["status_tag"], "CONTINUE")
        self.assertEqual(assistant_msgs[1]["status_tag"], "DONE")
        self.assertEqual(assistant_msgs[2]["status_tag"], "DONE")

        # POST /api/v2/rooms/<id>/continue triggers extra round.
        before_count = len(assistant_msgs)
        st, _, res = api.dispatch_request(
            "POST",
            f"/api/v2/rooms/{rid}/continue",
            {},
            {"Host": "127.0.0.1:5880", "X-Council-Token": "tok-gd"},
            json.dumps({"rounds": 1}).encode("utf-8"),
            ctx,
        )
        self.assertEqual(st, 202)
        self.assertTrue(res["ok"])
        detail_after = self._wait_idle(ctx.engine, rid)
        self.assertGreater(len([m for m in detail_after["messages"] if m["role"] == "assistant"]), before_count)

    def test_mention_or_lead_back_and_forth_and_parallel_wave2_crosstalk(self) -> None:
        # 1. mention_or_lead allows Lead -> @Peer -> @Lead wrap-up!
        seq_calls: list[str] = []

        def lead_runner(prov, *, prompt, system_prompt, **_kw):
            name = system_prompt.split(" participating")[0].replace("You are ", "").strip()
            seq_calls.append(name)
            if len(seq_calls) == 1:
                return {"ok": True, "text": "请 @Peer 补充风险。\nNEXT: @Peer\nSTATUS: CONTINUE", "usage": {}}
            if len(seq_calls) == 2:
                return {"ok": True, "text": "风险已补充，请 @Lead 做最终总结。\nNEXT: @Lead\nSTATUS: CONTINUE", "usage": {}}
            return {"ok": True, "text": "收到，总结完毕。\nSTATUS: DONE", "usage": {}}

        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
        eng1 = chat_engine.ChatEngine(rooms_root=self.home / "rooms", provider_registry=reg, event_hub=sse.EventHub(), turn_runner=lead_runner)
        r1 = eng1.create_room({
            "title": "Lead Loop",
            "routing_mode": "mention_or_lead",
            "members": [
                {"name": "Lead", "driver_id": "codebuddy", "is_lead": True},
                {"name": "Peer", "driver_id": "codebuddy"},
            ],
        })
        eng1.post_message(r1["id"], {"text": "评估方案"})
        self._wait_idle(eng1, r1["id"])
        self.assertEqual(seq_calls, ["Lead", "Peer", "Lead"])

        # 2. compare mode (legacy alias parallel_roundtable) runs a single strictly independent concurrent wave (Barrier(2))!
        barrier = threading.Barrier(2, timeout=3.0)
        rt_prompts: list[str] = []
        lk = threading.Lock()

        def rt_runner(prov, *, prompt, system_prompt, **_kw):
            name = system_prompt.split(" participating")[0].replace("You are ", "").strip()
            with lk:
                rt_prompts.append(prompt)
            barrier.wait()
            return {"ok": True, "text": f"W1-{name}-UNIQUE", "usage": {}}

        eng2 = chat_engine.ChatEngine(rooms_root=self.home / "rooms", provider_registry=reg, event_hub=sse.EventHub(), turn_runner=rt_runner)
        r2 = eng2.create_room({
            "title": "Compare Mode",
            "routing_mode": "parallel_roundtable",
            "discussion_rounds": 2,
            "members": [
                {"name": "P1", "driver_id": "codebuddy"},
                {"name": "P2", "driver_id": "codebuddy"},
            ],
        })
        self.assertEqual(r2["routing_mode"], "compare")
        eng2.post_message(r2["id"], {"text": "聊聊架构"})
        detail2 = self._wait_idle(eng2, r2["id"])
        assistant2 = [m for m in detail2["messages"] if m["role"] == "assistant"]
        self.assertEqual(len(assistant2), 2)
        self.assertEqual(len(rt_prompts), 2)
        # Strictly independent: neither reply sees the other's output.
        for p in rt_prompts:
            self.assertNotIn("W1-P1-UNIQUE", p)
            self.assertNotIn("W1-P2-UNIQUE", p)

    def test_persistent_chat_cwd_workspace_switch_invalidation_and_resume_retry(self) -> None:
        calls: list[dict] = []

        def fake_runner(prov, *, prompt, session_id=None, workspace=None, cli_cwd=None, **_kw):
            calls.append({
                "prompt": prompt,
                "session_id": session_id,
                "workspace": workspace,
                "cli_cwd": Path(cli_cwd).resolve() if cli_cwd else None,
            })
            # Simulate a dead/stale session failing once on --resume for call #4.
            if session_id == "sess-stale":
                return {"ok": False, "text": "", "error": "CodeBuddy returned no answer.", "usage": {}}
            if workspace is None:
                return {"ok": True, "text": "ok-noworkspace\nSTATUS: DONE", "session_id": "sess-chat", "session_cwd": str(cli_cwd), "usage": {}}
            return {
                "ok": True,
                "text": "ok-workspace\nSTATUS: DONE",
                "session_id": "sess-stale" if len(calls) == 3 else "sess-ws-fresh",
                "session_cwd": str(cli_cwd),
                "usage": {},
            }

        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
        eng = chat_engine.ChatEngine(rooms_root=self.home / "rooms", provider_registry=reg, event_hub=sse.EventHub(), turn_runner=fake_runner)
        room = eng.create_room({
            "title": "Auto Workspace CWD",
            "routing_mode": "mention_or_lead",
            "members": [{"name": "Solo", "driver_id": "codebuddy", "is_lead": True}],
        })
        rid = room["id"]
        # Mandatory workspace: omitting workspace auto-creates an isolated Git repo under COUNCIL_HOME/projects.
        self.assertTrue(room["has_workspace"])
        self.assertTrue(room["auto_created_workspace"])
        self.assertTrue(room["workspace_is_git"])
        auto_ws = Path(room["workspace"]).resolve()
        self.assertTrue(str(auto_ws).startswith(str((self.home / "projects").resolve())))
        self.assertTrue((auto_ws / ".council" / "memory.md").is_file())
        self.assertTrue((auto_ws / "README.md").is_file())

        # Turn 1 & Turn 2 share the exact same auto-created workspace cwd and resume session.
        eng.post_message(rid, {"text": "OPENING_FACT_777"})
        self._wait_idle(eng, rid)
        eng.post_message(rid, {"text": "follow up"})
        self._wait_idle(eng, rid)
        self.assertEqual(Path(calls[0]["workspace"]).resolve(), auto_ws)
        self.assertEqual(Path(calls[1]["workspace"]).resolve(), auto_ws)
        self.assertIsNotNone(calls[0]["cli_cwd"])
        self.assertTrue(calls[0]["cli_cwd"].is_dir())
        self.assertEqual(calls[0]["cli_cwd"], calls[1]["cli_cwd"])
        self.assertIsNone(calls[0]["session_id"])
        self.assertEqual(calls[1]["session_id"], "sess-ws-fresh")

        # Clearing workspace to None is disallowed.
        with self.assertRaises(chat_engine.EngineError):
            eng.update_room(rid, {"workspace": None})

        # Switching to another workspace invalidates session_id/session_cwd and re-injects full transcript (since_seq=0).
        ws = self.tmp_path / "bound-ws"
        ws.mkdir()
        eng.update_room(rid, {"workspace": str(ws)})
        detail_bound = eng.get_room_detail(rid)
        self.assertIsNone(detail_bound["members"][0]["session_id"])
        self.assertEqual(detail_bound["members"][0]["last_seen_seq"], 0)

        eng.post_message(rid, {"text": "after bind"})
        self._wait_idle(eng, rid)
        self.assertIsNone(calls[2]["session_id"])
        self.assertEqual(calls[2]["cli_cwd"], ws.resolve())
        self.assertIn("OPENING_FACT_777", calls[2]["prompt"])

        # Turn 4 resumes "sess-stale", fails with empty reply -> engine clears session and retries once fresh!
        eng.post_message(rid, {"text": "stale resume trigger"})
        detail_after = self._wait_idle(eng, rid)
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[3]["session_id"], "sess-stale")
        self.assertIsNone(calls[4]["session_id"])
        self.assertIn("OPENING_FACT_777", calls[4]["prompt"])
        self.assertEqual(detail_after["members"][0]["session_id"], "sess-ws-fresh")
        assistant_msgs = [m for m in detail_after["messages"] if m["role"] == "assistant"]
        self.assertEqual(assistant_msgs[-1]["status"], "done")
        self.assertEqual(assistant_msgs[-1]["text"], "ok-workspace")


if __name__ == "__main__":
    unittest.main()
