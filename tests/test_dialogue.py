"""Contract and integration tests for dialogue.py, peer-mode ask.py, watch.py, and challenge.py. No model calls."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"skills/council/scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", sys.path.copy()):
        spec.loader.exec_module(module)
    return module


dialogue = load_script("dialogue")
watch = load_script("watch")
ask = load_script("ask")


FAKE_PEER_CLI = r'''
import json
import os
from pathlib import Path
import sys


def emit(obj):
    print(json.dumps(obj))


argv = sys.argv[1:]
if argv[:2] == ['mcp', 'list']:
    print('[]')
    sys.exit(0)
if argv in (['--version'], ['login', 'status'], ['auth', 'status'], ['models']):
    print('fake-cli 1.0')
    sys.exit(0)

is_codex = argv[:1] == ['exec']
is_gemini = '--disable-slash-commands' in argv or ('-p' in argv and argv.index('-p') + 1 < len(argv) and 'Read the brief at' in argv[argv.index('-p') + 1])
log_dir = Path(os.environ['FAKE_LOG_DIR'])
workspace = Path(os.environ['FAKE_WORKSPACE'])

if is_gemini:
    seat = 'gemini'
    prompt = argv[argv.index('-p') + 1]
    # Read brief path mentioned in pointer
    brief_text = prompt
    for token in prompt.replace(',', ' ').split():
        if token.endswith('.md') and Path(token).is_file():
            brief_text = Path(token).read_text(encoding='utf-8')
            break
elif is_codex:
    seat = 'codex'
    brief_text = sys.stdin.read()
else:
    seat = 'claude'
    brief_text = sys.stdin.read()

existing = sorted(log_dir.glob('*.json'))
idx = len(existing) + 1
(log_dir / f'{idx:02d}-{seat}.json').write_text(
    json.dumps({'seat': seat, 'argv': argv, 'cwd': os.getcwd(), 'brief': brief_text}),
    encoding='utf-8',
)

if seat == 'gemini':
    (workspace / 'from_gemini.txt').write_text('hello from gemini\n', encoding='utf-8')
    answer = 'Created from_gemini.txt.\n\nSTATUS: DONE'
elif seat == 'codex':
    (workspace / 'from_codex.txt').write_text('hello from codex\n', encoding='utf-8')
    answer = 'Saw gemini file and created from_codex.txt.\n\nSTATUS: DONE'
else:
    (workspace / 'from_claude.txt').write_text('hello from claude\n', encoding='utf-8')
    answer = 'Saw both files and created from_claude.txt.\n\nSTATUS: DONE'

session = f'00000000-0000-4000-8000-{ord(seat[0]):012d}'
if is_codex:
    Path(argv[argv.index('-o') + 1]).write_text(answer, encoding='utf-8')
    emit({'type': 'thread.started', 'thread_id': session})
    emit({'type': 'turn.completed', 'usage': {'input_tokens': 5, 'output_tokens': 5}})
elif is_gemini:
    emit({'event': 'init', 'conversation_id': session, 'init': {'model': 'gemini-fake'}})
    emit({'event': 'result', 'result': {'conversation_id': session, 'status': 'SUCCESS', 'response': answer}})
else:
    emit({'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': session,
          'result': answer, 'modelUsage': {'claude-fake': {'inputTokens': 5}}})
'''

ASK_WRAPPER = r'''
import os
from pathlib import Path
import sys
from unittest.mock import patch

script_dir = Path(os.environ['COUNCIL_SCRIPTS_DIR'])
sys.path.insert(0, str(script_dir))
import ask

fake_cli = os.environ['FAKE_CLI_PATH']
root = Path(os.environ['FAKE_FIXTURE_ROOT']).resolve()
orig_is_file, orig_exists = Path.is_file, Path.exists

def fixture_is_file(self):
    if self.name == 'config.toml' and self.parent.name == '.codex' and not self.is_relative_to(root):
        return False
    return orig_is_file(self)

def fixture_exists(self):
    if self.name == '.git' and not self.is_relative_to(root):
        return False
    return orig_exists(self)

with (
    patch.object(ask.plan_runner, 'cli_prefix', return_value=[sys.executable, fake_cli]),
    patch.object(ask, 'gemini_trusted_workspaces', return_value=[]),
    patch.object(Path, 'is_file', fixture_is_file),
    patch.object(Path, 'exists', fixture_exists),
):
    sys.exit(ask.main())
'''


def init_git_repo(path: Path, initial_branch: str = "main") -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-b", initial_branch], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test User"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    (path / "README.md").write_text("# Test repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "initial"], check=True, capture_output=True)


class DialogueCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="council-dialogue-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / "council-home"
        self.home.mkdir()
        self.workspace = self.root / "shared-ws"
        self.workspace.mkdir()

        patches = contextlib.ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.dict(os.environ, {"COUNCIL_HOME": str(self.home)}))
        os.environ.pop("COUNCIL_GUEST", None)
        patches.enter_context(patch.object(ask, "gemini_trusted_workspaces", return_value=[]))
        patches.enter_context(patch.object(dialogue.ask, "gemini_trusted_workspaces", return_value=[]))
        patches.enter_context(patch.object(watch, "ROOT", self.home / "rooms"))

        orig_exists = Path.exists

        def fixture_exists(path):
            if path.name == ".git" and not path.is_relative_to(self.root):
                return False
            return orig_exists(path)

        patches.enter_context(patch.object(Path, "exists", fixture_exists))

    def make_fake_ask(self, script_fn):
        """Return a mock invoke_ask that records argv/briefs and creates realistic run metadata."""
        calls = []

        def fake_invoke(argv, env=None):
            calls.append(list(argv))
            run_dir = Path(argv[argv.index("--run-dir") + 1])
            brief_path = Path(argv[argv.index("--brief") + 1])
            peer_turn = int(argv[argv.index("--peer-turn") + 1])
            room = argv[argv.index("--room") + 1]
            is_resume = "--run-dir" in argv and argv[0] == "--run-dir"
            if is_resume:
                meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                seat = meta["seat"]
                round_no = len(meta["rounds"]) + 1
            else:
                seat = argv[0]
                round_no = 1
                run_dir.mkdir(parents=True, exist_ok=True)
                meta = {"seat": seat, "room": room, "peer_mode": True, "rounds": []}
            brief_text = brief_path.read_text(encoding="utf-8")
            (run_dir / f"r{round_no}-brief.md").write_text(brief_text, encoding="utf-8")
            (run_dir / f"r{round_no}-events.jsonl").write_text("", encoding="utf-8")

            outcome = script_fn(
                seat=seat,
                peer_turn=peer_turn,
                round_no=round_no,
                brief=brief_text,
                argv=argv,
                run_dir=run_dir,
            )
            if isinstance(outcome, str):
                outcome = {"ok": True, "answer": outcome}
            ok = outcome.get("ok", True)
            answer = outcome.get("answer", "")
            ans_path = run_dir / f"r{round_no}-answer.md"
            if answer:
                ans_path.write_text(answer, encoding="utf-8")
            entry = {
                "round": round_no,
                "peer_turn": peer_turn,
                "when": "2026-12-25T06:00:00",
                "seconds": 0.1,
                "ok": ok,
                "mode": "write" if "--write" in argv else "read",
                "model": f"{seat}-fake",
                "answer": str(ans_path) if answer else None,
                "error": outcome.get("error"),
            }
            meta["rounds"].append(entry)
            (run_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
            # Register run in room/runs just like ask.join_room does
            runs_dir = self.home / "rooms" / room / "runs"
            runs_dir.mkdir(parents=True, exist_ok=True)
            (runs_dir / f"{run_dir.name}.txt").write_text(run_dir.as_posix(), encoding="utf-8")
            return {
                "ok": ok,
                "seat": seat,
                "round": round_no,
                "run_dir": str(run_dir),
                "answer": str(ans_path) if ok else None,
                "can_continue": outcome.get("can_continue", ok),
                "model": f"{seat}-fake",
                "seconds": 0.1,
                "error": outcome.get("error"),
                "warning": outcome.get("warning"),
            }

        return calls, fake_invoke

    def run_cli(self, args):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dialogue.main(args)
        return code, out.getvalue(), err.getvalue()


class DialogueTests(DialogueCase):
    def test_round_robin_order_and_cursor_catchup(self):
        seen_briefs = {}

        def responder(*, seat, peer_turn, brief, **_):
            seen_briefs[peer_turn] = (seat, brief)
            if peer_turn <= 3:
                return f"MSG_TURN_{peer_turn}_FROM_{seat}\n\nSTATUS: CONTINUE"
            return f"MSG_TURN_{peer_turn}_FROM_{seat}\n\nSTATUS: DONE"

        calls, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(self.workspace),
                "--room", "rr-test",
                "--task", "Build widget",
                "--max-turns", "6",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["status"], "consensus")
        self.assertEqual([seen_briefs[t][0] for t in range(1, 7)],
                         ["gemini", "codex", "claude", "gemini", "codex", "claude"])
        # Turn 1 Gemini gets task only
        self.assertIn("Build widget", seen_briefs[1][1])
        self.assertNotIn("MSG_TURN_", seen_briefs[1][1])
        # Turn 2 Codex gets Turn 1
        self.assertIn("MSG_TURN_1_FROM_gemini", seen_briefs[2][1])
        # Turn 3 Claude gets Turn 1 + Turn 2
        self.assertIn("MSG_TURN_1_FROM_gemini", seen_briefs[3][1])
        self.assertIn("MSG_TURN_2_FROM_codex", seen_briefs[3][1])
        # Turn 4 Gemini (resumed) gets Turn 2 + Turn 3 ONLY, not its own Turn 1
        self.assertNotIn("MSG_TURN_1_FROM_gemini", seen_briefs[4][1])
        self.assertIn("MSG_TURN_2_FROM_codex", seen_briefs[4][1])
        self.assertIn("MSG_TURN_3_FROM_claude", seen_briefs[4][1])
        # All 3 seats received --write pointing at the shared workspace by default
        for argv in calls:
            self.assertEqual(argv[argv.index("--write") + 1], ask.fwd(self.workspace))
            self.assertIn("--peer-mode", argv)
            self.assertIn("--no-take-notes", argv)

    def test_delta_injection_for_added_modified_deleted_and_git_repo_root(self):
        repo = self.root / "repo"
        init_git_repo(repo)
        (repo / "old.txt").write_text("to be removed\n", encoding="utf-8")
        (repo / "app.py").write_text("def val():\n    return 1\n", encoding="utf-8")
        seen = {}

        def responder(*, seat, peer_turn, brief, argv, **_):
            seen[peer_turn] = (seat, brief, argv)
            if peer_turn == 1:
                (repo / "new_helper.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
                (repo / "app.py").write_text("def val():\n    return 42\n", encoding="utf-8")
                (repo / "old.txt").unlink()
                return "Updated app.py, added new_helper.py, removed old.txt.\n\nSTATUS: CONTINUE"
            return "Verified delta.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(repo),
                "--room", "delta-git",
                "--task", "Refactor app",
                "--max-turns", "4",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        # Gemini at git repo root must automatically receive --allow project-writes
        t1_argv = seen[1][2]
        self.assertIn("--allow", t1_argv)
        self.assertIn("project-writes", t1_argv)
        # Codex on Turn 2 sees absolute paths and unified diff
        t2_brief = seen[2][1]
        self.assertIn(ask.fwd(repo / "new_helper.py"), t2_brief)
        self.assertIn(ask.fwd(repo / "app.py"), t2_brief)
        self.assertIn(ask.fwd(repo / "old.txt"), t2_brief)
        self.assertIn("-    return 1", t2_brief)
        self.assertIn("+    return 42", t2_brief)
        self.assertIn("Added:", t2_brief)
        self.assertIn("Modified:", t2_brief)
        self.assertIn("Deleted:", t2_brief)

    def test_gemini_subfolder_inside_git_repo_fails_fast(self):
        repo = self.root / "outer-repo"
        init_git_repo(repo)
        sub = repo / "packages" / "sub"
        sub.mkdir(parents=True)
        calls, fake_ask = self.make_fake_ask(lambda **_: "STATUS: DONE")
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(sub),
                "--room", "bad-sub",
                "--task", "Should fail fast",
                "--json",
            ])
        result = json.loads(stdout.strip())
        self.assertEqual(code, 2)
        self.assertFalse(result["ok"])
        self.assertEqual(calls, [])
        self.assertIn("worktree-from", result["error"])

    def test_worktree_from_creates_sibling_worktree_and_checkpoints(self):
        repo = self.root / "main-repo"
        init_git_repo(repo, initial_branch="main")
        main_head = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()

        def responder(*, peer_turn, **_):
            if peer_turn == 1:
                wt = self.home / "worktrees" / "wt-room"
                (wt / "feature.py").write_text("VALUE = 99\n", encoding="utf-8")
                return "Added feature.py.\n\nSTATUS: CONTINUE"
            return "Looks good.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--worktree-from", str(repo),
                "--room", "wt-room",
                "--task", "Add feature in worktree",
                "--max-turns", "4",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["status"], "consensus")
        self.assertEqual(summary["worktree_branch"], "council/wt-room")
        wt = Path(summary["workspace"])
        self.assertTrue((wt / "feature.py").is_file())
        # Main repo stayed untouched on main at initial commit
        self.assertFalse((repo / "feature.py").exists())
        after_main_head = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        self.assertEqual(main_head, after_main_head)
        # Checkpoint commit recorded in dialogue.json and git log
        state = json.loads((self.home / "rooms" / "wt-room" / "dialogue.json").read_text(encoding="utf-8"))
        self.assertTrue(state["events"][0]["checkpoint"])
        log = subprocess.run(
            ["git", "-C", str(wt), "log", "--oneline", "-n", "2"], capture_output=True, text=True, check=True
        ).stdout
        self.assertIn("council turn 1 (gemini)", log)

    def test_unanimous_done_resets_when_peer_edits_file(self):
        def responder(*, peer_turn, **_):
            if peer_turn == 1:
                (self.workspace / "a.txt").write_text("v1\n", encoding="utf-8")
                return "Drafted a.txt.\n\nSTATUS: DONE"
            if peer_turn == 2:
                # Edit resets the consensus streak so Claude + Gemini must review v2!
                (self.workspace / "a.txt").write_text("v2\n", encoding="utf-8")
                return "Tweaked a.txt.\n\nSTATUS: DONE"
            return "Reviewed and approved.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(self.workspace),
                "--room", "consensus-reset",
                "--task", "Write a.txt",
                "--max-turns", "9",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["status"], "consensus")
        # Turn 2 edited -> streak=[codex]; Turn 3 claude clean DONE -> [codex, claude];
        # Turn 4 gemini clean DONE -> [codex, claude, gemini] => consensus at turn 4!
        self.assertEqual(summary["turn_count"], 4)

    def test_need_human_pauses_and_resume_broadcasts_message(self):
        briefs = {}

        def responder(*, peer_turn, brief, **_):
            briefs[peer_turn] = brief
            if peer_turn == 2:
                return "Should we pick A or B?\n\nSTATUS: NEED_HUMAN"
            if peer_turn >= 3:
                return "Following human decision.\n\nSTATUS: DONE"
            return "Initial draft.\n\nSTATUS: CONTINUE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code1, stdout1, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(self.workspace),
                "--room", "human-gate",
                "--task", "Pick architecture",
                "--json",
            ])
            s1 = json.loads(stdout1.strip())
            self.assertEqual(code1, 0)
            self.assertEqual(s1["status"], "need_human")
            self.assertEqual(s1["turn_count"], 2)

            code2, stdout2, _ = self.run_cli([
                "--resume", "human-gate",
                "--message", "Use approach B",
                "--json",
            ])
            s2 = json.loads(stdout2.strip())
        self.assertEqual(code2, 0, s2)
        self.assertEqual(s2["status"], "consensus")
        # All 3 seats (Turn 3 Claude, Turn 4 Gemini, Turn 5 Codex) saw the steering message!
        for t in (3, 4, 5):
            self.assertIn("Use approach B", briefs[t])

    def test_inbox_note_and_challenge_opinion_broadcast_to_all_three_seats(self):
        room_dir = self.home / "rooms" / "inbox-bcast"
        briefs = {}

        def responder(*, peer_turn, brief, **_):
            briefs[peer_turn] = brief
            if peer_turn == 1:
                inbox = room_dir / "inbox"
                inbox.mkdir(parents=True, exist_ok=True)
                (inbox / "001-note.md").write_text("Focus on latency.", encoding="utf-8")
                (inbox / "002-x-opinion.md").write_text(json.dumps({
                    "source": "council_challenge",
                    "seat": "codex",
                    "concern": "Is caching safe?",
                    "answer": "Only with an invalidation key.",
                    "assessment": "check",
                }), encoding="utf-8")
                return "Starting analysis.\n\nSTATUS: CONTINUE"
            if peer_turn >= 5:
                return "Converged.\n\nSTATUS: DONE"
            return "Working.\n\nSTATUS: CONTINUE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(self.workspace),
                "--room", "inbox-bcast",
                "--task", "Optimize query",
                "--max-turns", "9",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        # Turn 2 (codex), Turn 3 (claude), AND Turn 4 (gemini) all received both inbox items
        for t in (2, 3, 4):
            self.assertIn("Focus on latency.", briefs[t], f"turn {t} missed human note")
            self.assertIn("Only with an invalidation key.", briefs[t], f"turn {t} missed challenge opinion")
        # Both moved to inbox/seen/
        seen_names = sorted(p.name for p in (room_dir / "inbox" / "seen").glob("*.md"))
        self.assertEqual(seen_names, ["001-note.md", "002-x-opinion.md"])

    def test_watch_peer_rendering_and_stop_flag_halts_dialogue(self):
        room_dir = self.home / "rooms" / "watch-peer"

        def responder(*, peer_turn, **_):
            if peer_turn == 1:
                (self.workspace / "notes.md").write_text("idea v1\n", encoding="utf-8")
                return "Wrote notes.md.\n\nSTATUS: CONTINUE"
            if peer_turn == 2:
                # Simulate user clicking Stop in Watch during Turn 2
                stopped, trouble = watch.stop_rounds(room_dir)
                self.assertEqual((stopped, trouble), (1, ""))
                return "Second turn before stop took effect.\n\nSTATUS: CONTINUE"
            self.fail("Turn 3 should never launch after stop.flag was written")

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(self.workspace),
                "--room", "watch-peer",
                "--mode", "idea",
                "--task", "Test paper idea",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["status"], "stopped")
        self.assertEqual(summary["turn_count"], 2)

        state = watch.room_state(room_dir)
        self.assertTrue(state.get("peer"))
        self.assertEqual(state["seats"], ["gemini", "codex", "claude"])
        self.assertEqual(state["items"][0]["type"], "task")
        self.assertEqual(state["items"][0]["text"], "Test paper idea")
        # Zero redundant relay 'ask' bubbles!
        self.assertEqual([i for i in state["items"] if i["type"] == "ask"], [])
        turns = [i for i in state["items"] if i["type"] == "turn"]
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0]["peer_turn"], 1)
        self.assertEqual(turns[0]["status_tag"], "CONTINUE")
        self.assertEqual(turns[0]["files_changed"]["added"][0]["rel"], "notes.md")
        info = watch.room_summary(room_dir)
        self.assertEqual(info["title"], "Test paper idea")
        self.assertEqual(info["seats"], ["gemini", "codex", "claude"])

    def test_workspace_lock_refuses_concurrent_process(self):
        room_dir = self.home / "rooms" / "locked-room"
        room_dir.mkdir(parents=True)
        (room_dir / "workspace.lock").write_text(str(os.getpid()), encoding="utf-8")
        calls, fake_ask = self.make_fake_ask(lambda **_: "STATUS: DONE")
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(self.workspace),
                "--room", "locked-room",
                "--task", "Should refuse lock",
                "--json",
            ])
        result = json.loads(stdout.strip())
        self.assertEqual(code, 2)
        self.assertFalse(result["ok"])
        self.assertIn("already using room", result["error"])
        self.assertEqual(calls, [])

    def test_end_to_end_subprocess_through_ask_py_with_three_seats(self):
        fake_cli = self.root / "fake_peer_cli.py"
        fake_cli.write_text(FAKE_PEER_CLI, encoding="utf-8")
        wrapper = self.root / "ask_wrapper.py"
        wrapper.write_text(ASK_WRAPPER, encoding="utf-8")
        log_dir = self.root / "cli-logs"
        log_dir.mkdir()

        env = {
            **os.environ,
            "COUNCIL_HOME": str(self.home),
            "COUNCIL_SCRIPTS_DIR": str(ROOT / "skills/council/scripts"),
            "FAKE_CLI_PATH": str(fake_cli),
            "FAKE_FIXTURE_ROOT": str(self.root),
            "FAKE_LOG_DIR": str(log_dir),
            "FAKE_WORKSPACE": str(self.workspace),
            "CODEX_HOME": str(self.root / "codex-home"),
            "CLAUDE_CONFIG_DIR": str(self.root / "claude-home"),
        }
        # Pre-queue a human note so we prove ask.py --no-take-notes leaves it for dialogue.py to broadcast!
        room_dir = self.home / "rooms" / "e2e-room"
        (room_dir / "inbox").mkdir(parents=True)
        (room_dir / "inbox" / "001-human.md").write_text("Remember edge cases.", encoding="utf-8")

        with patch.object(dialogue, "ASK_SCRIPT", wrapper), patch.dict(os.environ, env):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(self.workspace),
                "--room", "e2e-room",
                "--task", "Create three greeting files",
                "--max-turns", "3",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["turn_count"], 3)
        self.assertTrue((self.workspace / "from_gemini.txt").is_file())
        self.assertTrue((self.workspace / "from_codex.txt").is_file())
        self.assertTrue((self.workspace / "from_claude.txt").is_file())

        cli_calls = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(log_dir.glob("*.json"))]
        self.assertEqual([c["seat"] for c in cli_calls], ["gemini", "codex", "claude"])
        # All 3 seats received the pre-queued human note via dialogue.py's cursor broadcast
        for call in cli_calls:
            self.assertIn("Remember edge cases.", call["brief"])
        # Codex and Claude saw files created by prior turns
        self.assertIn("from_gemini.txt", cli_calls[1]["brief"])
        self.assertIn("from_codex.txt", cli_calls[2]["brief"])
        # Watch renders 3 peer turns with zero relay ask bubbles
        state = watch.room_state(room_dir)
        self.assertTrue(state.get("peer"))
        self.assertEqual([i for i in state["items"] if i["type"] == "ask"], [])
        self.assertEqual(len([i for i in state["items"] if i["type"] == "turn"]), 3)


PLAN_V1_WITH_CODE = (
    "````council-file:COUNCIL_PLAN.md\n"
    "# Implementation Plan\n\n"
    "## Step 1\n"
    "```python\n"
    "def answer():\n"
    "    return 42\n"
    "```\n"
    "````"
)

HANDOFF_TWO_STEPS = (
    "```council-handoff\n"
    + json.dumps([
        {
            "from": "gemini",
            "to": "codex",
            "title": "Implement core module",
            "goal": "Create impl.py per plan",
            "deliverables": ["impl.py"],
            "acceptance": "impl.py returns 42",
        },
        {
            "from": "codex",
            "to": "claude",
            "title": "Add tests and polish",
            "goal": "Verify impl.py with unit tests",
            "deliverables": ["test_impl.py"],
            "acceptance": "All tests pass",
        },
    ], indent=2)
    + "\n```"
)

HANDOFF_ONE_STEP = (
    "```council-handoff\n"
    + json.dumps([
        {
            "from": "gemini",
            "to": "codex",
            "title": "Implement feature",
            "goal": "Update workspace per plan",
            "deliverables": ["app.py"],
            "acceptance": "Expected behavior verified",
        }
    ], indent=2)
    + "\n```"
)


class StagedDialogueTests(DialogueCase):
    def test_default_workflow_is_staged_and_preflight_checks_apply(self):
        # 1. Default workflow (omitting --workflow) is staged and exposes v2 summary fields
        def responder(*, peer_turn, **_):
            if peer_turn == 1:
                return f"Drafted plan.\n\n{PLAN_V1_WITH_CODE}\n\n{HANDOFF_ONE_STEP}\n\nSTATUS: DONE"
            return "Plan looks solid.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "default-staged",
                "--task", "Build default staged feature",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["workflow"], "staged")
        self.assertEqual(summary["phase"], "awaiting_approval")
        self.assertEqual(summary["status"], "awaiting_approval")
        self.assertEqual(summary["plan_file"], "COUNCIL_PLAN.md")
        self.assertEqual(summary["handoffs_completed"], 0)
        self.assertEqual(summary["handoffs_total"], 1)
        state = json.loads((self.home / "rooms" / "default-staged" / "dialogue.json").read_text(encoding="utf-8"))
        self.assertEqual(state["version"], 2)
        self.assertEqual(state["workflow"], "staged")
        self.assertTrue(state["plan_sha256"])

        # 2. Pre-flight fail-fast: gemini subfolder inside git repo still fails in staged mode
        repo = self.root / "staged-outer-repo"
        init_git_repo(repo)
        sub = repo / "nested" / "pkg"
        sub.mkdir(parents=True)
        calls, noop_ask = self.make_fake_ask(lambda **_: "STATUS: DONE")
        with patch.object(dialogue, "invoke_ask", side_effect=noop_ask):
            code_sub, out_sub, _ = self.run_cli([
                "--workspace", str(sub),
                "--room", "staged-bad-sub",
                "--task", "Should fail fast",
                "--json",
            ])
        res_sub = json.loads(out_sub.strip())
        self.assertEqual(code_sub, 2)
        self.assertFalse(res_sub["ok"])
        self.assertEqual(calls, [])
        self.assertIn("worktree-from", res_sub["error"])

        # 3. Pre-flight fail-fast: --plan-file overlapping baseline or escaping fails
        (self.workspace / "existing.md").write_text("baseline\n", encoding="utf-8")
        with patch.object(dialogue, "invoke_ask", side_effect=noop_ask):
            code_ov, out_ov, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "staged-bad-plan",
                "--plan-file", "existing.md",
                "--task", "Overlap test",
                "--json",
            ])
            code_esc, out_esc, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "staged-esc-plan",
                "--plan-file", "../escape.md",
                "--task", "Escape test",
                "--json",
            ])
        self.assertEqual(code_ov, 2)
        self.assertIn("already exists in workspace baseline", json.loads(out_ov)["error"])
        self.assertEqual(code_esc, 2)
        self.assertIn("Invalid --plan-file", json.loads(out_esc)["error"])

    def test_phase1_hard_readonly_council_files_nested_fences_and_baseline_refusal(self):
        (self.workspace / "baseline.txt").write_text("ORIGINAL_BASELINE\n", encoding="utf-8")
        seen_briefs = {}
        seen_argvs = []

        plan_v2 = (
            "````council-file:COUNCIL_PLAN.md\n"
            "# Implementation Plan v2\n\n"
            "## Step 1\n"
            "```python\n"
            "def answer():\n"
            "    return 42\n"
            "```\n\n"
            "## Step 2\n"
            "```bash\n"
            "python -m unittest\n"
            "```\n"
            "````"
        )

        def responder(*, seat, peer_turn, brief, argv, **_):
            seen_briefs[peer_turn] = (seat, brief)
            seen_argvs.append(list(argv))
            if peer_turn == 1:
                return (
                    "Trying baseline overwrite, escape, and creating plan.\n\n"
                    "```council-file:baseline.txt\nHACKED\n```\n\n"
                    "```council-file:../escape.txt\nESCAPED\n```\n\n"
                    f"{PLAN_V1_WITH_CODE}\n\n"
                    f"{HANDOFF_ONE_STEP}\n\n"
                    "STATUS: CONTINUE"
                )
            if peer_turn == 2:
                return f"Updated COUNCIL_PLAN.md with Step 2.\n\n{plan_v2}\n\nSTATUS: DONE"
            return "Approved updated plan.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "p1-files",
                "--task", "Plan feature safely",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["status"], "awaiting_approval")
        # Hard read-only CLI args throughout Phase 1: NO --write anywhere!
        for argv in seen_argvs:
            self.assertNotIn("--write", argv)
        # Baseline untouched and traversal refused
        self.assertEqual((self.workspace / "baseline.txt").read_text(encoding="utf-8"), "ORIGINAL_BASELINE\n")
        self.assertFalse((self.workspace.parent / "escape.txt").exists())
        # Nested triple-backtick code blocks inside 4-backtick council-file fence preserved intact
        final_plan = (self.workspace / "COUNCIL_PLAN.md").read_text(encoding="utf-8")
        self.assertIn("```python\ndef answer():\n    return 42\n```", final_plan)
        self.assertIn("```bash\npython -m unittest\n```", final_plan)
        # Turn 2 brief received rejection feedback AND Turn 1's COUNCIL_PLAN.md creation diff
        t2_brief = seen_briefs[2][1]
        self.assertIn("Rejected `council-file:` writes", t2_brief)
        self.assertIn("baseline.txt", t2_brief)
        self.assertIn("../escape.txt", t2_brief)
        self.assertIn("COUNCIL_PLAN.md", t2_brief)
        self.assertIn("def answer():", t2_brief)
        # Turn 3 brief received Turn 2's unified diff updating COUNCIL_PLAN.md
        t3_brief = seen_briefs[3][1]
        self.assertIn("+# Implementation Plan v2", t3_brief)
        self.assertIn("+## Step 2", t3_brief)
        # Event metadata recorded written_files and rejected_files
        state = json.loads((self.home / "rooms" / "p1-files" / "dialogue.json").read_text(encoding="utf-8"))
        t1_ev = [e for e in state["events"] if e["type"] == "turn" and e["peer_turn"] == 1][0]
        self.assertEqual(t1_ev["written_files"], ["COUNCIL_PLAN.md"])
        self.assertEqual(len(t1_ev["rejected_files"]), 2)
        self.assertEqual(state["created_in_discuss"], ["COUNCIL_PLAN.md"])

    def test_phase1_next_mention_and_anti_starvation(self):
        order = []

        def responder(*, seat, peer_turn, **_):
            order.append(seat)
            if peer_turn == 1:
                return f"Handing floor to Claude.\n\n{PLAN_V1_WITH_CODE}\n\n{HANDOFF_ONE_STEP}\n\nNEXT: @claude\nSTATUS: CONTINUE"
            if peer_turn == 2:
                return "Passing back to Gemini.\n\nNEXT: gemini\nSTATUS: CONTINUE"
            if peer_turn == 3:
                # Codex has now been skipped 3 turns (>= len(seats)) -> anti-starvation must force codex!
                return "Trying to ping Claude again.\n\nNEXT: claude\nSTATUS: CONTINUE"
            return "Ready now.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "mention-starve",
                "--task", "Debate architecture",
                "--discuss-max-turns", "9",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["status"], "awaiting_approval")
        # Turn 1 gemini -> NEXT: claude -> Turn 2 claude -> NEXT: gemini -> Turn 3 gemini ->
        # anti-starvation forces Turn 4 codex!
        self.assertEqual(order[:4], ["gemini", "claude", "gemini", "codex"])
        state = json.loads((self.home / "rooms" / "mention-starve" / "dialogue.json").read_text(encoding="utf-8"))
        turns = [e for e in state["events"] if e["type"] == "turn"]
        self.assertEqual(turns[0]["next_seat"], "claude")
        self.assertEqual(turns[1]["next_seat"], "gemini")
        self.assertEqual(turns[2]["next_seat"], "claude")

    def test_phase1_consensus_guard_blocks_until_plan_and_handoff_exist(self):
        def responder(*, peer_turn, **_):
            if peer_turn in (1, 2, 3):
                # All 3 say DONE with neither plan nor handoff -> blocked!
                return "Looks good!\n\nSTATUS: DONE"
            if peer_turn == 4:
                # Create plan ONLY (still missing council-handoff)
                return f"Wrote plan.\n\n{PLAN_V1_WITH_CODE}\n\nSTATUS: DONE"
            if peer_turn in (5, 6):
                return "Still looks good.\n\nSTATUS: DONE"
            if peer_turn == 7:
                # Now emit council-handoff too
                return f"Added handoff spec.\n\n{HANDOFF_ONE_STEP}\n\nSTATUS: DONE"
            return "Confirmed.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "consensus-guard",
                "--task", "Ensure plan and handoff required",
                "--discuss-max-turns", "12",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual(summary["status"], "awaiting_approval")
        self.assertEqual(summary["phase"], "awaiting_approval")
        # 3 (blocked: both) + 3 (blocked: handoff) + 3 (complete) = 9 turns
        self.assertEqual(summary["turn_count"], 9)
        room_dir = self.home / "rooms" / "consensus-guard"
        state = json.loads((room_dir / "dialogue.json").read_text(encoding="utf-8"))
        sys_events = [e for e in state["events"] if e["type"] == "system"]
        self.assertEqual(len(sys_events), 2)
        self.assertIn("COUNCIL_PLAN.md", sys_events[0]["text"])
        self.assertIn("council-handoff", sys_events[0]["text"])
        self.assertNotIn("COUNCIL_PLAN.md", sys_events[1]["text"])
        self.assertIn("council-handoff", sys_events[1]["text"])
        self.assertTrue((room_dir / "handoff.json").is_file())

    def test_approval_gate_revise_then_edit_handoff_json_and_approve(self):
        phase2_seats = []
        discuss_resume_briefs = []
        plan_v2 = (
            "````council-file:COUNCIL_PLAN.md\n"
            "# Plan v2 with Error Handling\n\n"
            "Handle ValueError cleanly.\n"
            "````"
        )

        def responder(*, seat, peer_turn, brief, **_):
            header = brief.splitlines()[0]
            if "Phase 1: Group Discussion" in header:
                if peer_turn == 1:
                    return f"Initial plan.\n\n{PLAN_V1_WITH_CODE}\n\n{HANDOFF_ONE_STEP}\n\nSTATUS: DONE"
                if peer_turn in (2, 3):
                    return "Initial agree.\n\nSTATUS: DONE"
                discuss_resume_briefs.append((seat, brief))
                if peer_turn == 4:
                    return f"Added error handling section.\n\n{plan_v2}\n\nSTATUS: DONE"
                return "Revised plan approved.\n\nSTATUS: DONE"
            if "Phase 2: 1v1 Handoff" in header:
                phase2_seats.append(seat)
                if not (self.workspace / "edited.py").exists():
                    (self.workspace / "edited.py").write_text("OK = True\n", encoding="utf-8")
                return "Executed edited handoff step.\n\nSTATUS: DONE"
            return "Final review passed.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        room_dir = self.home / "rooms" / "approval-flow"
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            # Step A: Reach awaiting_approval
            c1, out1, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "approval-flow",
                "--task", "Build reliable module",
                "--json",
            ])
            s1 = json.loads(out1.strip())
            self.assertEqual((c1, s1["status"], s1["phase"]), (0, "awaiting_approval", "awaiting_approval"))
            sha_v1 = json.loads((room_dir / "dialogue.json").read_text(encoding="utf-8"))["plan_sha256"]

            # Step B: Resume with --message WITHOUT --approve -> returns to Phase 1 #group
            c2, out2, _ = self.run_cli([
                "--resume", "approval-flow",
                "--message", "Add error handling section to COUNCIL_PLAN.md",
                "--json",
            ])
            s2 = json.loads(out2.strip())
            self.assertEqual((c2, s2["status"], s2["phase"]), (0, "awaiting_approval", "awaiting_approval"))
            self.assertTrue(any("Add error handling section" in b for _, b in discuss_resume_briefs))
            sha_v2 = json.loads((room_dir / "dialogue.json").read_text(encoding="utf-8"))["plan_sha256"]
            self.assertNotEqual(sha_v1, sha_v2)

            # Step C: Manually edit handoff.json AND tweak COUNCIL_PLAN.md on disk, then --resume --approve
            edited_handoff = {
                "plan_file": "COUNCIL_PLAN.md",
                "handoffs": [{
                    "from": "codex",
                    "to": "claude",
                    "title": "Edited Codex-Claude handoff",
                    "goal": "Write edited.py directly",
                    "deliverables": ["edited.py"],
                    "acceptance": "edited.py exists",
                }],
            }
            (room_dir / "handoff.json").write_text(json.dumps(edited_handoff, indent=2), encoding="utf-8")
            (self.workspace / "COUNCIL_PLAN.md").write_text("# Plan v3 Manual Edit\n", encoding="utf-8")
            expected_sha_v3 = dialogue.sha256_file(self.workspace / "COUNCIL_PLAN.md")

            c3, out3, _ = self.run_cli([
                "--resume", "approval-flow",
                "--approve",
                "--json",
            ])
            s3 = json.loads(out3.strip())

        self.assertEqual((c3, s3["status"], s3["phase"]), (0, "consensus", "done"))
        self.assertEqual(s3["handoffs_completed"], 1)
        self.assertEqual(s3["handoffs_total"], 1)
        # Edited handoff chain (codex <-> claude) ran; gemini NEVER ran in Phase 2!
        self.assertTrue(phase2_seats)
        self.assertNotIn("gemini", phase2_seats)
        self.assertEqual(set(phase2_seats), {"codex", "claude"})
        final_state = json.loads((room_dir / "dialogue.json").read_text(encoding="utf-8"))
        self.assertEqual(final_state["plan_sha256"], expected_sha_v3)
        self.assertEqual(final_state["handoffs"][0]["title"], "Edited Codex-Claude handoff")

    def test_phase2_relay_strict_isolation_and_live_inbox_routing(self):
        room_dir = self.home / "rooms" / "relay-iso"
        step1_calls = []
        step2_calls = []
        review_briefs = []
        step1_turn = [0]
        step2_turn = [0]

        def responder(*, seat, peer_turn, brief, argv, run_dir, **_):
            header = brief.splitlines()[0]
            if "Phase 1: Group Discussion" in header:
                if peer_turn == 1:
                    return f"Drafted plan.\n\n{PLAN_V1_WITH_CODE}\n\n{HANDOFF_TWO_STEPS}\n\nSTATUS: DONE"
                return "Agree.\n\nSTATUS: DONE"
            if "Step 1 · Gemini ↔ Codex" in header:
                step1_turn[0] += 1
                step1_calls.append((seat, brief, list(argv), str(run_dir)))
                if step1_turn[0] == 1:
                    (self.workspace / "impl.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
                    return "STEP1_PRIVATE_CHAT_ONLY_SECRET_999\nImplemented impl.py.\n\nSTATUS: CONTINUE"
                if step1_turn[0] == 2:
                    return "STEP1_CODEX_PRIVATE_BANTER_888\nLooks clean, confirm DONE.\n\nSTATUS: CONTINUE"
                return "Formal Step 1 deliverable confirmed: impl.py ready.\n\nSTATUS: DONE"
            if "Step 2 · Codex ↔ Claude" in header:
                step2_turn[0] += 1
                step2_calls.append((seat, brief, list(argv), str(run_dir)))
                if step2_turn[0] == 1:
                    # Drop live Watch inbox note mid-Step-2!
                    inbox = room_dir / "inbox"
                    inbox.mkdir(parents=True, exist_ok=True)
                    (inbox / "001-live.md").write_text("LIVE_STEP2_ONLY_NOTE_42", encoding="utf-8")
                    (self.workspace / "test_impl.py").write_text("import impl\nassert impl.answer() == 42\n", encoding="utf-8")
                    return "Added test_impl.py.\n\nSTATUS: CONTINUE"
                if step2_turn[0] == 2:
                    return "Saw live note and verified test_impl.py.\n\nSTATUS: CONTINUE"
                return "Step 2 complete.\n\nSTATUS: DONE"
            review_briefs.append((seat, brief))
            return "Final review looks great.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "relay-iso",
                "--task", "Two-step isolated relay",
                "--auto-handoff",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual((summary["status"], summary["phase"]), ("consensus", "done"))
        self.assertEqual((summary["handoffs_completed"], summary["handoffs_total"]), (2, 2))

        state = json.loads((room_dir / "dialogue.json").read_text(encoding="utf-8"))
        p1_runs = state["run_dirs"]
        s1_runs = state["handoffs"][0]["run_dirs"]
        s2_runs = state["handoffs"][1]["run_dirs"]
        r_runs = state["review_state"]["run_dirs"]

        # Step 1 never invoked claude, used fresh run_dirs, and ran writable (--write)
        self.assertEqual({seat for seat, *_ in step1_calls}, {"gemini", "codex"})
        self.assertNotIn("claude", s1_runs)
        self.assertNotEqual(s1_runs["gemini"], p1_runs["gemini"])
        self.assertNotEqual(s1_runs["codex"], p1_runs["codex"])
        for _, _, argv, _ in step1_calls:
            self.assertIn("--write", argv)

        # Step 2 never invoked gemini, used brand-new run_dirs (even for codex!)
        self.assertEqual({seat for seat, *_ in step2_calls}, {"codex", "claude"})
        self.assertNotIn("gemini", s2_runs)
        self.assertNotEqual(s2_runs["codex"], p1_runs["codex"])
        self.assertNotEqual(s2_runs["codex"], s1_runs["codex"])
        self.assertNotEqual(s2_runs["claude"], p1_runs["claude"])

        # Step 2 first briefs for BOTH codex & claude received COUNCIL_PLAN.md + Step 1 summary,
        # and NEVER saw Step 1 private chat text!
        for seat_name, brief_txt, _, _ in step2_calls[:2]:
            self.assertIn("# Implementation Plan", brief_txt, seat_name)
            self.assertIn("Formal Step 1 deliverable confirmed", brief_txt, seat_name)
            self.assertIn("impl.py", brief_txt, seat_name)
            self.assertNotIn("STEP1_PRIVATE_CHAT_ONLY_SECRET_999", brief_txt, seat_name)
            self.assertNotIn("STEP1_CODEX_PRIVATE_BANTER_888", brief_txt, seat_name)

        # Live inbox note during Step 2 routed ONLY to dm:step-2:codex-claude
        note_evs = [e for e in state["events"] if e["type"] == "human_note"]
        self.assertEqual(len(note_evs), 1)
        self.assertEqual(note_evs[0]["channel"], "dm:step-2:codex-claude")
        self.assertEqual(note_evs[0]["visible_to"], ["codex", "claude"])
        self.assertEqual(note_evs[0]["source_file"], "001-live.md")
        # Step 2 Turn 2 (claude) and Turn 3 (codex) saw the live note; Phase 3 review did NOT
        self.assertIn("LIVE_STEP2_ONLY_NOTE_42", step2_calls[1][1])
        self.assertIn("LIVE_STEP2_ONLY_NOTE_42", step2_calls[2][1])
        for _, rb in review_briefs:
            self.assertNotIn("LIVE_STEP2_ONLY_NOTE_42", rb)
        # Phase 3 cold review also used brand-new run_dirs
        for s in ("gemini", "codex", "claude"):
            self.assertNotEqual(r_runs[s], p1_runs[s])

    def test_phase3_cold_review_non_git_cumulative_diff_and_consensus(self):
        (self.workspace / "app.py").write_text("def compute():\n    return 1\n", encoding="utf-8")
        review_calls = []

        def responder(*, seat, peer_turn, brief, argv, **_):
            header = brief.splitlines()[0]
            if "Phase 1: Group Discussion" in header:
                if peer_turn == 1:
                    return f"Plan.\n\n{PLAN_V1_WITH_CODE}\n\n{HANDOFF_ONE_STEP}\n\nSTATUS: DONE"
                return "Agree.\n\nSTATUS: DONE"
            if "Phase 2: 1v1 Handoff" in header:
                if not (self.workspace / "helper.py").exists():
                    (self.workspace / "app.py").write_text("def compute():\n    return 42\n", encoding="utf-8")
                    (self.workspace / "helper.py").write_text("HELPER = True\n", encoding="utf-8")
                return "Updated app.py and added helper.py.\n\nSTATUS: DONE"
            review_calls.append((seat, brief, list(argv)))
            return "Cumulative diff verified.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "nongit-review",
                "--task", "Update compute to 42",
                "--auto-handoff",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        self.assertEqual((summary["status"], summary["phase"]), ("consensus", "done"))
        room_dir = self.home / "rooms" / "nongit-review"
        self.assertTrue((room_dir / "baseline_snapshot.json").is_file())
        self.assertEqual([s for s, _, _ in review_calls], ["gemini", "codex", "claude"])
        for seat, brief, argv in review_calls:
            self.assertNotIn("--write", argv, seat)
            self.assertIn("Update compute to 42", brief, seat)
            self.assertIn("# Implementation Plan", brief, seat)
            self.assertIn("-    return 1", brief, seat)
            self.assertIn("+    return 42", brief, seat)
            self.assertIn("helper.py", brief, seat)

    def test_phase3_git_worktree_defect_targeted_fix_and_auto_rereview(self):
        repo = self.root / "fix-repo"
        init_git_repo(repo, initial_branch="main")
        (repo / "calc.py").write_text("def add(a, b):\n    return a + b + 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "add buggy calc"], check=True, capture_output=True)

        wt = self.home / "worktrees" / "fix-room"
        review_pass = [0]
        fix_step_briefs = []
        rereview_briefs = []

        def responder(*, seat, peer_turn, brief, argv, **_):
            header = brief.splitlines()[0]
            if "Phase 1: Group Discussion" in header:
                if peer_turn == 1:
                    return f"Plan.\n\n{PLAN_V1_WITH_CODE}\n\n{HANDOFF_ONE_STEP}\n\nSTATUS: DONE"
                return "Agree.\n\nSTATUS: DONE"
            if "Step 1 · Gemini ↔ Codex" in header:
                if "return a + b + 2" not in (wt / "calc.py").read_text(encoding="utf-8"):
                    (wt / "calc.py").write_text("def add(a, b):\n    return a + b + 2\n", encoding="utf-8")
                return "Updated calc.py.\n\nSTATUS: DONE"
            if "Step 2 · Codex ↔ Claude" in header:
                fix_step_briefs.append((seat, brief, list(argv)))
                if "return a + b\n" not in (wt / "calc.py").read_text(encoding="utf-8"):
                    (wt / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
                return "Fixed off-by-one bug in calc.py.\n\nSTATUS: DONE"
            if "Phase 3: Final Group Review" in header:
                self.assertNotIn("--write", argv)
                if review_pass[0] == 0:
                    review_pass[0] = 1
                    self.assertIn("Git baseline commit:", brief)
                    self.assertIn("+    return a + b + 2", brief)
                    return "Defect found: calc.py still adds +2 instead of 0.\n\nSTATUS: NEED_HUMAN"
                rereview_briefs.append((seat, brief))
                return "Fix verified; calc.py now returns a + b.\n\nSTATUS: DONE"
            self.fail(f"Unexpected brief: {header}")

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            c1, out1, _ = self.run_cli([
                "--worktree-from", str(repo),
                "--room", "fix-room",
                "--task", "Fix calc.py add()",
                "--auto-handoff",
                "--json",
            ])
            s1 = json.loads(out1.strip())
            self.assertEqual((c1, s1["status"], s1["phase"]), (0, "need_human", "review"))
            first_review_runs = dict(
                json.loads((self.home / "rooms" / "fix-room" / "dialogue.json").read_text(encoding="utf-8"))
                ["review_state"]["run_dirs"]
            )

            # Targeted fix handoff from Phase 3 -> auto-return to Phase 3 cold re-review!
            c2, out2, _ = self.run_cli([
                "--resume", "fix-room",
                "--handoffs", "codex->claude:Fix add off-by-one",
                "--message", "Remove the +2 offset in calc.py",
                "--json",
            ])
            s2 = json.loads(out2.strip())

        self.assertEqual((c2, s2["status"], s2["phase"]), (0, "consensus", "done"))
        self.assertEqual((s2["handoffs_completed"], s2["handoffs_total"]), (2, 2))
        self.assertTrue(any("Remove the +2 offset in calc.py" in b for _, b, _ in fix_step_briefs))
        self.assertEqual({s for s, _, _ in fix_step_briefs}, {"codex", "claude"})
        self.assertEqual([s for s, _ in rereview_briefs], ["gemini", "codex", "claude"])
        for _, rb in rereview_briefs:
            self.assertIn("Git baseline commit:", rb)
            self.assertIn("+    return a + b", rb)
        second_review_runs = json.loads(
            (self.home / "rooms" / "fix-room" / "dialogue.json").read_text(encoding="utf-8")
        )["review_state"]["run_dirs"]
        self.assertNotEqual(second_review_runs["gemini"], first_review_runs["gemini"])

    def test_handoffs_auto_handoff_worktree_checkpoints_and_transcript_vs_quiet(self):
        repo = self.root / "auto-repo"
        init_git_repo(repo, initial_branch="main")
        main_head = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        wt = self.home / "worktrees" / "auto-wt"

        # Enrichment spec proposes a different pair too, plus enriches gemini->codex
        enrichment = (
            "```council-handoff\n"
            + json.dumps([
                {
                    "from": "gemini",
                    "to": "codex",
                    "title": "Enriched title",
                    "goal": "Enriched goal for step 1",
                    "deliverables": ["mod.py"],
                    "acceptance": "mod.py returns 10",
                },
                {
                    "from": "claude",
                    "to": "gemini",
                    "title": "Ignored unmatched pair",
                    "goal": "Should not override locked order",
                },
            ])
            + "\n```"
        )

        def responder(*, peer_turn, brief, **_):
            header = brief.splitlines()[0]
            if "Phase 1: Group Discussion" in header:
                if peer_turn == 1:
                    return f"UNIQUE_DISCUSS_BODY_TEXT\n\n{PLAN_V1_WITH_CODE}\n\n{enrichment}\n\nSTATUS: DONE"
                return "Plan confirmed.\n\nSTATUS: DONE"
            if "Step 1 · Gemini ↔ Codex" in header:
                if not (wt / "mod.py").exists():
                    (wt / "mod.py").write_text("VAL = 10\n", encoding="utf-8")
                return "UNIQUE_STEP1_BODY_TEXT\n\nSTATUS: DONE"
            if "Step 2 · Codex ↔ Claude" in header:
                if not (wt / "test_mod.py").exists():
                    (wt / "test_mod.py").write_text("import mod\nassert mod.VAL == 10\n", encoding="utf-8")
                return "UNIQUE_STEP2_BODY_TEXT\n\nSTATUS: DONE"
            return "UNIQUE_REVIEW_BODY_TEXT\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--worktree-from", str(repo),
                "--room", "auto-wt",
                "--task", "Full auto staged worktree run",
                "--handoffs", "gemini->codex:Implement,codex->claude:Test",
                "--auto-handoff",
            ])
        self.assertEqual(code, 0, stdout)
        # Live transcript printed to stdout by default (non-json, non-quiet)
        self.assertIn("[Discuss · Group Discussion · Turn 1]", stdout)
        self.assertIn("UNIQUE_DISCUSS_BODY_TEXT", stdout)
        self.assertIn("[Handoff · Step 1 · Gemini ↔ Codex · Turn", stdout)
        self.assertIn("UNIQUE_STEP1_BODY_TEXT", stdout)
        self.assertIn("UNIQUE_STEP2_BODY_TEXT", stdout)
        self.assertIn("[Review · Final Group Review · Turn", stdout)
        self.assertIn("UNIQUE_REVIEW_BODY_TEXT", stdout)

        # Locked handoff order preserved + matching step enriched
        state = json.loads((self.home / "rooms" / "auto-wt" / "dialogue.json").read_text(encoding="utf-8"))
        self.assertEqual([(h["from"], h["to"]) for h in state["handoffs"]], [("gemini", "codex"), ("codex", "claude")])
        self.assertEqual(state["handoffs"][0]["goal"], "Enriched goal for step 1")
        self.assertEqual(state["handoffs"][0]["deliverables"], ["mod.py"])

        # Per-turn git checkpoints recorded on council/auto-wt while main repo untouched
        log = subprocess.run(
            ["git", "-C", str(wt), "log", "--oneline", "-n", "10"], capture_output=True, text=True, check=True
        ).stdout
        self.assertIn("council discuss turn 1 (gemini)", log)
        self.assertIn("council step 1 turn", log)
        self.assertIn("council step 2 turn", log)
        after_main = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        self.assertEqual(main_head, after_main)

        # --quiet suppresses full turn reply text while still completing cleanly
        ws2 = self.root / "quiet-ws"
        ws2.mkdir()
        def quiet_responder(*, peer_turn, brief, **_):
            if "Phase 1: Group Discussion" in brief:
                if peer_turn == 1:
                    return f"SECRET_QUIET_BODY_MARKER\n\n{PLAN_V1_WITH_CODE}\n\n{HANDOFF_ONE_STEP}\n\nSTATUS: DONE"
                return "OK.\n\nSTATUS: DONE"
            return "OK.\n\nSTATUS: DONE"

        _, fake_ask2 = self.make_fake_ask(quiet_responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask2):
            qcode, qout, _ = self.run_cli([
                "--workspace", str(ws2),
                "--room", "quiet-room",
                "--task", "Quiet output test",
                "--auto-handoff",
                "--quiet",
            ])
        self.assertEqual(qcode, 0, qout)
        self.assertNotIn("SECRET_QUIET_BODY_MARKER", qout)
        self.assertIn("Final group review approved", qout)


class StagedWatchChallengeTests(DialogueCase):
    def test_watch_staged_room_state_active_turn_notes_system_and_challenge_isolation(self):
        room_dir = self.home / "rooms" / "watch-staged"
        observed_active = {}
        step2_calls = [0]

        def responder(*, seat, peer_turn, brief, **_):
            header = brief.splitlines()[0]
            if "Phase 1: Group Discussion" in header:
                if peer_turn in (1, 2, 3):
                    # Trigger Phase 1 consensus guard system event
                    return "Trying DONE early.\n\nSTATUS: DONE"
                if peer_turn == 4:
                    return (
                        f"Created plan and handoff.\n\n{PLAN_V1_WITH_CODE}\n\n{HANDOFF_TWO_STEPS}\n\n"
                        "NEXT: codex\nSTATUS: CONTINUE"
                    )
                return "Plan ready.\n\nSTATUS: DONE"
            if "Step 1 · Gemini ↔ Codex" in header:
                if seat == "gemini":
                    (self.workspace / "step1.txt").write_text("s1\n", encoding="utf-8")
                    return "STEP1_UNIQUE_CLAIM_ALPHA\n\nSTATUS: DONE"
                return "STEP1_UNIQUE_REPLY_BETA\n\nSTATUS: DONE"
            if "Step 2 · Codex ↔ Claude" in header:
                step2_calls[0] += 1
                if step2_calls[0] == 1:
                    inbox = room_dir / "inbox"
                    inbox.mkdir(parents=True, exist_ok=True)
                    (inbox / "001-step2.md").write_text("STEP2_INBOX_NOTE", encoding="utf-8")
                    return "STEP2_UNIQUE_CLAIM_GAMMA\n\nSTATUS: CONTINUE"
                if step2_calls[0] == 2:
                    return "STEP2_UNIQUE_REPLY_DELTA\n\nSTATUS: DONE"
                return "STEP2_UNIQUE_CONFIRM_EPSILON\n\nSTATUS: DONE"
            return "PHASE3_UNIQUE_REVIEW_OMEGA\n\nSTATUS: DONE"

        _, base_fake_ask = self.make_fake_ask(responder)

        def spying_ask(argv, env=None):
            # Before ask.py writes r1-brief.md, dialogue.json already has active_turn ->
            # watch.room_state() must synthesize a live running turn in the exact channel!
            peer_turn = int(argv[argv.index("--peer-turn") + 1])
            if peer_turn == 1:
                st_synth = watch.room_state(room_dir)
                observed_active["synth"] = st_synth
            res = base_fake_ask(argv, env=env)
            return res

        with patch.object(dialogue, "invoke_ask", side_effect=spying_ask):
            c1, out1, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "watch-staged",
                "--task", "Watch and challenge staged test",
                "--discuss-max-turns", "12",
                "--json",
            ])
            s1 = json.loads(out1.strip())
            self.assertEqual((c1, s1["status"]), (0, "awaiting_approval"))

            # Inspect watch.room_state() while paused in awaiting_approval
            await_state = watch.room_state(room_dir)
            self.assertEqual(await_state["dialogue"]["status"], "awaiting_approval")
            self.assertEqual(await_state["dialogue"]["phase"], "awaiting_approval")
            self.assertEqual(len(await_state["dialogue"]["handoffs"]), 2)
            self.assertEqual([c["id"] for c in await_state["dialogue"]["channels"]],
                             ["group:discuss", "dm:step-1:gemini-codex", "dm:step-2:codex-claude"])
            # Queued inbox note while awaiting_approval maps to group:discuss
            (room_dir / "inbox").mkdir(exist_ok=True)
            (room_dir / "inbox" / "000-queued.md").write_text("Queued note check", encoding="utf-8")
            queued_state = watch.room_state(room_dir)
            q_notes = [i for i in queued_state["items"] if i["type"] == "note" and not i["seen"]]
            self.assertEqual(len(q_notes), 1)
            self.assertEqual(q_notes[0]["channel"], "group:discuss")
            (room_dir / "inbox" / "000-queued.md").unlink()

            # Approve with a CLI --message note (source_file=None) routed to Step 1
            c2, out2, _ = self.run_cli([
                "--resume", "watch-staged",
                "--approve",
                "--message", "CLI_APPROVED_STEP1_NOTE",
                "--json",
            ])
            s2 = json.loads(out2.strip())
            self.assertEqual((c2, s2["status"], s2["phase"]), (0, "consensus", "done"))

        # 1. Verify synthesized live active_turn bubble before r1-brief.md existed
        synth = observed_active["synth"]
        self.assertIsNotNone(synth["dialogue"]["active_turn"])
        self.assertEqual(synth["dialogue"]["active_turn"]["channel"], "group:discuss")
        self.assertEqual(synth["working"], ["gemini"])
        live_turns = [i for i in synth["items"] if i["type"] == "turn" and i["status"] == "running"]
        self.assertEqual(len(live_turns), 1)
        self.assertEqual(live_turns[0]["stage"], "discuss")
        self.assertEqual(live_turns[0]["channel"], "group:discuss")
        self.assertNotIn("phase", live_turns[0])

        # 2. Verify completed staged room_state exposes channels, stage, next_seat, system, and both note types
        final_state = watch.room_state(room_dir)
        d = final_state["dialogue"]
        self.assertEqual(d["workflow"], "staged")
        self.assertEqual(d["phase"], "done")
        self.assertIsNone(d["active_turn"])
        self.assertEqual(
            [c["id"] for c in d["channels"]],
            ["group:discuss", "dm:step-1:gemini-codex", "dm:step-2:codex-claude", "group:review"],
        )
        # Peer turn items NEVER collide with Loop's "phase" key
        peer_turns = [i for i in final_state["items"] if i["type"] == "turn"]
        for t in peer_turns:
            self.assertNotIn("phase", t)
            self.assertIn("stage", t)
            self.assertIn("channel", t)
            self.assertIn("channel_label", t)
        # next_seat exposed on Turn 4
        t4 = [t for t in peer_turns if t.get("peer_turn") == 4][0]
        self.assertEqual(t4["next_seat"], "codex")
        self.assertEqual(t4["written_files"], ["COUNCIL_PLAN.md"])
        # system notice rendered cleanly in group:discuss
        sys_items = [i for i in final_state["items"] if i["type"] == "system"]
        self.assertEqual(len(sys_items), 1)
        self.assertEqual(sys_items[0]["channel"], "group:discuss")
        # Both CLI --message note (Step 1) and seen inbox note (Step 2) rendered in exact channels
        notes = [i for i in final_state["items"] if i["type"] == "note"]
        cli_note = [n for n in notes if "CLI_APPROVED_STEP1_NOTE" in (n.get("text") or "")][0]
        self.assertEqual(cli_note["channel"], "dm:step-1:gemini-codex")
        self.assertEqual(cli_note.get("source"), "message")
        inbox_note = [n for n in notes if "STEP2_INBOX_NOTE" in (n.get("text") or "")][0]
        self.assertEqual(inbox_note["channel"], "dm:step-2:codex-claude")
        self.assertTrue(inbox_note["seen"])

        # 3. Verify challenge.context_for() strictly isolates dm:step-1 vs dm:step-2 vs group channels
        s1_turns = [t for t in peer_turns if t["channel"] == "dm:step-1:gemini-codex"]
        s2_turns = [t for t in peer_turns if t["channel"] == "dm:step-2:codex-claude"]
        self.assertGreaterEqual(len(s1_turns), 2)
        self.assertGreaterEqual(len(s2_turns), 2)

        ctx_s2 = watch.challenge.context_for(final_state, s2_turns[-1]["challenge"])
        s2_blob = json.dumps(ctx_s2)
        self.assertIn("STEP2_UNIQUE_CLAIM_GAMMA", s2_blob)
        self.assertIn("STEP2_UNIQUE_REPLY_DELTA", s2_blob)
        self.assertNotIn("STEP1_UNIQUE_CLAIM_ALPHA", s2_blob)
        self.assertNotIn("STEP1_UNIQUE_REPLY_BETA", s2_blob)
        self.assertNotIn("Trying DONE early", s2_blob)
        self.assertNotIn("PHASE3_UNIQUE_REVIEW_OMEGA", s2_blob)

        ctx_s1 = watch.challenge.context_for(final_state, s1_turns[-1]["challenge"])
        s1_blob = json.dumps(ctx_s1)
        self.assertIn("STEP1_UNIQUE_CLAIM_ALPHA", s1_blob)
        self.assertNotIn("Trying DONE early", s1_blob)
        self.assertNotIn("STEP2_UNIQUE_CLAIM_GAMMA", s1_blob)

        # 4. Verify zero external URLs in Watch UI files
        for fname in ("index.html", "glass.css"):
            raw_ui = (ROOT / "skills/council/scripts/watch" / fname).read_text(encoding="utf-8")
            self.assertNotIn("http://", raw_ui, fname)
            self.assertNotIn("https://", raw_ui, fname)


class DialogueRegressionTests(DialogueCase):
    def test_resume_phase_done_refused_cleanly(self):
        room_dir = self.home / "rooms" / "done-room"
        room_dir.mkdir(parents=True)
        orig_state = {
            "version": 2, "workflow": "staged", "phase": "done", "status": "consensus",
            "room": "done-room", "workspace": ask.fwd(self.workspace), "seats": ["gemini", "codex"],
            "events": [], "handoffs": [], "turn_count": 4, "max_turns": 10,
        }
        (room_dir / "dialogue.json").write_text(json.dumps(orig_state), encoding="utf-8")
        code, stdout, _ = self.run_cli(["--resume", "done-room", "--message", "One more tweak", "--json"])
        res = json.loads(stdout.strip())
        self.assertEqual(code, 2)
        self.assertFalse(res["ok"])
        self.assertIn("already finished", res["error"])
        after = json.loads((room_dir / "dialogue.json").read_text(encoding="utf-8"))
        self.assertEqual((after["phase"], after["status"], after["events"]), ("done", "consensus", []))

    def test_phase1_reply_updated_handoff_not_overwritten_by_stale_plan(self):
        plan_with_stale_handoff = (
            "````council-file:COUNCIL_PLAN.md\n"
            "# Plan\n\n"
            "```council-handoff\n"
            + json.dumps([{"from": "gemini", "to": "codex", "title": "STALE_PLAN_STEP", "goal": "Old goal"}])
            + "\n```\n"
            "````"
        )
        updated_reply_handoff = (
            "```council-handoff\n"
            + json.dumps([{"from": "codex", "to": "claude", "title": "UPDATED_REPLY_STEP", "goal": "New goal"}])
            + "\n```"
        )

        def responder(*, peer_turn, **_):
            if peer_turn == 1:
                return f"Drafted plan.\n\n{plan_with_stale_handoff}\n\nSTATUS: CONTINUE"
            if peer_turn == 2:
                return f"Revising handoff order in reply.\n\n{updated_reply_handoff}\n\nSTATUS: DONE"
            return "LGTM\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workspace", str(self.workspace),
                "--room", "handoff-stick",
                "--task", "Keep reply handoff",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual((code, summary["status"]), (0, "awaiting_approval"))
        state = json.loads((self.home / "rooms" / "handoff-stick" / "dialogue.json").read_text(encoding="utf-8"))
        self.assertEqual(state["handoffs"][0]["title"], "UPDATED_REPLY_STEP")
        self.assertEqual((state["handoffs"][0]["from"], state["handoffs"][0]["to"]), ("codex", "claude"))

    def test_can_continue_false_resets_last_seen_seq_for_fresh_catchup(self):
        seen_briefs = {}

        def responder(*, seat, peer_turn, brief, **_):
            seen_briefs[peer_turn] = brief
            if peer_turn == 1:
                return {"ok": True, "answer": "TURN1_CONTEXT_MARKER\n\nSTATUS: CONTINUE", "can_continue": False}
            if peer_turn == 2:
                return "TURN2_CONTEXT_MARKER\n\nSTATUS: CONTINUE"
            if peer_turn == 3:
                return "TURN3_CONTEXT_MARKER\n\nSTATUS: CONTINUE"
            return "Caught up.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable",
                "--workspace", str(self.workspace),
                "--room", "fresh-catchup",
                "--task", "Recover lost session",
                "--max-turns", "6",
                "--json",
            ])
        summary = json.loads(stdout.strip())
        self.assertEqual(code, 0, summary)
        # Gemini Turn 4 ran as a fresh session after Turn 1 returned can_continue=False,
        # so it MUST receive Turn 1, Turn 2, and Turn 3 markers!
        self.assertIn("TURN1_CONTEXT_MARKER", seen_briefs[4])
        self.assertIn("TURN2_CONTEXT_MARKER", seen_briefs[4])
        self.assertIn("TURN3_CONTEXT_MARKER", seen_briefs[4])

    def test_phase3_cumulative_diff_excludes_plan_file_and_created_in_discuss(self):
        # Non-git workspace
        (self.workspace / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        initial_snap = dialogue.snapshot_workspace(self.workspace)
        room_dir = self.home / "rooms" / "excl-nongit"
        room_dir.mkdir(parents=True)
        dialogue.save_baseline_snapshot(room_dir, initial_snap)
        (self.workspace / "COUNCIL_PLAN.md").write_text("PLAN\n" * 3000, encoding="utf-8")
        (self.workspace / "NOTES.md").write_text("NOTE\n" * 2000, encoding="utf-8")
        (self.workspace / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
        st_nongit = {"plan_file": "COUNCIL_PLAN.md", "created_in_discuss": ["COUNCIL_PLAN.md", "NOTES.md"]}
        diff_ng = dialogue.compute_cumulative_diff(self.workspace, st_nongit, room_dir)
        self.assertIn("+VALUE = 999", diff_ng)
        self.assertNotIn("+++ b/COUNCIL_PLAN.md", diff_ng)
        self.assertNotIn("+++ b/NOTES.md", diff_ng)

        # Git workspace
        repo = self.root / "excl-git"
        init_git_repo(repo)
        (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "add app"], check=True, capture_output=True)
        base_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        (repo / "COUNCIL_PLAN.md").write_text("PLAN\n" * 3000, encoding="utf-8")
        (repo / "NOTES.md").write_text("NOTE\n" * 2000, encoding="utf-8")
        (repo / "app.py").write_text("VALUE = 777\n", encoding="utf-8")
        st_git = {"baseline_git_head": base_head, "plan_file": "COUNCIL_PLAN.md", "created_in_discuss": ["COUNCIL_PLAN.md", "NOTES.md"]}
        diff_g = dialogue.compute_cumulative_diff(repo, st_git, room_dir)
        self.assertIn("+VALUE = 777", diff_g)
        self.assertNotIn("+++ b/COUNCIL_PLAN.md", diff_g)
        self.assertNotIn("+++ b/NOTES.md", diff_g)
        self.assertNotIn("diff truncated", diff_g)

    def test_approve_routes_stale_awaiting_approval_inbox_notes_to_discuss(self):
        room_dir = self.home / "rooms" / "stale-inbox"
        step1_briefs = []

        def responder(*, peer_turn, brief, **_):
            header = brief.splitlines()[0]
            if "Phase 1: Group Discussion" in header:
                if peer_turn == 1:
                    return f"Plan.\n\n{PLAN_V1_WITH_CODE}\n\n{HANDOFF_ONE_STEP}\n\nSTATUS: DONE"
                return "Agree.\n\nSTATUS: DONE"
            if "Phase 2: 1v1 Handoff" in header:
                step1_briefs.append(brief)
                return "Implemented.\n\nSTATUS: DONE"
            return "Reviewed.\n\nSTATUS: DONE"

        _, fake_ask = self.make_fake_ask(responder)
        with patch.object(dialogue, "invoke_ask", side_effect=fake_ask):
            c1, out1, _ = self.run_cli([
                "--workspace", str(self.workspace), "--room", "stale-inbox", "--task", "Check note routing", "--json",
            ])
            self.assertEqual(json.loads(out1)["status"], "awaiting_approval")
            (room_dir / "inbox").mkdir(exist_ok=True)
            (room_dir / "inbox" / "001-phase1.md").write_text("STALE_PHASE1_NOTE_XYZ", encoding="utf-8")
            c2, out2, _ = self.run_cli(["--resume", "stale-inbox", "--approve", "--json"])
        self.assertEqual((c2, json.loads(out2)["status"]), (0, "consensus"))
        # Stale Phase 1 note MUST NOT leak into Phase 2 Step 1 DM briefs
        for b in step1_briefs:
            self.assertNotIn("STALE_PHASE1_NOTE_XYZ", b)
        state = json.loads((room_dir / "dialogue.json").read_text(encoding="utf-8"))
        archived = [e for e in state["events"] if e["type"] == "human_note" and "STALE_PHASE1_NOTE_XYZ" in e.get("text", "")]
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0]["channel"], "group:discuss")
        sys_notices = [e for e in state["events"] if e["type"] == "system" and "Archived 1 pending Phase 1" in e.get("text", "")]
        self.assertEqual(len(sys_notices), 1)

    def test_canonical_workspace_lock_blocks_second_room_on_same_workspace(self):
        room_a = self.home / "rooms" / "room-a"
        room_b = self.home / "rooms" / "room-b"
        locks_a = dialogue.acquire_workspace_locks(room_a, self.workspace)
        try:
            with self.assertRaisesRegex(dialogue.DialogueError, "already using workspace"):
                dialogue.acquire_workspace_locks(room_b, self.workspace)
            # Failed lock acquisition on room_b must not leave room_b/workspace.lock behind.
            self.assertFalse((room_b / "workspace.lock").exists())
        finally:
            dialogue.release_workspace_lock(locks_a)
        locks_b = dialogue.acquire_workspace_locks(room_b, self.workspace)
        dialogue.release_workspace_lock(locks_b)
        self.assertFalse(dialogue.canonical_workspace_lock_path(self.workspace).exists())

    def test_turn_event_persists_usage_metadata(self):
        usage = {"input_tokens": 120, "output_tokens": 45, "credits": 0.42}

        def responder(**_):
            return {"ok": True, "answer": "Done.\n\nSTATUS: DONE", "usage": usage}

        # Extend fake_ask wrapper to pass usage through
        _, base_fake = self.make_fake_ask(responder)

        def fake_with_usage(argv, env=None):
            res = base_fake(argv, env=env)
            res["usage"] = usage
            return res

        with patch.object(dialogue, "invoke_ask", side_effect=fake_with_usage):
            code, stdout, _ = self.run_cli([
                "--workflow", "roundtable", "--workspace", str(self.workspace),
                "--room", "usage-room", "--task", "Track usage", "--json",
            ])
        self.assertEqual(code, 0, stdout)
        state = json.loads((self.home / "rooms" / "usage-room" / "dialogue.json").read_text(encoding="utf-8"))
        turn_ev = [e for e in state["events"] if e["type"] == "turn"][0]
        self.assertEqual(turn_ev["usage"], usage)

    def test_build_step_summary_walks_back_past_short_confirmation(self):
        state = {
            "events": [
                {"type": "turn", "channel": "dm:step-1:gemini-codex", "seat": "gemini", "peer_turn": 1, "ok": True,
                 "text": "Implemented retry backoff in client.py and added 4 passing tests.\n\nSTATUS: CONTINUE"},
                {"type": "turn", "channel": "dm:step-1:gemini-codex", "seat": "codex", "peer_turn": 2, "ok": True,
                 "text": "Reviewed client.py edge cases and verified timeout cap.\n\nSTATUS: CONTINUE"},
                {"type": "turn", "channel": "dm:step-1:gemini-codex", "seat": "gemini", "peer_turn": 3, "ok": True,
                 "text": "LGTM\n\nSTATUS: DONE"},
                {"type": "turn", "channel": "dm:step-1:gemini-codex", "seat": "codex", "peer_turn": 4, "ok": True,
                 "text": "Agreed.\n\nSTATUS: DONE"},
            ]
        }
        step = {"channel": "dm:step-1:gemini-codex", "pair": ["gemini", "codex"]}
        summary = dialogue.build_step_summary(state, step)
        self.assertIn("Implemented retry backoff", summary)
        self.assertIn("Reviewed client.py edge cases", summary)
        self.assertNotIn("LGTM", summary)

    def test_invoke_ask_timeout_run_git_timeout_and_codex_project_config_preflight(self):
        # 1. Outer timeout in invoke_ask kills hanging child
        slow_script = self.root / "slow_ask.py"
        slow_script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        with patch.object(dialogue, "ASK_SCRIPT", slow_script), \
             patch.object(dialogue, "_extract_outer_timeout", return_value=1):
            res = dialogue.invoke_ask(["--timeout", "1"])
        self.assertFalse(res["ok"])
        self.assertIn("timed out", res["error"])
        # 2. run_git enforces timeout
        with patch.object(dialogue.subprocess, "run", side_effect=subprocess.TimeoutExpired(["git"], 1)):
            with self.assertRaisesRegex(dialogue.DialogueError, "timed out"):
                dialogue.run_git(self.workspace, "status", timeout=1)
        # 3. codex_project_config preflight fails fast before Turn 1
        cfg = self.workspace / ".codex" / "config.toml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('model = "x"\n', encoding="utf-8")
        calls, noop = self.make_fake_ask(lambda **_: "STATUS: DONE")
        with patch.object(dialogue, "invoke_ask", side_effect=noop):
            code, stdout, _ = self.run_cli([
                "--workspace", str(self.workspace), "--room", "codex-cfg", "--task", "Should fail preflight", "--json",
            ])
        self.assertEqual(code, 2)
        self.assertIn(".codex/config.toml", json.loads(stdout)["error"])
        self.assertEqual(calls, [])

    def test_parse_controls_trailing_remarks_and_code_block_guard(self):
        seats = ["gemini", "codex", "claude"]
        trailing = (
            "All work complete.\n\n"
            "STATUS: DONE\n"
            "Note: read-only mode.\n"
            "No files were modified.\n"
            "Let me know if you need anything else.\n"
        )
        self.assertEqual(dialogue.parse_controls(trailing, seats), ("DONE", None))
        code_example = (
            "Use this format:\n"
            "```\n"
            "STATUS: DONE\n"
            "```\n"
            "Still reviewing edge cases.\n"
        )
        self.assertEqual(dialogue.parse_controls(code_example, seats), ("CONTINUE", None))
        heading_guard = (
            "STATUS: DONE\n"
            "# Next Section\n"
            "Line 1\nLine 2\nLine 3\n"
        )
        self.assertEqual(dialogue.parse_controls(heading_guard, seats), ("CONTINUE", None))
        bullet_explain = (
            "Options:\n"
            "- STATUS: DONE — when finished\n"
        )
        self.assertEqual(dialogue.parse_controls(bullet_explain, seats), ("CONTINUE", None))


if __name__ == "__main__":
    unittest.main()
