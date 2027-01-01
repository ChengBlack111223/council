"""Unit tests for v6.1 upgrades: external worktrees, OpenCode CLI, and auto-compaction."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "council" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from council_server import board_protocol, chat_engine, icon_service, providers, settings_store, sse, worktree_dag  # noqa: E402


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


class _V61TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="council-v61-test-")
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

    def _make_engine(self, runner) -> chat_engine.ChatEngine:
        hub = sse.EventHub()
        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
        settings = settings_store.SettingsStore(store_path=self.home / "settings.json")
        eng = chat_engine.ChatEngine(
            rooms_root=self.home / "rooms",
            provider_registry=reg,
            settings_store=settings,
            event_hub=hub,
            turn_runner=runner,
            start_coordinator=False,
        )
        self._engines.append(eng)
        return eng


class TestExternalWorktreesAndConfinement(_V61TestCase):
    def test_ensure_member_worktree_creates_outside_repo_and_avoids_trusted_home(self) -> None:
        repo = self.tmp_path / "parent" / "my-repo"
        _init_repo(repo)
        fake_home = self.tmp_path / "fake-home"
        fake_home.mkdir()
        # Simulate trustedWorkspaces containing fake_home AND ensure home_base is inside it.
        trusted = [fake_home]
        with mock.patch.object(worktree_dag, "council_home", return_value=fake_home / ".council"), mock.patch.object(
            worktree_dag, "_gemini_trusted_workspace_paths", return_value=trusted
        ), mock.patch.object(
            providers, "_gemini_trusted_workspaces", return_value=[str(fake_home)]
        ), mock.patch.dict(os.environ, {"COUNCIL_WORKTREES_DIR": ""}, clear=False):
            chosen_root = worktree_dag.external_worktrees_root(repo)
            self.assertEqual(chosen_root, (repo.parent / ".council-worktrees").resolve())
            info = worktree_dag.ensure_member_worktree(repo, "room-1", "m-agy-1", "agy-dev")
            wt_path = Path(info["worktree_path"]).resolve()
            self.assertTrue(wt_path.is_dir())
            self.assertTrue((wt_path / ".git").exists())
            self.assertFalse(worktree_dag._inside(wt_path, repo))
            self.assertTrue(worktree_dag._inside(wt_path, chosen_root))
            self.assertEqual(providers.gemini_owner(wt_path), str(wt_path).replace("\\", "/"))

    def test_legacy_in_repo_worktree_migrates_preserving_dirty_file(self) -> None:
        repo = self.tmp_path / "mig-parent" / "mig-repo"
        _init_repo(repo)
        room_slug = "room-mig"
        mem_id = "m-gemini-1"
        branch = f"council/{room_slug}/gem"
        legacy_wt = (repo / ".council-worktrees" / room_slug / mem_id).resolve()
        legacy_wt.parent.mkdir(parents=True, exist_ok=True)
        _git(repo, "worktree", "add", "-B", branch, str(legacy_wt), "HEAD")
        (legacy_wt / "wip.txt").write_text("unsaved work\n", encoding="utf-8")

        with mock.patch.object(worktree_dag, "_gemini_trusted_workspace_paths", return_value=[]):
            res = worktree_dag.ensure_member_worktree(repo, room_slug, mem_id, "gem")
        self.assertTrue(res["created"])
        new_wt = Path(res["worktree_path"]).resolve()
        self.assertFalse(worktree_dag._inside(new_wt, repo))
        self.assertFalse(legacy_wt.exists())
        self.assertTrue((new_wt / "wip.txt").is_file())
        self.assertEqual((new_wt / "wip.txt").read_text(encoding="utf-8"), "unsaved work\n")
        self.assertFalse((repo / ".council-worktrees").exists())

    def test_compare_workspace_external_for_confinement_only_when_requested(self) -> None:
        repo = self.tmp_path / "cmp-parent" / "cmp-repo"
        _init_repo(repo)
        with mock.patch.object(worktree_dag, "_gemini_trusted_workspace_paths", return_value=[]), mock.patch.object(
            providers, "_gemini_trusted_workspaces", return_value=[]
        ):
            def_info = worktree_dag.ensure_compare_workspace(
                repo, "room-cmp", "m-cb", handle="cb", display_name="CodeBuddy"
            )
            self.assertTrue(worktree_dag._inside(Path(def_info["path"]), repo / "council-compare"))

            ext_info = worktree_dag.ensure_compare_workspace(
                repo,
                "room-cmp",
                "m-gem",
                handle="gem",
                display_name="Gemini",
                external_for_confinement=True,
            )
            ext_path = Path(ext_info["path"]).resolve()
            self.assertFalse(worktree_dag._inside(ext_path, repo))
            self.assertEqual(providers.gemini_owner(ext_path), str(ext_path).replace("\\", "/"))

    def test_config_error_does_not_trip_health_circuit_breaker(self) -> None:
        err_text = (
            "ProviderError: Antigravity (gemini/agy) cannot be confined to subfolder "
            r"D:\repo\.council-worktrees\r\m inside D:/repo. Use repo root D:/repo or switch this member to read-only."
        )
        cls = providers.classify_provider_error("gemini", err_text)
        self.assertEqual(cls["cause"], "config_error")
        self.assertFalse(cls["retryable"])

        eng = self._make_engine(lambda *a, **kw: {"ok": False, "text": "", "error": err_text, "usage": {}})
        room = eng.create_room({
            "title": "Config Error Room",
            "routing_mode": "board",
            "members": [
                {"name": "Gem", "handle": "gem", "driver_id": "gemini", "model": "gemini-4-neon", "is_lead": True, "read_only": True},
            ],
        })
        rid = room["id"]
        mid = eng.get_room_detail(rid)["members"][0]["id"]
        eng._execute_member_turn(rid, eng.get_room_detail(rid)["members"][0], channel="group")
        eng._execute_member_turn(rid, eng.get_room_detail(rid)["members"][0], channel="group")
        m_after = eng.get_room_detail(rid)["members"][0]
        self.assertEqual(m_after["health_state"], "ok")
        self.assertEqual(m_after["consecutive_failures"], 0)
        self.assertEqual(m_after["last_error_kind"], "config_error")
        health_msgs = [msg for msg in eng.get_room_detail(rid)["messages"] if msg.get("kind") == "health"]
        self.assertEqual(health_msgs, [])


class TestOpenCodeCliIntegration(_V61TestCase):
    def test_icon_candidate_and_version_sorted_resolution(self) -> None:
        self.assertIn("opencode", icon_service.CURATED_CANDIDATES)
        old_cli = self.tmp_path / "npm" / "node_modules" / "opencode-ai" / "bin" / "opencode.exe"
        new_cli = self.tmp_path / "desktop" / "opencode-cli.exe"
        old_cli.parent.mkdir(parents=True, exist_ok=True)
        new_cli.parent.mkdir(parents=True, exist_ok=True)
        old_cli.write_bytes(b"old")
        new_cli.write_bytes(b"new")

        def fake_ver(exe: Path) -> tuple[int, int, int]:
            return (2, 7, 0) if exe == new_cli else (1, 19, 6)

        with mock.patch.object(providers, "_opencode_desktop_paths", return_value=[new_cli]), mock.patch(
            "shutil.which", side_effect=lambda name: str(old_cli) if name == "opencode" else None
        ), mock.patch.object(providers, "_opencode_version_tuple", side_effect=fake_ver):
            cands = providers._resolve_opencode_candidates()
            self.assertEqual(cands[0], new_cli)
            self.assertEqual(providers.resolve_cli_prefix("opencode"), [str(new_cli)])

    def test_model_label_and_auth_list_parsers_avoid_effort_collision(self) -> None:
        raw_models = "\n".join([
            "deepseek/deepseek-v4-pro",
            "opencode-go/kimi-k3.1-pro",
            "opencode/deepseek-v4.1-flash-free",
            "google/gemini-4-neon",
            "invalid line without slash",
        ])
        ids, labels = providers._parse_opencode_models(raw_models)
        self.assertEqual(
            ids,
            [
                "deepseek/deepseek-v4-pro",
                "opencode-go/kimi-k3.1-pro",
                "opencode/deepseek-v4.1-flash-free",
                "google/gemini-4-neon",
            ],
        )
        effort_re = re.compile(r"\((Minimal|Low|Medium|High|XHigh|Max)\)", re.I)
        for mid, lbl in labels.items():
            self.assertIsNone(effort_re.search(lbl), f"Label {lbl!r} for {mid} collides with effort regex")
        self.assertIn("(Go)", labels["opencode-go/kimi-k3.1-pro"])
        self.assertIn("(Free)", labels["opencode/deepseek-v4.1-flash-free"])

        auth_out = "\x1b[32mDeepSeek\x1b[0m        DEEPSEEK_API_KEY   environment\nOpenCode        Personal           stored\n"
        has_auth, names = providers._parse_opencode_auth_list(auth_out)
        self.assertTrue(has_auth)
        self.assertIn("DeepSeek", names)
        self.assertIn("OpenCode", names)
        self.assertEqual(providers._parse_opencode_auth_list("No credentials configured\n"), (False, []))

    def test_parse_opencode_event_stream_and_usage(self) -> None:
        state: dict = {"session_id": None, "model": "opencode-go/deepseek-v4.1-flash", "text_chunks": [], "steps": [], "usage": {}, "error": None}
        deltas: list[tuple[str, str]] = []
        steps: list[dict] = []
        usages: list[dict] = []
        events = [
            {"type": "step_start", "sessionID": "ses_abc", "part": {"type": "step-start"}},
            {"type": "reasoning", "sessionID": "ses_abc", "part": {"type": "reasoning", "text": "thinking..."}},
            {
                "type": "tool_use",
                "sessionID": "ses_abc",
                "part": {
                    "id": "prt_1",
                    "tool": "read",
                    "type": "tool",
                    "state": {"status": "running", "input": {"path": "a.py"}},
                },
            },
            {
                "type": "tool_use",
                "sessionID": "ses_abc",
                "part": {
                    "id": "prt_1",
                    "tool": "read",
                    "type": "tool",
                    "state": {"status": "completed", "input": {"path": "a.py"}},
                },
            },
            {"type": "text", "sessionID": "ses_abc", "part": {"type": "text", "text": "Hello "}},
            {"type": "text", "sessionID": "ses_abc", "part": {"type": "text", "text": "World"}},
            {
                "type": "step_finish",
                "sessionID": "ses_abc",
                "part": {
                    "type": "step-finish",
                    "cost": 0.002,
                    "tokens": {"input": 1000, "output": 50, "cache": {"read": 200, "write": 100}},
                },
            },
        ]
        for ev in events:
            providers.parse_opencode_event(
                ev,
                state,
                on_delta=lambda k, c: deltas.append((k, c)),
                on_step=steps.append,
                on_usage=usages.append,
            )
        self.assertEqual(state["session_id"], "ses_abc")
        self.assertEqual("".join(state["text_chunks"]), "Hello World")
        self.assertEqual(len(state["steps"]), 1)
        self.assertEqual(state["steps"][0]["state"], "ok")
        self.assertEqual(state["usage"]["input_tokens"], 1000)
        self.assertEqual(state["usage"]["output_tokens"], 50)
        self.assertEqual(state["usage"]["context_used"], 1300)
        self.assertAlmostEqual(state["usage"]["cost_usd"], 0.002, places=6)
        self.assertTrue(any(k == "thinking" for k, _ in deltas))

    def test_run_opencode_cli_builds_v2_and_v1_args(self) -> None:
        captured: list[tuple[list[str], str | None]] = []
        att = self.tmp_path / "note.txt"
        att.write_text("hi", encoding="utf-8")

        def fake_spawn(cmd, *, stdin_text, on_line, **_kw):
            captured.append((list(cmd), stdin_text))
            on_line(json.dumps({"type": "text", "sessionID": "ses_1", "part": {"type": "text", "text": "OK"}}))
            return 0, "", 0.1

        with mock.patch.object(providers, "resolve_cli_prefix", return_value=["opencode-cli.exe"]), mock.patch.object(
            providers, "_opencode_version_tuple", return_value=(2, 7, 0)
        ), mock.patch.object(providers, "_spawn_streaming_cli", side_effect=fake_spawn):
            res_ro = providers._run_opencode_cli(
                prompt="hello",
                system_prompt="sys",
                model="opencode-go/deepseek-v4.1-flash",
                effort="high",
                session_id="ses_prev",
                workspace=self.tmp_path,
                read_only=True,
                timeout=30,
                cancel_token=None,
                on_delta=None,
                on_step=None,
                on_usage=None,
                attachments=[{"path": str(att), "mime_type": "text/plain"}],
            )
        self.assertTrue(res_ro["ok"])
        cmd_v2, stdin_v2 = captured[-1]
        self.assertIn("--archived", cmd_v2)
        self.assertEqual(cmd_v2[cmd_v2.index("--agent") + 1], "plan")
        self.assertNotIn("--auto", cmd_v2)
        self.assertIn("opencode-go/deepseek-v4.1-flash#high", cmd_v2)
        self.assertEqual(cmd_v2[cmd_v2.index("-s") + 1], "ses_prev")
        self.assertEqual(cmd_v2[cmd_v2.index("-f") + 1], str(att.resolve()))
        self.assertIn("hello", stdin_v2 or "")

        with mock.patch.object(providers, "resolve_cli_prefix", return_value=["opencode.exe"]), mock.patch.object(
            providers, "_opencode_version_tuple", return_value=(1, 19, 6)
        ), mock.patch.object(providers, "_spawn_streaming_cli", side_effect=fake_spawn):
            res_rw = providers._run_opencode_cli(
                prompt="edit",
                system_prompt="",
                model="opencode-go/glm-5.4",
                effort="max",
                session_id=None,
                workspace=self.tmp_path,
                read_only=False,
                timeout=30,
                cancel_token=None,
                on_delta=None,
                on_step=None,
                on_usage=None,
            )
        self.assertTrue(res_rw["ok"])
        cmd_v1, _ = captured[-1]
        self.assertNotIn("--archived", cmd_v1)
        self.assertEqual(cmd_v1[cmd_v1.index("--agent") + 1], "build")
        self.assertIn("--auto", cmd_v1)
        self.assertEqual(cmd_v1[cmd_v1.index("--variant") + 1], "max")


class TestAutoCompaction(_V61TestCase):
    def test_board_protocol_mentions_milestone_and_auto_compact(self) -> None:
        sec = board_protocol._build_protocol_section(is_lead=False)
        self.assertIn(".council/memory.md", sec)
        self.assertIn("milestone", sec)

    def test_reactive_context_full_compacts_archives_and_recovers(self) -> None:
        calls: list[dict] = []

        def runner(prov, *, prompt, session_id=None, **_kw):
            calls.append({"session_id": session_id, "prompt": prompt})
            if len(calls) == 1:
                return {"ok": False, "text": "", "error": "context_length_exceeded: maximum context length", "usage": {}}
            return {"ok": True, "text": "续跑成功", "session_id": "sess-fresh-2", "usage": {"context_used": 1200, "context_window": 100000}}

        eng = self._make_engine(runner)
        room = eng.create_room({
            "title": "Reactive Compact Room",
            "task": "Keep architectural continuity",
            "routing_mode": "board",
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": True},
            ],
        })
        rid = room["id"]
        ws = Path(room["workspace"])
        with eng._get_room_lock(rid):
            data = eng._load_v2(rid)
            data["members"][0]["session_id"] = "sess-old-1"
            data["members"][0]["session_cwd"] = str(ws.resolve())
            eng._append_message(data, role="human", text="请坚持零依赖原则", channel="group")
            eng._save_v2(rid, data)

        mem = eng.get_room_detail(rid)["members"][0]
        res = eng._execute_member_turn(rid, mem, channel="group", prompt_mode="board")
        self.assertTrue(res["ok"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["session_id"], "sess-old-1")
        self.assertIsNone(calls[1]["session_id"])

        detail = eng.get_room_detail(rid)
        alice_after = detail["members"][0]
        self.assertEqual(alice_after["health_state"], "ok")
        self.assertEqual(alice_after["compaction_count"], 1)
        self.assertEqual(alice_after["session_id"], "sess-fresh-2")
        compact_msgs = [m for m in detail["messages"] if m.get("kind") == "compact"]
        self.assertEqual(len(compact_msgs), 1)
        health_msgs = [m for m in detail["messages"] if m.get("kind") == "health"]
        self.assertEqual(health_msgs, [])
        mem_text = (ws / ".council" / "memory.md").read_text(encoding="utf-8")
        self.assertIn("## Auto-Compact Snapshot", mem_text)
        self.assertIn("Keep architectural continuity", mem_text)

    def test_proactive_compact_at_80_percent_and_bounded_memory_snapshots(self) -> None:
        calls: list[dict] = []

        def runner(prov, *, prompt, session_id=None, **_kw):
            calls.append({"session_id": session_id, "prompt": prompt})
            return {"ok": True, "text": "已按新会话继续", "session_id": "sess-new", "usage": {"context_used": 500, "context_window": 100000}}

        eng = self._make_engine(runner)
        room = eng.create_room({
            "title": "Proactive Compact Room",
            "task": "Verify proactive compaction",
            "routing_mode": "board",
            "members": [
                {"name": "Alice", "handle": "alice", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": True},
            ],
        })
        rid = room["id"]
        ws = Path(room["workspace"])
        mem_file = ws / ".council" / "memory.md"
        mem_file.write_text("# Project Memory\n\n## User Permanent Rule\nNEVER_DROP_THIS\n", encoding="utf-8")

        with eng._get_room_lock(rid):
            data = eng._load_v2(rid)
            data["members"][0]["session_id"] = "sess-heavy"
            data["members"][0]["session_cwd"] = str(ws.resolve())
            data["members"][0]["usage"] = {"context_used": 85000, "context_window": 100000}
            eng._save_v2(rid, data)

        res = eng._execute_member_turn(rid, eng.get_room_detail(rid)["members"][0], channel="group", prompt_mode="board")
        self.assertTrue(res["ok"])
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0]["session_id"])
        self.assertIn("Catch-up Summary", calls[0]["prompt"])
        detail = eng.get_room_detail(rid)
        self.assertEqual(detail["members"][0]["compaction_count"], 1)
        self.assertEqual(len([m for m in detail["messages"] if m.get("kind") == "compact"]), 1)

        # Appending 8 more snapshots keeps total auto-compact snapshots <= 6 while preserving user section.
        for i in range(8):
            eng._append_compact_snapshot_to_memory(ws, rid, "alice", f"snapshot-item-{i}", lock_held=False)
        mem_text = mem_file.read_text(encoding="utf-8")
        self.assertIn("NEVER_DROP_THIS", mem_text)
        snaps = re.findall(r"^## Auto-Compact Snapshot \(", mem_text, flags=re.M)
        self.assertEqual(len(snaps), chat_engine.MAX_AUTO_COMPACT_SNAPSHOTS)
        self.assertNotIn("snapshot-item-0", mem_text)
        self.assertIn("snapshot-item-7", mem_text)


if __name__ == "__main__":
    unittest.main()
