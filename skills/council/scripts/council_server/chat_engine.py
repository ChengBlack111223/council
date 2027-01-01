"""Unified v2 multi-agent chat engine with routing, staged workflow, legacy compat, and workspace tools."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, nullcontext
import base64
import copy
from datetime import datetime
import difflib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterable

from . import board_protocol
from .board_coordinator import BoardCoordinator
from . import checkpoints
from . import providers as prov_mod
from . import questions
from . import roster
from .settings_store import SettingsStore
from . import sse
from . import worktree_dag

WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if WINDOWS else 0

DEFAULT_PLAN_FILE = "COUNCIL_PLAN.md"
MAX_DIFF_TOTAL_CHARS = 60_000
MAX_REVIEW_DIFF_CHARS = 12_000
MAX_JUDGE_DIFF_CHARS = 10_000
MAX_FILE_VIEW_BYTES = 256 * 1024
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
AUTO_CHECKPOINT_THROTTLE_SEC = 45.0
MAX_DELEGATION_HOPS = 4
AUTO_COMPACT_RATIO = 0.80
AUTO_COMPACT_FALLBACK_TOKENS = 180_000
MAX_AUTO_COMPACT_SNAPSHOTS = 6
COMPACT_EMERGENCY_BUDGET_CHARS = 6000
VALID_ROUTING_MODES = ("board", "compare")
VALID_PRESENCE_DISPATCH = ("lead", "roundtable")
VALID_ATTACHMENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_DATA_URI_RE = re.compile(r"^data:([A-Za-z0-9.+/-]+);base64,(.*)$", re.DOTALL | re.IGNORECASE)
SAFE_ATTACHMENT_EXT_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".pdf": "application/pdf",
    ".py": "text/plain; charset=utf-8",
    ".js": "text/plain; charset=utf-8",
    ".ts": "text/plain; charset=utf-8",
    ".tsx": "text/plain; charset=utf-8",
    ".jsx": "text/plain; charset=utf-8",
    ".css": "text/plain; charset=utf-8",
    ".html": "text/plain; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".yaml": "text/yaml; charset=utf-8",
    ".yml": "text/yaml; charset=utf-8",
    ".toml": "text/plain; charset=utf-8",
    ".sql": "text/plain; charset=utf-8",
    ".sh": "text/plain; charset=utf-8",
    ".ps1": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".diff": "text/plain; charset=utf-8",
    ".patch": "text/plain; charset=utf-8",
    ".go": "text/plain; charset=utf-8",
    ".rs": "text/plain; charset=utf-8",
    ".java": "text/plain; charset=utf-8",
    ".c": "text/plain; charset=utf-8",
    ".cpp": "text/plain; charset=utf-8",
    ".h": "text/plain; charset=utf-8",
}
_IMAGE_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
SKIP_DIRS = {".git", "council-compare", ".council-worktrees", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build", ".next"}

_BRAND_SCRUB_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"DeepSeek(?:[-_./ ]?(?:[VvRr]?\d+(?:\.\d+)*|pro|flash|chat|reasoner|coder|lite|mini|max))*|"
    r"GLM(?:[-_./ ]?(?:\d+(?:\.\d+)*|pro|flash|air|plus|lite|turbo))*|"
    r"Kimi(?:[-_./ ]?(?:[Kk]?\d+(?:\.\d+)*|pro|thinking|latest))*|"
    r"MiniMax(?:[-_./ ]?(?:[Mm]?\d+(?:\.\d+)*|pro|abab[\d.]+))*|"
    r"Gemini(?:[-_./ ]?(?:\d+(?:\.\d+)*|pro|flash|ultra|lite|exp|preview))*|"
    r"Antigravity|"
    r"(?:OpenAI )?Codex|"
    r"GPT[-_./ ]?(?:\d+(?:\.\d+)*|o\d+)(?:[-_./ ](?:mini|turbo|pro|nano|codex|preview))*|"
    r"Claude(?:[-_./ ]?(?:Code|Opus|Sonnet|Haiku|\d+(?:\.\d+)*))*|"
    r"(?:Tencent )?CodeBuddy|"
    r"Qwen(?:[-_./ ]?(?:\d+(?:\.\d+)*|max|plus|turbo|coder|instruct))*|"
    r"Hunyuan(?:[-_./ ]?(?:\d+(?:\.\d+)*|pro|turbo|lite|t1))*|"
    r"OpenAI|Anthropic|Tencent|Zhipu|Moonshot"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def normalize_routing_mode(raw: str | None) -> tuple[str, str | None]:
    """Normalize v5 dual-mode routing and legacy aliases into (mode, inferred_presence_dispatch)."""
    val = (raw or "").strip().lower()
    if val == "":
        return ("board", "lead")
    if val == "board":
        return ("board", None)
    if val == "compare":
        return ("compare", None)
    if val == "group_discussion":
        return ("board", "roundtable")
    if val in ("mention_or_lead", "staged"):
        return ("board", "lead")
    if val == "parallel_roundtable":
        return ("compare", None)
    raise EngineError(
        f"Invalid routing_mode '{raw}'. Must be one of: {', '.join(VALID_ROUTING_MODES)}.",
        400,
    )


def _normalize_presence_dispatch(raw: Any, default: str = "lead") -> str:
    if raw is None or not str(raw).strip():
        return default
    val = str(raw).strip().lower()
    if val not in VALID_PRESENCE_DISPATCH:
        raise EngineError(
            f"presence_dispatch must be one of: {', '.join(VALID_PRESENCE_DISPATCH)}.",
            400,
        )
    return val


def _clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def mark_blockers_resolved(
    room: dict[str, Any],
    *,
    member_id: str | None = None,
    seqs: Iterable[int] | None = None,
    up_to_seq: int | None = None,
    include_signal_types: tuple[str, ...] = ("health", "blocker"),
) -> list[int]:
    """Persist resolved health/blocker message seqs on room['resolved_blocker_seqs']."""
    existing: set[int] = {
        int(x)
        for x in (room.get("resolved_blocker_seqs") or [])
        if isinstance(x, int) and not isinstance(x, bool) and x > 0
    }
    before = set(existing)
    if seqs is not None:
        for x in seqs:
            if isinstance(x, int) and not isinstance(x, bool) and x > 0:
                existing.add(int(x))
    if member_id is not None or (seqs is None and up_to_seq is not None):
        sig_set = {str(s or "").strip().lower() for s in include_signal_types if s}
        for msg in room.get("messages") or []:
            if not isinstance(msg, dict):
                continue
            seq = msg.get("seq")
            if not isinstance(seq, int) or isinstance(seq, bool) or seq <= 0:
                continue
            sig = str(msg.get("signal") or "").strip().lower()
            if sig not in sig_set:
                continue
            if up_to_seq is not None and seq > up_to_seq:
                continue
            if member_id is not None and msg.get("member_id") != member_id:
                continue
            existing.add(int(seq))
    merged = sorted(existing)
    room["resolved_blocker_seqs"] = merged
    return sorted(existing - before)


def default_unattended_state() -> dict[str, Any]:
    """Default unattended mode state (time limit only; no spend limits)."""
    return {
        "enabled": False,
        "status": "idle",  # idle | running | paused | completed | stopped
        "started_at": None,
        "ends_at": None,
        "ended_at": None,
        "stop_reason": None,
        "checkin_interval_sec": 900,
        "checkin_paused": False,
        "next_checkin_at": None,
        "last_checkin_at": None,
        "director_member_id": None,
    }


def ensure_unattended_state(room: dict[str, Any]) -> dict[str, Any]:
    base = default_unattended_state()
    cur = room.get("unattended")
    if isinstance(cur, dict):
        for k, v in base.items():
            cur.setdefault(k, v)
        return cur
    room["unattended"] = base
    return base


def _match_step_idx(entry: dict[str, Any], target_idx: int) -> bool:
    raw = entry.get("step_index") if "step_index" in entry else entry.get("index")
    if raw is None:
        return False
    try:
        return int(raw) == int(target_idx)
    except (TypeError, ValueError):
        return False


def pick_cross_family_reviewer(
    members: list[dict[str, Any]],
    author_id: str,
    active_ids: set[str],
) -> dict[str, Any] | None:
    """Pick the best healthy non-author reviewer, preferring a different model family and idle state."""
    author = roster.find_member(members, author_id)
    author_family = (
        prov_mod.infer_model_family(str(author.get("driver_id") or ""), author.get("model"))
        if author
        else ""
    )
    candidates = [
        m
        for m in roster.routable_members(members)
        if m.get("id") != author_id and (m.get("health_state") or "ok") == "ok"
    ]
    if not candidates:
        return None
    candidates.sort(
        key=lambda m: (
            prov_mod.infer_model_family(str(m.get("driver_id") or ""), m.get("model")) == author_family,
            m["id"] in active_ids,
            int(m.get("review_count") or 0),
            float(m.get("last_reviewed_at") or 0.0),
        )
    )
    return candidates[0]
COUNCIL_FILE_OPEN_RE = re.compile(r"^(`{3,})council-file:([^\n]+?)\s*$")
COUNCIL_HANDOFF_OPEN_RE = re.compile(r"^(`{3,})council-handoff\s*$")
WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class EngineError(Exception):
    """Operational or validation error mapped to clean HTTP status codes."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:48] or "room"


def _atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{secrets.token_hex(3)}.tmp")
    try:
        tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return default


def _confine_workspace_path(workspace: Path, raw_rel: str) -> tuple[str, Path]:
    root = workspace.resolve()
    text = (raw_rel or "").strip()
    if "\x00" in text:
        raise EngineError("Invalid path (NUL byte).", 400)
    if text.startswith(("/", "\\")) or WIN_DRIVE_RE.match(text):
        raise EngineError("Absolute paths are not allowed.", 403)
    if PureWindowsPath(text).is_absolute() or Path(text).is_absolute():
        raise EngineError("Absolute paths are not allowed.", 403)
    posix = text.replace("\\", "/")
    parts = [p for p in posix.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise EngineError("Path traversal ('..') is not allowed.", 403)
    cur = root
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            try:
                cur.resolve().relative_to(root)
            except (ValueError, OSError) as exc:
                raise EngineError("Symlink escapes workspace.", 403) from exc
    resolved = cur.resolve()
    try:
        resolved.relative_to(root)
    except (ValueError, OSError) as exc:
        raise EngineError("Path escapes workspace.", 403) from exc
    return "/".join(parts), resolved


def _snapshot_files(workspace: Path) -> dict[str, dict[str, Any]]:
    root = workspace.resolve()
    snap: dict[str, dict[str, Any]] = {}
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
                    cand.resolve().relative_to(root)
                except (ValueError, OSError):
                    continue
            kept.append(d)
        dirnames[:] = kept
        for fname in sorted(filenames):
            full = cur / fname
            if full.is_symlink():
                try:
                    full.resolve().relative_to(root)
                except (ValueError, OSError):
                    continue
            if not full.is_file():
                continue
            try:
                rel = full.relative_to(root).as_posix()
                data = full.read_bytes()
            except OSError:
                continue
            lines = None
            if len(data) <= 256 * 1024 and cached_bytes + len(data) <= 10 * 1024 * 1024 and b"\x00" not in data:
                try:
                    lines = data.decode("utf-8").splitlines(keepends=True)
                    cached_bytes += len(data)
                except UnicodeDecodeError:
                    lines = None
            import hashlib

            snap[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "lines": lines, "size": len(data)}
    return snap


def _diff_snapshots(before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]], *, exclude: set[str] | None = None) -> dict[str, Any]:
    excl = {p.lower() if WINDOWS else p for p in (exclude or set())}

    def kept(rel: str) -> bool:
        return (rel.lower() if WINDOWS else rel) not in excl

    b_keys = {k for k in before if kept(k)}
    a_keys = {k for k in after if kept(k)}
    added = sorted(a_keys - b_keys)
    deleted = sorted(b_keys - a_keys)
    modified = sorted(k for k in (b_keys & a_keys) if before[k]["sha256"] != after[k]["sha256"])

    files: list[dict[str, Any]] = []
    total_add = 0
    total_del = 0
    total_chars = 0
    truncated = False

    def build_entry(rel: str, status: str, old_lines, new_lines) -> None:
        nonlocal total_add, total_del, total_chars, truncated
        if old_lines is None or new_lines is None:
            patch = f"--- a/{rel}\n+++ b/{rel}\n[binary or large file {status}]\n"
            adds, dels = 0, 0
        else:
            from_name = "/dev/null" if status == "added" else f"a/{rel}"
            to_name = "/dev/null" if status == "deleted" else f"b/{rel}"
            diff_lines = list(difflib.unified_diff(old_lines, new_lines, fromfile=from_name, tofile=to_name, n=3))
            patch = "".join(diff_lines)
            adds = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
            dels = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
        total_add += adds
        total_del += dels
        if total_chars + len(patch) > MAX_DIFF_TOTAL_CHARS:
            remaining = max(0, MAX_DIFF_TOTAL_CHARS - total_chars)
            patch = patch[:remaining] + ("\n[diff truncated]" if remaining > 0 else "")
            truncated = True
        total_chars += len(patch)
        files.append({"path": rel, "status": status, "additions": adds, "deletions": dels, "patch": patch})

    for rel in added:
        build_entry(rel, "added", [], after[rel].get("lines"))
    for rel in modified:
        build_entry(rel, "modified", before[rel].get("lines"), after[rel].get("lines"))
    for rel in deleted:
        build_entry(rel, "deleted", before[rel].get("lines"), [])

    return {
        "files": files,
        "total_additions": total_add,
        "total_deletions": total_del,
        "truncated": truncated,
    }


def _parse_git_diff_output(diff_text: str, untracked_paths: list[str], workspace: Path, *, exclude: set[str] | None = None) -> dict[str, Any]:
    excl = {p.lower() if WINDOWS else p for p in (exclude or set())}

    def is_excluded(rel: str) -> bool:
        return (rel.lower() if WINDOWS else rel) in excl

    files: list[dict[str, Any]] = []
    total_add = 0
    total_del = 0
    total_chars = 0
    truncated = False

    sections = re.split(r"(?=^diff --git )", diff_text or "", flags=re.M)
    for sec in sections:
        if not sec.strip().startswith("diff --git "):
            continue
        header = sec.splitlines()[0]
        m = re.match(r"^diff --git a/(.+?) b/(.+?)$", header)
        rel = m.group(2) if m else "unknown"
        if is_excluded(rel):
            continue
        status = "modified"
        if "\nnew file mode " in sec or "\n--- /dev/null" in sec:
            status = "added"
        elif "\ndeleted file mode " in sec or "\n+++ /dev/null" in sec:
            status = "deleted"
        adds = sum(1 for ln in sec.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
        dels = sum(1 for ln in sec.splitlines() if ln.startswith("-") and not ln.startswith("---"))
        total_add += adds
        total_del += dels
        patch = sec
        if total_chars + len(patch) > MAX_DIFF_TOTAL_CHARS:
            remaining = max(0, MAX_DIFF_TOTAL_CHARS - total_chars)
            patch = patch[:remaining] + ("\n[diff truncated]" if remaining > 0 else "")
            truncated = True
        total_chars += len(patch)
        files.append({"path": rel, "status": status, "additions": adds, "deletions": dels, "patch": patch})

    seen_paths = {f["path"] for f in files}
    for rel in sorted(untracked_paths):
        if rel in seen_paths or is_excluded(rel):
            continue
        full = workspace / rel
        if not full.is_file():
            continue
        try:
            raw = full.read_bytes()
            if len(raw) <= 256 * 1024 and b"\x00" not in raw:
                lines = raw.decode("utf-8", errors="replace").splitlines(keepends=True)
                diff_lines = list(difflib.unified_diff([], lines, fromfile="/dev/null", tofile=f"b/{rel}", n=3))
                patch = "".join(diff_lines)
                adds = len(lines)
            else:
                patch = f"--- /dev/null\n+++ b/{rel}\n[binary or large untracked file]\n"
                adds = 0
        except OSError:
            continue
        total_add += adds
        if total_chars + len(patch) > MAX_DIFF_TOTAL_CHARS:
            remaining = max(0, MAX_DIFF_TOTAL_CHARS - total_chars)
            patch = patch[:remaining] + ("\n[diff truncated]" if remaining > 0 else "")
            truncated = True
        total_chars += len(patch)
        files.append({"path": rel, "status": "added", "additions": adds, "deletions": 0, "patch": patch})

    return {
        "files": files,
        "total_additions": total_add,
        "total_deletions": total_del,
        "truncated": truncated,
    }


def _extract_fenced_blocks(text: str, opener_re: re.Pattern[str]) -> list[tuple[str | None, str]]:
    """Extract column-0 fenced blocks honoring opening backtick length."""
    lines = (text or "").splitlines()
    blocks: list[tuple[str | None, str]] = []
    i = 0
    while i < len(lines):
        m = opener_re.match(lines[i])
        if not m:
            i += 1
            continue
        fence = m.group(1)
        label = m.group(2).strip() if m.lastindex and m.lastindex >= 2 else None
        close_re = re.compile(rf"^`{{{len(fence)},}}\s*$")
        body: list[str] = []
        i += 1
        closed = False
        while i < len(lines):
            if close_re.match(lines[i]):
                closed = True
                i += 1
                break
            body.append(lines[i])
            i += 1
        if closed:
            blocks.append((label, "\n".join(body).strip()))
    return blocks


def extract_council_files(text: str) -> list[tuple[str, str]]:
    return [(label, body) for label, body in _extract_fenced_blocks(text, COUNCIL_FILE_OPEN_RE) if label]


def extract_council_handoffs(text: str) -> list[dict[str, Any]] | None:
    blocks = _extract_fenced_blocks(text, COUNCIL_HANDOFF_OPEN_RE)
    for _, raw in reversed(blocks):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("handoffs"), list):
            data = data["handoffs"]
        if isinstance(data, list) and data:
            return data
    return None


def _run_git(repo: Path, *args: str, check: bool = False, timeout: int = 30) -> subprocess.CompletedProcess:
    kw: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if WINDOWS:
        kw["creationflags"] = CREATE_NO_WINDOW
    return subprocess.run(["git", "-C", str(repo), *args], **kw)


def _format_diff_for_prompt(diff_data: dict[str, Any], max_chars: int = MAX_REVIEW_DIFF_CHARS) -> str:
    files = diff_data.get("files") or []
    if not files:
        return "(no code changes)"
    chunks: list[str] = []
    for f in files:
        chunks.append(f"- {f['status'].upper()} `{f['path']}` (+{f['additions']}/-{f['deletions']})")
    chunks.append("")
    for f in files:
        if f.get("patch"):
            chunks.append(f["patch"].rstrip())
    text = "\n".join(chunks)
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n[diff truncated]"
    return text


def _load_challenge_helper():
    """Import challenge.py cleanly if present; fallback to built-in helpers otherwise."""
    scripts_dir = str(Path(__file__).resolve().parent.parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import challenge as ch_mod  # type: ignore

        return ch_mod
    except Exception:
        return None


def _fallback_parse_challenge(answer: str) -> dict[str, Any]:
    first, _, body = (answer or "").strip().partition("\n")
    kind = {"TIEBREAK": "tie", "CHECK": "check"}.get(first.strip().strip("*").upper())
    if kind and body.strip():
        return {"assessment": kind, "answer": body.strip()}
    return {"answer": (answer or "").strip()}


def _fallback_challenge_brief(context: dict[str, Any], concern: str) -> str:
    instructions = (
        "Independently evaluate the selected message in light of the task, constraints and evidence.\n"
        "Use speaker letters only as identifiers; never favor a speaker or consensus.\n"
        "Write exactly TIEBREAK or CHECK alone on the first line, then a direct answer in at most 120 words."
    )
    return instructions + "\n\n" + json.dumps({**context, "concern": concern}, ensure_ascii=False)


class ChatEngine:
    """Thread-safe room store, dynamic roster manager, turn runner, and legacy adapter."""

    def __init__(
        self,
        *,
        rooms_root: Path,
        provider_registry: prov_mod.ProviderRegistry,
        event_hub: sse.EventHub,
        settings_store: SettingsStore | None = None,
        turn_runner: Callable[..., dict[str, Any]] | None = None,
        start_coordinator: bool = True,
    ) -> None:
        self.rooms_root = Path(rooms_root).resolve()
        self.rooms_root.mkdir(parents=True, exist_ok=True)
        self.providers = provider_registry
        self.hub = event_hub
        self.settings = settings_store or SettingsStore()
        self._turn_runner = turn_runner or prov_mod.run_provider_turn
        self._lock = threading.RLock()
        self._room_locks: dict[str, threading.RLock] = {}
        self._room_ws_queues: dict[tuple[str, str], threading.Lock] = {}
        # Active turn cancel tokens: room_id -> { member_id: {"turn_id", "token", "started_at", "channel"} }
        self._active_turns: dict[str, dict[str, dict[str, Any]]] = {}
        self._stop_events: dict[str, threading.Event] = {}
        self._steer_queues: dict[str, list[str]] = {}
        self._room_threads: dict[str, list[threading.Thread]] = {}
        self._shutting_down = False
        self._baseline_cache: dict[str, dict[str, dict[str, Any]]] = {}
        self._last_auto_checkpoint_at: dict[str, float] = {}
        self.coordinator = BoardCoordinator(self)
        if start_coordinator:
            self.coordinator.start()

    def _get_room_lock(self, room_id: str) -> threading.RLock:
        with self._lock:
            lk = self._room_locks.get(room_id)
            if lk is None:
                lk = threading.RLock()
                self._room_locks[room_id] = lk
            return lk

    @contextmanager
    def _acquire_room_ws_queue(
        self,
        room_id: str,
        ws: Path | None,
        cancel_token: prov_mod.TurnCancelToken | None = None,
        on_step: Callable[[dict[str, Any]], None] | None = None,
    ):
        if not ws:
            yield
            return
        if cancel_token is not None and cancel_token.is_cancelled:
            raise prov_mod.TurnCancelled(cancel_token.reason)
        key = (room_id, os.path.normcase(os.path.realpath(str(ws))))
        with self._lock:
            q_lock = self._room_ws_queues.get(key)
            if q_lock is None:
                q_lock = threading.Lock()
                self._room_ws_queues[key] = q_lock
        acquired = q_lock.acquire(blocking=False)
        if not acquired:
            if on_step is not None:
                on_step({
                    "id": "ws-queue",
                    "kind": "status",
                    "tool": "workspace_queue",
                    "text": "等待同目录上一位成员完成写操作...",
                    "state": "run",
                })
            while not acquired:
                if cancel_token is not None and cancel_token.is_cancelled:
                    raise prov_mod.TurnCancelled(cancel_token.reason)
                acquired = q_lock.acquire(timeout=0.05)
            if on_step is not None:
                on_step({
                    "id": "ws-queue",
                    "kind": "status",
                    "tool": "workspace_queue",
                    "text": "已获取目录写权限，开始执行",
                    "state": "ok",
                })
        try:
            yield
        finally:
            q_lock.release()

    def _room_dir(self, room_id: str) -> Path:
        if not room_id or "\x00" in room_id or ".." in room_id or "/" in room_id or "\\" in room_id:
            raise EngineError("Invalid room id.", 400)
        p = (self.rooms_root / room_id).resolve()
        try:
            p.relative_to(self.rooms_root)
        except ValueError as exc:
            raise EngineError("Room id escapes root directory.", 403) from exc
        return p

    def _is_v2_room(self, folder: Path) -> bool:
        return (folder / "room_v2.json").is_file()

    def _is_legacy_room(self, folder: Path) -> bool:
        return not self._is_v2_room(folder) and (
            (folder / "dialogue.json").is_file()
            or (folder / "room.json").is_file()
            or (folder / "watch.json").is_file()
            or (folder / "meta.json").is_file()
            or (folder / "r1-brief.md").is_file()
        )

    def _load_v2(self, room_id: str) -> dict[str, Any]:
        folder = self._room_dir(room_id)
        data = _read_json(folder / "room_v2.json")
        if not isinstance(data, dict):
            raise EngineError(f"Room '{room_id}' not found.", 404)
        try:
            norm_rm, inferred_pd = normalize_routing_mode(data.get("routing_mode"))
        except EngineError:
            norm_rm, inferred_pd = ("board", "lead")
        data["routing_mode"] = norm_rm
        raw_pd = str(data.get("presence_dispatch") or "").strip().lower()
        if raw_pd not in VALID_PRESENCE_DISPATCH:
            data["presence_dispatch"] = inferred_pd or "lead"
        else:
            data["presence_dispatch"] = raw_pd
        roster.ensure_member_board_fields(data.get("members") or [])
        ensure_unattended_state(data)
        questions.ensure_questions_fields(data)
        data.setdefault("user_last_read_seq", 0)
        data.setdefault("director_last_read_seq", 0)
        if not isinstance(data.get("resolved_blocker_seqs"), list):
            data["resolved_blocker_seqs"] = []
        return data

    def _save_v2(self, room_id: str, room: dict[str, Any], *, touch_updated: bool = True) -> None:
        folder = self._room_dir(room_id)
        if touch_updated:
            room["updated_at"] = time.time()
        _atomic_write_json(folder / "room_v2.json", room)

    def _ensure_mutable_v2(self, room_id: str) -> dict[str, Any]:
        folder = self._room_dir(room_id)
        if not self._is_v2_room(folder):
            if self._is_legacy_room(folder):
                raise EngineError("Legacy rooms are read-only in v2 API.", 409)
            raise EngineError(f"Room '{room_id}' not found.", 404)
        return self._load_v2(room_id)

    def _append_message(self, room: dict[str, Any], **fields: Any) -> dict[str, Any]:
        seq = int(room.get("next_seq") or 1)
        room["next_seq"] = seq + 1
        now = time.time()
        msg: dict[str, Any] = {
            "seq": seq,
            "at": now,
            "ts": now,
            "channel": fields.pop("channel", None) or "group",
            **fields,
        }
        room.setdefault("messages", []).append(msg)
        return msg

    def _emit(self, event_type: str, room_id: str, data: dict[str, Any] | None = None) -> None:
        self.hub.publish(event_type, room_id, data or {})

    # ------------------------------------------------------------------ listing & legacy

    def list_rooms(self) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        if not self.rooms_root.is_dir():
            return summaries
        for entry in sorted(os.scandir(self.rooms_root), key=lambda e: e.name):
            if not entry.is_dir(follow_symlinks=False):
                continue
            folder = Path(entry.path)
            if self._is_v2_room(folder):
                room = _read_json(folder / "room_v2.json")
                if isinstance(room, dict):
                    summaries.append(self._summarize_v2(room))
            elif self._is_legacy_room(folder):
                summaries.append(self._summarize_legacy(folder))
        summaries.sort(
            key=lambda r: (
                1 if r.get("pinned") else 0,
                float(r.get("pinned_at") or r.get("updated_at") or 0)
                if r.get("pinned")
                else float(r.get("updated_at") or 0),
            ),
            reverse=True,
        )
        return summaries

    def _summarize_v2(self, room: dict[str, Any]) -> dict[str, Any]:
        rid = room["id"]
        members = room.get("members") or []
        active = roster.active_members(members)
        with self._lock:
            working = list((self._active_turns.get(rid) or {}).keys())
        ws = room.get("workspace")
        try:
            norm_rm, inferred_pd = normalize_routing_mode(room.get("routing_mode"))
        except EngineError:
            norm_rm, inferred_pd = ("board", "lead")
        raw_pd = str(room.get("presence_dispatch") or "").strip().lower()
        presence_dispatch = raw_pd if raw_pd in VALID_PRESENCE_DISPATCH else (inferred_pd or "lead")
        ws_is_git = bool(worktree_dag.is_git_repo(Path(ws))) if ws else False
        default_rounds = 2 if (norm_rm == "board" and presence_dispatch == "roundtable") else 1
        last_preview = ""
        for m in reversed(room.get("messages") or []):
            if m.get("role") in ("human", "assistant"):
                raw = " ".join(str(m.get("text") or "").split())
                if raw:
                    last_preview = raw[:80] + ("…" if len(raw) > 80 else "")
                    break
        return {
            "id": rid,
            "name": room.get("name") or rid,
            "title": room.get("title") or room.get("name") or rid,
            "workspace": ws,
            "has_workspace": bool(ws),
            "workspace_is_git": ws_is_git,
            "auto_created_workspace": bool(room.get("auto_created_workspace", False)),
            "use_worktree": bool(room.get("use_worktree", False)),
            "routing_mode": norm_rm,
            "presence_dispatch": presence_dispatch,
            "discussion_rounds": _clamp_int(
                room.get("discussion_rounds"),
                1,
                5,
                default_rounds,
            ),
            "workflow": room.get("workflow") or "chat",
            "phase": room.get("phase") or "chat",
            "status": room.get("status") or ("running" if working else "idle"),
            "member_count": len(active),
            "members_preview": [
                {"id": m["id"], "name": m["name"], "driver_id": m["driver_id"], "model": m.get("model"), "avatar_color": m.get("avatar_color")}
                for m in active[:6]
            ],
            "working_members": working,
            "awaiting_approval": room.get("phase") == "awaiting_approval" or room.get("status") == "awaiting_approval",
            "unread_count": int(room.get("unread_count") or 0),
            "user_last_read_seq": int(room.get("user_last_read_seq") or 0),
            "director_last_read_seq": int(room.get("director_last_read_seq") or 0),
            "resolved_blocker_seqs": sorted({
                int(x)
                for x in (room.get("resolved_blocker_seqs") or [])
                if isinstance(x, int) and not isinstance(x, bool) and x > 0
            }),
            "unattended": dict(ensure_unattended_state(room)),
            "open_operator_questions": len(questions.open_questions(room, audience="operator")),
            "last_message_preview": last_preview,
            "pinned": bool(room.get("pinned", False)),
            "pinned_at": room.get("pinned_at"),
            "updated_at": float(room.get("updated_at") or room.get("created_at") or 0),
            "legacy": False,
        }

    def _summarize_legacy(self, folder: Path) -> dict[str, Any]:
        about = _read_json(folder / "room.json", {}) or {}
        dialogue = _read_json(folder / "dialogue.json")
        name = about.get("name") or folder.name
        ws = dialogue.get("workspace") if isinstance(dialogue, dict) else None
        seats = list(dialogue.get("seats") or []) if isinstance(dialogue, dict) else []
        title = name
        if isinstance(dialogue, dict) and dialogue.get("task"):
            title = str(dialogue["task"]).strip().splitlines()[0].lstrip("# ").strip()[:110]
        try:
            updated = max(
                folder.stat().st_mtime,
                (folder / "dialogue.json").stat().st_mtime if (folder / "dialogue.json").is_file() else 0,
            )
        except OSError:
            updated = 0.0
        return {
            "id": folder.name,
            "name": name,
            "title": title,
            "workspace": ws,
            "has_workspace": bool(ws),
            "routing_mode": "staged" if isinstance(dialogue, dict) and dialogue.get("workflow") == "staged" else "parallel_roundtable",
            "workflow": dialogue.get("workflow") if isinstance(dialogue, dict) else "legacy",
            "phase": dialogue.get("phase") if isinstance(dialogue, dict) else "legacy",
            "status": dialogue.get("status") if isinstance(dialogue, dict) else "idle",
            "member_count": len(seats),
            "members_preview": [{"id": f"legacy-{s}", "name": s.title(), "driver_id": s, "model": None, "avatar_color": roster.pick_avatar_color(s)} for s in seats[:6]],
            "working_members": [],
            "awaiting_approval": isinstance(dialogue, dict) and dialogue.get("phase") == "awaiting_approval",
            "unread_count": 0,
            "pinned": False,
            "pinned_at": None,
            "updated_at": updated,
            "legacy": True,
        }

    def _get_legacy_detail(self, folder: Path) -> dict[str, Any]:
        summary = self._summarize_legacy(folder)
        dialogue = _read_json(folder / "dialogue.json") or {}
        about = _read_json(folder / "room.json", {}) or {}
        seats = list(dialogue.get("seats") or ([about["host"]] if about.get("host") else []))
        members = [
            {
                "id": f"legacy-{s}",
                "name": s.title(),
                "driver_id": s,
                "model": None,
                "avatar_color": roster.pick_avatar_color(s),
                "read_only": True,
                "muted": False,
                "is_lead": False,
                "removed": False,
            }
            for s in seats
        ]
        messages: list[dict[str, Any]] = []
        seq = 1
        if dialogue.get("task"):
            messages.append({
                "seq": seq,
                "role": "human",
                "text": str(dialogue["task"]),
                "channel": "group",
                "at": 0,
            })
            seq += 1
        for ev in dialogue.get("events") or []:
            if not isinstance(ev, dict):
                continue
            et = ev.get("type")
            if et == "turn":
                seat = ev.get("seat") or "guest"
                answer_text = ""
                if ev.get("run_dir") and ev.get("round") is not None:
                    ans_path = Path(ev["run_dir"]) / f"r{ev['round']}-answer.md"
                    if ans_path.is_file():
                        answer_text = ans_path.read_text(encoding="utf-8", errors="replace")
                messages.append({
                    "seq": ev.get("seq") or seq,
                    "role": "assistant",
                    "member_id": f"legacy-{seat}",
                    "member_name": seat.title(),
                    "driver_id": seat,
                    "text": answer_text or ev.get("summary") or "",
                    "channel": ev.get("channel") or "group",
                    "at": ev.get("at") or 0,
                    "usage": ev.get("usage") or {},
                })
                seq += 1
            elif et == "human_note":
                messages.append({
                    "seq": ev.get("seq") or seq,
                    "role": "human",
                    "text": str(ev.get("text") or ""),
                    "channel": ev.get("channel") or "group",
                    "at": ev.get("at") or 0,
                })
                seq += 1
            elif et == "system":
                messages.append({
                    "seq": ev.get("seq") or seq,
                    "role": "system",
                    "kind": ev.get("kind") or "notice",
                    "text": str(ev.get("text") or ev.get("message") or ""),
                    "channel": ev.get("channel") or "group",
                    "at": ev.get("at") or 0,
                })
                seq += 1
        # Also include legacy host-*.md files if no dialogue.json events exist.
        if not dialogue:
            for hf in sorted(folder.glob("host-*.md")):
                messages.append({
                    "seq": seq,
                    "role": "assistant",
                    "member_id": f"legacy-{about.get('host') or 'host'}",
                    "member_name": (about.get("host") or "Host").title(),
                    "text": hf.read_text(encoding="utf-8", errors="replace"),
                    "channel": "group",
                    "at": hf.stat().st_mtime,
                })
                seq += 1

        ws = dialogue.get("workspace")
        plan_file = dialogue.get("plan_file") or DEFAULT_PLAN_FILE
        plan_content = None
        if ws and (Path(ws) / plan_file).is_file():
            try:
                plan_content = (Path(ws) / plan_file).read_text(encoding="utf-8", errors="replace")
            except OSError:
                plan_content = None
        return {
            "room": summary,
            "members": members,
            "messages": messages,
            "active_turns": [],
            "channels": [{"id": "group", "label": "Group", "stage": "legacy"}],
            "handoffs": list(dialogue.get("handoffs") or []),
            "plan_file": plan_file,
            "plan_content": plan_content,
            "workflow_state": {
                "workflow": dialogue.get("workflow") or "legacy",
                "phase": dialogue.get("phase") or "legacy",
                "status": dialogue.get("status") or "idle",
                "legacy": True,
            },
            "usage_totals": {},
            "checkpoints": [],
            "worktree_conflicts": [],
        }

    # ------------------------------------------------------------------ CRUD rooms

    def _default_members(self) -> list[dict[str, Any]]:
        chosen: list[dict[str, Any]] = []
        used_colors: set[str] = set()
        for prov in self.providers.list_providers():
            if not (prov.get("enabled") and prov.get("installed") and prov.get("signed_in")):
                continue
            models = [str(m).strip() for m in (prov.get("models") or []) if str(m).strip()]
            if not models:
                continue
            dm = (prov.get("default_model") or "").strip()
            model = dm if dm in models else models[0]
            name = (prov.get("model_labels") or {}).get(model) or model or prov["name"]
            mem = roster.make_member(
                name=name,
                driver_id=prov["id"],
                model=model,
                effort=(prov.get("default_effort") or None),
                is_lead=(len(chosen) == 0),
                existing_colors=used_colors,
            )
            used_colors.add(mem["avatar_color"])
            chosen.append(mem)
            if len(chosen) >= 2:
                break
        return chosen

    def create_room(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise EngineError("Room payload must be an object.", 400)
        raw_rm = payload.get("routing_mode")
        raw_rm_str = str(raw_rm).strip().lower() if raw_rm is not None else ""
        routing_mode, inferred_pd = normalize_routing_mode(raw_rm)
        presence_dispatch = _normalize_presence_dispatch(
            payload.get("presence_dispatch"),
            default=inferred_pd or "lead",
        )
        default_rounds = 2 if (routing_mode == "board" and presence_dispatch == "roundtable") else 1
        discussion_rounds = _clamp_int(payload.get("discussion_rounds"), 1, 5, default_rounds)
        raw_name = str(payload.get("name") or payload.get("title") or "").strip()
        title = str(payload.get("title") or raw_name or "New Council Room").strip()[:120]
        task_text = str(payload.get("task") or "").strip()
        base_slug = _slug(raw_name or title)
        room_id = f"{base_slug}-{secrets.token_hex(3)}"

        ws_raw = payload.get("workspace")
        auto_created_workspace = False
        if ws_raw is None or not str(ws_raw).strip():
            ws_path = (Path(self.settings.default_projects_root()) / room_id).resolve()
            ws_path.mkdir(parents=True, exist_ok=True)
            with worktree_dag.workspace_lock(ws_path, room_id=room_id, timeout=15.0):
                mem_file = ws_path / ".council" / "memory.md"
                mem_file.parent.mkdir(parents=True, exist_ok=True)
                if not mem_file.exists():
                    mem_file.write_text("# Project Memory\n\n", encoding="utf-8")
                readme = ws_path / "README.md"
                if not readme.exists():
                    readme_body = f"# {title}\n\n{task_text}\n" if task_text else f"# {title}\n"
                    readme.write_text(readme_body, encoding="utf-8")
                worktree_dag.ensure_git_repo(ws_path)
            auto_created_workspace = True
        else:
            ws_path = Path(str(ws_raw).strip()).resolve()
            if not ws_path.is_dir():
                raise EngineError(f"Workspace directory does not exist: {ws_raw}", 400)
        workspace = str(ws_path)
        self.settings.record_recent_workspace(ws_path, is_git=worktree_dag.is_git_repo(ws_path))

        is_legacy_staged = raw_rm_str == "staged"
        folder = self._room_dir(room_id)
        folder.mkdir(parents=True, exist_ok=True)
        # Write minimal room.json marker for discovery compatibility.
        _atomic_write_json(folder / "room.json", {"name": title, "mode": "v2", "version": "5.0.0"})

        members: list[dict[str, Any]] = []
        used_colors: set[str] = set()
        raw_members = payload.get("members")
        if isinstance(raw_members, list) and raw_members:
            for item in raw_members:
                if not isinstance(item, dict) or not item.get("driver_id"):
                    raise EngineError("Each member requires a driver_id.", 400)
                mem = roster.make_member(
                    name=str(item.get("name") or item["driver_id"]),
                    driver_id=str(item["driver_id"]),
                    model=item.get("model"),
                    effort=item.get("effort"),
                    role_prompt=str(item.get("role_prompt") or ""),
                    avatar_color=item.get("avatar_color"),
                    read_only=bool(item.get("read_only", is_legacy_staged)),
                    is_lead=bool(item.get("is_lead", False)),
                    catchup_budget_chars=int(item.get("catchup_budget_chars") or roster.DEFAULT_CATCHUP_BUDGET),
                    existing_colors=used_colors,
                )
                used_colors.add(mem["avatar_color"])
                members.append(mem)
        elif raw_members is None:
            members = self._default_members()

        lead_id = payload.get("lead_member_id")
        if lead_id and roster.find_member(members, str(lead_id)):
            roster.set_lead(members, str(lead_id))
        elif members and not any(m.get("is_lead") for m in members):
            members[0]["is_lead"] = True
            lead_id = members[0]["id"]
        elif members:
            lead_id = next((m["id"] for m in members if m.get("is_lead")), members[0]["id"])
        else:
            lead_id = None
        roster.ensure_member_board_fields(members)

        now = time.time()
        room: dict[str, Any] = {
            "id": room_id,
            "name": raw_name or title,
            "title": title,
            "task": task_text,
            "workspace": workspace,
            "auto_created_workspace": auto_created_workspace,
            "use_worktree": bool(payload.get("use_worktree", routing_mode == "compare")),
            "routing_mode": routing_mode,
            "presence_dispatch": presence_dispatch,
            "discussion_rounds": discussion_rounds,
            "workflow": str(payload.get("workflow") or ("staged" if is_legacy_staged else "chat")),
            "phase": "discuss" if is_legacy_staged else "chat",
            "status": "idle",
            "auto_handoff": bool(payload.get("auto_handoff", False)),
            "lead_member_id": lead_id,
            "members": members,
            "messages": [],
            "handoffs": [],
            "plan_file": DEFAULT_PLAN_FILE,
            "plan_content": "",
            "created_in_discuss": [],
            "worktree_conflicts": [],
            "resolved_blocker_seqs": [],
            "turn_diffs": {},
            "step_diffs": {},
            "usage_totals": {"input_tokens": 0, "output_tokens": 0, "credits": 0.0},
            "next_seq": 1,
            "unread_count": 0,
            "user_last_read_seq": 0,
            "director_last_read_seq": 0,
            "created_at": now,
            "updated_at": now,
            "pinned": bool(payload.get("pinned", False)),
            "pinned_at": (now if payload.get("pinned") else None),
            "baseline_git_head": None,
            "unattended": default_unattended_state(),
            "questions": [],
        }
        questions.ensure_questions_fields(room)
        if room["task"]:
            self._append_message(
                room,
                role="human",
                text=room["task"],
                channel="group:discuss" if is_legacy_staged else "group",
                is_task=True,
                wake_member_ids=[],
            )
        if workspace:
            self._capture_baseline(room_id, room, Path(workspace))
        self._save_v2(room_id, room)
        summary = self._summarize_v2(room)
        self._emit("room_updated", room_id, {"room": summary})
        return summary

    def _capture_baseline(self, room_id: str, room: dict[str, Any], ws: Path) -> None:
        if checkpoints.is_git_repo(ws):
            proc = _run_git(ws, "rev-parse", "--verify", "HEAD^{commit}", check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                room["baseline_git_head"] = proc.stdout.strip()
        snap = _snapshot_files(ws)
        self._baseline_cache[room_id] = snap
        folder = self._room_dir(room_id)
        _atomic_write_json(folder / "baseline_snapshot.json", snap)

    def _load_baseline_snapshot(self, room_id: str, ws: Path | None) -> dict[str, dict[str, Any]]:
        if room_id in self._baseline_cache:
            return self._baseline_cache[room_id]
        folder = self._room_dir(room_id)
        data = _read_json(folder / "baseline_snapshot.json")
        if isinstance(data, dict):
            self._baseline_cache[room_id] = data
            return data
        if ws and ws.is_dir():
            snap = _snapshot_files(ws)
            self._baseline_cache[room_id] = snap
            return snap
        return {}

    def get_room_detail(self, room_id: str) -> dict[str, Any]:
        folder = self._room_dir(room_id)
        if self._is_legacy_room(folder):
            return self._get_legacy_detail(folder)
        room = self._load_v2(room_id)
        with self._lock:
            active_turns = [
                {
                    "member_id": mid,
                    "member_name": info.get("member_name") or "",
                    "driver_id": info.get("driver_id") or "",
                    "model": info.get("model"),
                    "turn_id": info["turn_id"],
                    "channel": info.get("channel") or "group",
                    "started_at": info["started_at"],
                    "text": "".join(info.get("text_chunks") or []),
                    "thinking": "".join(info.get("thinking_chunks") or []),
                    "steps": list(info.get("steps") or []),
                    "usage": dict(info.get("usage") or {}),
                }
                for mid, info in (self._active_turns.get(room_id) or {}).items()
            ]
        ws = Path(room["workspace"]) if room.get("workspace") else None
        plan_file = room.get("plan_file") or DEFAULT_PLAN_FILE
        plan_content = room.get("plan_content") or ""
        if ws and (ws / plan_file).is_file():
            try:
                plan_content = (ws / plan_file).read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
        channels = self._build_channels(room)
        cps = checkpoints.list_checkpoints(folder, workspace=ws, room_id=room_id) if ws else []
        return {
            "room": self._summarize_v2(room),
            "members": list(room.get("members") or []),
            "messages": list(room.get("messages") or []),
            "active_turns": active_turns,
            "channels": channels,
            "handoffs": list(room.get("handoffs") or []),
            "plan_file": plan_file,
            "plan_content": plan_content,
            "workflow_state": {
                "routing_mode": room.get("routing_mode") or "board",
                "presence_dispatch": room.get("presence_dispatch") or "lead",
                "workspace_is_git": bool(worktree_dag.is_git_repo(ws)) if ws else False,
                "auto_created_workspace": bool(room.get("auto_created_workspace", False)),
                "discussion_rounds": _clamp_int(
                    room.get("discussion_rounds"),
                    1,
                    5,
                    2 if (room.get("routing_mode") == "board" and room.get("presence_dispatch") == "roundtable") else 1,
                ),
                "workflow": room.get("workflow") or "chat",
                "phase": room.get("phase") or "chat",
                "status": room.get("status") or "idle",
                "auto_handoff": bool(room.get("auto_handoff")),
                "use_worktree": bool(room.get("use_worktree")),
                "lead_member_id": room.get("lead_member_id"),
                "created_in_discuss": list(room.get("created_in_discuss") or []),
            },
            "usage_totals": dict(room.get("usage_totals") or {}),
            "checkpoints": cps,
            "worktree_conflicts": list(room.get("worktree_conflicts") or []),
            "unattended": dict(ensure_unattended_state(room)),
            "questions": list(room.get("questions") or []),
        }

    def _build_channels(self, room: dict[str, Any]) -> list[dict[str, Any]]:
        if room.get("workflow") != "staged":
            return [{"id": "group", "label": "Group Chat", "stage": "chat"}]
        channels = [{"id": "group:discuss", "label": "Group Discussion", "stage": "discuss"}]
        for step in room.get("handoffs") or []:
            if isinstance(step, dict):
                idx = step.get("index")
                ch_id = step.get("channel") or f"dm:step-{idx}"
                channels.append({
                    "id": ch_id,
                    "label": step.get("channel_label") or f"Step {idx}",
                    "stage": "handoff",
                    "step_index": idx,
                    "status": step.get("status") or "pending",
                })
        if room.get("phase") in ("review", "done") or any(m.get("channel") == "group:review" for m in room.get("messages") or []):
            channels.append({"id": "group:review", "label": "Final Review", "stage": "review"})
        return channels

    def update_room(self, room_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        recorded_ws: Path | None = None
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            if "title" in payload and str(payload["title"]).strip():
                room["title"] = str(payload["title"]).strip()[:120]
            if "routing_mode" in payload:
                raw_rm = str(payload["routing_mode"] or "").strip().lower()
                norm_rm, inferred_pd = normalize_routing_mode(payload["routing_mode"])
                room["routing_mode"] = norm_rm
                if inferred_pd and "presence_dispatch" not in payload:
                    room["presence_dispatch"] = inferred_pd
                if raw_rm == "staged" and room.get("phase") == "chat":
                    room["phase"] = "discuss"
                    room["workflow"] = "staged"
                elif raw_rm != "staged" and room.get("phase") == "discuss":
                    room["phase"] = "chat"
                    room["workflow"] = "chat"
            if "presence_dispatch" in payload:
                room["presence_dispatch"] = _normalize_presence_dispatch(
                    payload["presence_dispatch"],
                    default=room.get("presence_dispatch") or "lead",
                )
            if "discussion_rounds" in payload:
                default_r = 2 if (room.get("routing_mode") == "board" and room.get("presence_dispatch") == "roundtable") else 1
                room["discussion_rounds"] = _clamp_int(payload["discussion_rounds"], 1, 5, default_r)
            if "lead_member_id" in payload:
                lid = payload["lead_member_id"]
                if lid is not None and not roster.find_member(room["members"], str(lid)):
                    raise EngineError("lead_member_id not found in room members.", 404)
                room["lead_member_id"] = lid
                roster.set_lead(room["members"], lid)
            if "workspace" in payload:
                old_ws = room.get("workspace")
                raw_ws = payload["workspace"]
                if raw_ws is None or not str(raw_ws).strip():
                    raise EngineError("Workspace directory is required.", 400)
                ws = Path(str(raw_ws).strip()).resolve()
                if not ws.is_dir():
                    raise EngineError(f"Workspace directory does not exist: {raw_ws}", 400)
                new_ws = str(ws)
                room["workspace"] = new_ws
                old_norm = os.path.normcase(os.path.realpath(old_ws)) if old_ws else ""
                new_norm = os.path.normcase(os.path.realpath(new_ws))
                if old_norm != new_norm:
                    room["auto_created_workspace"] = False
                    for m in room.get("members") or []:
                        m["session_id"] = None
                        m["session_cwd"] = None
                        m["last_seen_seq"] = 0
                self._capture_baseline(room_id, room, ws)
                recorded_ws = ws
            for key in ("use_worktree", "auto_handoff"):
                if key in payload:
                    room[key] = bool(payload[key])
            if "workflow" in payload and str(payload["workflow"]).strip():
                room["workflow"] = str(payload["workflow"]).strip()
            if "pinned" in payload:
                want_pin = bool(payload["pinned"])
                if want_pin:
                    room["pinned"] = True
                    if not room.get("pinned_at"):
                        room["pinned_at"] = time.time()
                else:
                    room["pinned"] = False
                    room["pinned_at"] = None
            only_pin_change = set(payload.keys()).issubset({"pinned"})
            self._save_v2(room_id, room, touch_updated=not only_pin_change)
            summary = self._summarize_v2(room)
        if recorded_ws is not None:
            self.settings.record_recent_workspace(recorded_ws, is_git=worktree_dag.is_git_repo(recorded_ws))
        self._emit("room_updated", room_id, {"room": summary})
        return summary

    def delete_room(self, room_id: str) -> None:
        folder = self._room_dir(room_id)
        if not folder.is_dir():
            raise EngineError(f"Room '{room_id}' not found.", 404)
        self.stop_turns(room_id)
        self.coordinator.untrack_room(room_id)
        self.hub.clear_room(room_id)
        with self._lock:
            self._baseline_cache.pop(room_id, None)
            self._steer_queues.pop(room_id, None)
            self._last_auto_checkpoint_at.pop(room_id, None)
        # Never touch user workspace files; remove only the room directory under rooms_root.
        shutil.rmtree(folder, ignore_errors=False)

    # ------------------------------------------------------------------ dynamic roster

    def add_member(self, room_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict) or not payload.get("driver_id"):
            raise EngineError("driver_id is required.", 400)
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            members = room.setdefault("members", [])
            used_colors = {m.get("avatar_color", "") for m in members if not m.get("removed")}
            existing_handles = {str(m.get("handle") or "") for m in members if m.get("handle")}
            joined_seq = int(room.get("next_seq") or 1)
            budget = int(payload.get("catchup_budget_chars") or roster.DEFAULT_CATCHUP_BUDGET)
            member = roster.make_member(
                name=str(payload.get("name") or payload["driver_id"]),
                driver_id=str(payload["driver_id"]),
                model=payload.get("model"),
                effort=payload.get("effort"),
                role_prompt=str(payload.get("role_prompt") or ""),
                avatar_color=payload.get("avatar_color"),
                read_only=bool(payload.get("read_only", room.get("workflow") == "staged")),
                is_lead=bool(payload.get("is_lead", False)),
                catchup_budget_chars=budget,
                joined_seq=joined_seq,
                existing_colors=used_colors,
            )
            member["handle"] = roster.make_handle(
                member["name"],
                member["driver_id"],
                member.get("model"),
                existing_handles=existing_handles,
            )
            digest = roster.compute_catchup(
                room.get("messages") or [],
                members,
                up_to_seq=joined_seq - 1,
                budget_chars=member["catchup_budget_chars"],
            )
            if digest:
                member["catchup_digest"] = digest
                member["catchup_chars"] = len(digest)
            else:
                member["catchup_digest"] = ""
                member["catchup_chars"] = 0
            if member["is_lead"]:
                roster.set_lead(members, member["id"])
                room["lead_member_id"] = member["id"]
            members.append(member)
            roster.ensure_member_board_fields(members)
            sys_msg = self._append_message(
                room,
                role="system",
                kind="member_joined",
                member_id=member["id"],
                member_name=member["name"],
                text=f"{member['name']} 加入了群聊。",
                wake_member_ids=[],
            )
            self._save_v2(room_id, room)
        self._emit("member_joined", room_id, {"member": member, "system_message": sys_msg})
        self._emit("message_created", room_id, {"message": sys_msg})
        self._emit("room_updated", room_id, {"room": self._summarize_v2(room)})
        return {"member": member, "system_message": sys_msg}

    def update_member(self, room_id: str, member_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            member = roster.find_member(room.get("members") or [], member_id)
            if not member:
                raise EngineError(f"Member '{member_id}' not found.", 404)
            invalidation_fields = ("model", "effort", "role_prompt", "driver_id", "read_only")
            prev = {
                "model": member.get("model"),
                "effort": member.get("effort"),
                "role_prompt": str(member.get("role_prompt") or ""),
                "driver_id": str(member.get("driver_id") or ""),
                "read_only": bool(member.get("read_only")),
            }
            if "driver_id" in payload:
                drv = str(payload["driver_id"] or "").strip()
                if not drv:
                    raise EngineError("driver_id cannot be empty.", 400)
                member["driver_id"] = drv
            for field in ("name", "model", "effort", "role_prompt", "avatar_color"):
                if field in payload:
                    val = payload[field]
                    member[field] = str(val).strip() if field in ("name", "avatar_color") and val is not None else (
                        (str(val).strip() or None) if field in ("model", "effort") else str(val or "")
                    )
            for bfield in ("muted", "read_only"):
                if bfield in payload:
                    member[bfield] = bool(payload[bfield])
            curr = {
                "model": member.get("model"),
                "effort": member.get("effort"),
                "role_prompt": str(member.get("role_prompt") or ""),
                "driver_id": str(member.get("driver_id") or ""),
                "read_only": bool(member.get("read_only")),
            }
            if any(curr[f] != prev[f] for f in invalidation_fields):
                member["session_id"] = None
                member["session_cwd"] = None
                member["last_seen_seq"] = 0
            if "is_lead" in payload:
                if payload["is_lead"]:
                    roster.set_lead(room["members"], member_id)
                    room["lead_member_id"] = member_id
                else:
                    member["is_lead"] = False
                    if room.get("lead_member_id") == member_id:
                        nxt = roster.choose_lead(room["members"])
                        room["lead_member_id"] = nxt["id"] if nxt else None
            health_reset_payload: dict[str, Any] | None = None
            if payload.get("reset_health") is True or payload.get("health_state") == "ok":
                member["health_state"] = "ok"
                member["cooldown_until"] = None
                member["consecutive_failures"] = 0
                member["last_error_kind"] = None
                mark_blockers_resolved(room, member_id=member_id, include_signal_types=("health",))
                health_reset_payload = {
                    "member_id": member_id,
                    "health_state": "ok",
                    "cooldown_until": None,
                    "consecutive_failures": 0,
                    "last_error_kind": None,
                    "pending_model_switch": member.get("pending_model_switch"),
                }
            self._save_v2(room_id, room)
            snapshot = dict(member)
        self._emit("member_updated", room_id, {"member": snapshot})
        if health_reset_payload is not None:
            self._emit("member_status_updated", room_id, health_reset_payload)
        return snapshot

    def _classify_error_safe(
        self,
        driver_id: str,
        error_text: str,
        err_classification: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if isinstance(err_classification, dict) and err_classification.get("cause"):
            return dict(err_classification)
        if hasattr(prov_mod, "classify_provider_error"):
            try:
                classified = prov_mod.classify_provider_error(driver_id, error_text)
                if isinstance(classified, dict) and classified.get("cause"):
                    return dict(classified)
            except Exception:
                pass
        return {
            "cause": "cli_error",
            "retryable": False,
            "resets_at": None,
            "summary": (error_text or "error")[:160],
        }

    def _record_member_failure(
        self,
        room_id: str,
        mid: str,
        member_name: str,
        driver_id: str,
        model: str | None,
        error_text: str,
        err_classification: dict[str, Any] | None = None,
        *,
        is_dir_turn: bool = False,
        is_review_turn: bool = False,
        _defer_side_effects: bool = False,
    ) -> tuple[dict[str, Any], Callable[[], None]] | dict[str, Any]:
        info = self._classify_error_safe(driver_id, error_text, err_classification)
        cause = str(info.get("cause") or "cli_error").strip() or "cli_error"
        summary = str(info.get("summary") or (error_text or "error")[:160]).strip()
        raw_resets = info.get("resets_at")
        resets_at: float | None = (
            float(raw_resets)
            if isinstance(raw_resets, (int, float)) and not isinstance(raw_resets, bool)
            else None
        )
        # Strictly probe outside _room_lock.
        if cause == "usage_limit" and resets_at is None and hasattr(prov_mod, "probe_usage_reset_timestamp"):
            try:
                probed = prov_mod.probe_usage_reset_timestamp(self.providers, driver_id)
                if isinstance(probed, (int, float)) and not isinstance(probed, bool):
                    resets_at = float(probed)
            except Exception:
                pass

        notice_msg: dict[str, Any] | None = None
        status_payload: dict[str, Any] | None = None
        new_health = "ok"
        with self._get_room_lock(room_id):
            try:
                room = self._load_v2(room_id)
            except EngineError:
                empty: dict[str, Any] = {"health_state": "ok", "cause": cause}
                return (empty, lambda: None) if _defer_side_effects else empty
            members = room.get("members") or []
            live_member = roster.find_member(members, mid)
            if not live_member or live_member.get("removed"):
                empty = {"health_state": "ok", "cause": cause}
                return (empty, lambda: None) if _defer_side_effects else empty
            roster.ensure_member_board_fields(members)
            prev_health = str(live_member.get("health_state") or "ok")
            if cause == "config_error":
                failures = int(live_member.get("consecutive_failures") or 0)
                live_member["last_error_kind"] = "config_error"
                new_health = prev_health
            else:
                failures = int(live_member.get("consecutive_failures") or 0) + 1
                live_member["consecutive_failures"] = failures
                live_member["last_error_kind"] = cause
                if cause == "context_full":
                    live_member["session_id"] = None
                    live_member["session_cwd"] = None
                now = time.time()
                if cause == "usage_limit":
                    live_member["health_state"] = "cooldown"
                    live_member["cooldown_until"] = resets_at if (resets_at and resets_at > now) else (now + 600.0)
                elif cause in ("auth", "model_unavailable", "context_full") or failures >= 2:
                    live_member["health_state"] = "failing"
                    live_member["cooldown_until"] = None
                new_health = str(live_member.get("health_state") or "ok")
            handle = str(live_member.get("handle") or member_name or mid)
            if cause != "config_error" and new_health in ("cooldown", "failing") and (new_health != prev_health or prev_health == "ok"):
                if new_health == "cooldown":
                    reset_hhmm = datetime.fromtimestamp(float(live_member["cooldown_until"])).strftime("%H:%M")
                    notice_text = (
                        f"@{handle} 触发限流已进入冷却（{summary}），预计 {reset_hhmm} 自动恢复；"
                        "如需立即继续，可在成员卡片点击「平滑换模型」。"
                    )
                else:
                    notice_text = (
                        f"@{handle} 状态异常已暂停调度（{summary}，连续失败 {failures} 次）；"
                        "可在成员卡片点击「平滑换模型」。"
                    )
                notice_msg = self._append_message(
                    room,
                    role="system",
                    kind="health",
                    signal="health",
                    channel="group",
                    wake_member_ids=[],
                    member_id=mid,
                    member_name=member_name,
                    text=notice_text,
                )
            status_payload = {
                "member_id": mid,
                "health_state": new_health,
                "cooldown_until": live_member.get("cooldown_until"),
                "consecutive_failures": failures,
                "last_error_kind": cause,
                "pending_model_switch": live_member.get("pending_model_switch"),
            }
            self._save_v2(room_id, room)

        def _run_side_effects() -> None:
            if notice_msg is not None:
                self._emit("message_created", room_id, {"message": notice_msg})
                self._emit(
                    "board_signal",
                    room_id,
                    {
                        "seq": notice_msg["seq"],
                        "signal": "health",
                        "member_id": mid,
                        "text": str(notice_msg.get("text") or "")[:240],
                    },
                )
            if status_payload is not None:
                self._emit("member_status_updated", room_id, status_payload)
            if new_health in ("cooldown", "failing"):
                self.coordinator.pull_checkin_earlier(room_id, 15.0, 120.0)
                self.coordinator.notify(room_id)

        result = {
            "health_state": new_health,
            "cause": cause,
            "notice_message": notice_msg,
            "status": status_payload,
        }
        if _defer_side_effects:
            return result, _run_side_effects
        _run_side_effects()
        return result

    @staticmethod
    def _format_private_log_summary(logs: list[dict[str, Any]], max_chars: int = 3500) -> str:
        if not logs:
            return ""
        chunks: list[str] = []
        for entry in logs:
            if not isinstance(entry, dict):
                continue
            seq = entry.get("seq", "?")
            status = str(entry.get("status") or "unknown")
            wake = str(entry.get("wake_reason") or "").strip()
            steps_n = len(entry.get("steps") or []) if isinstance(entry.get("steps"), list) else 0
            header = f"- Turn #{seq} | status={status}"
            if wake:
                header += f" | wake={wake}"
            header += f" | steps={steps_n}"
            lines = [header]
            raw = str(entry.get("raw_text") or "").strip()
            if raw:
                lines.append("  Output: " + roster._clip(" ".join(raw.split()), 500))
            err = str(entry.get("error") or "").strip()
            if err:
                lines.append("  Error: " + roster._clip(" ".join(err.split()), 240))
            chunks.append("\n".join(lines))
        return roster._clip("\n".join(chunks), max_chars) if chunks else ""

    @staticmethod
    def _should_proactive_compact(member: dict[str, Any], prov: dict[str, Any]) -> tuple[bool, str]:
        usage = member.get("usage") if isinstance(member.get("usage"), dict) else {}
        raw_used = usage.get("context_used")
        if not isinstance(raw_used, (int, float)) or isinstance(raw_used, bool) or raw_used <= 0:
            return False, ""
        ctx_used = float(raw_used)
        raw_win = usage.get("context_window")
        if not isinstance(raw_win, (int, float)) or isinstance(raw_win, bool) or raw_win <= 0:
            caps = prov.get("capabilities") if isinstance(prov.get("capabilities"), dict) else {}
            raw_win = caps.get("context_window")
        if isinstance(raw_win, (int, float)) and not isinstance(raw_win, bool) and raw_win > 0:
            ratio = ctx_used / float(raw_win)
            if ratio >= AUTO_COMPACT_RATIO:
                return True, f"上下文占用达 {int(round(ratio * 100.0))}%"
            return False, ""
        if ctx_used >= AUTO_COMPACT_FALLBACK_TOKENS:
            return True, f"上下文占用达 {int(round(ctx_used)):,} tokens"
        return False, ""

    def _append_compact_snapshot_to_memory(
        self,
        ws: Path,
        room_id: str,
        handle: str,
        snapshot_body: str,
        *,
        lock_held: bool = False,
    ) -> None:
        clean_body = (snapshot_body or "").strip()
        if not clean_body:
            return
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        new_section = f"## Auto-Compact Snapshot ({stamp} · @{handle})\n{clean_body}"
        cm = nullcontext() if lock_held else worktree_dag.workspace_lock(ws, room_id=room_id, timeout=10.0)
        try:
            with cm:
                _, mem_path = _confine_workspace_path(ws, ".council/memory.md")
                mem_path.parent.mkdir(parents=True, exist_ok=True)
                existing = (
                    mem_path.read_text(encoding="utf-8", errors="replace")
                    if mem_path.is_file()
                    else "# Project Memory\n"
                )
                parts = re.split(r"(?m)^(?=## )", existing)
                tagged: list[tuple[bool, str]] = []
                for part in parts:
                    if not part:
                        continue
                    is_auto = part.startswith("## Auto-Compact Snapshot (")
                    tagged.append((is_auto, part.strip("\r\n")))
                if not tagged:
                    tagged.append((False, "# Project Memory"))
                tagged.append((True, new_section))
                auto_indices = [idx for idx, (is_auto, _txt) in enumerate(tagged) if is_auto]
                overflow = len(auto_indices) - MAX_AUTO_COMPACT_SNAPSHOTS
                if overflow > 0:
                    drop = set(auto_indices[:overflow])
                    tagged = [item for idx, item in enumerate(tagged) if idx not in drop]
                rendered = "\n\n".join(txt for _is_auto, txt in tagged if txt.strip()) + "\n"
                mem_path.write_text(rendered, encoding="utf-8")
        except (worktree_dag.WorktreeError, OSError, EngineError):
            return

    def _compact_member_context(
        self,
        room_id: str,
        member_id: str,
        *,
        reason: str,
        channel: str = "group",
        lock_held: bool = False,
        budget_cap: int | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        # Strictly read recent private logs outside _room_lock.
        try:
            logs_res = self.get_member_logs(room_id, member_id, limit=5)
            log_summary = self._format_private_log_summary(list(logs_res.get("logs") or []), max_chars=2500)
        except EngineError:
            log_summary = ""

        notice_msg: dict[str, Any] | None = None
        handoff_digest = ""
        memory_snapshot = ""
        ws_str: str | None = None
        handle = member_id
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            members = room.get("members") or []
            roster.ensure_member_board_fields(members)
            live_member = roster.find_member(members, member_id)
            if not live_member or live_member.get("removed"):
                return None, ""
            ws_str = room.get("workspace")
            handle = str(live_member.get("handle") or live_member.get("name") or member_id)
            task_text = str(room.get("task") or "").strip()
            all_msgs = [m for m in (room.get("messages") or []) if isinstance(m, dict)]

            human_msgs = [
                m for m in all_msgs
                if m.get("role") == "human" and str(m.get("text") or "").strip()
            ][-3:]
            key_msgs = [
                m for m in all_msgs
                if (
                    str(m.get("signal") or "").strip().lower() in ("milestone", "blocker", "steer")
                    or m.get("kind") == "judge"
                )
                and str(m.get("text") or "").strip()
            ][-6:]

            mem_parts: list[str] = []
            if task_text:
                mem_parts.append(f"**任务**：{roster._clip(' '.join(task_text.split()), 600)}")
            if human_msgs:
                mem_parts.append(
                    "**近期人类指令**：\n"
                    + "\n".join(
                        f"- #{m.get('seq', '?')}: {roster._clip(' '.join(str(m.get('text') or '').split()), 400)}"
                        for m in human_msgs
                    )
                )
            if key_msgs:
                lines = []
                for m in key_msgs:
                    tag = "裁判" if m.get("kind") == "judge" else str(m.get("signal") or "note")
                    lines.append(
                        f"- #{m.get('seq', '?')} [{tag}]: {roster._clip(' '.join(str(m.get('text') or '').split()), 350)}"
                    )
                mem_parts.append("**关键结论与信号**：\n" + "\n".join(lines))
            if log_summary:
                mem_parts.append(f"**成员近期进展**：\n{roster._clip(log_summary, 700)}")
            memory_snapshot = roster._clip("\n\n".join(mem_parts), 1800) if mem_parts else ""

            eff_budget = min(int(budget_cap), 7500) if budget_cap is not None else 7500
            digest_sections: list[str] = []
            if task_text:
                digest_sections.append(f"### Room Task\n{roster._clip(task_text, 1200)}")
            if human_msgs:
                digest_sections.append(
                    "### Key Human Directives\n"
                    + "\n".join(
                        f"- #{m.get('seq', '?')}: {roster._clip(' '.join(str(m.get('text') or '').split()), 400)}"
                        for m in human_msgs
                    )
                )
            if key_msgs:
                digest_sections.append(
                    "### Milestones / Blockers / Decisions\n"
                    + "\n".join(
                        f"- #{m.get('seq', '?')} [{m.get('kind') if m.get('kind') == 'judge' else m.get('signal')}]: "
                        f"{roster._clip(' '.join(str(m.get('text') or '').split()), 350)}"
                        for m in key_msgs
                    )
                )
            board_catchup = roster.compute_catchup(
                all_msgs,
                members,
                since_seq=0,
                budget_chars=eff_budget,
                channel=channel if channel.startswith("dm:") else "group",
            )
            if board_catchup:
                digest_sections.append(f"### Recent Board History\n{board_catchup}")
            if log_summary:
                digest_sections.append(f"### Your Recent Private Turns\n{log_summary}")
            max_handoff = int(budget_cap) if budget_cap is not None else 10000
            handoff_digest = roster._clip("\n\n".join(digest_sections), max_handoff) if digest_sections else ""

            live_member["session_id"] = None
            live_member["session_cwd"] = None
            live_member["last_seen_seq"] = 0
            live_member["catchup_digest"] = handoff_digest
            live_member["catchup_chars"] = len(handoff_digest)
            live_member["catchup_delivered"] = False
            live_member["compaction_count"] = int(live_member.get("compaction_count") or 0) + 1
            if isinstance(live_member.get("usage"), dict):
                live_member["usage"]["context_used"] = 0

            notice_msg = self._append_message(
                room,
                role="system",
                kind="compact",
                channel=channel,
                wake_member_ids=[],
                member_id=member_id,
                member_name=live_member.get("name") or handle,
                text=f"@{handle} {reason}，已自动归档关键摘要到 .council/memory.md 并重置会话无感续跑。",
            )
            self._save_v2(room_id, room)

        if ws_str and Path(ws_str).is_dir() and memory_snapshot:
            self._append_compact_snapshot_to_memory(
                Path(ws_str),
                room_id,
                handle,
                memory_snapshot,
                lock_held=lock_held,
            )
        if notice_msg is not None:
            self._emit("message_created", room_id, {"message": notice_msg})
        return notice_msg, handoff_digest

    def switch_member_model(self, room_id: str, member_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise EngineError("Switch model payload must be an object.", 400)
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            member = roster.find_member(room.get("members") or [], member_id)
            if not member or member.get("removed"):
                raise EngineError(f"Member '{member_id}' not found.", 404)
            cur_driver = str(member.get("driver_id") or "").strip()

        new_driver_id = str(payload.get("driver_id") or cur_driver).strip()
        prov = self.providers.get_provider_internal(new_driver_id)
        if not prov:
            raise EngineError(f"Provider '{new_driver_id}' not found.", 404)
        new_model = str(payload.get("model") or prov.get("default_model") or "").strip()
        if not new_model:
            raise EngineError("model is required when the provider has no default_model.", 400)
        has_effort = "effort" in payload
        new_effort = (str(payload.get("effort") or "").strip() or None) if has_effort else None
        interrupt = bool(payload.get("interrupt", False))
        reason = str(payload.get("reason") or "").strip()[:240]

        switch_spec: dict[str, Any] = {
            "driver_id": new_driver_id,
            "model": new_model,
            "reason": reason,
            "requested_at": time.time(),
        }
        if has_effort:
            switch_spec["effort"] = new_effort

        with self._lock:
            active_busy = member_id in (self._active_turns.get(room_id) or {})
        is_busy = active_busy or self.coordinator.is_member_in_flight(room_id, member_id)

        if is_busy and not interrupt:
            with self._get_room_lock(room_id):
                room = self._ensure_mutable_v2(room_id)
                members = room.get("members") or []
                roster.ensure_member_board_fields(members)
                live_member = roster.find_member(members, member_id)
                if not live_member or live_member.get("removed"):
                    raise EngineError(f"Member '{member_id}' not found.", 404)
                live_member["pending_model_switch"] = dict(switch_spec)
                self._save_v2(room_id, room)
                mem_snap = dict(live_member)
            self._emit("member_updated", room_id, {"member": mem_snap})
            self._emit(
                "member_status_updated",
                room_id,
                {
                    "member_id": member_id,
                    "health_state": mem_snap.get("health_state") or "ok",
                    "cooldown_until": mem_snap.get("cooldown_until"),
                    "consecutive_failures": int(mem_snap.get("consecutive_failures") or 0),
                    "last_error_kind": mem_snap.get("last_error_kind"),
                    "pending_model_switch": mem_snap.get("pending_model_switch"),
                },
            )
            return {"ok": True, "deferred": True, "member": mem_snap}

        if is_busy and interrupt:
            self.stop_turns(room_id, member_id=member_id)
        return self._apply_model_switch(room_id, member_id, switch_spec)

    def _apply_model_switch(
        self,
        room_id: str,
        member_id: str,
        switch_spec: dict[str, Any],
        *,
        require_pending: bool = False,
    ) -> dict[str, Any]:
        # Strictly read recent private logs outside _room_lock.
        logs_res = self.get_member_logs(room_id, member_id, limit=5)
        log_summary = self._format_private_log_summary(list(logs_res.get("logs") or []), max_chars=3500)

        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            members = room.get("members") or []
            roster.ensure_member_board_fields(members)
            member = roster.find_member(members, member_id)
            if not member or member.get("removed"):
                raise EngineError(f"Member '{member_id}' not found.", 404)
            if require_pending and not isinstance(member.get("pending_model_switch"), dict):
                return {"ok": True, "deferred": False, "skipped": True, "member": dict(member)}

            old_driver = str(member.get("driver_id") or "")
            old_model = str(member.get("model") or "").strip()
            old_label = f"{old_driver}/{old_model or 'default'}"
            new_driver = str(switch_spec.get("driver_id") or old_driver).strip()
            new_model = str(switch_spec.get("model") or "").strip()
            new_label = f"{new_driver}/{new_model}"

            digest_sections: list[str] = []
            task_text = str(room.get("task") or "").strip()
            if task_text:
                digest_sections.append(f"### Room Task\n{roster._clip(task_text, 1500)}")
            board_catchup = roster.compute_catchup(
                room.get("messages") or [],
                members,
                since_seq=0,
                budget_chars=7500,
                channel="group",
            )
            if board_catchup:
                digest_sections.append(f"### Group Board History\n{board_catchup}")
            if log_summary:
                digest_sections.append(f"### Your Recent Private Turns\n{log_summary}")
            handoff = roster._clip("\n\n".join(digest_sections), 12000) if digest_sections else ""

            member["driver_id"] = new_driver
            member["model"] = new_model
            if "effort" in switch_spec:
                member["effort"] = switch_spec.get("effort")
            elif new_driver != old_driver:
                member["effort"] = None
            member["session_id"] = None
            member["session_cwd"] = None
            member["health_state"] = "ok"
            member["cooldown_until"] = None
            member["consecutive_failures"] = 0
            member["last_error_kind"] = None
            member["pending_model_switch"] = None
            member["catchup_digest"] = handoff
            member["catchup_chars"] = len(handoff)
            member["catchup_delivered"] = False

            mark_blockers_resolved(room, member_id=member_id, include_signal_types=("health",))
            handle = str(member.get("handle") or member.get("name") or member_id)
            reason = str(switch_spec.get("reason") or "").strip()
            card_text = f"@{handle} 已平滑切换模型：{old_label} → {new_label}"
            if reason:
                card_text += f"（原因：{reason}）"
            notice_msg = self._append_message(
                room,
                role="system",
                kind="health",
                signal="health",
                channel="group",
                wake_member_ids=[],
                member_id=member_id,
                member_name=member.get("name") or handle,
                text=card_text,
            )
            notice_msg["health_resolved"] = True
            self._save_v2(room_id, room)
            mem_snap = dict(member)
            summary = self._summarize_v2(room)

        self._emit("message_created", room_id, {"message": notice_msg})
        self._emit(
            "board_signal",
            room_id,
            {
                "seq": notice_msg["seq"],
                "signal": "health",
                "member_id": member_id,
                "text": str(notice_msg.get("text") or "")[:240],
            },
        )
        self._emit("member_updated", room_id, {"member": mem_snap})
        self._emit(
            "member_status_updated",
            room_id,
            {
                "member_id": member_id,
                "health_state": "ok",
                "cooldown_until": None,
                "consecutive_failures": 0,
                "last_error_kind": None,
                "pending_model_switch": None,
            },
        )
        self._emit("room_updated", room_id, {"room": summary})
        self.coordinator.notify(room_id)
        return {"ok": True, "deferred": False, "member": mem_snap, "message": notice_msg}

    def _apply_pending_model_switch(self, room_id: str, member_id: str) -> dict[str, Any] | None:
        with self._get_room_lock(room_id):
            try:
                room = self._load_v2(room_id)
            except EngineError:
                return None
            member = roster.find_member(room.get("members") or [], member_id)
            if not member or member.get("removed"):
                return None
            pending = member.get("pending_model_switch")
            if not isinstance(pending, dict) or not pending.get("model"):
                return None
            switch_spec = dict(pending)
        try:
            res = self._apply_model_switch(room_id, member_id, switch_spec, require_pending=True)
            if res.get("skipped"):
                return None
            return res
        except EngineError:
            return None

    def kick_member(self, room_id: str, member_id: str) -> dict[str, Any]:
        cancelled_turn = False
        turn_id = None
        with self._lock:
            active_map = self._active_turns.get(room_id) or {}
            active_info = active_map.get(member_id)
            if active_info:
                turn_id = active_info["turn_id"]
                cancelled_turn = active_info["token"].cancel("member_kicked")
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            member = roster.find_member(room.get("members") or [], member_id)
            if not member:
                raise EngineError(f"Member '{member_id}' not found.", 404)
            member["removed"] = True
            member["removed_at"] = time.time()
            member["is_lead"] = False
            if room.get("lead_member_id") == member_id:
                nxt = roster.choose_lead(room["members"])
                room["lead_member_id"] = nxt["id"] if nxt else None
                if nxt:
                    nxt["is_lead"] = True
            affected_handoffs = roster.flag_handoffs_for_removed_member(room.get("handoffs") or [], member)
            sys_msg = self._append_message(
                room,
                role="system",
                kind="member_kicked",
                member_id=member_id,
                member_name=member["name"],
                affected_handoffs=affected_handoffs,
                text=(
                    f"已将 {member['name']} 移出群聊。"
                    + (f" 受影响的交接步骤：{affected_handoffs}。" if affected_handoffs else "")
                ),
                wake_member_ids=[],
            )
            self._save_v2(room_id, room)
        if cancelled_turn and turn_id:
            self._emit("turn_cancelled", room_id, {"turn_id": turn_id, "member_id": member_id, "reason": "member_kicked"})
        self._emit("member_kicked", room_id, {
            "member_id": member_id,
            "member": dict(member),
            "cancelled_turn": cancelled_turn,
            "affected_handoffs": affected_handoffs,
            "system_message": sys_msg,
        })
        self._emit("message_created", room_id, {"message": sys_msg})
        self._emit("room_updated", room_id, {"room": self._summarize_v2(room)})
        return {"ok": True, "cancelled_turn": cancelled_turn, "affected_handoffs": affected_handoffs}

    # ------------------------------------------------------------------ messaging & routing

    def _get_stop_event(self, room_id: str) -> threading.Event:
        with self._lock:
            ev = self._stop_events.get(room_id)
            if ev is None:
                ev = threading.Event()
                self._stop_events[room_id] = ev
            return ev

    def stop_turns(self, room_id: str, member_id: str | None = None) -> int:
        stopped = 0
        to_emit: list[tuple[str, str]] = []
        with self._lock:
            if member_id is None:
                self._stop_events.setdefault(room_id, threading.Event()).set()
            active_map = self._active_turns.get(room_id) or {}
            targets = [member_id] if member_id else list(active_map.keys())
            for mid in targets:
                info = active_map.get(mid)
                if info and info["token"].cancel("stopped"):
                    stopped += 1
                    to_emit.append((info["turn_id"], mid))
        for tid, mid in to_emit:
            self._emit("turn_cancelled", room_id, {"turn_id": tid, "member_id": mid, "reason": "stopped"})
        if member_id is None:
            try:
                folder = self._room_dir(room_id)
                if self._is_v2_room(folder):
                    with self._get_room_lock(room_id):
                        room = self._load_v2(room_id)
                        if room.get("routing_mode") == "board":
                            max_seq = max(0, int(room.get("next_seq") or 1) - 1)
                            changed = False
                            for m in room.get("members") or []:
                                if int(m.get("last_woken_seq") or 0) < max_seq:
                                    m["last_woken_seq"] = max_seq
                                    changed = True
                            if changed:
                                self._save_v2(room_id, room)
            except EngineError:
                pass
            self.coordinator.notify(room_id)
        return stopped

    def continue_discussion(self, room_id: str, rounds: Any = 1) -> dict[str, Any]:
        """Continue an idle group discussion for 1..3 additional sequential rounds."""
        extra_rounds = _clamp_int(rounds, 1, 3, 1)
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            if bool(self._active_turns.get(room_id)) or room.get("status") == "running":
                raise EngineError("当前仍有成员正在发言，请稍后再继续讨论。", 409)
            routing_mode = room.get("routing_mode") or "board"
            channel = "group:review" if room.get("workflow") == "staged" and room.get("phase") == "review" else (
                "group:discuss" if room.get("workflow") == "staged" else "group"
            )
            sys_msg = self._append_message(
                room,
                role="system",
                kind="continue_discussion",
                text=f"继续讨论（+{extra_rounds} 轮）",
                channel=channel,
                wake_member_ids=[],
            )
            room["status"] = "running"
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)
        self._get_stop_event(room_id).clear()
        self._emit("message_created", room_id, {"message": sys_msg})
        self._emit("room_updated", room_id, {"room": summary})
        self._spawn_room_task(
            room_id,
            self._route_after_message,
            room_id,
            sys_msg,
            routing_mode,
            extra_rounds,
            True,
        )
        return {"ok": True, "rounds": extra_rounds}

    # ------------------------------------------------------------------ private logs & read tracking

    def _member_log_path(self, room_id: str, member_id: str) -> Path:
        if not member_id or "\x00" in member_id or ".." in member_id or "/" in member_id or "\\" in member_id:
            raise EngineError("Invalid member id.", 400)
        logs_dir = (self._room_dir(room_id) / "member_logs").resolve()
        target = (logs_dir / f"{member_id}.jsonl").resolve()
        try:
            target.relative_to(logs_dir)
        except ValueError as exc:
            raise EngineError("Member id escapes log directory.", 403) from exc
        return target

    def _append_member_log(self, room_id: str, member_id: str, entry: dict[str, Any]) -> str:
        log_id = str(entry.get("id") or f"log-{secrets.token_hex(4)}")
        payload = {"id": log_id, **entry}
        target = self._member_log_path(room_id, member_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(line)
        return log_id

    def get_member_logs(self, room_id: str, member_id: str, limit: int = 50) -> dict[str, Any]:
        room = self._load_v2(room_id)
        if not roster.find_member(room.get("members") or [], member_id):
            raise EngineError(f"Member '{member_id}' not found.", 404)
        cap = _clamp_int(limit, 1, 200, 50)
        target = self._member_log_path(room_id, member_id)
        if not target.is_file():
            return {"member_id": member_id, "logs": []}
        try:
            raw_lines = [ln for ln in target.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        except OSError:
            return {"member_id": member_id, "logs": []}
        entries: list[dict[str, Any]] = []
        for ln in raw_lines[-cap:]:
            try:
                parsed = json.loads(ln)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                entries.append(parsed)
        return {"member_id": member_id, "logs": entries}

    def mark_room_read(self, room_id: str, last_read_seq: int) -> dict[str, Any]:
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            max_seq = max(0, int(room.get("next_seq") or 1) - 1)
            existing = int(room.get("user_last_read_seq") or 0)
            clamped = _clamp_int(last_read_seq, 0, max_seq, existing)
            new_val = max(existing, clamped)
            room["user_last_read_seq"] = new_val
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)
        self._emit("room_updated", room_id, {"room": summary})
        return {"user_last_read_seq": new_val}

    # ------------------------------------------------------------------ unattended, director & questions

    def _read_room_memory_text(self, ws_str: str | None) -> str:
        if not ws_str:
            return ""
        mem_path = Path(ws_str) / ".council" / "memory.md"
        if not mem_path.is_file():
            return ""
        try:
            raw_mem = mem_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""
        if raw_mem and raw_mem != "# Project Memory":
            return raw_mem[:3000]
        return ""

    def control_unattended(self, room_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise EngineError("Unattended payload must be an object.", 400)
        action = str(payload.get("action") or "").strip().lower()
        valid_actions = ("start", "pause", "resume", "extend", "stop", "checkin_now", "pause_checkin", "resume_checkin", "set_checkin_interval")
        if action not in valid_actions:
            raise EngineError(
                f"Invalid unattended action '{action}'. Must be one of: {', '.join(valid_actions)}.",
                400,
            )

        now = time.time()
        should_stop = False
        should_notify = False
        spawn_manual_checkin = False
        ws_for_unattended_cp: Path | None = None
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            u = ensure_unattended_state(room)
            members = list(room.get("members") or [])

            if action == "start":
                if room.get("workspace"):
                    ws_for_unattended_cp = Path(room["workspace"])
                req_dir = payload.get("director_member_id")
                if req_dir is not None and str(req_dir).strip():
                    dm = roster.find_member(members, str(req_dir).strip())
                    if not dm or dm.get("removed"):
                        raise EngineError(f"Director member '{req_dir}' not found.", 404)
                    dir_id: str | None = dm["id"]
                else:
                    lead = roster.choose_lead(members, room.get("lead_member_id"))
                    dir_id = lead["id"] if lead else None
                u["director_member_id"] = dir_id
                u["enabled"] = True
                u["status"] = "running"
                u["started_at"] = now
                u["ended_at"] = None
                u["stop_reason"] = None
                raw_limit = payload.get("time_limit_minutes")
                try:
                    limit_mins = int(raw_limit) if raw_limit is not None else 0
                except (TypeError, ValueError):
                    limit_mins = 0
                u["ends_at"] = (now + limit_mins * 60) if limit_mins > 0 else None
                if "checkin_interval_sec" in payload and payload["checkin_interval_sec"] is not None:
                    interval_sec = _clamp_int(payload["checkin_interval_sec"], 1, 7200, 900)
                elif "checkin_interval_minutes" in payload and payload["checkin_interval_minutes"] is not None:
                    interval_sec = _clamp_int(payload["checkin_interval_minutes"], 5, 120, 15) * 60
                else:
                    interval_sec = 900
                u["checkin_interval_sec"] = interval_sec
                u["checkin_paused"] = False
                u["last_checkin_at"] = None
                u["next_checkin_at"] = now + interval_sec
                should_notify = True

            elif action == "pause":
                u["status"] = "paused"
                u["checkin_paused"] = True

            elif action == "resume":
                u["enabled"] = True
                u["status"] = "running"
                u["checkin_paused"] = False
                u["ended_at"] = None
                u["stop_reason"] = None
                if "time_limit_minutes" in payload:
                    raw_limit = payload.get("time_limit_minutes")
                    try:
                        limit_mins = int(raw_limit) if raw_limit is not None else 0
                    except (TypeError, ValueError):
                        limit_mins = 0
                    u["ends_at"] = (now + limit_mins * 60) if limit_mins > 0 else None
                elif payload.get("extend_minutes") is not None or payload.get("add_minutes") is not None:
                    raw_ext = payload.get("extend_minutes") if payload.get("extend_minutes") is not None else payload.get("add_minutes")
                    ext_mins = _clamp_int(raw_ext, 1, 1440, 30)
                    base = max(now, float(u.get("ends_at") or now))
                    u["ends_at"] = base + ext_mins * 60
                interval_sec = max(1, int(u.get("checkin_interval_sec") or 900))
                u["next_checkin_at"] = now + interval_sec
                should_notify = True

            elif action == "extend":
                if payload.get("clear_time_limit"):
                    u["ends_at"] = None
                else:
                    raw_ext = payload.get("extend_minutes") if payload.get("extend_minutes") is not None else payload.get("add_minutes")
                    ext_mins = _clamp_int(raw_ext, 1, 1440, 30)
                    base = max(now, float(u.get("ends_at") or now))
                    u["ends_at"] = base + ext_mins * 60
                should_notify = bool(u.get("enabled") and u.get("status") == "running")

            elif action == "pause_checkin":
                u["checkin_paused"] = True

            elif action == "resume_checkin":
                u["checkin_paused"] = False
                interval_sec = max(1, int(u.get("checkin_interval_sec") or 900))
                u["next_checkin_at"] = now + interval_sec
                should_notify = bool(u.get("enabled") and u.get("status") == "running")

            elif action == "stop":
                u["enabled"] = False
                u["status"] = "stopped"
                u["ended_at"] = now
                u["stop_reason"] = "user_stopped"
                u["next_checkin_at"] = None
                should_stop = True

            elif action == "checkin_now":
                u["next_checkin_at"] = now
                should_notify = True
                spawn_manual_checkin = bool(u.get("enabled") and u.get("status") == "running")

            elif action == "set_checkin_interval":
                if "checkin_interval_sec" in payload and payload["checkin_interval_sec"] is not None:
                    interval_sec = _clamp_int(
                        payload["checkin_interval_sec"],
                        1,
                        7200,
                        int(u.get("checkin_interval_sec") or 900),
                    )
                else:
                    cur_mins = max(5, int(u.get("checkin_interval_sec") or 900) // 60)
                    interval_sec = _clamp_int(payload.get("checkin_interval_minutes"), 5, 120, cur_mins) * 60
                u["checkin_interval_sec"] = interval_sec
                u["next_checkin_at"] = now + interval_sec
                should_notify = bool(u.get("enabled") and u.get("status") == "running")

            self._save_v2(room_id, room)
            u_snap = dict(u)
            summary = self._summarize_v2(room)

        if action == "start" and ws_for_unattended_cp is not None and ws_for_unattended_cp.is_dir():
            safety_prefs = self.settings.get_safety_preferences()
            if safety_prefs.get("auto_checkpoint_before_unattended", True) and checkpoints.is_git_repo(ws_for_unattended_cp):
                unattended_cp: dict[str, Any] | None = None
                try:
                    with worktree_dag.workspace_lock(ws_for_unattended_cp, room_id=room_id, timeout=15.0):
                        unattended_cp = checkpoints.create_checkpoint(
                            ws_for_unattended_cp,
                            self._room_dir(room_id),
                            room_id,
                            message="Auto checkpoint before unattended mode",
                            kind="auto_pre_unattended",
                        )
                except (checkpoints.CheckpointError, worktree_dag.WorktreeError):
                    unattended_cp = None
                if unattended_cp is not None:
                    self._emit("checkpoint_created", room_id, {"checkpoint": unattended_cp})
        if action in ("start", "resume"):
            self._get_stop_event(room_id).clear()
            self.coordinator.reset_wrapup(room_id)
            self.coordinator.reset_presence_hops(room_id)
        if should_stop:
            self.stop_turns(room_id)
        self._emit("unattended_updated", room_id, {"unattended": u_snap})
        self._emit("room_updated", room_id, {"room": summary})
        if should_notify:
            self.coordinator.notify(room_id)
        if spawn_manual_checkin and not self.coordinator.is_running():
            if self.coordinator.try_claim_director(room_id):
                try:
                    self._spawn_room_task(
                        room_id,
                        self._execute_director_checkin,
                        room_id,
                        trigger="Manual check-in",
                        manual=True,
                        _director_claimed=True,
                    )
                except Exception:
                    self.coordinator.release_director(room_id)
        return {"ok": True, "unattended": u_snap}

    def post_director_message(self, room_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        text = str((payload or {}).get("text") or "").strip()
        if not text:
            raise EngineError("Message text cannot be empty.", 400)
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            msg = self._append_message(
                room,
                role="human",
                text=text,
                channel="director",
                wake_member_ids=[],
            )
            self._save_v2(room_id, room)
        self._emit("message_created", room_id, {"message": msg})
        self.coordinator.acquire_director(room_id)
        try:
            self._spawn_room_task(
                room_id,
                self._execute_director_checkin,
                room_id,
                trigger=f"Operator message: {text[:120]}",
                manual=True,
                operator_note=text,
                _director_claimed=True,
            )
        except Exception:
            self.coordinator.release_director(room_id)
            raise
        return {"message": msg, "triggered": True}

    def answer_question(self, room_id: str, qid: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = payload or {}
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            questions.ensure_questions_fields(room)
            try:
                q = questions.answer_as_operator(
                    room,
                    qid,
                    answer_options=data.get("answer_options"),
                    answer_text=data.get("answer_text"),
                )
            except KeyError as exc:
                raise EngineError(f"Question '{qid}' not found.", 404) from exc
            except ValueError as exc:
                raise EngineError(str(exc), 400) from exc
            ans_summary = questions.format_answer_summary(q)
            q_title = str(q.get("title") or qid).strip()
            sys_msg = self._append_message(
                room,
                role="system",
                kind="question",
                question_id=qid,
                text=f"问题已回复：{q_title} — {ans_summary}"[:400],
                channel="group",
                wake_member_ids=[],
            )
            self._save_v2(room_id, room)
            q_snap = dict(q)
            summary = self._summarize_v2(room)
        self._emit("question_updated", room_id, {"question": q_snap})
        self._emit("message_created", room_id, {"message": sys_msg})
        self._emit("room_updated", room_id, {"room": summary})
        self.coordinator.notify(room_id)
        return {"ok": True, "question": q_snap, "message": sys_msg}

    def dismiss_question(self, room_id: str, qid: str) -> dict[str, Any]:
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            questions.ensure_questions_fields(room)
            try:
                q = questions.dismiss_as_operator(room, qid)
            except KeyError as exc:
                raise EngineError(f"Question '{qid}' not found.", 404) from exc
            except ValueError as exc:
                raise EngineError(str(exc), 400) from exc
            q_title = str(q.get("title") or qid).strip()
            sys_msg = self._append_message(
                room,
                role="system",
                kind="question",
                question_id=qid,
                text=f"问题已忽略：{q_title}"[:300],
                channel="group",
                wake_member_ids=[],
            )
            self._save_v2(room_id, room)
            q_snap = dict(q)
            summary = self._summarize_v2(room)
        self._emit("question_updated", room_id, {"question": q_snap})
        self._emit("message_created", room_id, {"message": sys_msg})
        self._emit("room_updated", room_id, {"room": summary})
        self.coordinator.notify(room_id)
        return {"ok": True, "question": q_snap, "message": sys_msg}

    def _execute_director_checkin(
        self,
        room_id: str,
        *,
        trigger: str = "scheduled",
        manual: bool = False,
        wrap_up_reason: str | None = None,
        operator_note: str = "",
        _director_claimed: bool = False,
    ) -> dict[str, Any]:
        if not _director_claimed:
            self.coordinator.acquire_director(room_id)
        try:
            now = time.time()
            with self._lock:
                active_ids_snap = set((self._active_turns.get(room_id) or {}).keys())

            with self._get_room_lock(room_id):
                room = self._load_v2(room_id)
                u = ensure_unattended_state(room)
                questions.ensure_questions_fields(room)
                members = list(room.get("members") or [])
                dir_id = u.get("director_member_id")
                director = roster.find_member(members, str(dir_id)) if dir_id else None
                if not director or director.get("removed"):
                    director = roster.choose_lead(members, room.get("lead_member_id"))
                if not director:
                    return {"ok": False, "error": "No director member available."}
                u["director_member_id"] = director["id"]
                u["last_checkin_at"] = now
                if u.get("enabled") and u.get("status") == "running" and not wrap_up_reason:
                    interval = max(1, int(u.get("checkin_interval_sec") or 900))
                    u["next_checkin_at"] = now + interval
                last_dir_seq = int(room.get("director_last_read_seq") or 0)
                signal_notes: list[str] = []
                for m in room.get("messages") or []:
                    mseq = int(m.get("seq") or 0)
                    if mseq <= last_dir_seq:
                        continue
                    sig = str(m.get("signal") or "").strip().lower()
                    if sig in ("milestone", "blocker", "health", "director") or m.get("kind") == "question":
                        label = m.get("member_name") or m.get("role") or "system"
                        snippet = " ".join(str(m.get("text") or "").split())[:200]
                        tag = sig.upper() if sig else str(m.get("kind") or "event").upper()
                        signal_notes.append(f"#{mseq} [{tag}] {label}: {snippet}")
                dir_qs = questions.open_questions(room, audience="director")
                op_qs = questions.open_questions(room, audience="operator")
                max_seq_seen = max((int(m.get("seq") or 0) for m in (room.get("messages") or [])), default=0)
                memory_text = self._read_room_memory_text(room.get("workspace"))
                room_snap = dict(room)
                room_snap["messages"] = list(room.get("messages") or [])
                room_snap["members"] = members
                director_snap = dict(director)
                self._save_v2(room_id, room)

            prompt = board_protocol.build_director_checkin_prompt(
                room_snap,
                director_snap,
                trigger=trigger,
                signal_notes=signal_notes,
                director_questions=dir_qs,
                operator_questions=op_qs,
                active_member_ids=active_ids_snap,
                memory_text=memory_text,
                wrap_up_reason=wrap_up_reason,
            )
            if operator_note and operator_note not in prompt:
                prompt = f"{prompt}\n\n## Direct Operator Message\n{operator_note}"

            res = self._execute_member_turn(
                room_id,
                director_snap,
                channel="director",
                read_only_override=True,
                force_cold=False,
                prompt_mode="director",
                prompt_override=prompt,
                strip_controls=True,
                wake_reason=f"director:{trigger[:40]}",
                no_wake=True,
            )
            ok = bool(res and res.get("ok") and not res.get("cancelled"))
            raw_text = str((res or {}).get("raw_text") or (res or {}).get("text") or "")
            parsed = (
                (res or {}).get("parsed_board")
                if ok and isinstance((res or {}).get("parsed_board"), dict)
                else board_protocol.parse_board_reply(raw_text, is_director=True, members=members)
            )
            if not ok and wrap_up_reason is None:
                return res

            updated_questions: list[dict[str, Any]] = []
            created_messages: list[dict[str, Any]] = []
            scorecard_msg: dict[str, Any] | None = None
            scorecard_data: dict[str, Any] | None = None
            unattended_completed = False
            did_steer = False
            memory_notes_to_append: Any = None
            ws_for_mem: Path | None = None
            u_snap: dict[str, Any] | None = None
            summary: dict[str, Any] | None = None
            swap_model_spec: dict[str, Any] | None = None
            live_members_for_swap: list[dict[str, Any]] = []

            with self._get_room_lock(room_id):
                room = self._load_v2(room_id)
                u = ensure_unattended_state(room)
                questions.ensure_questions_fields(room)
                live_members = list(room.get("members") or [])
                if ok:
                    room["director_last_read_seq"] = max(int(room.get("director_last_read_seq") or 0), max_seq_seen)
                    if isinstance(parsed.get("swap_model"), dict):
                        swap_model_spec = dict(parsed["swap_model"])
                        live_members_for_swap = [dict(m) for m in live_members]

                # 1. Triage open questions.
                if ok:
                    for item in parsed.get("triage_questions") or []:
                        if not isinstance(item, dict):
                            continue
                        qid = str(item.get("id") or item.get("question_id") or "").strip()
                        act = str(item.get("action") or "").strip().lower()
                        if not qid or not act:
                            continue
                        try:
                            tq = questions.triage_question(
                                room,
                                qid,
                                action=act,
                                answer_text=item.get("answer_text") if "answer_text" in item else item.get("answer"),
                                answer_options=item.get("answer_options"),
                                director_note=item.get("director_note") if "director_note" in item else item.get("note"),
                                options=item.get("options"),
                                multi_select=item.get("multi_select"),
                                merge_into_id=item.get("merge_into_id"),
                            )
                        except (KeyError, ValueError):
                            continue
                        updated_questions.append(dict(tq))
                        if act == "escalate" or tq.get("status") == "answered":
                            q_title = str(tq.get("title") or qid).strip()
                            if tq.get("status") == "answered":
                                q_card_text = f"主管已回复：{q_title} — {questions.format_answer_summary(tq)}"
                            else:
                                q_card_text = f"主管转交人类决策：{q_title}"
                            q_msg = self._append_message(
                                room,
                                role="system",
                                kind="question",
                                question_id=qid,
                                channel="group",
                                wake_member_ids=[],
                                text=q_card_text[:400],
                            )
                            created_messages.append(q_msg)

                # 2. Live steer message published to main group board.
                steer_obj = parsed.get("steer") if ok else None
                if isinstance(steer_obj, dict):
                    steer_body = str(
                        steer_obj.get("body") or steer_obj.get("text") or steer_obj.get("message") or ""
                    ).strip()
                    if steer_body:
                        notify_all = bool(steer_obj.get("notify_all", True))
                        if notify_all:
                            wake_ids = [
                                m["id"]
                                for m in roster.routable_members(live_members)
                                if m["id"] != director_snap["id"]
                            ]
                        else:
                            targets = steer_obj.get("targets") or []
                            wake_ids = self._resolve_next_target_ids(
                                list(targets) if isinstance(targets, list) else [targets],
                                live_members,
                                exclude_id=director_snap["id"],
                            )
                            if not wake_ids:
                                matched, saw = roster.resolve_mentions(steer_body, None, live_members)
                                if saw:
                                    wake_ids = [m["id"] for m in matched if m["id"] != director_snap["id"]]
                        steer_summary = " ".join(str(steer_obj.get("summary") or steer_body.splitlines()[0]).split())[:140]
                        steer_msg = self._append_message(
                            room,
                            role="assistant",
                            member_id=director_snap["id"],
                            member_name=director_snap["name"],
                            driver_id=director_snap["driver_id"],
                            model=director_snap.get("model"),
                            channel="group",
                            signal="steer",
                            signal_summary=steer_summary,
                            text=steer_body,
                            status="done",
                            wake_member_ids=wake_ids,
                        )
                        created_messages.append(steer_msg)
                        did_steer = True

                # 3. Direct Director ask to operator.
                ask_obj = parsed.get("ask") if ok else None
                if isinstance(ask_obj, dict):
                    q_title = str(ask_obj.get("title") or "").strip()
                    q_body = str(ask_obj.get("body") or q_title).strip()
                    if q_title or q_body:
                        board_seq = ((res or {}).get("message") or {}).get("seq")
                        q, _sim = questions.create_question(
                            room,
                            asker_kind="director",
                            asker_member_id=director_snap["id"],
                            title=(q_title or q_body)[:120],
                            body=q_body,
                            options=ask_obj.get("options"),
                            multi_select=bool(ask_obj.get("multi_select", False)),
                            fallback_action=ask_obj.get("fallback_action") or ask_obj.get("fallback"),
                            audience="operator",
                            board_post_seq=board_seq,
                        )
                        updated_questions.append(dict(q))
                        q_msg = self._append_message(
                            room,
                            role="system",
                            kind="question",
                            question_id=q["id"],
                            channel="group",
                            wake_member_ids=[],
                            text=f"主管请求决策：{q.get('title') or q_body[:80]}"[:300],
                        )
                        created_messages.append(q_msg)

                # 4. Completion / time-limit wrap-up + Final Scorecard.
                comp_obj = parsed.get("complete") if (ok and isinstance(parsed.get("complete"), dict)) else None
                if comp_obj is not None or wrap_up_reason is not None:
                    ended_at = time.time()
                    reason = wrap_up_reason or str((comp_obj or {}).get("reason") or "director_complete")
                    u["enabled"] = False
                    u["status"] = "completed"
                    u["ended_at"] = ended_at
                    u["stop_reason"] = reason
                    u["next_checkin_at"] = None
                    sc_summary = str(
                        (comp_obj or {}).get("summary")
                        or ((res or {}).get("text") if ok else "")
                        or f"Unattended session ended ({reason})."
                    ).strip()
                    memory_notes_to_append = (comp_obj or {}).get("memory_notes")
                    scorecard_data = {
                        "summary": sc_summary,
                        "reason": reason,
                        "memory_notes": memory_notes_to_append,
                    }
                    scorecard_msg = self._append_message(
                        room,
                        role="system",
                        kind="scorecard",
                        channel="group",
                        signal="milestone",
                        wake_member_ids=[],
                        text=sc_summary,
                        scorecard=scorecard_data,
                    )
                    created_messages.append(scorecard_msg)
                    ws_for_mem = Path(room["workspace"]) if room.get("workspace") else None
                    unattended_completed = True

                self._save_v2(room_id, room)
                u_snap = dict(u)
                summary = self._summarize_v2(room)

            # Persist memory notes outside room_lock.
            if memory_notes_to_append and ws_for_mem and ws_for_mem.is_dir():
                if isinstance(memory_notes_to_append, list):
                    notes_text = "\n".join(f"- {str(x).strip()}" for x in memory_notes_to_append if str(x).strip())
                else:
                    notes_text = str(memory_notes_to_append).strip()
                if notes_text:
                    date_str = datetime.now().strftime("%Y-%m-%d")
                    try:
                        with worktree_dag.workspace_lock(ws_for_mem, room_id=room_id, timeout=10.0):
                            mem_path = ws_for_mem / ".council" / "memory.md"
                            mem_path.parent.mkdir(parents=True, exist_ok=True)
                            existing = mem_path.read_text(encoding="utf-8", errors="replace") if mem_path.is_file() else "# Project Memory\n"
                            sep = "\n\n" if existing.strip() else ""
                            mem_path.write_text(
                                f"{existing.rstrip()}{sep}## Unattended Summary ({date_str})\n{notes_text}\n",
                                encoding="utf-8",
                            )
                    except (worktree_dag.WorktreeError, OSError):
                        pass

            for q_item in updated_questions:
                self._emit("question_updated", room_id, {"question": q_item})
            for cm in created_messages:
                self._emit("message_created", room_id, {"message": cm})
            if scorecard_msg is not None and scorecard_data is not None:
                self._emit("scorecard_created", room_id, {"message": scorecard_msg, "scorecard": scorecard_data})
            if unattended_completed and u_snap is not None:
                self._emit("unattended_updated", room_id, {"unattended": u_snap})
            if summary is not None:
                self._emit("room_updated", room_id, {"room": summary})
            if did_steer:
                self.coordinator.pull_checkin_earlier(room_id, 600.0, 60.0)
                self.coordinator.notify(room_id)
            elif updated_questions:
                self.coordinator.notify(room_id)
            if swap_model_spec is not None:
                raw_ref = str(
                    swap_model_spec.get("member_id")
                    or swap_model_spec.get("member")
                    or swap_model_spec.get("handle")
                    or swap_model_spec.get("target")
                    or ""
                ).strip()
                ref_norm = raw_ref.lstrip("@").strip().lower()
                target_mem = (
                    next(
                        (
                            m
                            for m in live_members_for_swap
                            if not m.get("removed")
                            and (
                                str(m.get("id") or "").lower() == ref_norm
                                or str(m.get("handle") or "").strip().lower() == ref_norm
                                or str(m.get("name") or "").strip().lower() == ref_norm
                            )
                        ),
                        None,
                    )
                    if ref_norm
                    else None
                )
                if target_mem is not None:
                    sw_payload: dict[str, Any] = {"interrupt": False}
                    for k in ("driver_id", "model", "effort", "reason"):
                        if k in swap_model_spec and swap_model_spec[k] is not None:
                            sw_payload[k] = swap_model_spec[k]
                    try:
                        self.switch_member_model(room_id, target_mem["id"], sw_payload)
                    except EngineError:
                        pass
            return res
        finally:
            self.coordinator.release_director(room_id)

    def _schedule_cross_family_review(self, room_id: str, author_id: str, target_msg: dict[str, Any]) -> None:
        with self._lock:
            active_ids = set((self._active_turns.get(room_id) or {}).keys())
        with self._get_room_lock(room_id):
            try:
                room = self._load_v2(room_id)
            except EngineError:
                return
            members = list(room.get("members") or [])
            reviewer = pick_cross_family_reviewer(members, author_id, active_ids)
            if not reviewer:
                return
            reviewer["review_count"] = int(reviewer.get("review_count") or 0) + 1
            reviewer["last_reviewed_at"] = time.time()
            author = roster.find_member(members, author_id)
            ws_str = room.get("workspace")
            author_wt = (author or {}).get("worktree_path")
            author_br = (author or {}).get("worktree_branch")
            reviewer_snap = dict(reviewer)
            author_snap = dict(author) if author else {"id": author_id, "name": target_msg.get("member_name") or author_id}
            room_snap = dict(room)
            room_snap["members"] = members
            room_snap["messages"] = list(room.get("messages") or [])
            self._save_v2(room_id, room)

        diff_text = ""
        if ws_str and author_wt and author_br and Path(ws_str).is_dir():
            try:
                diff_data = worktree_dag.diff_member_worktree(Path(ws_str), Path(author_wt), str(author_br))
                diff_text = _format_diff_for_prompt(diff_data, MAX_REVIEW_DIFF_CHARS)
            except Exception:
                diff_text = ""

        prompt = board_protocol.build_cross_family_review_prompt(
            room_snap,
            reviewer_snap,
            author_snap,
            target_msg,
            diff_text=diff_text,
        )

        def _run_review() -> None:
            self._execute_member_turn(
                room_id,
                reviewer_snap,
                channel="group",
                read_only_override=True,
                force_cold=True,
                prompt_mode="cross_family_review",
                prompt_override=prompt,
                reply_to_seq_override=int(target_msg["seq"]) if target_msg.get("seq") is not None else None,
                strip_controls=True,
                wake_reason="cross_family_review",
                no_wake=True,
            )

        self._spawn_room_task(room_id, _run_review)

    def _resolve_next_target_ids(self, next_targets: list[Any], members: list[dict[str, Any]], *, exclude_id: str = "") -> list[str]:
        if not next_targets:
            return []
        eligible = roster.routable_members(members)
        resolved_ids: list[str] = []
        raw_tokens: list[str] = []
        for item in next_targets:
            if isinstance(item, dict):
                tid = str(item.get("id") or "").strip()
                if tid and any(m["id"] == tid for m in eligible):
                    if tid != exclude_id and tid not in resolved_ids:
                        resolved_ids.append(tid)
                    continue
                ref = str(item.get("handle") or item.get("name") or tid).strip()
                if ref:
                    raw_tokens.append(ref)
            elif str(item or "").strip():
                raw_tokens.append(str(item).strip())
        if raw_tokens:
            joined = " ".join(t if t.startswith("@") else f"@{t}" for t in raw_tokens)
            matched, saw = roster.resolve_mentions(joined, raw_tokens, eligible)
            if saw:
                for m in matched:
                    if m["id"] != exclude_id and m["id"] not in resolved_ids:
                        resolved_ids.append(m["id"])
        return resolved_ids

    @staticmethod
    def _sanitize_attachments(raw: Any) -> list[dict[str, Any]]:
        if not isinstance(raw, list):
            return []
        cleaned: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            copy_item = {
                k: v for k, v in item.items()
                if k not in ("data_base64", "data_url", "base64", "content_base64")
            }
            cleaned.append(copy_item)
        return cleaned

    def save_attachment(self, room_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate, decode, and store a room attachment strictly under attachments/ (never in room_v2.json)."""
        if not isinstance(payload, dict):
            raise EngineError("Attachment payload must be an object.", 400)
        with self._get_room_lock(room_id):
            self._ensure_mutable_v2(room_id)
        folder = self._room_dir(room_id)

        raw_b64 = payload.get("data_base64")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise EngineError("data_base64 is required.", 400)
        b64_body = raw_b64.strip()
        data_uri_mime = ""
        uri_match = _DATA_URI_RE.match(b64_body)
        if uri_match:
            data_uri_mime = uri_match.group(1).strip().lower()
            b64_body = uri_match.group(2)
        b64_compact = re.sub(r"\s+", "", b64_body)
        if len(b64_compact) > (MAX_ATTACHMENT_BYTES * 4 // 3) + 16:
            raise EngineError("Attachment exceeds 10 MB limit.", 413)
        try:
            raw_bytes = base64.b64decode(b64_compact, validate=True)
        except Exception as exc:
            raise EngineError("Invalid base64 attachment data.", 400) from exc
        if not raw_bytes:
            raise EngineError("Attachment payload is empty.", 400)
        if len(raw_bytes) > MAX_ATTACHMENT_BYTES:
            raise EngineError("Attachment exceeds 10 MB limit.", 413)

        raw_name = str(payload.get("label") or payload.get("filename") or payload.get("name") or "attachment").strip()
        raw_name = raw_name.replace("\\", "/")
        base_name = Path(raw_name).name
        base_name = re.sub(r"[\x00-\x1f<>:\"/\\|?*]+", "_", base_name).strip(" .")
        if not base_name or base_name in (".", ".."):
            base_name = "attachment"
        base_name = base_name[:120]

        suffix = Path(base_name).suffix.lower()
        req_mime = str(payload.get("mime_type") or data_uri_mime or "").strip().lower()
        if suffix in SAFE_ATTACHMENT_EXT_MIMES:
            ext = suffix
            mime = SAFE_ATTACHMENT_EXT_MIMES[suffix]
        elif req_mime in _IMAGE_MIME_TO_EXT:
            ext = _IMAGE_MIME_TO_EXT[req_mime]
            mime = req_mime
        elif req_mime.startswith("text/"):
            ext = ".txt"
            mime = "text/plain; charset=utf-8"
        elif req_mime == "application/json":
            ext = ".json"
            mime = "application/json; charset=utf-8"
        elif req_mime == "application/pdf":
            ext = ".pdf"
            mime = "application/pdf"
        else:
            ext = ".bin"
            mime = "application/octet-stream"

        kind = "image" if mime.startswith("image/") else "file"
        safe_label = base_name
        if not safe_label.lower().endswith(ext):
            stem = Path(safe_label).stem or "attachment"
            safe_label = f"{stem[:max(1, 120 - len(ext))]}{ext}"

        att_id = f"att-{int(time.time() * 1000)}-{secrets.token_hex(4)}"
        att_dir = (folder / "attachments").resolve()
        att_dir.mkdir(parents=True, exist_ok=True)
        dest = (att_dir / f"{att_id}{ext}").resolve()
        try:
            dest.relative_to(att_dir)
        except ValueError as exc:
            raise EngineError("Attachment path escapes attachments directory.", 403) from exc
        dest.write_bytes(raw_bytes)
        meta = {
            "id": att_id,
            "label": safe_label,
            "filename": dest.name,
            "mime_type": mime,
            "size": len(raw_bytes),
            "kind": kind,
        }
        _atomic_write_json(att_dir / f"{att_id}.meta.json", meta)
        return {
            "id": att_id,
            "label": safe_label,
            "path": str(dest),
            "mime_type": mime,
            "size": len(raw_bytes),
            "kind": kind,
            "url": f"/api/v2/rooms/{room_id}/attachments/{att_id}",
        }

    def get_attachment_file(self, room_id: str, att_id: str) -> tuple[bytes, str]:
        """Read a stored room attachment strictly confined inside attachments/."""
        folder = self._room_dir(room_id)
        if not self._is_v2_room(folder):
            raise EngineError(f"Room '{room_id}' not found.", 404)
        clean_id = str(att_id or "").strip()
        if not VALID_ATTACHMENT_ID_RE.match(clean_id):
            raise EngineError("Invalid attachment id.", 400)
        att_dir = (folder / "attachments").resolve()
        if not att_dir.is_dir():
            raise EngineError(f"Attachment '{clean_id}' not found.", 404)

        meta_path = (att_dir / f"{clean_id}.meta.json").resolve()
        try:
            meta_path.relative_to(att_dir)
        except ValueError as exc:
            raise EngineError("Invalid attachment path.", 403) from exc
        if meta_path.is_file() and not meta_path.is_symlink():
            meta = _read_json(meta_path)
            if isinstance(meta, dict) and isinstance(meta.get("filename"), str):
                fname = meta["filename"].strip()
                if fname and "/" not in fname and "\\" not in fname and ".." not in fname and "\x00" not in fname:
                    cand = (att_dir / fname).resolve()
                    try:
                        cand.relative_to(att_dir)
                    except ValueError as exc:
                        raise EngineError("Attachment escapes directory.", 403) from exc
                    if cand.is_file() and not cand.is_symlink():
                        mime = str(meta.get("mime_type") or SAFE_ATTACHMENT_EXT_MIMES.get(cand.suffix.lower()) or "application/octet-stream")
                        return cand.read_bytes(), mime

        for cand in sorted(att_dir.glob(f"{clean_id}.*")):
            if cand.name.endswith(".meta.json") or cand.is_symlink() or not cand.is_file():
                continue
            try:
                resolved = cand.resolve()
                resolved.relative_to(att_dir)
            except ValueError:
                continue
            mime = SAFE_ATTACHMENT_EXT_MIMES.get(resolved.suffix.lower(), "application/octet-stream")
            return resolved.read_bytes(), mime
        raise EngineError(f"Attachment '{clean_id}' not found.", 404)

    def _wait_room_turns_stopped(self, room_id: str, member_id: str | None = None, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            with self._lock:
                amap = self._active_turns.get(room_id) or {}
                busy = (member_id in amap) if member_id else bool(amap)
            if not busy:
                return
            time.sleep(0.02)

    def retry_message(self, room_id: str, seq: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Retry an assistant message (cold re-run) or a human message (prune replies and re-route)."""
        data = payload or {}
        if isinstance(seq, bool):
            raise EngineError("Message seq must be an integer.", 400)
        try:
            target_seq = int(seq)
        except (TypeError, ValueError) as exc:
            raise EngineError("Message seq must be an integer.", 400) from exc
        stop_running = bool(data.get("stop_running", False))

        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            target = next((m for m in (room.get("messages") or []) if int(m.get("seq") or -1) == target_seq), None)
            if not target:
                raise EngineError(f"Message seq {target_seq} not found.", 404)
            target_role = str(target.get("role") or "")
            target_mid = str(target.get("member_id") or "")
        if target_role not in ("assistant", "human"):
            raise EngineError("Only human or assistant messages can be retried.", 400)

        if target_role == "assistant":
            with self._lock:
                is_busy = target_mid in (self._active_turns.get(room_id) or {})
            if is_busy:
                if not stop_running:
                    raise EngineError("该成员正在运行中，请先停止或传 stop_running=true。", 409)
                self.stop_turns(room_id, member_id=target_mid)
                self._wait_room_turns_stopped(room_id, member_id=target_mid)

            with self._get_room_lock(room_id):
                room = self._ensure_mutable_v2(room_id)
                msgs = list(room.get("messages") or [])
                orig = next((m for m in msgs if int(m.get("seq") or -1) == target_seq), None)
                if not orig or orig.get("role") != "assistant":
                    raise EngineError(f"Message seq {target_seq} not found.", 404)
                mem = roster.find_member(room.get("members") or [], str(orig.get("member_id") or ""))
                if not mem or mem.get("removed"):
                    raise EngineError("Target member is no longer active.", 404)
                room["messages"] = [m for m in msgs if int(m.get("seq") or -1) != target_seq]
                if isinstance(room.get("turn_diffs"), dict):
                    room["turn_diffs"].pop(str(target_seq), None)
                mem["session_id"] = None
                mem["session_cwd"] = None
                mem["last_seen_seq"] = 0
                mem["health_state"] = "ok"
                mem["cooldown_until"] = None
                mem["consecutive_failures"] = 0
                mem["last_error_kind"] = None
                room["status"] = "running"
                routing_mode = room.get("routing_mode") or "board"
                orig_channel = str(orig.get("channel") or "group")
                orig_reply_to = orig.get("reply_to_seq")
                mem_snap = dict(mem)
                self._save_v2(room_id, room)
                summary = self._summarize_v2(room)

            self._get_stop_event(room_id).clear()
            self._emit("room_updated", room_id, {"room": summary})
            pm = "parallel_roundtable" if routing_mode == "compare" else "board"
            reply_override = int(orig_reply_to) if (isinstance(orig_reply_to, int) and not isinstance(orig_reply_to, bool)) else None

            def _run_retry_assistant() -> None:
                try:
                    self._execute_member_turn(
                        room_id,
                        mem_snap,
                        channel=orig_channel,
                        force_cold=True,
                        reply_to_seq_override=reply_override,
                        prompt_mode=pm,
                        strip_controls=True,
                        wake_reason="retry",
                    )
                finally:
                    upd_summary: dict[str, Any] | None = None
                    with self._get_room_lock(room_id):
                        try:
                            r = self._load_v2(room_id)
                            with self._lock:
                                still_working = bool(self._active_turns.get(room_id))
                            if not still_working and r.get("status") == "running" and r.get("phase") not in ("awaiting_approval", "conflict"):
                                r["status"] = "idle"
                                self._save_v2(room_id, r)
                            upd_summary = self._summarize_v2(r)
                        except EngineError:
                            upd_summary = None
                    if upd_summary is not None:
                        self._emit("room_updated", room_id, {"room": upd_summary})

            self._spawn_room_task(room_id, _run_retry_assistant)
            return {"ok": True, "retried_seq": target_seq, "role": "assistant", "member_id": mem_snap["id"]}

        # Human message retry
        with self._lock:
            is_busy = bool(self._active_turns.get(room_id))
        if is_busy:
            if not stop_running:
                raise EngineError("当前仍有成员正在发言，请先停止或传 stop_running=true。", 409)
            self.stop_turns(room_id)
            self._wait_room_turns_stopped(room_id)

        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            msgs = list(room.get("messages") or [])
            orig = next((m for m in msgs if int(m.get("seq") or -1) == target_seq), None)
            if not orig or orig.get("role") != "human":
                raise EngineError(f"Message seq {target_seq} not found.", 404)
            room["messages"] = [m for m in msgs if int(m.get("seq") or 0) <= target_seq]
            if isinstance(room.get("turn_diffs"), dict):
                room["turn_diffs"] = {
                    k: v for k, v in room["turn_diffs"].items()
                    if not (str(k).isdigit() and int(k) > target_seq)
                }
            for m in roster.active_members(room.get("members") or []):
                m["session_id"] = None
                m["session_cwd"] = None
                m["last_seen_seq"] = 0
                m["last_read_seq"] = max(0, target_seq - 1)
                m["last_woken_seq"] = max(0, target_seq - 1)
            room["user_last_read_seq"] = min(int(room.get("user_last_read_seq") or 0), target_seq)
            room["director_last_read_seq"] = min(int(room.get("director_last_read_seq") or 0), max(0, target_seq - 1))
            room["status"] = "running"
            routing_mode = room.get("routing_mode") or "board"
            target_snap = dict(orig)
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)

        self._get_stop_event(room_id).clear()
        with self._lock:
            self._steer_queues.pop(room_id, None)
        self._emit("room_updated", room_id, {"room": summary})
        self._spawn_room_task(room_id, self._route_after_message, room_id, target_snap, routing_mode)
        return {"ok": True, "retried_seq": target_seq, "role": "human"}

    def edit_and_resend_message(self, room_id: str, seq: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Replace a human message from seq onward with a strictly monotonic new message and re-route."""
        data = payload or {}
        if isinstance(seq, bool):
            raise EngineError("Message seq must be an integer.", 400)
        try:
            target_seq = int(seq)
        except (TypeError, ValueError) as exc:
            raise EngineError("Message seq must be an integer.", 400) from exc
        stop_running = bool(data.get("stop_running", False))

        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            target = next((m for m in (room.get("messages") or []) if int(m.get("seq") or -1) == target_seq), None)
            if not target:
                raise EngineError(f"Message seq {target_seq} not found.", 404)
            if target.get("role") != "human":
                raise EngineError("Only human messages can be edited and resent.", 400)

        with self._lock:
            is_busy = bool(self._active_turns.get(room_id))
        if is_busy:
            if not stop_running:
                raise EngineError("当前仍有成员正在发言，请先停止或传 stop_running=true。", 409)
            self.stop_turns(room_id)
            self._wait_room_turns_stopped(room_id)

        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            msgs = list(room.get("messages") or [])
            orig = next((m for m in msgs if int(m.get("seq") or -1) == target_seq), None)
            if not orig:
                raise EngineError(f"Message seq {target_seq} not found.", 404)
            if orig.get("role") != "human":
                raise EngineError("Only human messages can be edited and resent.", 400)
            new_text = str(data["text"] if "text" in data else (orig.get("text") or "")).strip()
            new_attachments = (
                self._sanitize_attachments(data.get("attachments"))
                if "attachments" in data
                else self._sanitize_attachments(orig.get("attachments"))
            )
            new_line_comments = (
                list(data["line_comments"]) if ("line_comments" in data and isinstance(data["line_comments"], list))
                else list(orig.get("line_comments") or [])
            )
            if not new_text:
                if new_attachments or new_line_comments:
                    parts = []
                    if new_attachments:
                        parts.append(f"Attached {len(new_attachments)} file(s)")
                    if new_line_comments:
                        parts.append(f"Added {len(new_line_comments)} line comment(s)")
                    new_text = " · ".join(parts)
                else:
                    raise EngineError("Message text cannot be empty.", 400)

            kept = [m for m in msgs if int(m.get("seq") or 0) < target_seq]
            kept_seqs = {int(m.get("seq") or -1) for m in kept}
            room["messages"] = kept
            if isinstance(room.get("turn_diffs"), dict):
                room["turn_diffs"] = {
                    k: v for k, v in room["turn_diffs"].items()
                    if not (str(k).isdigit() and int(k) >= target_seq)
                }

            explicit_mentions = data.get("mentions") if isinstance(data.get("mentions"), list) else None
            matched_targets, saw_m = roster.resolve_mentions(new_text, explicit_mentions, room.get("members") or [])
            resolved_mentions = (
                [m["id"] for m in matched_targets]
                if (saw_m and matched_targets)
                else (list(explicit_mentions) if explicit_mentions is not None else [])
            )

            reply_to_seq_in = data.get("reply_to_seq") if "reply_to_seq" in data else orig.get("reply_to_seq")
            reply_to_seq: int | None = None
            if reply_to_seq_in is not None and not isinstance(reply_to_seq_in, bool):
                try:
                    cand_reply = int(reply_to_seq_in)
                    if cand_reply in kept_seqs:
                        reply_to_seq = cand_reply
                except (TypeError, ValueError):
                    reply_to_seq = None

            msg_fields: dict[str, Any] = {
                "role": "human",
                "text": new_text,
                "mentions": resolved_mentions,
                "attachments": new_attachments,
                "line_comments": new_line_comments,
                "channel": str(orig.get("channel") or "group"),
                "wake_member_ids": [],
            }
            if reply_to_seq is not None:
                msg_fields["reply_to_seq"] = reply_to_seq
            new_msg = self._append_message(room, **msg_fields)
            new_seq = int(new_msg["seq"])
            for m in roster.active_members(room.get("members") or []):
                m["session_id"] = None
                m["session_cwd"] = None
                m["last_seen_seq"] = 0
                m["last_read_seq"] = max(0, new_seq - 1)
                m["last_woken_seq"] = max(0, new_seq - 1)
            room["user_last_read_seq"] = new_seq
            room["director_last_read_seq"] = max(0, new_seq - 1)
            room["status"] = "running"
            routing_mode = room.get("routing_mode") or "board"
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)

        self._get_stop_event(room_id).clear()
        with self._lock:
            self._steer_queues.pop(room_id, None)
        self._emit("room_updated", room_id, {"room": summary})
        self._emit("message_created", room_id, {"message": new_msg})
        self._spawn_room_task(room_id, self._route_after_message, room_id, new_msg, routing_mode)
        return {"ok": True, "replaced_seq": target_seq, "message": new_msg, "room": summary}

    def fork_room(self, room_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Fork a room up to an optional seq, or clone only its active roster."""
        data = payload or {}
        copy_messages = bool(data.get("copy_messages", True))
        up_to_raw = data.get("up_to_seq")
        up_to_seq: int | None = None
        if up_to_raw is not None:
            if isinstance(up_to_raw, bool):
                raise EngineError("up_to_seq must be an integer.", 400)
            try:
                up_to_seq = int(up_to_raw)
            except (TypeError, ValueError) as exc:
                raise EngineError("up_to_seq must be an integer.", 400) from exc

        with self._get_room_lock(room_id):
            src = self._ensure_mutable_v2(room_id)
            src_title = str(src.get("title") or src.get("name") or room_id)
            raw_title = str(data.get("title") or "").strip()
            default_suffix = " (分支)" if copy_messages else " (克隆)"
            new_title = (raw_title or f"{src_title}{default_suffix}")[:120]

            if copy_messages:
                src_msgs = list(src.get("messages") or [])
                if up_to_seq is not None:
                    filtered_msgs = [m for m in src_msgs if int(m.get("seq") or 0) <= up_to_seq]
                else:
                    filtered_msgs = src_msgs
                copied_msgs = []
                for m in filtered_msgs:
                    cm = copy.deepcopy(m)
                    cm["wake_member_ids"] = []
                    copied_msgs.append(cm)
                tail_seq = max((int(m.get("seq") or 0) for m in copied_msgs), default=0)
                copied_diffs = {
                    k: copy.deepcopy(v)
                    for k, v in (src.get("turn_diffs") or {}).items()
                    if str(k).isdigit() and int(k) <= tail_seq
                }
            else:
                copied_msgs = []
                tail_seq = 0
                copied_diffs = {}

            copied_members = []
            for m in src.get("members") or []:
                if not copy_messages and m.get("removed"):
                    continue
                cm = copy.deepcopy(m)
                cm.update({
                    "session_id": None,
                    "session_cwd": None,
                    "worktree_path": None,
                    "worktree_branch": None,
                    "compare_dir": None,
                    "health_state": "ok",
                    "cooldown_until": None,
                    "consecutive_failures": 0,
                    "last_error_kind": None,
                    "pending_model_switch": None,
                    "status_line": "",
                    "last_seen_seq": 0,
                    "last_read_seq": tail_seq,
                    "last_woken_seq": tail_seq,
                    "catchup_digest": "",
                    "catchup_chars": 0,
                    "catchup_delivered": True,
                    "usage": {"input_tokens": 0, "output_tokens": 0, "credits": 0.0},
                })
                copied_members.append(cm)
            roster.ensure_member_board_fields(copied_members)
            src_lead = src.get("lead_member_id")
            if src_lead and roster.find_member(copied_members, str(src_lead)):
                lead_id = str(src_lead)
            else:
                lead = roster.choose_lead(copied_members)
                lead_id = lead["id"] if lead else None
            ws_str = src.get("workspace")
            routing_mode = src.get("routing_mode") or "board"
            presence_dispatch = src.get("presence_dispatch") or "lead"
            discussion_rounds = int(src.get("discussion_rounds") or 1)
            use_worktree = bool(src.get("use_worktree", routing_mode == "compare"))
            workflow = str(src.get("workflow") or "chat")
            auto_handoff = bool(src.get("auto_handoff", False))
            plan_file = str(src.get("plan_file") or DEFAULT_PLAN_FILE)
            plan_content = str(src.get("plan_content") or "") if copy_messages else ""
            task_text = str(src.get("task") or "") if copy_messages else ""
            auto_created_ws = bool(src.get("auto_created_workspace", False))

        new_room_id = f"{_slug(new_title)}-{secrets.token_hex(3)}"
        folder = self._room_dir(new_room_id)
        folder.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(folder / "room.json", {"name": new_title, "mode": "v2", "version": "6.0.0"})
        now = time.time()
        new_room: dict[str, Any] = {
            "id": new_room_id,
            "name": new_title,
            "title": new_title,
            "task": task_text,
            "workspace": ws_str,
            "auto_created_workspace": auto_created_ws,
            "use_worktree": use_worktree,
            "routing_mode": routing_mode,
            "presence_dispatch": presence_dispatch,
            "discussion_rounds": discussion_rounds,
            "workflow": workflow,
            "phase": "chat",
            "status": "idle",
            "auto_handoff": auto_handoff,
            "lead_member_id": lead_id,
            "members": copied_members,
            "messages": copied_msgs,
            "handoffs": [],
            "plan_file": plan_file,
            "plan_content": plan_content,
            "created_in_discuss": [],
            "worktree_conflicts": [],
            "resolved_blocker_seqs": [],
            "turn_diffs": copied_diffs,
            "step_diffs": {},
            "usage_totals": {"input_tokens": 0, "output_tokens": 0, "credits": 0.0},
            "next_seq": tail_seq + 1,
            "unread_count": 0,
            "user_last_read_seq": tail_seq,
            "director_last_read_seq": tail_seq,
            "created_at": now,
            "updated_at": now,
            "pinned": False,
            "pinned_at": None,
            "baseline_git_head": None,
            "unattended": default_unattended_state(),
            "questions": [],
            "forked_from_room_id": room_id,
            "forked_from_seq": (tail_seq if copy_messages else None),
        }
        questions.ensure_questions_fields(new_room)
        if ws_str and Path(ws_str).is_dir():
            self._capture_baseline(new_room_id, new_room, Path(ws_str))
        self._save_v2(new_room_id, new_room)
        summary = self._summarize_v2(new_room)
        self._emit("room_updated", new_room_id, {"room": summary})
        return {"room": summary}

    def export_room_markdown(
        self,
        room_id: str,
        *,
        include_steps: bool = False,
        include_thinking: bool = False,
        only_highlights: bool = False,
        save_to_workspace: bool = False,
        filename: str | None = None,
    ) -> dict[str, Any]:
        """Export room transcript as clean Markdown and optionally save into <workspace>/docs/."""
        detail = self.get_room_detail(room_id)
        room_summary = detail.get("room") or {}
        title = str(room_summary.get("title") or room_id)
        ws_str = room_summary.get("workspace")
        is_legacy = bool(room_summary.get("legacy"))
        members = list(detail.get("members") or [])
        messages = list(detail.get("messages") or [])
        plan_content = str(detail.get("plan_content") or "").strip()
        usage_totals = detail.get("usage_totals") or {}

        thinking_map: dict[tuple[str, int], str] = {}
        if include_thinking and not is_legacy:
            for mem in members:
                mid = str(mem.get("id") or "")
                if not mid:
                    continue
                try:
                    logs_res = self.get_member_logs(room_id, mid, limit=200)
                except EngineError:
                    continue
                for entry in logs_res.get("logs") or []:
                    th = str(entry.get("thinking") or "").strip()
                    if th and entry.get("seq") is not None:
                        thinking_map[(mid, int(entry["seq"]))] = th

        if only_highlights:
            filtered = [
                m for m in messages
                if m.get("role") in ("human", "challenge")
                or str(m.get("signal") or "").lower() in ("milestone", "blocker", "steer")
                or str(m.get("kind") or "").lower() in ("judge", "scorecard", "health")
                or m.get("status") == "failed"
            ]
        else:
            filtered = messages

        export_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        member_labels = [
            f"{m.get('name') or m.get('id')} ({m.get('model') or m.get('driver_id') or '?'})"
            for m in members if not m.get("removed")
        ]
        lines = [
            f"# {title}",
            "",
            "| 字段 | 内容 |",
            "| --- | --- |",
            f"| 房间 ID | `{room_id}` |",
            f"| 协作模式 | `{room_summary.get('routing_mode') or 'board'}` |",
            f"| 工作区 | `{ws_str or '无'}` |",
            f"| 导出时间 | {export_ts} |",
            f"| 成员 | {', '.join(member_labels) if member_labels else '无'} |",
            "",
        ]
        if plan_content:
            lines += ["## 方案摘要", "", plan_content, ""]

        lines += ["## 讨论记录", ""]
        for m in filtered:
            mseq = int(m.get("seq") or 0)
            role = str(m.get("role") or "")
            ts_val = m.get("at") or m.get("ts") or 0
            try:
                ts_str = datetime.fromtimestamp(float(ts_val)).strftime("%Y-%m-%d %H:%M:%S") if ts_val else ""
            except (OSError, ValueError, TypeError):
                ts_str = ""
            badges: list[str] = []
            if m.get("signal"):
                badges.append(f"`{m['signal']}`")
            if m.get("kind"):
                badges.append(f"`{m['kind']}`")
            if m.get("status") == "failed":
                badges.append("`failed`")
            badge_str = (" " + " ".join(badges)) if badges else ""
            if role == "human":
                author = "用户"
            elif role == "assistant":
                model_tag = m.get("model") or m.get("driver_id") or ""
                author = f"{m.get('member_name') or 'Assistant'}" + (f" ({model_tag})" if model_tag else "")
            elif role == "challenge":
                author = f"盲审挑战 ({m.get('reviewer_model') or m.get('reviewer_driver_id') or '?'})"
            else:
                author = "系统"
            header = f"### #{mseq} · {author}" + (f" · {ts_str}" if ts_str else "") + badge_str
            lines += [header, ""]
            body_text = str(m.get("text") or "").strip()
            if not body_text and m.get("error"):
                body_text = f"> 错误：{m['error']}"
            lines += [body_text or "_（无内容）_", ""]

            if include_thinking and role == "assistant":
                th = thinking_map.get((str(m.get("member_id") or ""), mseq))
                if th:
                    lines += ["<details><summary>思考过程</summary>", "", th, "", "</details>", ""]
            if include_steps and m.get("steps"):
                lines += ["<details><summary>工具步骤</summary>", ""]
                for st in m["steps"]:
                    if isinstance(st, dict):
                        lines.append(f"- `{st.get('tool') or st.get('kind') or 'tool'}`: {st.get('text') or ''} ({st.get('state') or ''})")
                lines += ["", "</details>", ""]

        in_tok = int(usage_totals.get("input_tokens") or 0)
        out_tok = int(usage_totals.get("output_tokens") or 0)
        credits = float(usage_totals.get("credits") or 0.0)
        lines += [
            "## 统计汇总",
            "",
            f"- 消息数：{len(filtered)}（总计 {len(messages)}）",
            f"- 输入 Tokens：{in_tok}",
            f"- 输出 Tokens：{out_tok}",
            f"- Credits：{credits:.4f}",
            "",
        ]
        md_text = "\n".join(lines)

        date_tag = datetime.now().strftime("%Y%m%d")
        if filename and str(filename).strip():
            raw_fn = str(filename).strip().replace("\\", "/")
            raw_fn = Path(raw_fn).name
            if raw_fn.lower().endswith(".md"):
                raw_fn = raw_fn[:-3]
            stem = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff._-]+", "-", raw_fn).strip(" .-_")[:64]
            if not stem:
                stem = f"{_slug(title or room_id)}-{date_tag}"
            safe_filename = f"{stem}.md"
        else:
            safe_filename = f"{_slug(title or room_id)}-{date_tag}.md"

        saved_path: str | None = None
        if save_to_workspace and ws_str and Path(ws_str).is_dir():
            ws = Path(ws_str)
            try:
                with worktree_dag.workspace_lock(ws, room_id=room_id, timeout=15.0):
                    _rel, dest = _confine_workspace_path(ws, f"docs/{safe_filename}")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(md_text, encoding="utf-8")
                    saved_path = str(dest)
            except worktree_dag.WorktreeError as exc:
                raise EngineError(str(exc), 409) from exc

        return {
            "ok": True,
            "filename": safe_filename,
            "markdown": md_text,
            "saved_path": saved_path,
        }

    def judge_room(self, room_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch a read-only cold AI judge turn synthesizing consensus, disagreements, and next steps."""
        data = payload or {}
        prompt_seq_raw = data.get("prompt_seq")
        prompt_seq: int | None = None
        if prompt_seq_raw is not None:
            if isinstance(prompt_seq_raw, bool):
                raise EngineError("prompt_seq must be an integer.", 400)
            try:
                prompt_seq = int(prompt_seq_raw)
            except (TypeError, ValueError) as exc:
                raise EngineError("prompt_seq must be an integer.", 400) from exc
        include_diffs = bool(data.get("include_diffs", True))
        save_to_memory = bool(data.get("save_to_memory", False))
        focus = str(data.get("focus") or "").strip()[:1000]
        req_judge_id = str(data.get("judge_member_id") or "").strip()

        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            members = list(room.get("members") or [])
            if req_judge_id:
                judge = roster.find_member(members, req_judge_id)
                if not judge or judge.get("removed"):
                    raise EngineError(f"Judge member '{req_judge_id}' not found.", 404)
            else:
                judge = roster.choose_lead(members, room.get("lead_member_id"))
                if not judge:
                    raise EngineError("No active member available to act as judge.", 400)
            all_msgs = list(room.get("messages") or [])
            if prompt_seq is not None:
                start_idx = next(
                    (i for i, m in enumerate(all_msgs) if int(m.get("seq") or -1) == prompt_seq),
                    None,
                )
                if start_idx is None:
                    raise EngineError(f"Message seq {prompt_seq} not found.", 404)
                ch = str(all_msgs[start_idx].get("channel") or "group")
                round_msgs: list[dict[str, Any]] = [all_msgs[start_idx]]
                for m in all_msgs[start_idx + 1:]:
                    if str(m.get("channel") or "group") != ch:
                        continue
                    if m.get("role") == "human":
                        break
                    round_msgs.append(m)
            else:
                group_msgs = [m for m in all_msgs if str(m.get("channel") or "group").startswith("group")]
                last_human_idx = None
                for i in range(len(group_msgs) - 1, -1, -1):
                    if group_msgs[i].get("role") == "human":
                        last_human_idx = i
                        break
                if last_human_idx is not None:
                    round_msgs = group_msgs[last_human_idx:]
                    prompt_seq = int(group_msgs[last_human_idx].get("seq") or 0) or None
                else:
                    round_msgs = group_msgs[-20:]
            ws_str = room.get("workspace")
            room_title = str(room.get("title") or room_id)
            judge_snap = dict(judge)
            members_snap = [dict(m) for m in members]

        diff_sections: list[str] = []
        if include_diffs and ws_str and Path(ws_str).is_dir():
            used_chars = 0
            for mem in members_snap:
                if mem.get("removed") or not (mem.get("worktree_branch") or mem.get("compare_dir")):
                    continue
                try:
                    ddata = self.get_diff(room_id, f"member:{mem['id']}")
                except Exception:
                    continue
                if not ddata.get("files"):
                    continue
                remaining = MAX_JUDGE_DIFF_CHARS - used_chars
                if remaining <= 200:
                    break
                formatted = _format_diff_for_prompt(ddata, max_chars=remaining)
                block = f"### 成员 @{mem.get('name') or mem['id']} 的改动\n```diff\n{formatted}\n```"
                diff_sections.append(block)
                used_chars += len(block)

        transcript_lines: list[str] = []
        for m in round_msgs:
            if m.get("role") == "system":
                continue
            who = "用户" if m.get("role") == "human" else f"{m.get('member_name') or 'Assistant'} ({m.get('model') or m.get('driver_id') or '?'})"
            transcript_lines.append(f"**[#{m.get('seq')}] {who}**:\n{str(m.get('text') or '').strip()}\n")

        prompt_parts = [
            f"请作为独立评审裁判，对讨论房间「{room_title}」中本轮多方观点与改动进行客观综合裁决。",
            "请严格使用以下中文 Markdown 结构输出：",
            "## 一、核心共识\n## 二、关键分歧\n## 三、各方案点评与推荐\n## 四、下一步行动建议",
        ]
        if focus:
            prompt_parts.append(f"## 评审重点\n{focus}")
        prompt_parts.append("## 本轮讨论记录\n" + ("\n".join(transcript_lines) if transcript_lines else "（暂无消息）"))
        if diff_sections:
            prompt_parts.append("## 代码改动对比\n" + "\n\n".join(diff_sections))
        judge_prompt = "\n\n".join(prompt_parts)

        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            room["status"] = "running"
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)
        self._emit("room_updated", room_id, {"room": summary})

        def _run_judge_task() -> None:
            try:
                res = self._execute_member_turn(
                    room_id,
                    judge_snap,
                    channel="group",
                    read_only_override=True,
                    force_cold=True,
                    prompt_mode="judge",
                    prompt_override=judge_prompt,
                    reply_to_seq_override=prompt_seq,
                    strip_controls=True,
                    no_wake=True,
                    wake_reason="judge",
                    extra_msg_fields={
                        "kind": "judge",
                        "judge_meta": {
                            "prompt_seq": prompt_seq,
                            "save_to_memory": save_to_memory,
                        },
                    },
                )
                if save_to_memory and res and res.get("ok") and not res.get("cancelled") and ws_str and Path(ws_str).is_dir():
                    judge_text = str(res.get("text") or "").strip()
                    if judge_text:
                        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
                        try:
                            with worktree_dag.workspace_lock(Path(ws_str), room_id=room_id, timeout=10.0):
                                _, mem_path = _confine_workspace_path(Path(ws_str), ".council/memory.md")
                                mem_path.parent.mkdir(parents=True, exist_ok=True)
                                existing = mem_path.read_text(encoding="utf-8", errors="replace") if mem_path.is_file() else "# Project Memory\n"
                                sep = "\n\n" if existing.strip() else ""
                                mem_path.write_text(
                                    f"{existing.rstrip()}{sep}## Judge Consensus ({stamp})\n{judge_text}\n",
                                    encoding="utf-8",
                                )
                        except (worktree_dag.WorktreeError, EngineError, OSError):
                            pass
            finally:
                upd_summary: dict[str, Any] | None = None
                with self._get_room_lock(room_id):
                    try:
                        r = self._load_v2(room_id)
                        with self._lock:
                            still_working = bool(self._active_turns.get(room_id))
                        if not still_working and r.get("status") == "running" and r.get("phase") not in ("awaiting_approval", "conflict"):
                            r["status"] = "idle"
                            self._save_v2(room_id, r)
                        upd_summary = self._summarize_v2(r)
                    except EngineError:
                        upd_summary = None
                if upd_summary is not None:
                    self._emit("room_updated", room_id, {"room": upd_summary})

        self._spawn_room_task(room_id, _run_judge_task)
        return {
            "ok": True,
            "judge_member_id": judge_snap["id"],
            "prompt_seq": prompt_seq,
            "status": "running",
        }

    def post_message(self, room_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        text = str(payload.get("text") or "").strip()
        mentions = payload.get("mentions") if isinstance(payload.get("mentions"), list) else []
        attachments = self._sanitize_attachments(payload.get("attachments"))
        line_comments = payload.get("line_comments") if isinstance(payload.get("line_comments"), list) else []
        if not text:
            if attachments or line_comments:
                parts = []
                if attachments:
                    parts.append(f"Attached {len(attachments)} file(s)")
                if line_comments:
                    parts.append(f"Added {len(line_comments)} line comment(s)")
                text = " · ".join(parts)
            else:
                raise EngineError("Message text cannot be empty.", 400)
        channel = str(payload.get("channel") or "").strip() or None
        trigger = payload.get("trigger", True)
        reply_to_seq_raw = payload.get("reply_to_seq")
        reply_to_seq: int | None = None
        if reply_to_seq_raw is not None:
            if isinstance(reply_to_seq_raw, bool):
                raise EngineError("reply_to_seq must be an integer.", 400)
            try:
                reply_to_seq = int(reply_to_seq_raw)
            except (TypeError, ValueError) as exc:
                raise EngineError("reply_to_seq must be an integer.", 400) from exc

        room_summary: dict[str, Any] | None = None
        use_coordinator = False
        queued = False
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            if reply_to_seq is not None:
                if not any(int(m.get("seq") or -1) == reply_to_seq for m in (room.get("messages") or [])):
                    raise EngineError(f"Message seq {reply_to_seq} not found.", 404)
            if not channel:
                if room.get("workflow") == "staged":
                    channel = "group:review" if room.get("phase") == "review" else "group:discuss"
                else:
                    channel = "group"

            routing_mode = room.get("routing_mode") or "board"
            workflow = room.get("workflow") or "chat"
            phase = room.get("phase") or "chat"
            presence_dispatch = room.get("presence_dispatch") or "lead"
            staged_locked = (
                workflow == "staged"
                and phase in ("handoff", "review", "awaiting_approval", "conflict")
            )
            is_staged_discuss = (workflow == "staged" and phase == "discuss")
            is_running = bool(self._active_turns.get(room_id)) or room.get("status") == "running"

            wake_ids: list[str] = []
            should_trigger = False
            if staged_locked or not trigger:
                wake_ids = []
            elif routing_mode == "board" and not is_staged_discuss:
                members = list(room.get("members") or [])
                routable = roster.routable_members(members)
                msg_targets, saw_mention = roster.resolve_mentions(text, mentions, members)
                is_subset_mention = saw_mention and 0 < len(msg_targets) < len(routable)
                if presence_dispatch == "roundtable" and not is_subset_mention:
                    wake_ids = []
                    if is_running:
                        self._steer_queues.setdefault(room_id, []).append(text)
                        queued = True
                    else:
                        room["status"] = "running"
                        should_trigger = True
                else:
                    if saw_mention and msg_targets:
                        wake_ids = [m["id"] for m in msg_targets]
                    else:
                        lead = roster.choose_lead(members, room.get("lead_member_id"))
                        wake_ids = [lead["id"]] if lead else [m["id"] for m in routable]
                    if wake_ids:
                        use_coordinator = True
                        should_trigger = True
                        queued = bool(is_running)
                        if room.get("status") != "running":
                            room["status"] = "running"
            else:
                if is_running:
                    self._steer_queues.setdefault(room_id, []).append(text)
                    queued = True
                else:
                    room["status"] = "running"
                    should_trigger = True

            msg_fields: dict[str, Any] = {
                "role": "human",
                "text": text,
                "mentions": mentions,
                "attachments": attachments,
                "line_comments": line_comments,
                "channel": channel,
                "wake_member_ids": wake_ids,
            }
            if reply_to_seq is not None:
                msg_fields["reply_to_seq"] = reply_to_seq
            msg = self._append_message(room, **msg_fields)
            room["user_last_read_seq"] = max(int(room.get("user_last_read_seq") or 0), int(msg["seq"]))
            self._save_v2(room_id, room)
            if use_coordinator:
                room_summary = self._summarize_v2(room)

        self._emit("message_created", room_id, {"message": msg})
        if room_summary is not None:
            self._emit("room_updated", room_id, {"room": room_summary})
        if not should_trigger:
            return {"message": msg, "triggered": False, "queued": queued}

        self._get_stop_event(room_id).clear()
        if use_coordinator:
            self.coordinator.reset_presence_hops(room_id)
            self.coordinator.notify(room_id)
            return {"message": msg, "triggered": True, "queued": queued}

        self._spawn_room_task(room_id, self._route_after_message, room_id, msg, routing_mode)
        return {"message": msg, "triggered": True}

    def _spawn_room_task(self, room_id: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> threading.Thread:
        t = threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True)
        with self._lock:
            self._room_threads.setdefault(room_id, []).append(t)
        t.start()
        return t

    def _execute_board_member_turn(
        self,
        room_id: str,
        member_id: str,
        *,
        pending_mentions: list[dict[str, Any]] | None = None,
        extra_context: str = "",
        wake_reason: str = "",
    ) -> dict[str, Any]:
        try:
            with self._get_room_lock(room_id):
                room = self._load_v2(room_id)
                member = roster.find_member(room.get("members") or [], member_id)
                if not member or member.get("removed"):
                    return {"ok": False, "cancelled": True, "error": "Member removed."}
                member_snap = dict(member)
            pm = list(pending_mentions or [])
            if wake_reason:
                eff_reason = wake_reason
            elif any(p.get("role") == "human" for p in pm):
                eff_reason = "human_post"
            elif pm:
                eff_reason = "peer_mention"
            else:
                eff_reason = "board_wake"
            return self._execute_member_turn(
                room_id,
                member_snap,
                channel="group",
                prompt_mode="board",
                strip_controls=True,
                extra_context=extra_context,
                pending_mentions=pm,
                wake_reason=eff_reason,
            )
        finally:
            self.coordinator.notify(room_id)

    def _route_after_message(
        self,
        room_id: str,
        human_msg: dict[str, Any],
        routing_mode: str,
        max_rounds: int | None = None,
        is_continue: bool = False,
    ) -> None:
        try:
            norm_mode, inferred_pd = normalize_routing_mode(routing_mode)
            with self._get_room_lock(room_id):
                room = self._load_v2(room_id)
                workflow = room.get("workflow") or "chat"
                phase = room.get("phase") or "chat"
                presence_dispatch = room.get("presence_dispatch") or inferred_pd or "lead"
                use_worktree = bool(room.get("use_worktree", True))
                members = list(room.get("members") or [])
                if not is_continue and workflow == "staged" and phase in ("handoff", "review", "awaiting_approval", "conflict"):
                    return
                room["status"] = "running"
                self._save_v2(room_id, room)
                summary = self._summarize_v2(room)
            self._emit("room_updated", room_id, {"room": summary})

            if is_continue:
                self._run_group_discussion(room_id, human_msg, max_rounds=max_rounds, is_continue=True)
            elif norm_mode == "compare":
                channel = human_msg.get("channel") or "group"
                targets = roster.routable_members(members)
                if targets:
                    h_seq = int(human_msg["seq"]) if human_msg.get("seq") is not None else None
                    self._run_members_concurrently(
                        room_id,
                        targets,
                        channel=channel,
                        read_only_override=(True if not use_worktree else None),
                        prompt_mode="parallel_roundtable",
                        strip_controls=True,
                        reply_to_seq_override=h_seq,
                    )
            else:
                if workflow == "staged" and phase == "discuss":
                    self._run_staged_discuss(room_id, human_msg)
                    return
                msg_text = human_msg.get("text") or ""
                msg_mentions = human_msg.get("mentions") or []
                is_all_mention = bool(
                    re.search(r"@(?:all|所有人)(?=$|[\s,;，；。！？!?()\[\]{}:：])", msg_text, re.IGNORECASE)
                    or any(str(m).strip().lstrip("@").lower() in roster.ALL_MENTION_TOKENS for m in msg_mentions)
                )
                targets, saw_mention = roster.resolve_mentions(msg_text, msg_mentions, members)
                if saw_mention and targets and not (presence_dispatch == "lead" and is_all_mention):
                    if presence_dispatch == "roundtable":
                        self._run_group_discussion(room_id, human_msg, max_rounds=max_rounds, is_continue=is_continue)
                    else:
                        self._run_mention_or_lead(room_id, human_msg)
                elif presence_dispatch == "roundtable":
                    self._run_group_discussion(room_id, human_msg, max_rounds=max_rounds, is_continue=is_continue)
                else:
                    self._run_mention_or_lead(room_id, human_msg)
        except Exception as exc:
            with self._get_room_lock(room_id):
                try:
                    room = self._load_v2(room_id)
                    if room.get("phase") not in ("awaiting_approval", "conflict"):
                        room["status"] = "idle"
                    self._append_message(room, role="system", kind="error", text=f"Routing error: {exc}", wake_member_ids=[])
                    self._save_v2(room_id, room)
                except EngineError:
                    pass
        finally:
            with self._get_room_lock(room_id):
                try:
                    room = self._load_v2(room_id)
                    with self._lock:
                        still_working = bool(self._active_turns.get(room_id))
                    if not still_working and room.get("status") == "running" and room.get("phase") not in ("awaiting_approval", "conflict"):
                        room["status"] = "idle"
                        self._save_v2(room_id, room)
                    summary = self._summarize_v2(room)
                except EngineError:
                    summary = None
            if summary:
                self._emit("room_updated", room_id, {"room": summary})

    def _run_group_discussion(
        self,
        room_id: str,
        trigger_msg: dict[str, Any] | None,
        *,
        max_rounds: int | None = None,
        is_continue: bool = False,
    ) -> None:
        """Sequential turn-by-turn WeChat-style multi-agent peer discussion with convergence."""
        stop_ev = self._get_stop_event(room_id)
        channel = (trigger_msg or {}).get("channel") or "group"
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            eligible = roster.routable_members(room.get("members") or [])
            rounds = _clamp_int(
                max_rounds if max_rounds is not None else room.get("discussion_rounds"),
                1,
                5,
                2,
            )
        if not eligible:
            return

        # Explicit subset @mention (not @all/@所有人) runs mentioned members sequentially with follow-up.
        if trigger_msg and not is_continue:
            targets, saw_mention = roster.resolve_mentions(
                trigger_msg.get("text") or "",
                trigger_msg.get("mentions") or [],
                eligible,
            )
            is_subset = saw_mention and 0 < len(targets) < len(eligible)
            if is_subset:
                queue: list[str] = [m["id"] for m in targets]
                max_turns = max(len(targets), rounds * max(1, len(targets)))
                last_id: str | None = None
                done_ids: set[str] = set()
                step_no = 0
                while queue and step_no < max_turns and not self._shutting_down and not stop_ev.is_set():
                    next_id = queue.pop(0)
                    with self._get_room_lock(room_id):
                        r = self._load_v2(room_id)
                        live_eligible = roster.routable_members(r.get("members") or [])
                    speaker = next((m for m in live_eligible if m["id"] == next_id), None)
                    if not speaker:
                        continue
                    step_no += 1
                    res = self._execute_member_turn(
                        room_id,
                        speaker,
                        channel=channel,
                        prompt_mode="group_discussion",
                        strip_controls=True,
                        turn_info={"turn": step_no, "round": 1, "max_rounds": rounds},
                    )
                    if stop_ev.is_set() or self._shutting_down:
                        break
                    if res and res.get("cancelled"):
                        continue
                    last_id = speaker["id"]
                    if not res or not res.get("ok"):
                        continue
                    if res.get("status_tag") == "DONE":
                        done_ids.add(speaker["id"])
                    else:
                        done_ids.clear()
                    # Follow up on peer @mentions / NEXT: within subset budget.
                    follow_ids = [mid for mid in (res.get("next_member_ids") or []) if mid != last_id]
                    if not follow_ids:
                        ment, saw = roster.resolve_mentions(res.get("text") or "", None, live_eligible)
                        if saw:
                            follow_ids = [m["id"] for m in ment if m["id"] != last_id]
                    for fid in follow_ids:
                        if fid not in queue and fid != last_id:
                            queue.append(fid)
                    if follow_ids and len(done_ids) >= len(live_eligible):
                        break
                return

        # Full sequential multi-round group discussion across all active non-muted members.
        spoke_counts: dict[str, int] = {}
        done_streak: set[str] = set()
        preferred_next: list[str] = []
        last_speaker_id: str | None = None
        step_no = 0

        while not self._shutting_down and not stop_ev.is_set():
            with self._get_room_lock(room_id):
                r = self._load_v2(room_id)
                eligible = roster.routable_members(r.get("members") or [])
            if not eligible:
                break
            # Solo agent cannot debate peers — avoid talking to itself across extra rounds.
            effective_rounds = 1 if len(eligible) == 1 else rounds
            max_turns = effective_rounds * len(eligible)
            if step_no >= max_turns:
                break
            # Check if a user steer arrived mid-discussion; reset convergence if so.
            with self._lock:
                has_steer = bool(self._steer_queues.get(room_id))
            if has_steer:
                done_streak.clear()

            # Round 1 guarantees every active member speaks once; Round 2+ prioritizes NEXT/@mentions with anti-starvation.
            unspoken = [m for m in eligible if spoke_counts.get(m["id"], 0) == 0]
            speaker: dict[str, Any] | None = None
            if unspoken:
                for pid in preferred_next:
                    match = next((m for m in unspoken if m["id"] == pid), None)
                    if match:
                        speaker = match
                        break
                if not speaker:
                    speaker = unspoken[0]
            else:
                for pid in preferred_next:
                    if len(eligible) > 1 and pid == last_speaker_id:
                        continue
                    match = next((m for m in eligible if m["id"] == pid), None)
                    if match:
                        speaker = match
                        break
                if not speaker:
                    candidates = [m for m in eligible if len(eligible) == 1 or m["id"] != last_speaker_id]
                    # Order starting right after last speaker so round-robin rotates naturally.
                    if last_speaker_id and any(m["id"] == last_speaker_id for m in eligible):
                        pos = next(i for i, m in enumerate(eligible) if m["id"] == last_speaker_id)
                        rotated = eligible[pos + 1 :] + eligible[: pos + 1]
                        candidates = [m for m in rotated if m in candidates]
                    speaker = min(candidates, key=lambda m: spoke_counts.get(m["id"], 0))

            step_no += 1
            cur_round = ((step_no - 1) // len(eligible)) + 1
            res = self._execute_member_turn(
                room_id,
                speaker,
                channel=channel,
                prompt_mode="group_discussion",
                strip_controls=True,
                turn_info={"turn": step_no, "round": cur_round, "max_rounds": rounds},
            )
            if stop_ev.is_set() or self._shutting_down:
                break
            spoke_counts[speaker["id"]] = spoke_counts.get(speaker["id"], 0) + 1
            last_speaker_id = speaker["id"]
            if not res or res.get("cancelled") or not res.get("ok"):
                preferred_next = [pid for pid in preferred_next if pid != speaker["id"]]
                continue

            if res.get("status_tag") == "DONE":
                done_streak.add(speaker["id"])
            else:
                done_streak.clear()

            # Compute next peer preference from NEXT: control line or @mentions in cleaned reply.
            with self._get_room_lock(room_id):
                r2 = self._load_v2(room_id)
                latest_eligible = roster.routable_members(r2.get("members") or [])
            next_ids = [mid for mid in (res.get("next_member_ids") or []) if mid != speaker["id"]]
            if not next_ids:
                mentioned, saw = roster.resolve_mentions(res.get("text") or "", None, latest_eligible)
                if saw:
                    next_ids = [m["id"] for m in mentioned if m["id"] != speaker["id"]]
            preferred_next = next_ids

            # Early convergence: stop once every active non-muted member replied STATUS: DONE consecutively.
            eligible_ids = {m["id"] for m in latest_eligible}
            if eligible_ids and eligible_ids.issubset(done_streak):
                break

    def _run_mention_or_lead(self, room_id: str, human_msg: dict[str, Any]) -> None:
        stop_ev = self._get_stop_event(room_id)
        channel = human_msg.get("channel") or "group"
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            members = list(room.get("members") or [])
            lead_id = room.get("lead_member_id")
        targets, saw_mention = roster.resolve_mentions(
            human_msg.get("text") or "",
            human_msg.get("mentions") or [],
            members,
        )
        if saw_mention and targets:
            self._run_members_concurrently(
                room_id, targets, channel=channel, prompt_mode="mention_or_lead", strip_controls=True
            )
            return
        lead = roster.choose_lead(members, lead_id)
        if not lead:
            return
        lead_res = self._execute_member_turn(
            room_id, lead, channel=channel, prompt_mode="mention_or_lead_lead", strip_controls=True
        )
        if not lead_res or not lead_res.get("ok") or stop_ev.is_set():
            return
        # Multi-hop back-and-forth (prevents immediate self-reply, allows Lead -> Peer -> Lead!).
        last_speaker_id: str | None = lead["id"]
        frontier_text = lead_res.get("text") or ""
        frontier_next_ids: list[str] = list(lead_res.get("next_member_ids") or [])
        for _hop in range(MAX_DELEGATION_HOPS):
            if self._shutting_down or stop_ev.is_set():
                break
            with self._get_room_lock(room_id):
                room = self._load_v2(room_id)
                members = roster.routable_members(room.get("members") or [])
            if frontier_next_ids:
                delegates = [m for m in members if m["id"] in frontier_next_ids and m["id"] != last_speaker_id]
            else:
                found, saw = roster.resolve_mentions(frontier_text, None, members)
                delegates = [m for m in found if m["id"] != last_speaker_id] if saw else []
            if not delegates:
                break
            results = self._run_members_concurrently(
                room_id, delegates, channel=channel, prompt_mode="mention_or_lead", strip_controls=True
            )
            ok_results = [r for r in results if r and r.get("ok")]
            if not ok_results:
                break
            if len(delegates) == 1:
                last_speaker_id = delegates[0]["id"]
            else:
                last_speaker_id = None
            frontier_text = "\n".join(r.get("text") or "" for r in ok_results)
            frontier_next_ids = [
                mid for r in ok_results for mid in (r.get("next_member_ids") or []) if mid != last_speaker_id
            ]

    def _run_parallel_roundtable(self, room_id: str, human_msg: dict[str, Any]) -> None:
        stop_ev = self._get_stop_event(room_id)
        channel = human_msg.get("channel") or "group"
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            targets = roster.routable_members(room.get("members") or [])
            rounds = _clamp_int(room.get("discussion_rounds"), 1, 5, 1)
        if not targets:
            return
        # Wave 1 stays strictly concurrent.
        wave1_results = self._run_members_concurrently(
            room_id, targets, channel=channel, prompt_mode="parallel_roundtable", strip_controls=True
        )
        ok_w1 = [r for r in wave1_results if r and r.get("ok")]
        all_done = bool(ok_w1) and all(r.get("status_tag") == "DONE" for r in ok_w1)
        if len(targets) < 2 or rounds < 2 or len(ok_w1) < 2 or all_done or stop_ev.is_set() or self._shutting_down:
            return
        # Wave 2 sequential cross-talk / synthesis where members read each other's Wave 1 replies.
        for idx, member in enumerate(targets, 1):
            if stop_ev.is_set() or self._shutting_down:
                break
            with self._get_room_lock(room_id):
                r = self._load_v2(room_id)
                live = next((m for m in roster.routable_members(r.get("members") or []) if m["id"] == member["id"]), None)
            if not live:
                continue
            self._execute_member_turn(
                room_id,
                live,
                channel=channel,
                prompt_mode="parallel_wave2",
                strip_controls=True,
                turn_info={"turn": idx, "round": 2, "max_rounds": rounds},
            )

    def _run_members_concurrently(
        self,
        room_id: str,
        targets: list[dict[str, Any]],
        *,
        channel: str = "group",
        read_only_override: bool | None = None,
        extra_context: str = "",
        force_cold: bool = False,
        prompt_mode: str = "",
        strip_controls: bool = False,
        reply_to_seq_override: int | None = None,
    ) -> list[dict[str, Any]]:
        if not targets:
            return []
        if len(targets) == 1:
            return [self._execute_member_turn(
                room_id, targets[0], channel=channel,
                read_only_override=read_only_override, extra_context=extra_context,
                force_cold=force_cold, prompt_mode=prompt_mode, strip_controls=strip_controls,
                reply_to_seq_override=reply_to_seq_override,
            )]
        results: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            futs = [
                pool.submit(
                    self._execute_member_turn,
                    room_id, m,
                    channel=channel,
                    read_only_override=read_only_override,
                    extra_context=extra_context,
                    force_cold=force_cold,
                    prompt_mode=prompt_mode,
                    strip_controls=strip_controls,
                    reply_to_seq_override=reply_to_seq_override,
                )
                for m in targets
            ]
            for fut in as_completed(futs):
                results.append(fut.result())
        return results

    def _format_roster_section(self, room: dict[str, Any], current_member: dict[str, Any]) -> str:
        eligible = roster.routable_members(room.get("members") or [])
        if not eligible:
            return ""
        lines = ["## 群聊成员"]
        for m in eligible:
            tags: list[str] = []
            if m["id"] == current_member["id"]:
                tags.append("你")
            if m.get("is_lead") or m["id"] == room.get("lead_member_id"):
                tags.append("群主")
            tag_str = f"（{' / '.join(tags)}）" if tags else ""
            model_label = m.get("model") or m.get("driver_id") or ""
            role_desc = (m.get("role_prompt") or "").strip().splitlines()[0][:80] if (m.get("role_prompt") or "").strip() else "参与讨论"
            lines.append(f"- @{m['name']} [{model_label}]{tag_str} — {role_desc}")
        return "\n".join(lines)

    def _room_chat_cwd(self, room_id: str) -> Path:
        """Persistent empty per-room directory so CLI --resume works in no-workspace rooms."""
        chat_cwd = (self._room_dir(room_id) / "chat_cwd").resolve()
        chat_cwd.mkdir(parents=True, exist_ok=True)
        return chat_cwd

    def _build_turn_prompt(
        self,
        room: dict[str, Any],
        member: dict[str, Any],
        *,
        channel: str,
        extra_context: str = "",
        force_cold: bool = False,
        force_full_transcript: bool = False,
        prompt_mode: str = "",
        prompt_override: str | None = None,
        turn_info: dict[str, Any] | None = None,
        wake_reason: str = "",
        pending_mentions: list[dict[str, Any]] | None = None,
        active_member_ids: list[str] | None = None,
        compare_dir: str | None = None,
        read_only: bool = False,
        workspace_scope: str = "",
        dangerous_command_guard: bool = False,
    ) -> tuple[str, str]:
        system_parts = [
            f"You are {member['name']} participating in a multi-agent Council room ('{room.get('title') or room['id']}').",
        ]
        if member.get("role_prompt"):
            system_parts.append(member["role_prompt"])
        if room.get("workspace"):
            system_parts.append(f"Workspace path: {room['workspace']}")
        if room.get("routing_mode") == "compare" and compare_dir:
            system_parts.append(
                f"You are working inside your own isolated copy directory ({compare_dir}). "
                "File edits stay isolated from other participants and the original workspace folder."
            )
        if read_only:
            system_parts.append(
                "Permission boundary: READ-ONLY mode. Do not modify files or execute destructive commands."
            )
        elif workspace_scope:
            system_parts.append(
                f"Permission boundary: Writable ONLY inside {workspace_scope}. Do not modify files outside this directory."
            )
        elif room.get("workspace"):
            system_parts.append(
                f"Permission boundary: Writable ONLY inside {room['workspace']}. Do not modify files outside this workspace."
            )
        if dangerous_command_guard:
            system_parts.append(
                "Safety guardrail: Never run destructive commands such as rm -rf, git reset --hard, "
                "git push --force, or Remove-Item -Recurse -Force."
            )
        system_prompt = "\n\n".join(system_parts)

        if prompt_override is not None:
            return system_prompt, prompt_override

        memory_text = ""
        ws_str = room.get("workspace")
        if ws_str:
            mem_path = Path(ws_str) / ".council" / "memory.md"
            if mem_path.is_file():
                try:
                    raw_mem = mem_path.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    raw_mem = ""
                if raw_mem and raw_mem != "# Project Memory":
                    memory_text = raw_mem[:3000]

        with self._lock:
            steers = self._steer_queues.pop(room["id"], [])

        if prompt_mode == "board" and not force_cold:
            full_extra = extra_context
            if steers:
                note_block = "## Live User Notes\n" + "\n".join(f"- {s}" for s in steers)
                full_extra = f"{full_extra}\n\n{note_block}".strip() if full_extra else note_block
            prompt_body = board_protocol.build_board_context(
                room,
                member,
                wake_reason=wake_reason,
                pending_mentions=pending_mentions,
                active_member_ids=set(active_member_ids or ()),
                extra_context=full_extra,
                memory_text=memory_text,
                force_full=bool(force_full_transcript or not member.get("session_id")),
                channel=channel,
            )
            return system_prompt, prompt_body or "Respond concisely to the user."

        sections: list[str] = []
        if not force_cold:
            roster_sec = self._format_roster_section(room, member)
            if roster_sec:
                sections.append(roster_sec)
        if room.get("task"):
            sections.append(f"## Room Task\n{room['task']}")
        if memory_text:
            sections.append(f"## Project Memory\n{memory_text}")
        if not force_cold and member.get("catchup_digest") and not member.get("catchup_delivered"):
            sections.append(f"## Catch-up Summary (messages before you joined)\n{member['catchup_digest']}")
        # Stateless API / fresh CLI / invalidated session passes full bounded transcript instead of delta.
        since_seq = 0 if (force_cold or force_full_transcript or not member.get("session_id")) else int(member.get("last_seen_seq") or 0)
        digest = roster.compute_catchup(
            room.get("messages") or [],
            room.get("members") or [],
            since_seq=since_seq,
            budget_chars=int(member.get("catchup_budget_chars") or roster.DEFAULT_CATCHUP_BUDGET),
            channel=channel if (channel.startswith("dm:") or force_cold) else None,
        )
        if not digest and not force_cold:
            digest = roster.compute_catchup(
                room.get("messages") or [],
                room.get("members") or [],
                since_seq=0,
                budget_chars=min(4000, int(member.get("catchup_budget_chars") or roster.DEFAULT_CATCHUP_BUDGET)),
                channel=channel if channel.startswith("dm:") else None,
            )
        if digest:
            sections.append(f"## Conversation Transcript\n{digest}")

        if not force_cold and prompt_mode == "group_discussion":
            round_label = ""
            if turn_info:
                round_label = f"（当前第 {turn_info.get('round', 1)}/{turn_info.get('max_rounds', 2)} 轮，第 {turn_info.get('turn', 1)} 次发言）"
            sections.append(
                f"## 群聊讨论规则{round_label}\n"
                "你正在一个多智能体微信式群聊中。先认真阅读前面其他成员刚发的消息，**不要重复别人已经说过的观点**；"
                "直接点名回应（用 `@完整名字`），可以赞同补充、提出反驳、追问细节或汇总共识，"
                "语言简洁自然像真实群聊（不要动辄长篇大论各自为战）。"
                "如果是简单打招呼或大家已达成共识无新补充，在最后单独一行写 `STATUS: DONE`；"
                "如果希望继续讨论或追问某位成员，可写 `NEXT: @完整名字` 并在最后单独一行写 `STATUS: CONTINUE`。"
            )
        elif not force_cold and prompt_mode == "mention_or_lead_lead":
            sections.append(
                "## 群主协作规则\n"
                "你是当前群聊的群主。简单问题可以直接回答；如果需要其他成员补充、反驳或分工协作，"
                "请在回复中使用 `@完整名字` 点名邀请 1–2 位相关成员加入讨论（可配合 `NEXT: @完整名字`）。"
            )
        elif not force_cold and prompt_mode == "parallel_wave2":
            sections.append(
                "## 第二轮互评与综合规则\n"
                "大家刚刚已经各自完成了首轮独立回答。现在请认真阅读其他成员的首轮观点，"
                "不要重复自己刚才说过的话；直接对比分歧、指出补充或漏洞、用 `@完整名字` 回应队友并尝试汇总共识。"
                "若已充分收敛无新补充，在最后单独一行写 `STATUS: DONE`。"
            )

        if extra_context:
            sections.append(extra_context)
        if steers:
            sections.append("## Live User Notes\n" + "\n".join(f"- {s}" for s in steers))
        return system_prompt, "\n\n".join(sections) or "Respond concisely to the user."

    def _execute_member_turn(
        self,
        room_id: str,
        member: dict[str, Any],
        *,
        channel: str = "group",
        read_only_override: bool | None = None,
        workspace_override: Path | None = None,
        workspace_lock_held: bool = False,
        extra_context: str = "",
        force_cold: bool = False,
        step_index: int | None = None,
        prompt_mode: str = "",
        prompt_override: str | None = None,
        reply_to_seq_override: int | None = None,
        no_wake: bool = False,
        strip_controls: bool = False,
        turn_info: dict[str, Any] | None = None,
        pending_mentions: list[dict[str, Any]] | None = None,
        wake_reason: str = "",
        extra_msg_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        mid = member["id"]
        turn_id = f"turn-{secrets.token_hex(4)}"
        token = prov_mod.TurnCancelToken()
        is_dir_turn = prompt_mode == "director"
        is_review_turn = prompt_mode == "cross_family_review"
        is_judge_turn = prompt_mode == "judge"
        is_non_mutating_meta = is_review_turn or is_judge_turn
        eff_wake_reason = wake_reason or prompt_mode or ("staged" if step_index is not None else "direct")
        safety_prefs = self.settings.get_safety_preferences()
        danger_guard = bool(safety_prefs.get("dangerous_command_guard", True))

        with self._lock:
            active_ids_snap = sorted((self._active_turns.get(room_id) or {}).keys())

        # Check whether this turn needs a persistent per-member git worktree or compare workspace (created outside room_lock).
        member_wt_path: Path | None = None
        member_wt_branch: str | None = None
        member_compare_dir: str | None = None
        member_handle = str(member.get("handle") or member.get("name") or mid)
        member_display_name = str(member.get("name") or member_handle)
        member_driver_id = str(member.get("driver_id") or "")
        existing_compare_path: str | None = None
        taken_compare_paths: set[str] = set()
        need_compare_ws = False
        with self._get_room_lock(room_id):
            room_pre = self._load_v2(room_id)
            lm_pre = roster.find_member(room_pre.get("members") or [], mid)
            if not lm_pre or lm_pre.get("removed"):
                return {"ok": False, "cancelled": True, "error": "Member removed."}
            pre_read_only = bool(lm_pre.get("read_only")) if read_only_override is None else bool(read_only_override)
            pre_ws = Path(room_pre["workspace"]) if room_pre.get("workspace") else None
            member_handle = str(lm_pre.get("handle") or lm_pre.get("name") or mid)
            member_display_name = str(lm_pre.get("name") or member_handle)
            member_driver_id = str(lm_pre.get("driver_id") or "")
            existing_compare_path = str(lm_pre.get("compare_dir") or lm_pre.get("worktree_path") or "") or None
            taken_compare_paths = {
                str(m.get("compare_dir") or m.get("worktree_path") or "")
                for m in (room_pre.get("members") or [])
                if m.get("id") != mid and (m.get("compare_dir") or m.get("worktree_path"))
            }
            member_compare_dir = str(lm_pre.get("compare_dir") or "") or None
            need_member_wt = bool(
                room_pre.get("routing_mode") == "board"
                and not pre_read_only
                and workspace_override is None
                and pre_ws is not None
                and pre_ws.is_dir()
                and bool(room_pre.get("use_worktree", True))
                and not is_dir_turn
                and not is_non_mutating_meta
            )
            need_compare_ws = bool(
                room_pre.get("routing_mode") == "compare"
                and not pre_read_only
                and workspace_override is None
                and pre_ws is not None
                and pre_ws.is_dir()
                and bool(room_pre.get("use_worktree", True))
                and not is_dir_turn
                and not is_non_mutating_meta
            )
            if not need_member_wt and not need_compare_ws and lm_pre.get("worktree_path"):
                member_wt_path = Path(str(lm_pre["worktree_path"]))
                member_wt_branch = str(lm_pre.get("worktree_branch") or "") or None

        if need_member_wt and pre_ws is not None:
            if worktree_dag.is_git_repo_with_head(pre_ws):
                try:
                    q_cm = self._acquire_room_ws_queue(room_id, pre_ws, token) if not workspace_lock_held else nullcontext()
                    wt_lock = (
                        worktree_dag.workspace_lock(pre_ws, room_id=room_id, timeout=15.0, cancel_event=token.event)
                        if not workspace_lock_held
                        else nullcontext()
                    )
                    with q_cm:
                        with wt_lock:
                            wt_info = worktree_dag.ensure_member_worktree(pre_ws, room_id, mid, member_handle)
                    member_wt_path = Path(str(wt_info["worktree_path"]))
                    member_wt_branch = str(wt_info["worktree_branch"])
                except (prov_mod.TurnCancelled, worktree_dag.WorkspaceLockCancelled) as exc:
                    self._emit("turn_cancelled", room_id, {
                        "turn_id": turn_id,
                        "member_id": mid,
                        "reason": str(exc),
                        "channel": channel,
                    })
                    return {"ok": False, "cancelled": True, "error": str(exc)}
                except Exception as exc:
                    err_msg = f"Failed to prepare member worktree: {exc}"
                    self._emit("turn_failed", room_id, {"turn_id": turn_id, "member_id": mid, "error": err_msg})
                    return {"ok": False, "error": err_msg}
        elif need_compare_ws and pre_ws is not None:
            try:
                q_cm = self._acquire_room_ws_queue(room_id, pre_ws, token) if not workspace_lock_held else nullcontext()
                wt_lock = (
                    worktree_dag.workspace_lock(pre_ws, room_id=room_id, timeout=30.0, cancel_event=token.event)
                    if not workspace_lock_held
                    else nullcontext()
                )
                with q_cm:
                    with wt_lock:
                        cmp_info = worktree_dag.ensure_compare_workspace(
                            pre_ws,
                            room_id,
                            mid,
                            handle=member_handle,
                            display_name=member_display_name,
                            existing_path=existing_compare_path,
                            taken_paths=taken_compare_paths,
                            external_for_confinement=(member_driver_id.lower() in ("gemini", "agy")),
                        )
                member_wt_path = Path(str(cmp_info["path"]))
                member_wt_branch = str(cmp_info.get("worktree_branch") or "") or None
                member_compare_dir = str(cmp_info.get("compare_dir") or cmp_info["path"])
            except (prov_mod.TurnCancelled, worktree_dag.WorkspaceLockCancelled) as exc:
                self._emit("turn_cancelled", room_id, {
                    "turn_id": turn_id,
                    "member_id": mid,
                    "reason": str(exc),
                    "channel": channel,
                })
                return {"ok": False, "cancelled": True, "error": str(exc)}
            except Exception as exc:
                err_msg = f"Failed to prepare compare workspace: {exc}"
                self._emit("turn_failed", room_id, {"turn_id": turn_id, "member_id": mid, "error": err_msg})
                return {"ok": False, "error": err_msg}

        eff_workspace_override = workspace_override if workspace_override is not None else member_wt_path

        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            live_member = roster.find_member(room.get("members") or [], mid)
            if not live_member or live_member.get("removed"):
                return {"ok": False, "cancelled": True, "error": "Member removed."}
            if member_wt_path is not None and member_wt_branch is not None and workspace_override is None and need_member_wt:
                if (
                    live_member.get("worktree_path") != str(member_wt_path)
                    or live_member.get("worktree_branch") != member_wt_branch
                ):
                    live_member["worktree_path"] = str(member_wt_path)
                    live_member["worktree_branch"] = member_wt_branch
                    self._save_v2(room_id, room)
            elif member_wt_path is not None and workspace_override is None and need_compare_ws:
                changed = False
                if member_compare_dir and live_member.get("compare_dir") != member_compare_dir:
                    live_member["compare_dir"] = member_compare_dir
                    changed = True
                if member_wt_branch is not None:
                    if live_member.get("worktree_path") != str(member_wt_path):
                        live_member["worktree_path"] = str(member_wt_path)
                        changed = True
                    if live_member.get("worktree_branch") != member_wt_branch:
                        live_member["worktree_branch"] = member_wt_branch
                        changed = True
                if changed:
                    self._save_v2(room_id, room)
            prov = self.providers.get_provider_internal(live_member["driver_id"])
            if not prov:
                err_msg = f"Provider '{live_member['driver_id']}' not found."
                self._emit("turn_failed", room_id, {"turn_id": turn_id, "member_id": mid, "error": err_msg})
                return {"ok": False, "error": err_msg}
            room_ws = Path(room["workspace"]) if room.get("workspace") else None
            ws = eff_workspace_override or room_ws
            in_dedicated_worktree = bool(
                eff_workspace_override is not None
                and room_ws is not None
                and os.path.normcase(os.path.realpath(str(eff_workspace_override)))
                != os.path.normcase(os.path.realpath(str(room_ws)))
            )
            eff_cli_cwd = ws.resolve() if (ws and ws.is_dir()) else self._room_chat_cwd(room_id)
            eff_cwd_norm = str(eff_cli_cwd).lower() if WINDOWS else str(eff_cli_cwd)
            stored_cwd = str(live_member.get("session_cwd") or "")
            stored_cwd_norm = stored_cwd.lower() if WINDOWS else stored_cwd
            force_full_transcript = False
            if not force_cold and live_member.get("session_id"):
                if stored_cwd and stored_cwd_norm != eff_cwd_norm:
                    # Workspace bound/unbound/changed: CLI session scoped to old cwd is invalid.
                    live_member["session_id"] = None
                    live_member["session_cwd"] = None
                    live_member["last_seen_seq"] = 0
                    force_full_transcript = True
                    self._save_v2(room_id, room)
            read_only = bool(live_member.get("read_only")) if read_only_override is None else bool(read_only_override)
            ws_scope = str(ws) if (ws and in_dedicated_worktree) else (str(room_ws) if room_ws else "")
            turn_attachments: list[dict[str, Any]] = []
            seen_att_keys: set[str] = set()
            def _collect_atts(msg_obj: dict[str, Any] | None) -> None:
                if not isinstance(msg_obj, dict):
                    return
                for att in msg_obj.get("attachments") or []:
                    if not isinstance(att, dict):
                        continue
                    ap = str(att.get("path") or "").strip()
                    if not ap:
                        continue
                    akey = str(att.get("id") or ap)
                    if akey in seen_att_keys:
                        continue
                    seen_att_keys.add(akey)
                    turn_attachments.append(dict(att))
            room_msgs = room.get("messages") or []
            if reply_to_seq_override is not None:
                _collect_atts(next((m for m in room_msgs if int(m.get("seq") or -1) == int(reply_to_seq_override)), None))
            for m in reversed(room_msgs):
                if m.get("role") == "human":
                    _collect_atts(m)
                    break
            system_prompt, prompt = self._build_turn_prompt(
                room,
                live_member,
                channel=channel,
                extra_context=extra_context,
                force_cold=force_cold,
                force_full_transcript=force_full_transcript,
                prompt_mode=prompt_mode,
                prompt_override=prompt_override,
                turn_info=turn_info,
                wake_reason=eff_wake_reason,
                pending_mentions=pending_mentions,
                active_member_ids=active_ids_snap,
                compare_dir=(member_compare_dir if (need_compare_ws and not read_only) else None),
                read_only=read_only,
                workspace_scope=ws_scope,
                dangerous_command_guard=danger_guard,
            )
            pre_turn_seen_seq = int(room.get("next_seq") or 1) - 1
            seen_target = pre_turn_seen_seq
            session_id = None if force_cold else live_member.get("session_id")
            member_name = live_member["name"]
            model = live_member.get("model") or prov.get("default_model")
            effort = live_member.get("effort")
            if not effort and (not live_member.get("model") or live_member.get("model") == prov.get("default_model")):
                effort = prov.get("default_effort") or None
            live_member_snap = copy.deepcopy(live_member)

        accumulated_text: list[str] = []
        accumulated_steps: list[dict[str, Any]] = []
        latest_usage: dict[str, Any] = {}
        turn_state: dict[str, Any] = {
            "turn_id": turn_id,
            "member_name": member_name,
            "driver_id": prov["id"],
            "model": model,
            "token": token,
            "channel": channel,
            "started_at": time.time(),
            "text_chunks": accumulated_text,
            "thinking_chunks": [],
            "steps": accumulated_steps,
            "usage": latest_usage,
        }
        with self._lock:
            self._active_turns.setdefault(room_id, {})[mid] = turn_state

        def _pop_active_turn() -> None:
            with self._lock:
                amap = self._active_turns.get(room_id)
                if amap and amap.get(mid, {}).get("turn_id") == turn_id:
                    amap.pop(mid, None)
                    if not amap:
                        self._active_turns.pop(room_id, None)

        try:
            self._emit("turn_started", room_id, {
                "turn_id": turn_id,
                "member_id": mid,
                "member_name": member_name,
                "driver_id": prov["id"],
                "model": model,
                "channel": channel,
                "read_only": read_only,
            })

            def on_delta(kind: str, chunk: str) -> None:
                with self._lock:
                    if kind == "text":
                        accumulated_text.append(chunk)
                    elif kind == "thinking":
                        turn_state["thinking_chunks"].append(chunk)
                self._emit("turn_delta", room_id, {
                    "turn_id": turn_id,
                    "member_id": mid,
                    "kind": kind,
                    "delta": chunk,
                    "channel": channel,
                })

            def on_step(step: dict[str, Any]) -> None:
                with self._lock:
                    step_id = step.get("id")
                    if step_id is not None and str(step_id) != "":
                        key = str(step_id)
                        replaced = False
                        for idx, existing in enumerate(accumulated_steps):
                            ex_id = existing.get("id")
                            if ex_id is not None and str(ex_id) == key:
                                merged = {**existing, **step}
                                new_text = str(step.get("text") or "").strip()
                                new_tool = str(step.get("tool") or "").strip()
                                old_text = str(existing.get("text") or "").strip()
                                if old_text and (not new_text or new_text == new_tool):
                                    merged["text"] = old_text
                                accumulated_steps[idx] = merged
                                replaced = True
                                break
                        if not replaced:
                            accumulated_steps.append(step)
                    else:
                        accumulated_steps.append(step)
                self._emit("turn_step", room_id, {
                    "turn_id": turn_id,
                    "member_id": mid,
                    "step": step,
                    "channel": channel,
                })

            def on_usage(usage: dict[str, Any]) -> None:
                with self._lock:
                    latest_usage.update(usage)
                    snap_usage = dict(latest_usage)
                self._emit("turn_usage", room_id, {
                    "turn_id": turn_id,
                    "member_id": mid,
                    "usage": snap_usage,
                    "channel": channel,
                })

            need_ws_lock = bool(ws and ws.is_dir() and not read_only and not in_dedicated_worktree and not workspace_lock_held)
            room_ws_lock_held = bool(
                workspace_lock_held
                or (
                    need_ws_lock
                    and ws is not None
                    and room_ws is not None
                    and os.path.normcase(os.path.realpath(str(ws))) == os.path.normcase(os.path.realpath(str(room_ws)))
                )
            )
            before_snap = None
            diff_data = None
            auto_cp: dict[str, Any] | None = None
            attempted_resume = bool(session_id)
            compacted_this_turn = False
            if session_id and not force_cold and not is_non_mutating_meta:
                need_compact, compact_reason = self._should_proactive_compact(live_member_snap, prov)
                if need_compact:
                    on_step({
                        "id": "auto-compact",
                        "kind": "status",
                        "tool": "auto_compact",
                        "text": f"{compact_reason}，正在自动归档摘要并开启新会话...",
                        "state": "run",
                    })
                    self._compact_member_context(
                        room_id,
                        mid,
                        reason=compact_reason,
                        channel=channel,
                        lock_held=workspace_lock_held,
                    )
                    with self._get_room_lock(room_id):
                        room_c = self._load_v2(room_id)
                        lm_c = roster.find_member(room_c.get("members") or [], mid)
                        if lm_c:
                            system_prompt, prompt = self._build_turn_prompt(
                                room_c,
                                lm_c,
                                channel=channel,
                                extra_context=extra_context,
                                force_cold=force_cold,
                                force_full_transcript=True,
                                prompt_mode=prompt_mode,
                                prompt_override=prompt_override,
                                turn_info=turn_info,
                                wake_reason=eff_wake_reason,
                                pending_mentions=pending_mentions,
                                active_member_ids=active_ids_snap,
                                compare_dir=(member_compare_dir if (need_compare_ws and not read_only) else None),
                                read_only=read_only,
                                workspace_scope=ws_scope,
                                dangerous_command_guard=danger_guard,
                            )
                    session_id = None
                    attempted_resume = False
                    compacted_this_turn = True
                    on_step({
                        "id": "auto-compact",
                        "kind": "status",
                        "tool": "auto_compact",
                        "text": "已完成自动归档并重置会话，无感续跑中",
                        "state": "ok",
                    })
            try:
                q_cm = self._acquire_room_ws_queue(room_id, ws, token, on_step=on_step) if need_ws_lock else nullcontext()
                lock_cm = (
                    worktree_dag.workspace_lock(ws, room_id=room_id, timeout=30.0, cancel_event=token.event)
                    if need_ws_lock
                    else nullcontext()
                )
                with q_cm:
                    with lock_cm:
                        if (
                            not read_only
                            and not is_non_mutating_meta
                            and not in_dedicated_worktree
                            and ws is not None
                            and room_ws is not None
                            and os.path.normcase(os.path.realpath(str(ws))) == os.path.normcase(os.path.realpath(str(room_ws)))
                            and safety_prefs.get("auto_checkpoint_before_write", True)
                            and checkpoints.is_git_repo(ws)
                        ):
                            now_cp = time.time()
                            with self._lock:
                                last_cp = self._last_auto_checkpoint_at.get(room_id, 0.0)
                                should_cp = (now_cp - last_cp) >= AUTO_CHECKPOINT_THROTTLE_SEC
                                if should_cp:
                                    self._last_auto_checkpoint_at[room_id] = now_cp
                            if should_cp:
                                try:
                                    auto_cp = checkpoints.create_checkpoint(
                                        ws,
                                        self._room_dir(room_id),
                                        room_id,
                                        message=f"Auto checkpoint before @{member_handle} turn",
                                        author_member_id=mid,
                                        kind="auto_pre_turn",
                                    )
                                except checkpoints.CheckpointError:
                                    auto_cp = None
                        before_snap = _snapshot_files(ws) if (ws and ws.is_dir() and not read_only) else None
                        res = self._turn_runner(
                            prov,
                            prompt=prompt,
                            system_prompt=system_prompt,
                            model=model,
                            effort=effort,
                            session_id=session_id,
                            workspace=ws,
                            cli_cwd=eff_cli_cwd,
                            read_only=read_only,
                            cancel_token=token,
                            on_delta=on_delta,
                            on_step=on_step,
                            on_usage=on_usage,
                            attachments=turn_attachments or None,
                            dangerous_command_guard=danger_guard,
                        )
                        err_cls = (
                            self._classify_error_safe(
                                prov["id"],
                                str(res.get("error") or ""),
                                res.get("error_classification"),
                            )
                            if (not res.get("ok") and not token.is_cancelled)
                            else {}
                        )
                        # Reactive context_full recovery: archive digest to memory.md, reset session, retry once fresh.
                        if (
                            not res.get("ok")
                            and not token.is_cancelled
                            and err_cls.get("cause") == "context_full"
                            and not compacted_this_turn
                            and not is_non_mutating_meta
                        ):
                            compacted_this_turn = True
                            on_step({
                                "id": "auto-compact",
                                "kind": "status",
                                "tool": "auto_compact",
                                "text": "上下文窗口已满，正在自动归档摘要并重置会话重试...",
                                "state": "run",
                            })
                            self._compact_member_context(
                                room_id,
                                mid,
                                reason="上下文窗口已满",
                                channel=channel,
                                lock_held=room_ws_lock_held,
                                budget_cap=COMPACT_EMERGENCY_BUDGET_CHARS,
                            )
                            with self._get_room_lock(room_id):
                                room_r = self._load_v2(room_id)
                                lm_r = roster.find_member(room_r.get("members") or [], mid)
                                if lm_r:
                                    lm_r_copy = {
                                        **lm_r,
                                        "catchup_budget_chars": min(
                                            int(lm_r.get("catchup_budget_chars") or roster.DEFAULT_CATCHUP_BUDGET),
                                            COMPACT_EMERGENCY_BUDGET_CHARS,
                                        ),
                                    }
                                    system_prompt, prompt = self._build_turn_prompt(
                                        room_r,
                                        lm_r_copy,
                                        channel=channel,
                                        extra_context=extra_context,
                                        force_cold=force_cold,
                                        force_full_transcript=True,
                                        prompt_mode=prompt_mode,
                                        prompt_override=prompt_override,
                                        turn_info=turn_info,
                                        wake_reason=eff_wake_reason,
                                        pending_mentions=pending_mentions,
                                        active_member_ids=active_ids_snap,
                                        compare_dir=(member_compare_dir if (need_compare_ws and not read_only) else None),
                                        read_only=read_only,
                                        workspace_scope=ws_scope,
                                        dangerous_command_guard=danger_guard,
                                    )
                            with self._lock:
                                accumulated_text.clear()
                                turn_state["thinking_chunks"].clear()
                                accumulated_steps.clear()
                            on_step({
                                "id": "auto-compact",
                                "kind": "status",
                                "tool": "auto_compact",
                                "text": "已完成自动归档并重置会话，无感续跑中",
                                "state": "ok",
                            })
                            session_id = None
                            attempted_resume = False
                            res = self._turn_runner(
                                prov,
                                prompt=prompt,
                                system_prompt=system_prompt,
                                model=model,
                                effort=effort,
                                session_id=None,
                                workspace=ws,
                                cli_cwd=eff_cli_cwd,
                                read_only=read_only,
                                cancel_token=token,
                                on_delta=on_delta,
                                on_step=on_step,
                                on_usage=on_usage,
                                attachments=turn_attachments or None,
                                dangerous_command_guard=danger_guard,
                            )
                        # Stale-session resilience: if --resume failed with empty/error reply, clear session and retry once fresh.
                        elif (
                            attempted_resume
                            and not compacted_this_turn
                            and not token.is_cancelled
                            and (not res.get("ok") or not (res.get("text") or "").strip())
                        ):
                            with self._get_room_lock(room_id):
                                room_r = self._load_v2(room_id)
                                lm_r = roster.find_member(room_r.get("members") or [], mid)
                                if lm_r:
                                    lm_r["session_id"] = None
                                    lm_r["session_cwd"] = None
                                    lm_r["last_seen_seq"] = 0
                                    self._save_v2(room_id, room_r)
                                    system_prompt, prompt = self._build_turn_prompt(
                                        room_r,
                                        lm_r,
                                        channel=channel,
                                        extra_context=extra_context,
                                        force_cold=force_cold,
                                        force_full_transcript=True,
                                        prompt_mode=prompt_mode,
                                        turn_info=turn_info,
                                        wake_reason=eff_wake_reason,
                                        pending_mentions=pending_mentions,
                                        active_member_ids=active_ids_snap,
                                        compare_dir=(member_compare_dir if (need_compare_ws and not read_only) else None),
                                        read_only=read_only,
                                        workspace_scope=ws_scope,
                                        dangerous_command_guard=danger_guard,
                                    )
                            with self._lock:
                                accumulated_text.clear()
                                turn_state["thinking_chunks"].clear()
                                accumulated_steps.clear()
                            session_id = None
                            res = self._turn_runner(
                                prov,
                                prompt=prompt,
                                system_prompt=system_prompt,
                                model=model,
                                effort=effort,
                                session_id=None,
                                workspace=ws,
                                cli_cwd=eff_cli_cwd,
                                read_only=read_only,
                                cancel_token=token,
                                on_delta=on_delta,
                                on_step=on_step,
                                on_usage=on_usage,
                                attachments=turn_attachments or None,
                                dangerous_command_guard=danger_guard,
                            )
                        if before_snap is not None and ws and ws.is_dir() and not token.is_cancelled:
                            after_snap = _snapshot_files(ws)
                            diff_data = _diff_snapshots(before_snap, after_snap)
                        if (
                            (need_member_wt or need_compare_ws)
                            and member_wt_path is not None
                            and member_wt_branch is not None
                            and not token.is_cancelled
                        ):
                            try:
                                worktree_dag.auto_commit_member_worktree(
                                    member_wt_path,
                                    message=f"Council: @{member_handle} update",
                                )
                            except Exception:
                                pass
            except worktree_dag.WorkspaceLockCancelled as exc:
                _pop_active_turn()
                self._emit("turn_cancelled", room_id, {
                    "turn_id": turn_id,
                    "member_id": mid,
                    "reason": str(exc),
                    "channel": channel,
                })
                return {"ok": False, "cancelled": True, "error": str(exc)}
            except worktree_dag.WorktreeError as exc:
                err = str(exc)
                with self._get_room_lock(room_id):
                    room = self._load_v2(room_id)
                    msg = self._append_message(
                        room,
                        role="assistant",
                        member_id=mid,
                        member_name=member_name,
                        driver_id=prov["id"],
                        model=model,
                        text="",
                        error=err,
                        status="failed",
                        channel=channel,
                        wake_member_ids=[],
                    )
                    with self._lock:
                        thinking_str = "".join(turn_state["thinking_chunks"])
                        steps_snap = list(accumulated_steps)
                        usage_snap = dict(latest_usage)
                    log_id = self._append_member_log(room_id, mid, {
                        "seq": msg["seq"],
                        "turn_id": turn_id,
                        "at": time.time(),
                        "channel": channel,
                        "driver_id": prov["id"],
                        "model": model,
                        "status": "failed",
                        "seconds": round(time.time() - turn_state["started_at"], 3),
                        "wake_reason": eff_wake_reason,
                        "prompt_preview": prompt[:2000],
                        "thinking": thinking_str,
                        "steps": steps_snap,
                        "raw_text": "",
                        "action_parsed": None,
                        "usage": usage_snap,
                        "error": err,
                    })
                    msg["private_log_id"] = log_id
                    self._save_v2(room_id, room)
                _pop_active_turn()
                self._emit("turn_failed", room_id, {"turn_id": turn_id, "member_id": mid, "error": err, "channel": channel})
                self._emit("message_created", room_id, {"message": msg})
                if not is_dir_turn and not is_non_mutating_meta:
                    self._apply_pending_model_switch(room_id, mid)
                return {"ok": False, "error": err, "message": msg}
            except prov_mod.TurnCancelled as exc:
                _pop_active_turn()
                self._emit("turn_cancelled", room_id, {
                    "turn_id": turn_id,
                    "member_id": mid,
                    "reason": str(exc),
                    "channel": channel,
                })
                return {"ok": False, "cancelled": True, "error": str(exc)}
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"
                with self._get_room_lock(room_id):
                    room = self._load_v2(room_id)
                    msg = self._append_message(
                        room,
                        role="assistant",
                        member_id=mid,
                        member_name=member_name,
                        driver_id=prov["id"],
                        model=model,
                        text="",
                        error=err,
                        status="failed",
                        channel=channel,
                        wake_member_ids=[],
                    )
                    with self._lock:
                        thinking_str = "".join(turn_state["thinking_chunks"])
                        steps_snap = list(accumulated_steps)
                        usage_snap = dict(latest_usage)
                    log_id = self._append_member_log(room_id, mid, {
                        "seq": msg["seq"],
                        "turn_id": turn_id,
                        "at": time.time(),
                        "channel": channel,
                        "driver_id": prov["id"],
                        "model": model,
                        "status": "failed",
                        "seconds": round(time.time() - turn_state["started_at"], 3),
                        "wake_reason": eff_wake_reason,
                        "prompt_preview": prompt[:2000],
                        "thinking": thinking_str,
                        "steps": steps_snap,
                        "raw_text": "",
                        "action_parsed": None,
                        "usage": usage_snap,
                        "error": err,
                    })
                    msg["private_log_id"] = log_id
                    self._save_v2(room_id, room)
                _fail_res, _run_fail_fx = self._record_member_failure(
                    room_id,
                    mid,
                    member_name,
                    prov["id"],
                    model,
                    err,
                    is_dir_turn=is_dir_turn,
                    is_review_turn=is_review_turn,
                    _defer_side_effects=True,
                )
                _pop_active_turn()
                self._emit("turn_failed", room_id, {"turn_id": turn_id, "member_id": mid, "error": err, "channel": channel})
                self._emit("message_created", room_id, {"message": msg})
                _run_fail_fx()
                if not is_dir_turn and not is_non_mutating_meta:
                    self._apply_pending_model_switch(room_id, mid)
                return {"ok": False, "error": err, "message": msg}

            if auto_cp is not None:
                self._emit("checkpoint_created", room_id, {"checkpoint": auto_cp})

            if token.is_cancelled:
                _pop_active_turn()
                self._emit("turn_cancelled", room_id, {"turn_id": turn_id, "member_id": mid, "reason": token.reason, "channel": channel})
                return {"ok": False, "cancelled": True, "error": token.reason}

            raw_text = res.get("text") or "".join(accumulated_text)
            text = raw_text
            status_tag: str | None = None
            next_member_ids: list[str] = []
            msg_wake_ids: list[str] = []
            msg_mentions: list[str] = []
            parsed_board: dict[str, Any] | None = None
            status_line_update: dict[str, Any] | None = None
            health_recovered_update: dict[str, Any] | None = None
            signal_event: dict[str, Any] | None = None
            created_q_card: dict[str, Any] | None = None
            created_question_snap: dict[str, Any] | None = None
            should_pull_ask = False
            should_pull_blocker = False
            should_pull_milestone = False
            should_trigger_review = False
            usage = res.get("usage") or latest_usage
            steps = res.get("steps") or accumulated_steps
            ok = bool(res.get("ok"))
            with self._lock:
                thinking_text = "".join(turn_state["thinking_chunks"]) or str(res.get("thinking") or "")

            with self._get_room_lock(room_id):
                room = self._load_v2(room_id)
                live_member = roster.find_member(room.get("members") or [], mid)
                is_board_room = (room.get("routing_mode") or "board") == "board"
                if raw_text and (is_dir_turn or is_review_turn or prompt_mode == "board" or (is_board_room and strip_controls)):
                    parsed_board = board_protocol.parse_board_reply(
                        raw_text,
                        is_director=(is_dir_turn or bool(live_member and live_member.get("is_lead"))),
                        members=room.get("members") or [],
                    )
                    body_out = parsed_board.get("body")
                    text = str(body_out) if body_out is not None else raw_text
                    status_tag = parsed_board.get("status_tag")
                    next_member_ids = self._resolve_next_target_ids(
                        list(parsed_board.get("next_targets") or []),
                        room.get("members") or [],
                        exclude_id=mid,
                    )
                elif strip_controls and text:
                    cleaned_text, status_tag, next_targets = roster.parse_discussion_controls(text, room.get("members") or [])
                    text = cleaned_text
                    next_member_ids = [m["id"] for m in next_targets]

                if ok and prompt_mode == "board" and not no_wake and not is_dir_turn:
                    found_mentions, saw_m = roster.resolve_mentions(text, None, room.get("members") or [])
                    wake_set: list[str] = []
                    if saw_m:
                        for fm in found_mentions:
                            if fm["id"] != mid and fm["id"] not in wake_set:
                                wake_set.append(fm["id"])
                    for nid in next_member_ids:
                        if nid != mid and nid not in wake_set:
                            wake_set.append(nid)
                    msg_wake_ids = wake_set
                    msg_mentions = list(wake_set)

                msg_fields: dict[str, Any] = {
                    "role": "assistant",
                    "member_id": mid,
                    "member_name": member_name,
                    "driver_id": prov["id"],
                    "model": res.get("model") or model,
                    "text": text,
                    "steps": steps,
                    "usage": usage,
                    "seconds": res.get("seconds"),
                    "status": "done" if ok else "failed",
                    "error": res.get("error"),
                    "channel": channel,
                    "turn_id": turn_id,
                    "step_index": step_index,
                    "wake_member_ids": msg_wake_ids,
                }
                if msg_mentions:
                    msg_fields["mentions"] = msg_mentions
                if status_tag:
                    msg_fields["status_tag"] = status_tag
                if reply_to_seq_override is not None and reply_to_seq_override > 0:
                    msg_fields["reply_to_seq"] = reply_to_seq_override
                if parsed_board:
                    p_reply = parsed_board.get("reply_to_seq")
                    if reply_to_seq_override is None and isinstance(p_reply, int) and not isinstance(p_reply, bool) and p_reply > 0:
                        msg_fields["reply_to_seq"] = p_reply
                    p_signal = parsed_board.get("signal")
                    if p_signal and str(p_signal).strip().lower() in board_protocol.VALID_SIGNALS:
                        msg_fields["signal"] = str(p_signal).strip().lower()
                if extra_msg_fields:
                    for ek, ev in extra_msg_fields.items():
                        if ek not in ("seq", "role"):
                            msg_fields[ek] = ev

                msg = self._append_message(room, **msg_fields)

                log_id = self._append_member_log(room_id, mid, {
                    "seq": msg["seq"],
                    "turn_id": turn_id,
                    "at": msg["at"],
                    "channel": channel,
                    "driver_id": prov["id"],
                    "model": res.get("model") or model,
                    "status": "done" if ok else "failed",
                    "seconds": res.get("seconds"),
                    "wake_reason": eff_wake_reason,
                    "prompt_preview": prompt[:2000],
                    "thinking": thinking_text,
                    "steps": steps,
                    "raw_text": raw_text,
                    "action_parsed": parsed_board,
                    "usage": usage,
                    "error": res.get("error"),
                })
                msg["private_log_id"] = log_id

                if live_member and not live_member.get("removed"):
                    if ok:
                        prev_health = str(live_member.get("health_state") or "ok")
                        live_member["consecutive_failures"] = 0
                        live_member["last_error_kind"] = None
                        if prev_health != "ok":
                            live_member["health_state"] = "ok"
                            live_member["cooldown_until"] = None
                            health_recovered_update = {
                                "member_id": mid,
                                "health_state": "ok",
                                "cooldown_until": None,
                                "consecutive_failures": 0,
                                "last_error_kind": None,
                                "pending_model_switch": live_member.get("pending_model_switch"),
                            }
                        prior_seq = int(msg["seq"]) - 1
                        if prior_seq > 0:
                            mark_blockers_resolved(
                                room,
                                member_id=mid,
                                up_to_seq=prior_seq,
                                include_signal_types=("health",),
                            )
                            if str(msg.get("signal") or "").strip().lower() != "blocker":
                                mark_blockers_resolved(
                                    room,
                                    member_id=mid,
                                    up_to_seq=prior_seq,
                                    include_signal_types=("blocker",),
                                )
                    if ok and not force_cold and res.get("session_id"):
                        live_member["session_id"] = res["session_id"]
                        live_member["session_cwd"] = res.get("session_cwd") or str(eff_cli_cwd)
                    elif not ok and (attempted_resume or session_id is None):
                        live_member["session_id"] = None
                        live_member["session_cwd"] = None
                    if not is_dir_turn and not is_non_mutating_meta:
                        # Missed-read cursor guard: never skip past concurrent messages written during this turn.
                        prev_seq = int(msg["seq"]) - 1
                        old_last_read = int(live_member.get("last_read_seq") or 0)
                        old_last_seen = int(live_member.get("last_seen_seq") or 0)
                        if old_last_read >= prev_seq or pre_turn_seen_seq >= prev_seq:
                            live_member["last_read_seq"] = int(msg["seq"])
                            live_member["last_seen_seq"] = max(old_last_seen, int(msg["seq"]))
                        else:
                            live_member["last_read_seq"] = max(old_last_read, pre_turn_seen_seq)
                            live_member["last_seen_seq"] = max(old_last_seen, pre_turn_seen_seq)
                        if live_member.get("catchup_digest"):
                            live_member["catchup_delivered"] = True
                    if parsed_board and parsed_board.get("status_line") and not is_non_mutating_meta:
                        new_status_line = str(parsed_board["status_line"])
                        live_member["status_line"] = new_status_line
                        status_line_update = {
                            "member_id": mid,
                            "status_line": new_status_line,
                            "health_state": live_member.get("health_state") or "ok",
                        }
                    mem_usage = live_member.setdefault("usage", {"input_tokens": 0, "output_tokens": 0, "credits": 0.0})
                    if usage.get("input_tokens"):
                        mem_usage["input_tokens"] = int(mem_usage.get("input_tokens") or 0) + int(usage["input_tokens"])
                    if usage.get("output_tokens"):
                        mem_usage["output_tokens"] = int(mem_usage.get("output_tokens") or 0) + int(usage["output_tokens"])
                    if usage.get("credits"):
                        mem_usage["credits"] = round(float(mem_usage.get("credits") or 0.0) + float(usage["credits"]), 4)
                    for k in ("context_used", "context_window", "max_output_tokens"):
                        if usage.get(k) is not None:
                            mem_usage[k] = usage[k]

                # Way A member action hooks (questions & check-in acceleration / cross-family review).
                if ok and not is_dir_turn and not is_non_mutating_meta and parsed_board is not None:
                    ask_obj = parsed_board.get("ask")
                    if isinstance(ask_obj, dict):
                        q_title = str(ask_obj.get("title") or ask_obj.get("body") or "Question").strip()[:120]
                        q_body = str(ask_obj.get("body") or ask_obj.get("title") or "").strip()
                        if q_title or q_body:
                            questions.ensure_questions_fields(room)
                            q, _sim = questions.create_question(
                                room,
                                asker_kind="member",
                                asker_member_id=mid,
                                title=q_title,
                                body=q_body,
                                options=ask_obj.get("options"),
                                multi_select=bool(ask_obj.get("multi_select", False)),
                                fallback_action=ask_obj.get("fallback_action") or ask_obj.get("fallback"),
                                board_post_seq=msg["seq"],
                            )
                            created_question_snap = dict(q)
                            created_q_card = self._append_message(
                                room,
                                role="system",
                                kind="question",
                                question_id=q["id"],
                                channel="group",
                                wake_member_ids=[],
                                text=f"{member_name} 提问：{q.get('title') or q_title}"[:300],
                            )
                            should_pull_ask = True
                    sig_val = msg.get("signal")
                    if sig_val == "blocker":
                        should_pull_blocker = True
                    elif sig_val == "milestone":
                        should_pull_milestone = True
                        u_state = room.get("unattended") or {}
                        has_wt = bool(member_wt_path or (live_member and live_member.get("worktree_path")))
                        if is_board_room and (has_wt or u_state.get("status") == "running"):
                            should_trigger_review = True

                if msg.get("signal"):
                    signal_event = {
                        "seq": msg["seq"],
                        "signal": msg["signal"],
                        "member_id": mid,
                        "text": text[:240],
                    }
                if diff_data and diff_data["files"]:
                    room.setdefault("turn_diffs", {})[str(msg["seq"])] = diff_data
                    if step_index is not None:
                        room.setdefault("step_diffs", {})[str(step_index)] = diff_data
                totals = room.setdefault("usage_totals", {"input_tokens": 0, "output_tokens": 0, "credits": 0.0})
                if usage.get("input_tokens"):
                    totals["input_tokens"] = int(totals.get("input_tokens") or 0) + int(usage["input_tokens"])
                if usage.get("output_tokens"):
                    totals["output_tokens"] = int(totals.get("output_tokens") or 0) + int(usage["output_tokens"])
                if usage.get("credits"):
                    totals["credits"] = round(float(totals.get("credits") or 0.0) + float(usage["credits"]), 4)
                self._save_v2(room_id, room)

            _run_fail_fx: Callable[[], None] | None = None
            if not ok:
                _fail_res, _run_fail_fx = self._record_member_failure(
                    room_id,
                    mid,
                    member_name,
                    prov["id"],
                    res.get("model") or model,
                    str(res.get("error") or ""),
                    res.get("error_classification"),
                    is_dir_turn=is_dir_turn,
                    is_review_turn=is_review_turn,
                    _defer_side_effects=True,
                )

            # Pop strictly AFTER _save_v2 (and health failure persistence) and BEFORE emits/review/switch.
            _pop_active_turn()

            self._emit("message_created", room_id, {"message": msg})
            if created_question_snap is not None:
                self._emit("question_updated", room_id, {"question": created_question_snap})
            if created_q_card is not None:
                self._emit("message_created", room_id, {"message": created_q_card})
            if status_line_update is not None:
                self._emit("member_status_updated", room_id, status_line_update)
            if health_recovered_update is not None:
                self._emit("member_status_updated", room_id, health_recovered_update)
            if signal_event is not None:
                self._emit("board_signal", room_id, signal_event)
            if ok:
                self._emit("turn_completed", room_id, {
                    "turn_id": turn_id,
                    "member_id": mid,
                    "seq": msg["seq"],
                    "model": msg.get("model"),
                    "usage": usage,
                    "seconds": res.get("seconds"),
                    "channel": channel,
                })
            else:
                self._emit("turn_failed", room_id, {
                    "turn_id": turn_id,
                    "member_id": mid,
                    "seq": msg["seq"],
                    "error": res.get("error"),
                    "channel": channel,
                })
                if _run_fail_fx is not None:
                    _run_fail_fx()
            if diff_data and diff_data["files"]:
                self._emit("diff_updated", room_id, {"scope": f"turn:{msg['seq']}", "files": len(diff_data["files"])})
            if should_pull_ask:
                self.coordinator.pull_checkin_earlier(room_id, 20.0, 120.0)
            if should_pull_blocker:
                self.coordinator.pull_checkin_earlier(room_id, 15.0, 180.0)
            if should_pull_milestone:
                self.coordinator.pull_checkin_earlier(room_id, 60.0, 300.0)
            if should_trigger_review:
                self._schedule_cross_family_review(room_id, mid, msg)
            if not is_dir_turn and not is_non_mutating_meta:
                self._apply_pending_model_switch(room_id, mid)
            return {
                "ok": ok,
                "text": text,
                "raw_text": raw_text,
                "parsed_board": parsed_board,
                "message": msg,
                "usage": usage,
                "error": res.get("error"),
                "status_tag": status_tag,
                "next_member_ids": next_member_ids,
                "wake_member_ids": msg_wake_ids,
                "signal": msg.get("signal"),
            }
        finally:
            _pop_active_turn()

    # ------------------------------------------------------------------ staged workflow

    def _run_staged_discuss(self, room_id: str, trigger_msg: dict[str, Any]) -> None:
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            room["phase"] = "discuss"
            room["status"] = "running"
            members = roster.routable_members(room.get("members") or [])
            plan_file = room.get("plan_file") or DEFAULT_PLAN_FILE
            self._save_v2(room_id, room)

        discuss_hint = (
            "## Staged Workflow — Phase 1 (Read-Only Discussion)\n"
            f"Produce a concise implementation plan inside a column-0 fence:\n"
            f"````council-file:{plan_file}\n# Plan\n...\n````\n"
            "And a handoff plan JSON array inside a column-0 fence:\n"
            "````council-handoff\n"
            '[{"from": "<member-id-or-name>", "to": "<member-id-or-name>", "title": "...", "goal": "...", "deliverables": [], "acceptance": "...", "depends_on": []}]\n'
            "````"
        )
        results = self._run_members_concurrently(
            room_id, members, channel="group:discuss", read_only_override=True, extra_context=discuss_hint
        )

        plan_text = ""
        parsed_handoffs: list[dict[str, Any]] | None = None
        for r in results:
            txt = (r or {}).get("text") or ""
            for rel, body in extract_council_files(txt):
                if rel.strip().lower() == plan_file.lower():
                    plan_text = body
            hf = extract_council_handoffs(txt)
            if hf:
                parsed_handoffs = hf

        ws_for_plan: Path | None = None
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            if plan_text and room.get("workspace") and Path(room["workspace"]).is_dir():
                ws_for_plan = Path(room["workspace"])
        written_rel: str | None = None
        if ws_for_plan and plan_text:
            with worktree_dag.workspace_lock(ws_for_plan, room_id=room_id, timeout=15.0):
                written_rel, dest = _confine_workspace_path(ws_for_plan, plan_file)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(plan_text + "\n", encoding="utf-8")

        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            if plan_text:
                room["plan_content"] = plan_text
                if plan_file not in room.setdefault("created_in_discuss", []):
                    room["created_in_discuss"].append(plan_file)
                if written_rel and written_rel not in room["created_in_discuss"]:
                    room["created_in_discuss"].append(written_rel)
            if parsed_handoffs:
                room["handoffs"] = self._normalize_handoffs(parsed_handoffs, room.get("members") or [])
            room["phase"] = "awaiting_approval"
            room["status"] = "awaiting_approval"
            auto_go = bool(room.get("auto_handoff")) and bool(room.get("handoffs"))
            handoffs_snap = list(room.get("handoffs") or [])
            self._save_v2(room_id, room)

        if auto_go:
            use_wt = bool(room.get("use_worktree")) or any(bool(h.get("depends_on")) for h in handoffs_snap)
            self._spawn_room_task(room_id, self._run_staged_handoff_and_review, room_id, use_wt)
            return

        self._emit("approval_required", room_id, {
            "phase": "awaiting_approval",
            "plan_file": plan_file,
            "handoffs": handoffs_snap,
        })
        self._emit("room_updated", room_id, {"room": self._summarize_v2(room)})

    def _normalize_handoffs(self, raw_steps: list[dict[str, Any]], members: list[dict[str, Any]], start_index: int = 1) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        active = roster.active_members(members)
        for offset, item in enumerate(raw_steps):
            if not isinstance(item, dict):
                continue
            idx = int(item.get("index") or (start_index + offset))
            raw_from = str(item.get("from") or "")
            raw_to = str(item.get("to") or "")
            from_mem = self._resolve_one_member(raw_from, active)
            to_mem = self._resolve_one_member(raw_to, active)
            f_id = from_mem["id"] if from_mem else raw_from
            t_id = to_mem["id"] if to_mem else raw_to
            f_name = from_mem["name"] if from_mem else raw_from
            t_name = to_mem["name"] if to_mem else raw_to
            deps = item.get("depends_on") or []
            if isinstance(deps, (int, str)):
                deps = [deps]
            raw_deliv = item.get("deliverables")
            if isinstance(raw_deliv, str):
                deliverables = [p.strip() for p in re.split(r"[,;\n]+", raw_deliv) if p.strip()]
            elif isinstance(raw_deliv, list):
                deliverables = [str(x).strip() for x in raw_deliv if str(x).strip()]
            else:
                deliverables = []
            normalized.append({
                "index": idx,
                "channel": f"dm:step-{idx}:{f_id}-{t_id}",
                "channel_label": f"Step {idx} · {f_name} ↔ {t_name}",
                "from": raw_from or f_id,
                "to": raw_to or t_id,
                "from_member_id": f_id,
                "to_member_id": t_id,
                "pair": [f_id, t_id],
                "title": str(item.get("title") or f"Step {idx}").strip(),
                "goal": str(item.get("goal") or item.get("title") or "").strip(),
                "deliverables": deliverables,
                "acceptance": str(item.get("acceptance") or "").strip(),
                "depends_on": [int(d) for d in deps if str(d).strip().isdigit()],
                "status": "pending",
            })
        return normalized

    def _resolve_one_member(self, ref: str, members: list[dict[str, Any]]) -> dict[str, Any] | None:
        key = (ref or "").strip().lower()
        if not key:
            return None
        by_id = next((m for m in members if m["id"].lower() == key), None)
        if by_id:
            return by_id
        by_name = next((m for m in members if m["name"].lower() == key), None)
        if by_name:
            return by_name
        by_driver = next((m for m in members if m["driver_id"].lower() == key), None)
        if by_driver:
            return by_driver
        return next((m for m in members if key in m["name"].lower()), None)

    def approve_room(self, room_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action") or "").strip().lower()
        if action not in ("approve", "revise", "edit_handoffs"):
            raise EngineError("action must be 'approve', 'revise', or 'edit_handoffs'.", 400)

        plan_content_in = payload.get("plan_content")
        written_plan_rel: str | None = None
        if plan_content_in is not None:
            with self._get_room_lock(room_id):
                r_pre = self._ensure_mutable_v2(room_id)
                pre_ws = Path(r_pre["workspace"]) if r_pre.get("workspace") else None
                pre_plan_file = r_pre.get("plan_file") or DEFAULT_PLAN_FILE
            if pre_ws and pre_ws.is_dir():
                try:
                    with worktree_dag.workspace_lock(pre_ws, room_id=room_id, timeout=15.0):
                        written_plan_rel, dest = _confine_workspace_path(pre_ws, pre_plan_file)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(str(plan_content_in), encoding="utf-8")
                except worktree_dag.WorktreeError as exc:
                    raise EngineError(str(exc), 409) from exc

        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            if plan_content_in is not None:
                room["plan_content"] = str(plan_content_in)
                if written_plan_rel and written_plan_rel not in room.setdefault("created_in_discuss", []):
                    room["created_in_discuss"].append(written_plan_rel)
            if isinstance(payload.get("handoffs"), list):
                room["handoffs"] = self._normalize_handoffs(payload["handoffs"], room.get("members") or [])

            if action == "edit_handoffs":
                self._save_v2(room_id, room)
                summary = self._summarize_v2(room)
                self._emit("room_updated", room_id, {"room": summary})
                return {"ok": True, "action": action, "room": summary, "handoffs": room["handoffs"]}

            if action == "revise":
                note = str(payload.get("message") or "Please revise the plan and handoffs.").strip()
                rev_msg = self._append_message(room, role="human", text=note, channel="group:discuss")
                room["phase"] = "discuss"
                room["status"] = "running"
                self._save_v2(room_id, room)
                self._emit("message_created", room_id, {"message": rev_msg})
                self._spawn_room_task(room_id, self._run_staged_discuss, room_id, rev_msg)
                return {"ok": True, "action": action, "room": self._summarize_v2(room)}

            # approve
            parallel_wt = payload.get("parallel_worktrees")
            if parallel_wt is None:
                parallel_wt = bool(room.get("use_worktree")) or any(
                    bool(h.get("depends_on")) for h in (room.get("handoffs") or [])
                )
            room["phase"] = "handoff"
            room["status"] = "running"
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)

        self._emit("room_updated", room_id, {"room": summary})
        self._spawn_room_task(room_id, self._run_staged_handoff_and_review, room_id, bool(parallel_wt))
        return {"ok": True, "action": action, "room": summary}

    def fix_room(self, room_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        raw_handoffs = payload.get("handoffs")
        if not isinstance(raw_handoffs, list) or not raw_handoffs:
            raise EngineError("fix requires a non-empty handoffs list.", 400)
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            existing = room.get("handoffs") or []
            start_idx = max((int(h.get("index") or 0) for h in existing), default=0) + 1
            new_steps = self._normalize_handoffs(raw_handoffs, room.get("members") or [], start_index=start_idx)
            room.setdefault("handoffs", []).extend(new_steps)
            if payload.get("message"):
                self._append_message(room, role="human", text=str(payload["message"]).strip(), channel="group:review")
            room["phase"] = "handoff"
            room["status"] = "running"
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)
        self._emit("room_updated", room_id, {"room": summary})
        self._spawn_room_task(
            room_id,
            self._run_staged_handoff_and_review,
            room_id,
            bool(payload.get("parallel_worktrees", room.get("use_worktree"))),
            new_steps,
        )
        return {"ok": True, "steps": new_steps, "room": summary}

    def _run_staged_handoff_and_review(
        self,
        room_id: str,
        use_worktrees: bool,
        only_steps: list[dict[str, Any]] | None = None,
    ) -> None:
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            ws = Path(room["workspace"]) if room.get("workspace") else None
            all_handoffs = list(room.get("handoffs") or [])
            finished_statuses = ("done", "completed", "merged", "resolved", "aborted")
            done_indices = {
                int(s["index"])
                for s in all_handoffs
                if s.get("status") in finished_statuses and s.get("index") is not None
            }
            if only_steps is not None:
                steps = only_steps
            else:
                steps = [s for s in all_handoffs if s.get("status") not in finished_statuses]
            dag_steps: list[dict[str, Any]] = []
            orig_deps_by_idx: dict[int, list[Any]] = {}
            for s in steps:
                sc = dict(s)
                idx = int(sc["index"]) if sc.get("index") is not None else -1
                orig_deps_by_idx[idx] = list(sc.get("depends_on") or [])
                if only_steps is None and done_indices and sc.get("depends_on"):
                    sc["depends_on"] = [d for d in sc["depends_on"] if int(d) not in done_indices]
                dag_steps.append(sc)

        try:
            with worktree_dag.workspace_lock(ws, room_id=room_id, timeout=1.0):
                executor = worktree_dag.WorktreeDagExecutor(
                    room_id=room_id,
                    workspace=ws,
                    emit=lambda et, data: self._emit(et, room_id, data),
                    use_worktrees=use_worktrees,
                )

                def run_step(step: dict[str, Any], step_ws: Path | None) -> dict[str, Any]:
                    with self._get_room_lock(room_id):
                        r = self._load_v2(room_id)
                        members = r.get("members") or []
                        target = self._resolve_one_member(
                            str(step.get("to_member_id") or step.get("to") or ""), roster.active_members(members)
                        ) or roster.choose_lead(members)
                    if not target:
                        return {"ok": False, "step_index": step["index"], "error": "No active member for step."}
                    extra = (
                        f"## Handoff Step {step['index']}: {step.get('title')}\n"
                        f"Goal: {step.get('goal')}\n"
                        f"Deliverables: {', '.join(step.get('deliverables') or []) or 'per plan'}\n"
                        f"Acceptance: {step.get('acceptance') or 'tests pass'}"
                    )
                    res = self._execute_member_turn(
                        room_id,
                        target,
                        channel=step.get("channel") or f"dm:step-{step['index']}",
                        read_only_override=False,
                        workspace_override=step_ws,
                        workspace_lock_held=True,
                        extra_context=extra,
                        step_index=step["index"],
                    )
                    return {**res, "step_index": step["index"]}

                outcome = executor.execute(dag_steps, run_step)
        except Exception as exc:
            with self._get_room_lock(room_id):
                room = self._load_v2(room_id)
                room["status"] = "failed"
                self._append_message(room, role="system", kind="error", text=f"Handoff execution error: {exc}", wake_member_ids=[])
                self._save_v2(room_id, room)
            self._emit("room_updated", room_id, {"room": self._summarize_v2(room)})
            return

        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            by_idx: dict[int, dict[str, Any]] = {}
            for s in dag_steps:
                s_idx = int(s["index"])
                s_upd = dict(s)
                if s_idx in orig_deps_by_idx:
                    s_upd["depends_on"] = orig_deps_by_idx[s_idx]
                by_idx[s_idx] = s_upd
            for h in room.get("handoffs") or []:
                h_idx = int(h.get("index") or -1)
                if h_idx in by_idx:
                    h.update(by_idx[h_idx])
            if outcome.get("conflicts"):
                room["worktree_conflicts"] = outcome["conflicts"]
                room["phase"] = "conflict"
                room["status"] = "conflict"
                self._save_v2(room_id, room)
                self._emit("room_updated", room_id, {"room": self._summarize_v2(room)})
                return
            room["phase"] = "review"
            room["status"] = "running"
            self._save_v2(room_id, room)

        self._run_staged_review(room_id)

    def _run_staged_review(self, room_id: str) -> None:
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            members = roster.routable_members(room.get("members") or [])
            exclude = set(room.get("created_in_discuss") or [])
            exclude.add(room.get("plan_file") or DEFAULT_PLAN_FILE)
        diff_data = self.get_diff(room_id, scope="cumulative", exclude_files=exclude)
        diff_md = _format_diff_for_prompt(diff_data, MAX_REVIEW_DIFF_CHARS)
        extra = (
            "## Staged Workflow — Phase 3 (Cold Read-Only Group Review)\n"
            f"Cumulative diff (excluding plan file `{room.get('plan_file') or DEFAULT_PLAN_FILE}`):\n"
            f"```diff\n{diff_md}\n```"
        )
        self._run_members_concurrently(
            room_id, members, channel="group:review", read_only_override=True, extra_context=extra, force_cold=True
        )
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            room["phase"] = "done"
            room["status"] = "done"
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)
        self._emit("room_updated", room_id, {"room": summary})

    # ------------------------------------------------------------------ challenge (async blind)

    @staticmethod
    def _build_challenge_scrubber(
        members: list[dict[str, Any]],
        all_providers: list[dict[str, Any]],
        speaker_by_member: dict[str, str],
    ) -> Callable[[str], str]:
        name_pairs: list[tuple[str, str]] = []
        id_or_model_terms: set[str] = set()
        for m in members:
            mid = str(m.get("id") or "")
            label = f"Speaker {speaker_by_member[mid]}" if mid in speaker_by_member else "[redacted]"
            mname = str(m.get("name") or "").strip()
            if mname:
                name_pairs.append((mname, label))
            if mid and len(mid) >= 3:
                id_or_model_terms.add(mid)
            drv = str(m.get("driver_id") or "").strip()
            if drv and len(drv) >= 3:
                id_or_model_terms.add(drv)
            mod = str(m.get("model") or "").strip()
            if mod and len(mod) >= 3:
                id_or_model_terms.add(mod)
        for p in all_providers:
            pid = str(p.get("id") or "").strip()
            if pid and len(pid) >= 3:
                id_or_model_terms.add(pid)
            pname = str(p.get("name") or "").strip()
            if pname and len(pname) >= 3:
                name_pairs.append((pname, "[redacted]"))
            dmod = str(p.get("default_model") or "").strip()
            if dmod and len(dmod) >= 3:
                id_or_model_terms.add(dmod)
            for mod in (p.get("models") or []):
                ms = str(mod.get("id") if isinstance(mod, dict) else mod or "").strip()
                if ms and len(ms) >= 3:
                    id_or_model_terms.add(ms)

        # Deduplicate longest-first so full names match before shorter substrings.
        seen_names: set[str] = set()
        ordered_names: list[tuple[re.Pattern[str], str]] = []
        for raw_name, repl in sorted(name_pairs, key=lambda kv: len(kv[0]), reverse=True):
            low = raw_name.lower()
            if low in seen_names or len(raw_name) < 2:
                continue
            seen_names.add(low)
            pat = re.compile(r"@?" + re.escape(raw_name) + r"(?![A-Za-z0-9])", re.IGNORECASE)
            ordered_names.append((pat, repl))
        term_pats = [
            re.compile(r"(?<![A-Za-z0-9])" + re.escape(t) + r"(?![A-Za-z0-9])", re.IGNORECASE)
            for t in sorted(id_or_model_terms, key=len, reverse=True)
        ]

        def scrub(text: str) -> str:
            out = str(text or "")
            for pat, repl in ordered_names:
                out = pat.sub(repl, out)
            for pat in term_pats:
                out = pat.sub("[redacted]", out)
            out = _BRAND_SCRUB_RE.sub("[redacted]", out)
            out = roster.MENTION_TOKEN_RE.sub("[redacted]", out)
            return out

        return scrub

    def challenge_message(self, room_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        target_seq = payload.get("message_seq")
        if target_seq is None:
            raise EngineError("message_seq is required.", 400)
        try:
            target_seq = int(target_seq)
        except (TypeError, ValueError) as exc:
            raise EngineError("message_seq must be an integer.", 400) from exc
        concern = str(payload.get("concern") or "").strip()[:1000]
        rev_driver = payload.get("reviewer_driver_id")
        rev_model = payload.get("reviewer_model")

        # Snapshot room state and release _room_lock immediately before provider I/O.
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            messages = list(room.get("messages") or [])
            members = list(room.get("members") or [])
            task_text = str(room.get("task") or "").strip()
            target = next((m for m in messages if int(m.get("seq") or -1) == target_seq), None)
            if not target:
                raise EngineError(f"Message seq {target_seq} not found.", 404)
            if target.get("role") == "assistant" and target.get("status") == "failed":
                raise EngineError("Cannot challenge a failed message.", 400)
            target_snap = dict(target)
            target_member = roster.find_member(members, str(target_snap.get("member_id") or ""))
            target_driver_id = target_member["driver_id"] if target_member else str(target_snap.get("driver_id") or "")
            used_drivers = {m["driver_id"] for m in roster.active_members(members)}

        all_provs_listed = self.providers.list_providers()
        if rev_driver:
            prov = self.providers.get_provider_internal(str(rev_driver))
        else:
            candidates = [p for p in all_provs_listed if p.get("enabled") and p.get("installed")]
            candidates.sort(key=lambda p: (
                bool(target_driver_id and p["id"] == target_driver_id),
                p["id"] in used_drivers,
            ))
            prov = self.providers.get_provider_internal(candidates[0]["id"]) if candidates else None
        if not prov:
            raise EngineError("No reviewer provider available for challenge.", 409)

        challenge_id = f"ch-{secrets.token_hex(4)}"
        cancel_token = prov_mod.TurnCancelToken()
        target_channel = str(target_snap.get("channel") or "group")
        model_chosen = rev_model or prov.get("default_model") or None
        turn_state: dict[str, Any] = {
            "turn_id": challenge_id,
            "member_name": "Blind Reviewer",
            "driver_id": prov["id"],
            "model": model_chosen,
            "token": cancel_token,
            "channel": target_channel,
            "started_at": time.time(),
            "text_chunks": [],
            "thinking_chunks": [],
            "steps": [],
            "usage": {},
        }
        with self._lock:
            self._active_turns.setdefault(room_id, {})[challenge_id] = turn_state

        self._emit("turn_started", room_id, {
            "turn_id": challenge_id,
            "member_id": challenge_id,
            "member_name": "Blind Reviewer",
            "driver_id": prov["id"],
            "model": model_chosen,
            "channel": target_channel,
            "read_only": True,
            "is_challenge": True,
            "target_seq": target_seq,
        })

        self._spawn_room_task(
            room_id,
            self._run_challenge_worker,
            room_id,
            challenge_id,
            target_seq,
            target_snap,
            target_channel,
            messages,
            members,
            task_text,
            all_provs_listed,
            prov,
            model_chosen,
            concern,
            cancel_token,
        )
        return {
            "ok": True,
            "challenge_id": challenge_id,
            "target_seq": target_seq,
            "status": "running",
            "reviewer_driver_id": prov["id"],
        }

    def _run_challenge_worker(
        self,
        room_id: str,
        challenge_id: str,
        target_seq: int,
        target_snap: dict[str, Any],
        target_channel: str,
        messages: list[dict[str, Any]],
        members: list[dict[str, Any]],
        task_text: str,
        all_provs_listed: list[dict[str, Any]],
        prov: dict[str, Any],
        model_chosen: str | None,
        concern: str,
        cancel_token: prov_mod.TurnCancelToken,
    ) -> None:
        final_status = "failed"
        err_text: str | None = None
        parsed: dict[str, Any] = {}
        raw_reply = ""
        res_model = model_chosen
        msg: dict[str, Any] | None = None
        try:
            # Filter strictly to target's channel, human/assistant only, exclude failed assistant turns.
            filtered = [
                m for m in messages
                if (m.get("channel") or "group") == target_channel
                and m.get("role") in ("human", "assistant")
                and not (m.get("role") == "assistant" and m.get("status") == "failed")
            ]
            # Assign stable speaker letters per unique member/human.
            speaker_by_member: dict[str, str] = {}
            label_by_key: dict[str, str] = {}
            adapted_items: list[dict[str, Any]] = []
            if task_text:
                adapted_items.append({
                    "key": "task-0",
                    "type": "task",
                    "text": task_text,
                    "channel": target_channel,
                })
            adapted_target: dict[str, Any] | None = None
            for m in filtered:
                m_seq = int(m.get("seq") or 0)
                is_assistant = m.get("role") == "assistant"
                skey = str(m.get("member_id") or m.get("driver_id") or "agent") if is_assistant else "human"
                if skey not in label_by_key:
                    label_by_key[skey] = chr(ord("A") + (len(label_by_key) % 26))
                if is_assistant and m.get("member_id"):
                    speaker_by_member[str(m["member_id"])] = label_by_key[skey]
                body_text = str(m.get("text") or "")
                item = {
                    "key": f"seq-{m_seq}",
                    "type": "turn" if is_assistant else "ask",
                    "seat": f"member:{skey}" if is_assistant else "human",
                    "text": body_text,
                    "channel": target_channel,
                    "challenge": {"quote": body_text},
                }
                adapted_items.append(item)
                if m_seq == target_seq:
                    adapted_target = item

            ch_mod = _load_challenge_helper()
            if ch_mod and adapted_target is not None:
                context = ch_mod.context_for({"host": "human", "items": adapted_items}, adapted_target)
            else:
                discussion: list[dict[str, str]] = []
                selected_row: dict[str, str] | None = None
                for m in filtered:
                    m_seq = int(m.get("seq") or 0)
                    is_assistant = m.get("role") == "assistant"
                    skey = str(m.get("member_id") or m.get("driver_id") or "agent") if is_assistant else "human"
                    row = {"speaker": label_by_key.get(skey, "?"), "text": str(m.get("text") or "")[:3000]}
                    if m_seq == target_seq:
                        selected_row = row
                        break
                    discussion.append(row)
                context = {
                    "discussion": discussion[-10:],
                    "selected": selected_row or {"speaker": "?", "text": str(target_snap.get("text") or "")[:3000]},
                    "omitted": max(0, len(discussion) - 10),
                }
                if task_text:
                    context["task"] = task_text[:2000]

            scrub = self._build_challenge_scrubber(members, all_provs_listed, speaker_by_member)
            for row in context.get("discussion") or []:
                if isinstance(row, dict) and "text" in row:
                    row["text"] = scrub(row["text"])
            if isinstance(context.get("selected"), dict) and "text" in context["selected"]:
                context["selected"]["text"] = scrub(context["selected"]["text"])
            if context.get("task"):
                context["task"] = scrub(str(context["task"]))
            clean_concern = scrub(concern) if concern else ""

            prompt = ch_mod.brief(context, clean_concern) if ch_mod else _fallback_challenge_brief(context, clean_concern)
            res = self._turn_runner(
                prov,
                prompt=prompt,
                system_prompt="You are an independent speaker-blind reviewer. Answer concisely.",
                model=model_chosen,
                workspace=None,
                read_only=True,
                cancel_token=cancel_token,
                timeout=120,
            )
            if cancel_token.is_cancelled:
                final_status = "cancelled"
                err_text = cancel_token.reason or "cancelled"
            else:
                raw_reply = (res.get("text") or "").strip()
                res_model = res.get("model") or model_chosen
                parsed = ch_mod.parse_reply(raw_reply) if ch_mod else _fallback_parse_challenge(raw_reply)
                if res.get("ok"):
                    final_status = "done"
                    err_text = None
                else:
                    final_status = "failed"
                    err_text = res.get("error") or "Challenge reviewer returned failure."
        except prov_mod.TurnCancelled as exc:
            final_status = "cancelled"
            err_text = str(exc) or "cancelled"
        except Exception as exc:
            final_status = "failed"
            err_text = f"{type(exc).__name__}: {exc}"

        try:
            with self._get_room_lock(room_id):
                try:
                    room = self._load_v2(room_id)
                    msg = self._append_message(
                        room,
                        role="challenge",
                        target_seq=target_seq,
                        concern=concern,
                        reviewer_driver_id=prov["id"],
                        reviewer_model=res_model,
                        assessment=parsed.get("assessment"),
                        text=parsed.get("answer") or raw_reply,
                        status=final_status,
                        error=err_text,
                        channel=target_channel,
                    )
                    self._save_v2(room_id, room)
                except EngineError:
                    msg = None
        finally:
            with self._lock:
                amap = self._active_turns.get(room_id)
                if amap and amap.get(challenge_id, {}).get("turn_id") == challenge_id:
                    amap.pop(challenge_id, None)
                    if not amap:
                        self._active_turns.pop(room_id, None)

        if msg is not None:
            self._emit("message_created", room_id, {"message": msg})
        if final_status == "done" and msg is not None:
            self._emit("turn_completed", room_id, {
                "turn_id": challenge_id,
                "member_id": challenge_id,
                "seq": msg["seq"],
                "model": res_model,
                "channel": target_channel,
                "is_challenge": True,
            })
        elif final_status == "cancelled":
            self._emit("turn_cancelled", room_id, {
                "turn_id": challenge_id,
                "member_id": challenge_id,
                "reason": err_text or "cancelled",
                "channel": target_channel,
                "is_challenge": True,
            })
        else:
            self._emit("turn_failed", room_id, {
                "turn_id": challenge_id,
                "member_id": challenge_id,
                "seq": msg["seq"] if msg else None,
                "error": err_text,
                "channel": target_channel,
                "is_challenge": True,
            })

    # ------------------------------------------------------------------ workspace, diff, plan, checkpoints

    def get_diff(self, room_id: str, scope: str = "cumulative", *, exclude_files: set[str] | None = None) -> dict[str, Any]:
        room = self._load_v2(room_id) if self._is_v2_room(self._room_dir(room_id)) else None
        if room is None:
            raise EngineError("Diff is only supported for v2 rooms.", 404)
        scope = (scope or "cumulative").strip()
        if scope.startswith("turn:"):
            tseq = scope.split(":", 1)[1]
            stored = (room.get("turn_diffs") or {}).get(tseq) or {"files": [], "total_additions": 0, "total_deletions": 0, "truncated": False}
            return {"scope": scope, **stored}
        if scope.startswith("step:"):
            sidx = scope.split(":", 1)[1]
            stored = (room.get("step_diffs") or {}).get(sidx) or {"files": [], "total_additions": 0, "total_deletions": 0, "truncated": False}
            return {"scope": scope, **stored}
        if scope.startswith("member:"):
            mid = scope.split(":", 1)[1].strip()
            mem = roster.find_member(room.get("members") or [], mid)
            wt_str = (mem or {}).get("worktree_path")
            br_str = (mem or {}).get("worktree_branch")
            cmp_str = (mem or {}).get("compare_dir")
            ws_str = room.get("workspace")
            if not mem or not ws_str or not Path(ws_str).is_dir():
                return {"scope": scope, "files": [], "total_additions": 0, "total_deletions": 0, "truncated": False}
            if wt_str and br_str:
                return {"scope": scope, **worktree_dag.diff_member_worktree(Path(ws_str), Path(wt_str), str(br_str))}
            if cmp_str and Path(cmp_str).is_dir():
                before = self._load_baseline_snapshot(room_id, Path(ws_str))
                after = _snapshot_files(Path(cmp_str))
                return {"scope": scope, **_diff_snapshots(before, after, exclude=exclude_files)}
            return {"scope": scope, "files": [], "total_additions": 0, "total_deletions": 0, "truncated": False}

        ws_str = room.get("workspace")
        if not ws_str or not Path(ws_str).is_dir():
            return {"scope": scope, "files": [], "total_additions": 0, "total_deletions": 0, "truncated": False}
        ws = Path(ws_str)
        if worktree_dag.is_git_repo_with_head(ws):
            base_ref = "HEAD"
            if scope == "cumulative" and room.get("baseline_git_head"):
                base_ref = room["baseline_git_head"]
            diff_proc = _run_git(ws, "diff", "--no-ext-diff", "--no-textconv", base_ref, "--")
            untracked_proc = _run_git(ws, "ls-files", "--others", "--exclude-standard")
            untracked = [ln.strip() for ln in (untracked_proc.stdout or "").splitlines() if ln.strip()]
            parsed = _parse_git_diff_output(diff_proc.stdout or "", untracked, ws, exclude=exclude_files)
            return {"scope": scope, **parsed}

        before = self._load_baseline_snapshot(room_id, ws)
        after = _snapshot_files(ws)
        parsed = _diff_snapshots(before, after, exclude=exclude_files)
        return {"scope": scope, **parsed}

    def browse_files(self, room_id: str, rel_path: str = "") -> dict[str, Any]:
        room = self._load_v2(room_id)
        ws_str = room.get("workspace")
        if not ws_str or not Path(ws_str).is_dir():
            raise EngineError("Room has no workspace attached.", 404)
        ws = Path(ws_str).resolve()
        clean_rel, target = _confine_workspace_path(ws, rel_path)
        if not target.exists():
            raise EngineError(f"Path not found: {rel_path}", 404)
        if target.is_dir():
            entries = []
            for entry in sorted(os.scandir(target), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower())):
                if entry.name == ".git":
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                child_rel = f"{clean_rel}/{entry.name}" if clean_rel else entry.name
                item: dict[str, Any] = {"name": entry.name, "path": child_rel, "kind": "dir" if is_dir else "file"}
                if not is_dir:
                    try:
                        item["size"] = entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
                entries.append(item)
            return {"root": str(ws), "path": clean_rel, "kind": "dir", "entries": entries}

        data = target.read_bytes()
        truncated = len(data) > MAX_FILE_VIEW_BYTES
        if truncated:
            data = data[:MAX_FILE_VIEW_BYTES]
        content = data.decode("utf-8", errors="replace")
        return {"root": str(ws), "path": clean_rel, "kind": "file", "content": content, "truncated": truncated}

    def _write_plan_locked(self, room_id: str, room: dict[str, Any], content: str) -> str:
        plan_file = room.get("plan_file") or DEFAULT_PLAN_FILE
        room["plan_content"] = content
        ws_str = room.get("workspace")
        if ws_str and Path(ws_str).is_dir():
            rel, dest = _confine_workspace_path(Path(ws_str), plan_file)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            if rel not in room.setdefault("created_in_discuss", []):
                room["created_in_discuss"].append(rel)
        return plan_file

    def init_room_git(self, room_id: str) -> dict[str, Any]:
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            ws_str = room.get("workspace")
        if not ws_str or not Path(ws_str).is_dir():
            raise EngineError("Room has no workspace attached.", 400)
        ws = Path(ws_str)
        try:
            with worktree_dag.workspace_lock(ws, room_id=room_id, timeout=15.0):
                git_res = worktree_dag.ensure_git_repo(ws)
        except worktree_dag.WorktreeError as exc:
            raise EngineError(str(exc), 409) from exc
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            if git_res.get("head"):
                room["baseline_git_head"] = git_res["head"]
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)
        self.settings.record_recent_workspace(ws, is_git=True)
        self._emit("room_updated", room_id, {"room": summary})
        return {"ok": True, "room": summary, **git_res}

    def get_room_memory(self, room_id: str) -> dict[str, Any]:
        with self._get_room_lock(room_id):
            room = self._load_v2(room_id)
            ws_str = room.get("workspace")
        if not ws_str or not Path(ws_str).is_dir():
            raise EngineError("Room has no workspace attached.", 404)
        ws = Path(ws_str)
        _, mem_path = _confine_workspace_path(ws, ".council/memory.md")
        if mem_path.is_file():
            content = mem_path.read_text(encoding="utf-8", errors="replace")
            return {"path": ".council/memory.md", "content": content, "exists": True}
        return {"path": ".council/memory.md", "content": "", "exists": False}

    def save_room_memory(self, room_id: str, content: str) -> dict[str, Any]:
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            ws_str = room.get("workspace")
        if not ws_str or not Path(ws_str).is_dir():
            raise EngineError("Room has no workspace attached.", 400)
        ws = Path(ws_str)
        text = str(content or "")
        try:
            with worktree_dag.workspace_lock(ws, room_id=room_id, timeout=15.0):
                _, mem_path = _confine_workspace_path(ws, ".council/memory.md")
                mem_path.parent.mkdir(parents=True, exist_ok=True)
                mem_path.write_text(text, encoding="utf-8")
        except worktree_dag.WorktreeError as exc:
            raise EngineError(str(exc), 409) from exc
        return {"path": ".council/memory.md", "content": text, "exists": True}

    def write_plan(self, room_id: str, content: str) -> dict[str, Any]:
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            ws_str = room.get("workspace")
            plan_file = room.get("plan_file") or DEFAULT_PLAN_FILE
        written_rel: str | None = None
        if ws_str and Path(ws_str).is_dir():
            ws = Path(ws_str)
            try:
                with worktree_dag.workspace_lock(ws, room_id=room_id, timeout=15.0):
                    written_rel, dest = _confine_workspace_path(ws, plan_file)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(str(content or ""), encoding="utf-8")
            except worktree_dag.WorktreeError as exc:
                raise EngineError(str(exc), 409) from exc
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            room["plan_content"] = str(content or "")
            if written_rel and written_rel not in room.setdefault("created_in_discuss", []):
                room["created_in_discuss"].append(written_rel)
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)
        self._emit("room_updated", room_id, {"room": summary})
        return {"ok": True, "plan_file": plan_file, "length": len(content or "")}

    def list_checkpoints(self, room_id: str) -> list[dict[str, Any]]:
        folder = self._room_dir(room_id)
        room = self._load_v2(room_id)
        ws = Path(room["workspace"]) if room.get("workspace") else None
        return checkpoints.list_checkpoints(folder, workspace=ws, room_id=room_id)

    def create_checkpoint(self, room_id: str, message: str = "Checkpoint") -> dict[str, Any]:
        folder = self._room_dir(room_id)
        room = self._ensure_mutable_v2(room_id)
        ws_str = room.get("workspace")
        if not ws_str or not Path(ws_str).is_dir():
            raise EngineError("Room has no Git workspace attached.", 400)
        try:
            cp = checkpoints.create_checkpoint(Path(ws_str), folder, room_id, message=message or "Checkpoint")
        except checkpoints.CheckpointError as exc:
            raise EngineError(str(exc), 400) from exc
        self._emit("checkpoint_created", room_id, {"checkpoint": cp})
        return cp

    def restore_checkpoint(self, room_id: str, cp_id: str) -> dict[str, Any]:
        folder = self._room_dir(room_id)
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            ws_str = room.get("workspace")
        if not ws_str or not Path(ws_str).is_dir():
            raise EngineError("Room has no Git workspace attached.", 400)
        ws = Path(ws_str)
        try:
            with worktree_dag.workspace_lock(ws, room_id=room_id, timeout=15.0):
                res = checkpoints.restore_checkpoint(ws, folder, room_id, cp_id)
        except worktree_dag.WorktreeError as exc:
            raise EngineError(str(exc), 409) from exc
        except checkpoints.CheckpointError as exc:
            raise EngineError(str(exc), 404 if "not found" in str(exc).lower() else 400) from exc
        self._emit("checkpoint_created", room_id, {"checkpoint": res["backup_checkpoint"]})
        self._emit("diff_updated", room_id, {"scope": "cumulative", "restored": cp_id})
        return res

    def merge_member_worktree(self, room_id: str, member_id: str) -> dict[str, Any]:
        mid = str(member_id or "").strip()
        if not mid:
            raise EngineError("member_id is required.", 400)
        folder = self._room_dir(room_id)
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            ws_str = room.get("workspace")
            if not ws_str or not Path(ws_str).is_dir():
                raise EngineError("Room has no workspace attached.", 400)
            mem = roster.find_member(room.get("members") or [], mid)
            if not mem:
                raise EngineError(f"Member '{mid}' not found.", 404)
            branch = str(mem.get("worktree_branch") or "").strip()
            wt_str = mem.get("worktree_path")
            compare_dir_str = str(mem.get("compare_dir") or "").strip()
            handle = str(mem.get("handle") or mem["name"])
            member_name = str(mem["name"])

        ws = Path(ws_str)
        if not branch:
            if compare_dir_str and Path(compare_dir_str).is_dir():
                try:
                    with worktree_dag.workspace_lock(ws, room_id=room_id, timeout=15.0):
                        baseline = self._load_baseline_snapshot(room_id, ws)
                        res = worktree_dag.merge_non_git_compare_dir(ws, Path(compare_dir_str), baseline)
                except worktree_dag.WorktreeError as exc:
                    raise EngineError(str(exc), 409) from exc
                copied = list(res.get("copied") or [])
                removed = list(res.get("removed") or [])
                with self._get_room_lock(room_id):
                    room = self._ensure_mutable_v2(room_id)
                    notice_msg = self._append_message(
                        room,
                        role="system",
                        kind="worktree_merge",
                        channel="group",
                        wake_member_ids=[],
                        text=f"已将 @{handle} 的隔离副本合并到主工作区（同步 {len(copied)} 个文件，删除 {len(removed)} 个文件）。",
                    )
                    self._save_v2(room_id, room)
                    summary = self._summarize_v2(room)
                self._emit("message_created", room_id, {"message": notice_msg})
                self._emit("diff_updated", room_id, {"scope": "cumulative", "merged_member": mid})
                self._emit("room_updated", room_id, {"room": summary})
                return {
                    "ok": True,
                    "status": "merged",
                    "files_copied": copied,
                    "files_removed": removed,
                }
            raise EngineError(f"Member '{mid}' has no persistent worktree branch to merge.", 400)

        wt_path = Path(str(wt_str)) if wt_str else None
        backup_cp: dict[str, Any] | None = None
        try:
            with worktree_dag.workspace_lock(ws, room_id=room_id, timeout=15.0):
                backup_cp = checkpoints.create_checkpoint(
                    ws,
                    folder,
                    room_id,
                    message=f"Merge @{handle} backup",
                    author_member_id=mid,
                    kind="pre_merge",
                )
                merge_res = worktree_dag.merge_member_branch(
                    ws,
                    branch,
                    wt_path=wt_path,
                    member_id=mid,
                    member_name=member_name,
                    lock_held=True,
                )
        except checkpoints.CheckpointError as exc:
            raise EngineError(str(exc), 400) from exc
        except worktree_dag.WorktreeError as exc:
            raise EngineError(str(exc), 409) from exc

        if backup_cp is not None:
            self._emit("checkpoint_created", room_id, {"checkpoint": backup_cp})

        notice_msg: dict[str, Any] | None = None
        conflict_entry: dict[str, Any] | None = None
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            if merge_res.get("ok"):
                notice_msg = self._append_message(
                    room,
                    role="system",
                    kind="worktree_merge",
                    channel="group",
                    wake_member_ids=[],
                    text=f"已将 @{handle} 的分支 `{branch}` 合并到主分支。",
                )
            else:
                raw_cf = merge_res.get("conflict")
                conflict_entry = dict(raw_cf) if isinstance(raw_cf, dict) else {
                    "step_index": int(merge_res.get("step_index") or 0),
                    "member_id": mid,
                    "member_name": member_name,
                    "branch": branch,
                    "worktree": str(wt_path) if wt_path else "",
                    "files": list(merge_res.get("files") or []),
                    "detail": str(merge_res.get("detail") or merge_res.get("error") or ""),
                    "status": "conflict",
                    "created_at": time.time(),
                }
                conflict_entry.setdefault("member_id", mid)
                conflict_entry.setdefault("member_name", member_name)
                conflict_entry.setdefault("branch", branch)
                conflict_entry.setdefault("status", "conflict")
                existing = [
                    c for c in (room.get("worktree_conflicts") or [])
                    if c.get("member_id") != mid
                ]
                existing.append(conflict_entry)
                room["worktree_conflicts"] = existing
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)

        if merge_res.get("ok"):
            if notice_msg is not None:
                self._emit("message_created", room_id, {"message": notice_msg})
            self._emit("diff_updated", room_id, {"scope": "cumulative", "merged_member": mid})
            self._emit("worktree_progress", room_id, {"member_id": mid, "branch": branch, "status": "merged", **merge_res})
        elif conflict_entry is not None:
            self._emit("worktree_conflict", room_id, conflict_entry)
        self._emit("room_updated", room_id, {"room": summary})
        out = dict(merge_res)
        if backup_cp is not None:
            out["backup_checkpoint"] = backup_cp
        return out

    def resolve_worktree(self, room_id: str, step_index: int, strategy: str) -> dict[str, Any]:
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            ws_str = room.get("workspace")
            if not ws_str or not Path(ws_str).is_dir():
                raise EngineError("Room has no workspace attached.", 400)
            conflicts = list(room.get("worktree_conflicts") or [])
            entry = next((c for c in conflicts if _match_step_idx(c, step_index)), None)
            keep_worktree = bool(entry and entry.get("member_id"))
        ws = Path(ws_str)
        try:
            with worktree_dag.workspace_lock(ws, room_id=room_id, timeout=15.0):
                res = worktree_dag.resolve_worktree_conflict(
                    ws,
                    step_index,
                    strategy,
                    conflicts,
                    lock_held=True,
                    keep_worktree=keep_worktree,
                )
        except worktree_dag.WorktreeError as exc:
            raise EngineError(str(exc), 400) from exc
        should_resume_staged = False
        parallel_wt = False
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            room["worktree_conflicts"] = [c for c in conflicts if c.get("status") == "conflict"]
            for h in room.get("handoffs") or []:
                if _match_step_idx(h, step_index):
                    h["status"] = res["status"]
            if not room["worktree_conflicts"]:
                if room.get("phase") == "conflict":
                    room["phase"] = "handoff"
                    room["status"] = "idle"
                    if room.get("workflow") == "staged":
                        remaining = [
                            s for s in (room.get("handoffs") or [])
                            if s.get("status") in ("pending", "pending_merge")
                        ]
                        if remaining:
                            should_resume_staged = True
                            parallel_wt = bool(room.get("use_worktree"))
                            room["status"] = "running"
                conflict_blocker_seqs = [
                    int(m["seq"])
                    for m in (room.get("messages") or [])
                    if isinstance(m, dict)
                    and isinstance(m.get("seq"), int)
                    and not isinstance(m.get("seq"), bool)
                    and int(m["seq"]) > 0
                    and str(m.get("signal") or "").strip().lower() == "blocker"
                    and (
                        str(m.get("kind") or "").strip().lower() in ("worktree_conflict", "conflict")
                        or "冲突" in str(m.get("text") or "")
                        or "conflict" in str(m.get("text") or "").lower()
                    )
                ]
                if conflict_blocker_seqs:
                    mark_blockers_resolved(room, seqs=conflict_blocker_seqs)
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)
        self._emit("worktree_progress", room_id, {"step_index": step_index, "status": res["status"], "strategy": strategy})
        self._emit("diff_updated", room_id, {"scope": "cumulative"})
        self._emit("room_updated", room_id, {"room": summary})
        if should_resume_staged:
            self._spawn_room_task(room_id, self._run_staged_handoff_and_review, room_id, parallel_wt)
        return res

    def check_room_blockers(self, room_id: str) -> dict[str, Any]:
        """Actively recheck member health, provider availability/quotas, and Git merge conflicts."""
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            members_snap = [copy.deepcopy(m) for m in (room.get("members") or []) if isinstance(m, dict)]
            conflicts_snap = [copy.deepcopy(c) for c in (room.get("worktree_conflicts") or []) if isinstance(c, dict)]
            ws_str = room.get("workspace")

        # Strictly probe providers, quotas, and Git status outside _room_lock.
        now = time.time()
        recoverable_ids: set[str] = set()
        unhealthy_remaining: set[str] = set()
        active_issues: list[str] = []

        for m in members_snap:
            if m.get("removed"):
                continue
            hs = str(m.get("health_state") or "ok")
            if hs not in ("cooldown", "failing"):
                continue
            mid = str(m.get("id") or "")
            if not mid:
                continue
            handle = str(m.get("handle") or m.get("name") or mid)
            cd_until = m.get("cooldown_until")
            err_kind = str(m.get("last_error_kind") or "")
            driver_id = str(m.get("driver_id") or "")

            if hs == "cooldown" and (
                not isinstance(cd_until, (int, float))
                or isinstance(cd_until, bool)
                or float(cd_until) <= now
            ):
                recoverable_ids.add(mid)
                continue

            try:
                prov = self.providers.get_provider_public(driver_id, refresh=True)
            except Exception:
                prov = None

            if not prov or not prov.get("installed") or not prov.get("signed_in"):
                unhealthy_remaining.add(mid)
                active_issues.append(f"@{handle}: 驱动未安装或未登录")
            elif (
                err_kind == "usage_limit"
                and isinstance(cd_until, (int, float))
                and not isinstance(cd_until, bool)
                and float(cd_until) > now
            ):
                try:
                    quota = self.providers.get_provider_quota(driver_id, force=True)
                except Exception:
                    quota = None
                windows = quota.get("windows") if isinstance(quota, dict) else None
                exhausted = bool(
                    isinstance(windows, list)
                    and len(windows) > 0
                    and any(
                        isinstance(w, dict)
                        and isinstance(w.get("remaining_percent"), (int, float))
                        and not isinstance(w.get("remaining_percent"), bool)
                        and float(w["remaining_percent"]) <= 1.0
                        for w in windows
                    )
                )
                if exhausted:
                    unhealthy_remaining.add(mid)
                    hhmm = datetime.fromtimestamp(float(cd_until)).strftime("%H:%M")
                    active_issues.append(f"@{handle}: 限额冷却中，预计 {hhmm} 恢复")
                else:
                    recoverable_ids.add(mid)
            elif (
                err_kind == "model_unavailable"
                and m.get("model")
                and prov.get("models")
                and m["model"] not in prov["models"]
            ):
                unhealthy_remaining.add(mid)
                active_issues.append(f"@{handle}: 模型 {m['model']} 不可用")
            else:
                recoverable_ids.add(mid)

        has_active_conflicts = False
        prune_conflicts = False
        if conflicts_snap:
            ws = Path(ws_str) if ws_str else None
            if ws and ws.is_dir():
                try:
                    if worktree_dag.is_git_repo(ws):
                        has_unmerged = False
                        st_proc = worktree_dag._run_git(ws, "status", "--porcelain", check=False)
                        if st_proc.returncode == 0:
                            for raw_line in (st_proc.stdout or "").splitlines():
                                if len(raw_line) >= 2:
                                    xy = raw_line[:2]
                                    if "U" in xy or xy in ("AA", "DD"):
                                        has_unmerged = True
                                        break
                        if has_unmerged or worktree_dag._merge_in_progress(ws):
                            has_active_conflicts = True
                            active_issues.append(f"存在 {len(conflicts_snap)} 个未解决的 Git 合并冲突")
                        else:
                            prune_conflicts = True
                    else:
                        prune_conflicts = True
                except Exception:
                    has_active_conflicts = True
                    active_issues.append(f"存在 {len(conflicts_snap)} 个未解决的 Git 合并冲突")
            else:
                prune_conflicts = True

        recovered_payloads: list[dict[str, Any]] = []
        recovered_names: list[str] = []
        with self._get_room_lock(room_id):
            room = self._ensure_mutable_v2(room_id)
            before_resolved = {
                int(x)
                for x in (room.get("resolved_blocker_seqs") or [])
                if isinstance(x, int) and not isinstance(x, bool) and x > 0
            }
            for m in room.get("members") or []:
                if not isinstance(m, dict) or m.get("removed"):
                    continue
                mid = str(m.get("id") or "")
                if mid in recoverable_ids and str(m.get("health_state") or "ok") != "ok":
                    m["health_state"] = "ok"
                    m["cooldown_until"] = None
                    m["consecutive_failures"] = 0
                    m["last_error_kind"] = None
                    recovered_names.append(str(m.get("name") or m.get("handle") or mid))
                    recovered_payloads.append({
                        "member_id": mid,
                        "health_state": "ok",
                        "cooldown_until": None,
                        "consecutive_failures": 0,
                        "last_error_kind": None,
                        "pending_model_switch": m.get("pending_model_switch"),
                    })
            if prune_conflicts and room.get("worktree_conflicts"):
                room["worktree_conflicts"] = []
                if room.get("phase") == "conflict":
                    room["phase"] = "chat"
            unhealthy_ids = {
                str(m.get("id") or "")
                for m in (room.get("members") or [])
                if isinstance(m, dict) and not m.get("removed") and str(m.get("health_state") or "ok") != "ok"
            }
            seqs_to_resolve: list[int] = []
            for msg in room.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                seq = msg.get("seq")
                if not isinstance(seq, int) or isinstance(seq, bool) or seq <= 0:
                    continue
                sig = str(msg.get("signal") or "").strip().lower()
                if sig not in ("blocker", "health"):
                    continue
                mid_msg = msg.get("member_id")
                if msg.get("health_resolved") is True:
                    seqs_to_resolve.append(int(seq))
                elif mid_msg and mid_msg not in unhealthy_ids:
                    seqs_to_resolve.append(int(seq))
                elif not mid_msg and sig == "health":
                    seqs_to_resolve.append(int(seq))
                elif not mid_msg and sig == "blocker" and not has_active_conflicts:
                    seqs_to_resolve.append(int(seq))
            mark_blockers_resolved(room, seqs=seqs_to_resolve)
            after_resolved = sorted({
                int(x)
                for x in (room.get("resolved_blocker_seqs") or [])
                if isinstance(x, int) and not isinstance(x, bool) and x > 0
            })
            newly_resolved_count = len(set(after_resolved) - before_resolved)
            self._save_v2(room_id, room)
            summary = self._summarize_v2(room)

        for payload in recovered_payloads:
            self._emit("member_status_updated", room_id, payload)
        self._emit("room_updated", room_id, {"room": summary})
        return {
            "ok": True,
            "has_active_blockers": len(active_issues) > 0,
            "resolved_count": newly_resolved_count,
            "recovered_members": recovered_names,
            "active_issues": active_issues,
            "resolved_blocker_seqs": after_resolved,
        }

    def shutdown(self) -> None:
        self._shutting_down = True
        self.coordinator.stop()
        with self._lock:
            room_ids = list(self._active_turns.keys())
        for rid in room_ids:
            self.stop_turns(rid)
        self.hub.close_all()
