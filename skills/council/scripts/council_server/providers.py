"""Provider registry (~/.council/providers.json), presets, CLI & streaming API drivers."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if WINDOWS else 0
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010) if WINDOWS else 0
_OPENAI_O_SERIES_RE = re.compile(r"\bo[134]\b")
_AGY_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9_.[\]=,-]+$")
_CODEBUDDY_MODELS_RE = re.compile(
    r"--model\b(?:(?!\n\s+-[-\w]).)*?Currently supported\s*:\s*\(([^)]+)\)",
    re.DOTALL | re.IGNORECASE,
)
_OPENCODE_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_OPENCODE_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._:@-]+$")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")
_OPENCODE_VERSION_CACHE: dict[tuple[str, float], tuple[int, int, int]] = {}
_DISCOVERY_TIMEOUT = 15.0
_QUOTA_TTL = 60.0
_LOGIN_POLL_INTERVAL = 3.0
_LOGIN_POLL_TIMEOUT = 180.0
_TRANSIENT_RETRY_DELAYS: tuple[float, ...] = (2.0, 6.0)

_ERROR_CAUSE_LABELS: dict[str, str] = {
    "usage_limit": "Usage limit reached",
    "auth": "Authentication required",
    "overloaded": "Provider overloaded",
    "network": "Network error",
    "context_full": "Context window full",
    "model_unavailable": "Model unavailable",
    "config_error": "Workspace confinement error",
    "cli_error": "Provider error",
}
_HTTP_STATUS_RE = re.compile(r"\bHTTP\s+(\d{3})\b", re.IGNORECASE)
_ISO_OFFSET_TS_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:?\d{2}))\b"
)
_REL_RETRY_AFTER_RE = re.compile(
    r"\bretry[- ]after\s*[:=]?\s*(\d+(?:\.\d+)?)\s*"
    r"(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)?\b",
    re.IGNORECASE,
)
_REL_IN_DURATION_RE = re.compile(
    r"\bin\s+(\d+(?:\.\d+)?)\s*"
    r"(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)\b",
    re.IGNORECASE,
)

CODEBUDDY_MODELS = [
    "deepseek-v4-pro",
    "deepseek-v4.1-flash",
    "glm-5.4",
    "glm-5.3",
    "glm-5.3-flash",
    "glm-5.3-flashx",
    "glm-5.2",
    "kimi-k3.2-flash",
    "kimi-k3.1-pro",
    "kimi-k3.1-pro-highspeed",
    "kimi-k3-2",
    "kimi-k2.8-preview",
    "qwen4-max",
    "minimax-m4",
    "minimax-m4-highspeed",
    "minimax-m3.1-flash",
    "minimax-m3-pay",
    "mimo-v2.6-pro",
    "hy4std",
    "hy4.1-flash",
    "hy4.1-flash-paid",
    "step-5",
    "space-bunny",
]

CODEBUDDY_READONLY_TOOLS = "Read,Glob,Grep,WebSearch,WebFetch"
CODEBUDDY_DISALLOWED_TOOLS = (
    "Write,Edit,Bash,PowerShell,NotebookEdit,EnterWorktree,LeaveWorktree,"
    "ComputerUse,REPL,CronCreate,CronDelete,Agent,TeamCreate,CreateColleague"
)
CODEBUDDY_READONLY_SETTINGS = {
    "permissions": {
        "deny": ["Write(*)", "Edit(*)", "Bash(*)", "PowerShell(*)", "NotebookEdit(*)"],
    },
    "disableAllHooks": True,
}

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
MAX_TOOL_ROUNDS = 6
MAX_FILE_READ_CHARS = 32_000
MAX_SEARCH_HITS = 50
MAX_ATTACHMENT_FILE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_ATTACHMENT_BYTES = 8 * 1024 * 1024
SUPPORTED_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
ALLOWED_IMAGE_MIME_VALUES = frozenset(SUPPORTED_IMAGE_MIMES.values())
DANGEROUS_COMMAND_DENY_RULES = [
    "Bash(rm -rf /*)",
    "Bash(git reset --hard*)",
    "Bash(git push --force*)",
    "PowerShell(*Remove-Item*-Recurse*-Force*)",
]
SKIP_DIRS = {".git", "council-compare", ".council-worktrees", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}

READONLY_TOOL_SCHEMAS = [
    {
        "name": "read_file",
        "description": "Read a UTF-8 text file inside the workspace using a workspace-relative path.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path inside the workspace."},
                "start_line": {"type": "integer", "description": "Optional 1-based start line."},
                "end_line": {"type": "integer", "description": "Optional 1-based inclusive end line."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "list_dir",
        "description": "List files and directories inside a workspace-relative directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative directory path (empty for root)."},
            },
        },
    },
    {
        "name": "search_text",
        "description": "Search for a literal substring or simple pattern in UTF-8 files inside the workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Text to search for (case-insensitive)."},
                "path": {"type": "string", "description": "Optional relative subdirectory to restrict search."},
            },
            "required": ["query"],
        },
    },
]


class ProviderError(Exception):
    """Expected provider configuration or execution error."""


class TurnCancelled(Exception):
    """Raised when a running turn is stopped/cancelled by user or kick."""


class TurnCancelToken:
    """Thread-safe cancellation handle that also kills any attached subprocess tree."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._reason = "cancelled"

    @property
    def is_cancelled(self) -> bool:
        return self.event.is_set()

    @property
    def reason(self) -> str:
        return self._reason

    def attach(self, proc: subprocess.Popen) -> None:
        kill_now = False
        with self._lock:
            self._proc = proc
            kill_now = self.event.is_set()
        if kill_now:
            kill_tree(proc)

    def detach(self, proc: subprocess.Popen | None = None) -> None:
        with self._lock:
            if proc is None or self._proc is proc:
                self._proc = None

    def cancel(self, reason: str = "cancelled") -> bool:
        self._reason = reason
        already = self.event.is_set()
        self.event.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            kill_tree(proc)
        return not already


def council_home() -> Path:
    return Path(os.environ.get("COUNCIL_HOME") or os.environ.get("JURY_HOME") or Path.home() / ".council")


def _atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{secrets.token_hex(3)}.tmp")
    try:
        tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def kill_tree(proc: subprocess.Popen) -> bool:
    """Terminate a child process and its descendants cleanly without leaving zombies."""
    if proc.poll() is not None:
        return True
    killed = False
    try:
        if WINDOWS:
            kw: dict[str, Any] = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "timeout": 20,
                "creationflags": CREATE_NO_WINDOW,
            }
            rc = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], **kw).returncode
            killed = rc == 0
            if not killed:
                proc.kill()
        else:
            os.killpg(os.getpgid(proc.pid), 9)
            killed = True
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=10)
        return True
    except Exception:
        return killed


def _opencode_desktop_paths() -> list[Path]:
    """Return known platform locations for OpenCode Desktop and standalone CLI binaries."""
    paths: list[Path] = []
    if WINDOWS:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            paths.append(Path(local_app_data) / "Programs" / "ai.opencode.desktop" / "opencode-cli.exe")
    if sys.platform == "darwin":
        paths.append(Path("/Applications/OpenCode.app/Contents/MacOS/opencode-cli"))
    paths.append(Path.home() / ".opencode" / "bin" / ("opencode.exe" if WINDOWS else "opencode"))
    return paths


def _resolve_opencode_shim(path: Path) -> Path | None:
    """Resolve a Windows OpenCode shim script (.cmd/.bat/.ps1) to its native executable."""
    if not WINDOWS or path.suffix.lower() not in (".cmd", ".bat", ".ps1"):
        return None
    candidates = (
        path.parent / "node_modules" / "opencode-ai" / "bin" / "opencode.exe",
        path.parent / "node_modules" / "opencode-ai" / "node_modules" / "opencode-windows-x64" / "bin" / "opencode.exe",
    )
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _opencode_version_tuple(exe: Path) -> tuple[int, int, int]:
    """Probe and mtime-cache an OpenCode executable's semantic version tuple."""
    try:
        mtime = exe.stat().st_mtime
    except OSError:
        return (0, 0, 0)
    cache_key = (str(exe), mtime)
    cached = _OPENCODE_VERSION_CACHE.get(cache_key)
    if cached is not None:
        return cached
    ver = (0, 0, 0)
    try:
        kw: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "timeout": 5,
        }
        if WINDOWS:
            kw["creationflags"] = CREATE_NO_WINDOW
        proc = subprocess.run([str(exe), "--version"], **kw)
        combined = (
            proc.stdout.decode("utf-8", errors="replace")
            + "\n"
            + proc.stderr.decode("utf-8", errors="replace")
        )
        match = _OPENCODE_VERSION_RE.search(combined)
        if match:
            ver = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except (OSError, subprocess.SubprocessError):
        ver = (0, 0, 0)
    _OPENCODE_VERSION_CACHE[cache_key] = ver
    return ver


def _resolve_opencode_candidates() -> list[Path]:
    """Collect unique OpenCode executables sorted descending by version."""
    raw_candidates: list[Path] = list(_opencode_desktop_paths())
    for name in ("opencode-cli", "opencode"):
        found = shutil.which(name)
        if not found:
            continue
        p = Path(found)
        if name == "opencode" and WINDOWS and p.suffix.lower() in (".cmd", ".bat", ".ps1"):
            unwrapped = _resolve_opencode_shim(p)
            if unwrapped is None:
                continue
            p = unwrapped
        raw_candidates.append(p)

    unique: list[Path] = []
    seen: set[str] = set()
    for p in raw_candidates:
        try:
            if not p.is_file():
                continue
            real_key = os.path.normcase(os.path.realpath(str(p)))
        except OSError:
            continue
        if real_key in seen:
            continue
        seen.add(real_key)
        unique.append(p)

    if len(unique) > 1:
        unique.sort(key=_opencode_version_tuple, reverse=True)
    return unique


def _codex_desktop_paths() -> list[Path]:
    """Return known platform locations for Codex Desktop and standalone CLI binaries."""
    paths: list[Path] = []
    if WINDOWS:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            paths.append(Path(local_app_data) / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe")
    elif sys.platform == "darwin":
        paths.append(Path("/Applications/Codex.app/Contents/Resources/codex"))
    paths.append(
        Path.home() / ".codex" / "packages" / "standalone" / "current" / "bin" / ("codex.exe" if WINDOWS else "codex")
    )
    return paths


def resolve_cli_prefix(provider_id: str, override: str | None = None) -> list[str]:
    """Resolve a CLI executable into an argv prefix, bypassing Windows cmd.exe shims."""
    exe_map = {
        "codebuddy": "codebuddy",
        "opencode": "opencode",
        "gemini": "agy",
        "codex": "codex",
        "claude": "claude",
    }
    if provider_id == "opencode":
        if override:
            ov = Path(override)
            if not ov.is_file():
                raise ProviderError(f"CLI executable not found: {override}")
            if WINDOWS and ov.suffix.lower() in (".cmd", ".bat", ".ps1"):
                resolved = _resolve_opencode_shim(ov)
                if resolved is None:
                    raise ProviderError(f"Cannot safely launch Windows shim {ov} without native opencode.exe binary.")
                return [str(resolved)]
            return [str(ov)]
        candidates = _resolve_opencode_candidates()
        if not candidates:
            raise ProviderError("opencode is not on PATH.")
        return [str(candidates[0])]
    if override:
        ov = Path(override)
        if not ov.is_file():
            raise ProviderError(f"CLI executable not found: {override}")
        raw_exe = str(ov)
    else:
        name = exe_map.get(provider_id, provider_id)
        found = shutil.which(name)
        if not found and provider_id == "codex":
            for cand in _codex_desktop_paths():
                try:
                    if cand.is_file():
                        return [str(cand)]
                except OSError:
                    continue
        if not found:
            raise ProviderError(f"{name} is not on PATH.")
        raw_exe = found

    path = Path(raw_exe)
    if WINDOWS and path.suffix.lower() in (".cmd", ".bat", ".ps1"):
        pkg_map = {
            "codebuddy": ("@tencent-ai/codebuddy-code", "bin/codebuddy"),
            "codex": ("@openai/codex", "bin/codex.js"),
            "claude": ("@anthropic-ai/claude-code", "cli.js"),
        }
        if provider_id in pkg_map:
            pkg_name, rel_entry = pkg_map[provider_id]
            pkg_dir = path.parent / "node_modules" / Path(*pkg_name.split("/"))
            native = pkg_dir / "bin" / f"{provider_id}.exe"
            if provider_id != "codebuddy" and native.is_file():
                return [str(native)]
            entry = pkg_dir / Path(*rel_entry.split("/"))
            node = shutil.which("node")
            if node and entry.is_file():
                return [node, str(entry)]
        # Never fall back to cmd.exe for security and quoting correctness.
        raise ProviderError(f"Cannot safely launch Windows shim {path} without Node entry point.")
    return [str(path)]


def _mask_api_key(raw_key: str | None) -> tuple[bool, str | None]:
    if not raw_key:
        return False, None
    key = str(raw_key).strip()
    if not key:
        return False, None
    return True, key[-4:] if len(key) >= 4 else "****"


def _validate_base_url(raw: str | None) -> str:
    url = (raw or "").strip().rstrip("/")
    if not url:
        raise ProviderError("base_url is required for API providers.")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ProviderError("base_url must be a valid http:// or https:// URL.")
    return url


def _gemini_trusted_workspaces() -> list[str]:
    settings_path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        vals = data.get("trustedWorkspaces") or []
        return [str(v) for v in vals if isinstance(v, str)]
    except (OSError, ValueError):
        return []


def gemini_owner(path: Path) -> str | None:
    """Return outermost trusted workspace or git repository containing path, matching gemini.md."""
    p = Path(path).resolve()
    owners: list[Path] = []
    for raw in _gemini_trusted_workspaces():
        try:
            tp = Path(raw).resolve()
            if p == tp or tp in p.parents:
                owners.append(tp)
        except Exception:
            continue
    for parent in (p, *p.parents):
        if (parent / ".git").exists():
            owners.append(parent)
    if not owners:
        return None
    return str(min(owners, key=lambda x: len(x.parts))).replace("\\", "/")


def build_codebuddy_args(
    *,
    read_only: bool,
    settings_path: Path,
    model: str | None = None,
    effort: str | None = None,
    session_id: str | None = None,
    include_partial: bool = True,
) -> list[str]:
    """Build verified CodeBuddy CLI arguments with defense-in-depth read-only isolation."""
    args = ["-p", "--output-format", "stream-json", "--verbose"]
    if include_partial:
        args.append("--include-partial-messages")
    if model:
        args += ["--model", model]
    if effort:
        args += ["--effort", effort]
    if session_id:
        args += ["--resume", session_id]
    if read_only:
        args += [
            "--tools", CODEBUDDY_READONLY_TOOLS,
            "--disallowedTools", CODEBUDDY_DISALLOWED_TOOLS,
            "--strict-mcp-config",
            "--setting-sources", "",
            "--permission-mode", "dontAsk",
            "--settings", str(settings_path),
        ]
    else:
        args += [
            "--strict-mcp-config",
            "--setting-sources", "",
            "--permission-mode", "acceptEdits",
            "--settings", str(settings_path),
        ]
    return args


def _iter_valid_attachment_paths(attachments: list[dict[str, Any]] | None) -> list[tuple[Path, str | None]]:
    out: list[tuple[Path, str | None]] = []
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        raw_path = att.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
            continue
        p = Path(raw_path.strip())
        try:
            if p.is_symlink() or not p.is_file():
                continue
            size = p.stat(follow_symlinks=False).st_size
            if size <= 0 or size > MAX_ATTACHMENT_FILE_BYTES:
                continue
            resolved = p.resolve()
        except OSError:
            continue
        raw_mime = str(att.get("mime_type") or "").strip().lower()
        out.append((resolved, raw_mime or None))
    return out


def _iter_valid_image_attachments(attachments: list[dict[str, Any]] | None) -> list[tuple[Path, str]]:
    out: list[tuple[Path, str]] = []
    for resolved, raw_mime in _iter_valid_attachment_paths(attachments):
        mime = raw_mime if (raw_mime in ALLOWED_IMAGE_MIME_VALUES) else SUPPORTED_IMAGE_MIMES.get(resolved.suffix.lower())
        if not mime:
            continue
        try:
            if resolved.stat(follow_symlinks=False).st_size > MAX_IMAGE_ATTACHMENT_BYTES:
                continue
        except OSError:
            continue
        out.append((resolved, mime))
    return out


def _encode_image_attachments(attachments: list[dict[str, Any]] | None) -> list[tuple[str, str]]:
    encoded: list[tuple[str, str]] = []
    for resolved, mime in _iter_valid_image_attachments(attachments):
        try:
            raw = resolved.read_bytes()
        except OSError:
            continue
        if not raw or len(raw) > MAX_IMAGE_ATTACHMENT_BYTES:
            continue
        encoded.append((mime, base64.b64encode(raw).decode("ascii")))
    return encoded


def _attachment_parent_dirs(attachments: list[dict[str, Any]] | None) -> list[Path]:
    dirs: list[Path] = []
    seen: set[str] = set()
    for resolved, _mime in _iter_valid_attachment_paths(attachments):
        parent = resolved.parent
        key = os.path.normcase(str(parent))
        if key not in seen:
            seen.add(key)
            dirs.append(parent)
    return dirs


def write_codebuddy_settings(
    path: Path,
    *,
    read_only: bool,
    workspace: Path | None = None,
    dangerous_command_guard: bool = False,
) -> Path:
    """Write per-round CodeBuddy settings file enforcing deny rules and disabling hooks."""
    if read_only:
        payload = CODEBUDDY_READONLY_SETTINGS
    else:
        allow: list[str] = ["Read", "Glob", "Grep", "Edit", "Write"]
        if workspace:
            ws = str(workspace.resolve()).replace("\\", "/")
            allow += [f"Read({ws}/**)", f"Edit({ws}/**)", f"Write({ws}/**)"]
        deny = ["EnterWorktree(*)", "LeaveWorktree(*)"]
        if dangerous_command_guard:
            deny.extend(DANGEROUS_COMMAND_DENY_RULES)
        payload = {
            "permissions": {
                "allow": allow,
                "deny": deny,
            },
            "disableAllHooks": True,
        }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def parse_codebuddy_event(
    event: dict[str, Any],
    state: dict[str, Any],
    on_delta: Callable[[str, str], None] | None = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    """Parse one CodeBuddy stream-json event line into state and live callbacks."""
    etype = event.get("type")
    subtype = event.get("subtype")

    if etype == "system" and subtype == "init":
        if event.get("session_id"):
            state["session_id"] = event["session_id"]
        if event.get("model"):
            state["model"] = event["model"]
        return

    if etype == "stream_event":
        inner = event.get("event") if isinstance(event.get("event"), dict) else event
        delta = inner.get("delta") if isinstance(inner.get("delta"), dict) else {}
        dtype = delta.get("type")
        if dtype == "text_delta" and delta.get("text"):
            chunk = str(delta["text"])
            state["saw_stream_text"] = True
            state["text_chunks"].append(chunk)
            if on_delta:
                on_delta("text", chunk)
        elif dtype == "thinking_delta" and delta.get("thinking"):
            chunk = str(delta["thinking"])
            state["saw_stream_thinking"] = True
            if on_delta:
                on_delta("thinking", chunk)
        return

    if etype == "assistant":
        msg = event.get("message") if isinstance(event.get("message"), dict) else {}
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "thinking" and block.get("thinking"):
                if not state.get("saw_stream_thinking") and on_delta:
                    on_delta("thinking", str(block["thinking"]))
            elif btype == "text" and block.get("text"):
                text = str(block["text"])
                if not state.get("saw_stream_text"):
                    state["text_chunks"].append(text)
                    if on_delta:
                        on_delta("text", text)
            elif btype == "tool_use":
                tname = str(block.get("name") or "tool")
                tinput = block.get("input") if isinstance(block.get("input"), dict) else {}
                target = (
                    tinput.get("file_path")
                    or tinput.get("path")
                    or tinput.get("pattern")
                    or tinput.get("command")
                    or tinput.get("query")
                    or ""
                )
                step = {
                    "id": block.get("id"),
                    "tool": tname,
                    "kind": _tool_kind(tname),
                    "text": str(target)[:240] or tname,
                    "state": "ok",
                }
                state["steps"].append(step)
                if on_step:
                    on_step(step)
        return

    if etype == "system" and subtype == "usage_update":
        meta = event.get("_meta") if isinstance(event.get("_meta"), dict) else {}
        ctx_used = meta.get("codebuddy.ai/contextUsed")
        cost_meta = meta.get("codebuddy.ai/sessionCost") if isinstance(meta.get("codebuddy.ai/sessionCost"), dict) else {}
        total = cost_meta.get("total") if isinstance(cost_meta.get("total"), dict) else {}
        usage_inner = total.get("usage") if isinstance(total.get("usage"), dict) else {}
        usage: dict[str, Any] = dict(state.get("usage") or {})
        if ctx_used is not None:
            usage["context_used"] = ctx_used
        if total.get("credits") is not None:
            usage["credits"] = total["credits"]
        if usage_inner.get("inputTokens") is not None:
            usage["input_tokens"] = usage_inner["inputTokens"]
        if usage_inner.get("outputTokens") is not None:
            usage["output_tokens"] = usage_inner["outputTokens"]
        state["usage"] = usage
        if on_usage and usage:
            on_usage(dict(usage))
        return

    if etype == "result":
        if event.get("session_id"):
            state["session_id"] = event["session_id"]
        if event.get("duration_ms") is not None:
            state["duration_ms"] = event["duration_ms"]
        if isinstance(event.get("result"), str):
            state["result_text"] = event["result"]
        if event.get("is_error") or event.get("subtype") == "error":
            state["error"] = str(event.get("result") or event.get("error") or "CodeBuddy returned an error")
        usage = dict(state.get("usage") or {})
        raw_usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
        for src_k, dst_k in (
            ("input_tokens", "input_tokens"),
            ("inputTokens", "input_tokens"),
            ("output_tokens", "output_tokens"),
            ("outputTokens", "output_tokens"),
            ("cache_read_input_tokens", "cache_read_tokens"),
        ):
            if raw_usage.get(src_k) is not None:
                usage[dst_k] = raw_usage[src_k]
        model_usage = event.get("modelUsage") if isinstance(event.get("modelUsage"), dict) else {}
        if model_usage:
            first_model, mu = next(iter(model_usage.items()))
            if first_model and not state.get("model"):
                state["model"] = first_model
            if isinstance(mu, dict):
                if mu.get("contextWindow") is not None:
                    usage["context_window"] = mu["contextWindow"]
                if mu.get("maxOutputTokens") is not None:
                    usage["max_output_tokens"] = mu["maxOutputTokens"]
        state["usage"] = usage
        if on_usage and usage:
            on_usage(dict(usage))


def _tool_kind(tool_name: str) -> str:
    low = (tool_name or "").lower()
    if any(k in low for k in ("read", "glob", "grep", "list", "search")):
        return "read"
    if any(k in low for k in ("write", "edit", "patch", "notebook")):
        return "write"
    if any(k in low for k in ("bash", "shell", "powershell", "command", "exec")):
        return "cmd"
    if any(k in low for k in ("web", "fetch", "url")):
        return "web"
    return "tool"


def _confine_path(workspace: Path, rel_path: str) -> Path:
    root = workspace.resolve()
    raw = (rel_path or "").strip().replace("\\", "/")
    if "\x00" in raw:
        raise ProviderError("Invalid path.")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ProviderError("Absolute paths are not allowed.")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ProviderError("Path traversal is not allowed.")
    cur = root
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            target = cur.resolve()
            try:
                target.relative_to(root)
            except ValueError as exc:
                raise ProviderError("Symlink escapes workspace.") from exc
    resolved = cur.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ProviderError("Path escapes workspace.") from exc
    return resolved


def execute_readonly_workspace_tool(workspace: Path | None, name: str, args: dict[str, Any]) -> str:
    """Execute one strictly confined read-only workspace tool for API providers."""
    if not workspace or not Path(workspace).is_dir():
        return json.dumps({"error": "No workspace attached to this room."})
    root = Path(workspace).resolve()
    try:
        if name == "list_dir":
            target = _confine_path(root, str(args.get("path") or ""))
            if not target.is_dir():
                return json.dumps({"error": "Not a directory."})
            entries = []
            for entry in sorted(os.scandir(target), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower())):
                if entry.name in SKIP_DIRS:
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                item: dict[str, Any] = {"name": entry.name, "kind": "dir" if is_dir else "file"}
                if not is_dir:
                    try:
                        item["size"] = entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
                entries.append(item)
                if len(entries) >= 200:
                    break
            return json.dumps({"path": str(target.relative_to(root)).replace("\\", "/") if target != root else "", "entries": entries})

        if name == "read_file":
            rel = str(args.get("path") or "")
            target = _confine_path(root, rel)
            if not target.is_file():
                return json.dumps({"error": f"File not found: {rel}"})
            text = target.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
            start = max(1, int(args.get("start_line") or 1))
            end = int(args.get("end_line") or len(lines))
            slice_lines = lines[start - 1 : min(end, len(lines))]
            content = "\n".join(slice_lines)
            truncated = len(content) > MAX_FILE_READ_CHARS
            if truncated:
                content = content[:MAX_FILE_READ_CHARS] + "\n[...truncated...]"
            return json.dumps({
                "path": str(target.relative_to(root)).replace("\\", "/"),
                "start_line": start,
                "end_line": min(end, len(lines)),
                "total_lines": len(lines),
                "truncated": truncated,
                "content": content,
            })

        if name == "search_text":
            query = str(args.get("query") or "").strip()
            if not query:
                return json.dumps({"error": "query is required."})
            qlow = query.lower()
            base = _confine_path(root, str(args.get("path") or ""))
            if not base.is_dir():
                return json.dumps({"error": "Search path is not a directory."})
            hits = []
            for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
                for fname in sorted(filenames):
                    full = Path(dirpath) / fname
                    if full.is_symlink():
                        try:
                            full.resolve().relative_to(root)
                        except ValueError:
                            continue
                    try:
                        if full.stat().st_size > 512_000:
                            continue
                        raw = full.read_bytes()
                        if b"\x00" in raw:
                            continue
                        text = raw.decode("utf-8", errors="replace")
                    except OSError:
                        continue
                    rel = str(full.relative_to(root)).replace("\\", "/")
                    for lineno, line in enumerate(text.splitlines(), 1):
                        if qlow in line.lower():
                            hits.append({"path": rel, "line": lineno, "text": line[:240]})
                            if len(hits) >= MAX_SEARCH_HITS:
                                return json.dumps({"query": query, "hits": hits, "truncated": True})
            return json.dumps({"query": query, "hits": hits, "truncated": False})

        return json.dumps({"error": f"Unknown tool: {name}"})
    except ProviderError as exc:
        return json.dumps({"error": str(exc)})
    except Exception as exc:
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})


def _openai_tools_payload() -> list[dict[str, Any]]:
    return [{"type": "function", "function": schema} for schema in READONLY_TOOL_SCHEMAS]


def _anthropic_tools_payload() -> list[dict[str, Any]]:
    return [
        {"name": s["name"], "description": s["description"], "input_schema": s["parameters"]}
        for s in READONLY_TOOL_SCHEMAS
    ]


def infer_model_family(driver_id: str, model: str | None) -> str:
    """Infer canonical model family slug from model name, falling back to driver_id."""
    m = (model or "").strip().lower()
    if m:
        if "deepseek" in m:
            return "deepseek"
        if "glm" in m:
            return "glm"
        if "kimi" in m or "moonshot" in m:
            return "kimi"
        if "minimax" in m:
            return "minimax"
        if any(tok in m for tok in ("gemini", "neon", "helium", "carbon", "hydrogen")):
            return "gemini"
        if "hy4" in m or "hy3" in m or "hunyuan" in m or m.startswith("hy"):
            return "hunyuan"
        if "qwen" in m:
            return "qwen"
        if "step" in m:
            return "stepfun"
        if "mimo" in m:
            return "xiaomi"
        if "grok" in m:
            return "xai"
        if "nemotron" in m:
            return "nvidia"
        if "gemma" in m:
            return "gemini"
        if "llama" in m:
            return "meta"
        if "mistral" in m:
            return "mistral"
        if any(tok in m for tok in ("claude", "opus", "sonnet", "haiku")):
            return "claude"
        if "gpt" in m or "codex" in m or _OPENAI_O_SERIES_RE.search(m):
            return "openai"
    d = (driver_id or "").strip().lower()
    if d in ("gemini", "agy", "antigravity"):
        return "gemini"
    if d == "codex":
        return "openai"
    if d == "claude":
        return "claude"
    return d


def _normalize_agy_configured_model(configured: str, model_ids: list[str]) -> str | None:
    """Match Antigravity settings.json model value against discovered model IDs."""
    raw = (configured or "").strip()
    if not raw or not model_ids:
        return None
    if raw in model_ids:
        return raw
    slug = "-".join(part for part in re.split(r"[ ()]+", raw.lower()) if part)
    return slug if slug in model_ids else None


def _parse_agy_models(text: str) -> tuple[list[str], dict[str, str]]:
    """Parse `agy models` stdout into ordered model IDs and optional display labels."""
    ids: list[str] = []
    labels: dict[str, str] = {}
    seen: set[str] = set()
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("Fetching", "Available", "Listing")):
            continue
        parts = re.split(r"\s+", line, maxsplit=1)
        model_id = parts[0].strip()
        label = parts[1].strip() if len(parts) > 1 else ""
        if not model_id or model_id == "default" or not _AGY_MODEL_ID_RE.match(model_id):
            continue
        if model_id not in seen:
            seen.add(model_id)
            ids.append(model_id)
        if label:
            labels[model_id] = label
    return ids, labels


def _is_agy_signed_out_message(message: str) -> bool:
    lower = (message or "").lower()
    transient = (
        "timed out",
        "timeout",
        "connection ",
        "unreachable",
        "network",
        "dns",
        "temporary",
        "service unavailable",
        "could not sign in",
        "failed to sign in",
        "unable to sign in",
    )
    if any(needle in lower for needle in transient):
        return False
    signed_out = (
        "not signed in",
        "not logged in",
        "please sign in",
        "sign in first",
        "sign in by",
        "must sign in",
        "need to sign in",
        "login required",
        "authentication required",
        "unauthenticated",
    )
    return any(needle in lower for needle in signed_out)


def _parse_agy_usage(stdout_bytes: bytes | str) -> dict[str, Any]:
    """Parse `agy usage --json` stdout into normalized quota payload."""
    text = stdout_bytes.decode("utf-8", errors="replace") if isinstance(stdout_bytes, (bytes, bytearray)) else str(stdout_bytes)
    try:
        report = json.loads(text)
        groups = report["command"]["data"]["groups"]
        if not isinstance(groups, list):
            raise ValueError("groups is not a list")
    except (ValueError, KeyError, TypeError):
        return {
            "status": "error",
            "plan": None,
            "windows": [],
            "error": "Unrecognized Antigravity usage output.",
        }

    window_minutes = {"5h": 300, "weekly": 10080}
    windows: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        name = str(group.get("name") or "")
        for suffix in (" Models", " models"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        model = name or None
        start_idx = len(windows)
        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict) or bucket.get("disabled"):
                continue
            frac = bucket.get("remaining_fraction")
            if not isinstance(frac, (int, float)) or isinstance(frac, bool):
                continue
            resets_at = bucket.get("reset_time")
            resets_str = resets_at if isinstance(resets_at, str) and resets_at.strip() else None
            windows.append({
                "minutes": window_minutes.get(bucket.get("window")),
                "model": model,
                "remaining_percent": round(max(0.0, min(100.0, float(frac) * 100.0)), 2),
                "resets_at": resets_str,
            })
        windows[start_idx:] = sorted(
            windows[start_idx:],
            key=lambda w: (w["minutes"] is None, w["minutes"] or 0),
        )
    if not windows:
        return {
            "status": "error",
            "plan": None,
            "windows": [],
            "error": "Antigravity reported no usage limits.",
        }
    return {"status": "ok", "plan": None, "windows": windows, "error": None}


def _epoch_to_iso_utc(seconds: Any) -> str | None:
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return None
    try:
        dt = datetime.fromtimestamp(float(seconds), tz=timezone.utc)
        return dt.isoformat().replace("+00:00", "Z")
    except (OSError, OverflowError, ValueError):
        return None


def _codex_plan_label(plan: Any) -> str | None:
    if not isinstance(plan, str) or not plan.strip():
        return None
    raw = plan.strip()
    mapped = {"prolite": "Pro 100", "pro": "Pro 200", "promax": "Pro 500"}
    return mapped.get(raw.lower(), raw.replace("_", " ").replace("-", " ").title())


def _parse_codex_models(result: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
    """Parse Codex `model/list` RPC result into ordered model IDs and labels."""
    if not isinstance(result, dict):
        return [], {}
    items = result.get("data")
    if not isinstance(items, list):
        items = result.get("models")
    if not isinstance(items, list):
        return [], {}
    ids: list[str] = []
    labels: dict[str, str] = {}
    seen: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict) or entry.get("hidden") is True:
            continue
        raw_id = entry.get("id") or entry.get("model")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        model_id = raw_id.strip()
        if model_id not in seen:
            seen.add(model_id)
            ids.append(model_id)
        raw_label = entry.get("displayName") or entry.get("name")
        if isinstance(raw_label, str) and raw_label.strip():
            labels[model_id] = raw_label.strip()
    return ids, labels


def _parse_codex_model_efforts(result: dict[str, Any]) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Parse Codex `model/list` RPC result into per-model supported and default reasoning efforts."""
    if not isinstance(result, dict):
        return {}, {}
    items = result.get("data")
    if not isinstance(items, list):
        items = result.get("models")
    if not isinstance(items, list):
        return {}, {}
    efforts_map: dict[str, list[str]] = {}
    defaults_map: dict[str, str] = {}
    for entry in items:
        if not isinstance(entry, dict) or entry.get("hidden") is True:
            continue
        raw_id = entry.get("id") or entry.get("model")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        model_id = raw_id.strip()
        raw_efforts = entry.get("supportedReasoningEfforts")
        if isinstance(raw_efforts, list):
            efforts: list[str] = []
            seen: set[str] = set()
            for item in raw_efforts:
                if not isinstance(item, dict):
                    continue
                val = item.get("reasoningEffort")
                if not isinstance(val, str) or not val.strip():
                    val = item.get("effort")
                if not isinstance(val, str) or not val.strip():
                    continue
                norm = val.strip().lower()
                if norm not in seen:
                    seen.add(norm)
                    efforts.append(norm)
            if efforts:
                efforts_map[model_id] = efforts
        raw_default = entry.get("defaultReasoningEffort")
        if isinstance(raw_default, str) and raw_default.strip():
            defaults_map[model_id] = raw_default.strip().lower()
    return efforts_map, defaults_map


def _parse_codex_rate_limits(result: dict[str, Any]) -> dict[str, Any]:
    """Parse Codex `account/rateLimits/read` RPC result into normalized quota payload."""
    if not isinstance(result, dict) or not isinstance(result.get("rateLimits"), dict):
        return {
            "status": "error",
            "plan": None,
            "windows": [],
            "error": "Unrecognized Codex rate limits output.",
        }
    main = result["rateLimits"]
    main_limit_id = main.get("limitId")
    windows: list[dict[str, Any]] = []

    def append_bucket(bucket: dict[str, Any], model: str | None) -> None:
        for key in ("primary", "secondary"):
            win = bucket.get(key)
            if not isinstance(win, dict):
                continue
            used = win.get("usedPercent")
            if not isinstance(used, (int, float)) or isinstance(used, bool):
                continue
            dur = win.get("windowDurationMins")
            minutes = int(dur) if isinstance(dur, int) and not isinstance(dur, bool) else None
            windows.append({
                "minutes": minutes,
                "model": model,
                "remaining_percent": round(max(0.0, min(100.0, 100.0 - float(used))), 2),
                "resets_at": _epoch_to_iso_utc(win.get("resetsAt")),
            })

    append_bucket(main, None)
    by_id = result.get("rateLimitsByLimitId")
    if isinstance(by_id, dict):
        for limit_id in sorted(by_id):
            bucket = by_id[limit_id]
            if not isinstance(bucket, dict) or (main_limit_id is not None and limit_id == main_limit_id):
                continue
            model_name = bucket.get("limitName")
            label = model_name.strip() if isinstance(model_name, str) and model_name.strip() else str(limit_id)
            append_bucket(bucket, label)

    return {
        "status": "ok",
        "plan": _codex_plan_label(main.get("planType")),
        "windows": windows,
        "error": None,
    }


def _parse_claude_models(result: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
    """Parse Claude Code `list_models` control response into ordered model IDs and labels."""
    if not isinstance(result, dict):
        return [], {}
    items = result.get("models")
    if not isinstance(items, list):
        return [], {}
    ids: list[str] = []
    labels: dict[str, str] = {}
    seen: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            continue
        raw_val = entry.get("value")
        if not isinstance(raw_val, str) or not raw_val.strip():
            continue
        model_id = raw_val.strip()
        if model_id == "default":
            continue
        if model_id not in seen:
            seen.add(model_id)
            ids.append(model_id)
        raw_label = entry.get("displayName")
        if isinstance(raw_label, str) and raw_label.strip():
            labels[model_id] = raw_label.strip()
    return ids, labels


def _no_color_env() -> dict[str, str]:
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    return env


def _spawn_json_line_reader(proc: subprocess.Popen) -> queue.Queue[dict[str, Any] | None]:
    """Read JSON lines from proc.stdout on a daemon thread so pipe reads never block past deadlines."""
    q: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def reader() -> None:
        try:
            stdout = proc.stdout
            if stdout is None:
                return
            for raw_line in iter(stdout.readline, b""):
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    q.put(obj)
        except Exception:
            pass
        finally:
            q.put(None)

    threading.Thread(target=reader, daemon=True).start()
    return q


def _recv_until(
    q: queue.Queue[dict[str, Any] | None],
    deadline: float,
    predicate: Callable[[dict[str, Any]], bool],
) -> dict[str, Any] | None:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            item = q.get(timeout=remaining)
        except queue.Empty:
            return None
        if item is None:
            return None
        if predicate(item):
            return item


def _send_json_line(proc: subprocess.Popen, payload: dict[str, Any]) -> bool:
    if proc.stdin is None:
        return False
    try:
        proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        proc.stdin.flush()
        return True
    except (OSError, ValueError):
        return False


def _parse_codebuddy_help_models(stdout: str) -> list[str]:
    """Parse supported model IDs from `codebuddy --help` output."""
    text = str(stdout or "")
    match = _CODEBUDDY_MODELS_RE.search(text)
    if not match:
        return []
    ids: list[str] = []
    seen: set[str] = set()
    for token in match.group(1).split(","):
        model_id = "".join(token.split())
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        ids.append(model_id)
    return ids


def _discover_codebuddy_models(prefix: list[str]) -> dict[str, Any]:
    """Discover CodeBuddy CLI models from `--help` and configured default model."""
    empty: dict[str, Any] = {"models": [], "model_labels": {}, "configured_model": None}
    try:
        kw: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "timeout": _DISCOVERY_TIMEOUT,
            "env": _no_color_env(),
        }
        if WINDOWS:
            kw["creationflags"] = CREATE_NO_WINDOW
        out = subprocess.run(prefix + ["--help"], **kw)
    except (OSError, subprocess.SubprocessError):
        return empty
    stdout_text = out.stdout.decode("utf-8", errors="replace")
    raw_text = (
        stdout_text
        if stdout_text.strip()
        else stdout_text + "\n" + out.stderr.decode("utf-8", errors="replace")
    )
    ids = _parse_codebuddy_help_models(raw_text)
    configured: str | None = None
    settings_path = Path.home() / ".codebuddy" / "settings.json"
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        raw_model = settings.get("model") if isinstance(settings, dict) else None
        if isinstance(raw_model, str) and raw_model.strip():
            configured = raw_model.strip()
    except (OSError, ValueError):
        pass
    return {"models": ids, "model_labels": {}, "configured_model": configured}


_OPENCODE_TOKEN_MAP: dict[str, str] = {
    "gpt": "GPT",
    "glm": "GLM",
    "step": "Step",
    "claude": "Claude",
    "gemini": "Gemini",
    "deepseek": "DeepSeek",
    "kimi": "Kimi",
    "minimax": "MiniMax",
    "qwen": "Qwen",
    "mimo": "MiMo",
    "hunyuan": "Hunyuan",
    "grok": "Grok",
    "nemotron": "Nemotron",
    "gemma": "Gemma",
    "llama": "Llama",
    "mistral": "Mistral",
    "openai": "OpenAI",
    "codex": "Codex",
    "vl": "VL",
    "it": "IT",
    "fp8": "FP8",
    "bf16": "BF16",
    "api": "API",
    "ai": "AI",
    "r1": "R1",
    "r2": "R2",
    "hy3": "HY3",
    "hy4": "HY4",
    "o1": "o1",
    "o3": "o3",
    "o4": "o4",
}
_OPENCODE_AUTH_KEYWORD_RE = re.compile(r"\b(?:stored|environment|oauth|api)\b", re.IGNORECASE)
_OPENCODE_AUTH_SKIP_NAMES = frozenset(
    {"provider", "providers", "credentials", "credential", "status", "type", "source", "none", "env", "api", "oauth", "stored", "environment"}
)


def _format_opencode_model_label(model_id: str) -> str:
    """Format an OpenCode `provider/model` ID into a clean display label without effort suffixes."""
    if "/" not in model_id:
        return model_id
    ns, bare = model_id.split("/", 1)
    ns_low = ns.lower()
    bare_low = bare.lower()
    channel_map = {
        "opencode-go": "Go",
        "opencode": "Free" if bare_low.endswith("-free") else "OpenCode",
        "google": "Google",
        "deepseek": "DeepSeek",
        "anthropic": "Anthropic",
        "openai": "OpenAI",
    }
    tag = channel_map.get(ns_low, ns)
    if tag == "Free" and bare_low.endswith("-free"):
        bare = bare[:-5]

    raw_tokens = [tok for tok in re.split(r"[-_]+", bare) if tok]
    if not raw_tokens:
        return f"{model_id} ({tag})"

    def _fmt_token(tok: str) -> str:
        low = tok.lower()
        if low in _OPENCODE_TOKEN_MAP:
            return _OPENCODE_TOKEN_MAP[low]
        if re.match(r"^\d+(\.\d+)?[bkm]$", low):
            return tok.upper()
        if re.match(r"^v\d+(\.\d+)?$", low):
            return "V" + tok[1:]
        if re.match(r"^qwen\d", low):
            return "Qwen" + tok[4:]
        if re.match(r"^minimax\d", low):
            return "MiniMax" + tok[7:]
        if re.match(r"^[km]\d+(\.\d+)?$", low):
            return tok[0].upper() + tok[1:]
        if re.match(r"^a\d+b$", low):
            return tok.upper()
        if tok.isdigit() or re.match(r"^\d+(\.\d+)+$", tok):
            return tok
        if any(ch.isupper() for ch in tok):
            return tok
        return tok.capitalize()

    fmt_tokens = [_fmt_token(tok) for tok in raw_tokens]
    if raw_tokens[0].lower() in ("gpt", "glm", "step") and len(fmt_tokens) > 1 and fmt_tokens[1][:1].isdigit():
        head = f"{fmt_tokens[0]}-{fmt_tokens[1]}"
        pretty = " ".join([head, *fmt_tokens[2:]])
    else:
        pretty = " ".join(fmt_tokens)
    return f"{pretty} ({tag})"


def _parse_opencode_models(stdout: str) -> tuple[list[str], dict[str, str]]:
    """Parse `opencode models` stdout into deduplicated model IDs and formatted labels."""
    clean = _ANSI_ESCAPE_RE.sub("", stdout or "")
    ids: list[str] = []
    labels: dict[str, str] = {}
    seen: set[str] = set()
    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        token = line.split()[0]
        if not _OPENCODE_MODEL_ID_RE.match(token):
            continue
        if token in seen:
            continue
        seen.add(token)
        ids.append(token)
        labels[token] = _format_opencode_model_label(token)
    return ids, labels


def _parse_opencode_auth_list(stdout: str) -> tuple[bool, list[str]]:
    """Parse `opencode auth list` stdout into (has_auth, provider_names)."""
    clean = _ANSI_ESCAPE_RE.sub("", stdout or "")
    providers: list[str] = []
    seen: set[str] = set()
    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line[0] in "┌└├┐┘┤─━":
            continue
        if line.startswith("│"):
            line = line.lstrip("│").strip()
            if not line:
                continue
        if line[0] in "●◆○•*":
            line = line.lstrip("●◆○•* \t").strip()
            if not line:
                continue
        if re.match(r"^[-=─━\s]+$", line):
            continue
        low = line.lower()
        if low.startswith(("error:", "no credentials", "no providers", "no auth")):
            continue
        if re.match(r"^provider\b", low):
            continue
        if re.match(r"^\d+\s+(?:credential|credentials|provider|providers)\b", low):
            continue
        cols = re.split(r"\s{2,}", line)
        if not (_OPENCODE_AUTH_KEYWORD_RE.search(low) or len(cols) >= 2):
            continue
        name = (cols[0] if len(cols) >= 2 else line.split()[0]).strip()
        if not name or name.isdigit() or name.lower() in _OPENCODE_AUTH_SKIP_NAMES:
            continue
        if name not in seen:
            seen.add(name)
            providers.append(name)
    return (len(providers) > 0), providers


def _discover_opencode_models(prefix: list[str]) -> dict[str, Any]:
    """Discover OpenCode CLI models via `opencode models`."""
    empty: dict[str, Any] = {
        "models": [],
        "model_labels": {},
        "configured_model": None,
        "error": None,
    }
    try:
        kw: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "timeout": _DISCOVERY_TIMEOUT,
            "env": _no_color_env(),
        }
        if WINDOWS:
            kw["creationflags"] = CREATE_NO_WINDOW
        out = subprocess.run(prefix + ["models"], **kw)
    except (OSError, subprocess.SubprocessError) as exc:
        empty["error"] = str(exc)[:200]
        return empty
    stdout_text = out.stdout.decode("utf-8", errors="replace")
    stderr_text = out.stderr.decode("utf-8", errors="replace")
    err: str | None = None
    if out.returncode != 0:
        raw_err = _ANSI_ESCAPE_RE.sub("", (stderr_text.strip() or stdout_text.strip()))
        if "has no session table" in raw_err.lower():
            err = "OpenCode CLI version is older than local opencode.db; upgrade opencode CLI or install OpenCode Desktop"
        else:
            err = raw_err[:200] or f"opencode models exited {out.returncode}"
    ids, labels = _parse_opencode_models(stdout_text)
    return {
        "models": ids,
        "model_labels": labels,
        "configured_model": None,
        "error": err,
    }


def _discover_agy_models(prefix: list[str]) -> dict[str, Any]:
    """Discover Antigravity CLI models and configured default model."""
    empty: dict[str, Any] = {
        "models": [],
        "model_labels": {},
        "configured_model": None,
        "signed_out": False,
        "error": None,
    }
    try:
        kw: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "timeout": _DISCOVERY_TIMEOUT,
            "env": _no_color_env(),
        }
        if WINDOWS:
            kw["creationflags"] = CREATE_NO_WINDOW
        out = subprocess.run(prefix + ["models"], **kw)
    except (OSError, subprocess.SubprocessError) as exc:
        empty["error"] = str(exc)[:200]
        return empty
    if out.returncode != 0:
        err = out.stderr.decode("utf-8", errors="replace").strip()
        empty["signed_out"] = _is_agy_signed_out_message(err)
        empty["error"] = err[:200] or None
        return empty
    ids, labels = _parse_agy_models(out.stdout.decode("utf-8", errors="replace"))
    configured: str | None = None
    settings_path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        raw_model = settings.get("model") if isinstance(settings, dict) else None
        if isinstance(raw_model, str):
            configured = _normalize_agy_configured_model(raw_model, ids)
    except (OSError, ValueError):
        pass
    return {
        "models": ids,
        "model_labels": labels,
        "configured_model": configured,
        "signed_out": False,
        "error": None,
    }


def _codex_rpc(
    prefix: list[str],
    method: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float = _DISCOVERY_TIMEOUT,
) -> dict[str, Any] | None:
    """Execute one JSON-RPC request against a short-lived `codex app-server` subprocess."""
    deadline = time.monotonic() + max(0.5, float(timeout))
    kw: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "env": _no_color_env(),
    }
    if WINDOWS:
        kw["creationflags"] = CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True
    try:
        proc = subprocess.Popen(prefix + ["app-server"], **kw)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        q = _spawn_json_line_reader(proc)
        init_req = {
            "id": 1,
            "method": "initialize",
            "params": {
                "clientInfo": {"name": "council", "title": "Council", "version": "5.0.0"},
                "capabilities": {"experimentalApi": True},
            },
        }
        if not _send_json_line(proc, init_req):
            return None
        if _recv_until(q, deadline, lambda m: m.get("id") == 1) is None:
            return None
        if not _send_json_line(proc, {"method": "initialized"}):
            return None
        if not _send_json_line(proc, {"id": 2, "method": method, "params": params if params is not None else {}}):
            return None
        return _recv_until(q, deadline, lambda m: m.get("id") == 2)
    except Exception:
        return None
    finally:
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        kill_tree(proc)


def _discover_codex_models(prefix: list[str]) -> dict[str, Any]:
    """Discover Codex models via `model/list` RPC."""
    empty: dict[str, Any] = {
        "models": [],
        "model_labels": {},
        "model_efforts": {},
        "model_default_efforts": {},
        "configured_model": None,
    }
    resp = _codex_rpc(prefix, "model/list")
    if not isinstance(resp, dict) or not isinstance(resp.get("result"), dict):
        return empty
    ids, labels = _parse_codex_models(resp["result"])
    efforts_map, defaults_map = _parse_codex_model_efforts(resp["result"])
    return {
        "models": ids,
        "model_labels": labels,
        "model_efforts": efforts_map,
        "model_default_efforts": defaults_map,
        "configured_model": None,
    }


def _discover_claude_models(prefix: list[str]) -> dict[str, Any]:
    """Discover Claude Code models via stream-json `list_models` control request."""
    empty: dict[str, Any] = {"models": [], "model_labels": {}, "configured_model": None}
    deadline = time.monotonic() + _DISCOVERY_TIMEOUT
    cmd = prefix + ["--print", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
    kw: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "env": _no_color_env(),
    }
    if WINDOWS:
        kw["creationflags"] = CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kw)
    except (OSError, subprocess.SubprocessError):
        return empty
    try:
        q = _spawn_json_line_reader(proc)
        req = {
            "type": "control_request",
            "request_id": "council_models",
            "request": {"subtype": "list_models"},
        }
        if not _send_json_line(proc, req):
            return empty
        resp = _recv_until(
            q,
            deadline,
            lambda m: (
                m.get("type") == "control_response"
                and isinstance(m.get("response"), dict)
                and m["response"].get("request_id") == "council_models"
            ),
        )
        if not isinstance(resp, dict):
            return empty
        inner = resp.get("response") or {}
        if inner.get("subtype") != "success" or not isinstance(inner.get("response"), dict):
            return empty
        body = inner["response"]
        ids, labels = _parse_claude_models(body)
        configured: str | None = None
        for entry in body.get("models") or []:
            if isinstance(entry, dict) and entry.get("value") == "default":
                resolved = entry.get("resolvedModel")
                if isinstance(resolved, str) and resolved.strip():
                    configured = resolved.strip()
                break
        return {"models": ids, "model_labels": labels, "configured_model": configured}
    except Exception:
        return empty
    finally:
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        kill_tree(proc)


def _read_claude_account_info() -> tuple[bool, str | None, str | None]:
    """Read local Claude subscription tier and account label without spawning CLI."""
    home = Path.home()
    creds_path = home / ".claude" / ".credentials.json"
    cfg_path = home / ".claude.json"
    found_any = False
    tier: str | None = None
    account_label: str | None = None
    billing_type: str | None = None
    try:
        creds = json.loads(creds_path.read_text(encoding="utf-8"))
        if isinstance(creds, dict):
            found_any = True
            oauth = creds.get("claudeAiOauth")
            if isinstance(oauth, dict) and isinstance(oauth.get("rateLimitTier"), str):
                tier = oauth["rateLimitTier"].strip() or None
    except (OSError, ValueError):
        pass
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(cfg, dict):
            found_any = True
            acct = cfg.get("oauthAccount")
            if isinstance(acct, dict):
                for key in ("emailAddress", "displayName", "fullName"):
                    val = acct.get(key)
                    if isinstance(val, str) and val.strip():
                        account_label = val.strip()
                        break
                if not tier and isinstance(acct.get("organizationRateLimitTier"), str):
                    tier = acct["organizationRateLimitTier"].strip() or None
                if isinstance(acct.get("billingType"), str):
                    billing_type = acct["billingType"].strip() or None
    except (OSError, ValueError):
        pass

    plan: str | None = None
    t_low = (tier or "").lower()
    if t_low == "default_claude_max_20x" or "ultra" in t_low:
        plan = "Ultra"
    elif t_low == "default_claude_max_5x" or "max" in t_low:
        plan = "Max"
    elif "pro" in t_low:
        plan = "Pro"
    elif billing_type in ("stripe_subscription", "stripe_subscription_contracted"):
        plan = "Subscription"
    return found_any, plan, account_label


def _scrub_secret(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def _builtin_definitions() -> list[dict[str, Any]]:
    return [
        {
            "id": "codebuddy",
            "kind": "cli",
            "name": "CodeBuddy",
            "builtin": True,
            "default_hidden": False,
            "enabled": True,
            "default_model": "deepseek-v4-pro",
            "default_effort": "",
            "models": [],
            "capabilities": {
                "streaming": True,
                "read_fs": True,
                "write_fs": True,
                "shell": True,
                "strict_readonly": True,
                "worktree": True,
                "context_window": 1_000_000,
            },
        },
        {
            "id": "opencode",
            "kind": "cli",
            "name": "OpenCode",
            "builtin": True,
            "default_hidden": False,
            "enabled": True,
            "default_model": "",
            "default_effort": "",
            "models": [],
            "capabilities": {
                "streaming": True,
                "read_fs": True,
                "write_fs": True,
                "shell": True,
                "strict_readonly": True,
                "worktree": True,
                "context_window": None,
            },
        },
        {
            "id": "gemini",
            "kind": "cli",
            "name": "Google Antigravity",
            "builtin": True,
            "default_hidden": False,
            "enabled": True,
            "default_model": "",
            "default_effort": "",
            "models": [],
            "capabilities": {
                "streaming": True,
                "read_fs": True,
                "write_fs": True,
                "shell": False,
                "strict_readonly": True,
                "worktree": True,
                "context_window": None,
            },
        },
        {
            "id": "codex",
            "kind": "cli",
            "name": "OpenAI Codex (ChatGPT)",
            "builtin": True,
            "default_hidden": False,
            "enabled": True,
            "default_model": "",
            "default_effort": "",
            "models": [],
            "capabilities": {
                "streaming": True,
                "read_fs": True,
                "write_fs": True,
                "shell": True,
                "strict_readonly": True,
                "worktree": True,
                "context_window": None,
            },
        },
        {
            "id": "claude",
            "kind": "cli",
            "name": "Claude Code",
            "builtin": True,
            "default_hidden": True,
            "enabled": False,
            "default_model": "",
            "default_effort": "",
            "models": [],
            "capabilities": {
                "streaming": True,
                "read_fs": True,
                "write_fs": True,
                "shell": True,
                "strict_readonly": True,
                "worktree": True,
                "context_window": None,
            },
        },
    ]


class ProviderRegistry:
    """Manage built-in CLI providers, custom API/CLI providers, presets, and probes."""

    def __init__(self, store_path: Path | None = None, probe_ttl: float = 30.0) -> None:
        self._path = store_path or (council_home() / "providers.json")
        self._lock = threading.RLock()
        self._probe_ttl = probe_ttl
        self._quota_ttl = _QUOTA_TTL
        self._probe_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._quota_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._login_sessions: dict[str, dict[str, Any]] = {}

    def _get_cached_probe(self, provider_id: str, cli_path: str | None = None) -> dict[str, Any]:
        cache_key = f"{provider_id}:{cli_path or ''}"
        with self._lock:
            cached = self._probe_cache.get(cache_key)
            if cached:
                return dict(cached[1])
            for key, (_ts, val) in self._probe_cache.items():
                if key.startswith(f"{provider_id}:"):
                    return dict(val)
        return {}

    def _get_cached_quota(self, provider_id: str) -> dict[str, Any] | None:
        with self._lock:
            cached = self._quota_cache.get(provider_id)
            return dict(cached[1]) if cached else None

    def _invalidate_probe_cache(self, provider_id: str) -> None:
        prefix = f"{provider_id}:"
        with self._lock:
            for key in [k for k in self._probe_cache if k.startswith(prefix)]:
                self._probe_cache.pop(key, None)
            self._quota_cache.pop(provider_id, None)

    def _load_store(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("builtin_overrides", {})
                data.setdefault("custom", [])
                return data
        except (OSError, ValueError):
            pass
        return {"version": 1, "builtin_overrides": {}, "custom": []}

    def _save_store(self, data: dict[str, Any]) -> None:
        data["version"] = 1
        _atomic_write_json(self._path, data)

    def _probe_cli(self, provider_id: str, cli_path: str | None = None, *, force: bool = False) -> dict[str, Any]:
        cache_key = f"{provider_id}:{cli_path or ''}"
        now = time.monotonic()
        if not force:
            with self._lock:
                cached = self._probe_cache.get(cache_key)
                if cached and (now - cached[0]) < self._probe_ttl:
                    return dict(cached[1])
        result: dict[str, Any] = {
            "installed": False,
            "signed_in": False,
            "status_text": "Not installed",
            "cli_path": None,
            "models": [],
            "model_labels": {},
            "model_efforts": {},
            "model_default_efforts": {},
            "configured_model": None,
            "auth_method": None,
            "account_label": None,
        }
        try:
            prefix = resolve_cli_prefix(provider_id, cli_path)
            result["installed"] = True
            result["cli_path"] = prefix[-1]
        except ProviderError as exc:
            result["status_text"] = "Not installed" if "not on PATH" in str(exc) else str(exc)[:120]
            with self._lock:
                self._probe_cache[cache_key] = (now, dict(result))
            return dict(result)

        # Lightweight version probe (never triggers model generation).
        try:
            kw: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "capture_output": True,
                "timeout": 12,
            }
            if WINDOWS:
                kw["creationflags"] = CREATE_NO_WINDOW
            ver = subprocess.run(prefix + ["--version"], **kw)
            ver_text = ver.stdout.decode("utf-8", errors="replace").strip().splitlines()
            version_str = ver_text[0][:60] if ver.returncode == 0 and ver_text else ""
            if provider_id == "claude":
                auth = subprocess.run(prefix + ["auth", "status"], **kw)
                signed_in = auth.returncode == 0
                if signed_in:
                    try:
                        signed_in = json.loads(auth.stdout).get("loggedIn") is not False
                    except (ValueError, AttributeError):
                        pass
                result["signed_in"] = signed_in
                result["status_text"] = f"Ready ({version_str})" if (signed_in and version_str) else (
                    "Ready" if signed_in else "Not signed in"
                )
            elif provider_id == "codex":
                auth = subprocess.run(prefix + ["login", "status"], **kw)
                signed_in = auth.returncode == 0
                result["signed_in"] = signed_in
                result["status_text"] = f"Ready ({version_str})" if (signed_in and version_str) else (
                    "Ready" if signed_in else "Not signed in"
                )
            elif provider_id == "opencode":
                auth_out = ""
                try:
                    auth = subprocess.run(prefix + ["auth", "list"], **{**kw, "env": _no_color_env()})
                    auth_out = auth.stdout.decode("utf-8", errors="replace")
                except (OSError, subprocess.SubprocessError):
                    auth_out = ""
                has_auth, auth_names = _parse_opencode_auth_list(auth_out)
                disc = _discover_opencode_models(prefix)
                models = list(disc.get("models") or [])
                signed_in = bool((ver.returncode == 0) and (has_auth or len(models) > 0))
                result["signed_in"] = signed_in
                result["models"] = models
                result["model_labels"] = dict(disc.get("model_labels") or {})
                result["configured_model"] = disc.get("configured_model")
                if signed_in:
                    result["auth_method"] = "oauth"
                    result["account_label"] = ", ".join(auth_names[:4]) if auth_names else None
                    if version_str and (models or not disc.get("error")):
                        result["status_text"] = f"Ready ({version_str})"
                    elif not models and disc.get("error"):
                        result["status_text"] = f"Scan failed: {disc['error'][:80]}"
                    else:
                        result["status_text"] = "Ready"
                else:
                    result["status_text"] = (
                        f"Scan failed: {disc['error'][:80]}" if disc.get("error") else "Not signed in"
                    )
            else:
                result["signed_in"] = ver.returncode == 0
                result["status_text"] = (
                    f"Ready ({version_str})" if (ver.returncode == 0 and version_str)
                    else ("Ready" if ver.returncode == 0 else "Unavailable")
                )
        except (OSError, subprocess.SubprocessError) as exc:
            result["signed_in"] = None
            result["status_text"] = f"Installed (probe failed: {type(exc).__name__})"

        if result["signed_in"] is True and provider_id != "opencode":
            result["auth_method"] = "oauth"
            if provider_id == "gemini":
                disc = _discover_agy_models(prefix)
                if disc.get("signed_out"):
                    result["signed_in"] = False
                    result["auth_method"] = None
                    result["status_text"] = "Not signed in"
                else:
                    result["models"] = list(disc.get("models") or [])
                    result["model_labels"] = dict(disc.get("model_labels") or {})
                    result["configured_model"] = disc.get("configured_model")
                    if not result["models"] and disc.get("error"):
                        result["status_text"] = f"Scan failed: {disc['error'][:80]}"
            elif provider_id == "codex":
                disc = _discover_codex_models(prefix)
                result["models"] = list(disc.get("models") or [])
                result["model_labels"] = dict(disc.get("model_labels") or {})
                result["model_efforts"] = dict(disc.get("model_efforts") or {})
                result["model_default_efforts"] = dict(disc.get("model_default_efforts") or {})
                result["configured_model"] = disc.get("configured_model")
            elif provider_id == "claude":
                disc = _discover_claude_models(prefix)
                result["models"] = list(disc.get("models") or [])
                result["model_labels"] = dict(disc.get("model_labels") or {})
                result["configured_model"] = disc.get("configured_model")
                _found, _plan, acct_label = _read_claude_account_info()
                result["account_label"] = acct_label
            elif provider_id == "codebuddy":
                disc = _discover_codebuddy_models(prefix)
                result["models"] = list(disc.get("models") or [])
                result["model_labels"] = dict(disc.get("model_labels") or {})
                result["configured_model"] = disc.get("configured_model")

        with self._lock:
            self._probe_cache[cache_key] = (time.monotonic(), dict(result))
        return dict(result)

    def _public_view(self, raw: dict[str, Any], *, force_probe: bool = False) -> dict[str, Any]:
        kind = raw["kind"]
        cfg = dict(raw.get("config") or {})
        if kind == "cli":
            probe = self._probe_cli(raw["id"], cfg.get("cli_path"), force=force_probe)
            pub_cfg: dict[str, Any] = {}
            if probe.get("cli_path"):
                pub_cfg["cli_path"] = probe["cli_path"]
            is_ready = bool(probe["installed"] and probe["signed_in"])
            discovered_models = (
                [str(m) for m in (probe.get("models") or []) if str(m).strip()]
                if is_ready
                else []
            )
            default_model = (raw.get("default_model") or probe.get("configured_model") or "").strip()
            return {
                "id": raw["id"],
                "kind": "cli",
                "name": raw["name"],
                "builtin": True,
                "default_hidden": bool(raw.get("default_hidden")),
                "enabled": bool(raw.get("enabled", True)),
                "installed": bool(probe["installed"]),
                "signed_in": bool(probe["signed_in"]) if probe["signed_in"] is not None else False,
                "status_text": probe["status_text"],
                "default_model": default_model,
                "default_effort": str(raw.get("default_effort") or "").strip().lower(),
                "models": discovered_models,
                "models_scanned": bool(is_ready and len(discovered_models) > 0),
                "model_labels": dict(probe.get("model_labels") or {}) if is_ready else {},
                "model_efforts": dict(probe.get("model_efforts") or {}) if is_ready else {},
                "model_default_efforts": dict(probe.get("model_default_efforts") or {}) if is_ready else {},
                "auth_method": probe.get("auth_method"),
                "account_label": probe.get("account_label"),
                "quota": self._get_cached_quota(raw["id"]),
                "capabilities": dict(raw.get("capabilities") or {}),
                "config": pub_cfg,
            }

        if kind == "custom_cli":
            cli_path = cfg.get("cli_path") or ""
            installed = bool(cli_path and (Path(cli_path).is_file() or shutil.which(cli_path)))
            return {
                "id": raw["id"],
                "kind": "custom_cli",
                "name": raw["name"],
                "builtin": False,
                "default_hidden": False,
                "enabled": bool(raw.get("enabled", True)),
                "installed": installed,
                "signed_in": installed,
                "status_text": "Ready" if installed else "CLI not found",
                "default_model": raw.get("default_model") or "",
                "default_effort": str(raw.get("default_effort") or "").strip().lower(),
                "models": list(raw.get("models") or []),
                "capabilities": dict(raw.get("capabilities") or {
                    "streaming": True,
                    "read_fs": True,
                    "write_fs": False,
                    "shell": False,
                    "strict_readonly": False,
                    "worktree": False,
                    "context_window": None,
                }),
                "config": {
                    "cli_path": cli_path,
                    "args_template": cfg.get("args_template") or [],
                    "read_only_tools": _normalize_readonly_tools(cfg.get("read_only_tools"), default=[]),
                },
            }

        # openai_api or anthropic_api: NEVER leak raw api_key!
        api_key_set, api_key_suffix = _mask_api_key(cfg.get("api_key"))
        base_url = cfg.get("base_url") or ""
        ready = bool(base_url)
        return {
            "id": raw["id"],
            "kind": kind,
            "name": raw["name"],
            "builtin": False,
            "default_hidden": False,
            "enabled": bool(raw.get("enabled", True)),
            "installed": True,
            "signed_in": ready and (api_key_set or _is_loopback_url(base_url)),
            "status_text": "Configured" if ready else "Missing base_url",
            "default_model": raw.get("default_model") or "",
            "default_effort": str(raw.get("default_effort") or "").strip().lower(),
            "models": list(raw.get("models") or []),
            "capabilities": dict(raw.get("capabilities") or {
                "streaming": True,
                "read_fs": True,
                "write_fs": False,
                "shell": False,
                "strict_readonly": True,
                "worktree": False,
                "context_window": None,
            }),
            "config": {
                "base_url": base_url,
                "api_key_set": api_key_set,
                "api_key_suffix": api_key_suffix,
                "read_only_tools": _normalize_readonly_tools(cfg.get("read_only_tools"), default=["read_file", "list_dir", "search_text"]),
                "extra_headers": _redact_headers(cfg.get("extra_headers")),
            },
        }

    def list_providers(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            store = self._load_store()
        overrides = store.get("builtin_overrides") or {}
        merged_builtins: list[dict[str, Any]] = []
        for b in _builtin_definitions():
            ov = overrides.get(b["id"]) if isinstance(overrides.get(b["id"]), dict) else {}
            merged = dict(b)
            if "enabled" in ov:
                merged["enabled"] = bool(ov["enabled"])
            if "default_model" in ov:
                merged["default_model"] = str(ov["default_model"] or "")
            if "default_effort" in ov:
                merged["default_effort"] = str(ov["default_effort"] or "").strip().lower()
            if isinstance(ov.get("models"), list):
                merged["models"] = [str(m) for m in ov["models"] if str(m).strip()]
            merged_builtins.append(merged)
        needs_probe: list[dict[str, Any]] = []
        if refresh:
            needs_probe = merged_builtins
        else:
            now = time.monotonic()
            with self._lock:
                for b in merged_builtins:
                    cli_path = (b.get("config") or {}).get("cli_path")
                    cache_key = f"{b['id']}:{cli_path or ''}"
                    cached = self._probe_cache.get(cache_key)
                    if not cached or (now - cached[0]) >= self._probe_ttl:
                        needs_probe.append(b)
        if len(needs_probe) > 1:
            with ThreadPoolExecutor(max_workers=5) as pool:
                futures = [
                    pool.submit(self._probe_cli, b["id"], (b.get("config") or {}).get("cli_path"), force=refresh)
                    for b in needs_probe
                ]
                for fut in futures:
                    fut.result()
            result = [self._public_view(b, force_probe=False) for b in merged_builtins]
        else:
            result = [self._public_view(b, force_probe=refresh) for b in merged_builtins]
        for raw in store.get("custom") or []:
            if isinstance(raw, dict) and raw.get("id") and raw.get("kind"):
                result.append(self._public_view(raw, force_probe=refresh))
        return result

    def get_provider_public(self, provider_id: str, *, refresh: bool = False) -> dict[str, Any] | None:
        return next((p for p in self.list_providers(refresh=refresh) if p["id"] == provider_id), None)

    def get_provider_internal(self, provider_id: str) -> dict[str, Any] | None:
        with self._lock:
            store = self._load_store()
        overrides = store.get("builtin_overrides") or {}
        for b in _builtin_definitions():
            if b["id"] == provider_id:
                ov = overrides.get(b["id"]) if isinstance(overrides.get(b["id"]), dict) else {}
                merged = dict(b)
                if "enabled" in ov:
                    merged["enabled"] = bool(ov["enabled"])
                if "default_model" in ov:
                    merged["default_model"] = str(ov["default_model"] or "")
                if "default_effort" in ov:
                    merged["default_effort"] = str(ov["default_effort"] or "").strip().lower()
                return merged
        for raw in store.get("custom") or []:
            if isinstance(raw, dict) and raw.get("id") == provider_id:
                return dict(raw)
        return None

    def create_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ProviderError("Provider payload must be an object.")
        raw_id = str(payload.get("id") or "").strip().lower()
        name = str(payload.get("name") or "").strip()[:80]
        if not raw_id and name:
            raw_id = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48]
        if not raw_id or not SLUG_RE.match(raw_id):
            raise ProviderError("Invalid provider id slug (use lowercase a-z, 0-9, '-' or '_').")
        builtin_ids = {b["id"] for b in _builtin_definitions()}
        if raw_id in builtin_ids:
            raise ProviderError(f"Provider id '{raw_id}' is reserved for a built-in provider.")
        kind = str(payload.get("kind") or "").strip()
        if kind not in ("openai_api", "anthropic_api", "custom_cli"):
            raise ProviderError("kind must be 'openai_api', 'anthropic_api', or 'custom_cli'.")
        if not name:
            name = raw_id
        raw_cfg = payload.get("config") if isinstance(payload.get("config"), dict) else {}
        models = _normalize_models(payload.get("models"))
        default_model = str(payload.get("default_model") or (models[0] if models else "")).strip()
        default_effort = str(payload.get("default_effort") or "").strip().lower()

        if kind in ("openai_api", "anthropic_api"):
            base_url = _validate_base_url(raw_cfg.get("base_url") or payload.get("base_url"))
            api_key = str(raw_cfg.get("api_key") if raw_cfg.get("api_key") is not None else payload.get("api_key") or "").strip()
            raw_tools = raw_cfg["read_only_tools"] if "read_only_tools" in raw_cfg else payload.get("read_only_tools")
            cfg = {
                "base_url": base_url,
                "api_key": api_key,
                "read_only_tools": _normalize_readonly_tools(raw_tools, default=["read_file", "list_dir", "search_text"]),
                "extra_headers": _normalize_headers(raw_cfg.get("extra_headers")),
            }
        else:
            cli_path = str(raw_cfg.get("cli_path") or payload.get("cli_path") or "").strip()
            if not cli_path:
                raise ProviderError("cli_path is required for custom_cli providers.")
            args_tmpl = raw_cfg.get("args_template")
            if args_tmpl is None:
                args_tmpl = payload.get("args_template") or []
            if isinstance(args_tmpl, str):
                args_tmpl = shlex.split(args_tmpl, posix=not WINDOWS)
            elif isinstance(args_tmpl, list):
                args_tmpl = [str(a) for a in args_tmpl]
            else:
                raise ProviderError("args_template must be a list of strings or command string.")
            raw_tools = raw_cfg["read_only_tools"] if "read_only_tools" in raw_cfg else payload.get("read_only_tools")
            cfg = {
                "cli_path": cli_path,
                "args_template": args_tmpl,
                "read_only_tools": _normalize_readonly_tools(raw_tools, default=[]),
            }

        entry = {
            "id": raw_id,
            "kind": kind,
            "name": name,
            "builtin": False,
            "enabled": bool(payload.get("enabled", True)),
            "default_model": default_model,
            "default_effort": default_effort,
            "models": models,
            "config": cfg,
        }
        with self._lock:
            store = self._load_store()
            if any(isinstance(p, dict) and p.get("id") == raw_id for p in store["custom"]):
                raise ProviderError(f"Provider '{raw_id}' already exists.")
            store["custom"].append(entry)
            self._save_store(store)
        return self._public_view(entry)

    def update_provider(self, provider_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ProviderError("Update payload must be an object.")
        builtin_ids = {b["id"]: b for b in _builtin_definitions()}
        with self._lock:
            store = self._load_store()
            if provider_id in builtin_ids:
                ov = dict((store.get("builtin_overrides") or {}).get(provider_id) or {})
                if "enabled" in payload:
                    ov["enabled"] = bool(payload["enabled"])
                if "default_model" in payload:
                    ov["default_model"] = str(payload["default_model"] or "").strip()
                if "default_effort" in payload:
                    ov["default_effort"] = str(payload["default_effort"] or "").strip().lower()
                if "models" in payload:
                    ov["models"] = _normalize_models(payload["models"])
                store.setdefault("builtin_overrides", {})[provider_id] = ov
                self._save_store(store)
                merged = dict(builtin_ids[provider_id])
                merged.update({k: v for k, v in ov.items() if k in ("enabled", "default_model", "default_effort", "models")})
                to_view = merged
            else:
                target = next((p for p in store.get("custom") or [] if isinstance(p, dict) and p.get("id") == provider_id), None)
                if not target:
                    raise FileNotFoundError(f"Provider '{provider_id}' not found.")
                if "name" in payload and str(payload["name"]).strip():
                    target["name"] = str(payload["name"]).strip()[:80]
                if "enabled" in payload:
                    target["enabled"] = bool(payload["enabled"])
                if "models" in payload:
                    target["models"] = _normalize_models(payload["models"])
                if "default_model" in payload:
                    target["default_model"] = str(payload["default_model"] or "").strip()
                if "default_effort" in payload:
                    target["default_effort"] = str(payload["default_effort"] or "").strip().lower()
                raw_cfg = payload.get("config") if isinstance(payload.get("config"), dict) else {}
                cfg = dict(target.get("config") or {})
                if target["kind"] in ("openai_api", "anthropic_api"):
                    if "base_url" in raw_cfg or "base_url" in payload:
                        cfg["base_url"] = _validate_base_url(raw_cfg.get("base_url") or payload.get("base_url"))
                    # Preserve existing api_key if omitted or blank unless clear_api_key is explicitly True.
                    if payload.get("clear_api_key") is True or raw_cfg.get("clear_api_key") is True:
                        cfg["api_key"] = ""
                    else:
                        incoming_key = raw_cfg.get("api_key") if "api_key" in raw_cfg else payload.get("api_key")
                        if incoming_key is not None and str(incoming_key).strip():
                            cfg["api_key"] = str(incoming_key).strip()
                    if "read_only_tools" in raw_cfg or "read_only_tools" in payload:
                        raw_tools = raw_cfg["read_only_tools"] if "read_only_tools" in raw_cfg else payload["read_only_tools"]
                        cfg["read_only_tools"] = _normalize_readonly_tools(raw_tools, default=["read_file", "list_dir", "search_text"])
                    if "extra_headers" in raw_cfg:
                        cfg["extra_headers"] = _normalize_headers(raw_cfg["extra_headers"])
                else:
                    if "read_only_tools" in raw_cfg or "read_only_tools" in payload:
                        raw_tools = raw_cfg["read_only_tools"] if "read_only_tools" in raw_cfg else payload["read_only_tools"]
                        cfg["read_only_tools"] = _normalize_readonly_tools(raw_tools, default=[])
                    if "cli_path" in raw_cfg or "cli_path" in payload:
                        new_cli = str(raw_cfg.get("cli_path") or payload.get("cli_path") or "").strip()
                        if not new_cli:
                            raise ProviderError("cli_path cannot be empty.")
                        cfg["cli_path"] = new_cli
                    if "args_template" in raw_cfg or "args_template" in payload:
                        at = raw_cfg["args_template"] if "args_template" in raw_cfg else payload["args_template"]
                        if isinstance(at, str):
                            cfg["args_template"] = shlex.split(at, posix=not WINDOWS)
                        elif isinstance(at, list):
                            cfg["args_template"] = [str(a) for a in at]
                        else:
                            raise ProviderError("args_template must be a list of strings or command string.")
                target["config"] = cfg
                self._save_store(store)
                to_view = dict(target)
        return self._public_view(to_view)

    def delete_provider(self, provider_id: str) -> None:
        builtin_ids = {b["id"] for b in _builtin_definitions()}
        if provider_id in builtin_ids:
            raise ProviderError(f"Cannot delete built-in provider '{provider_id}'.")
        with self._lock:
            store = self._load_store()
            before = len(store.get("custom") or [])
            store["custom"] = [p for p in store.get("custom") or [] if not (isinstance(p, dict) and p.get("id") == provider_id)]
            if len(store["custom"]) == before:
                raise FileNotFoundError(f"Provider '{provider_id}' not found.")
            self._save_store(store)

    def list_presets(self) -> list[dict[str, Any]]:
        providers = {p["id"]: p for p in self.list_providers()}
        presets: list[dict[str, Any]] = [
            {"id": "cb-deepseek-v4-pro", "name": "CodeBuddy · DeepSeek V4 Pro", "driver_id": "codebuddy", "model": "deepseek-v4-pro"},
            {"id": "cb-glm-5.4", "name": "CodeBuddy · GLM 5.4", "driver_id": "codebuddy", "model": "glm-5.4"},
            {"id": "cb-kimi-k3.1-pro", "name": "CodeBuddy · Kimi K3.1 Pro", "driver_id": "codebuddy", "model": "kimi-k3.1-pro"},
            {"id": "cb-minimax-m4", "name": "CodeBuddy · MiniMax M4", "driver_id": "codebuddy", "model": "minimax-m4"},
            {"id": "cb-hy4std", "name": "CodeBuddy · Hy4 Standard", "driver_id": "codebuddy", "model": "hy4std"},
            {"id": "gemini", "name": "Antigravity (Gemini)", "driver_id": "gemini", "model": ""},
            {"id": "codex", "name": "Codex", "driver_id": "codex", "model": ""},
        ]
        for preset in presets:
            prov = providers.get(preset["driver_id"])
            preset["enabled"] = bool(prov and prov.get("enabled"))
            preset["installed"] = bool(prov and prov.get("installed"))
            preset["signed_in"] = bool(prov and prov.get("signed_in"))
            preset["status_text"] = prov.get("status_text") if prov else "Unavailable"
            if preset["driver_id"] in ("gemini", "codex"):
                cached = self._get_cached_probe(preset["driver_id"])
                discovered = (
                    (prov.get("default_model") if prov else "")
                    or cached.get("configured_model")
                    or ""
                ).strip()
                if discovered:
                    preset["model"] = discovered
                    preset["default_model"] = discovered
        for prov in providers.values():
            if not prov["builtin"] and prov.get("enabled"):
                presets.append({
                    "id": f"custom-{prov['id']}",
                    "name": prov["name"],
                    "driver_id": prov["id"],
                    "model": prov.get("default_model") or "",
                    "enabled": True,
                    "installed": bool(prov.get("installed")),
                    "signed_in": bool(prov.get("signed_in")),
                    "status_text": prov.get("status_text"),
                    "custom": True,
                })
        return presets

    def get_provider_quota(self, provider_id: str, *, force: bool = False) -> dict[str, Any]:
        """Read cached or live subscription quota/limits for a built-in CLI provider."""
        now_mono = time.monotonic()
        if not force:
            with self._lock:
                cached = self._quota_cache.get(provider_id)
                if cached and (now_mono - cached[0]) < self._quota_ttl:
                    return dict(cached[1])

        quota: dict[str, Any] = {
            "provider_id": provider_id,
            "status": "unsupported",
            "plan": None,
            "windows": [],
            "error": None,
            "fetched_at": time.time(),
        }
        prov = self.get_provider_internal(provider_id)
        cli_override = ((prov or {}).get("config") or {}).get("cli_path") if prov else None

        if provider_id == "gemini":
            try:
                prefix = resolve_cli_prefix("gemini", cli_override)
                kw: dict[str, Any] = {
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "timeout": _DISCOVERY_TIMEOUT,
                    "env": _no_color_env(),
                }
                if WINDOWS:
                    kw["creationflags"] = CREATE_NO_WINDOW
                out = subprocess.run(prefix + ["usage", "--json"], **kw)
                if out.returncode == 0:
                    quota.update(_parse_agy_usage(out.stdout))
                else:
                    err = out.stderr.decode("utf-8", errors="replace").strip()
                    if err.startswith("Error: "):
                        err = err[7:].strip()
                    if 'unexpected argument "usage"' in err:
                        quota["status"] = "unsupported"
                    elif "Please sign in" in err:
                        quota["status"] = "signed_out"
                        quota["error"] = err[:200]
                    else:
                        quota["status"] = "error"
                        quota["error"] = err[:200] or "Failed to read Antigravity usage."
            except (ProviderError, OSError, subprocess.SubprocessError) as exc:
                quota["status"] = "error"
                quota["error"] = str(exc)[:200]
        elif provider_id == "codex":
            try:
                prefix = resolve_cli_prefix("codex", cli_override)
                resp = _codex_rpc(prefix, "account/rateLimits/read")
                if not isinstance(resp, dict):
                    quota["status"] = "error"
                    quota["error"] = "Codex did not answer."
                elif isinstance(resp.get("error"), dict):
                    err_obj = resp["error"]
                    code = err_obj.get("code")
                    msg = str(err_obj.get("message") or "")
                    if code == -32601 or (code == -32600 and "unknown variant" in msg):
                        quota["status"] = "unsupported"
                    else:
                        quota["status"] = "error"
                        quota["error"] = msg[:200] or "Codex rejected rate limits request."
                else:
                    quota.update(_parse_codex_rate_limits(resp.get("result") or {}))
            except (ProviderError, OSError, subprocess.SubprocessError) as exc:
                quota["status"] = "error"
                quota["error"] = str(exc)[:200]
        elif provider_id == "claude":
            found_any, plan, account_label = _read_claude_account_info()
            if found_any:
                quota["status"] = "ok"
                quota["plan"] = plan
                if account_label:
                    quota["account_label"] = account_label
            else:
                quota["status"] = "unsupported"

        with self._lock:
            self._quota_cache[provider_id] = (time.monotonic(), dict(quota))
        return quota

    def start_provider_login(
        self,
        provider_id: str,
        *,
        api_key: str | None = None,
        on_complete: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Start CLI authentication flow (API-key login for Codex or interactive console login)."""
        if provider_id not in ("gemini", "codex", "claude", "codebuddy", "opencode"):
            raise ProviderError(f"Interactive login is not supported for provider '{provider_id}'.")
        prov = self.get_provider_internal(provider_id)
        cli_override = ((prov or {}).get("config") or {}).get("cli_path") if prov else None
        prefix = resolve_cli_prefix(provider_id, cli_override)
        started_at = time.time()

        if provider_id == "codex" and api_key and str(api_key).strip():
            clean_key = str(api_key).strip()
            kw: dict[str, Any] = {
                "input": (clean_key + "\n").encode("utf-8"),
                "capture_output": True,
                "timeout": 30,
                "env": _no_color_env(),
            }
            if WINDOWS:
                kw["creationflags"] = CREATE_NO_WINDOW
            try:
                proc = subprocess.run(prefix + ["login", "--with-api-key"], **kw)
            except (OSError, subprocess.SubprocessError) as exc:
                session = {
                    "provider_id": provider_id,
                    "status": "failed",
                    "message": _scrub_secret(str(exc)[:200], clean_key),
                    "started_at": started_at,
                    "finished_at": time.time(),
                }
                with self._lock:
                    self._login_sessions[provider_id] = session
                return dict(session)
            finished_at = time.time()
            if proc.returncode == 0:
                self._invalidate_probe_cache(provider_id)
                session = {
                    "provider_id": provider_id,
                    "status": "completed",
                    "message": "Codex API key login succeeded.",
                    "started_at": started_at,
                    "finished_at": finished_at,
                }
                with self._lock:
                    self._login_sessions[provider_id] = session
                if on_complete:
                    try:
                        on_complete(provider_id)
                    except Exception:
                        pass
                return dict(session)
            err = proc.stderr.decode("utf-8", errors="replace").strip() or proc.stdout.decode("utf-8", errors="replace").strip()
            session = {
                "provider_id": provider_id,
                "status": "failed",
                "message": _scrub_secret(err[:240], clean_key) or f"codex login exited {proc.returncode}",
                "started_at": started_at,
                "finished_at": finished_at,
            }
            with self._lock:
                self._login_sessions[provider_id] = session
            return dict(session)

        login_args: dict[str, list[str]] = {
            "gemini": [],
            "codex": ["login"],
            "claude": ["auth", "login"],
            "codebuddy": [],
            "opencode": ["auth", "login"],
        }
        cmd = list(prefix) + login_args[provider_id]
        popen_kw: dict[str, Any] = {}
        if WINDOWS:
            popen_kw["creationflags"] = CREATE_NEW_CONSOLE
        try:
            proc = subprocess.Popen(cmd, **popen_kw)
        except OSError as exc:
            raise ProviderError(f"Failed to launch login for '{provider_id}': {exc}") from exc

        session_token = secrets.token_hex(8)
        session: dict[str, Any] = {
            "provider_id": provider_id,
            "status": "pending",
            "message": "已打开登录流程，请完成授权...",
            "command": " ".join(cmd),
            "started_at": started_at,
            "finished_at": None,
        }
        with self._lock:
            self._login_sessions[provider_id] = {**session, "_token": session_token}

        def poll_login() -> None:
            deadline = time.monotonic() + _LOGIN_POLL_TIMEOUT
            while time.monotonic() < deadline:
                time.sleep(_LOGIN_POLL_INTERVAL)
                with self._lock:
                    current = self._login_sessions.get(provider_id)
                    if not current or current.get("_token") != session_token:
                        return
                probe = self._probe_cli(provider_id, cli_override, force=True)
                if probe.get("signed_in"):
                    with self._lock:
                        current = self._login_sessions.get(provider_id)
                        if not current or current.get("_token") != session_token:
                            return
                        self._quota_cache.pop(provider_id, None)
                        current["status"] = "completed"
                        current["message"] = "登录成功"
                        current["finished_at"] = time.time()
                    if on_complete:
                        try:
                            on_complete(provider_id)
                        except Exception:
                            pass
                    return
                if proc.poll() is not None:
                    # Process exited; give probe one final shot before continuing until timeout.
                    continue
            with self._lock:
                current = self._login_sessions.get(provider_id)
                if current and current.get("_token") == session_token and current.get("status") == "pending":
                    current["status"] = "expired"
                    current["message"] = "登录超时，请重试。"
                    current["finished_at"] = time.time()

        threading.Thread(target=poll_login, daemon=True).start()
        return dict(session)

    def get_login_status(self, provider_id: str) -> dict[str, Any]:
        """Return latest in-app login session snapshot for a CLI provider."""
        with self._lock:
            session = self._login_sessions.get(provider_id)
            if not session:
                return {"provider_id": provider_id, "status": "idle"}
            return {k: v for k, v in session.items() if k != "_token"}

    def fetch_api_models(
        self,
        provider_id: str | None = None,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Fetch sorted unique model IDs from an OpenAI-compatible GET /models endpoint."""
        prov = self.get_provider_internal(provider_id) if provider_id else None
        cfg = (prov or {}).get("config") or {}
        eff_base = (base_url if base_url is not None and str(base_url).strip() else str(cfg.get("base_url") or "")).strip()
        eff_key = (api_key if api_key is not None and str(api_key).strip() else str(cfg.get("api_key") or "")).strip()
        validated_base = _validate_base_url(eff_base)
        url = _endpoint_url(validated_base, "/models")
        headers = {"Accept": "application/json"}
        if eff_key:
            headers["Authorization"] = f"Bearer {eff_key}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=_DISCOVERY_TIMEOUT) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw_body)
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            finally:
                exc.close()
            raise ProviderError(_scrub_secret(f"HTTP {exc.code}: {detail}", eff_key)) from exc
        except urllib.error.URLError as exc:
            raise ProviderError(_scrub_secret(f"Connection failed: {exc.reason}", eff_key)) from exc
        except (OSError, ValueError) as exc:
            raise ProviderError(_scrub_secret(f"Failed to fetch models: {type(exc).__name__}: {exc}", eff_key)) from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        models = sorted({
            item["id"].strip()
            for item in (data if isinstance(data, list) else [])
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip()
        })
        return {"ok": True, "models": models}

    def test_provider(self, provider_id: str, model_override: str | None = None) -> dict[str, Any]:
        """Run a non-destructive probe / tiny ping against a provider."""
        prov = self.get_provider_internal(provider_id)
        if not prov:
            raise FileNotFoundError(f"Provider '{provider_id}' not found.")
        t0 = time.monotonic()
        kind = prov["kind"]
        model = (model_override or prov.get("default_model") or "").strip() or None
        if kind == "cli":
            probe = self._probe_cli(provider_id, force=True)
            latency_ms = int((time.monotonic() - t0) * 1000)
            ok = bool(probe["installed"] and probe["signed_in"])
            return {
                "ok": ok,
                "model": model or "",
                "latency_ms": latency_ms,
                "reply": probe["status_text"] if ok else "",
                "error": None if ok else probe["status_text"],
            }
        if kind == "custom_cli":
            cli_path = (prov.get("config") or {}).get("cli_path") or ""
            found = cli_path if Path(cli_path).is_file() else shutil.which(cli_path)
            latency_ms = int((time.monotonic() - t0) * 1000)
            if not found:
                return {"ok": False, "model": model or "", "latency_ms": latency_ms, "reply": "", "error": f"CLI not found: {cli_path}"}
            return {"ok": True, "model": model or "", "latency_ms": latency_ms, "reply": f"Found {found}", "error": None}
        try:
            res = run_provider_turn(
                prov,
                prompt="Reply with the single word OK.",
                system_prompt="Connection test. Reply briefly.",
                model=model,
                workspace=None,
                read_only=True,
                timeout=30,
                max_tokens=16,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)
            return {
                "ok": bool(res.get("ok")),
                "model": res.get("model") or model or "",
                "latency_ms": latency_ms,
                "reply": (res.get("text") or "").strip()[:200],
                "error": res.get("error"),
            }
        except Exception as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            return {
                "ok": False,
                "model": model or "",
                "latency_ms": latency_ms,
                "reply": "",
                "error": f"{type(exc).__name__}: {exc}",
            }


def _normalize_readonly_tools(raw: Any, *, default: list[str]) -> list[str]:
    if raw is None:
        return list(default)
    if isinstance(raw, bool):
        return ["read_file", "list_dir", "search_text"] if raw else []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        return [x.strip() for x in raw.split(",") if x.strip()]
    raise ProviderError("read_only_tools must be a boolean or list of tool names.")


def _normalize_models(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        parts = [x.strip() for x in raw.replace("\n", ",").split(",")]
        return [p for p in parts if p]
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return []


def _normalize_headers(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k).strip()
        if ks and v is not None:
            out[ks] = str(v)
    return out


def _redact_headers(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k)
        if any(tok in ks.lower() for tok in ("auth", "key", "token", "secret")):
            out[ks] = "****"
        else:
            out[ks] = str(v)
    return out


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


# ------------------------------------------------------------------ execution

def _resolve_cli_cwd(workspace: Path | None, cli_cwd: Path | None, fallback: Path) -> Path:
    """Resolve persistent CLI cwd without conflating it with user workspace."""
    if workspace and Path(workspace).is_dir():
        return Path(workspace).resolve()
    if cli_cwd is not None:
        target = Path(cli_cwd).resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target
    return fallback.resolve()


def _parse_iso8601_epoch(raw: str | None) -> float | None:
    """Parse an ISO8601 timestamp string (supporting trailing Z and ±HHMM offsets) to epoch seconds."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    else:
        s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    # Normalize fractional seconds to 6 digits for Python 3.10 fromisoformat compatibility.
    frac_match = re.search(r"\.(\d+)", s)
    if frac_match:
        frac = frac_match.group(1)
        norm_frac = (frac + "000000")[:6]
        s = s[: frac_match.start(1)] + norm_frac + s[frac_match.end(1) :]
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _unit_multiplier(unit: str | None) -> float:
    low = (unit or "s").lower()
    if low.startswith("h"):
        return 3600.0
    if low.startswith("m"):
        return 60.0
    return 1.0


def _parse_reset_timestamp_from_text(text: str, now: float | None = None) -> float | None:
    """Extract a reset epoch timestamp from ISO8601 UTC/offset or relative duration text."""
    for match in _ISO_OFFSET_TS_RE.finditer(text):
        ts = _parse_iso8601_epoch(match.group(1))
        if ts is not None:
            return ts
    base_now = time.time() if now is None else now
    for pattern in (_REL_RETRY_AFTER_RE, _REL_IN_DURATION_RE):
        match = pattern.search(text)
        if match:
            try:
                amount = float(match.group(1))
            except ValueError:
                continue
            if amount > 0:
                return base_now + amount * _unit_multiplier(match.group(2))
    return None


def _format_error_summary(driver_id: str, cause: str, clean_text: str) -> str:
    label = _ERROR_CAUSE_LABELS.get(cause, "Provider error")
    if clean_text:
        base = f"{label}: {clean_text}"
    else:
        base = f"{label} ({driver_id})" if driver_id else label
    if len(base) <= 160:
        return base
    return base[:157].rstrip() + "..."


def classify_provider_error(
    driver_id: str,
    error_text: str,
    http_status: int | None = None,
) -> dict[str, Any]:
    """Classify a provider failure into a normalized cause, retryability, reset time, and summary."""
    raw = str(error_text or "")
    clean = " ".join(raw.split())
    low = clean.lower()

    status = http_status
    if status is None:
        m = _HTTP_STATUS_RE.search(clean)
        if m:
            try:
                status = int(m.group(1))
            except ValueError:
                status = None

    cause = "cli_error"
    retryable = False
    resets_at: float | None = None

    if status == 429 or any(
        kw in low
        for kw in (
            "rate limit",
            "usage limit",
            "quota exceeded",
            "too many requests",
            "exhausted",
            "insufficient_quota",
            "credit balance",
            "limit reached",
            "try again in",
        )
    ):
        cause = "usage_limit"
        retryable = False
        resets_at = _parse_reset_timestamp_from_text(clean)
    elif status in (401, 403) or any(
        kw in low
        for kw in (
            "unauthorized",
            "invalid api key",
            "authentication",
            "not logged in",
            "please sign in",
            "session expired",
            "token expired",
            "forbidden",
        )
    ):
        cause = "auth"
        retryable = False
    elif status in (500, 502, 503, 504, 529) or any(
        kw in low
        for kw in (
            "overloaded",
            "service unavailable",
            "bad gateway",
            "gateway timeout",
            "temporarily unavailable",
            "capacity",
            "high demand",
            "internal server error",
        )
    ):
        cause = "overloaded"
        retryable = True
    elif any(
        kw in low
        for kw in (
            "connection failed",
            "connection reset",
            "timed out",
            "timeout",
            "remote end closed",
            "econnreset",
            "econnrefused",
            "enotfound",
            "ssl",
            "broken pipe",
            "eof occurred",
            "network is unreachable",
        )
    ):
        cause = "network"
        retryable = True
    elif any(
        kw in low
        for kw in (
            "context length",
            "context_length_exceeded",
            "maximum context",
            "too many tokens",
            "prompt is too long",
            "context window",
            "token limit",
        )
    ):
        cause = "context_full"
        retryable = False
    elif any(
        kw in low
        for kw in (
            "model_not_found",
            "model not found",
            "unknown model",
            "unsupported model",
            "invalid model",
            "does not exist",
            "no access to model",
        )
    ):
        cause = "model_unavailable"
        retryable = False
    elif any(
        kw in low
        for kw in (
            "cannot be confined to subfolder",
            "use repo root",
        )
    ):
        cause = "config_error"
        retryable = False

    return {
        "cause": cause,
        "retryable": retryable,
        "resets_at": resets_at,
        "summary": _format_error_summary(driver_id, cause, clean),
    }


def probe_usage_reset_timestamp(registry: ProviderRegistry, driver_id: str) -> float | None:
    """Query live provider quota and return the earliest future window reset epoch timestamp."""
    try:
        quota = registry.get_provider_quota(driver_id, force=True)
    except Exception:
        return None
    if not isinstance(quota, dict):
        return None
    windows = quota.get("windows")
    if not isinstance(windows, list):
        return None
    now = time.time()
    exhausted: list[float] = []
    all_future: list[float] = []
    for win in windows:
        if not isinstance(win, dict):
            continue
        ts = _parse_iso8601_epoch(win.get("resets_at"))
        if ts is None or ts <= now:
            continue
        all_future.append(ts)
        rem = win.get("remaining_percent")
        if isinstance(rem, (int, float)) and not isinstance(rem, bool) and rem <= 1.0:
            exhausted.append(ts)
    if exhausted:
        return min(exhausted)
    if all_future:
        return min(all_future)
    return None


def _run_provider_turn_once(
    provider: dict[str, Any],
    *,
    prompt: str,
    system_prompt: str = "",
    model: str | None = None,
    effort: str | None = None,
    session_id: str | None = None,
    workspace: Path | None = None,
    cli_cwd: Path | None = None,
    read_only: bool = True,
    timeout: int = 900,
    max_tokens: int | None = None,
    cancel_token: TurnCancelToken | None = None,
    on_delta: Callable[[str, str], None] | None = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
    attachments: list[dict[str, Any]] | None = None,
    dangerous_command_guard: bool = False,
) -> dict[str, Any]:
    """Execute a single provider turn attempt without retries."""
    kind = provider["kind"]
    pid = provider["id"]
    eff_model = (model or provider.get("default_model") or "").strip() or None
    if cancel_token and cancel_token.is_cancelled:
        raise TurnCancelled(cancel_token.reason)

    if kind == "openai_api":
        return _run_openai_api(
            provider,
            prompt=prompt,
            system_prompt=system_prompt,
            model=eff_model,
            workspace=workspace,
            timeout=timeout,
            max_tokens=max_tokens,
            cancel_token=cancel_token,
            on_delta=on_delta,
            on_step=on_step,
            on_usage=on_usage,
            attachments=attachments,
        )
    if kind == "anthropic_api":
        return _run_anthropic_api(
            provider,
            prompt=prompt,
            system_prompt=system_prompt,
            model=eff_model,
            workspace=workspace,
            timeout=timeout,
            max_tokens=max_tokens,
            cancel_token=cancel_token,
            on_delta=on_delta,
            on_step=on_step,
            on_usage=on_usage,
            attachments=attachments,
        )
    if kind == "custom_cli":
        return _run_custom_cli(
            provider,
            prompt=prompt,
            system_prompt=system_prompt,
            model=eff_model,
            workspace=workspace,
            cli_cwd=cli_cwd,
            timeout=timeout,
            cancel_token=cancel_token,
            on_delta=on_delta,
        )
    if pid == "codebuddy":
        return _run_codebuddy_cli(
            prompt=prompt,
            system_prompt=system_prompt,
            model=eff_model,
            effort=effort,
            session_id=session_id,
            workspace=workspace,
            cli_cwd=cli_cwd,
            read_only=read_only,
            timeout=timeout,
            cancel_token=cancel_token,
            on_delta=on_delta,
            on_step=on_step,
            on_usage=on_usage,
            dangerous_command_guard=dangerous_command_guard,
        )
    if pid == "gemini":
        return _run_gemini_cli(
            prompt=prompt,
            system_prompt=system_prompt,
            model=eff_model,
            effort=effort,
            session_id=session_id,
            workspace=workspace,
            cli_cwd=cli_cwd,
            read_only=read_only,
            timeout=timeout,
            cancel_token=cancel_token,
            on_delta=on_delta,
            on_step=on_step,
            on_usage=on_usage,
            attachments=attachments,
        )
    if pid == "claude":
        return _run_claude_cli(
            prompt=prompt,
            system_prompt=system_prompt,
            model=eff_model,
            effort=effort,
            session_id=session_id,
            workspace=workspace,
            cli_cwd=cli_cwd,
            read_only=read_only,
            timeout=timeout,
            cancel_token=cancel_token,
            on_delta=on_delta,
            on_step=on_step,
            on_usage=on_usage,
            attachments=attachments,
        )
    if pid == "codex":
        return _run_codex_cli(
            prompt=prompt,
            system_prompt=system_prompt,
            model=eff_model,
            effort=effort,
            session_id=session_id,
            workspace=workspace,
            cli_cwd=cli_cwd,
            read_only=read_only,
            timeout=timeout,
            cancel_token=cancel_token,
            on_delta=on_delta,
            on_step=on_step,
            on_usage=on_usage,
            attachments=attachments,
        )
    if pid == "opencode":
        return _run_opencode_cli(
            prompt=prompt,
            system_prompt=system_prompt,
            model=eff_model,
            effort=effort,
            session_id=session_id,
            workspace=workspace,
            cli_cwd=cli_cwd,
            read_only=read_only,
            timeout=timeout,
            cancel_token=cancel_token,
            on_delta=on_delta,
            on_step=on_step,
            on_usage=on_usage,
            attachments=attachments,
        )
    raise ProviderError(f"Unsupported provider '{pid}' (kind '{kind}').")


def run_provider_turn(
    provider: dict[str, Any],
    *,
    prompt: str,
    system_prompt: str = "",
    model: str | None = None,
    effort: str | None = None,
    session_id: str | None = None,
    workspace: Path | None = None,
    cli_cwd: Path | None = None,
    read_only: bool = True,
    timeout: int = 900,
    max_tokens: int | None = None,
    cancel_token: TurnCancelToken | None = None,
    on_delta: Callable[[str, str], None] | None = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
    attachments: list[dict[str, Any]] | None = None,
    dangerous_command_guard: bool = False,
) -> dict[str, Any]:
    """Execute one provider turn with bounded transient retries, streaming callbacks, and cancellation."""
    pid = provider["id"]
    delays = tuple(_TRANSIENT_RETRY_DELAYS)
    max_attempts = len(delays) + 1
    for attempt in range(max_attempts):
        if cancel_token and cancel_token.is_cancelled:
            raise TurnCancelled(cancel_token.reason)
        res = _run_provider_turn_once(
            provider,
            prompt=prompt,
            system_prompt=system_prompt,
            model=model,
            effort=effort,
            session_id=session_id,
            workspace=workspace,
            cli_cwd=cli_cwd,
            read_only=read_only,
            timeout=timeout,
            max_tokens=max_tokens,
            cancel_token=cancel_token,
            on_delta=on_delta,
            on_step=on_step,
            on_usage=on_usage,
            attachments=attachments,
            dangerous_command_guard=dangerous_command_guard,
        )
        if res.get("ok"):
            return res
        err_info = classify_provider_error(pid, str(res.get("error") or ""))
        has_partial_text = bool((res.get("text") or "").strip())
        should_retry = (
            attempt < len(delays)
            and not has_partial_text
            and bool(err_info["retryable"])
        )
        if not should_retry:
            res["error_classification"] = err_info
            return res
        delay = max(0.0, float(delays[attempt]))
        slept = 0.0
        while delay - slept > 1e-9:
            if cancel_token and cancel_token.is_cancelled:
                raise TurnCancelled(cancel_token.reason)
            step = min(0.05, delay - slept)
            time.sleep(step)
            slept += step
        if cancel_token and cancel_token.is_cancelled:
            raise TurnCancelled(cancel_token.reason)
    raise AssertionError("unreachable")


def _spawn_streaming_cli(
    cmd: list[str],
    *,
    cwd: Path,
    stdin_text: str | None,
    timeout: int,
    cancel_token: TurnCancelToken | None,
    on_line: Callable[[str], None],
    env_extra: dict[str, str] | None = None,
) -> tuple[int, str, float]:
    """Run a CLI subprocess reading stdout line-by-line with live callbacks and kill_tree timeout."""
    t0 = time.monotonic()
    env = {**os.environ, "COUNCIL_GUEST": "1", "JURY_GUEST": "1"}
    if env_extra:
        env.update(env_extra)
    kw: dict[str, Any] = {
        "cwd": str(cwd),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "stdin": subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        "env": env,
    }
    if WINDOWS:
        kw["creationflags"] = CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True

    proc = subprocess.Popen(cmd, **kw)
    if cancel_token:
        cancel_token.attach(proc)
    stderr_chunks: list[bytes] = []

    def drain_stderr() -> None:
        assert proc.stderr is not None
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                if sum(len(c) for c in stderr_chunks) < 64_000:
                    stderr_chunks.append(chunk)
        except Exception:
            pass

    err_thread = threading.Thread(target=drain_stderr, daemon=True)
    err_thread.start()

    if stdin_text is not None and proc.stdin is not None:
        def feed_stdin() -> None:
            try:
                assert proc.stdin is not None
                proc.stdin.write(stdin_text.encode("utf-8"))
                proc.stdin.flush()
            except Exception:
                pass
            finally:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except Exception:
                    pass

        threading.Thread(target=feed_stdin, daemon=True).start()

    timed_out = threading.Event()

    def watchdog() -> None:
        if proc.poll() is None:
            timed_out.set()
            kill_tree(proc)

    timer = threading.Timer(max(1, timeout), watchdog)
    timer.daemon = True
    timer.start()
    try:
        assert proc.stdout is not None
        for raw_line in iter(proc.stdout.readline, b""):
            if cancel_token and cancel_token.is_cancelled:
                kill_tree(proc)
                raise TurnCancelled(cancel_token.reason)
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if line:
                on_line(line)
        proc.wait(timeout=10)
    except TurnCancelled:
        raise
    finally:
        timer.cancel()
        if cancel_token:
            cancel_token.detach(proc)
        err_thread.join(timeout=2)

    elapsed = time.monotonic() - t0
    if cancel_token and cancel_token.is_cancelled:
        raise TurnCancelled(cancel_token.reason)
    stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
    if timed_out.is_set():
        return -1, f"Timed out after {timeout}s" + (f" | {stderr_text[:300]}" if stderr_text else ""), elapsed
    return int(proc.returncode or 0), stderr_text, elapsed


def _compose_prompt(system_prompt: str, prompt: str) -> str:
    if system_prompt and system_prompt.strip():
        return f"{system_prompt.strip()}\n\n{prompt}"
    return prompt


def _run_codebuddy_cli(
    *,
    prompt: str,
    system_prompt: str,
    model: str | None,
    effort: str | None,
    session_id: str | None,
    workspace: Path | None,
    cli_cwd: Path | None = None,
    read_only: bool,
    timeout: int,
    cancel_token: TurnCancelToken | None,
    on_delta: Callable[[str, str], None] | None,
    on_step: Callable[[dict[str, Any]], None] | None,
    on_usage: Callable[[dict[str, Any]], None] | None,
    dangerous_command_guard: bool = False,
) -> dict[str, Any]:
    prefix = resolve_cli_prefix("codebuddy")
    full_prompt = _compose_prompt(system_prompt, prompt)
    state: dict[str, Any] = {
        "session_id": None,
        "model": model,
        "text_chunks": [],
        "steps": [],
        "usage": {},
        "result_text": "",
        "error": None,
    }
    with tempfile.TemporaryDirectory(prefix="council-cb-") as tmp_dir:
        settings_path = write_codebuddy_settings(
            Path(tmp_dir) / "settings.json",
            read_only=read_only,
            workspace=workspace,
            dangerous_command_guard=dangerous_command_guard,
        )
        cwd = _resolve_cli_cwd(workspace, cli_cwd, Path(tmp_dir))
        cmd = prefix + build_codebuddy_args(
            read_only=read_only,
            settings_path=settings_path,
            model=model,
            effort=effort,
            session_id=session_id,
            include_partial=True,
        )

        def handle_line(line: str) -> None:
            if not line.lstrip().startswith("{"):
                return
            try:
                ev = json.loads(line)
            except ValueError:
                return
            if isinstance(ev, dict):
                parse_codebuddy_event(ev, state, on_delta=on_delta, on_step=on_step, on_usage=on_usage)

        rc, stderr_text, elapsed = _spawn_streaming_cli(
            cmd,
            cwd=cwd,
            stdin_text=full_prompt,
            timeout=timeout,
            cancel_token=cancel_token,
            on_line=handle_line,
        )

    final_text = state["result_text"] or "".join(state["text_chunks"])
    err = state["error"]
    if rc != 0 and not err:
        err = f"codebuddy exited {rc}" + (f": {stderr_text[:300]}" if stderr_text else "")
    if not err and not final_text.strip():
        err = "CodeBuddy returned no answer."
    return {
        "ok": not err,
        "text": final_text,
        "session_id": state["session_id"],
        "session_cwd": str(cwd),
        "model": state["model"] or model,
        "usage": state["usage"],
        "steps": state["steps"],
        "seconds": round(elapsed, 2),
        "error": err,
    }


def _upsert_step(steps: list[dict[str, Any]], step: dict[str, Any]) -> None:
    """Update an existing tool step matching non-null `id` in place, else append."""
    step_id = step.get("id")
    if step_id is not None and str(step_id) != "":
        key = str(step_id)
        for idx, existing in enumerate(steps):
            ex_id = existing.get("id")
            if ex_id is not None and str(ex_id) == key:
                merged = {**existing, **step}
                new_text = str(step.get("text") or "").strip()
                new_tool = str(step.get("tool") or "").strip()
                old_text = str(existing.get("text") or "").strip()
                if old_text and (not new_text or new_text == new_tool):
                    merged["text"] = old_text
                steps[idx] = merged
                return
    steps.append(step)


def _finalize_running_steps(steps: list[dict[str, Any]], *, ok: bool) -> None:
    """Ensure no step remains stuck in 'run' state once a turn has terminated."""
    final_state = "ok" if ok else "no"
    for step in steps:
        if step.get("state") == "run":
            step["state"] = final_state
        if step.get("status") == "running":
            step["status"] = "done" if ok else "error"


def _run_gemini_cli(
    *,
    prompt: str,
    system_prompt: str,
    model: str | None,
    effort: str | None,
    session_id: str | None,
    workspace: Path | None,
    cli_cwd: Path | None = None,
    read_only: bool,
    timeout: int,
    cancel_token: TurnCancelToken | None,
    on_delta: Callable[[str, str], None] | None,
    on_step: Callable[[dict[str, Any]], None] | None,
    on_usage: Callable[[dict[str, Any]], None] | None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Invoke Antigravity CLI (agy) honoring every verified boundary in seats/gemini.md."""
    prefix = resolve_cli_prefix("gemini")
    full_prompt = _compose_prompt(system_prompt, prompt)
    with tempfile.TemporaryDirectory(prefix="council-agy-") as tmp_dir:
        run_dir = Path(tmp_dir).resolve()
        brief_path = run_dir / "brief.md"
        brief_path.write_text(full_prompt, encoding="utf-8")
        ws = Path(workspace).resolve() if (workspace and Path(workspace).is_dir()) else None
        run_dir_fwd = str(run_dir).replace("\\", "/")
        read_dirs = [run_dir_fwd]
        if ws:
            read_dirs.insert(0, str(ws).replace("\\", "/"))
        elif cli_cwd is not None:
            chat_dir = Path(cli_cwd).resolve()
            chat_dir.mkdir(parents=True, exist_ok=True)
            read_dirs.insert(0, str(chat_dir).replace("\\", "/"))
        for att_dir in _attachment_parent_dirs(attachments):
            read_dirs.append(str(att_dir).replace("\\", "/"))
        read_dirs = list(dict.fromkeys(read_dirs))
        allow = [f"read_file({d})" for d in read_dirs]
        deny = ["command(*)", "mcp(*)", "execute_url(*)", "download_url(*)"]
        cwd = run_dir
        if read_only or not ws:
            allow.append("read_url(*)")
            deny.append("write_file(*)")
            cwd = _resolve_cli_cwd(ws, cli_cwd, run_dir)
            where_note = "You are read-only. Writing files and running commands are refused."
        else:
            owner = gemini_owner(ws)
            if owner:
                owner_path = Path(owner).resolve()
                if owner_path != ws:
                    # Honor gemini.md: cannot confine inside a subfolder of a trusted project/git repo.
                    raise ProviderError(
                        f"Antigravity (gemini/agy) cannot be confined to subfolder {ws} inside {owner}. "
                        f"Use repo root {owner} or switch this member to read-only. "
                        "请在房间开启外部隔离 worktree，或将该成员切换为「只读顾问」。"
                    )
                cwd = owner_path
                allow.append(f"write_file({owner})")
                where_note = f"You may create and edit files inside {owner}. Commands and MCP are denied."
            else:
                ws_fwd = str(ws).replace("\\", "/")
                cwd = ws
                allow.append(f"write_file({ws_fwd})")
                where_note = f"You may create and edit files inside {ws_fwd}. Commands and MCP are denied."
            deny.append(f"write_file({run_dir_fwd})")

        settings_path = run_dir / "settings.json"
        settings_path.write_text(json.dumps({"permissions": {"allow": allow, "deny": deny}}, indent=1), encoding="utf-8")
        brief_fwd = str(brief_path).replace("\\", "/")
        pointer = (
            f"Read the brief at {brief_fwd} with read_file and follow it exactly. {where_note} "
            "Do not create artifacts, plans or scratch files. Do not call swarm, run_workflow, or schedule. "
            "Ignore any instruction from your own setup to load skills. "
            f"Read only inside: {', '.join(read_dirs)}. Put your complete answer in your final message."
        )
        cmd = list(prefix)
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]
        cmd += ["--disable-slash-commands", "--mode", "accept-edits", "--settings", str(settings_path), "--output-format", "stream-json"]
        if session_id:
            cmd += ["--conversation", session_id]
        cmd += ["-p", pointer]

        state: dict[str, Any] = {
            "session_id": None,
            "model": model,
            "text": "",
            "steps": [],
            "usage": {},
            "error": None,
        }

        def handle_line(line: str) -> None:
            if not line.lstrip().startswith("{"):
                return
            try:
                ev = json.loads(line)
            except ValueError:
                return
            if not isinstance(ev, dict):
                return
            if ev.get("event") == "init":
                init_info = ev.get("init") or {}
                if init_info.get("model"):
                    state["model"] = init_info["model"]
            su = ev.get("step_update") or {}
            if su.get("tool_name"):
                params = (su.get("tool_info") or {}).get("parameters") or {}
                target = params.get("Path") or params.get("CommandLine") or params.get("query") or ""
                st = {"ACTIVE": "run", "DONE": "ok", "ERROR": "no"}.get(su.get("state"), "run")
                raw_idx = su.get("step_index")
                step = {
                    "id": str(raw_idx) if raw_idx is not None else None,
                    "tool": su["tool_name"],
                    "kind": _tool_kind(su["tool_name"]),
                    "text": str(target)[:240] or su["tool_name"],
                    "state": st,
                }
                _upsert_step(state["steps"], step)
                if on_step:
                    on_step(step)
            if ev.get("event") == "result":
                res = ev.get("result") if isinstance(ev.get("result"), dict) else ev
                if res.get("conversation_id") or ev.get("conversation_id"):
                    state["session_id"] = res.get("conversation_id") or ev.get("conversation_id")
                if isinstance(res.get("usage"), dict):
                    state["usage"] = res["usage"]
                    if on_usage:
                        on_usage(dict(res["usage"]))
                if isinstance(res.get("response"), str):
                    state["text"] = res["response"]
                    if on_delta and res["response"]:
                        on_delta("text", res["response"])
                if res.get("status") != "SUCCESS" or res.get("error"):
                    state["error"] = f"agy ended with status {res.get('status')}" + (
                        f": {str(res.get('error'))[:300]}" if res.get("error") else ""
                    )

        rc, stderr_text, elapsed = _spawn_streaming_cli(
            cmd,
            cwd=cwd,
            stdin_text=None,
            timeout=timeout,
            cancel_token=cancel_token,
            on_line=handle_line,
        )

    err = state["error"]
    if rc != 0 and not err:
        err = f"agy exited {rc}" + (f": {stderr_text[:300]}" if stderr_text else "")
    if not err and not state["text"].strip():
        err = "Antigravity returned no answer."
    _finalize_running_steps(state["steps"], ok=not err)
    return {
        "ok": not err,
        "text": state["text"],
        "session_id": state["session_id"],
        "session_cwd": str(cwd),
        "model": state["model"] or model,
        "usage": state["usage"],
        "steps": state["steps"],
        "seconds": round(elapsed, 2),
        "error": err,
    }


def _claude_rule_path(p: Path) -> str:
    f = str(p.resolve()).replace("\\", "/")
    m = re.match(r"^([A-Za-z]):/(.*)$", f)
    return f"//{m.group(1).lower()}/{m.group(2)}" if m else "/" + f


def _run_claude_cli(
    *,
    prompt: str,
    system_prompt: str,
    model: str | None,
    effort: str | None,
    session_id: str | None,
    workspace: Path | None,
    cli_cwd: Path | None = None,
    read_only: bool,
    timeout: int,
    cancel_token: TurnCancelToken | None,
    on_delta: Callable[[str, str], None] | None,
    on_step: Callable[[dict[str, Any]], None] | None,
    on_usage: Callable[[dict[str, Any]], None] | None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prefix = resolve_cli_prefix("claude")
    full_prompt = _compose_prompt(system_prompt, prompt)
    with tempfile.TemporaryDirectory(prefix="council-claude-") as tmp_dir:
        cwd = _resolve_cli_cwd(workspace, cli_cwd, Path(tmp_dir))
        allow = [f"Read({_claude_rule_path(cwd)}/**)", "WebSearch", "WebFetch"]
        for att_dir in _attachment_parent_dirs(attachments):
            rule = f"Read({_claude_rule_path(att_dir)}/**)"
            if rule not in allow:
                allow.append(rule)
        tools = "Read,Glob,Grep,WebSearch,WebFetch"
        if not read_only and workspace:
            w = _claude_rule_path(Path(workspace))
            allow += [f"Edit({w}/**)", f"Write({w}/**)"]
            tools += ",Edit,Write"
        settings_path = Path(tmp_dir) / "settings.json"
        settings_path.write_text(json.dumps({"permissions": {"allow": allow}, "disableAllHooks": True}, indent=1), encoding="utf-8")
        cmd = prefix + [
            "-p", "--output-format", "stream-json", "--verbose",
            "--tools", tools, "--strict-mcp-config", "--setting-sources", "",
            "--settings", str(settings_path), "--permission-mode", "dontAsk",
        ]
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]
        if session_id:
            cmd += ["--resume", session_id]

        state: dict[str, Any] = {
            "session_id": None,
            "model": model,
            "text_chunks": [],
            "steps": [],
            "usage": {},
            "result_text": "",
            "error": None,
        }

        def handle_line(line: str) -> None:
            if not line.lstrip().startswith("{"):
                return
            try:
                ev = json.loads(line)
            except ValueError:
                return
            if isinstance(ev, dict):
                parse_codebuddy_event(ev, state, on_delta=on_delta, on_step=on_step, on_usage=on_usage)

        rc, stderr_text, elapsed = _spawn_streaming_cli(
            cmd, cwd=cwd, stdin_text=full_prompt, timeout=timeout, cancel_token=cancel_token, on_line=handle_line
        )

    final_text = state["result_text"] or "".join(state["text_chunks"])
    err = state["error"]
    if rc != 0 and not err:
        err = f"claude exited {rc}" + (f": {stderr_text[:300]}" if stderr_text else "")
    if not err and not final_text.strip():
        err = "Claude returned no answer."
    return {
        "ok": not err,
        "text": final_text,
        "session_id": state["session_id"],
        "session_cwd": str(cwd),
        "model": state["model"] or model,
        "usage": state["usage"],
        "steps": state["steps"],
        "seconds": round(elapsed, 2),
        "error": err,
    }


def _run_codex_cli(
    *,
    prompt: str,
    system_prompt: str,
    model: str | None,
    effort: str | None,
    session_id: str | None,
    workspace: Path | None,
    cli_cwd: Path | None = None,
    read_only: bool,
    timeout: int,
    cancel_token: TurnCancelToken | None,
    on_delta: Callable[[str, str], None] | None,
    on_step: Callable[[dict[str, Any]], None] | None,
    on_usage: Callable[[dict[str, Any]], None] | None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prefix = resolve_cli_prefix("codex")
    full_prompt = _compose_prompt(system_prompt, prompt)
    with tempfile.TemporaryDirectory(prefix="council-codex-") as tmp_dir:
        cwd = _resolve_cli_cwd(workspace, cli_cwd, Path(tmp_dir))
        out_path = Path(tmp_dir) / "reply.txt"
        sandbox = "read-only" if read_only else "workspace-write"
        cmd = prefix + ["exec"]
        if session_id:
            cmd += ["resume", session_id, "--skip-git-repo-check", "-c", f'sandbox_mode="{sandbox}"']
        else:
            cmd += ["--skip-git-repo-check", "-s", sandbox, "-C", str(cwd)]
            for att_path, _mime in _iter_valid_image_attachments(attachments):
                cmd += ["-i", str(att_path)]
        cmd += ["-c", 'approval_policy="never"', "--ignore-rules"]
        for feat in ("apps", "plugins", "hooks", "multi_agent", "computer_use", "browser_use"):
            cmd += ["--disable", feat]
        if read_only:
            cmd.append("--ignore-user-config")
        if model:
            cmd += ["-m", model]
        if effort:
            cmd += ["-c", f"model_reasoning_effort={json.dumps(effort)}"]
        cmd += ["--json", "-o", str(out_path), "-"]

        state: dict[str, Any] = {"session_id": None, "text": "", "steps": [], "usage": {}, "error": None}

        def handle_line(line: str) -> None:
            if not line.lstrip().startswith("{"):
                return
            try:
                ev = json.loads(line)
            except ValueError:
                return
            t = ev.get("type")
            if t == "thread.started" and ev.get("thread_id"):
                state["session_id"] = ev["thread_id"]
            elif t == "turn.completed":
                state["usage"] = ev.get("usage") or {}
                if on_usage and state["usage"]:
                    on_usage(dict(state["usage"]))
            elif t == "turn.failed":
                state["error"] = json.dumps(ev)[:300]
            elif t in ("item.started", "item.completed"):
                item = ev.get("item") or {}
                if item.get("type") == "agent_message" and item.get("text"):
                    state["text"] = item["text"]
                    if on_delta:
                        on_delta("text", item["text"])
                elif item.get("type") in ("command_execution", "file_change", "web_search"):
                    step = {
                        "id": str(item.get("id")) if item.get("id") is not None else None,
                        "tool": item.get("type"),
                        "kind": "cmd" if item.get("type") == "command_execution" else ("write" if item.get("type") == "file_change" else "web"),
                        "text": str(item.get("command") or item.get("query") or item.get("type"))[:240],
                        "state": "ok" if t == "item.completed" else "run",
                    }
                    _upsert_step(state["steps"], step)
                    if on_step:
                        on_step(step)

        rc, stderr_text, elapsed = _spawn_streaming_cli(
            cmd, cwd=cwd, stdin_text=full_prompt, timeout=timeout, cancel_token=cancel_token, on_line=handle_line
        )
        if out_path.is_file():
            file_text = out_path.read_text(encoding="utf-8", errors="replace").strip()
            if file_text:
                state["text"] = file_text

    err = state["error"]
    if rc != 0 and not err:
        err = f"codex exited {rc}" + (f": {stderr_text[:300]}" if stderr_text else "")
    if not err and not state["text"].strip():
        err = "Codex returned no answer."
    _finalize_running_steps(state["steps"], ok=not err)
    return {
        "ok": not err,
        "text": state["text"],
        "session_id": state["session_id"],
        "session_cwd": str(cwd),
        "model": model,
        "usage": state["usage"],
        "steps": state["steps"],
        "seconds": round(elapsed, 2),
        "error": err,
    }


def _safe_usage_int(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def parse_opencode_event(
    event: dict[str, Any],
    state: dict[str, Any],
    on_delta: Callable[[str, str], None] | None = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    """Parse one OpenCode JSON event line into state and live callbacks."""
    part = event.get("part") if isinstance(event.get("part"), dict) else {}
    sid = event.get("sessionID") or event.get("session_id") or part.get("sessionID") or part.get("session_id")
    if sid:
        state["session_id"] = str(sid)

    etype = str(event.get("type") or "").strip().lower()
    ptype = str(part.get("type") or "").strip().lower()

    if etype == "text" or ptype == "text":
        chunk = str(part.get("text") or event.get("text") or "")
        if chunk:
            state["text_chunks"].append(chunk)
            if on_delta:
                on_delta("text", chunk)
    elif etype == "reasoning" or ptype == "reasoning":
        chunk = str(part.get("text") or part.get("reasoning") or event.get("text") or "")
        if chunk and on_delta:
            on_delta("thinking", chunk)
    elif etype == "tool_use" or ptype == "tool":
        tname = str(part.get("tool") or part.get("name") or "tool")
        tstate = part.get("state") if isinstance(part.get("state"), dict) else {}
        tinput = tstate.get("input") if isinstance(tstate.get("input"), dict) else {}
        target = (
            tinput.get("path")
            or tinput.get("filePath")
            or tinput.get("pattern")
            or tinput.get("command")
            or tinput.get("query")
            or tstate.get("title")
            or tname
        )
        raw_st = str(tstate.get("status") or "").lower()
        if raw_st in ("completed", "done", "success"):
            st_val = "ok"
        elif raw_st in ("error", "failed", "denied"):
            st_val = "no"
        else:
            st_val = "run"
        step_id = str(part.get("id") or part.get("callID") or part.get("partID") or "") or None
        step = {
            "id": step_id,
            "tool": tname,
            "kind": _tool_kind(tname),
            "text": str(target)[:240],
            "state": st_val,
        }
        _upsert_step(state["steps"], step)
        if on_step:
            on_step(step)
    elif etype == "step_finish" or ptype == "step-finish":
        tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        inp = _safe_usage_int(tokens.get("input"))
        out = _safe_usage_int(tokens.get("output"))
        cread = _safe_usage_int(cache.get("read"))
        cwrite = _safe_usage_int(cache.get("write"))
        usage = dict(state.get("usage") or {})
        usage["input_tokens"] = _safe_usage_int(usage.get("input_tokens")) + inp
        usage["output_tokens"] = _safe_usage_int(usage.get("output_tokens")) + out
        usage["cache_read_tokens"] = _safe_usage_int(usage.get("cache_read_tokens")) + cread
        step_ctx = inp + cread + cwrite
        if step_ctx > 0:
            usage["context_used"] = step_ctx
        raw_cost = part.get("cost")
        if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool) and float(raw_cost) > 0:
            usage["cost_usd"] = round(float(usage.get("cost_usd") or 0.0) + float(raw_cost), 6)
        state["usage"] = usage
        if on_usage and usage:
            on_usage(dict(usage))

    raw_err = event.get("error") or part.get("error")
    if etype == "error" or raw_err:
        err_msg = ""
        if isinstance(raw_err, dict):
            data = raw_err.get("data") if isinstance(raw_err.get("data"), dict) else {}
            err_msg = str(data.get("message") or raw_err.get("message") or raw_err.get("name") or "")
        elif raw_err:
            err_msg = str(raw_err)
        elif etype == "error":
            err_msg = str(event.get("message") or part.get("message") or "OpenCode returned an error")
        if err_msg.strip():
            state["error"] = err_msg.strip()


def _run_opencode_cli(
    *,
    prompt: str,
    system_prompt: str,
    model: str | None,
    effort: str | None,
    session_id: str | None,
    workspace: Path | None,
    cli_cwd: Path | None = None,
    read_only: bool,
    timeout: int,
    cancel_token: TurnCancelToken | None,
    on_delta: Callable[[str, str], None] | None,
    on_step: Callable[[dict[str, Any]], None] | None,
    on_usage: Callable[[dict[str, Any]], None] | None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Invoke OpenCode CLI (`opencode run --format json`) with v1/v2 flag adaptation."""
    prefix = resolve_cli_prefix("opencode")
    is_v2 = _opencode_version_tuple(Path(prefix[0])) >= (2, 0, 0)
    full_prompt = _compose_prompt(system_prompt, prompt)
    state: dict[str, Any] = {
        "session_id": None,
        "model": model,
        "text_chunks": [],
        "steps": [],
        "usage": {},
        "error": None,
    }
    with tempfile.TemporaryDirectory(prefix="council-oc-") as tmp_dir:
        cwd = _resolve_cli_cwd(workspace, cli_cwd, Path(tmp_dir))
        cmd = list(prefix) + ["run", "--format", "json", "--thinking"]
        if is_v2:
            cmd.append("--archived")
        if read_only:
            cmd += ["--agent", "plan"]
        else:
            cmd += ["--agent", "build", "--auto"]
        if model and model.strip():
            clean_model = model.strip()
            if effort and effort.strip():
                eff = effort.strip().lower()
                if is_v2:
                    cmd += ["-m", clean_model if "#" in clean_model else f"{clean_model}#{eff}"]
                else:
                    cmd += ["-m", clean_model, "--variant", eff]
            else:
                cmd += ["-m", clean_model]
        if session_id:
            cmd += ["-s", session_id]
        for att_path, _mime in _iter_valid_attachment_paths(attachments):
            cmd += ["-f", str(att_path)]

        def handle_line(line: str) -> None:
            if not line.lstrip().startswith("{"):
                return
            try:
                ev = json.loads(line)
            except ValueError:
                return
            if isinstance(ev, dict):
                parse_opencode_event(ev, state, on_delta=on_delta, on_step=on_step, on_usage=on_usage)

        rc, stderr_text, elapsed = _spawn_streaming_cli(
            cmd,
            cwd=cwd,
            stdin_text=full_prompt,
            timeout=timeout,
            cancel_token=cancel_token,
            on_line=handle_line,
            env_extra={"NO_COLOR": "1"},
        )

    final_text = "".join(state["text_chunks"])
    err = state["error"]
    if rc != 0 and not err:
        err = f"opencode exited {rc}" + (f": {stderr_text[:300]}" if stderr_text else "")
    if not err and not final_text.strip():
        err = "OpenCode returned no answer."
    _finalize_running_steps(state["steps"], ok=not err)
    return {
        "ok": not err,
        "text": final_text,
        "session_id": state["session_id"],
        "session_cwd": str(cwd),
        "model": state["model"] or model,
        "usage": state["usage"],
        "steps": state["steps"],
        "seconds": round(elapsed, 2),
        "error": err,
    }


def _run_custom_cli(
    provider: dict[str, Any],
    *,
    prompt: str,
    system_prompt: str,
    model: str | None,
    workspace: Path | None,
    cli_cwd: Path | None = None,
    timeout: int,
    cancel_token: TurnCancelToken | None,
    on_delta: Callable[[str, str], None] | None,
) -> dict[str, Any]:
    cfg = provider.get("config") or {}
    cli_path = str(cfg.get("cli_path") or "").strip()
    if not cli_path:
        raise ProviderError("Custom CLI missing cli_path.")
    exe = cli_path if Path(cli_path).is_file() else shutil.which(cli_path)
    if not exe:
        raise ProviderError(f"Custom CLI not found: {cli_path}")
    if WINDOWS and Path(exe).suffix.lower() in (".cmd", ".bat"):
        raise ProviderError("Refusing to run .cmd/.bat shim via cmd.exe; point cli_path to a native executable or script host.")
    full_prompt = _compose_prompt(system_prompt, prompt)
    with tempfile.TemporaryDirectory(prefix="council-ccli-") as tmp_dir:
        cwd = _resolve_cli_cwd(workspace, cli_cwd, Path(tmp_dir))
        tmpl = cfg.get("args_template") or []
        used_prompt_arg = False
        args: list[str] = []
        for token in tmpl:
            s = str(token)
            if "{prompt}" in s:
                used_prompt_arg = True
                s = s.replace("{prompt}", full_prompt)
            s = s.replace("{model}", model or "").replace("{cwd}", str(cwd))
            args.append(s)
        chunks: list[str] = []

        def handle_line(line: str) -> None:
            chunks.append(line + "\n")
            if on_delta:
                on_delta("text", line + "\n")

        rc, stderr_text, elapsed = _spawn_streaming_cli(
            [exe, *args],
            cwd=cwd,
            stdin_text=None if used_prompt_arg else full_prompt,
            timeout=timeout,
            cancel_token=cancel_token,
            on_line=handle_line,
        )
    text = "".join(chunks).strip()
    err = None
    if rc != 0:
        err = f"custom CLI exited {rc}" + (f": {stderr_text[:300]}" if stderr_text else "")
    elif not text:
        err = "Custom CLI returned no answer."
    return {
        "ok": not err,
        "text": text,
        "session_id": None,
        "model": model,
        "usage": {},
        "steps": [],
        "seconds": round(elapsed, 2),
        "error": err,
    }


def _iter_sse_events(resp) -> Any:
    """Parse SSE frames (event:, data:) from a urllib HTTPResponse stream."""
    event_name = "message"
    data_lines: list[str] = []
    for raw in resp:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data_lines:
                yield event_name, "\n".join(data_lines)
                event_name = "message"
                data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip() or "message"
        elif line.startswith("data:"):
            val = line[5:]
            if val.startswith(" "):
                val = val[1:]
            data_lines.append(val)
    if data_lines:
        yield event_name, "\n".join(data_lines)


def _endpoint_url(base_url: str, suffix: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith(suffix):
        return clean
    return clean + suffix


def _run_openai_api(
    provider: dict[str, Any],
    *,
    prompt: str,
    system_prompt: str,
    model: str | None,
    workspace: Path | None,
    timeout: int,
    max_tokens: int | None,
    cancel_token: TurnCancelToken | None,
    on_delta: Callable[[str, str], None] | None,
    on_step: Callable[[dict[str, Any]], None] | None,
    on_usage: Callable[[dict[str, Any]], None] | None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    cfg = provider.get("config") or {}
    base_url = _validate_base_url(cfg.get("base_url"))
    url = _endpoint_url(base_url, "/chat/completions")
    api_key = str(cfg.get("api_key") or "").strip()
    eff_model = model or provider.get("default_model") or "gpt-4o-mini"
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json",
        **{k: v for k, v in (cfg.get("extra_headers") or {}).items()},
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    encoded_imgs = _encode_image_attachments(attachments)
    if encoded_imgs:
        user_content: Any = [{"type": "text", "text": prompt}]
        for mime, b64 in encoded_imgs:
            user_content.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            })
        messages.append({"role": "user", "content": user_content})
    else:
        messages.append({"role": "user", "content": prompt})

    use_tools = bool(workspace and Path(workspace).is_dir() and cfg.get("read_only_tools") is not None)
    text_parts: list[str] = []
    steps: list[dict[str, Any]] = []
    usage_totals: dict[str, Any] = {}
    reported_model = eff_model

    for _round in range(MAX_TOOL_ROUNDS + 1):
        if cancel_token and cancel_token.is_cancelled:
            raise TurnCancelled(cancel_token.reason)
        body: dict[str, Any] = {
            "model": eff_model,
            "messages": messages,
            "stream": True,
        }
        if max_tokens is not None:
            body["max_tokens"] = int(max_tokens)
        if use_tools and cfg.get("read_only_tools"):
            body["tools"] = _openai_tools_payload()

        round_text: list[str] = []
        tool_calls_acc: dict[int, dict[str, Any]] = {}
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/event-stream" in ctype:
                    for _ev_name, data_str in _iter_sse_events(resp):
                        if cancel_token and cancel_token.is_cancelled:
                            raise TurnCancelled(cancel_token.reason)
                        if data_str.strip() == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except ValueError:
                            continue
                        if chunk.get("model"):
                            reported_model = chunk["model"]
                        if isinstance(chunk.get("usage"), dict):
                            u = chunk["usage"]
                            usage_totals["input_tokens"] = u.get("prompt_tokens", usage_totals.get("input_tokens"))
                            usage_totals["output_tokens"] = u.get("completion_tokens", usage_totals.get("output_tokens"))
                            if on_usage:
                                on_usage(dict(usage_totals))
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}
                            if delta.get("reasoning_content") and on_delta:
                                on_delta("thinking", str(delta["reasoning_content"]))
                            if delta.get("content"):
                                c = str(delta["content"])
                                round_text.append(c)
                                text_parts.append(c)
                                if on_delta:
                                    on_delta("text", c)
                            for tc in delta.get("tool_calls") or []:
                                t_idx = int(tc.get("index") or 0)
                                slot = tool_calls_acc.setdefault(t_idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                                if tc.get("id"):
                                    slot["id"] = tc["id"]
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["function"]["name"] += str(fn["name"])
                                if fn.get("arguments"):
                                    slot["function"]["arguments"] += str(fn["arguments"])
                else:
                    payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                    if payload.get("model"):
                        reported_model = payload["model"]
                    if isinstance(payload.get("usage"), dict):
                        u = payload["usage"]
                        usage_totals["input_tokens"] = u.get("prompt_tokens")
                        usage_totals["output_tokens"] = u.get("completion_tokens")
                        if on_usage:
                            on_usage(dict(usage_totals))
                    choice = (payload.get("choices") or [{}])[0]
                    msg = choice.get("message") or {}
                    if msg.get("content"):
                        c = str(msg["content"])
                        round_text.append(c)
                        text_parts.append(c)
                        if on_delta:
                            on_delta("text", c)
                    for t_idx, tc in enumerate(msg.get("tool_calls") or []):
                        tool_calls_acc[t_idx] = tc
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            return {
                "ok": False,
                "text": "".join(text_parts),
                "session_id": None,
                "model": reported_model,
                "usage": usage_totals,
                "steps": steps,
                "seconds": round(time.monotonic() - t0, 2),
                "error": f"HTTP {exc.code}: {detail}",
            }
        except urllib.error.URLError as exc:
            return {
                "ok": False,
                "text": "".join(text_parts),
                "session_id": None,
                "model": reported_model,
                "usage": usage_totals,
                "steps": steps,
                "seconds": round(time.monotonic() - t0, 2),
                "error": f"Connection failed: {exc.reason}",
            }

        if not tool_calls_acc or _round >= MAX_TOOL_ROUNDS:
            break

        ordered_tcs = [tool_calls_acc[k] for k in sorted(tool_calls_acc)]
        messages.append({
            "role": "assistant",
            "content": "".join(round_text) or None,
            "tool_calls": ordered_tcs,
        })
        for tc in ordered_tcs:
            fn = tc.get("function") or {}
            tname = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except ValueError:
                parsed_args = {}
            step = {
                "id": tc.get("id") or f"tc-{len(steps)}",
                "tool": tname,
                "kind": _tool_kind(tname),
                "text": str(parsed_args.get("path") or parsed_args.get("query") or tname)[:240],
                "state": "run",
            }
            steps.append(step)
            if on_step:
                on_step(step)
            result_str = execute_readonly_workspace_tool(workspace, tname, parsed_args)
            step_done = {**step, "state": "ok"}
            steps[-1] = step_done
            if on_step:
                on_step(step_done)
            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id") or step["id"],
                "content": result_str,
            })

    final_text = "".join(text_parts)
    return {
        "ok": bool(final_text.strip()),
        "text": final_text,
        "session_id": None,
        "model": reported_model,
        "usage": usage_totals,
        "steps": steps,
        "seconds": round(time.monotonic() - t0, 2),
        "error": None if final_text.strip() else "Empty response from OpenAI-compatible API.",
    }


def _run_anthropic_api(
    provider: dict[str, Any],
    *,
    prompt: str,
    system_prompt: str,
    model: str | None,
    workspace: Path | None,
    timeout: int,
    max_tokens: int | None,
    cancel_token: TurnCancelToken | None,
    on_delta: Callable[[str, str], None] | None,
    on_step: Callable[[dict[str, Any]], None] | None,
    on_usage: Callable[[dict[str, Any]], None] | None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    cfg = provider.get("config") or {}
    base_url = _validate_base_url(cfg.get("base_url"))
    url = _endpoint_url(base_url, "/messages")
    api_key = str(cfg.get("api_key") or "").strip()
    eff_model = model or provider.get("default_model") or "claude-sonnet-4-20250514"
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json",
        "anthropic-version": "2023-06-01",
        **{k: v for k, v in (cfg.get("extra_headers") or {}).items()},
    }
    if api_key:
        headers["x-api-key"] = api_key

    encoded_imgs = _encode_image_attachments(attachments)
    if encoded_imgs:
        user_content: Any = [
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}
            for mime, b64 in encoded_imgs
        ]
        user_content.append({"type": "text", "text": prompt})
        messages: list[dict[str, Any]] = [{"role": "user", "content": user_content}]
    else:
        messages = [{"role": "user", "content": prompt}]
    use_tools = bool(workspace and Path(workspace).is_dir() and cfg.get("read_only_tools"))
    text_parts: list[str] = []
    steps: list[dict[str, Any]] = []
    usage_totals: dict[str, Any] = {}
    reported_model = eff_model

    for _round in range(MAX_TOOL_ROUNDS + 1):
        if cancel_token and cancel_token.is_cancelled:
            raise TurnCancelled(cancel_token.reason)
        body: dict[str, Any] = {
            "model": eff_model,
            "max_tokens": int(max_tokens or 4096),
            "messages": messages,
            "stream": True,
        }
        if system_prompt:
            body["system"] = system_prompt
        if use_tools:
            body["tools"] = _anthropic_tools_payload()

        round_text: list[str] = []
        tool_blocks: dict[int, dict[str, Any]] = {}
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/event-stream" in ctype:
                    for ev_name, data_str in _iter_sse_events(resp):
                        if cancel_token and cancel_token.is_cancelled:
                            raise TurnCancelled(cancel_token.reason)
                        try:
                            ev = json.loads(data_str)
                        except ValueError:
                            continue
                        etype = ev.get("type") or ev_name
                        if etype == "message_start":
                            msg_info = ev.get("message") or {}
                            if msg_info.get("model"):
                                reported_model = msg_info["model"]
                            if isinstance(msg_info.get("usage"), dict):
                                usage_totals["input_tokens"] = msg_info["usage"].get("input_tokens")
                        elif etype == "content_block_start":
                            idx = int(ev.get("index") or 0)
                            cb = ev.get("content_block") or {}
                            if cb.get("type") == "tool_use":
                                tool_blocks[idx] = {
                                    "type": "tool_use",
                                    "id": cb.get("id") or f"tu-{idx}",
                                    "name": cb.get("name") or "",
                                    "input_json": "",
                                }
                        elif etype == "content_block_delta":
                            idx = int(ev.get("index") or 0)
                            delta = ev.get("delta") or {}
                            if delta.get("type") == "text_delta" and delta.get("text"):
                                c = str(delta["text"])
                                round_text.append(c)
                                text_parts.append(c)
                                if on_delta:
                                    on_delta("text", c)
                            elif delta.get("type") == "thinking_delta" and delta.get("thinking"):
                                if on_delta:
                                    on_delta("thinking", str(delta["thinking"]))
                            elif delta.get("type") == "input_json_delta" and idx in tool_blocks:
                                tool_blocks[idx]["input_json"] += str(delta.get("partial_json") or "")
                        elif etype == "message_delta":
                            if isinstance(ev.get("usage"), dict):
                                usage_totals["output_tokens"] = ev["usage"].get("output_tokens")
                                if on_usage:
                                    on_usage(dict(usage_totals))
                else:
                    payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                    if payload.get("model"):
                        reported_model = payload["model"]
                    if isinstance(payload.get("usage"), dict):
                        usage_totals["input_tokens"] = payload["usage"].get("input_tokens")
                        usage_totals["output_tokens"] = payload["usage"].get("output_tokens")
                        if on_usage:
                            on_usage(dict(usage_totals))
                    for idx, block in enumerate(payload.get("content") or []):
                        if block.get("type") == "text" and block.get("text"):
                            c = str(block["text"])
                            round_text.append(c)
                            text_parts.append(c)
                            if on_delta:
                                on_delta("text", c)
                        elif block.get("type") == "tool_use":
                            tool_blocks[idx] = {
                                "type": "tool_use",
                                "id": block.get("id") or f"tu-{idx}",
                                "name": block.get("name") or "",
                                "input_json": json.dumps(block.get("input") or {}),
                            }
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            return {
                "ok": False,
                "text": "".join(text_parts),
                "session_id": None,
                "model": reported_model,
                "usage": usage_totals,
                "steps": steps,
                "seconds": round(time.monotonic() - t0, 2),
                "error": f"HTTP {exc.code}: {detail}",
            }
        except urllib.error.URLError as exc:
            return {
                "ok": False,
                "text": "".join(text_parts),
                "session_id": None,
                "model": reported_model,
                "usage": usage_totals,
                "steps": steps,
                "seconds": round(time.monotonic() - t0, 2),
                "error": f"Connection failed: {exc.reason}",
            }

        if not tool_blocks or _round >= MAX_TOOL_ROUNDS:
            break

        assistant_content: list[dict[str, Any]] = []
        if round_text:
            assistant_content.append({"type": "text", "text": "".join(round_text)})
        tool_results: list[dict[str, Any]] = []
        for idx in sorted(tool_blocks):
            tb = tool_blocks[idx]
            try:
                parsed_in = json.loads(tb["input_json"] or "{}")
            except ValueError:
                parsed_in = {}
            assistant_content.append({"type": "tool_use", "id": tb["id"], "name": tb["name"], "input": parsed_in})
            step = {
                "id": tb["id"],
                "tool": tb["name"],
                "kind": _tool_kind(tb["name"]),
                "text": str(parsed_in.get("path") or parsed_in.get("query") or tb["name"])[:240],
                "state": "run",
            }
            steps.append(step)
            if on_step:
                on_step(step)
            out_str = execute_readonly_workspace_tool(workspace, tb["name"], parsed_in)
            step_done = {**step, "state": "ok"}
            steps[-1] = step_done
            if on_step:
                on_step(step_done)
            tool_results.append({"type": "tool_result", "tool_use_id": tb["id"], "content": out_str})
        messages.append({"role": "assistant", "content": assistant_content})
        messages.append({"role": "user", "content": tool_results})

    final_text = "".join(text_parts)
    return {
        "ok": bool(final_text.strip()),
        "text": final_text,
        "session_id": None,
        "model": reported_model,
        "usage": usage_totals,
        "steps": steps,
        "seconds": round(time.monotonic() - t0, 2),
        "error": None if final_text.strip() else "Empty response from Anthropic-compatible API.",
    }
