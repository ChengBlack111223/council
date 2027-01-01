#!/usr/bin/env python3
"""Council Live: one live chat room per task, in the browser.

    python watch.py [--root FOLDER] [--port N] [--no-open]

A room is every conversation the host has with its guests about one task (`ask.py --room`),
plus the host's own messages (`ask.py --say`) and the notes the user leaves from this page.
The page shows them as one timeline: the host asks, a guest works and answers, the host turns
to the next guest, the host gives its verdict.

The viewer serves on 127.0.0.1 only. A user can leave notes, stop active rounds or explicitly
invite one fresh reviewer to check a quoted message. Watching and replay never call a model.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import challenge  # noqa: E402
import runner as plan_runner  # noqa: E402

TOKEN = secrets.token_urlsafe(24)
ROOT = Path.home() / ".council" / "rooms"
APP_MODE = False
WINDOWS_CLAUDE_LOGIN = None  # no session override: the probe and standalone Ask use the saved choice
MAX_TEXT = 400_000          # the most of one brief or answer sent to the page
MAX_STEPS = 400             # the most activity lines kept per round
_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
_API_MOD = None
_API_CTX = None
_API_LOCK = threading.Lock()


def read_text(path, limit=MAX_TEXT):
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return text if len(text) <= limit else text[:limit] + "\n\n[cut here: the file is longer]"


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def inside(path, root):
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def is_run(folder):
    return (folder / "watch.json").is_file() or (folder / "meta.json").is_file() or (folder / "r1-brief.md").is_file()


def room_folder(room_id):
    """The room folder for an id from the page, or None. Never anything outside the root."""
    if not room_id or "\x00" in room_id:
        return None
    path = ROOT / room_id
    if not inside(path, ROOT) or not path.is_dir():
        return None
    path = path.resolve()
    return path if (path / "room.json").is_file() or is_run(path) else None


def room_runs(folder):
    """The conversations in a room. A run folder on its own counts as a room of one."""
    if is_run(folder):
        return [folder]
    runs = []
    try:
        entries = sorted((folder / "runs").glob("*.txt"))
    except OSError:
        entries = []
    for entry in entries:
        text = (read_text(entry, 2000) or "").strip()
        if not text or "\x00" in text:
            continue
        run = Path(text)
        if run.is_dir() and is_run(run):
            runs.append(run)
    return runs


def find_rooms():
    """Rooms under the root, up to three levels down."""
    found = []
    if not ROOT.is_dir():
        return found
    stack = [(ROOT, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        names = {e.name for e in entries}
        if "watch.json" in names or "room.json" in names or "meta.json" in names or "r1-brief.md" in names:
            found.append(Path(folder))
            continue
        if depth < 3:
            stack += [(Path(e.path), depth + 1) for e in entries
                      if e.is_dir(follow_symlinks=False) and e.name not in ("inbox", "runs", "__pycache__")]
    return found


def short(path_text, keep=3):
    parts = re.split(r"[\\/]+", str(path_text).strip())
    return "/".join(parts[-keep:]) if len(parts) > keep else "/".join(parts)


def clean_command(command):
    """Drop the shell wrapper Codex puts around a command, so the line shows what was run."""
    text = str(command)
    match = re.search(r'-Command\s+"?(.*?)"?\s*$', text, flags=re.S)
    if match and "powershell" in text.lower():
        text = match.group(1)
    match = re.match(r"""^(?:/bin/)?(?:ba|z)?sh\s+-l?c\s+['"](.*)['"]\s*$""", text, flags=re.S)
    if match:
        text = match.group(1)
    return text.replace('\\"', '"').strip()[:240]


def parse_events(path, seat):
    """Turn a guest CLI's event stream into plain activity lines the page can draw."""
    steps, order = {}, []

    def put(key, **values):
        if key not in steps:
            order.append(key)
            steps[key] = {}
        steps[key].update(values)

    try:
        handle = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return [], None
    model = None
    with handle:
        for line in handle:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if seat == "gemini":
                if event.get("event") == "init":
                    model = (event.get("init") or {}).get("model")
                step = event.get("step_update") or {}
                name = step.get("tool_name")
                if not name:
                    continue
                params = (step.get("tool_info") or {}).get("parameters") or {}
                target = params.get("Path") or params.get("CommandLine") or params.get("query") or \
                    params.get("TypeName") or ""
                kind = {"read_file": "read", "write_file": "write", "edit_file": "write",
                        "run_command": "cmd", "search_web": "web", "invoke_subagent": "agent"}.get(name, "tool")
                state = {"ACTIVE": "run", "DONE": "ok", "ERROR": "no"}.get(step.get("state"), "run")
                text = short(target) if kind in ("read", "write") else str(target)[:240]
                put(("g", step.get("step_index")), kind=kind, text=text or name, state=state, tool=name)
            elif seat == "codex":
                item = event.get("item") or {}
                kind, key = item.get("type"), ("c", item.get("id"))
                done = event.get("type") == "item.completed"
                if kind == "agent_message" and item.get("text"):
                    put(key, kind="say", text=item["text"][:1200], state="ok")
                elif kind == "command_execution":
                    code = item.get("exit_code")
                    put(key, kind="cmd", text=clean_command(item.get("command", "")),
                        state=("run" if not done else "ok" if code in (0, None) else "no"))
                elif kind == "file_change":
                    names = ", ".join(short(c.get("path", "")) for c in item.get("changes") or [])
                    put(key, kind="write", text=names, state="ok" if done else "run")
                elif kind in ("web_search", "mcp_tool_call"):
                    put(key, kind="web" if kind == "web_search" else "tool",
                        text=str(item.get("query") or item.get("tool") or kind)[:240], state="ok" if done else "run")
            elif seat in ("claude", "codebuddy"):
                etype = event.get("type")
                subtype = event.get("subtype")
                if etype == "system" and subtype == "init":
                    if event.get("model"):
                        model = event.get("model")
                elif etype == "system" and subtype == "usage_update":
                    meta_obj = event.get("_meta") or {}
                    if isinstance(meta_obj, dict):
                        ctx_used = meta_obj.get("codebuddy.ai/contextUsed")
                        session_cost = meta_obj.get("codebuddy.ai/sessionCost")
                        total_cost = session_cost.get("total") if isinstance(session_cost, dict) else None
                        credits = total_cost.get("credits") if isinstance(total_cost, dict) else None
                        parts = []
                        if ctx_used is not None:
                            parts.append(f"ctx {ctx_used}")
                        if credits is not None:
                            parts.append(f"{credits} credits")
                        if parts:
                            put(("u", seat), kind="usage", text=" · ".join(parts), state="ok")
                elif etype == "assistant":
                    content = (event.get("message") or {}).get("content") or []
                    if isinstance(content, list):
                        for idx, block in enumerate(content):
                            if not isinstance(block, dict):
                                continue
                            btype = block.get("type")
                            if btype == "thinking" and block.get("thinking"):
                                put(("th", len(order)), kind="think", text=str(block["thinking"])[:400], state="ok")
                            elif btype == "text" and block.get("text"):
                                put(("tx", len(order)), kind="say", text=str(block["text"])[:1200], state="ok")
                            elif btype == "tool_use":
                                name = str(block.get("name") or "tool")
                                inp = block.get("input") or {}
                                target = (inp.get("file_path") or inp.get("path") or inp.get("pattern")
                                          or inp.get("command") or inp.get("query") or inp.get("url") or "")
                                kind = {"Read": "read", "Glob": "read", "Grep": "read",
                                        "Write": "write", "Edit": "write", "NotebookEdit": "write",
                                        "Bash": "cmd", "PowerShell": "cmd",
                                        "WebSearch": "web", "WebFetch": "web"}.get(name, "tool")
                                text = short(target) if kind in ("read", "write") else str(target)[:240]
                                key = ("tu", block.get("id") or f"{len(order)}-{idx}")
                                put(key, kind=kind, text=text or name, state="ok", tool=name)
                elif etype == "user":
                    content = (event.get("message") or {}).get("content") or []
                    if isinstance(content, list):
                        for block in content:
                            if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
                                tu_id = block.get("tool_use_id")
                                if tu_id and ("tu", tu_id) in steps:
                                    steps[("tu", tu_id)]["state"] = "no"
                elif etype == "result" and not model:
                    mu = event.get("modelUsage")
                    if isinstance(mu, dict) and mu:
                        model = next(iter(mu.keys()))
    lines = [steps[k] for k in order][-MAX_STEPS:]
    return lines, model


def round_running(folder, filename="round.lock"):
    """Is the guest or its parent still alive? A stale lock alone does not count."""
    try:
        pid = int((folder / filename).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if pid <= 1:
        return False
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def formal_turn(folder, index, info):
    """Expose just the public question and the actual validated result of one Loop step."""
    result = read_json(folder / "result.json") or {}
    seat, mode, at = info["seat"], info["mode"], info["at"]
    status = {"completed": "done", "failed": "failed"}.get(result.get("status"))
    if not status:
        status = "running" if round_running(folder) else "pending"
    response = result.get("response") if status == "done" else None
    review = response if isinstance(response, dict) else {}
    steps, model = parse_events(folder / "stdout.txt", seat)
    observed = result.get("observed_models") or []
    question = info.get("message") or {"review": "Review the plan", "build": "Build the work order",
                                      "inspect": "Inspect the changes"}[mode]
    return seat, [
        {"type": "ask", "key": f"{index}-b", "at": at, "to": seat, "phase": mode,
         "text": question, "action": not info.get("message")},
        {"type": "turn", "key": f"{index}-a", "reply_to": f"{index}-b",
         "at": at + 0.001, "seat": seat, "phase": mode,
         "status": status, "started": at, "steps": steps, "error": result.get("error"),
         "seconds": result.get("elapsed_seconds"), "verdict": review.get("verdict"),
         "model": result.get("effective_model") or model or (observed[0] if observed else None),
         "answer": (response if isinstance(response, str) else review.get("summary", ""))[:MAX_TEXT],
         "review": review or None}]


def active_channel_info(dialogue):
    """Return channel metadata for the currently active phase or step of a dialogue."""
    if not isinstance(dialogue, dict):
        return None
    workflow = dialogue.get("workflow") or "roundtable"
    seats = list(dialogue.get("seats") or [])
    if workflow != "staged":
        return {"stage": "roundtable", "channel": "group", "channel_label": "Group Chat",
                "step_index": None, "pair": None, "visible_to": seats}
    phase = dialogue.get("phase") or "discuss"
    if phase in ("discuss", "awaiting_approval"):
        return {"stage": "discuss", "channel": "group:discuss", "channel_label": "Group Discussion",
                "step_index": None, "pair": None, "visible_to": seats}
    if phase == "handoff":
        handoffs = [h for h in (dialogue.get("handoffs") or []) if isinstance(h, dict)]
        idx = dialogue.get("current_handoff_index")
        if isinstance(idx, int) and 0 <= idx < len(handoffs):
            step = handoffs[idx]
            pair = step.get("pair") or ([step.get("from"), step.get("to")] if step.get("from") and step.get("to") else [])
            from_name = NAMES.get(pair[0], pair[0]) if len(pair) >= 1 else ""
            to_name = NAMES.get(pair[1], pair[1]) if len(pair) >= 2 else ""
            label = step.get("channel_label") or f"Step {step.get('index', idx + 1)} · {from_name} ↔ {to_name}"
            ch = step.get("channel") or f"dm:step-{step.get('index', idx + 1)}:{'-'.join(pair)}"
            return {"stage": "handoff", "channel": ch, "channel_label": label,
                    "step_index": step.get("index", idx + 1), "pair": pair, "visible_to": pair}
    return {"stage": "review", "channel": "group:review", "channel_label": "Final Group Review",
            "step_index": None, "pair": None, "visible_to": seats}


def apply_channel_fields(item, source):
    """Attach channel/stage metadata without colliding with Loop's `phase` key."""
    if not isinstance(source, dict):
        return item
    for key in ("stage", "channel", "channel_label", "step_index", "pair", "visible_to"):
        if source.get(key) is not None:
            item[key] = source[key]
    return item


def run_rounds(folder, index, peer_events=None, unique_seat_turns=None, active_turn=None, default_channel=None):
    """The rounds of one conversation as chat items: the host's brief, then the guest's turn."""
    formal = read_json(folder / "watch.json")
    if isinstance(formal, dict) and formal.get("mode") in ("review", "build", "inspect") and "at" in formal and "seat" in formal:
        return formal_turn(folder, index, formal)
    meta = read_json(folder / "meta.json") or {}
    seat = meta.get("seat") or "guest"
    done = meta.get("rounds") if isinstance(meta.get("rounds"), list) else []
    live = round_running(folder)
    finalizing = not live and round_running(folder, "host.pid")
    is_peer = bool(meta.get("peer_mode"))
    folder_key = folder.resolve().as_posix()
    peer_events = peer_events or {}
    unique_seat_turns = unique_seat_turns or {}
    items, number = [], 1
    while (folder / f"r{number}-brief.md").is_file():
        record = next((r for r in done if isinstance(r, dict) and r.get("round") == number), None) or {}
        brief = folder / f"r{number}-brief.md"
        started = mtime(brief)
        try:        # the record knows when the round ended and how long it took
            started = datetime.fromisoformat(record["when"]).timestamp() - float(record.get("seconds") or 0)
        except (KeyError, TypeError, ValueError):
            pass
        steps, model = parse_events(folder / f"r{number}-events.jsonl", seat)
        status = ("done" if record.get("ok") else "failed") if record else ("running" if live else "pending" if finalizing else "stopped")
        if is_peer:
            ev = peer_events.get((folder_key, number)) or {}
            if not ev and record.get("peer_turn") is not None:
                ev = unique_seat_turns.get((seat, record.get("peer_turn"))) or {}
            active_match = {}
            if not ev and status in ("running", "pending") and isinstance(active_turn, dict):
                active_dir = active_turn.get("run_dir")
                same_dir = False
                if active_dir:
                    try:
                        same_dir = Path(active_dir).resolve().as_posix() == folder_key
                    except OSError:
                        same_dir = False
                if same_dir or (not active_dir and active_turn.get("seat") == seat):
                    active_match = active_turn
            meta_src = ev or active_match or default_channel or {}
            turn_item = {
                "type": "turn", "key": f"{index}-a{number}", "reply_to": f"{index}-b{number}",
                "at": ev.get("at") or (started + 0.001), "seat": seat, "peer": True,
                "peer_turn": record.get("peer_turn") or ev.get("peer_turn") or active_match.get("peer_turn"),
                "status_tag": ev.get("status_tag"),
                "next_seat": ev.get("next_seat"),
                "files_changed": ev.get("files_changed"),
                "written_files": ev.get("written_files") if ev.get("written_files") is not None else [],
                "rejected_files": ev.get("rejected_files") if ev.get("rejected_files") is not None else [],
                "checkpoint": ev.get("checkpoint"),
                "run": index, "status": status, "steps": steps, "started": started,
                "answer": read_text(folder / f"r{number}-answer.md"),
                "verdict": record.get("verdict"), "seconds": record.get("seconds"),
                "error": record.get("error"), "warning": record.get("warning"), "usage": record.get("usage"),
                "model": record.get("model") or model or meta.get("model"),
            }
            if ev.get("seq") is not None:
                turn_item["seq"] = ev["seq"]
            apply_channel_fields(turn_item, meta_src)
            items.append(turn_item)
        else:
            items.append({"type": "ask", "key": f"{index}-b{number}", "at": started, "to": seat, "n": number,
                          "text": read_text(brief), "dialogue": meta.get("dialogue"), "mode": record.get("mode")})
            items.append({"type": "turn", "key": f"{index}-a{number}", "reply_to": f"{index}-b{number}",
                          "at": started + 0.001, "seat": seat,
                          "run": index, "status": status, "steps": steps, "started": started,
                          "answer": read_text(folder / f"r{number}-answer.md"),
                          "verdict": record.get("verdict"), "seconds": record.get("seconds"),
                          "error": record.get("error"), "warning": record.get("warning"), "usage": record.get("usage"),
                          "model": record.get("model") or model or meta.get("model")})
        number += 1
    return seat, items


NAMES = challenge.NAMES


def challenge_target(item, host):
    """Snapshot the speaker's words. Never include tool activity, errors or other messages."""
    guest = item["type"] == "turn"
    if guest and item["status"] != "done":
        return None
    if item["type"] not in ("ask", "host", "turn") or item.get("action"):
        return None
    words = challenge.public_text(item, challenge.FOCUS_CHARS)
    if not words:
        return None
    author = item.get("seat") if guest else host
    return {"key": item["key"], "speaker": NAMES.get(author, "Guest" if guest else "Host"),
            "role": "guest" if guest else "host", "quote": words}


def reviewer_for(state, target):
    """Prefer an unused family, then a fresh copy of someone other than the speaker."""
    config = plan_runner.load_config()
    saved = config.get("seats")
    allowed = saved if isinstance(saved, list) and saved else plan_runner.PROVIDERS
    checked = config.get("checked") or {}
    used = {state["host"], *state["seats"]}
    # An outside check never changes the original lineup.
    order = sorted(plan_runner.GUEST_PREFERENCE,
                   key=lambda p: (p in used, NAMES[p] == target["speaker"]))
    for seat in order:
        if seat not in allowed:
            continue
        last = checked.get(seat) if isinstance(checked, dict) else None
        if isinstance(last, dict) and last.get("works") is False:
            continue
        if WINDOWS_CLAUDE_LOGIN is not None and seat == "claude":
            status = plan_runner.probe_seat(seat, windows_claude_login=WINDOWS_CLAUDE_LOGIN)
        else:
            status = plan_runner.probe_seat(seat)
        if status["installed"] and status["signed_in"] is not False:
            return {"seat": seat, "fallback": seat in used}
    return None


def publish(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def ask_outside(job, request):
    """Run one isolated Ask. Never resume a participant or consume the host's inbox."""
    prompt = challenge.brief(request["context"], request["concern"])
    brief = job / "brief.md"
    brief.write_text(prompt, encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="council-check-") as empty:
        cmd = [sys.executable, str(Path(__file__).resolve().with_name("ask.py")), request["seat"],
               "--standalone", "--brief", str(brief), "--run-dir", str(job / "run"),
               "--cwd", empty, "--timeout", "240"]
        if WINDOWS_CLAUDE_LOGIN is not None and request["seat"] == "claude":
            cmd.append("--windows-claude-login" if WINDOWS_CLAUDE_LOGIN else "--no-windows-claude-login")
        proc = subprocess.run(cmd, cwd=empty, stdin=subprocess.DEVNULL, capture_output=True)
    result = json.loads(proc.stdout)
    if not result.get("ok") or proc.returncode:
        return {"error": (result.get("error") or "The reviewer could not answer.")[:600]}
    answer = read_text(job / "run" / "r1-answer.md", 6000)
    return challenge.parse_reply(answer) if answer and answer.strip() else {"error": "The reviewer returned no answer."}


def finish_challenge(job, request):
    try:
        outcome = ask_outside(job, request)
        if "answer" in outcome:
            # The host sees the response once at its next normal check-in. This is not a user directive.
            inbox = job.parent.parent / "inbox"
            inbox.mkdir(exist_ok=True)
            publish(inbox / (datetime.now().strftime("%Y%m%d-%H%M%S-%f-") + job.name + "-opinion.md"),
                    {"source": "council_challenge", "seat": request["seat"], "fallback": request["fallback"],
                     "target": request["target"], "concern": request["concern"], **outcome})
    except Exception as exc:
        outcome = {"error": f"Challenge failed: {str(exc)[:300]}"}
    publish(job / "result.json", outcome)


def challenge_jobs(folder):
    return [p.parent for p in (folder / "challenges").glob("*/request.json") if inside(p, folder)]


def challenge_items(job):
    request = read_json(job / "request.json")
    if not isinstance(request, dict) or request.get("seat") not in NAMES:
        return []
    result = read_json(job / "result.json") or {}
    at = mtime(job / "request.json")
    active = round_running(job, "watch.pid") or round_running(job / "run")
    status = "done" if result.get("answer") else "failed" if result else "running" if active else "stopped"
    invite = {"type": "note", "at": at, "key": job.name + "-invite", "target": request["target"],
              "text": request["concern"], "invited": request["seat"], "fallback": request["fallback"]}
    reply = {"type": "turn", "at": at + 0.001, "key": job.name + "-check", "seat": request["seat"],
             "outside": True, "fallback": request["fallback"], "status": status, **result}
    apply_channel_fields(invite, request)
    apply_channel_fields(reply, request)
    return [invite, reply]


# Bind the provider and exact preview to one confirmation. Later turns cannot enter the call.
offers = {}
offer_lock = threading.Lock()


def offer_challenge(folder, target, route, context, channel_meta=None):
    token = secrets.token_hex(16)
    now = time.monotonic()
    payload = {**route, "context": context}
    apply_channel_fields(payload, channel_meta)
    with offer_lock:
        for key in [k for k, entry in offers.items() if entry[0] < now]:
            del offers[key]
        offers[token] = (now + 300, folder, target, payload)
    return token


def start_challenge(folder, target, token, concern):
    with offer_lock:
        offer = offers.pop(token, None)
        if not offer or offer[0] < time.monotonic() or offer[1:3] != (folder, target):
            return False
        job = folder / "challenges" / secrets.token_hex(12)
        if not inside(job, folder):
            return False
        job.mkdir(parents=True)
        request = {**offer[3], "target": target, "concern": concern}
        (job / "watch.pid").write_text(str(os.getpid()), encoding="utf-8")
        publish(job / "request.json", request)
        threading.Thread(target=finish_challenge, args=(job, request), daemon=False).start()
    return True


def build_channels(dialogue, items, active_turn, active_ch):
    """Build ordered unique channel descriptors for the Watch UI tab bar."""
    workflow = dialogue.get("workflow") or "roundtable"
    phase = dialogue.get("phase") or ("discuss" if workflow == "staged" else "roundtable")
    status = dialogue.get("status")
    active_id = (active_turn.get("channel") if isinstance(active_turn, dict) and status == "running" else None) \
        or (active_ch.get("channel") if active_ch else None)
    ordered = []
    by_id = {}

    def ensure(ch_id, label, stage, pair=None, step_status=None, step_index=None):
        if not ch_id:
            return
        if ch_id not in by_id:
            entry = {
                "id": ch_id,
                "label": label or ch_id,
                "stage": stage or "roundtable",
                "count": 0,
                "active": ch_id == active_id,
                "pair": list(pair) if pair else None,
                "status": step_status,
                "step_index": step_index,
            }
            by_id[ch_id] = entry
            ordered.append(entry)
        else:
            existing = by_id[ch_id]
            if label and existing["label"] == existing["id"]:
                existing["label"] = label
            if pair and not existing["pair"]:
                existing["pair"] = list(pair)
            if step_status and not existing["status"]:
                existing["status"] = step_status
            if step_index is not None and existing["step_index"] is None:
                existing["step_index"] = step_index

    if workflow == "staged":
        discuss_status = "done" if phase in ("handoff", "review", "done") else (
            "awaiting_approval" if phase == "awaiting_approval" else status)
        ensure("group:discuss", "Group Discussion", "discuss", step_status=discuss_status)
        for step in dialogue.get("handoffs") or []:
            if not isinstance(step, dict):
                continue
            pair = step.get("pair") or ([step.get("from"), step.get("to")] if step.get("from") and step.get("to") else [])
            from_name = NAMES.get(pair[0], pair[0]) if len(pair) >= 1 else ""
            to_name = NAMES.get(pair[1], pair[1]) if len(pair) >= 2 else ""
            label = step.get("channel_label") or f"Step {step.get('index', '')} · {from_name} ↔ {to_name}"
            ch_id = step.get("channel") or f"dm:step-{step.get('index', 1)}:{'-'.join(pair)}"
            ensure(ch_id, label, "handoff", pair=pair, step_status=step.get("status"), step_index=step.get("index"))
        if phase in ("review", "done") or any(i.get("channel") == "group:review" for i in items):
            review_status = "done" if phase == "done" and status == "consensus" else (
                status if phase == "review" else None)
            ensure("group:review", "Final Group Review", "review", step_status=review_status)
    else:
        ensure("group", "Group Chat", "roundtable", step_status=status)

    for item in items:
        if item.get("type") == "task":
            continue
        ch_id = item.get("channel")
        if ch_id:
            ensure(ch_id, item.get("channel_label"), item.get("stage"),
                   pair=item.get("pair"), step_index=item.get("step_index"))
            by_id[ch_id]["count"] += 1
    return ordered


def room_state(folder):
    about = read_json(folder / "room.json") or {}
    dialogue = read_json(folder / "dialogue.json")
    is_peer = isinstance(dialogue, dict) or about.get("mode") == "peer"
    workflow = (dialogue.get("workflow") or "roundtable") if isinstance(dialogue, dict) else None
    phase = (dialogue.get("phase") or ("discuss" if workflow == "staged" else "roundtable")) if isinstance(dialogue, dict) else None
    active_turn = dialogue.get("active_turn") if isinstance(dialogue, dict) and isinstance(dialogue.get("active_turn"), dict) else None
    dialogue_live = isinstance(dialogue, dict) and round_running(folder, "workspace.lock")
    effective_active = active_turn if (dialogue_live and dialogue.get("status") == "running") else None
    active_ch = active_channel_info(dialogue) if isinstance(dialogue, dict) else None
    default_ch = {"stage": "roundtable", "channel": "group", "channel_label": "Group Chat",
                  "visible_to": list(dialogue.get("seats") or [])} if isinstance(dialogue, dict) and workflow != "staged" else active_ch

    peer_events = {}
    seat_turn_counts = {}
    seat_turn_events = {}
    human_by_file = {}
    human_by_text = {}
    system_events = []
    human_events = []
    if isinstance(dialogue, dict):
        for ev in dialogue.get("events") or []:
            if not isinstance(ev, dict):
                continue
            ev_type = ev.get("type")
            if ev_type == "turn":
                if ev.get("run_dir") and ev.get("round") is not None:
                    try:
                        peer_events[(Path(ev["run_dir"]).resolve().as_posix(), ev["round"])] = ev
                    except OSError:
                        pass
                if ev.get("seat") and ev.get("peer_turn") is not None:
                    key = (ev["seat"], ev["peer_turn"])
                    seat_turn_counts[key] = seat_turn_counts.get(key, 0) + 1
                    seat_turn_events[key] = ev
            elif ev_type == "human_note":
                human_events.append(ev)
                if ev.get("source_file"):
                    human_by_file[ev["source_file"]] = ev
                # Only allow text-matching fallback when source_file isn't explicitly null (--message CLI note).
                if "source_file" not in ev or ev.get("source_file"):
                    norm = str(ev.get("text") or "").strip()
                    if norm:
                        human_by_text.setdefault(norm, []).append(ev)
            elif ev_type == "system":
                system_events.append(ev)
    unique_seat_turns = {k: v for k, v in seat_turn_events.items() if seat_turn_counts.get(k) == 1}

    items, seats = [], []
    if isinstance(dialogue, dict):
        for s in dialogue.get("seats") or []:
            if s not in seats:
                seats.append(s)
        handoff_list = [h for h in (dialogue.get("handoffs") or []) if isinstance(h, dict)]
        items.append({
            "type": "task", "key": "peer-task", "at": 0,
            "text": dialogue.get("task", ""),
            "workspace": dialogue.get("workspace"),
            "mode": dialogue.get("mode"),
            "workflow": workflow,
            "phase": phase,
            "plan_file": dialogue.get("plan_file") or "COUNCIL_PLAN.md",
            "plan_sha256": dialogue.get("plan_sha256"),
            "created_in_discuss": dialogue.get("created_in_discuss") or [],
            "handoffs": [
                {"index": h.get("index"), "channel": h.get("channel"), "channel_label": h.get("channel_label"),
                 "from": h.get("from"), "to": h.get("to"), "pair": h.get("pair"),
                 "title": h.get("title") or "", "status": h.get("status") or "pending",
                 "turn_count": h.get("turn_count", 0),
                 "max_turns": h.get("max_turns", dialogue.get("handoff_max_turns", 6))}
                for h in handoff_list
            ],
            "seats": dialogue.get("seats") or [],
            "status": dialogue.get("status"),
            "turn_count": dialogue.get("turn_count", 0),
            "max_turns": dialogue.get("max_turns", 0),
        })
    for run in room_runs(folder):
        # New runs may sort before existing ones. Keep keys stable for open details and animations.
        seat, rounds = run_rounds(
            run,
            hashlib.sha256(str(run).encode()).hexdigest()[:16],
            peer_events=peer_events,
            unique_seat_turns=unique_seat_turns,
            active_turn=effective_active,
            default_channel=default_ch,
        )
        items += rounds
        if rounds and seat not in seats:
            seats.append(seat)

    # Synthesize a live bubble only when workspace.lock confirms dialogue.py is alive,
    # so a crashed dialogue.py never leaves a ghost Live state.
    if isinstance(dialogue, dict) and effective_active and effective_active.get("seat"):
        a_seat = effective_active["seat"]
        a_ch = effective_active.get("channel")
        a_turn = effective_active.get("peer_turn")
        a_dir = effective_active.get("run_dir")
        a_dir_norm = None
        if a_dir:
            try:
                a_dir_norm = Path(a_dir).resolve().as_posix()
            except OSError:
                a_dir_norm = None
        matched = False
        for it in items:
            if it.get("type") != "turn":
                continue
            if it.get("status") in ("running", "pending") and it.get("seat") == a_seat and (not a_ch or it.get("channel") == a_ch):
                matched = True
                break
            if a_turn is not None and it.get("seat") == a_seat and it.get("peer_turn") == a_turn and it.get("channel") == a_ch:
                matched = True
                break
        if not matched:
            synth = {
                "type": "turn",
                "key": f"active-{a_seat}-{a_ch or 'g'}-{a_turn or 0}",
                "at": time.time(),
                "seat": a_seat,
                "peer": True,
                "peer_turn": a_turn,
                "status": "running",
                "steps": [],
                "started": time.time(),
                "answer": "",
                "run_dir": a_dir_norm,
            }
            apply_channel_fields(synth, effective_active)
            items.append(synth)
            if a_seat not in seats:
                seats.append(a_seat)

    if not is_run(folder):
        for message in folder.glob("host-*.md"):
            items.append({"type": "host", "key": message.name, "at": mtime(message), "text": read_text(message)})
    for item in items:
        target = challenge_target(item, about.get("host"))
        if target:
            item["challenge"] = target
    for job in challenge_jobs(folder):
        items.extend(challenge_items(job))

    matched_human_seqs = set()
    for seen, notes in ((False, folder / "inbox"), (True, folder / "inbox" / "seen")):
        if notes.is_dir():
            for note in notes.glob("*.md"):
                if note.name.endswith("-opinion.md"):
                    continue  # already rendered as its own reply
                note_text = read_text(note, 20_000)
                entry = {"type": "note", "key": note.name, "at": mtime(note), "seen": seen,
                         "text": note_text}
                if note.name.endswith("-challenge.md"):
                    payload = read_json(note)
                    if isinstance(payload, dict) and isinstance(payload.get("target"), dict):
                        entry.update(target=payload["target"], text=payload.get("concern") or "")
                elif isinstance(dialogue, dict):
                    if seen:
                        matched_ev = human_by_file.get(note.name)
                        if not matched_ev and note_text is not None:
                            bucket = human_by_text.get(note_text.strip()) or []
                            while bucket:
                                candidate = bucket.pop(0)
                                cand_seq = candidate.get("seq")
                                if cand_seq is None or cand_seq not in matched_human_seqs:
                                    matched_ev = candidate
                                    break
                        if matched_ev:
                            if matched_ev.get("seq") is not None:
                                matched_human_seqs.add(matched_ev["seq"])
                                entry["seq"] = matched_ev["seq"]
                            if matched_ev.get("at"):
                                entry["at"] = matched_ev["at"]
                            apply_channel_fields(entry, matched_ev)
                        elif default_ch:
                            apply_channel_fields(entry, default_ch)
                    elif active_ch:
                        apply_channel_fields(entry, active_ch)
                items.append(entry)

    # Surface --message human notes (source_file is null) and any unmatched human_note events.
    for idx, ev in enumerate(human_events):
        seq = ev.get("seq")
        if seq is not None and seq in matched_human_seqs:
            continue
        if ev.get("source_file") and ev["source_file"] in {i.get("key") for i in items if i.get("type") == "note"}:
            continue
        note_item = {
            "type": "note",
            "key": f"human-{seq if seq is not None else idx}",
            "at": ev.get("at") or 0,
            "seen": True,
            "text": ev.get("text") or "",
            "source": "message" if not ev.get("source_file") else "inbox",
        }
        if seq is not None:
            note_item["seq"] = seq
        apply_channel_fields(note_item, ev)
        items.append(note_item)

    # Render system notices from dialogue.json["events"].
    for idx, ev in enumerate(system_events):
        seq = ev.get("seq")
        sys_item = {
            "type": "system",
            "key": f"sys-{seq if seq is not None else idx}",
            "at": ev.get("at") or 0,
            "text": ev.get("text") or ev.get("message") or "",
            "kind": ev.get("kind") or "notice",
        }
        if seq is not None:
            sys_item["seq"] = seq
        apply_channel_fields(sys_item, ev)
        items.append(sys_item)

    if is_peer:
        def peer_sort_key(item):
            if item.get("type") == "task":
                return (0, 0, 0, 0)
            if item.get("seq") is not None:
                return (1, int(item["seq"]), 0, item.get("peer_turn") or 0)
            return (2, 0, item.get("at") or 0, item.get("peer_turn") or 0)
        items.sort(key=peer_sort_key)
    else:
        items.sort(key=lambda item: (item.get("at") or 0,
                                     0 if item.get("seq") is not None else 1,
                                     item.get("seq") or 0,
                                     item.get("peer_turn") or 0))
    working = [i["seat"] for i in items if i["type"] == "turn" and i["status"] == "running"]
    out = {"name": about.get("name") or folder.name, "host": about.get("host"), "seats": seats,
           "items": items, "working": working}
    if is_peer:
        out["peer"] = True
    if isinstance(dialogue, dict):
        review_state = dialogue.get("review_state") if isinstance(dialogue.get("review_state"), dict) else {}
        handoffs_summary = []
        for step in dialogue.get("handoffs") or []:
            if not isinstance(step, dict):
                continue
            pair = step.get("pair") or ([step.get("from"), step.get("to")] if step.get("from") and step.get("to") else [])
            handoffs_summary.append({
                "index": step.get("index"),
                "channel": step.get("channel"),
                "channel_label": step.get("channel_label"),
                "from": step.get("from"),
                "to": step.get("to"),
                "pair": list(pair),
                "title": step.get("title") or "",
                "goal": step.get("goal") or "",
                "deliverables": step.get("deliverables") or [],
                "acceptance": step.get("acceptance") or "",
                "status": step.get("status") or "pending",
                "turn_count": step.get("turn_count", 0),
                "max_turns": step.get("max_turns", dialogue.get("handoff_max_turns", 6)),
                "summary": step.get("summary"),
                "checkpoints": step.get("checkpoints") or [],
                "files_changed_cumulative": step.get("files_changed_cumulative") or [],
            })
        out["dialogue"] = {
            "room": dialogue.get("room") or folder.name,
            "mode": dialogue.get("mode"),
            "workspace": dialogue.get("workspace"),
            "seats": dialogue.get("seats") or [],
            "status": dialogue.get("status"),
            "stop_reason": dialogue.get("stop_reason"),
            "turn_count": dialogue.get("turn_count", 0),
            "max_turns": dialogue.get("max_turns", 0),
            "workflow": workflow,
            "phase": phase,
            "plan_file": dialogue.get("plan_file") or "COUNCIL_PLAN.md",
            "plan_sha256": dialogue.get("plan_sha256"),
            "created_in_discuss": dialogue.get("created_in_discuss") or [],
            "discuss_turn_count": dialogue.get("discuss_turn_count", 0),
            "discuss_max_turns": dialogue.get("discuss_max_turns", 9),
            "current_handoff_index": dialogue.get("current_handoff_index", 0),
            "handoffs": handoffs_summary,
            "handoffs_locked": bool(dialogue.get("handoffs_locked")),
            "auto_handoff": bool(dialogue.get("auto_handoff")),
            "review_turn_count": review_state.get("turn_count", 0),
            "review_max_turns": review_state.get("max_turns", dialogue.get("review_max_turns", 6)),
            "active_turn": effective_active,
            "channels": build_channels(dialogue, items, effective_active, active_ch),
        }
    return out


def stamp(folder):
    """A cheap fingerprint of a room, so the page only redraws when something changed."""
    total, live = 0, "L" if round_running(folder, "workspace.lock") else "0"
    places = [folder, folder / "inbox", folder / "inbox" / "seen", folder / "runs"]
    for job in challenge_jobs(folder):
        places.append(job)
        live += "1" if round_running(job, "watch.pid") else "0"
    for run in room_runs(folder):
        if run != folder:
            places.append(run)
        live += "1" if round_running(run) else "2" if round_running(run, "host.pid") else "0"
    for place in places:
        try:
            for entry in os.scandir(place):
                if entry.is_file():
                    info = entry.stat()
                    total += int(info.st_mtime * 1000) + info.st_size
        except OSError:
            pass
    # Moving a note to seen/ preserves its timestamp and size.
    return f"{total}-{live}-{len(list((folder / 'inbox').glob('*.md')))}"


def room_summary(folder):
    about = read_json(folder / "room.json") or {}
    dialogue = read_json(folder / "dialogue.json")
    runs = room_runs(folder)
    seats, working, changed, title, verdict = [], [], mtime(folder), "", None
    if isinstance(dialogue, dict):
        for s in dialogue.get("seats") or []:
            if s not in seats:
                seats.append(s)
        task_lines = [l.strip("# ").strip() for l in str(dialogue.get("task") or "").splitlines() if l.strip()]
        if task_lines:
            title = task_lines[0]
        changed = max(changed, mtime(folder / "dialogue.json"))
    for run in runs:
        meta = read_json(run / "watch.json") or read_json(run / "meta.json") or {}
        seat = meta.get("seat") or "guest"
        if seat not in seats:
            seats.append(seat)
        if round_running(run):
            working.append(seat)
        try:
            changed = max([changed] + [e.stat().st_mtime for e in os.scandir(run)])
        except OSError:
            pass
        done = meta.get("rounds") if isinstance(meta.get("rounds"), list) else []
        if done and isinstance(done[-1], dict) and done[-1].get("verdict"):
            verdict = done[-1]["verdict"]
    if not title and runs:
        first = (read_text(runs[0] / "r1-brief.md", 600) or "").strip().splitlines()
        title = next((l.strip("# ").strip() for l in first if l.strip()), "")
    for job in challenge_jobs(folder):
        for item in challenge_items(job):
            changed = max(changed, item["at"], mtime(job / "result.json"))
            if item.get("status") == "running":
                working.append(item["seat"])
    for extra in list(folder.glob("host-*.md")) + list((folder / "inbox").glob("*.md")):
        changed = max(changed, mtime(extra))
    out_summary = {"id": folder.resolve().relative_to(ROOT.resolve()).as_posix() or ".", "name": about.get("name") or folder.name,
                   "title": title[:110], "seats": seats, "host": about.get("host"), "working": working,
                   "verdict": verdict, "changed": changed}
    if isinstance(dialogue, dict):
        out_summary["workflow"] = dialogue.get("workflow") or "roundtable"
        out_summary["phase"] = dialogue.get("phase")
        out_summary["status"] = dialogue.get("status")
    return out_summary


def stop_rounds(folder):
    """Stop every round that is running in the room. Returns how many were stopped, and any trouble."""
    dialogue = read_json(folder / "dialogue.json")
    about = read_json(folder / "room.json") or {}
    is_peer = isinstance(dialogue, dict) or about.get("mode") == "peer"
    dialogue_live = isinstance(dialogue, dict) and round_running(folder, "workspace.lock")
    flag_written = False
    if is_peer and dialogue_live:
        try:
            (folder / "stop.flag").write_text("stopped\n", encoding="utf-8")
            flag_written = dialogue.get("status") == "running" or bool(dialogue.get("active_turn"))
        except OSError:
            pass
    stopped, trouble = 0, []
    for run in room_runs(folder) + [job / "run" for job in challenge_jobs(folder)]:
        if not round_running(run):
            continue
        try:
            pid = int((run / "round.lock").read_text(encoding="utf-8").strip())
            if os.name == "nt":
                done = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20, **_NO_WINDOW)
                if done.returncode != 0:
                    trouble.append((done.stderr or done.stdout).decode("utf-8", "replace").strip()[:200])
                    continue
            else:
                if os.getpgid(pid) != pid:
                    trouble.append("Cannot stop a process in a shared process group.")
                    continue
                os.killpg(pid, 15)
            stopped += 1
        except (OSError, ValueError, subprocess.SubprocessError) as problem:
            trouble.append(str(problem)[:200])
    if stopped == 0 and flag_written:
        stopped = 1
    return stopped, "; ".join(trouble)


def _get_council_api():
    """Lazily import council_server.api and create a shared ServerContext when available."""
    global _API_MOD, _API_CTX
    with _API_LOCK:
        if _API_MOD is not None:
            return _API_MOD, _API_CTX
        try:
            import council_server.api as api_mod
        except Exception:
            return None, None
        ctx = None
        if hasattr(api_mod, "build_context"):
            try:
                ctx = api_mod.build_context(
                    rooms_root=ROOT,
                    token=TOKEN,
                    dist_dir=UI / "dist",
                )
            except Exception:
                ctx = None
        _API_MOD = api_mod
        _API_CTX = ctx
        return _API_MOD, _API_CTX


def _try_delegate_v2(handler, method, path, query, raw_body=None):
    """Delegate /api/v2/*, /app/* (and / under --app) to council_server.api when importable."""
    api_mod, ctx = _get_council_api()
    if api_mod is None or ctx is None:
        return False
    if raw_body is None and hasattr(api_mod, "mount_handler"):
        if api_mod.mount_handler(handler, ctx, serve_spa_root=(APP_MODE and path == "/")):
            return True
    if hasattr(api_mod, "dispatch_request"):
        result = api_mod.dispatch_request(method, path, query, handler.headers, raw_body, ctx)
        if result is None:
            return False
        if isinstance(result, tuple) and len(result) == 3:
            status, ctype, body = result
            data = body if isinstance(body, (bytes, bytearray)) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            handler.send_response(status)
            handler.send_header("Content-Type", ctype if isinstance(ctype, str) else "application/json; charset=utf-8")
            handler.send_header("Content-Length", str(len(data)))
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.end_headers()
            handler.wfile.write(data)
            return True
    return False


class Handler(BaseHTTPRequestHandler):
    server_version = "CouncilLive"

    def log_message(self, *_):
        pass

    def local(self):
        raw = (self.headers.get("Host") or "").strip()
        if not raw:
            return False
        if raw == "::1":
            return True
        try:
            hostname = urlsplit(f"//{raw}").hostname
        except ValueError:
            return False
        return bool(hostname and hostname.lower() in ("127.0.0.1", "localhost", "::1"))

    def _read_body(self):
        try:
            length = max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            length = 0
        return self.rfile.read(min(length, 2_000_000))

    def _wants_v2(self, path):
        if path.startswith("/api/v2/") or path == "/api/v2" or path == "/app" or path.startswith("/app/"):
            return True
        if APP_MODE and path == "/":
            return True
        return False

    def send(self, code, body, kind="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; connect-src 'self'; font-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.local():
            return self.send(403, {"error": "local only"})
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if self._wants_v2(url.path):
            if _try_delegate_v2(self, "GET", url.path, query):
                return
            if url.path != "/":
                return self.send(503, {"error": "council_server.api not available"})
        if url.path == "/":
            return self.send(200, PAGE.replace("__TOKEN__", TOKEN)
                             .encode("utf-8"), "text/html; charset=utf-8")
        if url.path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if url.path in ("/sky.png", "/dither.png"):
            return self.send(200, (UI / url.path[1:]).read_bytes(), "image/png")
        if url.path in ("/mono.woff2", "/hanken400.woff2", "/hanken600.woff2", "/hanken800.woff2"):
            return self.send(200, (UI / url.path[1:]).read_bytes(), "font/woff2")
        if url.path == "/api/rooms":
            rooms = sorted((room_summary(f) for f in find_rooms()), key=lambda r: -r["changed"])
            return self.send(200, {"rooms": rooms[:200]})
        if url.path == "/api/room":
            folder = room_folder((query.get("id") or [""])[0])
            if not folder:
                return self.send(404, {"error": "no such room"})
            now = stamp(folder)
            if (query.get("v") or [""])[0] == now:
                return self.send(200, {"same": True, "now": time.time()})
            return self.send(200, {"v": now, "now": time.time(), **room_state(folder)})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path.startswith("/api/v2/") or url.path == "/api/v2":
            if not self.local():
                return self.send(403, {"error": "local only"})
            # Let council_server.api.mount_handler read rfile and enforce its Origin/token rules directly.
            if _try_delegate_v2(self, "POST", url.path, query, raw_body=None):
                return
            return self.send(503, {"error": "council_server.api not available"})
        # Read what was sent before answering, even to refuse: closing with it unread resets the connection.
        raw = self._read_body()
        origin = self.headers.get("Origin")
        if not self.local() or (origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost", "::1")):
            return self.send(403, {"error": "local only"})
        if not secrets.compare_digest(self.headers.get("X-Council-Token") or "", TOKEN):
            return self.send(403, {"error": "bad token"})
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return self.send(400, {"error": "bad request"})
        if not isinstance(body, dict):
            return self.send(400, {"error": "bad request"})
        folder = room_folder(str(body.get("id") or ""))
        if not folder:
            return self.send(404, {"error": "no such room"})
        if self.path in ("/api/challenge/preview", "/api/challenge"):
            state = room_state(folder)
            target = body.get("target")
            matched_item = next((item for item in state["items"] if item.get("challenge") == target), None)
            if not isinstance(target, dict) or matched_item is None:
                return self.send(409, {"error": "Message changed. Reopen the challenge."})
            if self.path == "/api/challenge/preview":
                # Older tabs advertised an excerpt-only call. Require the context-aware preview.
                if body.get("previewContext") is not True:
                    return self.send(409, {"error": "Refresh Council Live to preview the discussion first."})
                context = challenge.context_for(state, target)
                route = reviewer_for(state, target)
                if not route:
                    return self.send(409, {"error": "No reviewer available. Check your CLI logins and run Council setup."})
                token = offer_challenge(folder, target, route, context, channel_meta=matched_item)
                return self.send(200, {**route, "context": context, "offer": token})
            concern = str(body.get("text") or "").strip()
            if len(concern) > 1000:
                return self.send(400, {"error": "Keep your concern to 1,000 characters."})
            if not start_challenge(folder, target, str(body.get("offer")), concern):
                return self.send(409, {"error": "Confirmation expired or already used. Reopen the challenge."})
            return self.send(202, {"ok": True})
        if self.path == "/api/say":
            text = str(body.get("text") or "").strip()
            if not text:
                return self.send(400, {"error": "empty"})
            inbox = folder / "inbox"
            inbox.mkdir(exist_ok=True)
            name = datetime.now().strftime("%Y%m%d-%H%M%S-%f-") + secrets.token_hex(2) + ".md"
            # Publish only complete notes to the host polling for *.md.
            tmp = inbox / (name + ".tmp")
            tmp.write_text(text[:20_000] + "\n", encoding="utf-8")
            tmp.replace(inbox / name)
            return self.send(200, {"ok": True, "name": name})
        if self.path == "/api/stop":
            stopped, trouble = stop_rounds(folder)
            return self.send(200, {"ok": stopped > 0 and not trouble, "stopped": stopped, "detail": trouble})
        self.send(404, {"error": "not found"})

    def _delegate_mutating(self, method):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if not self.local():
            return self.send(403, {"error": "local only"})
        if url.path.startswith("/api/v2/") or url.path == "/api/v2":
            if _try_delegate_v2(self, method, url.path, query, raw_body=None):
                return
            return self.send(503, {"error": "council_server.api not available"})
        self.send(404, {"error": "not found"})

    def do_PATCH(self):
        return self._delegate_mutating("PATCH")

    def do_PUT(self):
        return self._delegate_mutating("PUT")

    def do_DELETE(self):
        return self._delegate_mutating("DELETE")

    def do_OPTIONS(self):
        return self._delegate_mutating("OPTIONS")


UI = Path(__file__).with_name("watch")
PAGE = ((UI / "index.html").read_text(encoding="utf-8")
        .replace("/* GLASS */", (UI / "glass.css").read_text(encoding="utf-8")))


def main():
    global ROOT, WINDOWS_CLAUDE_LOGIN, APP_MODE
    parser = argparse.ArgumentParser(description="Watch Council rooms live in the browser.")
    parser.add_argument("--root", help="folder that holds rooms (default: ~/.council/rooms, or COUNCIL_HOME/rooms)")
    parser.add_argument("--port", type=int, default=5879, help="port to try first (default 5879)")
    parser.add_argument("--demo", action="store_true", help="Open a scripted replay. No model calls.")
    parser.add_argument("--room", help="Open a specific room by id.")
    parser.add_argument("--app", action="store_true", help="Serve the v2 web app at / when council_server.api is available.")
    parser.add_argument("--no-open", action="store_true", help="do not open the browser")
    parser.add_argument("--windows-claude-login", action=argparse.BooleanOptionalAction,
                        help="Override the saved Windows Claude login preference for this viewer session.")
    args = parser.parse_args()
    WINDOWS_CLAUDE_LOGIN = args.windows_claude_login
    APP_MODE = bool(args.app)
    home = Path(os.environ.get("COUNCIL_HOME") or os.environ.get("JURY_HOME") or Path.home() / ".council")
    ROOT = Path(args.root).resolve() if args.root else (home / "rooms").resolve()
    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if not server:
        sys.exit(f"council live: no free port from {args.port} to {args.port + 19}")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    if args.demo:
        url += "?demo=1"
    elif args.room:
        url += "?room=" + quote(args.room)
    print(f"council live: {url}\nwatching {ROOT}\nCtrl+C to stop", flush=True)
    if not args.no_open:
        threading.Timer(0.4, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
