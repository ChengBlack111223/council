"""Unit and HTTP API tests for Council v6.0 backend features."""
from __future__ import annotations

import base64
import http.client
import io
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

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "council" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from council_server import api, chat_engine, checkpoints, providers, settings_store, sse, worktree_dag


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return (proc.stdout or "").strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@local")
    (repo / "app.py").write_text("base = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")


# Minimal 1x1 PNG bytes.
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _wait_until(pred, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return pred()


class _V6BaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="council-v6-")
        self.tmp_path = Path(self._tmp.name)
        self.home = self.tmp_path / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self._env_patch = mock.patch.dict(os.environ, {"COUNCIL_HOME": str(self.home)})
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)
        self.addCleanup(self._tmp.cleanup)
        self._ctxs: list[api.ServerContext] = []

    def tearDown(self) -> None:
        for ctx in self._ctxs:
            ctx.engine.shutdown()

    def _make_ctx(self, runner=None, *, start_coordinator: bool = False) -> api.ServerContext:
        st = settings_store.SettingsStore(self.home / "settings.json")
        reg = providers.ProviderRegistry(store_path=self.home / "providers.json")
        hub = sse.EventHub()
        eng = chat_engine.ChatEngine(
            rooms_root=self.home / "rooms",
            provider_registry=reg,
            event_hub=hub,
            settings_store=st,
            turn_runner=runner or (lambda *a, **kw: {"ok": True, "text": "ok", "usage": {}}),
            start_coordinator=start_coordinator,
        )
        ctx = api.ServerContext(
            rooms_root=self.home / "rooms",
            providers=reg,
            hub=hub,
            engine=eng,
            token="tok-v6",
            settings=st,
            dist_dir=self.tmp_path / "no-dist",
        )
        self._ctxs.append(ctx)
        return ctx

    def _req(self, ctx: api.ServerContext, method: str, path: str, body: dict | None = None, query: dict | None = None):
        return api.dispatch_request(
            method,
            path,
            query or {},
            {"Host": "127.0.0.1:8787", "X-Council-Token": ctx.token},
            json.dumps(body).encode("utf-8") if body is not None else b"",
            ctx,
        )


class TestSettingsV6(_V6BaseTest):
    def test_ui_safety_slash_defaults_and_partial_patch(self) -> None:
        store = settings_store.SettingsStore(self.home / "settings.json")
        snap = store.get_settings()
        self.assertEqual(snap["ui_preferences"]["font_family"], "system")
        self.assertEqual(snap["ui_preferences"]["msg_font_size"], 14.5)
        self.assertEqual(snap["ui_preferences"]["code_font_size"], 12.5)
        self.assertEqual(snap["ui_preferences"]["density"], "comfortable")
        self.assertEqual(snap["ui_preferences"]["chat_max_width"], "standard")
        self.assertEqual(snap["ui_preferences"]["zoom_percent"], 100)
        self.assertEqual(snap["ui_preferences"]["send_key"], "enter")
        self.assertFalse(snap["ui_preferences"]["default_expand_thinking"])
        self.assertTrue(snap["ui_preferences"]["auto_scroll"])
        self.assertTrue(snap["ui_preferences"]["show_telemetry"])
        self.assertEqual(
            snap["safety_preferences"],
            {
                "auto_checkpoint_before_write": True,
                "auto_checkpoint_before_unattended": True,
                "dangerous_command_guard": True,
            },
        )
        self.assertEqual(snap["slash_templates"], [])

        # Partial update merges nested dicts and clamps numeric values.
        updated = store.update_settings({
            "ui_preferences": {
                "font_family": "serif",
                "msg_font_size": 99,
                "code_font_size": 4,
                "zoom_percent": 200,
                "density": "bogus",
                "send_key": "ctrl_enter",
            },
            "safety_preferences": {"dangerous_command_guard": False},
            "slash_templates": [
                {"id": "t1", "command": "/Review_PR", "label": "Review", "description": "PR review", "prompt": "Review this PR"},
            ],
        })
        self.assertEqual(updated["ui_preferences"]["font_family"], "serif")
        self.assertEqual(updated["ui_preferences"]["msg_font_size"], 18.0)
        self.assertEqual(updated["ui_preferences"]["code_font_size"], 11.0)
        self.assertEqual(updated["ui_preferences"]["zoom_percent"], 125)
        self.assertEqual(updated["ui_preferences"]["density"], "comfortable")
        self.assertEqual(updated["ui_preferences"]["send_key"], "ctrl_enter")
        self.assertTrue(updated["ui_preferences"]["auto_scroll"])
        self.assertEqual(
            store.get_safety_preferences(),
            {
                "auto_checkpoint_before_write": True,
                "auto_checkpoint_before_unattended": True,
                "dangerous_command_guard": False,
            },
        )
        self.assertEqual(len(updated["slash_templates"]), 1)
        self.assertEqual(updated["slash_templates"][0]["command"], "review_pr")

        # Invalid slug and duplicates rejected cleanly.
        with self.assertRaises(ValueError):
            store.update_settings({"slash_templates": [{"command": "bad slug!"}]})
        with self.assertRaises(ValueError):
            store.update_settings({
                "slash_templates": [
                    {"command": "dup"},
                    {"command": "/dup"},
                ]
            })
        with self.assertRaises(ValueError):
            store.update_settings({"slash_templates": [{"command": "a" * 25}]})


class TestProvidersV6(_V6BaseTest):
    def test_dangerous_command_guard_in_codebuddy_settings(self) -> None:
        ws = self.tmp_path / "cb-ws"
        ws.mkdir()
        p_off = self.tmp_path / "off.json"
        p_on = self.tmp_path / "on.json"
        providers.write_codebuddy_settings(p_off, read_only=False, workspace=ws, dangerous_command_guard=False)
        providers.write_codebuddy_settings(p_on, read_only=False, workspace=ws, dangerous_command_guard=True)
        d_off = json.loads(p_off.read_text(encoding="utf-8"))["permissions"]["deny"]
        d_on = json.loads(p_on.read_text(encoding="utf-8"))["permissions"]["deny"]
        self.assertNotIn("Bash(rm -rf /*)", d_off)
        for rule in (
            "Bash(rm -rf /*)",
            "Bash(git reset --hard*)",
            "Bash(git push --force*)",
            "PowerShell(*Remove-Item*-Recurse*-Force*)",
        ):
            self.assertIn(rule, d_on)

    def test_multimodal_payloads_and_cli_attachment_permissions(self) -> None:
        att_dir = self.tmp_path / "atts"
        att_dir.mkdir()
        img_path = att_dir / "shot.png"
        img_path.write_bytes(TINY_PNG)
        big_path = att_dir / "big.png"
        big_path.write_bytes(b"x" * (8 * 1024 * 1024 + 10))
        atts = [
            {"path": str(img_path), "mime_type": "image/png"},
            {"path": str(big_path), "mime_type": "image/png"},
            {"path": str(att_dir / "missing.png"), "mime_type": "image/png"},
        ]

        # OpenAI API payload
        captured: dict[str, dict] = {}

        class _FakeResp:
            def __init__(self, payload: dict) -> None:
                self._buf = json.dumps(payload).encode("utf-8")
                self.headers = {"Content-Type": "application/json"}

            def read(self) -> bytes:
                return self._buf

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=30):
            body = json.loads(req.data.decode("utf-8"))
            if "/chat/completions" in req.full_url:
                captured["openai"] = body
                return _FakeResp({"model": "gpt-test", "choices": [{"message": {"content": "saw image"}}]})
            captured["anthropic"] = body
            return _FakeResp({"model": "claude-test", "content": [{"type": "text", "text": "saw image"}]})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res_o = providers._run_openai_api(
                {"id": "oai", "kind": "openai_api", "default_model": "gpt-test", "config": {"base_url": "http://127.0.0.1:9/v1"}},
                prompt="Describe", system_prompt="", model="gpt-test", workspace=None,
                timeout=10, max_tokens=32, cancel_token=None, on_delta=None, on_step=None, on_usage=None,
                attachments=atts,
            )
            res_a = providers._run_anthropic_api(
                {"id": "ant", "kind": "anthropic_api", "default_model": "claude-test", "config": {"base_url": "http://127.0.0.1:9/v1"}},
                prompt="Describe", system_prompt="", model="claude-test", workspace=None,
                timeout=10, max_tokens=32, cancel_token=None, on_delta=None, on_step=None, on_usage=None,
                attachments=atts,
            )
        self.assertTrue(res_o["ok"])
        self.assertTrue(res_a["ok"])
        oai_content = captured["openai"]["messages"][0]["content"]
        self.assertEqual(len(oai_content), 2)
        self.assertEqual(oai_content[0], {"type": "text", "text": "Describe"})
        self.assertTrue(oai_content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        ant_content = captured["anthropic"]["messages"][0]["content"]
        self.assertEqual(len(ant_content), 2)
        self.assertEqual(ant_content[0]["type"], "image")
        self.assertEqual(ant_content[0]["source"]["media_type"], "image/png")
        self.assertEqual(ant_content[1], {"type": "text", "text": "Describe"})

        # Gemini / Claude / Codex CLI flags & allowlists
        gemini_settings: dict = {}
        claude_settings: dict = {}
        codex_cmds: list[list[str]] = []

        def fake_spawn(cmd, *, cwd, stdin_text, timeout, cancel_token, on_line, env_extra=None):
            if "--settings" in cmd:
                sp = Path(cmd[cmd.index("--settings") + 1])
                data = json.loads(sp.read_text(encoding="utf-8"))
                if cmd[0] == "agy":
                    gemini_settings.update(data)
                    on_line(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}))
                else:
                    claude_settings.update(data)
                    on_line(json.dumps({"type": "result", "result": "ok"}))
            else:
                codex_cmds.append(list(cmd))
                on_line(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}))
            return 0, "", 0.1

        with (
            mock.patch.object(providers, "resolve_cli_prefix", side_effect=lambda pid, *_: [pid if pid != "gemini" else "agy"]),
            mock.patch.object(providers, "_spawn_streaming_cli", side_effect=fake_spawn),
        ):
            providers._run_gemini_cli(
                prompt="hi", system_prompt="", model=None, effort=None, session_id=None,
                workspace=None, read_only=True, timeout=10, cancel_token=None,
                on_delta=None, on_step=None, on_usage=None, attachments=atts,
            )
            providers._run_claude_cli(
                prompt="hi", system_prompt="", model=None, effort=None, session_id=None,
                workspace=None, read_only=True, timeout=10, cancel_token=None,
                on_delta=None, on_step=None, on_usage=None, attachments=atts,
            )
            providers._run_codex_cli(
                prompt="hi", system_prompt="", model=None, effort=None, session_id=None,
                workspace=None, read_only=True, timeout=10, cancel_token=None,
                on_delta=None, on_step=None, on_usage=None, attachments=atts,
            )
            providers._run_codex_cli(
                prompt="hi", system_prompt="", model=None, effort=None, session_id="sess-1",
                workspace=None, read_only=True, timeout=10, cancel_token=None,
                on_delta=None, on_step=None, on_usage=None, attachments=atts,
            )

        att_dir_fwd = str(att_dir.resolve()).replace("\\", "/")
        self.assertIn(f"read_file({att_dir_fwd})", gemini_settings["permissions"]["allow"])
        self.assertIn(f"Read({providers._claude_rule_path(att_dir)}/**)", claude_settings["permissions"]["allow"])
        self.assertIn("-i", codex_cmds[0])
        self.assertIn(str(img_path.resolve()), codex_cmds[0])
        self.assertNotIn("-i", codex_cmds[1])


class TestNonGitMergeAndCompare(_V6BaseTest):
    def test_merge_non_git_compare_dir_unit(self) -> None:
        ws = self.tmp_path / "ws"
        cmp_dir = self.tmp_path / "cmp"
        ws.mkdir()
        cmp_dir.mkdir()
        (ws / "keep.txt").write_text("same", encoding="utf-8")
        (ws / "mod.txt").write_text("old", encoding="utf-8")
        (ws / "del.txt").write_text("gone", encoding="utf-8")
        (ws / "target").mkdir()
        (ws / "target" / "skip.jar").write_text("keep-me", encoding="utf-8")
        (ws / ".council").mkdir()
        (ws / ".council" / "memory.md").write_text("# Memory\n", encoding="utf-8")

        (cmp_dir / "keep.txt").write_text("same", encoding="utf-8")
        (cmp_dir / "mod.txt").write_text("new", encoding="utf-8")
        (cmp_dir / "add.txt").write_text("added", encoding="utf-8")
        (cmp_dir / ".council").mkdir()
        (cmp_dir / ".council" / "memory.md").write_text("SHOULD NOT OVERWRITE", encoding="utf-8")

        baseline = {
            "keep.txt": {"sha256": "x"},
            "mod.txt": {"sha256": "x"},
            "del.txt": {"sha256": "x"},
            "target/skip.jar": {"sha256": "x"},
            ".council/memory.md": {"sha256": "x"},
            "../evil.txt": {"sha256": "x"},
        }
        res = worktree_dag.merge_non_git_compare_dir(ws, cmp_dir, baseline)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "merged")
        self.assertEqual(sorted(res["copied"]), ["add.txt", "mod.txt"])
        self.assertEqual(res["removed"], ["del.txt"])
        self.assertEqual((ws / "mod.txt").read_text(encoding="utf-8"), "new")
        self.assertEqual((ws / "add.txt").read_text(encoding="utf-8"), "added")
        self.assertFalse((ws / "del.txt").exists())
        self.assertTrue((ws / "target" / "skip.jar").exists())
        self.assertEqual((ws / ".council" / "memory.md").read_text(encoding="utf-8"), "# Memory\n")

    def test_compare_reply_to_seq_and_non_git_merge_via_engine(self) -> None:
        ws = self.tmp_path / "plain-ws"
        ws.mkdir()
        (ws / "app.py").write_text("v = 1\n", encoding="utf-8")
        (ws / "old.py").write_text("bye\n", encoding="utf-8")

        def runner(prov, *, prompt, system_prompt, cli_cwd=None, workspace=None, **_kw):
            target = Path(cli_cwd or workspace)
            if "Alpha" in system_prompt:
                (target / "app.py").write_text("v = 2\n", encoding="utf-8")
                (target / "alpha.py").write_text("a = 1\n", encoding="utf-8")
                (target / "old.py").unlink(missing_ok=True)
            return {"ok": True, "text": "done", "usage": {}}

        ctx = self._make_ctx(runner)
        room = ctx.engine.create_room({
            "title": "Compare Merge Test",
            "routing_mode": "compare",
            "workspace": str(ws),
            "members": [
                {"name": "Alpha", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "read_only": False},
                {"name": "Beta", "driver_id": "codebuddy", "model": "glm-5.4", "read_only": False},
            ],
        })
        rid = room["id"]
        posted = ctx.engine.post_message(rid, {"text": "请实现方案"})
        h_seq = posted["message"]["seq"]

        self.assertTrue(_wait_until(
            lambda: sum(1 for m in ctx.engine.get_room_detail(rid)["messages"] if m["role"] == "assistant") >= 2
        ))
        detail = ctx.engine.get_room_detail(rid)
        assist_msgs = [m for m in detail["messages"] if m["role"] == "assistant"]
        for am in assist_msgs:
            self.assertEqual(am.get("reply_to_seq"), h_seq)

        alpha = next(m for m in detail["members"] if m["name"] == "Alpha")
        events: list[tuple[str, dict]] = []
        orig_emit = ctx.engine._emit
        ctx.engine._emit = lambda et, r, d=None: (events.append((et, d or {})), orig_emit(et, r, d))
        merge_res = ctx.engine.merge_member_worktree(rid, alpha["id"])
        self.assertTrue(merge_res["ok"])
        self.assertEqual(sorted(merge_res["files_copied"]), ["alpha.py", "app.py"])
        self.assertEqual(merge_res["files_removed"], ["old.py"])
        self.assertEqual((ws / "app.py").read_text(encoding="utf-8"), "v = 2\n")
        self.assertTrue((ws / "alpha.py").exists())
        self.assertFalse((ws / "old.py").exists())
        self.assertTrue(any(et == "diff_updated" for et, _ in events))
        self.assertTrue(any(m.get("kind") == "worktree_merge" for m in ctx.engine.get_room_detail(rid)["messages"]))


class TestAttachmentsRetryEditForkExportJudge(_V6BaseTest):
    def test_attachments_save_fetch_traversal_and_no_base64_in_room_json(self) -> None:
        ctx = self._make_ctx()
        room = ctx.engine.create_room({"title": "Att Room", "routing_mode": "board"})
        rid = room["id"]
        data_uri = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode("ascii")
        att = ctx.engine.save_attachment(rid, {"label": "../../evil/shot.png", "data_base64": data_uri})
        self.assertEqual(att["kind"], "image")
        self.assertEqual(att["mime_type"], "image/png")
        self.assertEqual(att["label"], "shot.png")
        self.assertTrue(att["url"].startswith(f"/api/v2/rooms/{rid}/attachments/"))
        raw, mime = ctx.engine.get_attachment_file(rid, att["id"])
        self.assertEqual(raw, TINY_PNG)
        self.assertEqual(mime, "image/png")

        with self.assertRaises(chat_engine.EngineError) as cm:
            ctx.engine.get_attachment_file(rid, "../secret")
        self.assertEqual(cm.exception.status, 400)

        # Posting message with stray data_base64 must NEVER persist raw base64 inside room_v2.json.
        ctx.engine.post_message(rid, {
            "text": "look at this",
            "attachments": [{**att, "data_base64": data_uri}],
            "trigger": False,
        })
        room_json_text = (self.home / "rooms" / rid / "room_v2.json").read_text(encoding="utf-8")
        self.assertNotIn("data_base64", room_json_text)
        self.assertNotIn(base64.b64encode(TINY_PNG).decode("ascii"), room_json_text)

    def test_retry_and_edit_resend_monotonic_seq_and_session_reset(self) -> None:
        calls: list[dict] = []

        def runner(prov, *, prompt, session_id=None, **_kw):
            calls.append({"prompt": prompt, "session_id": session_id})
            return {"ok": True, "text": f"reply-{len(calls)}", "session_id": f"sess-{len(calls)}", "usage": {}}

        ctx = self._make_ctx(runner)
        room = ctx.engine.create_room({
            "title": "Retry Edit Room",
            "routing_mode": "compare",
            "use_worktree": False,
            "members": [{"name": "Lead", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True}],
        })
        rid = room["id"]
        p1 = ctx.engine.post_message(rid, {"text": "first prompt"})
        h_seq = p1["message"]["seq"]
        self.assertTrue(_wait_until(
            lambda: any(m["role"] == "assistant" for m in ctx.engine.get_room_detail(rid)["messages"])
        ))
        detail = ctx.engine.get_room_detail(rid)
        a_msg = next(m for m in detail["messages"] if m["role"] == "assistant")
        self.assertEqual(detail["members"][0]["session_id"], "sess-1")

        # 1. Retry assistant message (cold, preserves reply_to_seq).
        ctx.engine.retry_message(rid, a_msg["seq"])
        self.assertTrue(_wait_until(lambda: len(calls) >= 2 and ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"))
        self.assertIsNone(calls[1]["session_id"])
        detail2 = ctx.engine.get_room_detail(rid)
        a_msgs2 = [m for m in detail2["messages"] if m["role"] == "assistant"]
        self.assertEqual(len(a_msgs2), 1)
        self.assertEqual(a_msgs2[0]["text"], "reply-2")
        self.assertEqual(a_msgs2[0]["reply_to_seq"], h_seq)
        prev_max_seq = max(m["seq"] for m in detail2["messages"])

        # 2. Retry human message (prunes replies, resets session, re-routes).
        ctx.engine.retry_message(rid, h_seq)
        self.assertTrue(_wait_until(lambda: len(calls) >= 3 and ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"))
        self.assertIsNone(calls[2]["session_id"])

        # 3. Edit and resend human message (monotonic new_seq > prev_max_seq).
        edit_res = ctx.engine.edit_and_resend_message(rid, h_seq, {"text": "edited prompt @Lead"})
        new_seq = edit_res["message"]["seq"]
        self.assertGreater(new_seq, prev_max_seq)
        self.assertIn(detail["members"][0]["id"], edit_res["message"]["mentions"])
        self.assertTrue(_wait_until(lambda: len(calls) >= 4 and ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"))
        self.assertIsNone(calls[3]["session_id"])

    def test_fork_room_history_and_clone_roster(self) -> None:
        ctx = self._make_ctx()
        room = ctx.engine.create_room({
            "title": "Source Room",
            "routing_mode": "board",
            "members": [
                {"name": "Alpha", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True},
                {"name": "Beta", "driver_id": "codebuddy", "model": "glm-5.4"},
            ],
        })
        rid = room["id"]
        m1 = ctx.engine.post_message(rid, {"text": "msg1", "trigger": False})["message"]
        ctx.engine.post_message(rid, {"text": "msg2", "trigger": False})
        detail = ctx.engine.get_room_detail(rid)
        beta = next(m for m in detail["members"] if m["name"] == "Beta")
        ctx.engine.kick_member(rid, beta["id"])

        # Inject dirty session/health state on source Alpha.
        with ctx.engine._get_room_lock(rid):
            rdata = ctx.engine._load_v2(rid)
            rdata["members"][0]["session_id"] = "dirty-sess"
            rdata["members"][0]["health_state"] = "failing"
            rdata["members"][0]["consecutive_failures"] = 3
            rdata["members"][0]["worktree_branch"] = "council/src/alpha"
            rdata["members"][0]["usage"] = {"input_tokens": 100, "output_tokens": 50, "credits": 1.2}
            ctx.engine._save_v2(rid, rdata)

        forked = ctx.engine.fork_room(rid, {"title": "Forked", "copy_messages": True, "up_to_seq": m1["seq"]})["room"]
        fd = ctx.engine.get_room_detail(forked["id"])
        self.assertEqual(len(fd["messages"]), 1)
        self.assertEqual(fd["messages"][0]["seq"], m1["seq"])
        self.assertEqual(fd["messages"][0]["wake_member_ids"], [])
        self.assertEqual(len(fd["members"]), 2)  # Preserves removed member for history.
        alpha_f = next(m for m in fd["members"] if m["name"] == "Alpha")
        self.assertIsNone(alpha_f["session_id"])
        self.assertIsNone(alpha_f["worktree_branch"])
        self.assertEqual(alpha_f["health_state"], "ok")
        self.assertEqual(alpha_f["usage"]["input_tokens"], 0)

        cloned = ctx.engine.fork_room(rid, {"title": "Cloned", "copy_messages": False})["room"]
        cd = ctx.engine.get_room_detail(cloned["id"])
        self.assertEqual(cd["messages"], [])
        self.assertEqual(len(cd["members"]), 1)  # Only active members cloned.

    def test_export_markdown_and_judge_room(self) -> None:
        ws = self.tmp_path / "exp-ws"
        _init_repo(ws)
        seen_judge: dict = {}

        def runner(prov, *, prompt, system_prompt, read_only=True, **_kw):
            if "核心共识" in prompt:
                seen_judge["prompt"] = prompt
                seen_judge["read_only"] = read_only
                seen_judge["sys"] = system_prompt
                return {
                    "ok": True,
                    "text": "## 一、核心共识\n达成一致\n## 二、关键分歧\n无\n## 三、各方案点评与推荐\n推荐A\n## 四、下一步行动建议\n落地",
                    "usage": {"input_tokens": 10, "output_tokens": 20},
                }
            return {"ok": True, "text": "方案 A", "thinking": "deep thought", "usage": {"input_tokens": 5, "output_tokens": 5}}

        ctx = self._make_ctx(runner)
        room = ctx.engine.create_room({
            "title": "Export Judge Room",
            "routing_mode": "compare",
            "workspace": str(ws),
            "members": [
                {"name": "JudgeLead", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True, "read_only": False},
            ],
        })
        rid = room["id"]
        h = ctx.engine.post_message(rid, {"text": "比较方案 A 与 B"})["message"]
        self.assertTrue(_wait_until(
            lambda: any(m["role"] == "assistant" for m in ctx.engine.get_room_detail(rid)["messages"])
        ))

        ctx.engine.judge_room(rid, {"prompt_seq": h["seq"], "save_to_memory": True, "focus": "可维护性"})
        self.assertTrue(_wait_until(
            lambda: any(m.get("kind") == "judge" for m in ctx.engine.get_room_detail(rid)["messages"])
            and ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"
        ))
        self.assertTrue(seen_judge["read_only"])
        self.assertIn("可维护性", seen_judge["prompt"])
        self.assertIn("核心共识", seen_judge["prompt"])
        mem_file = ws / ".council" / "memory.md"
        self.assertTrue(mem_file.is_file())
        self.assertIn("Judge Consensus", mem_file.read_text(encoding="utf-8"))

        exp = ctx.engine.export_room_markdown(
            rid,
            include_steps=True,
            include_thinking=True,
            only_highlights=False,
            save_to_workspace=True,
            filename="../report/final-notes",
        )
        self.assertTrue(exp["ok"])
        self.assertIn("deep thought", exp["markdown"])
        self.assertIn("核心共识", exp["markdown"])
        self.assertTrue(exp["saved_path"])
        saved = Path(exp["saved_path"]).resolve()
        self.assertEqual(saved.parent, (ws / "docs").resolve())
        self.assertTrue(saved.is_file())

        hi = ctx.engine.export_room_markdown(rid, only_highlights=True)
        self.assertIn("核心共识", hi["markdown"])
        self.assertNotIn("方案 A\n", hi["markdown"])

    def test_auto_checkpoint_git_vs_non_git_and_guardrails(self) -> None:
        git_ws = self.tmp_path / "git-ws"
        _init_repo(git_ws)
        seen_calls: list[dict] = []

        def runner(prov, *, system_prompt, dangerous_command_guard=False, **_kw):
            seen_calls.append({"sys": system_prompt, "guard": dangerous_command_guard})
            return {"ok": True, "text": "done", "usage": {}}

        ctx = self._make_ctx(runner, start_coordinator=True)
        room = ctx.engine.create_room({
            "title": "AutoCP Git",
            "routing_mode": "board",
            "use_worktree": False,
            "workspace": str(git_ws),
            "members": [{"name": "Coder", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "read_only": False, "is_lead": True}],
        })
        rid = room["id"]
        ctx.engine.post_message(rid, {"text": "edit file"})
        self.assertTrue(_wait_until(lambda: len(seen_calls) >= 1 and ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"))
        cps = ctx.engine.list_checkpoints(rid)
        self.assertEqual(sum(1 for c in cps if c.get("kind") == "auto_pre_turn"), 1)
        self.assertTrue(seen_calls[0]["guard"])
        self.assertIn("Permission boundary:", seen_calls[0]["sys"])
        self.assertIn("rm -rf", seen_calls[0]["sys"])

        # Throttled: second turn within 45s should NOT create another auto_pre_turn checkpoint.
        ctx.engine.post_message(rid, {"text": "edit again"})
        self.assertTrue(_wait_until(lambda: len(seen_calls) >= 2 and ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"))
        cps2 = ctx.engine.list_checkpoints(rid)
        self.assertEqual(sum(1 for c in cps2 if c.get("kind") == "auto_pre_turn"), 1)

        # Unattended start creates auto_pre_unattended checkpoint.
        ctx.engine.control_unattended(rid, {"action": "start", "time_limit_minutes": 10})
        cps3 = ctx.engine.list_checkpoints(rid)
        self.assertTrue(any(c.get("kind") == "auto_pre_unattended" for c in cps3))
        ctx.engine.control_unattended(rid, {"action": "stop"})

        # Non-Git workspace skips auto-checkpoints cleanly without errors.
        plain_ws = self.tmp_path / "plain-cp-ws"
        plain_ws.mkdir()
        room2 = ctx.engine.create_room({
            "title": "AutoCP Plain",
            "routing_mode": "board",
            "use_worktree": False,
            "workspace": str(plain_ws),
            "members": [{"name": "Coder", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "read_only": False, "is_lead": True}],
        })
        ctx.engine.post_message(room2["id"], {"text": "no git ok"})
        self.assertTrue(_wait_until(lambda: len(seen_calls) >= 3))
        ctx.engine.control_unattended(room2["id"], {"action": "start", "time_limit_minutes": 5})
        ctx.engine.control_unattended(room2["id"], {"action": "stop"})


class TestApiV6Routes(_V6BaseTest):
    def test_mime_overrides_and_rest_routes(self) -> None:
        self.assertEqual(api.MIME_OVERRIDES[".woff"], "font/woff")
        self.assertEqual(api.MIME_OVERRIDES[".ttf"], "font/ttf")
        self.assertEqual(api.MIME_OVERRIDES[".gif"], "image/gif")

        ctx = self._make_ctx(lambda *a, **kw: {"ok": True, "text": "## 一、核心共识\nok", "usage": {}})
        st, _ct, created = self._req(ctx, "POST", "/api/v2/rooms", {
            "title": "API v6 Room",
            "routing_mode": "compare",
            "use_worktree": False,
            "members": [{"name": "Alpha", "driver_id": "codebuddy", "model": "deepseek-v4-pro", "is_lead": True}],
        })
        self.assertEqual(st, 201)
        rid = created["room"]["id"]

        # Attachment upload & download via dispatch_request.
        b64 = base64.b64encode(TINY_PNG).decode("ascii")
        st, _ct, att_resp = self._req(ctx, "POST", f"/api/v2/rooms/{rid}/attachments", {"label": "a.png", "data_base64": b64})
        self.assertEqual(st, 201)
        att_id = att_resp["attachment"]["id"]
        st, ct, raw = self._req(ctx, "GET", f"/api/v2/rooms/{rid}/attachments/{att_id}")
        self.assertEqual(st, 200)
        self.assertEqual(ct, "image/png")
        self.assertEqual(raw, TINY_PNG)

        # Post message, retry, edit, fork, export, judge.
        st, _ct, p_resp = self._req(ctx, "POST", f"/api/v2/rooms/{rid}/messages", {"text": "hello"})
        self.assertEqual(st, 202)
        seq = p_resp["message"]["seq"]
        self.assertTrue(_wait_until(lambda: ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"))

        st, _ct, _r = self._req(ctx, "POST", f"/api/v2/rooms/{rid}/messages/{seq}/retry", {})
        self.assertEqual(st, 202)
        self.assertTrue(_wait_until(lambda: ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"))

        st, _ct, e_resp = self._req(ctx, "POST", f"/api/v2/rooms/{rid}/messages/{seq}/edit", {"text": "updated"})
        self.assertEqual(st, 202)
        self.assertGreater(e_resp["message"]["seq"], seq)
        self.assertTrue(_wait_until(lambda: ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"))

        st, _ct, f_resp = self._req(ctx, "POST", f"/api/v2/rooms/{rid}/fork", {"copy_messages": True})
        self.assertEqual(st, 201)
        self.assertTrue(f_resp["room"]["id"])

        st, _ct, ex_get = self._req(ctx, "GET", f"/api/v2/rooms/{rid}/export", query={"include_steps": ["1"]})
        self.assertEqual(st, 200)
        self.assertIn("updated", ex_get["markdown"])
        st, _ct, ex_post = self._req(ctx, "POST", f"/api/v2/rooms/{rid}/export", {"only_highlights": True})
        self.assertEqual(st, 200)
        self.assertIn("updated", ex_post["markdown"])

        st, _ct, j_resp = self._req(ctx, "POST", f"/api/v2/rooms/{rid}/judge", {"include_diffs": False})
        self.assertEqual(st, 202)
        self.assertTrue(_wait_until(lambda: ctx.engine.get_room_detail(rid)["room"]["status"] == "idle"))

    def test_http_attachment_headers_and_body_size_limit(self) -> None:
        ctx = self._make_ctx()
        httpd = api.create_server("127.0.0.1", 0, ctx, serve_spa_root=False)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            def http_call(method: str, path: str, data: bytes | None = None):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=data,
                    method=method,
                    headers={"X-Council-Token": ctx.token, "Content-Type": "application/json"},
                )
                try:
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        return resp.status, dict(resp.headers), resp.read()
                except urllib.error.HTTPError as exc:
                    return exc.code, dict(exc.headers), exc.read()

            st, _hdrs, raw = http_call("POST", "/api/v2/rooms", json.dumps({"title": "HTTP Att"}).encode("utf-8"))
            self.assertEqual(st, 201)
            rid = json.loads(raw)["room"]["id"]

            # 4.5 MB attachment upload succeeds (> 4MB default JSON limit, < 12MB attachment limit).
            big_raw = b"a" * (3_400_000)
            payload = json.dumps({"label": "big.txt", "data_base64": base64.b64encode(big_raw).decode("ascii")}).encode("utf-8")
            self.assertGreater(len(payload), api.MAX_BODY_BYTES)
            st, _hdrs, raw = http_call("POST", f"/api/v2/rooms/{rid}/attachments", payload)
            self.assertEqual(st, 201)
            att_id = json.loads(raw)["attachment"]["id"]

            # Download returns strict security headers.
            st, hdrs, dl = http_call("GET", f"/api/v2/rooms/{rid}/attachments/{att_id}")
            self.assertEqual(st, 200)
            self.assertEqual(dl, big_raw)
            hdrs_low = {k.lower(): v for k, v in hdrs.items()}
            self.assertEqual(hdrs_low.get("cache-control"), "private, max-age=3600")
            self.assertEqual(hdrs_low.get("content-security-policy"), "sandbox")
            self.assertEqual(hdrs_low.get("x-content-type-options"), "nosniff")

            # Normal endpoint still rejects > 4MB body with 413 (send header only so Winsock doesn't RST mid-write).
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.putrequest("POST", f"/api/v2/rooms/{rid}/messages")
                conn.putheader("X-Council-Token", ctx.token)
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", str(api.MAX_BODY_BYTES + 100))
                conn.endheaders()
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 413)
            finally:
                conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
