#!/usr/bin/env python3
"""Council Dialogue: 3-phase staged multi-agent workflow or flat roundtable. Python 3.10+.

    python dialogue.py --workspace ./my-app --task "Implement retry logic with tests"
    python dialogue.py --worktree-from ./my-app --task "Refactor auth middleware" --watch
    python dialogue.py --resume <room-id> --approve
    python dialogue.py --resume <room-id> --message "Use approach B and keep the API stable"
    python dialogue.py --workflow roundtable --workspace ./my-app --task "Quick 3-agent edit"

Default (--workflow staged):
  Phase 1 (discuss)  — read-only group chat; creates COUNCIL_PLAN.md & handoff plan via fences
  Approval Gate      — pauses in awaiting_approval (unless --auto-handoff) for review/edits
  Phase 2 (handoff)  — sequential 1v1 private relay channels executing the task in the workspace
  Phase 3 (review)   — fresh cold read-only group review with cumulative baseline->final diff

Legacy (--workflow roundtable):
  Flat writable round-robin group chat from Turn 1 in #group.
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime
import difflib
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import signal
import subprocess
import sys
import threading
import time

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import ask  # noqa: E402
import runner as plan_runner  # noqa: E402

ASK_SCRIPT = SCRIPT_DIR / "ask.py"
WATCH_SCRIPT = SCRIPT_DIR / "watch.py"
DEFAULT_SEATS = ("gemini", "codex", "claude")
DEFAULT_MAX_TURNS = 9
DEFAULT_DISCUSS_MAX_TURNS = 9
DEFAULT_HANDOFF_MAX_TURNS = 6
DEFAULT_REVIEW_MAX_TURNS = 6
DEFAULT_PLAN_FILE = "COUNCIL_PLAN.md"
DEFAULT_TIMEOUT = 1500
MAX_HANDOFF_STEPS = 6
MAX_PLAN_CHARS = 16000
MAX_STEP_SUMMARY_CHARS = 2000
DISPLAY_NAMES = {"gemini": "Gemini", "codex": "Codex", "claude": "Claude", "codebuddy": "CodeBuddy"}
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build", ".next",
}
SKIP_DIRS_LOWER = {d.lower() for d in SKIP_DIRS}
MAX_FILE_DIFF_BYTES = 256 * 1024
MAX_TOTAL_CACHE_BYTES = 20 * 1024 * 1024
MAX_DIFF_CHARS = 8000
MAX_TREE_ITEMS = 120
STATUS_RE = re.compile(r"^STATUS:\s*(CONTINUE|DONE|NEED_HUMAN)\b", re.IGNORECASE)
STATUS_STRICT_RE = re.compile(r"^STATUS:\s*(CONTINUE|DONE|NEED_HUMAN)[.!]*$", re.IGNORECASE)
NEXT_RE = re.compile(r"^NEXT:\s*@?([A-Za-z0-9_-]+)\b", re.IGNORECASE)
NEXT_STRICT_RE = re.compile(r"^NEXT:\s*@?([A-Za-z0-9_-]+)[.!]*$", re.IGNORECASE)
FENCE_DELIM_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
SHORT_CONFIRM_RE = re.compile(
    r"^(?:lgtm|ok|okay|agreed?|confirmed?|approved?|looks good(?: to me)?|sounds good|"
    r"done|ship it|all good|yes|yep|ready|no further changes|nothing else|verified|"
    r"confirmed ready|sgtm|ack|acknowledged)[.!,\s]*$",
    re.IGNORECASE,
)
COUNCIL_FILE_OPEN_RE = re.compile(r"^(`{3,})council-file:([^\n]+?)\s*$")
COUNCIL_HANDOFF_OPEN_RE = re.compile(r"^(`{3,})council-handoff\s*$")
WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
WINDOWS = os.name == "nt"
_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}
_ACTIVE_PROCS: set[subprocess.Popen] = set()
_ACTIVE_PROCS_LOCK = threading.Lock()


class DialogueError(Exception):
    """Expected operational or validation error reported cleanly without a traceback."""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _path_key(rel: str) -> str:
    return rel.lower() if WINDOWS else rel


def write_json_atomic(path: Path, value: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{secrets.token_hex(3)}.tmp")
    try:
        tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pid_alive(pid: int) -> bool:
    if pid <= 1:
        return False
    if WINDOWS:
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


def canonical_workspace_lock_path(workspace: Path) -> Path:
    canon = os.path.normcase(os.path.realpath(str(workspace)))
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:24]
    return plan_runner.council_home() / "locks" / f"{digest}.lock"


def _acquire_single_lock(lock: Path, payload: bytes, busy_msg: str) -> Path:
    lock.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            return lock
        except FileExistsError:
            try:
                raw = lock.read_text(encoding="utf-8", errors="replace").strip()
                tokens = raw.split()
                existing_pid = int(tokens[0]) if tokens else 0
            except (OSError, ValueError):
                existing_pid = 0
            if existing_pid and pid_alive(existing_pid):
                raise DialogueError(busy_msg.format(pid=existing_pid, raw=raw))
            if attempt == 0:
                lock.unlink(missing_ok=True)
                continue
            raise DialogueError(f"Could not acquire workspace lock at {lock}.")
    raise DialogueError(f"Could not acquire workspace lock at {lock}.")


def acquire_workspace_lock(room_dir: Path) -> Path:
    return _acquire_single_lock(
        room_dir / "workspace.lock",
        str(os.getpid()).encode("utf-8"),
        f"Another dialogue process (pid {{pid}}) is already using room "
        f"{room_dir.name}. Wait for it to finish or stop it before resuming.",
    )


def acquire_workspace_locks(room_dir: Path, workspace: Path) -> list[Path]:
    room_lock = acquire_workspace_lock(room_dir)
    ws_lock_path = canonical_workspace_lock_path(workspace)
    payload = f"{os.getpid()}\n{room_dir.name}\n{ask.fwd(workspace)}\n".encode("utf-8")
    try:
        ws_lock = _acquire_single_lock(
            ws_lock_path,
            payload,
            f"Another dialogue process (pid {{pid}}) is already using workspace "
            f"{ask.fwd(workspace)}. Wait for it to finish or stop it before starting another room.",
        )
    except DialogueError:
        release_workspace_lock(room_lock)
        raise
    return [room_lock, ws_lock]


def release_workspace_lock(lock: Path | list[Path] | tuple[Path, ...]) -> None:
    paths = [lock] if isinstance(lock, Path) else list(lock)
    for p in reversed(paths):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def parse_seats(raw: str | None) -> list[str]:
    if not raw:
        return list(DEFAULT_SEATS)
    seats = []
    for token in raw.split(","):
        key = token.strip().lower()
        if not key:
            continue
        seat = ask.ALIASES.get(key)
        if not seat:
            raise DialogueError(f"Unknown seat '{token.strip()}'; choose from: gemini, codex, claude, codebuddy.")
        if seat not in seats:
            seats.append(seat)
    if len(seats) < 2 or len(seats) > 3:
        raise DialogueError(f"--seats must name 2 or 3 distinct agents (got {len(seats)}: {seats}).")
    return seats


def parse_seat_kv(items: list[str], flag: str, allowed_seats: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for entry in items or []:
        if "=" not in entry:
            raise DialogueError(f"{flag} expects SEAT=VALUE (got '{entry}').")
        raw_seat, value = entry.split("=", 1)
        seat = ask.ALIASES.get(raw_seat.strip().lower())
        if not seat:
            raise DialogueError(f"Unknown seat '{raw_seat.strip()}' in {flag}; choose from: gemini, codex, claude.")
        if seat not in allowed_seats:
            raise DialogueError(f"{flag} specifies seat '{seat}', which is not in --seats ({','.join(allowed_seats)}).")
        value = value.strip()
        if not value:
            raise DialogueError(f"{flag} value for '{seat}' cannot be empty.")
        parsed[seat] = value
    return parsed


def load_text_arg(text: str | None, file_path: str | None, label: str) -> str:
    if text and file_path:
        raise DialogueError(f"Pass only one of --{label} or --{label}-file.")
    if file_path:
        path = Path(file_path)
        if not path.is_file():
            raise DialogueError(f"{label} file not found: {file_path}")
        return path.read_text(encoding="utf-8", errors="replace").strip()
    return (text or "").strip()


def run_git(repo: Path, *args: str, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise DialogueError(f"git {' '.join(args)} timed out after {timeout}s in {repo}") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise DialogueError(f"git {' '.join(args)} failed in {repo}: {detail}")
    return proc


def git_branch(repo: Path) -> str | None:
    proc = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def is_git_repo(path: Path) -> bool:
    proc = run_git(path, "rev-parse", "--show-toplevel", check=False)
    return proc.returncode == 0


def validate_checkpoint_target(workspace: Path, allow_main: bool) -> None:
    if not is_git_repo(workspace):
        raise DialogueError(f"--checkpoint requires a git repository or worktree (got {workspace}).")
    branch = git_branch(workspace)
    if branch in ("main", "master") and not allow_main:
        raise DialogueError(
            f"Refusing per-turn --checkpoint commits on branch '{branch}' in {workspace}. "
            "Use --worktree-from to create a council/<room> branch, switch branches, "
            "or pass --allow-main-checkpoint explicitly."
        )


def create_sibling_worktree(repo_arg: str, room: str) -> tuple[Path, Path, str]:
    repo_path = Path(repo_arg).resolve()
    if not repo_path.is_dir():
        raise DialogueError(f"--worktree-from folder does not exist: {repo_arg}")
    top_proc = run_git(repo_path, "rev-parse", "--show-toplevel")
    repo_root = Path(top_proc.stdout.strip()).resolve()
    dest = (plan_runner.council_home() / "worktrees" / room).resolve()
    if ask.inside(dest, repo_root) or ask.inside(repo_root, dest):
        raise DialogueError(
            f"Refusing to place worktree {dest} overlapping repository {repo_root}. "
            "Set COUNCIL_HOME outside the repository."
        )
    if dest.exists():
        raise DialogueError(f"Worktree destination already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    branch = f"council/{room}"
    run_git(repo_root, "worktree", "add", "-b", branch, str(dest))
    return dest, repo_root, branch


def validate_workspace(workspace: Path, seats: list[str], read_only: bool) -> bool:
    """Validate shared workspace boundaries before Turn 1. Returns gemini_project_writes."""
    home = plan_runner.council_home().resolve()
    for reserved in (home / "runs", home / "rooms"):
        if ask.inside(workspace, reserved) or ask.inside(reserved, workspace):
            raise DialogueError(
                f"Workspace {ask.fwd(workspace)} overlaps Council internal directory {ask.fwd(reserved)}. "
                "Choose a separate shared workspace folder."
            )
    gemini_project_writes = False
    if "gemini" in seats and not read_only:
        owner = ask.gemini_owner(workspace)
        if owner is not None:
            owner_path = Path(owner).resolve()
            if owner_path != workspace:
                raise DialogueError(
                    f"Antigravity (gemini/agy) cannot be confined to subfolder {ask.fwd(workspace)} inside "
                    f"git repo / trusted workspace {owner}. Pass --workspace {owner}, use "
                    f"--worktree-from {owner}, or choose a standalone folder outside the repository."
                )
            gemini_project_writes = True
    return gemini_project_writes


def normalize_rel_path(workspace: Path, raw_path: str) -> tuple[str, Path]:
    """Validate a workspace-relative POSIX path and reject traversal, absolute, or symlink escapes."""
    text = (raw_path or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("`", '"', "'"):
        text = text[1:-1].strip()
    if not text:
        raise ValueError("empty path")
    if "\x00" in text:
        raise ValueError("contains NUL byte")
    if text.startswith(("/", "\\")) or WIN_DRIVE_RE.match(text):
        raise ValueError("absolute paths and drive letters are not allowed")
    if PureWindowsPath(text).is_absolute() or Path(text).is_absolute():
        raise ValueError("absolute paths are not allowed")
    posix = text.replace("\\", "/")
    raw_parts = posix.split("/")
    parts: list[str] = []
    for part in raw_parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError("parent traversal ('..') is not allowed")
        if part.lower() == ".git" or part.lower() in SKIP_DIRS_LOWER:
            raise ValueError(f"path component '{part}' is reserved/skipped")
        parts.append(part)
    if not parts:
        raise ValueError("path resolves to workspace root")

    root = workspace.resolve()
    cur = root
    for idx, part in enumerate(parts):
        cur = cur / part
        if cur.is_symlink():
            try:
                resolved_link = cur.resolve()
            except OSError as exc:
                raise ValueError(f"unresolvable symlink: {exc}") from exc
            if not ask.inside(resolved_link, root):
                raise ValueError("symlink escapes workspace")
        if idx < len(parts) - 1 and cur.exists() and cur.is_file():
            raise ValueError(f"parent path '{'/'.join(parts[:idx + 1])}' is a file")
    dest = root / Path(*parts)
    try:
        resolved = dest.resolve()
    except OSError as exc:
        raise ValueError(f"invalid path: {exc}") from exc
    if resolved == root or not ask.inside(resolved, root):
        raise ValueError("path escapes workspace")
    if dest.exists() and dest.is_dir():
        raise ValueError("target is an existing directory")
    return "/".join(parts), dest


def snapshot_workspace(workspace: Path) -> dict[str, dict]:
    """Capture file hashes and bounded UTF-8 line caches across the shared workspace."""
    root = workspace.resolve()
    snap: dict[str, dict] = {}
    cached_bytes = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        kept = []
        for d in sorted(dirnames):
            if d in SKIP_DIRS:
                continue
            cand = cur / d
            if cand.is_symlink():
                try:
                    if not ask.inside(cand.resolve(), root):
                        continue
                except OSError:
                    continue
            kept.append(d)
        dirnames[:] = kept
        for fname in sorted(filenames):
            full = cur / fname
            if full.is_symlink():
                try:
                    target = full.resolve()
                    if not ask.inside(target, root):
                        continue
                except OSError:
                    continue
            if not full.is_file():
                continue
            try:
                rel = full.relative_to(root).as_posix()
                data = full.read_bytes()
            except OSError:
                continue
            size = len(data)
            sha = hashlib.sha256(data).hexdigest()
            lines = None
            if size <= MAX_FILE_DIFF_BYTES and cached_bytes + size <= MAX_TOTAL_CACHE_BYTES and b"\x00" not in data:
                try:
                    lines = data.decode("utf-8").splitlines(keepends=True)
                    cached_bytes += size
                except UnicodeDecodeError:
                    lines = None
            snap[rel] = {
                "rel": rel,
                "abs": ask.fwd(full),
                "size": size,
                "sha256": sha,
                "lines": lines,
            }
    return snap


def save_baseline_snapshot(room_dir: Path, snap: dict[str, dict]) -> Path:
    path = room_dir / "baseline_snapshot.json"
    compact = {
        rel: {
            "rel": info["rel"],
            "abs": info["abs"],
            "size": info["size"],
            "sha256": info["sha256"],
            "lines": info.get("lines"),
        }
        for rel, info in snap.items()
    }
    write_json_atomic(path, compact)
    return path


def load_baseline_snapshot(room_dir: Path) -> dict[str, dict]:
    data = read_json(room_dir / "baseline_snapshot.json", {})
    return data if isinstance(data, dict) else {}


def _cap_text(text: str, limit: int = MAX_DIFF_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit].rstrip() + "\n[diff truncated]\n", True


def compute_delta(before: dict[str, dict], after: dict[str, dict]) -> dict:
    before_keys = set(before)
    after_keys = set(after)
    added_keys = sorted(after_keys - before_keys)
    deleted_keys = sorted(before_keys - after_keys)
    modified_keys = sorted(k for k in (before_keys & after_keys) if before[k]["sha256"] != after[k]["sha256"])

    added = [{"rel": k, "abs": after[k]["abs"], "size": after[k]["size"]} for k in added_keys]
    modified = [{"rel": k, "abs": after[k]["abs"], "size": after[k]["size"]} for k in modified_keys]
    deleted = [{"rel": k, "abs": before[k]["abs"]} for k in deleted_keys]
    has_changes = bool(added or modified or deleted)

    diff_chunks: list[str] = []
    for k in modified_keys:
        old_lines = before[k].get("lines")
        new_lines = after[k].get("lines")
        if old_lines is None or new_lines is None:
            diff_chunks.append(f"--- a/{k}\n+++ b/{k}\n[binary or large file changed]\n")
            continue
        diff = list(difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{k}", tofile=f"b/{k}", n=3))
        if diff:
            diff_chunks.append("".join(diff))
    for k in added_keys:
        new_lines = after[k].get("lines")
        if new_lines is None:
            diff_chunks.append(f"--- /dev/null\n+++ b/{k}\n[binary or large file added]\n")
            continue
        diff = list(difflib.unified_diff([], new_lines, fromfile="/dev/null", tofile=f"b/{k}", n=3))
        if diff:
            diff_chunks.append("".join(diff))

    raw_diff = "\n".join(diff_chunks).strip()
    diff_text, truncated = _cap_text(raw_diff, MAX_DIFF_CHARS) if raw_diff else ("", False)

    lines: list[str] = []
    if has_changes:
        for item in added:
            lines.append(f"- Added: `{item['abs']}` ({item['size']} bytes)")
        for item in modified:
            lines.append(f"- Modified: `{item['abs']}` ({item['size']} bytes)")
        for item in deleted:
            lines.append(f"- Deleted: `{item['abs']}`")
        if diff_text:
            lines.append("")
            lines.append("```diff")
            lines.append(diff_text.rstrip())
            lines.append("```")
    summary_markdown = "\n".join(lines) if lines else "(no files changed)"
    return {
        "added": added,
        "modified": modified,
        "deleted": deleted,
        "has_changes": has_changes,
        "diff_text": diff_text,
        "diff_truncated": truncated,
        "summary_markdown": summary_markdown,
    }


def _excluded_review_paths(state: dict) -> tuple[set[str], list[str]]:
    excluded_keys: set[str] = set()
    excluded_labels: list[str] = []
    candidates: list[str] = []
    if state.get("plan_file"):
        candidates.append(str(state["plan_file"]))
    for rel in state.get("created_in_discuss") or []:
        if isinstance(rel, str) and rel.strip():
            candidates.append(rel.strip())
    for raw in candidates:
        norm = raw.replace("\\", "/")
        k = _path_key(norm)
        if k not in excluded_keys:
            excluded_keys.add(k)
            excluded_labels.append(norm)
    return excluded_keys, excluded_labels


def _filter_git_diff(diff_text: str, excluded_keys: set[str]) -> str:
    if not diff_text or not excluded_keys:
        return diff_text
    sections = re.split(r"(?m)(?=^diff --git )", diff_text)
    kept: list[str] = []
    for sec in sections:
        if not sec.strip():
            continue
        first_line = sec.splitlines()[0]
        m = re.match(r"^diff --git a/(.*?) b/(.*?)$", first_line)
        if m:
            a_path, b_path = m.group(1), m.group(2)
            if _path_key(b_path) in excluded_keys and _path_key(a_path) in excluded_keys:
                continue
            if _path_key(b_path) in excluded_keys:
                continue
        kept.append(sec)
    return "".join(kept).strip()


def compute_cumulative_diff(workspace: Path, state: dict, room_dir: Path) -> str:
    """Compute baseline->final cumulative diff for Phase 3 cold review (git or non-git)."""
    excluded_keys, excluded_labels = _excluded_review_paths(state)
    excluded_note = (
        f"\n_(Excluded Phase 1 planning artifact(s): {', '.join(f'`{p}`' for p in excluded_labels)})_"
        if excluded_labels
        else ""
    )
    baseline_head = state.get("baseline_git_head")
    if baseline_head and is_git_repo(workspace):
        stat_proc = run_git(workspace, "-c", "core.quotepath=false", "diff", "--name-status", baseline_head, check=False)
        diff_proc = run_git(workspace, "-c", "core.quotepath=false", "diff", baseline_head, check=False)
        untracked_proc = run_git(workspace, "-c", "core.quotepath=false", "ls-files", "--others", "--exclude-standard", check=False)
        if stat_proc.returncode == 0 and diff_proc.returncode == 0:
            lines: list[str] = [f"Git baseline commit: `{baseline_head[:12]}`"]
            name_status = [ln.strip() for ln in (stat_proc.stdout or "").splitlines() if ln.strip()]
            untracked = [ln.strip() for ln in (untracked_proc.stdout or "").splitlines() if ln.strip()]
            filtered_status: list[str] = []
            for ln in name_status:
                parts = ln.split("\t")
                target_path = (parts[-1] if parts else ln).replace("\\", "/")
                if _path_key(target_path) in excluded_keys:
                    continue
                filtered_status.append(ln)
            filtered_untracked = [
                rel for rel in sorted(untracked)
                if _path_key(rel.replace("\\", "/")) not in excluded_keys
            ]
            for ln in filtered_status:
                lines.append(f"- `{ln}`")
            for rel in filtered_untracked:
                full = workspace / rel
                size_info = ""
                try:
                    if full.is_file():
                        size_info = f" ({full.stat().st_size} bytes)"
                except OSError:
                    pass
                lines.append(f"- Added (untracked): `{ask.fwd(full)}`{size_info}")
            diff_chunks: list[str] = []
            tracked_diff = _filter_git_diff((diff_proc.stdout or "").strip(), excluded_keys)
            if tracked_diff:
                diff_chunks.append(tracked_diff)
            for rel in filtered_untracked:
                full = workspace / rel
                try:
                    data = full.read_bytes()
                    if len(data) <= MAX_FILE_DIFF_BYTES and b"\x00" not in data:
                        new_lines = data.decode("utf-8").splitlines(keepends=True)
                        u = list(difflib.unified_diff([], new_lines, fromfile="/dev/null", tofile=f"b/{rel}", n=3))
                        if u:
                            diff_chunks.append("".join(u))
                    else:
                        diff_chunks.append(f"--- /dev/null\n+++ b/{rel}\n[binary or large untracked file]\n")
                except (OSError, UnicodeDecodeError):
                    diff_chunks.append(f"--- /dev/null\n+++ b/{rel}\n[unreadable or non-UTF-8 untracked file]\n")
            if not filtered_status and not filtered_untracked:
                return f"Git baseline commit: `{baseline_head[:12]}`\n(no changes since baseline){excluded_note}"
            raw_diff = "\n".join(diff_chunks).strip()
            if raw_diff:
                capped, _ = _cap_text(raw_diff, MAX_DIFF_CHARS)
                lines.append("")
                lines.append("```diff")
                lines.append(capped.rstrip())
                lines.append("```")
            return "\n".join(lines) + excluded_note

    baseline_snap = {
        k: v for k, v in load_baseline_snapshot(room_dir).items()
        if _path_key(k.replace("\\", "/")) not in excluded_keys
    }
    current_snap = {
        k: v for k, v in snapshot_workspace(workspace).items()
        if _path_key(k.replace("\\", "/")) not in excluded_keys
    }
    delta = compute_delta(baseline_snap, current_snap)
    return delta["summary_markdown"] + excluded_note


def workspace_tree(workspace: Path, limit: int = MAX_TREE_ITEMS) -> str:
    snap = snapshot_workspace(workspace)
    if not snap:
        return "(workspace is currently empty)"
    rels = sorted(snap)
    shown = rels[:limit]
    out = [f"- `{snap[r]['abs']}`" for r in shown]
    if len(rels) > limit:
        out.append(f"- ... ({len(rels) - limit} more files)")
    return "\n".join(out)


def extract_council_files(text: str) -> list[tuple[str, str]]:
    """Extract (raw_relpath, content) pairs from variable-length backtick council-file fences."""
    blocks: list[tuple[str, str]] = []
    lines = (text or "").splitlines()
    i = 0
    while i < len(lines):
        m = COUNCIL_FILE_OPEN_RE.match(lines[i])
        if not m:
            i += 1
            continue
        fence_len = len(m.group(1))
        raw_path = m.group(2).strip()
        close_re = re.compile(rf"^`{{{fence_len},}}\s*$")
        buf: list[str] = []
        closed = False
        j = i + 1
        while j < len(lines):
            if close_re.match(lines[j]):
                closed = True
                break
            buf.append(lines[j])
            j += 1
        if closed:
            content = ("\n".join(buf) + "\n") if buf else ""
            blocks.append((raw_path, content))
            i = j + 1
        else:
            i += 1
    return blocks


def apply_discuss_files(
    workspace: Path,
    baseline_files: list[str],
    blocks: list[tuple[str, str]],
) -> tuple[list[str], list[str]]:
    """Write validated new Phase 1 files while refusing baseline overwrites and path escapes."""
    baseline_keys = {_path_key(p) for p in (baseline_files or [])}
    written: list[str] = []
    written_seen: set[str] = set()
    rejected: list[str] = []
    for raw_path, content in blocks:
        try:
            rel, dest = normalize_rel_path(workspace, raw_path)
        except ValueError as exc:
            rejected.append(f"{raw_path}: rejected ({exc})")
            continue
        if _path_key(rel) in baseline_keys:
            rejected.append(f"{rel}: refused (cannot overwrite pre-existing baseline file in read-only Phase 1)")
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Re-verify parent resolution after mkdir
            if not ask.inside(dest.parent.resolve(), workspace.resolve()):
                rejected.append(f"{rel}: rejected (parent directory escapes workspace)")
                continue
            dest.write_text(content, encoding="utf-8")
        except OSError as exc:
            rejected.append(f"{rel}: write failed ({exc})")
            continue
        if rel not in written_seen:
            written.append(rel)
            written_seen.add(rel)
    return written, rejected


def _strip_council_file_blocks(text: str) -> str:
    """Return text with completed council-file fenced blocks removed so nested fences stay scoped."""
    lines = (text or "").splitlines()
    kept: list[str] = []
    i = 0
    while i < len(lines):
        m = COUNCIL_FILE_OPEN_RE.match(lines[i])
        if not m:
            kept.append(lines[i])
            i += 1
            continue
        fence_len = len(m.group(1))
        close_re = re.compile(rf"^`{{{fence_len},}}\s*$")
        j = i + 1
        closed = False
        while j < len(lines):
            if close_re.match(lines[j]):
                closed = True
                break
            j += 1
        if closed:
            i = j + 1
        else:
            kept.append(lines[i])
            i += 1
    return "\n".join(kept)


def _extract_handoff_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    lines = (text or "").splitlines()
    i = 0
    while i < len(lines):
        m = COUNCIL_HANDOFF_OPEN_RE.match(lines[i])
        if not m:
            i += 1
            continue
        fence_len = len(m.group(1))
        close_re = re.compile(rf"^`{{{fence_len},}}\s*$")
        buf: list[str] = []
        closed = False
        j = i + 1
        while j < len(lines):
            if close_re.match(lines[j]):
                closed = True
                break
            buf.append(lines[j])
            j += 1
        if closed:
            blocks.append("\n".join(buf).strip())
            i = j + 1
        else:
            i += 1
    return blocks


def make_handoff_step(
    index: int,
    from_seat: str,
    to_seat: str,
    title: str,
    goal: str,
    deliverables: list[str],
    acceptance: str,
    max_turns: int,
) -> dict:
    from_name = DISPLAY_NAMES.get(from_seat, from_seat)
    to_name = DISPLAY_NAMES.get(to_seat, to_seat)
    clean_title = (title or "").strip()
    clean_goal = (goal or "").strip()
    if not clean_title and clean_goal:
        clean_title = clean_goal[:60]
    if not clean_goal and clean_title:
        clean_goal = clean_title
    return {
        "index": index,
        "channel": f"dm:step-{index}:{from_seat}-{to_seat}",
        "channel_label": f"Step {index} · {from_name} ↔ {to_name}",
        "from": from_seat,
        "to": to_seat,
        "pair": [from_seat, to_seat],
        "title": clean_title,
        "goal": clean_goal,
        "deliverables": list(deliverables),
        "acceptance": (acceptance or "").strip(),
        "status": "pending",
        "max_turns": int(max_turns),
        "turn_count": 0,
        "next_seat_index": 0,
        "done_streak": [],
        "run_dirs": {},
        "last_seen_seq": {from_seat: 0, to_seat: 0},
        "summary": None,
        "files_changed_cumulative": [],
        "checkpoints": [],
    }


def validate_handoff_entries(entries, seats: list[str], max_turns: int, *, start_index: int = 1) -> list[dict]:
    if not isinstance(entries, list) or not entries:
        raise DialogueError("Handoff plan must be a non-empty JSON array of step objects.")
    if len(entries) > MAX_HANDOFF_STEPS:
        raise DialogueError(f"Handoff plan supports at most {MAX_HANDOFF_STEPS} steps (got {len(entries)}).")
    steps: list[dict] = []
    for offset, item in enumerate(entries):
        if not isinstance(item, dict):
            raise DialogueError(f"Handoff step {offset + 1} must be an object.")
        raw_from = item.get("from")
        raw_to = item.get("to")
        if not isinstance(raw_from, str) or not isinstance(raw_to, str):
            raise DialogueError(f"Handoff step {offset + 1} must have string 'from' and 'to' seats.")
        from_seat = ask.ALIASES.get(raw_from.strip().lower())
        to_seat = ask.ALIASES.get(raw_to.strip().lower())
        if not from_seat or from_seat not in seats:
            raise DialogueError(f"Handoff step {offset + 1} 'from' seat '{raw_from}' is not in --seats ({','.join(seats)}).")
        if not to_seat or to_seat not in seats:
            raise DialogueError(f"Handoff step {offset + 1} 'to' seat '{raw_to}' is not in --seats ({','.join(seats)}).")
        if from_seat == to_seat:
            raise DialogueError(f"Handoff step {offset + 1} must pair two distinct seats (got {from_seat}->{to_seat}).")
        title = str(item.get("title") or "").strip()
        goal = str(item.get("goal") or "").strip()
        if not title and not goal:
            raise DialogueError(f"Handoff step {offset + 1} must include a non-empty 'title' or 'goal'.")
        raw_deliv = item.get("deliverables")
        if raw_deliv is None:
            deliverables: list[str] = []
        elif isinstance(raw_deliv, str):
            deliverables = [raw_deliv.strip()] if raw_deliv.strip() else []
        elif isinstance(raw_deliv, list):
            deliverables = [str(x).strip() for x in raw_deliv if str(x).strip()]
        else:
            raise DialogueError(f"Handoff step {offset + 1} 'deliverables' must be a list of strings.")
        acceptance = str(item.get("acceptance") or "").strip()
        step_cap = max_turns
        if item.get("max_turns") is not None:
            try:
                parsed_cap = int(item["max_turns"])
            except (TypeError, ValueError):
                raise DialogueError(f"Handoff step {offset + 1} 'max_turns' must be a positive integer.")
            if parsed_cap < 1:
                raise DialogueError(f"Handoff step {offset + 1} 'max_turns' must be >= 1.")
            step_cap = parsed_cap
        steps.append(make_handoff_step(
            start_index + offset, from_seat, to_seat, title, goal, deliverables, acceptance, step_cap
        ))
    return steps


def parse_handoffs_arg(spec: str, seats: list[str], max_turns: int, *, start_index: int = 1) -> list[dict]:
    """Parse --handoffs SPEC (comma-separated from->to or from->to:title)."""
    raw_items = [part.strip() for part in (spec or "").split(",") if part.strip()]
    if not raw_items:
        raise DialogueError("--handoffs cannot be empty; use e.g. gemini->codex,codex->claude.")
    if len(raw_items) > MAX_HANDOFF_STEPS:
        raise DialogueError(f"--handoffs supports 1-{MAX_HANDOFF_STEPS} steps (got {len(raw_items)}).")
    entries: list[dict] = []
    for idx, item in enumerate(raw_items, 1):
        if ":" in item:
            pair_part, title_part = item.split(":", 1)
            title = title_part.strip()
        else:
            pair_part, title = item, ""
        if "->" not in pair_part:
            raise DialogueError(f"Invalid --handoffs entry '{item}'; expected from->to or from->to:title.")
        left, right = pair_part.split("->", 1)
        left, right = left.strip(), right.strip()
        if "->" in right or not left or not right:
            raise DialogueError(f"Invalid --handoffs entry '{item}'; expected from->to or from->to:title.")
        from_seat = ask.ALIASES.get(left.lower())
        to_seat = ask.ALIASES.get(right.lower())
        if not from_seat or from_seat not in seats:
            raise DialogueError(f"--handoffs step {idx} seat '{left}' is not in --seats ({','.join(seats)}).")
        if not to_seat or to_seat not in seats:
            raise DialogueError(f"--handoffs step {idx} seat '{right}' is not in --seats ({','.join(seats)}).")
        if from_seat == to_seat:
            raise DialogueError(f"--handoffs step {idx} requires distinct seats (got {from_seat}->{to_seat}).")
        from_name = DISPLAY_NAMES.get(from_seat, from_seat)
        to_name = DISPLAY_NAMES.get(to_seat, to_seat)
        final_title = title or f"{from_name} → {to_name} handoff"
        entries.append({
            "from": from_seat,
            "to": to_seat,
            "title": final_title,
            "goal": title or f"Execute Step {start_index + idx - 1} deliverables with {to_name}.",
            "deliverables": [],
            "acceptance": "",
        })
    return validate_handoff_entries(entries, seats, max_turns, start_index=start_index)


def _enrich_locked_handoffs(locked: list[dict], parsed: list[dict]) -> list[dict]:
    enriched = [dict(step) for step in locked]
    used: set[int] = set()
    for i, target in enumerate(enriched):
        match_idx = None
        if (
            i < len(parsed)
            and i not in used
            and parsed[i]["from"] == target["from"]
            and parsed[i]["to"] == target["to"]
        ):
            match_idx = i
        else:
            for j, cand in enumerate(parsed):
                if j not in used and cand["from"] == target["from"] and cand["to"] == target["to"]:
                    match_idx = j
                    break
        if match_idx is not None:
            used.add(match_idx)
            src = parsed[match_idx]
            default_title = f"{DISPLAY_NAMES.get(target['from'], target['from'])} → {DISPLAY_NAMES.get(target['to'], target['to'])} handoff"
            if src.get("title") and (not target.get("title") or target["title"] == default_title):
                target["title"] = src["title"]
            if src.get("goal"):
                target["goal"] = src["goal"]
            if src.get("deliverables"):
                target["deliverables"] = list(src["deliverables"])
            if src.get("acceptance"):
                target["acceptance"] = src["acceptance"]
    return enriched


def _extract_handoff_spec_with_source(
    text: str,
    plan_text: str,
    seats: list[str],
    locked_handoffs: list[dict] | None,
    max_turns: int = DEFAULT_HANDOFF_MAX_TURNS,
    *,
    allow_plan_fallback: bool = True,
) -> tuple[list[dict] | None, str | None, str | None]:
    """Scan reply text (and optionally plan_file) for a valid council-handoff JSON array."""
    reply_blocks = _extract_handoff_blocks(_strip_council_file_blocks(text or ""))
    plan_blocks = _extract_handoff_blocks(plan_text or "") if allow_plan_fallback else []
    last_error: str | None = None

    for source_name, source_blocks in (("reply", reply_blocks), ("plan", plan_blocks)):
        parsed_valid: list[dict] | None = None
        for raw in reversed(source_blocks):
            try:
                data = json.loads(raw)
            except ValueError as exc:
                last_error = f"invalid council-handoff JSON: {exc}"
                continue
            try:
                parsed_valid = validate_handoff_entries(data, seats, max_turns)
                break
            except DialogueError as exc:
                last_error = f"invalid council-handoff spec: {exc}"
                continue
        if parsed_valid is not None:
            if locked_handoffs:
                return _enrich_locked_handoffs(locked_handoffs, parsed_valid), None, source_name
            return parsed_valid, None, source_name
    return None, last_error, None


def extract_handoff_spec(
    text: str,
    plan_text: str,
    seats: list[str],
    locked_handoffs: list[dict] | None,
    max_turns: int = DEFAULT_HANDOFF_MAX_TURNS,
    *,
    allow_plan_fallback: bool = True,
) -> tuple[list[dict] | None, str | None]:
    """Scan reply text and plan_file content for a valid council-handoff JSON array."""
    parsed, err, _ = _extract_handoff_spec_with_source(
        text, plan_text, seats, locked_handoffs, max_turns=max_turns, allow_plan_fallback=allow_plan_fallback
    )
    return parsed, err


def save_handoff_file(room_dir: Path, state: dict) -> Path:
    path = room_dir / "handoff.json"
    payload = {
        "plan_file": state.get("plan_file"),
        "handoffs": [
            {
                "from": step["from"],
                "to": step["to"],
                "title": step.get("title") or "",
                "goal": step.get("goal") or "",
                "deliverables": list(step.get("deliverables") or []),
                "acceptance": step.get("acceptance") or "",
                "max_turns": int(step.get("max_turns") or state.get("handoff_max_turns") or DEFAULT_HANDOFF_MAX_TURNS),
            }
            for step in (state.get("handoffs") or [])
        ],
    }
    write_json_atomic(path, payload)
    return path


def load_handoff_file(path: Path, seats: list[str], default_max_turns: int) -> list[dict]:
    data = read_json(path)
    if data is None:
        raise DialogueError(f"Could not parse handoff file: {path}")
    entries = data.get("handoffs") if isinstance(data, dict) else data
    return validate_handoff_entries(entries, seats, default_max_turns)


def parse_controls(text: str, seats: list[str]) -> tuple[str, str | None]:
    """Parse STATUS and optional NEXT control lines from the end of a reply safely.

    Always inspects the last 1-3 non-blank lines outside fenced code blocks. If no STATUS line
    was found there (e.g. a trailing disclaimer or divider), scans safely back to line -8,
    stopping at headings, code fences, or long substantive paragraphs so mid-body examples never match.
    """
    annotated: list[tuple[str, bool, bool]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for raw in (text or "").splitlines():
        stripped = raw.strip()
        fm = FENCE_DELIM_RE.match(raw)
        if fm:
            marker, info = fm.group(1), fm.group(2).strip()
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                annotated.append((stripped, True, True))
                continue
            if marker[0] == fence_char and len(marker) >= fence_len and not info:
                in_fence = False
                fence_char = ""
                fence_len = 0
                annotated.append((stripped, True, True))
                continue
        if stripped:
            annotated.append((stripped, in_fence, False))
    if not annotated:
        return "CONTINUE", None

    status_tag: str | None = None
    next_seat: str | None = None
    for idx_from_end, (raw_line, fenced, is_delim) in enumerate(reversed(annotated)):
        if idx_from_end >= 8:
            break
        if fenced or is_delim:
            if idx_from_end >= 3 or is_delim:
                break
            continue
        if idx_from_end >= 3 and status_tag is not None:
            break
        if raw_line.startswith("#"):
            break
        cleaned = raw_line.strip().strip("`*_ ").strip()
        if cleaned.startswith(("- ", "* ")):
            cleaned = cleaned[2:].strip().strip("`*_ ").strip()
        is_explanatory = ("—" in cleaned or " -- " in cleaned)
        if status_tag is None and not is_explanatory:
            sm = STATUS_RE.match(cleaned) if idx_from_end < 3 else STATUS_STRICT_RE.match(cleaned)
            if sm:
                status_tag = sm.group(1).upper()
                continue
        if next_seat is None and not is_explanatory:
            nm = NEXT_RE.match(cleaned) if idx_from_end < 3 else NEXT_STRICT_RE.match(cleaned)
            if nm:
                cand = ask.ALIASES.get(nm.group(1).lower())
                if cand and cand in seats:
                    next_seat = cand
                    continue
        if idx_from_end >= 3 and len(raw_line) > 140:
            break
    return status_tag or "CONTINUE", next_seat


def parse_status(text: str) -> str:
    status_tag, _ = parse_controls(text, list(DEFAULT_SEATS))
    return status_tag


def choose_next_group_seat(
    seats: list[str],
    current_seat: str,
    next_req: str | None,
    status_tag: str,
    done_streak: list[str],
    turns_since_spoke: dict[str, int],
) -> str:
    """Select the next speaker for Phase 1/3 with DONE priority, anti-starvation, and @NEXT."""
    for s in seats:
        turns_since_spoke.setdefault(s, 0)
    turns_since_spoke[current_seat] = 0
    for s in seats:
        if s != current_seat:
            turns_since_spoke[s] = int(turns_since_spoke.get(s, 0)) + 1

    cur_idx = seats.index(current_seat)
    rr_others = [seats[(cur_idx + offset) % len(seats)] for offset in range(1, len(seats))]

    if status_tag == "DONE" and done_streak:
        for s in rr_others:
            if s not in done_streak:
                return s

    neglected = [s for s in rr_others if turns_since_spoke.get(s, 0) >= len(seats)]
    if neglected:
        return max(neglected, key=lambda s: (turns_since_spoke.get(s, 0), -rr_others.index(s)))

    if next_req and next_req in seats and next_req != current_seat:
        return next_req

    return rr_others[0]


def make_review_state(seats: list[str], max_turns: int) -> dict:
    return {
        "turn_count": 0,
        "max_turns": int(max_turns),
        "next_seat_index": 0,
        "done_streak": [],
        "turns_since_spoke": {s: 0 for s in seats},
        "run_dirs": {},
        "last_seen_seq": {s: 0 for s in seats},
        "cumulative_diff": None,
    }


def current_channel_context(state: dict) -> dict:
    if state.get("workflow") == "roundtable":
        return {
            "stage": "roundtable",
            "channel": "group",
            "channel_label": "Group Chat",
            "visible_to": list(state["seats"]),
        }
    phase = state.get("phase") or "discuss"
    if phase == "handoff":
        handoffs = state.get("handoffs") or []
        idx = int(state.get("current_handoff_index", 0))
        if 0 <= idx < len(handoffs):
            step = handoffs[idx]
            return {
                "stage": "handoff",
                "channel": step["channel"],
                "channel_label": step["channel_label"],
                "visible_to": list(step["pair"]),
                "step_index": step["index"],
                "pair": list(step["pair"]),
            }
    if phase in ("review", "done"):
        return {
            "stage": "review",
            "channel": "group:review",
            "channel_label": "Final Group Review",
            "visible_to": list(state["seats"]),
        }
    return {
        "stage": "discuss",
        "channel": "group:discuss",
        "channel_label": "Group Discussion",
        "visible_to": list(state["seats"]),
    }


def _apply_ctx(event: dict, ctx: dict) -> dict:
    event["stage"] = ctx["stage"]
    event["channel"] = ctx["channel"]
    event["channel_label"] = ctx["channel_label"]
    event["visible_to"] = list(ctx["visible_to"])
    if ctx.get("step_index") is not None:
        event["step_index"] = ctx["step_index"]
    if ctx.get("pair") is not None:
        event["pair"] = list(ctx["pair"])
    return event


def create_checkpoint(
    workspace: Path,
    turn_no: int,
    seat: str,
    allow_main: bool,
    message: str | None = None,
) -> str | None:
    validate_checkpoint_target(workspace, allow_main)
    status = run_git(workspace, "status", "--porcelain")
    if not status.stdout.strip():
        return None
    run_git(workspace, "add", "-A")
    diff_cached = run_git(workspace, "diff", "--cached", "--quiet", check=False)
    if diff_cached.returncode == 0:
        return None
    commit_args = []
    if not run_git(workspace, "config", "user.name", check=False).stdout.strip():
        commit_args += ["-c", "user.name=Council"]
    if not run_git(workspace, "config", "user.email", check=False).stdout.strip():
        commit_args += ["-c", "user.email=council@local"]
    commit_msg = message or f"council turn {turn_no} ({seat})"
    run_git(workspace, *commit_args, "commit", "-m", commit_msg, "--no-verify")
    return run_git(workspace, "rev-parse", "--short", "HEAD").stdout.strip() or None


def append_event(state: dict, event: dict, ctx: dict | None = None) -> int:
    if ctx is not None:
        _apply_ctx(event, ctx)
    elif "channel" not in event:
        _apply_ctx(event, current_channel_context(state))
    seq = int(state.get("next_seq", 1))
    event["seq"] = seq
    state.setdefault("events", []).append(event)
    state["next_seq"] = seq + 1
    state["updated"] = now_iso()
    return seq


def harvest_inbox(room_dir: Path, state: dict, target_ctx: dict | None = None) -> int:
    """Move queued watch.py notes/challenge opinions into the active channel timeline."""
    inbox = room_dir / "inbox"
    if not inbox.is_dir():
        return 0
    ctx = target_ctx or current_channel_context(state)
    seen_dir = inbox / "seen"
    added = 0
    for note in sorted(inbox.glob("*.md")):
        try:
            raw = note.read_text(encoding="utf-8", errors="replace").strip()
            seen_dir.mkdir(exist_ok=True)
            note.replace(seen_dir / note.name)
        except OSError:
            continue
        if not raw:
            continue
        if note.name.endswith("-opinion.md"):
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = None
            if isinstance(payload, dict) and payload.get("source") == "council_challenge":
                append_event(state, {
                    "type": "challenge",
                    "at": time.time(),
                    "seat": payload.get("seat"),
                    "text": str(payload.get("answer") or "").strip(),
                    "concern": payload.get("concern") or "",
                    "target": payload.get("target"),
                    "assessment": payload.get("assessment"),
                }, ctx=ctx)
                added += 1
                continue
        append_event(state, {
            "type": "human_note",
            "at": time.time(),
            "text": raw,
            "source_file": note.name,
        }, ctx=ctx)
        added += 1
    return added


def format_event(event: dict) -> str:
    etype = event.get("type")
    if etype == "human_note":
        return f"### [Human Steering Note]\n{event.get('text', '').strip()}"
    if etype == "system":
        return f"### [System Notice]\n{event.get('text', '').strip()}"
    if etype == "challenge":
        who = DISPLAY_NAMES.get(event.get("seat"), str(event.get("seat") or "Reviewer"))
        parts = [f"### [Outside Referee Assessment — {who}]"]
        concern = (event.get("concern") or "").strip()
        if concern:
            parts.append(f"Question: {concern}")
        parts.append((event.get("text") or "").strip())
        return "\n".join(parts)
    if etype == "turn":
        who = DISPLAY_NAMES.get(event.get("seat"), str(event.get("seat")))
        turn_no = event.get("peer_turn")
        if event.get("ok") is False:
            parts = [f"### [Turn {turn_no} — {who} (FAILED)]"]
            if event.get("error"):
                parts.append(f"Error: {event['error']}")
            summary = (event.get("diff_summary") or "").strip()
            if summary and summary != "(no files changed)":
                parts.append("**Files changed before failure:**\n" + summary)
            return "\n\n".join(parts)
        status_tag = event.get("status_tag") or "CONTINUE"
        header = f"### [Turn {turn_no} — {who} · {status_tag}"
        if event.get("next_seat"):
            header += f" → @{DISPLAY_NAMES.get(event['next_seat'], event['next_seat'])}"
        header += "]"
        parts = [header]
        body = (event.get("text") or "").strip()
        if body:
            parts.append(body)
        if event.get("written_files"):
            parts.append("**Written via `council-file:`:** " + ", ".join(f"`{p}`" for p in event["written_files"]))
        if event.get("rejected_files"):
            parts.append("**Rejected `council-file:` writes:**\n" + "\n".join(f"- {r}" for r in event["rejected_files"]))
        summary = (event.get("diff_summary") or "(no files changed)").strip()
        parts.append(f"**Files changed by {who} in Turn {turn_no}:**\n{summary}")
        if event.get("checkpoint"):
            parts.append(f"Checkpoint commit: `{event['checkpoint']}`")
        return "\n\n".join(parts)
    return ""


def mode_instructions(mode: str, workspace: str, read_only: bool) -> str:
    access = (
        f"This session is READ-ONLY in `{workspace}`: inspect files and discuss without editing."
        if read_only
        else f"You and the other participants directly share writable workspace `{workspace}`."
    )
    if mode == "code":
        return (
            f"{access}\n"
            "- Read files modified by prior turns directly by their full path before editing them.\n"
            "- Make concrete code/test edits directly in the workspace when appropriate; keep changes focused.\n"
            "- Do not silently revert a peer's improvements—explain why if you change their work.\n"
            "- Do NOT run `git commit` or `git push` (the orchestrator handles optional checkpoints)."
        )
    if mode == "idea":
        return (
            f"{access}\n"
            "- Collaborate on research/paper ideas in the shared workspace; maintain concrete artifacts "
            "(such as `IDEA.md`, `CRITIQUE.md`, or small validation scripts) directly in the workspace.\n"
            "- Explicitly label claims as `FACT`, `ASSUMPTION`, or `UNKNOWN`.\n"
            "- Surface fatal reviewer objections, overlap/novelty risks, and minimal falsifiable experiments.\n"
            "- Do NOT run `git commit` or `git push`."
        )
    return f"{access}\n- Collaborate directly in the shared workspace. Do NOT run `git commit` or `git push`."


def _read_plan_excerpt(workspace: Path, plan_file: str | None) -> tuple[str | None, str]:
    if not plan_file:
        return None, ""
    plan_path = workspace / plan_file
    if not plan_path.is_file():
        return ask.fwd(plan_path), ""
    text = plan_path.read_text(encoding="utf-8", errors="replace").strip()
    if len(text) > MAX_PLAN_CHARS:
        text = text[:MAX_PLAN_CHARS].rstrip() + "\n\n[plan truncated; read full file at path above]"
    return ask.fwd(plan_path), text


def _format_upstream_summaries(handoffs: list[dict], before_index: int | None = None) -> str:
    chunks: list[str] = []
    for step in handoffs:
        if before_index is not None and int(step["index"]) >= before_index:
            continue
        if step.get("status") != "done":
            continue
        title_part = f" — {step['title']}" if step.get("title") else ""
        lines = [f"### {step['channel_label']}{title_part}"]
        if step.get("summary"):
            lines.append(step["summary"].strip())
        files = step.get("files_changed_cumulative") or []
        if files:
            lines.append("Files touched: " + ", ".join(f"`{p}`" for p in files))
        cps = step.get("checkpoints") or []
        if cps:
            lines.append("Checkpoints: " + ", ".join(f"`{c}`" for c in cps))
        chunks.append("\n\n".join(lines))
    return "\n\n".join(chunks) if chunks else "(no prior completed handoff steps)"


def build_brief(state: dict, seat: str, turn_number: int, is_first_for_seat: bool) -> str:
    """Legacy flat roundtable brief."""
    seats = state["seats"]
    seat_name = DISPLAY_NAMES.get(seat, seat)
    peers = ", ".join(DISPLAY_NAMES.get(s, s) for s in seats if s != seat)
    last_seen = int(state.get("last_seen_seq", {}).get(seat, 0))
    unseen = [e for e in state.get("events", []) if int(e.get("seq", 0)) > last_seen]
    workspace = state["workspace"]
    sections: list[str] = []

    if is_first_for_seat:
        sections.append(
            f"# Council Roundtable — Turn {turn_number} ({seat_name})\n\n"
            f"You are **{seat_name}** (`{seat}`), participating in a {len(seats)}-agent round-robin dialogue "
            f"with {peers} in shared workspace `{workspace}`."
        )
        sections.append(f"## Task\n{state['task']}")
        sections.append(f"## Collaboration Rules ({state['mode']})\n{mode_instructions(state['mode'], workspace, state['read_only'])}")
        sections.append(f"## Current Workspace Files\n{workspace_tree(Path(workspace))}")
        if unseen:
            rendered = "\n\n".join(filter(None, (format_event(e) for e in unseen)))
            if rendered:
                sections.append(f"## Prior Updates\n{rendered}")
    else:
        sections.append(
            f"# Council Roundtable — Turn {turn_number} ({seat_name})\n\n"
            f"Here is what happened since your last turn in `{workspace}`:"
        )
        if unseen:
            rendered = "\n\n".join(filter(None, (format_event(e) for e in unseen)))
            if rendered:
                sections.append(rendered)
        else:
            sections.append("(No new peer updates since your last turn.)")

    sections.append(
        "## Response Format\n"
        "Respond directly to the latest points and file changes. End your reply with **exactly one** "
        "final non-blank line:\n"
        "- `STATUS: CONTINUE` — more work, edits, tests, or discussion are needed\n"
        "- `STATUS: DONE` — you agree the task and current files in the workspace are complete with no pending changes\n"
        "- `STATUS: NEED_HUMAN` — blocked on a decision, ambiguity, or input from the human user"
    )
    return "\n\n".join(sections).strip() + "\n"


def build_discuss_brief(state: dict, seat: str, turn_number: int, is_first_for_seat: bool) -> str:
    seats = state["seats"]
    seat_name = DISPLAY_NAMES.get(seat, seat)
    peers = ", ".join(DISPLAY_NAMES.get(s, s) for s in seats if s != seat)
    last_seen = int(state.get("last_seen_seq", {}).get(seat, 0))
    unseen = [
        e for e in state.get("events", [])
        if e.get("channel") == "group:discuss" and int(e.get("seq", 0)) > last_seen
    ]
    workspace = state["workspace"]
    plan_file = state.get("plan_file") or DEFAULT_PLAN_FILE
    sections: list[str] = []

    if is_first_for_seat:
        handoff_note = (
            "The user locked the 1v1 handoff order: "
            + ", ".join(f"{s['from']}->{s['to']}" for s in (state.get("handoffs") or []))
            + ". You may optionally emit a `council-handoff` JSON array matching those pairs to enrich titles, goals, deliverables, and acceptance criteria."
            if state.get("handoffs_locked")
            else (
                "Propose 1–6 sequential 1v1 handoff steps using a fenced block:\n"
                "```council-handoff\n"
                '[{"from": "gemini", "to": "codex", "title": "...", "goal": "...", "deliverables": ["..."], "acceptance": "..."}]\n'
                "```\n"
                f"Each `from` and `to` must be distinct seats from: {', '.join(seats)}."
            )
        )
        sections.append(
            f"# Council Phase 1: Group Discussion — Turn {turn_number} ({seat_name})\n\n"
            f"You are **{seat_name}** (`{seat}`), in a {len(seats)}-agent planning & debate session "
            f"with {peers} over `{workspace}`."
        )
        sections.append(f"## Task\n{state['task']}")
        sections.append(
            f"## Phase 1 Rules (Read-Only Planning · `{state['mode']}`)\n"
            f"- This session is **HARD READ-ONLY** via CLI: do NOT attempt direct file edits to the repo.\n"
            f"- To create or iteratively update `{plan_file}` (or new discussion-only markdown artifacts), "
            f"output a fenced block starting with ```` ```council-file:{plan_file} ```` "
            f"(use 4+ backticks ````` ````council-file:{plan_file} ````` if the file itself contains triple-backtick blocks!) "
            f"and ending with a matching closing fence.\n"
            f"- Pre-existing baseline files cannot be modified in Phase 1; any rejected path will be reported back.\n"
            f"- {handoff_note}\n"
            f"- Do NOT run `git commit` or `git push`."
        )
        sections.append(f"## Current Workspace Files\n{workspace_tree(Path(workspace))}")
        if unseen:
            rendered = "\n\n".join(filter(None, (format_event(e) for e in unseen)))
            if rendered:
                sections.append(f"## Prior Discussion Updates\n{rendered}")
    else:
        sections.append(
            f"# Council Phase 1: Group Discussion — Turn {turn_number} ({seat_name})\n\n"
            f"Updates in `#group:discuss` since your last turn:"
        )
        if unseen:
            rendered = "\n\n".join(filter(None, (format_event(e) for e in unseen)))
            if rendered:
                sections.append(rendered)
        else:
            sections.append("(No new peer updates since your last turn.)")

    sections.append(
        "## Response Format\n"
        f"Phase 1 finishes only when every seat says `STATUS: DONE` (with no file writes on confirming turns), "
        f"`{plan_file}` exists and is non-empty, and a valid handoff plan exists.\n"
        "End your reply with optional `NEXT: @<seat>` (to pass the floor to a peer) followed by **one** required final line:\n"
        "- `STATUS: CONTINUE` — more planning, edits to the plan, or debate needed\n"
        "- `STATUS: DONE` — plan and handoff steps are ready for user approval\n"
        "- `STATUS: NEED_HUMAN` — blocked on a decision from the human user"
    )
    return "\n\n".join(sections).strip() + "\n"


def build_handoff_brief(state: dict, step: dict, seat: str, turn_number: int, is_first_for_seat: bool) -> str:
    seat_name = DISPLAY_NAMES.get(seat, seat)
    other = next(s for s in step["pair"] if s != seat)
    other_name = DISPLAY_NAMES.get(other, other)
    last_seen = int(step.get("last_seen_seq", {}).get(seat, 0))
    unseen = [
        e for e in state.get("events", [])
        if e.get("channel") == step["channel"] and int(e.get("seq", 0)) > last_seen
    ]
    workspace = state["workspace"]
    sections: list[str] = []

    if is_first_for_seat:
        plan_abs, plan_text = _read_plan_excerpt(Path(workspace), state.get("plan_file"))
        sections.append(
            f"# Council Phase 2: 1v1 Handoff — {step['channel_label']} · Turn {turn_number} ({seat_name})\n\n"
            f"You are **{seat_name}** (`{seat}`) working in a **private 1v1 channel** with **{other_name}** (`{other}`). "
            f"Prior DM transcripts from other steps are intentionally excluded."
        )
        sections.append(f"## Task\n{state['task']}")
        sections.append(f"## Collaboration Rules ({state['mode']})\n{mode_instructions(state['mode'], workspace, state['read_only'])}")
        step_lines = [
            f"- **Step**: {step['index']} of {len(state.get('handoffs') or [])} (`{step['from']}` → `{step['to']}`)",
            f"- **Title**: {step.get('title') or ''}",
            f"- **Goal**: {step.get('goal') or ''}",
        ]
        if step.get("deliverables"):
            step_lines.append("- **Deliverables**:\n" + "\n".join(f"  - {d}" for d in step["deliverables"]))
        if step.get("acceptance"):
            step_lines.append(f"- **Acceptance**: {step['acceptance']}")
        sections.append("## Active Handoff Step Card\n" + "\n".join(step_lines))
        if plan_abs:
            plan_block = f"Plan file: `{plan_abs}`"
            if plan_text:
                plan_block += f"\n\n{plan_text}"
            sections.append(f"## Finalized Plan\n{plan_block}")
        if int(step["index"]) > 1:
            sections.append("## Prior Completed Handoff Summaries\n" + _format_upstream_summaries(state.get("handoffs") or [], before_index=int(step["index"])))
        sections.append(f"## Current Workspace Files\n{workspace_tree(Path(workspace))}")
        if unseen:
            rendered = "\n\n".join(filter(None, (format_event(e) for e in unseen)))
            if rendered:
                sections.append(f"## Messages in {step['channel_label']}\n{rendered}")
    else:
        sections.append(
            f"# Council Phase 2: 1v1 Handoff — {step['channel_label']} · Turn {turn_number} ({seat_name})\n\n"
            f"Updates in `{step['channel']}` since your last turn:"
        )
        if unseen:
            rendered = "\n\n".join(filter(None, (format_event(e) for e in unseen)))
            if rendered:
                sections.append(rendered)
        else:
            sections.append("(No new messages in this 1v1 channel since your last turn.)")

    sections.append(
        "## Response Format\n"
        f"This step finishes when both **{DISPLAY_NAMES.get(step['from'], step['from'])}** and "
        f"**{DISPLAY_NAMES.get(step['to'], step['to'])}** reply `STATUS: DONE` with no unreviewed edits.\n"
        "End your reply with **exactly one** final non-blank line:\n"
        "- `STATUS: CONTINUE` — more edits, checks, or back-and-forth needed\n"
        "- `STATUS: DONE` — this step's deliverables and acceptance criteria are met\n"
        "- `STATUS: NEED_HUMAN` — blocked on a decision from the human user"
    )
    return "\n\n".join(sections).strip() + "\n"


def build_review_brief(state: dict, review_state: dict, seat: str, turn_number: int, is_first_for_seat: bool) -> str:
    seats = state["seats"]
    seat_name = DISPLAY_NAMES.get(seat, seat)
    peers = ", ".join(DISPLAY_NAMES.get(s, s) for s in seats if s != seat)
    last_seen = int(review_state.get("last_seen_seq", {}).get(seat, 0))
    unseen = [
        e for e in state.get("events", [])
        if e.get("channel") == "group:review" and int(e.get("seq", 0)) > last_seen
    ]
    workspace = state["workspace"]
    sections: list[str] = []

    if is_first_for_seat:
        plan_abs, plan_text = _read_plan_excerpt(Path(workspace), state.get("plan_file"))
        sections.append(
            f"# Council Phase 3: Final Group Review — Turn {turn_number} ({seat_name})\n\n"
            f"You are **{seat_name}** (`{seat}`) in a **fresh cold read-only session** reviewing the finished "
            f"workspace `{workspace}` with {peers}."
        )
        sections.append(f"## Task\n{state['task']}")
        sections.append(
            "## Phase 3 Rules (Cold Read-Only Review)\n"
            "- This session is **HARD READ-ONLY** via CLI: inspect files and report concrete evidence; do NOT edit.\n"
            "- Verify deliverables against the finalized plan and cumulative diff.\n"
            "- Flag concrete defects with file paths and line references, or approve if ready."
        )
        if plan_abs:
            plan_block = f"Plan file: `{plan_abs}`"
            if plan_text:
                plan_block += f"\n\n{plan_text}"
            sections.append(f"## Finalized Plan\n{plan_block}")
        sections.append("## Completed Handoff Summaries\n" + _format_upstream_summaries(state.get("handoffs") or []))
        sections.append("## Cumulative Changes (Baseline → Final)\n" + (review_state.get("cumulative_diff") or "(no changes)"))
        if unseen:
            rendered = "\n\n".join(filter(None, (format_event(e) for e in unseen)))
            if rendered:
                sections.append(f"## Review Discussion So Far\n{rendered}")
    else:
        sections.append(
            f"# Council Phase 3: Final Group Review — Turn {turn_number} ({seat_name})\n\n"
            f"Updates in `#group:review` since your last turn:"
        )
        if unseen:
            rendered = "\n\n".join(filter(None, (format_event(e) for e in unseen)))
            if rendered:
                sections.append(rendered)
        else:
            sections.append("(No new peer updates since your last turn.)")

    sections.append(
        "## Response Format\n"
        "End your reply with optional `NEXT: @<seat>` followed by **one** required final line:\n"
        "- `STATUS: CONTINUE` — more review discussion needed\n"
        "- `STATUS: DONE` — implementation satisfies the plan with no blocking defects\n"
        "- `STATUS: NEED_HUMAN` — defects need targeted follow-up handoffs or a human decision"
    )
    return "\n\n".join(sections).strip() + "\n"


def build_ask_argv(
    state: dict,
    seat: str,
    turn_no: int,
    brief_path: Path,
    run_dir: Path,
    is_resume: bool,
    read_only_override: bool | None = None,
) -> list[str]:
    room = state["room"]
    timeout = str(state.get("turn_timeout") or DEFAULT_TIMEOUT)
    if is_resume:
        argv = ["--run-dir", str(run_dir)]
    else:
        argv = [seat, "--run-dir", str(run_dir), "--cwd", state["workspace"]]
        model = (state.get("models") or {}).get(seat)
        effort = (state.get("efforts") or {}).get(seat)
        if model:
            argv += ["--model", model]
        if effort:
            argv += ["--effort", effort]
    argv += [
        "--brief", str(brief_path),
        "--room", room,
        "--peer-mode",
        "--peer-turn", str(turn_no),
        "--no-take-notes",
        "--timeout", timeout,
    ]
    effective_read_only = bool(state.get("read_only")) if read_only_override is None else bool(read_only_override)
    if not effective_read_only:
        argv += ["--write", state["workspace"]]
        if seat == "gemini" and state.get("gemini_project_writes"):
            argv += ["--allow", "project-writes"]
        if state.get("allow_shell") and seat in ("claude", "gemini", "codebuddy"):
            argv += ["--allow", "shell"]
        if state.get("own"):
            argv += ["--own"]
    return argv


def _extract_outer_timeout(argv: list[str]) -> int:
    try:
        idx = argv.index("--timeout")
        return max(30, int(argv[idx + 1]) + 90)
    except (ValueError, IndexError):
        return DEFAULT_TIMEOUT + 90


def _kill_active_procs() -> None:
    with _ACTIVE_PROCS_LOCK:
        procs = list(_ACTIVE_PROCS)
    for proc in procs:
        if proc.poll() is None:
            ask.kill_tree(proc)


def _install_signal_handlers():
    """Install SIGINT/SIGTERM cleanup for active child ask.py processes; returns restore callback."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    previous: dict[int, object] = {}

    def _on_signal(signum, _frame):
        _kill_active_procs()
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(128 + signum)

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, _on_signal)
        except (OSError, ValueError):
            pass

    def _restore():
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass

    return _restore


def invoke_ask(argv: list[str], env: dict | None = None) -> dict:
    outer_timeout = _extract_outer_timeout(argv)
    kw: dict = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
        if WINDOWS
        else {"start_new_session": True}
    )
    proc = subprocess.Popen(
        [sys.executable, str(ASK_SCRIPT), *argv],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        **kw,
    )
    with _ACTIVE_PROCS_LOCK:
        _ACTIVE_PROCS.add(proc)
    try:
        stdout, stderr = proc.communicate(timeout=outer_timeout)
    except subprocess.TimeoutExpired:
        gone = ask.kill_tree(proc)
        note = "" if gone else f" (pid {proc.pid} could not be confirmed stopped)"
        return {"ok": False, "error": f"ask.py timed out after {outer_timeout} s{note}"}
    except BaseException:
        ask.kill_tree(proc)
        raise
    finally:
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.discard(proc)
    lines = [line.strip() for line in (stdout or "").splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    detail = (stderr or stdout or f"exit code {proc.returncode}").strip()[:400]
    return {"ok": False, "error": f"ask.py produced no JSON result: {detail}"}


def ensure_room_json(room_dir: Path, state: dict) -> None:
    room_dir.mkdir(parents=True, exist_ok=True)
    (room_dir / "runs").mkdir(exist_ok=True)
    about_path = room_dir / "room.json"
    existing = read_json(about_path, {})
    if not isinstance(existing, dict):
        existing = {}
    existing.update({
        "name": state["room"],
        "mode": "peer",
        "seats": state["seats"],
        "workspace": state["workspace"],
        "host": None,
        "created": existing.get("created") or state["created"],
    })
    write_json_atomic(about_path, existing)


def resolve_room_dir(resume_arg: str) -> Path:
    cand = Path(resume_arg)
    if cand.is_file() and cand.name == "dialogue.json":
        return cand.resolve().parent
    if cand.is_dir() and (cand / "dialogue.json").is_file():
        return cand.resolve()
    return plan_runner.room_folder(resume_arg).resolve()


def launch_watch(room: str, room_dir: Path, open_browser: bool) -> str | None:
    log_path = room_dir / "watch.log"
    cmd = [sys.executable, str(WATCH_SCRIPT), "--room", room]
    if not open_browser:
        cmd.append("--no-open")
    with open(log_path, "w", encoding="utf-8") as log_file:
        kw: dict = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
            if WINDOWS
            else {"start_new_session": True}
        )
        subprocess.Popen(
            cmd,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            **kw,
        )
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        match = re.search(r"http://127\.0\.0\.1:\d+/\S*", text)
        if match:
            return match.group(0)
        time.sleep(0.1)
    return None


def _safe_print(msg: str, stream) -> None:
    try:
        print(msg, file=stream, flush=True)
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "ascii"
        print(msg.encode(enc, errors="replace").decode(enc), file=stream, flush=True)


def log_line(msg: str, json_mode: bool) -> None:
    stream = sys.stderr if json_mode else sys.stdout
    _safe_print(msg, stream)


def strip_trailing_controls(text: str) -> str:
    lines = (text or "").splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    removed = 0
    while lines and removed < 3:
        cleaned = lines[-1].strip().strip("`*_ ").strip()
        if cleaned.startswith(("- ", "* ")):
            cleaned = cleaned[2:].strip().strip("`*_ ").strip()
        if STATUS_RE.match(cleaned) or NEXT_RE.match(cleaned):
            lines.pop()
            removed += 1
        else:
            break
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines).strip()


def print_turn_bubble(
    *,
    stage: str,
    channel_label: str,
    turn_no: int,
    seat: str,
    model: str | None,
    status_tag: str,
    next_seat: str | None,
    reply_text: str,
    written_files: list[str],
    rejected_files: list[str],
    files_changed: dict,
    checkpoint_sha: str | None,
    json_mode: bool,
    quiet: bool,
) -> None:
    if json_mode or quiet:
        return
    seat_name = DISPLAY_NAMES.get(seat, seat)
    model_part = f" ({model})" if model else ""
    next_part = f" -> @{DISPLAY_NAMES.get(next_seat, next_seat)}" if next_seat else ""
    stage_title = stage.capitalize()
    header = f"[{stage_title} · {channel_label} · Turn {turn_no}] {seat_name}{model_part} -> {status_tag}{next_part}"
    bar = "-" * min(max(len(header), 40), 76)
    out = [bar, header, bar]
    body = strip_trailing_controls(reply_text)
    if body:
        out.append(body)
    if written_files:
        out.append("  Written: " + ", ".join(written_files))
    if rejected_files:
        for r in rejected_files:
            out.append(f"  Rejected: {r}")
    changed_rels = (
        [x["rel"] for x in files_changed.get("added", [])]
        + [x["rel"] for x in files_changed.get("modified", [])]
        + [f"-{x['rel']}" for x in files_changed.get("deleted", [])]
    )
    if changed_rels:
        out.append("  Changed: " + ", ".join(changed_rels))
    if checkpoint_sha:
        out.append(f"  Checkpoint: {checkpoint_sha}")
    out.append("")
    _safe_print("\n".join(out), sys.stdout)


def print_approval_summary(room_dir: Path, state: dict, json_mode: bool) -> None:
    if json_mode:
        return
    room = state["room"]
    plan_path = ask.fwd(Path(state["workspace"]) / (state.get("plan_file") or DEFAULT_PLAN_FILE))
    handoff_path = ask.fwd(room_dir / "handoff.json")
    lines = [
        "",
        "====================================================================",
        f"[council] Phase 1 Complete — Awaiting Approval (room: {room})",
        "====================================================================",
        f"Plan file    : {plan_path}",
        f"Handoff file : {handoff_path}",
        "",
        "Planned 1v1 handoffs:",
    ]
    for step in state.get("handoffs") or []:
        lines.append(
            f"  {step['index']}. {step['channel_label']} — {step.get('title') or ''} "
            f"(max {step.get('max_turns')} turns)"
        )
    lines += [
        "",
        "Next steps:",
        f"  Approve & run Phase 2 -> 3 : python skills/council/scripts/dialogue.py --resume {room} --approve",
        f"  Revise in Phase 1          : python skills/council/scripts/dialogue.py --resume {room} --message \"...\"",
        f"  Edit handoffs first        : edit {handoff_path}, then run --resume {room} --approve",
        "",
    ]
    _safe_print("\n".join(lines), sys.stdout)


def _is_short_confirmation(body: str) -> bool:
    text = (body or "").strip()
    if not text:
        return True
    return len(text) <= 80 and bool(SHORT_CONFIRM_RE.match(text))


def build_step_summary(state: dict, step: dict) -> str:
    """Build concise formal handoff summary, walking back past short confirmation-only turns."""
    channel = step["channel"]
    pair = step["pair"]
    by_seat: dict[str, list[dict]] = {}
    for ev in state.get("events", []):
        if ev.get("type") == "turn" and ev.get("channel") == channel and ev.get("ok") is not False:
            seat = ev.get("seat")
            if seat in pair:
                by_seat.setdefault(seat, []).append(ev)
    parts: list[str] = []
    per_seat_budget = max(400, (MAX_STEP_SUMMARY_CHARS - 120) // max(len(pair), 1))
    for seat in pair:
        turns = by_seat.get(seat) or []
        if not turns:
            continue
        chosen = turns[-1]
        chosen_body = strip_trailing_controls(chosen.get("text") or "")
        if _is_short_confirmation(chosen_body):
            for cand in reversed(turns[:-1]):
                cand_body = strip_trailing_controls(cand.get("text") or "")
                if not _is_short_confirmation(cand_body):
                    chosen = cand
                    chosen_body = cand_body
                    break
        who = DISPLAY_NAMES.get(seat, seat)
        if len(chosen_body) > per_seat_budget:
            chosen_body = chosen_body[:per_seat_budget].rstrip() + "..."
        parts.append(
            f"**{who} (Turn {chosen.get('peer_turn')}):** {chosen_body}"
            if chosen_body
            else f"**{who} (Turn {chosen.get('peer_turn')}):** DONE"
        )
    summary = "\n\n".join(parts).strip()
    if len(summary) > MAX_STEP_SUMMARY_CHARS:
        summary = summary[:MAX_STEP_SUMMARY_CHARS].rstrip() + "..."
    return summary or "Step completed with unanimous DONE."


def _new_run_dir(state: dict, seat: str, turn_no: int) -> Path:
    return (
        plan_runner.council_home() / "runs" / datetime.now().strftime("%Y%m%d")
        / f"{datetime.now().strftime('%H%M%S')}-peer-{state['room']}-{seat}-t{turn_no}-{secrets.token_hex(2)}"
    )


def _execute_turn(
    *,
    room_dir: Path,
    dialogue_path: Path,
    briefs_dir: Path,
    state: dict,
    workspace: Path,
    seat: str,
    turn_no: int,
    run_dirs_map: dict[str, str],
    brief_text: str,
    ctx: dict,
    read_only_override: bool | None,
    apply_council_files: bool,
    allow_main_checkpoint: bool,
    checkpoint_msg: str | None,
    json_mode: bool,
    quiet: bool,
    progress_label: str,
) -> dict:
    """Run one serialized turn via ask.py, track active_turn, compute delta, write event."""
    seat_name = DISPLAY_NAMES.get(seat, seat)
    saved_run_dir = run_dirs_map.get(seat)
    is_resume = bool(saved_run_dir)
    run_dir = Path(saved_run_dir) if is_resume else _new_run_dir(state, seat, turn_no)

    brief_path = briefs_dir / f"t{turn_no:03d}-{seat}-brief.md"
    brief_path.write_text(brief_text, encoding="utf-8")

    state["active_turn"] = {
        "seat": seat,
        "peer_turn": turn_no,
        "stage": ctx["stage"],
        "channel": ctx["channel"],
        "channel_label": ctx["channel_label"],
        "step_index": ctx.get("step_index"),
        "pair": list(ctx["pair"]) if ctx.get("pair") is not None else None,
        "visible_to": list(ctx["visible_to"]),
        "run_dir": str(run_dir),
    }
    state["updated"] = now_iso()
    write_json_atomic(dialogue_path, state)
    log_line(f"{progress_label} {seat_name} speaking ({'resume' if is_resume else 'new'})...", json_mode)

    before = snapshot_workspace(workspace)
    argv = build_ask_argv(
        state, seat, turn_no, brief_path, run_dir,
        is_resume=is_resume, read_only_override=read_only_override,
    )
    try:
        res = invoke_ask(argv)
    finally:
        state["active_turn"] = None

    if not res.get("ok"):
        after = snapshot_workspace(workspace)
        delta = compute_delta(before, after)
        files_changed = {
            "added": delta["added"],
            "modified": delta["modified"],
            "deleted": delta["deleted"],
        }
        err = res.get("error") or "guest turn failed"
        append_event(state, {
            "type": "turn",
            "peer_turn": turn_no,
            "seat": seat,
            "round": res.get("round"),
            "run_dir": res.get("run_dir") or str(run_dir),
            "at": time.time(),
            "ok": False,
            "error": err,
            "status_tag": None,
            "next_seat": None,
            "written_files": [],
            "rejected_files": [],
            "files_changed": files_changed,
            "diff_summary": delta["summary_markdown"],
            "checkpoint": None,
            "usage": res.get("usage"),
        }, ctx=ctx)
        return {
            "ok": False,
            "error": err,
            "delta": delta,
            "files_changed": files_changed,
            "answer_text": "",
            "status_tag": None,
            "next_seat": None,
            "written_files": [],
            "rejected_files": [],
            "checkpoint": None,
            "turn_seq": None,
            "can_continue": False,
        }

    answer_path = res.get("answer")
    answer_text = ""
    if answer_path:
        try:
            answer_text = Path(answer_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            answer_text = ""

    written_files: list[str] = []
    rejected_files: list[str] = []
    if apply_council_files:
        blocks = extract_council_files(answer_text)
        if blocks:
            written_files, rejected_files = apply_discuss_files(
                workspace, state.get("baseline_files") or [], blocks
            )
            if written_files:
                created = set(state.get("created_in_discuss") or [])
                created.update(written_files)
                state["created_in_discuss"] = sorted(created)

    after = snapshot_workspace(workspace)
    delta = compute_delta(before, after)
    files_changed = {
        "added": delta["added"],
        "modified": delta["modified"],
        "deleted": delta["deleted"],
    }
    changed_count = len(delta["added"]) + len(delta["modified"]) + len(delta["deleted"])

    status_tag, next_seat = parse_controls(answer_text, state["seats"])
    if next_seat == seat:
        next_seat = None

    if res.get("can_continue"):
        run_dirs_map[seat] = res.get("run_dir") or str(run_dir)
    else:
        run_dirs_map.pop(seat, None)

    checkpoint_sha = None
    if state.get("checkpoint") and delta["has_changes"]:
        checkpoint_sha = create_checkpoint(
            workspace, turn_no, seat, allow_main_checkpoint, message=checkpoint_msg
        )

    turn_seq = append_event(state, {
        "type": "turn",
        "peer_turn": turn_no,
        "seat": seat,
        "round": res.get("round"),
        "run_dir": res.get("run_dir") or str(run_dir),
        "at": time.time(),
        "ok": True,
        "model": res.get("model"),
        "seconds": res.get("seconds"),
        "status_tag": status_tag,
        "next_seat": next_seat,
        "text": answer_text,
        "written_files": written_files,
        "rejected_files": rejected_files,
        "files_changed": files_changed,
        "diff_summary": delta["summary_markdown"],
        "checkpoint": checkpoint_sha,
        "warning": res.get("warning"),
        "usage": res.get("usage"),
    }, ctx=ctx)

    cp_note = f" checkpoint={checkpoint_sha}" if checkpoint_sha else ""
    next_note = f" next=@{next_seat}" if next_seat else ""
    log_line(
        f"{progress_label} {seat_name} -> {status_tag}{next_note} (files={changed_count}{cp_note})",
        json_mode,
    )
    print_turn_bubble(
        stage=ctx["stage"],
        channel_label=ctx["channel_label"],
        turn_no=turn_no,
        seat=seat,
        model=res.get("model"),
        status_tag=status_tag,
        next_seat=next_seat,
        reply_text=answer_text,
        written_files=written_files,
        rejected_files=rejected_files,
        files_changed=files_changed,
        checkpoint_sha=checkpoint_sha,
        json_mode=json_mode,
        quiet=quiet,
    )
    return {
        "ok": True,
        "delta": delta,
        "files_changed": files_changed,
        "answer_text": answer_text,
        "status_tag": status_tag,
        "next_seat": next_seat,
        "written_files": written_files,
        "rejected_files": rejected_files,
        "checkpoint": checkpoint_sha,
        "turn_seq": turn_seq,
        "can_continue": bool(res.get("can_continue")),
    }


def run_roundtable_dialogue(
    room_dir: Path,
    state: dict,
    *,
    allow_main_checkpoint: bool = False,
    json_mode: bool = False,
    quiet: bool = False,
) -> int:
    ensure_room_json(room_dir, state)
    dialogue_path = room_dir / "dialogue.json"
    stop_flag = room_dir / "stop.flag"
    workspace = Path(state["workspace"])
    seats = state["seats"]
    ctx = current_channel_context(state)
    state["status"] = "running"
    state["stop_reason"] = None
    state["updated"] = now_iso()
    write_json_atomic(dialogue_path, state)

    briefs_dir = room_dir / "briefs"
    briefs_dir.mkdir(exist_ok=True)
    exit_code = 0

    while True:
        harvest_inbox(room_dir, state, target_ctx=ctx)
        if stop_flag.is_file():
            state["status"] = "stopped"
            state["stop_reason"] = "stopped via stop.flag"
            state["active_turn"] = None
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[council] Stopped room '{state['room']}' (stop.flag).", json_mode)
            break

        if state["turn_count"] >= state["max_turns"]:
            state["status"] = "max_turns"
            state["stop_reason"] = f"reached max turns ({state['max_turns']})"
            state["active_turn"] = None
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[council] Reached max turns ({state['max_turns']}).", json_mode)
            break

        turn_no = state["turn_count"] + 1
        seat = seats[state["next_seat_index"]]
        seat_name = DISPLAY_NAMES.get(seat, seat)
        is_resume = bool(state.get("run_dirs", {}).get(seat))
        brief_text = build_brief(state, seat, turn_no, is_first_for_seat=not is_resume)

        outcome = _execute_turn(
            room_dir=room_dir,
            dialogue_path=dialogue_path,
            briefs_dir=briefs_dir,
            state=state,
            workspace=workspace,
            seat=seat,
            turn_no=turn_no,
            run_dirs_map=state.setdefault("run_dirs", {}),
            brief_text=brief_text,
            ctx=ctx,
            read_only_override=None,
            apply_council_files=False,
            allow_main_checkpoint=allow_main_checkpoint,
            checkpoint_msg=f"council turn {turn_no} ({seat})",
            json_mode=json_mode,
            quiet=quiet,
            progress_label=f"[turn {turn_no}/{state['max_turns']}]",
        )
        if not outcome["ok"]:
            if stop_flag.is_file():
                state["status"] = "stopped"
                state["stop_reason"] = "stopped via stop.flag"
                exit_code = 0
            else:
                state["status"] = "failed"
                state["stop_reason"] = outcome["error"]
                exit_code = 1
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[turn {turn_no}] {seat_name} FAILED: {outcome['error']}", json_mode)
            break

        state.setdefault("last_seen_seq", {})[seat] = outcome["turn_seq"] if outcome["can_continue"] else 0
        state["turn_count"] = turn_no
        state["next_seat_index"] = (state["next_seat_index"] + 1) % len(seats)
        status_tag = outcome["status_tag"]
        delta = outcome["delta"]

        if status_tag == "NEED_HUMAN":
            state["status"] = "need_human"
            state["stop_reason"] = f"{seat} requested human input on turn {turn_no}"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(
                f"[council] Paused: {seat_name} requested human input. "
                f"Resume with --resume {state['room']} --message ...",
                json_mode,
            )
            break

        if status_tag == "DONE":
            streak = list(state.get("done_streak") or [])
            if delta["has_changes"]:
                streak = [seat]
            elif seat not in streak:
                streak.append(seat)
            state["done_streak"] = streak
            if len(streak) >= len(seats):
                state["status"] = "consensus"
                state["stop_reason"] = "unanimous DONE with no pending file changes"
                state["updated"] = now_iso()
                write_json_atomic(dialogue_path, state)
                log_line(f"[council] Consensus reached on turn {turn_no}.", json_mode)
                break
        else:
            state["done_streak"] = []

        if stop_flag.is_file():
            state["status"] = "stopped"
            state["stop_reason"] = "stopped via stop.flag"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[council] Stopped room '{state['room']}' (stop.flag).", json_mode)
            break

        if state["turn_count"] >= state["max_turns"]:
            state["status"] = "max_turns"
            state["stop_reason"] = f"reached max turns ({state['max_turns']})"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[council] Reached max turns ({state['max_turns']}).", json_mode)
            break

        state["updated"] = now_iso()
        write_json_atomic(dialogue_path, state)

    return exit_code


def _recompute_total_max_turns(state: dict) -> None:
    discuss_cap = int(state.get("discuss_max_turns") or 0)
    handoff_caps = sum(int(s.get("max_turns") or state.get("handoff_max_turns") or DEFAULT_HANDOFF_MAX_TURNS) for s in (state.get("handoffs") or []))
    review_state = state.get("review_state") or {}
    review_cap = int(review_state.get("max_turns") or state.get("review_max_turns") or DEFAULT_REVIEW_MAX_TURNS)
    state["max_turns"] = max(discuss_cap + handoff_caps + review_cap, int(state.get("turn_count", 0)))


def _run_phase_discuss(
    room_dir: Path,
    dialogue_path: Path,
    briefs_dir: Path,
    stop_flag: Path,
    state: dict,
    *,
    allow_main_checkpoint: bool,
    json_mode: bool,
    quiet: bool,
) -> tuple[str, int]:
    """Run Phase 1 (discuss). Returns (outcome, exit_code) where outcome in ('continue', 'stop')."""
    workspace = Path(state["workspace"])
    seats = state["seats"]
    ctx = {
        "stage": "discuss",
        "channel": "group:discuss",
        "channel_label": "Group Discussion",
        "visible_to": list(seats),
    }
    plan_file = state.get("plan_file") or DEFAULT_PLAN_FILE
    handoff_parse_error: str | None = None

    while True:
        harvest_inbox(room_dir, state, target_ctx=ctx)
        if stop_flag.is_file():
            state["status"] = "stopped"
            state["stop_reason"] = "stopped via stop.flag"
            state["active_turn"] = None
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[council] Stopped room '{state['room']}' (stop.flag).", json_mode)
            return "stop", 0

        discuss_cap = int(state.get("discuss_max_turns") or DEFAULT_DISCUSS_MAX_TURNS)
        discuss_count = int(state.get("discuss_turn_count") or 0)
        if discuss_count >= discuss_cap:
            state["status"] = "max_turns"
            state["stop_reason"] = f"Phase 1 reached discuss max turns ({discuss_cap})"
            state["active_turn"] = None
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(
                f"[council] Phase 1 reached discuss max turns ({discuss_cap}). "
                f"Resume with --resume {state['room']} --discuss-max-turns {DEFAULT_DISCUSS_MAX_TURNS}",
                json_mode,
            )
            return "stop", 0

        turn_no = int(state.get("turn_count", 0)) + 1
        next_dturn = discuss_count + 1
        seat = seats[int(state.get("next_seat_index", 0))]
        seat_name = DISPLAY_NAMES.get(seat, seat)
        is_resume = bool(state.get("run_dirs", {}).get(seat))
        brief_text = build_discuss_brief(state, seat, turn_no, is_first_for_seat=not is_resume)

        outcome = _execute_turn(
            room_dir=room_dir,
            dialogue_path=dialogue_path,
            briefs_dir=briefs_dir,
            state=state,
            workspace=workspace,
            seat=seat,
            turn_no=turn_no,
            run_dirs_map=state.setdefault("run_dirs", {}),
            brief_text=brief_text,
            ctx=ctx,
            read_only_override=True,
            apply_council_files=True,
            allow_main_checkpoint=allow_main_checkpoint,
            checkpoint_msg=f"council discuss turn {turn_no} ({seat})",
            json_mode=json_mode,
            quiet=quiet,
            progress_label=f"[discuss {next_dturn}/{discuss_cap} · t{turn_no}]",
        )
        if not outcome["ok"]:
            if stop_flag.is_file():
                state["status"] = "stopped"
                state["stop_reason"] = "stopped via stop.flag"
                code = 0
            else:
                state["status"] = "failed"
                state["stop_reason"] = outcome["error"]
                code = 1
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[discuss t{turn_no}] {seat_name} FAILED: {outcome['error']}", json_mode)
            return "stop", code

        # Scan reply text and (only when appropriate) plan_file for council-handoff spec.
        # Once a reply overrides handoffs, later confirming turns with an untouched plan_file
        # must not silently overwrite those reply-updated handoffs with stale plan blocks.
        plan_path = workspace / plan_file
        plan_text = plan_path.read_text(encoding="utf-8", errors="replace") if plan_path.is_file() else ""
        plan_sha = hashlib.sha256(plan_text.encode("utf-8")).hexdigest() if plan_text else ""
        plan_changed = (
            plan_file in outcome["written_files"]
            or plan_sha != state.get("plan_handoff_sha")
        )
        allow_plan_fallback = (
            not state.get("handoffs")
            or state.get("handoffs_source") != "reply"
            or plan_changed
        )
        locked_handoffs = state.get("handoffs") if state.get("handoffs_locked") else None
        parsed_handoffs, parse_err, source_name = _extract_handoff_spec_with_source(
            outcome["answer_text"],
            plan_text,
            seats,
            locked_handoffs,
            max_turns=int(state.get("handoff_max_turns") or DEFAULT_HANDOFF_MAX_TURNS),
            allow_plan_fallback=allow_plan_fallback,
        )
        if parsed_handoffs is not None:
            state["handoffs"] = parsed_handoffs
            state["handoffs_source"] = source_name
            state["plan_handoff_sha"] = plan_sha
            save_handoff_file(room_dir, state)
            _recompute_total_max_turns(state)
            handoff_parse_error = None
        elif parse_err:
            handoff_parse_error = parse_err

        state.setdefault("last_seen_seq", {})[seat] = outcome["turn_seq"] if outcome["can_continue"] else 0
        state["turn_count"] = turn_no
        state["discuss_turn_count"] = next_dturn
        status_tag = outcome["status_tag"]
        delta = outcome["delta"]

        # Update done_streak before choosing next seat
        if status_tag == "DONE":
            streak = list(state.get("done_streak") or [])
            if delta["has_changes"]:
                streak = [seat]
            elif seat not in streak:
                streak.append(seat)
            state["done_streak"] = streak
        elif status_tag != "NEED_HUMAN":
            state["done_streak"] = []

        turns_since = state.setdefault("turns_since_spoke", {s: 0 for s in seats})
        next_seat = choose_next_group_seat(
            seats, seat, outcome["next_seat"], status_tag, state.get("done_streak") or [], turns_since
        )
        state["next_seat_index"] = seats.index(next_seat)

        if status_tag == "NEED_HUMAN":
            state["status"] = "need_human"
            state["stop_reason"] = f"{seat} requested human input on Phase 1 turn {turn_no}"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(
                f"[council] Paused in Phase 1: {seat_name} requested human input. "
                f"Resume with --resume {state['room']} --message ...",
                json_mode,
            )
            return "stop", 0

        if status_tag == "DONE" and len(state.get("done_streak") or []) >= len(seats):
            plan_ok = plan_path.is_file() and bool(plan_path.read_text(encoding="utf-8", errors="replace").strip())
            handoffs_ok = bool(state.get("handoffs"))
            if not plan_ok or not handoffs_ok:
                missing: list[str] = []
                if not plan_ok:
                    missing.append(f"non-empty `{plan_file}` (emit via ```` ```council-file:{plan_file} ````)")
                if not handoffs_ok:
                    detail = "valid ```` ```council-handoff ```` JSON array block"
                    if handoff_parse_error:
                        detail += f" (last error: {handoff_parse_error})"
                    missing.append(detail)
                nudge = (
                    "Phase 1 cannot complete yet even though all seats marked DONE. Missing: "
                    + "; ".join(missing)
                    + ". Please provide the missing artifact(s) before confirming `STATUS: DONE`."
                )
                append_event(state, {"type": "system", "at": time.time(), "text": nudge}, ctx=ctx)
                state["done_streak"] = []
                log_line(f"[council] Phase 1 consensus guard blocked completion: missing {'; '.join(missing)}", json_mode)
            else:
                state["plan_sha256"] = sha256_file(plan_path)
                save_handoff_file(room_dir, state)
                _recompute_total_max_turns(state)
                if state.get("auto_handoff"):
                    state["phase"] = "handoff"
                    state["current_handoff_index"] = 0
                    state["updated"] = now_iso()
                    write_json_atomic(dialogue_path, state)
                    log_line(
                        f"[council] Phase 1 complete ({plan_file}, {len(state['handoffs'])} handoff step(s)). "
                        "Auto-advancing to Phase 2.",
                        json_mode,
                    )
                    return "continue", 0
                state["phase"] = "awaiting_approval"
                state["status"] = "awaiting_approval"
                state["stop_reason"] = "Phase 1 complete; awaiting user approval of plan and handoffs"
                state["updated"] = now_iso()
                write_json_atomic(dialogue_path, state)
                print_approval_summary(room_dir, state, json_mode)
                return "stop", 0

        if stop_flag.is_file():
            state["status"] = "stopped"
            state["stop_reason"] = "stopped via stop.flag"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[council] Stopped room '{state['room']}' (stop.flag).", json_mode)
            return "stop", 0

        if state["discuss_turn_count"] >= discuss_cap:
            state["status"] = "max_turns"
            state["stop_reason"] = f"Phase 1 reached discuss max turns ({discuss_cap})"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(
                f"[council] Phase 1 reached discuss max turns ({discuss_cap}). "
                f"Resume with --resume {state['room']} --discuss-max-turns {DEFAULT_DISCUSS_MAX_TURNS}",
                json_mode,
            )
            return "stop", 0

        state["updated"] = now_iso()
        write_json_atomic(dialogue_path, state)


def _run_phase_handoffs(
    room_dir: Path,
    dialogue_path: Path,
    briefs_dir: Path,
    stop_flag: Path,
    state: dict,
    *,
    allow_main_checkpoint: bool,
    json_mode: bool,
    quiet: bool,
) -> tuple[str, int]:
    """Run Phase 2 sequential 1v1 handoff steps. Returns ('continue'|'stop', exit_code)."""
    workspace = Path(state["workspace"])
    handoffs = state.get("handoffs") or []
    if not handoffs:
        state["status"] = "failed"
        state["stop_reason"] = "No handoff steps configured for Phase 2."
        state["updated"] = now_iso()
        write_json_atomic(dialogue_path, state)
        return "stop", 1

    while int(state.get("current_handoff_index", 0)) < len(handoffs):
        idx = int(state["current_handoff_index"])
        step = handoffs[idx]
        pair = step["pair"]
        ctx = {
            "stage": "handoff",
            "channel": step["channel"],
            "channel_label": step["channel_label"],
            "visible_to": list(pair),
            "step_index": step["index"],
            "pair": list(pair),
        }
        step["status"] = "running"
        state["updated"] = now_iso()
        write_json_atomic(dialogue_path, state)

        while True:
            harvest_inbox(room_dir, state, target_ctx=ctx)
            if stop_flag.is_file():
                state["status"] = "stopped"
                state["stop_reason"] = "stopped via stop.flag"
                state["active_turn"] = None
                state["updated"] = now_iso()
                write_json_atomic(dialogue_path, state)
                log_line(f"[council] Stopped room '{state['room']}' (stop.flag).", json_mode)
                return "stop", 0

            step_cap = int(step.get("max_turns") or state.get("handoff_max_turns") or DEFAULT_HANDOFF_MAX_TURNS)
            step_count = int(step.get("turn_count") or 0)
            if step_count >= step_cap:
                state["status"] = "max_turns"
                state["stop_reason"] = f"Step {step['index']} ({step['channel_label']}) reached max turns ({step_cap})"
                state["active_turn"] = None
                state["updated"] = now_iso()
                write_json_atomic(dialogue_path, state)
                log_line(
                    f"[council] {step['channel_label']} reached max turns ({step_cap}). "
                    f"Resume with --resume {state['room']} --handoff-max-turns {DEFAULT_HANDOFF_MAX_TURNS}",
                    json_mode,
                )
                return "stop", 0

            turn_no = int(state.get("turn_count", 0)) + 1
            next_sturn = step_count + 1
            seat = pair[int(step.get("next_seat_index", 0)) % len(pair)]
            seat_name = DISPLAY_NAMES.get(seat, seat)
            step_run_dirs = step.setdefault("run_dirs", {})
            is_resume = bool(step_run_dirs.get(seat))
            brief_text = build_handoff_brief(state, step, seat, turn_no, is_first_for_seat=not is_resume)

            outcome = _execute_turn(
                room_dir=room_dir,
                dialogue_path=dialogue_path,
                briefs_dir=briefs_dir,
                state=state,
                workspace=workspace,
                seat=seat,
                turn_no=turn_no,
                run_dirs_map=step_run_dirs,
                brief_text=brief_text,
                ctx=ctx,
                read_only_override=None,
                apply_council_files=False,
                allow_main_checkpoint=allow_main_checkpoint,
                checkpoint_msg=f"council step {step['index']} turn {turn_no} ({seat})",
                json_mode=json_mode,
                quiet=quiet,
                progress_label=f"[step {step['index']} {next_sturn}/{step_cap} · t{turn_no}]",
            )
            if not outcome["ok"]:
                if stop_flag.is_file():
                    state["status"] = "stopped"
                    state["stop_reason"] = "stopped via stop.flag"
                    code = 0
                else:
                    step["status"] = "failed"
                    state["status"] = "failed"
                    state["stop_reason"] = outcome["error"]
                    code = 1
                state["updated"] = now_iso()
                write_json_atomic(dialogue_path, state)
                log_line(f"[step {step['index']} t{turn_no}] {seat_name} FAILED: {outcome['error']}", json_mode)
                return "stop", code

            step.setdefault("last_seen_seq", {s: 0 for s in pair})[seat] = (
                outcome["turn_seq"] if outcome["can_continue"] else 0
            )
            step["turn_count"] = next_sturn
            step["next_seat_index"] = (int(step.get("next_seat_index", 0)) + 1) % len(pair)
            state["turn_count"] = turn_no

            delta = outcome["delta"]
            if delta["has_changes"]:
                cum = set(step.get("files_changed_cumulative") or [])
                for item in delta["added"] + delta["modified"] + delta["deleted"]:
                    cum.add(item["rel"])
                step["files_changed_cumulative"] = sorted(cum)
            if outcome["checkpoint"]:
                step.setdefault("checkpoints", []).append(outcome["checkpoint"])

            status_tag = outcome["status_tag"]
            if status_tag == "NEED_HUMAN":
                state["status"] = "need_human"
                state["stop_reason"] = f"{seat} requested human input on Step {step['index']} turn {turn_no}"
                state["updated"] = now_iso()
                write_json_atomic(dialogue_path, state)
                log_line(
                    f"[council] Paused in {step['channel_label']}: {seat_name} requested human input. "
                    f"Resume with --resume {state['room']} --message ...",
                    json_mode,
                )
                return "stop", 0

            if status_tag == "DONE":
                streak = list(step.get("done_streak") or [])
                if delta["has_changes"]:
                    streak = [seat]
                elif seat not in streak:
                    streak.append(seat)
                step["done_streak"] = streak
                if len(streak) >= len(pair):
                    step["status"] = "done"
                    step["summary"] = build_step_summary(state, step)
                    state["current_handoff_index"] = idx + 1
                    state["updated"] = now_iso()
                    write_json_atomic(dialogue_path, state)
                    log_line(f"[council] Completed {step['channel_label']}.", json_mode)
                    break
            else:
                step["done_streak"] = []

            if stop_flag.is_file():
                state["status"] = "stopped"
                state["stop_reason"] = "stopped via stop.flag"
                state["updated"] = now_iso()
                write_json_atomic(dialogue_path, state)
                log_line(f"[council] Stopped room '{state['room']}' (stop.flag).", json_mode)
                return "stop", 0

            if step["turn_count"] >= step_cap:
                state["status"] = "max_turns"
                state["stop_reason"] = f"Step {step['index']} ({step['channel_label']}) reached max turns ({step_cap})"
                state["updated"] = now_iso()
                write_json_atomic(dialogue_path, state)
                log_line(
                    f"[council] {step['channel_label']} reached max turns ({step_cap}). "
                    f"Resume with --resume {state['room']} --handoff-max-turns {DEFAULT_HANDOFF_MAX_TURNS}",
                    json_mode,
                )
                return "stop", 0

            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)

    # All handoff steps complete -> automatically advance to Phase 3 (cold review)
    state["phase"] = "review"
    if not isinstance(state.get("review_state"), dict):
        state["review_state"] = make_review_state(
            state["seats"], int(state.get("review_max_turns") or DEFAULT_REVIEW_MAX_TURNS)
        )
    state["updated"] = now_iso()
    write_json_atomic(dialogue_path, state)
    log_line("[council] All handoff steps complete. Advancing to Phase 3: Final Group Review.", json_mode)
    return "continue", 0


def _run_phase_review(
    room_dir: Path,
    dialogue_path: Path,
    briefs_dir: Path,
    stop_flag: Path,
    state: dict,
    *,
    allow_main_checkpoint: bool,
    json_mode: bool,
    quiet: bool,
) -> tuple[str, int]:
    """Run Phase 3 cold read-only group review. Returns ('stop', exit_code)."""
    workspace = Path(state["workspace"])
    seats = state["seats"]
    review_state = state.get("review_state")
    if not isinstance(review_state, dict):
        review_state = make_review_state(seats, int(state.get("review_max_turns") or DEFAULT_REVIEW_MAX_TURNS))
        state["review_state"] = review_state
    if not review_state.get("cumulative_diff"):
        review_state["cumulative_diff"] = compute_cumulative_diff(workspace, state, room_dir)
        state["updated"] = now_iso()
        write_json_atomic(dialogue_path, state)

    ctx = {
        "stage": "review",
        "channel": "group:review",
        "channel_label": "Final Group Review",
        "visible_to": list(seats),
    }

    while True:
        harvest_inbox(room_dir, state, target_ctx=ctx)
        if stop_flag.is_file():
            state["status"] = "stopped"
            state["stop_reason"] = "stopped via stop.flag"
            state["active_turn"] = None
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[council] Stopped room '{state['room']}' (stop.flag).", json_mode)
            return "stop", 0

        review_cap = int(review_state.get("max_turns") or state.get("review_max_turns") or DEFAULT_REVIEW_MAX_TURNS)
        review_count = int(review_state.get("turn_count") or 0)
        if review_count >= review_cap:
            state["status"] = "max_turns"
            state["stop_reason"] = f"Phase 3 reached review max turns ({review_cap})"
            state["active_turn"] = None
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(
                f"[council] Phase 3 reached review max turns ({review_cap}). "
                f"Resume with --resume {state['room']} --review-max-turns {DEFAULT_REVIEW_MAX_TURNS} "
                f"or trigger targeted fixes with --resume {state['room']} --handoffs codex->claude --message \"...\"",
                json_mode,
            )
            return "stop", 0

        turn_no = int(state.get("turn_count", 0)) + 1
        next_rturn = review_count + 1
        seat = seats[int(review_state.get("next_seat_index", 0))]
        seat_name = DISPLAY_NAMES.get(seat, seat)
        r_run_dirs = review_state.setdefault("run_dirs", {})
        is_resume = bool(r_run_dirs.get(seat))
        brief_text = build_review_brief(state, review_state, seat, turn_no, is_first_for_seat=not is_resume)

        outcome = _execute_turn(
            room_dir=room_dir,
            dialogue_path=dialogue_path,
            briefs_dir=briefs_dir,
            state=state,
            workspace=workspace,
            seat=seat,
            turn_no=turn_no,
            run_dirs_map=r_run_dirs,
            brief_text=brief_text,
            ctx=ctx,
            read_only_override=True,
            apply_council_files=False,
            allow_main_checkpoint=allow_main_checkpoint,
            checkpoint_msg=None,
            json_mode=json_mode,
            quiet=quiet,
            progress_label=f"[review {next_rturn}/{review_cap} · t{turn_no}]",
        )
        if not outcome["ok"]:
            if stop_flag.is_file():
                state["status"] = "stopped"
                state["stop_reason"] = "stopped via stop.flag"
                code = 0
            else:
                state["status"] = "failed"
                state["stop_reason"] = outcome["error"]
                code = 1
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[review t{turn_no}] {seat_name} FAILED: {outcome['error']}", json_mode)
            return "stop", code

        review_state.setdefault("last_seen_seq", {s: 0 for s in seats})[seat] = (
            outcome["turn_seq"] if outcome["can_continue"] else 0
        )
        review_state["turn_count"] = next_rturn
        state["turn_count"] = turn_no
        status_tag = outcome["status_tag"]
        delta = outcome["delta"]

        if status_tag == "DONE":
            streak = list(review_state.get("done_streak") or [])
            if delta["has_changes"]:
                streak = [seat]
            elif seat not in streak:
                streak.append(seat)
            review_state["done_streak"] = streak
        elif status_tag != "NEED_HUMAN":
            review_state["done_streak"] = []

        turns_since = review_state.setdefault("turns_since_spoke", {s: 0 for s in seats})
        next_seat = choose_next_group_seat(
            seats, seat, outcome["next_seat"], status_tag, review_state.get("done_streak") or [], turns_since
        )
        review_state["next_seat_index"] = seats.index(next_seat)

        if status_tag == "NEED_HUMAN":
            state["status"] = "need_human"
            state["stop_reason"] = f"{seat} requested human input on Phase 3 review turn {turn_no}"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(
                f"[council] Paused in Phase 3: {seat_name} flagged an issue.\n"
                f"  Dispatch fix handoff : python skills/council/scripts/dialogue.py --resume {state['room']} --handoffs codex->claude --message \"...\"\n"
                f"  Continue review      : python skills/council/scripts/dialogue.py --resume {state['room']} --message \"...\"",
                json_mode,
            )
            return "stop", 0

        if status_tag == "DONE" and len(review_state.get("done_streak") or []) >= len(seats):
            state["phase"] = "done"
            state["status"] = "consensus"
            state["stop_reason"] = "Phase 3 final group review approved by all seats"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[council] Final group review approved by all seats on turn {turn_no}.", json_mode)
            return "stop", 0

        if stop_flag.is_file():
            state["status"] = "stopped"
            state["stop_reason"] = "stopped via stop.flag"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(f"[council] Stopped room '{state['room']}' (stop.flag).", json_mode)
            return "stop", 0

        if review_state["turn_count"] >= review_cap:
            state["status"] = "max_turns"
            state["stop_reason"] = f"Phase 3 reached review max turns ({review_cap})"
            state["updated"] = now_iso()
            write_json_atomic(dialogue_path, state)
            log_line(
                f"[council] Phase 3 reached review max turns ({review_cap}). "
                f"Resume with --resume {state['room']} --review-max-turns {DEFAULT_REVIEW_MAX_TURNS} "
                f"or trigger targeted fixes with --resume {state['room']} --handoffs codex->claude --message \"...\"",
                json_mode,
            )
            return "stop", 0

        state["updated"] = now_iso()
        write_json_atomic(dialogue_path, state)


def run_staged_dialogue(
    room_dir: Path,
    state: dict,
    *,
    allow_main_checkpoint: bool = False,
    json_mode: bool = False,
    quiet: bool = False,
) -> int:
    if (state.get("phase") or "discuss") not in ("discuss", "handoff", "review"):
        return 0
    ensure_room_json(room_dir, state)
    dialogue_path = room_dir / "dialogue.json"
    stop_flag = room_dir / "stop.flag"
    briefs_dir = room_dir / "briefs"
    briefs_dir.mkdir(exist_ok=True)
    state["status"] = "running"
    state["stop_reason"] = None
    state["updated"] = now_iso()
    write_json_atomic(dialogue_path, state)

    while True:
        phase = state.get("phase") or "discuss"
        if phase == "discuss":
            act, code = _run_phase_discuss(
                room_dir, dialogue_path, briefs_dir, stop_flag, state,
                allow_main_checkpoint=allow_main_checkpoint, json_mode=json_mode, quiet=quiet,
            )
        elif phase == "handoff":
            act, code = _run_phase_handoffs(
                room_dir, dialogue_path, briefs_dir, stop_flag, state,
                allow_main_checkpoint=allow_main_checkpoint, json_mode=json_mode, quiet=quiet,
            )
        elif phase == "review":
            act, code = _run_phase_review(
                room_dir, dialogue_path, briefs_dir, stop_flag, state,
                allow_main_checkpoint=allow_main_checkpoint, json_mode=json_mode, quiet=quiet,
            )
        else:
            return 0
        if act != "continue":
            return code


def run_dialogue(
    room_dir: Path,
    state: dict,
    *,
    allow_main_checkpoint: bool = False,
    json_mode: bool = False,
    quiet: bool = False,
) -> int:
    dialogue_path = room_dir / "dialogue.json"
    try:
        if state.get("workflow", "roundtable") == "staged":
            return run_staged_dialogue(
                room_dir, state, allow_main_checkpoint=allow_main_checkpoint, json_mode=json_mode, quiet=quiet
            )
        return run_roundtable_dialogue(
            room_dir, state, allow_main_checkpoint=allow_main_checkpoint, json_mode=json_mode, quiet=quiet
        )
    except (KeyboardInterrupt, SystemExit):
        if state.get("status") == "running":
            state["status"] = "stopped"
            state["stop_reason"] = "interrupted"
            state["active_turn"] = None
            state["updated"] = now_iso()
            try:
                write_json_atomic(dialogue_path, state)
            except OSError:
                pass
        raise


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Run a 3-phase staged multi-agent workflow or flat round-robin dialogue in a shared workspace."
    )
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--workspace", help="Shared working directory where all agents read and write.")
    src.add_argument("--worktree-from", help="Git repo to create a sibling council/<room> worktree from (auto-enables --checkpoint).")
    src.add_argument("--resume", help="Room id, room folder, or dialogue.json path to resume.")
    ap.add_argument("--workflow", choices=("staged", "roundtable"), default="staged",
                    help="Workflow mode: staged (default 3-phase) or roundtable (legacy flat group chat).")
    ap.add_argument("--plan-file", default=None,
                    help=f"Workspace-relative plan file for Phase 1 (default: {DEFAULT_PLAN_FILE}).")
    ap.add_argument("--handoffs", default=None,
                    help="Comma-separated 1v1 handoff steps: from->to or from->to:title (1-6 steps).")
    ap.add_argument("--auto-handoff", action="store_true",
                    help="Skip awaiting_approval pause after Phase 1 and run Phase 2 -> 3 immediately.")
    ap.add_argument("--approve", action="store_true",
                    help="Approve Phase 1 plan & handoffs and start Phase 2 (valid only with --resume in awaiting_approval).")
    ap.add_argument("--discuss-max-turns", type=int, default=None,
                    help=f"Max turns for Phase 1 group discussion (default: {DEFAULT_DISCUSS_MAX_TURNS}).")
    ap.add_argument("--handoff-max-turns", type=int, default=None,
                    help=f"Max turns per Phase 2 1v1 handoff step (default: {DEFAULT_HANDOFF_MAX_TURNS}).")
    ap.add_argument("--review-max-turns", type=int, default=None,
                    help=f"Max turns for Phase 3 final group review (default: {DEFAULT_REVIEW_MAX_TURNS}).")
    ap.add_argument("--task", help="Task prompt for a new dialogue.")
    ap.add_argument("--task-file", help="File holding the task prompt for a new dialogue.")
    ap.add_argument("--message", help="Human steering note to inject into the active channel when resuming.")
    ap.add_argument("--message-file", help="File holding the human steering note when resuming.")
    ap.add_argument("--seats", help="Comma-separated agent order (default: gemini,codex,claude).")
    ap.add_argument("--mode", choices=("code", "idea", "free"), default="code", help="Dialogue preset (default: code).")
    ap.add_argument("--read-only", action="store_true", help="Disable shared-workspace writes (default: writable in execution).")
    ap.add_argument("--allow-shell", action="store_true", help="Also pass --allow shell to claude and gemini in write mode.")
    ap.add_argument("--own", action="store_true", help="Opt in to --own setup on write rounds.")
    ap.add_argument("--max-turns", type=int, default=None,
                    help="Max turns (roundtable default: 9; on --resume adds N turns to active phase/step).")
    ap.add_argument("--turn-timeout", type=int, default=DEFAULT_TIMEOUT, help="Timeout per turn in seconds (default: 1500).")
    ap.add_argument("--room", help="Optional room id slug.")
    ap.add_argument("--checkpoint", action="store_true", help="Create a git commit checkpoint after turns that edit files.")
    ap.add_argument("--allow-main-checkpoint", action="store_true", help="Allow --checkpoint commits on main/master.")
    ap.add_argument("--model", action="append", default=[], help="Per-seat model override SEAT=MODEL (repeatable).")
    ap.add_argument("--effort", action="append", default=[], help="Per-seat effort override SEAT=LEVEL (repeatable).")
    ap.add_argument("--watch", action="store_true", help="Start watch.py in the background for live viewing.")
    ap.add_argument("--open", dest="open_browser", action="store_true", help="Open browser when launching --watch.")
    ap.add_argument("--quiet", action="store_true", help="Suppress full turn reply text in terminal output.")
    ap.add_argument("--json", action="store_true", help="Print final summary JSON line to stdout.")
    return ap


def _handle_resume(args, room_dir: Path, state: dict, message: str) -> None:
    if args.task or args.task_file:
        raise DialogueError("--task/--task-file cannot be used with --resume; use --message instead.")
    if args.seats:
        raise DialogueError("--seats cannot be changed when resuming an existing dialogue.")
    workspace = Path(state["workspace"]).resolve()
    if not workspace.is_dir():
        raise DialogueError(f"Workspace no longer exists: {workspace}")
    if state.get("checkpoint"):
        validate_checkpoint_target(workspace, args.allow_main_checkpoint)
    if args.allow_shell:
        state["allow_shell"] = True
    if args.own:
        state["own"] = True
    if args.auto_handoff:
        state["auto_handoff"] = True

    workflow = state.get("workflow") or "roundtable"
    if workflow == "roundtable":
        if args.approve:
            raise DialogueError("--approve is only valid when resuming a staged room in awaiting_approval.")
        if args.handoffs:
            raise DialogueError("--handoffs cannot be used with roundtable workflow.")
        if args.max_turns is not None:
            state["max_turns"] = int(state.get("turn_count", 0)) + args.max_turns
        elif int(state.get("turn_count", 0)) >= int(state.get("max_turns", DEFAULT_MAX_TURNS)):
            state["max_turns"] = int(state.get("turn_count", 0)) + DEFAULT_MAX_TURNS
        if message:
            append_event(state, {
                "type": "human_note",
                "at": time.time(),
                "text": message,
                "source_file": None,
            }, ctx=current_channel_context(state))
            state["done_streak"] = []
        return

    # Staged workflow resume
    phase = state.get("phase") or "discuss"
    seats = state["seats"]
    default_hcap = int(args.handoff_max_turns or state.get("handoff_max_turns") or DEFAULT_HANDOFF_MAX_TURNS)
    if args.handoff_max_turns is not None:
        state["handoff_max_turns"] = args.handoff_max_turns
    if args.review_max_turns is not None:
        state["review_max_turns"] = args.review_max_turns

    if args.approve and phase != "awaiting_approval":
        raise DialogueError(f"--approve is only valid when phase is 'awaiting_approval' (current phase: '{phase}').")

    if phase == "done":
        if args.handoffs:
            raise DialogueError(
                f"Room '{state['room']}' is already finished (phase='done'). "
                "Start a new room to run additional handoffs."
            )
        raise DialogueError(
            f"Room '{state['room']}' is already finished (phase='done'). "
            "No further turns or messages can be applied; start a new room instead."
        )

    if phase == "awaiting_approval":
        if args.approve:
            plan_file = state.get("plan_file") or DEFAULT_PLAN_FILE
            plan_path = workspace / plan_file
            if not plan_path.is_file() or not plan_path.read_text(encoding="utf-8", errors="replace").strip():
                raise DialogueError(f"Cannot approve: plan file '{plan_file}' is missing or empty in {workspace}.")
            handoff_file = room_dir / "handoff.json"
            if args.handoffs:
                state["handoffs"] = parse_handoffs_arg(args.handoffs, seats, default_hcap, start_index=1)
                state["handoffs_locked"] = True
            elif handoff_file.is_file():
                state["handoffs"] = load_handoff_file(handoff_file, seats, default_hcap)
            elif not state.get("handoffs"):
                raise DialogueError(f"Cannot approve: no handoff steps found in dialogue.json or {handoff_file}.")
            # Route any stale Phase 1 Watch inbox notes into #group:discuss BEFORE entering Phase 2,
            # so they never silently leak into the private Phase 2 Step 1 DM channel.
            discuss_ctx = {
                "stage": "discuss",
                "channel": "group:discuss",
                "channel_label": "Group Discussion",
                "visible_to": list(seats),
            }
            routed_count = harvest_inbox(room_dir, state, target_ctx=discuss_ctx)
            if routed_count:
                notice = (
                    f"Archived {routed_count} pending Phase 1 Watch note(s) into #group:discuss "
                    "on --approve so they do not leak into Phase 2 Step 1 DM. "
                    "To revise Phase 1 with notes, run --resume without --approve."
                )
                append_event(state, {"type": "system", "at": time.time(), "text": notice}, ctx=discuss_ctx)
                log_line(f"[council] {notice}", args.json)
            state["plan_sha256"] = sha256_file(plan_path)
            save_handoff_file(room_dir, state)
            state["phase"] = "handoff"
            state["current_handoff_index"] = 0
            if not isinstance(state.get("review_state"), dict):
                state["review_state"] = make_review_state(
                    seats, int(state.get("review_max_turns") or DEFAULT_REVIEW_MAX_TURNS)
                )
            _recompute_total_max_turns(state)
            if message:
                first_step = state["handoffs"][0]
                ctx = {
                    "stage": "handoff",
                    "channel": first_step["channel"],
                    "channel_label": first_step["channel_label"],
                    "visible_to": list(first_step["pair"]),
                    "step_index": first_step["index"],
                    "pair": list(first_step["pair"]),
                }
                append_event(state, {
                    "type": "human_note",
                    "at": time.time(),
                    "text": message,
                    "source_file": None,
                }, ctx=ctx)
            return

        # Without --approve: return to Phase 1 discuss!
        if args.handoffs:
            raise DialogueError("To replace handoffs at awaiting_approval, pass --approve alongside --handoffs.")
        if not message and args.discuss_max_turns is None and args.max_turns is None:
            raise DialogueError(
                f"Room '{state['room']}' is awaiting approval. Pass --approve to proceed to Phase 2, "
                "or --message \"...\" to revise in Phase 1."
            )
        state["phase"] = "discuss"
        state["done_streak"] = []
        discuss_count = int(state.get("discuss_turn_count") or 0)
        if args.discuss_max_turns is not None:
            state["discuss_max_turns"] = discuss_count + args.discuss_max_turns
        elif args.max_turns is not None:
            state["discuss_max_turns"] = discuss_count + args.max_turns
        elif discuss_count >= int(state.get("discuss_max_turns") or DEFAULT_DISCUSS_MAX_TURNS):
            state["discuss_max_turns"] = discuss_count + DEFAULT_DISCUSS_MAX_TURNS
        _recompute_total_max_turns(state)
        if message:
            append_event(state, {
                "type": "human_note",
                "at": time.time(),
                "text": message,
                "source_file": None,
            }, ctx=current_channel_context(state))
        return

    if phase == "review" and args.handoffs:
        existing = list(state.get("handoffs") or [])
        start_index = len(existing) + 1
        new_steps = parse_handoffs_arg(args.handoffs, seats, default_hcap, start_index=start_index)
        first_new_pos = len(existing)
        existing.extend(new_steps)
        state["handoffs"] = existing
        save_handoff_file(room_dir, state)
        state["current_handoff_index"] = first_new_pos
        state["phase"] = "handoff"
        state["review_state"] = make_review_state(
            seats, int(state.get("review_max_turns") or DEFAULT_REVIEW_MAX_TURNS)
        )
        _recompute_total_max_turns(state)
        if message:
            first_new = new_steps[0]
            ctx = {
                "stage": "handoff",
                "channel": first_new["channel"],
                "channel_label": first_new["channel_label"],
                "visible_to": list(first_new["pair"]),
                "step_index": first_new["index"],
                "pair": list(first_new["pair"]),
            }
            append_event(state, {
                "type": "human_note",
                "at": time.time(),
                "text": message,
                "source_file": None,
            }, ctx=ctx)
        return

    if args.handoffs:
        raise DialogueError(f"--handoffs on --resume is only valid in 'awaiting_approval' (with --approve) or 'review' (current phase: '{phase}').")

    # Standard paused resume in discuss, handoff, or review
    if phase == "discuss":
        count = int(state.get("discuss_turn_count") or 0)
        cap = int(state.get("discuss_max_turns") or DEFAULT_DISCUSS_MAX_TURNS)
        if args.discuss_max_turns is not None:
            state["discuss_max_turns"] = count + args.discuss_max_turns
        elif args.max_turns is not None:
            state["discuss_max_turns"] = count + args.max_turns
        elif count >= cap:
            state["discuss_max_turns"] = count + DEFAULT_DISCUSS_MAX_TURNS
        if message:
            append_event(state, {
                "type": "human_note",
                "at": time.time(),
                "text": message,
                "source_file": None,
            }, ctx=current_channel_context(state))
            state["done_streak"] = []
    elif phase == "handoff":
        idx = int(state.get("current_handoff_index", 0))
        handoffs = state.get("handoffs") or []
        if 0 <= idx < len(handoffs):
            step = handoffs[idx]
            count = int(step.get("turn_count") or 0)
            cap = int(step.get("max_turns") or default_hcap)
            if args.handoff_max_turns is not None:
                step["max_turns"] = count + args.handoff_max_turns
            elif args.max_turns is not None:
                step["max_turns"] = count + args.max_turns
            elif count >= cap:
                step["max_turns"] = count + DEFAULT_HANDOFF_MAX_TURNS
            if message:
                append_event(state, {
                    "type": "human_note",
                    "at": time.time(),
                    "text": message,
                    "source_file": None,
                }, ctx=current_channel_context(state))
                step["done_streak"] = []
    elif phase == "review":
        review_state = state.get("review_state")
        if not isinstance(review_state, dict):
            review_state = make_review_state(seats, int(state.get("review_max_turns") or DEFAULT_REVIEW_MAX_TURNS))
            state["review_state"] = review_state
        count = int(review_state.get("turn_count") or 0)
        cap = int(review_state.get("max_turns") or state.get("review_max_turns") or DEFAULT_REVIEW_MAX_TURNS)
        if args.review_max_turns is not None:
            review_state["max_turns"] = count + args.review_max_turns
        elif args.max_turns is not None:
            review_state["max_turns"] = count + args.max_turns
        elif count >= cap:
            review_state["max_turns"] = count + DEFAULT_REVIEW_MAX_TURNS
        if message:
            append_event(state, {
                "type": "human_note",
                "at": time.time(),
                "text": message,
                "source_file": None,
            }, ctx=current_channel_context(state))
            review_state["done_streak"] = []
    _recompute_total_max_turns(state)


def _validate_positive_flags(args) -> str | None:
    for name, val in (
        ("--max-turns", args.max_turns),
        ("--discuss-max-turns", args.discuss_max_turns),
        ("--handoff-max-turns", args.handoff_max_turns),
        ("--review-max-turns", args.review_max_turns),
        ("--turn-timeout", args.turn_timeout),
    ):
        if val is not None and val < 1:
            return f"{name} must be >= 1"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    flag_err = _validate_positive_flags(args)
    if flag_err:
        print(f"Error: {flag_err}", file=sys.stderr)
        return 2
    if os.environ.get("COUNCIL_GUEST") or os.environ.get("JURY_GUEST"):
        err = "this agent was itself called as a council guest and cannot launch dialogue.py"
        if args.json:
            print(json.dumps({"ok": False, "error": err}))
        else:
            print(f"Error: {err}", file=sys.stderr)
        return 2

    lock: list[Path] | Path | None = None
    restore_signals = _install_signal_handlers()
    try:
        if args.resume:
            room_dir = resolve_room_dir(args.resume)
            state = read_json(room_dir / "dialogue.json")
            if not isinstance(state, dict) or not state.get("workspace") or not state.get("seats"):
                raise DialogueError(f"No readable dialogue.json found in {room_dir}.")
            message = load_text_arg(args.message, args.message_file, "message")
            workspace_path = Path(state["workspace"]).resolve()
            lock = acquire_workspace_locks(room_dir, workspace_path)
            _handle_resume(args, room_dir, state, message)
            if "codex" in state["seats"] and (
                state.get("read_only")
                or (state.get("workflow") == "staged" and state.get("phase") in ("discuss", "review"))
            ):
                codex_cfg = ask.codex_project_config(workspace_path)
                if codex_cfg:
                    raise DialogueError(
                        f"{codex_cfg} has its own Codex config (.codex/config.toml), which may start MCP servers "
                        "that read-only Codex rounds cannot switch off. Remove codex from --seats or use another workspace."
                    )
            (room_dir / "stop.flag").unlink(missing_ok=True)
            write_json_atomic(room_dir / "dialogue.json", state)
        else:
            if args.approve:
                raise DialogueError("--approve is only valid with --resume.")
            task = load_text_arg(args.task, args.task_file, "task")
            if not task:
                raise DialogueError("--task or --task-file is required for a new dialogue.")
            if args.message or args.message_file:
                raise DialogueError("--message/--message-file is only valid with --resume.")
            seats = parse_seats(args.seats)
            models = parse_seat_kv(args.model, "--model", seats)
            efforts = parse_seat_kv(args.effort, "--effort", seats)
            workflow = args.workflow
            if workflow == "roundtable" and args.handoffs:
                raise DialogueError("--handoffs is only supported with --workflow staged.")
            default_room = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{plan_runner.slug(task[:40])}"
            room = plan_runner.slug(args.room or default_room)
            room_dir = plan_runner.room_folder(room).resolve()
            if (room_dir / "dialogue.json").is_file():
                raise DialogueError(f"Room '{room}' already exists at {room_dir}. Pass --resume {room} or a new --room.")

            worktree_repo = None
            worktree_branch = None
            checkpoint = args.checkpoint
            if args.worktree_from:
                workspace, repo_root, worktree_branch = create_sibling_worktree(args.worktree_from, room)
                worktree_repo = ask.fwd(repo_root)
                checkpoint = True
            else:
                workspace = Path(args.workspace).resolve()
                workspace.mkdir(parents=True, exist_ok=True)

            # Fail fast on gemini/agy subfolder boundaries even in staged mode where Phase 1 is read-only
            gemini_project_writes = validate_workspace(workspace, seats, args.read_only)
            if "codex" in seats and (args.read_only or workflow == "staged"):
                codex_cfg = ask.codex_project_config(workspace)
                if codex_cfg:
                    raise DialogueError(
                        f"{codex_cfg} has its own Codex config (.codex/config.toml), which may start MCP servers "
                        "that read-only Codex rounds cannot switch off. Remove codex from --seats or use another workspace."
                    )
            if checkpoint:
                validate_checkpoint_target(workspace, args.allow_main_checkpoint)

            initial_snap = snapshot_workspace(workspace)
            baseline_files = sorted(initial_snap.keys())
            baseline_keys = {_path_key(p) for p in baseline_files}

            plan_file: str | None = None
            if workflow == "staged":
                raw_plan = args.plan_file if args.plan_file is not None else DEFAULT_PLAN_FILE
                try:
                    plan_file, _ = normalize_rel_path(workspace, raw_plan)
                except ValueError as exc:
                    raise DialogueError(f"Invalid --plan-file '{raw_plan}': {exc}")
                if _path_key(plan_file) in baseline_keys:
                    raise DialogueError(
                        f"--plan-file '{plan_file}' already exists in workspace baseline; "
                        "choose a new relative path so Phase 1 never overwrites baseline files."
                    )

            baseline_git_head: str | None = None
            if is_git_repo(workspace):
                head_proc = run_git(workspace, "rev-parse", "HEAD", check=False)
                if head_proc.returncode == 0 and head_proc.stdout.strip():
                    baseline_git_head = head_proc.stdout.strip()

            discuss_max = args.discuss_max_turns if args.discuss_max_turns is not None else DEFAULT_DISCUSS_MAX_TURNS
            handoff_max = args.handoff_max_turns if args.handoff_max_turns is not None else DEFAULT_HANDOFF_MAX_TURNS
            review_max = args.review_max_turns if args.review_max_turns is not None else DEFAULT_REVIEW_MAX_TURNS

            locked_steps: list[dict] = []
            handoffs_locked = False
            if workflow == "staged" and args.handoffs:
                locked_steps = parse_handoffs_arg(args.handoffs, seats, handoff_max, start_index=1)
                handoffs_locked = True

            lock = acquire_workspace_locks(room_dir, workspace)
            if baseline_git_head is None:
                save_baseline_snapshot(room_dir, initial_snap)

            now = now_iso()
            if workflow == "roundtable":
                total_max = args.max_turns if args.max_turns is not None else DEFAULT_MAX_TURNS
                state = {
                    "version": 2,
                    "workflow": "roundtable",
                    "phase": "roundtable",
                    "room": room,
                    "mode": args.mode,
                    "workspace": ask.fwd(workspace),
                    "worktree_repo": worktree_repo,
                    "worktree_branch": worktree_branch,
                    "seats": seats,
                    "read_only": bool(args.read_only),
                    "allow_shell": bool(args.allow_shell),
                    "own": bool(args.own),
                    "checkpoint": bool(checkpoint),
                    "gemini_project_writes": bool(gemini_project_writes),
                    "plan_file": None,
                    "plan_sha256": None,
                    "baseline_files": baseline_files,
                    "baseline_git_head": baseline_git_head,
                    "created_in_discuss": [],
                    "discuss_max_turns": 0,
                    "discuss_turn_count": 0,
                    "handoff_max_turns": 0,
                    "review_max_turns": 0,
                    "auto_handoff": False,
                    "handoffs_locked": False,
                    "turns_since_spoke": {s: 0 for s in seats},
                    "handoffs": [],
                    "current_handoff_index": 0,
                    "review_state": None,
                    "active_turn": None,
                    "max_turns": total_max,
                    "turn_timeout": args.turn_timeout,
                    "models": models,
                    "efforts": efforts,
                    "task": task,
                    "created": now,
                    "updated": now,
                    "status": "running",
                    "stop_reason": None,
                    "turn_count": 0,
                    "next_seat_index": 0,
                    "done_streak": [],
                    "run_dirs": {},
                    "last_seen_seq": {s: 0 for s in seats},
                    "next_seq": 1,
                    "events": [],
                }
            else:
                state = {
                    "version": 2,
                    "workflow": "staged",
                    "phase": "discuss",
                    "room": room,
                    "mode": args.mode,
                    "workspace": ask.fwd(workspace),
                    "worktree_repo": worktree_repo,
                    "worktree_branch": worktree_branch,
                    "seats": seats,
                    "read_only": bool(args.read_only),
                    "allow_shell": bool(args.allow_shell),
                    "own": bool(args.own),
                    "checkpoint": bool(checkpoint),
                    "gemini_project_writes": bool(gemini_project_writes),
                    "plan_file": plan_file,
                    "plan_sha256": None,
                    "baseline_files": baseline_files,
                    "baseline_git_head": baseline_git_head,
                    "created_in_discuss": [],
                    "discuss_max_turns": discuss_max,
                    "discuss_turn_count": 0,
                    "handoff_max_turns": handoff_max,
                    "review_max_turns": review_max,
                    "auto_handoff": bool(args.auto_handoff),
                    "handoffs_locked": handoffs_locked,
                    "turns_since_spoke": {s: 0 for s in seats},
                    "handoffs": locked_steps,
                    "current_handoff_index": 0,
                    "review_state": make_review_state(seats, review_max),
                    "active_turn": None,
                    "max_turns": discuss_max + sum(int(s["max_turns"]) for s in locked_steps) + review_max,
                    "turn_timeout": args.turn_timeout,
                    "models": models,
                    "efforts": efforts,
                    "task": task,
                    "created": now,
                    "updated": now,
                    "status": "running",
                    "stop_reason": None,
                    "turn_count": 0,
                    "next_seat_index": 0,
                    "done_streak": [],
                    "run_dirs": {},
                    "last_seen_seq": {s: 0 for s in seats},
                    "next_seq": 1,
                    "events": [],
                }
                if locked_steps:
                    save_handoff_file(room_dir, state)

            ensure_room_json(room_dir, state)
            write_json_atomic(room_dir / "dialogue.json", state)

        watch_url = None
        if args.watch or args.open_browser:
            watch_url = launch_watch(state["room"], room_dir, args.open_browser)
            if watch_url:
                log_line(f"[council] Live room: {watch_url}", args.json)
            else:
                log_line(f"[council] Started watch.py (see {room_dir / 'watch.log'}).", args.json)

        log_line(
            f"[council] Room '{state['room']}' | workflow={state.get('workflow', 'roundtable')} | "
            f"phase={state.get('phase', 'roundtable')} | seats={','.join(state['seats'])} | "
            f"mode={state['mode']} | workspace={state['workspace']}",
            args.json,
        )
        code = run_dialogue(
            room_dir,
            state,
            allow_main_checkpoint=args.allow_main_checkpoint,
            json_mode=args.json,
            quiet=args.quiet,
        )
        handoffs = state.get("handoffs") or []
        summary = {
            "ok": code == 0,
            "room": state["room"],
            "room_dir": str(room_dir),
            "workspace": state["workspace"],
            "worktree_branch": state.get("worktree_branch"),
            "workflow": state.get("workflow", "roundtable"),
            "phase": state.get("phase", "roundtable"),
            "plan_file": state.get("plan_file"),
            "handoffs_completed": sum(1 for s in handoffs if s.get("status") == "done"),
            "handoffs_total": len(handoffs),
            "status": state["status"],
            "stop_reason": state["stop_reason"],
            "turn_count": state["turn_count"],
            "max_turns": state["max_turns"],
            "seats": state["seats"],
            "watch_url": watch_url,
        }
        if args.json:
            print(json.dumps(summary))
        return code
    except DialogueError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        _kill_active_procs()
        if args.json:
            print(json.dumps({"ok": False, "error": "interrupted"}))
        else:
            print("Error: interrupted", file=sys.stderr)
        return 130
    finally:
        restore_signals()
        if lock is not None:
            release_workspace_lock(lock)


if __name__ == "__main__":
    sys.exit(main())
