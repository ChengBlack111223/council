"""DAG parallel Git worktree executor and cross-room canonical workspace locks."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import ctypes
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable

WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if WINDOWS else 0
MAX_MEMBER_DIFF_CHARS = 200 * 1024
COMPARE_ROOT_DIR = "council-compare"
COMPARE_SKIP_DIRS = {
    ".git",
    "council-compare",
    ".council-worktrees",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".next",
    "dist",
    "build",
    "target",
    ".gradle",
    ".idea",
    ".vs",
}
MAX_COMPARE_COPY_BYTES = 200 * 1024 * 1024
MAX_COMPARE_COPY_FILE_BYTES = 25 * 1024 * 1024
MAX_COMPARE_COPY_FILES = 5000
_WIN_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class WorktreeError(Exception):
    """Raised when workspace locking, DAG validation, or worktree operations fail."""


class WorkspaceLockTimeout(WorktreeError):
    """Raised when acquiring a workspace lock times out or hits a persistent permission error."""


class WorkspaceLockCancelled(WorktreeError):
    """Raised when waiting for a workspace lock is cancelled."""


def council_home() -> Path:
    return Path(os.environ.get("COUNCIL_HOME") or os.environ.get("JURY_HOME") or Path.home() / ".council")


def pid_alive(pid: int) -> bool:
    if pid <= 1:
        return False
    if WINDOWS:
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return bool(ok) and code.value == 259
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _canonical_lock_path(workspace: Path) -> Path:
    canon = os.path.normcase(os.path.realpath(str(workspace)))
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:24]
    return council_home() / "locks" / f"{digest}.lock"


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _sanitize_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", (value or "").strip()).strip("-.")[:48] or "room"


def _gemini_trusted_workspace_paths() -> list[Path]:
    """Load trusted workspace paths from ~/.gemini/antigravity-cli/settings.json."""
    settings_path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    raw = data.get("trustedWorkspaces")
    if not isinstance(raw, list):
        return []
    out: list[Path] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            continue
        try:
            out.append(Path(item.strip()).resolve())
        except (OSError, ValueError, RuntimeError):
            continue
    return out


def _has_confining_ancestor(candidate: Path, repo: Path | None = None) -> bool:
    """Return True if candidate overlaps repo or sits under a .git or trusted workspace root."""
    try:
        cand = Path(candidate).resolve()
    except (OSError, ValueError, RuntimeError):
        return True
    if repo is not None:
        try:
            repo_res = Path(repo).resolve()
        except (OSError, ValueError, RuntimeError):
            return True
        if cand == repo_res or _inside(cand, repo_res) or _inside(repo_res, cand):
            return True
    for parent in (cand, *cand.parents):
        try:
            if (parent / ".git").exists():
                return True
        except OSError:
            continue
    for tp in _gemini_trusted_workspace_paths():
        if cand == tp or tp in cand.parents:
            return True
    return False


def _is_dir_writable(path: Path) -> bool:
    """Check whether path (or its nearest existing ancestor) is a writable directory."""
    try:
        cur = Path(path).resolve()
    except (OSError, ValueError, RuntimeError):
        return False
    target: Path | None = None
    for cand in (cur, *cur.parents):
        try:
            if cand.exists():
                target = cand
                break
        except OSError:
            return False
    if target is None or not target.is_dir():
        return False
    try:
        if not os.access(target, os.W_OK | os.X_OK):
            return False
    except OSError:
        return False
    try:
        with tempfile.NamedTemporaryFile(dir=target, prefix=".council-probe-", delete=True):
            pass
    except OSError:
        return False
    return True


def _repo_worktree_bucket(repo: Path) -> str:
    """Return a deterministic bucket folder name for a repository."""
    repo_path = Path(repo)
    canon = os.path.normcase(os.path.realpath(str(repo_path)))
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:8]
    return f"{_sanitize_name(repo_path.name)[:24]}-{digest}"


def external_worktrees_root(repo: Path) -> Path:
    """Select a writable, non-confining root directory for external Git worktrees."""
    override = (os.environ.get("COUNCIL_WORKTREES_DIR") or "").strip()
    if override:
        return Path(override).resolve()
    home_base = (council_home() / "worktrees").resolve()
    repo_res = Path(repo).resolve()
    sibling_base = (repo_res.parent / ".council-worktrees").resolve() if repo_res.parent != repo_res else None
    custom_home = bool(os.environ.get("COUNCIL_HOME") or os.environ.get("JURY_HOME"))
    public_env = os.environ.get("PUBLIC")
    public_base = (
        (Path(public_env) / "CouncilWorktrees").resolve()
        if (WINDOWS and not custom_home and public_env)
        else None
    )
    for cand in (home_base, sibling_base, public_base):
        if cand is None:
            continue
        if not _has_confining_ancestor(cand, repo_res) and _is_dir_writable(cand):
            return cand
    return home_base


def _unlink_lock(lock_path: Path, retries: int = 50) -> None:
    """Unlink a lock file, retrying briefly on Windows sharing violations (WinError 32)."""
    for i in range(retries):
        try:
            lock_path.unlink(missing_ok=True)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if i == retries - 1:
                return
            time.sleep(0.005)
        except OSError:
            return


@contextmanager
def workspace_lock(
    workspace: Path | None,
    *,
    room_id: str = "",
    timeout: float | None = 0.0,
    cancel_event: threading.Event | None = None,
):
    """Acquire cross-room canonical workspace lock (~/.council/locks/<sha256[:24]>.lock)."""
    if not workspace:
        yield None
        return
    if cancel_event is not None and cancel_event.is_set():
        raise WorkspaceLockCancelled("Cancelled while waiting for workspace lock.")
    canon = os.path.normcase(os.path.realpath(str(workspace)))
    lock_path = _canonical_lock_path(workspace)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = f"{os.getpid()}\n{room_id}\n{canon}\n".encode("utf-8")
    deadline = None if timeout is None else (time.monotonic() + max(0.0, float(timeout)))
    acquired = False
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            acquired = True
            break
        except PermissionError:
            if cancel_event is not None and cancel_event.is_set():
                raise WorkspaceLockCancelled("Cancelled while waiting for workspace lock.")
            # Windows delete-pending or transient sharing violation while another holder unlocks.
            if deadline is None or time.monotonic() < deadline:
                time.sleep(0.02)
                continue
            raise WorkspaceLockTimeout(f"Could not acquire workspace lock for {workspace}.")
        except FileExistsError:
            existing_pid = 0
            existing_room = ""
            try:
                raw_text = lock_path.read_text(encoding="utf-8", errors="replace").strip()
                tokens = raw_text.split()
                existing_pid = int(tokens[0]) if tokens else 0
                lines = raw_text.splitlines()
                if len(lines) >= 2:
                    existing_room = lines[1].strip()
                elif len(tokens) >= 2:
                    existing_room = tokens[1].strip()
            except (OSError, ValueError, IndexError):
                existing_pid = 0
            if existing_pid and pid_alive(existing_pid):
                if cancel_event is not None and cancel_event.is_set():
                    raise WorkspaceLockCancelled("Cancelled while waiting for workspace lock.")
                if deadline is None or time.monotonic() < deadline:
                    time.sleep(0.05)
                    continue
                who = f"room '{existing_room}'" if existing_room else "another room"
                raise WorkspaceLockTimeout(
                    f"Workspace {workspace} is currently locked by {who} (pid {existing_pid})."
                )
            # Stale lock from dead process.
            _unlink_lock(lock_path)
            if deadline is not None and time.monotonic() >= deadline:
                # One immediate retry after clearing stale lock.
                try:
                    fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    try:
                        os.write(fd, payload)
                    finally:
                        os.close(fd)
                    acquired = True
                    break
                except (FileExistsError, PermissionError):
                    raise WorkspaceLockTimeout(f"Could not acquire workspace lock for {workspace}.")
    try:
        yield lock_path
    finally:
        if acquired:
            _unlink_lock(lock_path)


def _run_git(repo: Path, *args: str, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
    kw: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if WINDOWS:
        kw["creationflags"] = CREATE_NO_WINDOW
    proc = subprocess.run(["git", "-C", str(repo), *args], **kw)
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise WorktreeError(f"git {' '.join(args)} failed in {repo}: {detail}")
    return proc


def is_git_repo(workspace: Path | None) -> bool:
    if not workspace or not Path(workspace).is_dir():
        return False
    p = _run_git(Path(workspace), "rev-parse", "--is-inside-work-tree", check=False)
    return p.returncode == 0 and (p.stdout or "").strip().lower() == "true"


def is_git_repo_with_head(workspace: Path | None) -> bool:
    if not workspace or not Path(workspace).is_dir():
        return False
    p = _run_git(Path(workspace), "rev-parse", "--verify", "HEAD^{commit}", check=False)
    return p.returncode == 0


def ensure_git_repo(workspace: Path) -> dict[str, Any]:
    """Ensure workspace is an initialized Git repository with at least one HEAD commit."""
    ws = Path(workspace).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    if is_git_repo_with_head(ws):
        head = _run_git(ws, "rev-parse", "--verify", "HEAD^{commit}", check=False).stdout.strip() or None
        return {"initialized": False, "is_git": True, "head": head}
    if not is_git_repo(ws):
        init_proc = _run_git(ws, "init", "-b", "main", check=False)
        if init_proc.returncode != 0:
            _run_git(ws, "init")
    name_proc = _run_git(ws, "config", "user.name", check=False)
    if name_proc.returncode != 0 or not (name_proc.stdout or "").strip():
        _run_git(ws, "config", "--local", "user.name", "Council", check=False)
    email_proc = _run_git(ws, "config", "user.email", check=False)
    if email_proc.returncode != 0 or not (email_proc.stdout or "").strip():
        _run_git(ws, "config", "--local", "user.email", "council@local", check=False)
    _run_git(ws, "add", "-A", check=False)
    _run_git(ws, "commit", "--allow-empty", "-m", "Initial commit (Council)")
    head_sha = _run_git(ws, "rev-parse", "--verify", "HEAD^{commit}", check=False).stdout.strip() or None
    return {"initialized": True, "is_git": True, "head": head_sha}


def git_root(workspace: Path) -> Path:
    return Path(_run_git(workspace, "rev-parse", "--show-toplevel").stdout.strip()).resolve()


def _unmerged_files(repo: Path) -> list[str]:
    proc = _run_git(repo, "diff", "--name-only", "--diff-filter=U", check=False)
    if proc.returncode != 0:
        return []
    return [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]


def _merge_in_progress(repo: Path) -> bool:
    proc = _run_git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)
    return proc.returncode == 0


def build_dag_waves(steps: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Topologically group handoff steps into parallel waves respecting depends_on."""
    if not steps:
        return []
    by_idx: dict[int, dict[str, Any]] = {}
    ordered_indices: list[int] = []
    for pos, step in enumerate(steps, 1):
        idx = int(step.get("index") or pos)
        step["index"] = idx
        if idx in by_idx:
            raise WorktreeError(f"Duplicate step index {idx} in handoff DAG.")
        by_idx[idx] = step
        ordered_indices.append(idx)

    deps: dict[int, set[int]] = {}
    for idx in ordered_indices:
        raw = by_idx[idx].get("depends_on") or []
        if isinstance(raw, (int, str)):
            raw = [raw]
        parsed: set[int] = set()
        for d in raw:
            try:
                di = int(d)
            except (TypeError, ValueError) as exc:
                raise WorktreeError(f"Invalid depends_on value {d!r} in step {idx}.") from exc
            if di == idx:
                raise WorktreeError(f"Step {idx} cannot depend on itself.")
            if di not in by_idx:
                raise WorktreeError(f"Step {idx} depends on unknown step {di}.")
            parsed.add(di)
        deps[idx] = parsed

    done: set[int] = set()
    remaining = list(ordered_indices)
    waves: list[list[dict[str, Any]]] = []
    while remaining:
        ready = [idx for idx in remaining if deps[idx].issubset(done)]
        if not ready:
            raise WorktreeError(f"Cycle detected in handoff depends_on DAG involving steps {remaining}.")
        waves.append([by_idx[idx] for idx in ready])
        done.update(ready)
        remaining = [idx for idx in remaining if idx not in done]
    return waves


def _worktree_path(room_id: str, step_index: int, repo: Path | None = None) -> Path:
    safe = _sanitize_name(room_id)
    if repo is not None:
        return (external_worktrees_root(repo) / _repo_worktree_bucket(repo) / f"{safe}-step-{step_index}").resolve()
    return (council_home() / "worktrees" / f"{safe}-step-{step_index}").resolve()


def _branch_name(room_id: str, step_index: int) -> str:
    safe = _sanitize_name(room_id)
    return f"council/{safe}/step-{step_index}"


def _commit_worktree_changes(worktree: Path, message: str) -> str | None:
    status = _run_git(worktree, "status", "--porcelain", check=False)
    if status.returncode != 0 or not (status.stdout or "").strip():
        return None
    _run_git(worktree, "add", "-A", "--", ".")
    env_args = [
        "-c", "user.name=Council Agent",
        "-c", "user.email=agent@council.local",
    ]
    _run_git(worktree, *env_args, "commit", "-m", message)
    head = _run_git(worktree, "rev-parse", "HEAD").stdout.strip()
    return head or None


def _cleanup_worktree(repo: Path, wt_path: Path) -> None:
    if wt_path.exists():
        _run_git(repo, "worktree", "remove", "--force", str(wt_path), check=False)
        if wt_path.exists():
            shutil.rmtree(wt_path, ignore_errors=True)
    _run_git(repo, "worktree", "prune", check=False)


class WorktreeDagExecutor:
    """Execute Phase 2 steps across DAG waves with isolated git worktrees and conflict detection."""

    def __init__(
        self,
        *,
        room_id: str,
        workspace: Path | None,
        emit: Callable[[str, dict[str, Any]], None],
        use_worktrees: bool = True,
        max_workers: int = 4,
    ) -> None:
        self.room_id = room_id
        self.workspace = Path(workspace).resolve() if workspace else None
        self.emit = emit
        self.use_worktrees = use_worktrees
        self.max_workers = max(1, int(max_workers))
        self._merge_lock = threading.Lock()

    def execute(
        self,
        steps: list[dict[str, Any]],
        run_step: Callable[[dict[str, Any], Path | None], dict[str, Any]],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Run all steps in DAG waves. Returns summary dict with results, conflicts, and mode."""
        waves = build_dag_waves(steps)
        can_git_wt = bool(self.use_worktrees and self.workspace and is_git_repo_with_head(self.workspace))
        if self.use_worktrees and self.workspace and not can_git_wt:
            self.emit("worktree_progress", {
                "mode": "serial_fallback",
                "status": "info",
                "message": "Workspace is not a Git repository with HEAD; falling back to serial execution.",
            })

        if not can_git_wt:
            return self._execute_serial(waves, run_step, cancel_event)
        return self._execute_git_waves(waves, run_step, cancel_event)

    def _execute_serial(
        self,
        waves: list[list[dict[str, Any]]],
        run_step: Callable[[dict[str, Any], Path | None], dict[str, Any]],
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for wave_idx, wave in enumerate(waves, 1):
            for step in wave:
                if cancel_event and cancel_event.is_set():
                    step["status"] = "cancelled"
                    return {"mode": "serial", "results": results, "conflicts": [], "cancelled": True}
                step["status"] = "running"
                self.emit("worktree_progress", {
                    "mode": "serial",
                    "wave": wave_idx,
                    "step_index": step["index"],
                    "status": "running",
                    "path": str(self.workspace) if self.workspace else None,
                })
                res = run_step(step, self.workspace)
                results.append(res)
                if res.get("ok", True):
                    step["status"] = "done"
                    self.emit("worktree_progress", {
                        "mode": "serial",
                        "wave": wave_idx,
                        "step_index": step["index"],
                        "status": "done",
                    })
                else:
                    step["status"] = "failed"
                    self.emit("worktree_progress", {
                        "mode": "serial",
                        "wave": wave_idx,
                        "step_index": step["index"],
                        "status": "failed",
                        "error": res.get("error"),
                    })
        return {"mode": "serial", "results": results, "conflicts": [], "cancelled": False}

    def _execute_git_waves(
        self,
        waves: list[list[dict[str, Any]]],
        run_step: Callable[[dict[str, Any], Path | None], dict[str, Any]],
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        assert self.workspace is not None
        repo = git_root(self.workspace)
        results: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        failed_steps: set[int] = set()

        for wave_idx, wave in enumerate(waves, 1):
            if cancel_event and cancel_event.is_set():
                return {"mode": "worktree_dag", "results": results, "conflicts": conflicts, "cancelled": True}
            base_head = _run_git(repo, "rev-parse", "HEAD").stdout.strip()
            prepared: list[tuple[dict[str, Any], Path, str]] = []
            for step in wave:
                idx = step["index"]
                deps = {int(d) for d in (step.get("depends_on") or [])}
                if deps & failed_steps:
                    step["status"] = "skipped"
                    failed_steps.add(idx)
                    continue
                wt_path = _worktree_path(self.room_id, idx, repo=repo)
                branch = _branch_name(self.room_id, idx)
                if _inside(wt_path, repo) or _inside(repo, wt_path):
                    raise WorktreeError(f"Worktree path {wt_path} overlaps repository {repo}.")
                if wt_path.exists():
                    _cleanup_worktree(repo, wt_path)
                # Ensure branch name is fresh if re-running a step.
                existing_branch = _run_git(repo, "rev-parse", "--verify", f"refs/heads/{branch}", check=False)
                if existing_branch.returncode == 0:
                    branch = f"{branch}-{secrets.token_hex(2)}"
                wt_path.parent.mkdir(parents=True, exist_ok=True)
                self.emit("worktree_progress", {
                    "mode": "worktree_dag",
                    "wave": wave_idx,
                    "step_index": idx,
                    "status": "creating",
                    "branch": branch,
                    "worktree": str(wt_path),
                })
                _run_git(repo, "worktree", "add", "-b", branch, str(wt_path), base_head)
                step["worktree_path"] = str(wt_path)
                step["worktree_branch"] = branch
                step["branch"] = branch
                step["status"] = "running"
                prepared.append((step, wt_path, branch))

            wave_outcomes: dict[int, tuple[dict[str, Any], Path, str, dict[str, Any], str | None]] = {}

            def worker(item: tuple[dict[str, Any], Path, str]):
                step, wt_path, branch = item
                idx = step["index"]
                self.emit("worktree_progress", {
                    "mode": "worktree_dag",
                    "wave": wave_idx,
                    "step_index": idx,
                    "status": "running",
                    "branch": branch,
                    "worktree": str(wt_path),
                })
                try:
                    res = run_step(step, wt_path)
                except Exception as exc:
                    res = {"ok": False, "step_index": idx, "error": f"{type(exc).__name__}: {exc}"}
                commit_oid = None
                if res.get("ok", True):
                    self.emit("worktree_progress", {
                        "mode": "worktree_dag",
                        "wave": wave_idx,
                        "step_index": idx,
                        "status": "committing",
                        "branch": branch,
                    })
                    commit_oid = _commit_worktree_changes(
                        wt_path,
                        f"council({self.room_id}): step {idx} {step.get('title') or ''}".strip(),
                    )
                return idx, (step, wt_path, branch, res, commit_oid)

            workers = min(self.max_workers, max(1, len(prepared)))
            if workers == 1:
                for item in prepared:
                    idx, outcome = worker(item)
                    wave_outcomes[idx] = outcome
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(worker, item) for item in prepared]
                    for fut in as_completed(futures):
                        idx, outcome = fut.result()
                        wave_outcomes[idx] = outcome

            # Merge completed worktrees deterministically in step index order.
            merge_blocked = False
            for step, wt_path, branch in prepared:
                idx = step["index"]
                _, _, _, res, commit_oid = wave_outcomes[idx]
                results.append(res)
                if not res.get("ok", True):
                    step["status"] = "failed"
                    failed_steps.add(idx)
                    self.emit("worktree_progress", {
                        "mode": "worktree_dag",
                        "wave": wave_idx,
                        "step_index": idx,
                        "status": "failed",
                        "error": res.get("error"),
                    })
                    _cleanup_worktree(repo, wt_path)
                    continue
                if not commit_oid:
                    step["status"] = "done"
                    self.emit("worktree_progress", {
                        "mode": "worktree_dag",
                        "wave": wave_idx,
                        "step_index": idx,
                        "status": "merged",
                        "branch": branch,
                        "no_changes": True,
                    })
                    _cleanup_worktree(repo, wt_path)
                    continue
                if merge_blocked:
                    step["status"] = "pending_merge"
                    continue
                with self._merge_lock:
                    self.emit("worktree_progress", {
                        "mode": "worktree_dag",
                        "wave": wave_idx,
                        "step_index": idx,
                        "status": "merging",
                        "branch": branch,
                    })
                    merge_proc = _run_git(
                        repo,
                        "-c", "user.name=Council Agent",
                        "-c", "user.email=agent@council.local",
                        "merge", "--no-ff", "--no-edit",
                        "-m", f"council({self.room_id}): merge step {idx}",
                        branch,
                        check=False,
                    )
                    if merge_proc.returncode == 0:
                        step["status"] = "done"
                        step["merged_commit"] = _run_git(repo, "rev-parse", "HEAD").stdout.strip()
                        self.emit("worktree_progress", {
                            "mode": "worktree_dag",
                            "wave": wave_idx,
                            "step_index": idx,
                            "status": "merged",
                            "branch": branch,
                            "commit": step["merged_commit"],
                        })
                        _cleanup_worktree(repo, wt_path)
                    else:
                        unmerged = _unmerged_files(repo)
                        detail = (merge_proc.stderr or merge_proc.stdout).strip()[:800]
                        conflict = {
                            "step_index": idx,
                            "branch": branch,
                            "worktree": str(wt_path),
                            "files": unmerged,
                            "detail": detail,
                            "message": detail,
                            "status": "conflict",
                            "created_at": time.time(),
                        }
                        conflicts.append(conflict)
                        step["status"] = "conflict"
                        failed_steps.add(idx)
                        merge_blocked = True
                        self.emit("worktree_conflict", conflict)

            if merge_blocked:
                # Stop launching downstream waves until user resolves the active merge conflict.
                break

        return {
            "mode": "worktree_dag",
            "results": results,
            "conflicts": conflicts,
            "cancelled": False,
        }


def _safe_delete_branch(repo: Path, branch: str | None) -> None:
    """Force-delete a step branch while strictly protecting main/master and HEAD."""
    raw = (branch or "").strip()
    if not raw:
        return
    short = raw[len("refs/heads/"):] if raw.startswith("refs/heads/") else raw
    if short in ("main", "master"):
        return
    cur = (_run_git(repo, "branch", "--show-current", check=False).stdout or "").strip()
    if cur and short == cur:
        return
    _run_git(repo, "branch", "-D", short, check=False)


def _ensure_exclude_entry(repo: Path, entry: str = ".council-worktrees/") -> None:
    """Append entry to <git_common_dir>/info/exclude if absent (never edits .gitignore)."""
    proc = _run_git(repo, "rev-parse", "--git-common-dir", check=False)
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        proc = _run_git(repo, "rev-parse", "--git-dir")
    raw_dir = (proc.stdout or "").strip()
    git_dir = Path(raw_dir)
    if not git_dir.is_absolute():
        git_dir = (repo / git_dir).resolve()
    exclude_path = git_dir / "info" / "exclude"
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing = ""
    if exclude_path.is_file():
        existing = exclude_path.read_text(encoding="utf-8", errors="replace")
    norm_entry = entry.strip()
    if any(ln.strip() == norm_entry for ln in existing.splitlines()):
        return
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    exclude_path.write_text(f"{existing}{prefix}{norm_entry}\n", encoding="utf-8")


def _find_branch_worktree(repo: Path, branch: str) -> Path | None:
    """Return the resolved worktree path currently checking out branch, or None."""
    target = (branch or "").strip()
    if not target:
        return None
    if target.startswith("refs/heads/"):
        target = target[len("refs/heads/"):]
    target_ref = f"refs/heads/{target}"
    proc = _run_git(repo, "worktree", "list", "--porcelain", check=False)
    if proc.returncode != 0:
        return None
    cur_wt: str | None = None
    cur_branch: str | None = None
    for raw_line in (proc.stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            if cur_wt and cur_branch == target_ref:
                return Path(cur_wt).resolve()
            cur_wt = None
            cur_branch = None
            continue
        if line.startswith("worktree "):
            cur_wt = line[len("worktree "):].strip()
        elif line.startswith("branch "):
            cur_branch = line[len("branch "):].strip()
    if cur_wt and cur_branch == target_ref:
        return Path(cur_wt).resolve()
    return None


def ensure_member_worktree(
    workspace: Path,
    room_id: str,
    member_id: str,
    handle: str = "",
) -> dict[str, Any]:
    """Create or reuse a persistent external Git worktree and branch for a room member."""
    repo = git_root(Path(workspace))
    room_slug = _sanitize_name(room_id)
    mem_slug = _sanitize_name(handle or member_id)
    mem_dir_slug = _sanitize_name(member_id)
    branch = f"council/{room_slug}/{mem_slug}"
    wt_root = external_worktrees_root(repo)
    wt_path = (wt_root / _repo_worktree_bucket(repo) / room_slug / mem_dir_slug).resolve()

    if wt_path.is_dir() and (wt_path / ".git").exists():
        return {"worktree_path": str(wt_path), "worktree_branch": branch, "created": False}

    existing_wt = _find_branch_worktree(repo, branch)
    legacy_wt = (repo / ".council-worktrees" / room_slug / mem_dir_slug).resolve()
    if existing_wt is not None:
        if (
            existing_wt.is_dir()
            and (existing_wt / ".git").exists()
            and not _inside(existing_wt, repo)
            and not _has_confining_ancestor(existing_wt.parent, repo)
        ):
            return {"worktree_path": str(existing_wt), "worktree_branch": branch, "created": False}
        if existing_wt != repo:
            if existing_wt.is_dir() and (existing_wt / ".git").exists():
                try:
                    auto_commit_member_worktree(
                        existing_wt,
                        message="Council: auto-save before migrating worktree",
                    )
                except Exception:
                    pass
            _cleanup_worktree(repo, existing_wt)
            for parent_dir in (legacy_wt.parent, repo / ".council-worktrees", existing_wt.parent):
                try:
                    parent_dir.rmdir()
                except OSError:
                    pass

    _run_git(repo, "worktree", "prune", check=False)
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    branch_commit = _run_git(repo, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}", check=False)
    if branch_commit.returncode == 0:
        _run_git(repo, "worktree", "add", str(wt_path), branch)
    else:
        _run_git(repo, "worktree", "add", "-B", branch, str(wt_path), "HEAD")
    return {"worktree_path": str(wt_path), "worktree_branch": branch, "created": True}


def _safe_display_dir_name(raw: str, fallback: str = "member") -> str:
    """Sanitize a display name for readable Windows/POSIX directory names (preserving CJK)."""
    def _clean(value: str) -> str:
        s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", str(value or ""))
        s = re.sub(r"\s+", "-", s)
        s = re.sub(r"-+", "-", s)
        return s.strip(".- ")

    cleaned = _clean(raw) or _clean(fallback) or "member"
    stem = cleaned.split(".", 1)[0].upper()
    if cleaned.upper() in _WIN_RESERVED_NAMES or stem in _WIN_RESERVED_NAMES:
        cleaned = f"m-{cleaned}"
    cleaned = cleaned[:48].rstrip(".- ")
    return cleaned or "member"


def _resolve_compare_member_dir(
    workspace: Path,
    room_id: str,
    member_id: str,
    display_name: str,
    *,
    existing_path: str | None = None,
    taken_paths: set[str] | None = None,
    compare_root: Path | None = None,
    reject_confining_for: Path | None = None,
) -> Path:
    """Resolve the per-member compare directory under compare_root (default <workspace>/council-compare/<room>/<member>/)."""
    root = compare_root.resolve() if compare_root is not None else (Path(workspace) / COMPARE_ROOT_DIR).resolve()
    if existing_path:
        try:
            existing_resolved = Path(existing_path).resolve()
            if (
                existing_resolved != root
                and _inside(existing_resolved, root)
                and (
                    reject_confining_for is None
                    or not _has_confining_ancestor(existing_resolved.parent, reject_confining_for)
                )
            ):
                return existing_resolved
        except OSError:
            pass
    room_dir = _safe_display_dir_name(room_id, "room")
    base_name = _safe_display_dir_name(display_name, _sanitize_name(member_id))
    cand = (root / room_dir / base_name).resolve()
    taken_norm = {os.path.normcase(os.path.realpath(p)) for p in (taken_paths or set()) if p}
    if os.path.normcase(os.path.realpath(str(cand))) in taken_norm:
        suffix = f"-{_sanitize_name(member_id)[-4:]}"
        max_base = max(1, 48 - len(suffix))
        alt_base = f"{base_name[:max_base].rstrip('.- ')}{suffix}"
        cand = (root / room_dir / alt_base).resolve()
    return cand


def ensure_compare_workspace(
    workspace: Path,
    room_id: str,
    member_id: str,
    *,
    handle: str = "",
    display_name: str = "",
    existing_path: str | None = None,
    taken_paths: set[str] | None = None,
    external_for_confinement: bool = False,
) -> dict[str, Any]:
    """Create or reuse an isolated Option A compare workspace for a member."""
    ws = Path(workspace).resolve()
    default_path = _resolve_compare_member_dir(
        ws,
        room_id,
        member_id,
        display_name or handle or member_id,
        existing_path=existing_path,
        taken_paths=taken_paths,
    )
    if external_for_confinement and (is_git_repo_with_head(ws) or _has_confining_ancestor(default_path, ws)):
        ext_cmp_root = (external_worktrees_root(ws) / "compare" / _repo_worktree_bucket(ws)).resolve()
        target_path = _resolve_compare_member_dir(
            ws,
            room_id,
            member_id,
            display_name or handle or member_id,
            existing_path=existing_path,
            taken_paths=taken_paths,
            compare_root=ext_cmp_root,
            reject_confining_for=ws,
        )
    else:
        target_path = default_path
    if is_git_repo_with_head(ws):
        repo = git_root(ws)
        if _inside(target_path, repo):
            _ensure_exclude_entry(repo, f"{COMPARE_ROOT_DIR}/")
        branch = f"council/compare-{_sanitize_name(room_id)}/{_sanitize_name(handle or member_id)}"
        if target_path.is_dir() and (target_path / ".git").exists():
            return {
                "kind": "worktree",
                "path": str(target_path),
                "worktree_path": str(target_path),
                "worktree_branch": branch,
                "compare_dir": str(target_path),
                "created": False,
            }
        if external_for_confinement:
            existing_wt = _find_branch_worktree(repo, branch)
            if existing_wt is not None:
                if (
                    existing_wt.is_dir()
                    and (existing_wt / ".git").exists()
                    and not _inside(existing_wt, repo)
                    and not _has_confining_ancestor(existing_wt.parent, repo)
                ):
                    if existing_wt != target_path:
                        return {
                            "kind": "worktree",
                            "path": str(existing_wt),
                            "worktree_path": str(existing_wt),
                            "worktree_branch": branch,
                            "compare_dir": str(existing_wt),
                            "created": False,
                        }
                elif _inside(existing_wt, repo) or _has_confining_ancestor(existing_wt.parent, repo):
                    if existing_wt != repo:
                        if existing_wt.is_dir() and (existing_wt / ".git").exists():
                            try:
                                auto_commit_member_worktree(
                                    existing_wt,
                                    message="Council: auto-save before migrating worktree",
                                )
                            except Exception:
                                pass
                        _cleanup_worktree(repo, existing_wt)
                        for parent_dir in (existing_wt.parent, repo / COMPARE_ROOT_DIR):
                            try:
                                parent_dir.rmdir()
                            except OSError:
                                pass
                        if existing_wt.parent.parent.name in (COMPARE_ROOT_DIR, ".council-worktrees"):
                            try:
                                existing_wt.parent.parent.rmdir()
                            except OSError:
                                pass
        _run_git(repo, "worktree", "prune", check=False)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        branch_commit = _run_git(repo, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}", check=False)
        if branch_commit.returncode == 0:
            _run_git(repo, "worktree", "add", str(target_path), branch)
        else:
            _run_git(repo, "worktree", "add", "-B", branch, str(target_path), "HEAD")
        return {
            "kind": "worktree",
            "path": str(target_path),
            "worktree_path": str(target_path),
            "worktree_branch": branch,
            "compare_dir": str(target_path),
            "created": True,
        }

    if target_path.is_dir():
        return {
            "kind": "copy",
            "path": str(target_path),
            "compare_dir": str(target_path),
            "created": False,
            "skipped_files": [],
        }

    target_path.mkdir(parents=True, exist_ok=True)
    compare_root = (ws / COMPARE_ROOT_DIR).resolve()
    copied_files = 0
    copied_bytes = 0
    skipped_files: list[str] = []

    for dirpath, dirnames, filenames in os.walk(ws, followlinks=False):
        cur = Path(dirpath)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in COMPARE_SKIP_DIRS:
                continue
            d_path = cur / d
            if d_path.is_symlink():
                continue
            try:
                d_res = d_path.resolve()
            except OSError:
                continue
            if (
                d_res == compare_root
                or _inside(d_res, compare_root)
                or d_res == target_path
                or _inside(d_res, target_path)
            ):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            src_file = cur / fname
            if src_file.is_symlink():
                continue
            if not _inside(src_file, ws):
                continue
            try:
                rel_path = src_file.relative_to(ws)
                st = src_file.stat(follow_symlinks=False)
            except OSError:
                continue
            size = int(st.st_size)
            rel_posix = rel_path.as_posix()
            if (
                size > MAX_COMPARE_COPY_FILE_BYTES
                or copied_files >= MAX_COMPARE_COPY_FILES
                or copied_bytes + size > MAX_COMPARE_COPY_BYTES
            ):
                skipped_files.append(rel_posix)
                continue
            dst_file = target_path / rel_path
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            copied_files += 1
            copied_bytes += size

    return {
        "kind": "copy",
        "path": str(target_path),
        "compare_dir": str(target_path),
        "created": True,
        "skipped_files": skipped_files,
    }


_NON_GIT_SYNC_SKIP_DIRS = {".git", COMPARE_ROOT_DIR, ".council", ".council-worktrees"}
_NON_GIT_BASELINE_PROTECTED_DIRS = COMPARE_SKIP_DIRS | {".council"}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_rel_parts(raw_rel: str) -> list[str] | None:
    text = str(raw_rel or "").strip()
    if not text or "\x00" in text:
        return None
    if text.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", text):
        return None
    parts = [p for p in text.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return parts


def _path_safe_under(root: Path, rel_parts: list[str]) -> Path | None:
    cur = root
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    try:
        resolved = cur.resolve()
        resolved.relative_to(root.resolve())
        return resolved
    except (ValueError, OSError):
        return None


def merge_non_git_compare_dir(
    workspace: Path,
    compare_dir: Path,
    baseline_files: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sync modified/added/deleted files from a non-Git compare copy back into workspace.

    Caller MUST hold workspace_lock for workspace.
    """
    ws = Path(workspace).resolve()
    cmp_dir = Path(compare_dir).resolve()
    if not ws.is_dir():
        raise WorktreeError(f"Workspace directory does not exist: {ws}")
    if not cmp_dir.is_dir():
        raise WorktreeError(f"Compare directory does not exist: {cmp_dir}")
    if ws == cmp_dir:
        raise WorktreeError("Compare directory cannot equal workspace directory.")

    copied: list[str] = []
    removed: list[str] = []
    present_keys: set[str] = set()

    for dirpath, dirnames, filenames in os.walk(cmp_dir, followlinks=False):
        cur = Path(dirpath)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in _NON_GIT_SYNC_SKIP_DIRS:
                continue
            cand = cur / d
            if cand.is_symlink() or not _inside(cand, cmp_dir):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            src_file = cur / fname
            if src_file.is_symlink() or not src_file.is_file():
                continue
            if not _inside(src_file, cmp_dir):
                continue
            try:
                rel_path = src_file.relative_to(cmp_dir)
            except ValueError:
                continue
            rel_parts = list(rel_path.parts)
            if not rel_parts or any(p == ".." or p in _NON_GIT_SYNC_SKIP_DIRS for p in rel_parts):
                continue
            dst_resolved = _path_safe_under(ws, rel_parts)
            if dst_resolved is None:
                continue
            rel_posix = "/".join(rel_parts)
            present_keys.add(rel_posix.lower() if WINDOWS else rel_posix)
            need_copy = True
            if dst_resolved.is_file():
                try:
                    if (
                        dst_resolved.stat(follow_symlinks=False).st_size
                        == src_file.stat(follow_symlinks=False).st_size
                        and _sha256_file(dst_resolved) == _sha256_file(src_file)
                    ):
                        need_copy = False
                except OSError:
                    need_copy = True
            if need_copy:
                dst_resolved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_resolved)
                copied.append(rel_posix)

    if isinstance(baseline_files, dict):
        for raw_key in sorted(baseline_files.keys()):
            if not isinstance(raw_key, str):
                continue
            rel_parts = _safe_rel_parts(raw_key)
            if not rel_parts:
                continue
            if any(p in _NON_GIT_BASELINE_PROTECTED_DIRS for p in rel_parts):
                continue
            rel_posix = "/".join(rel_parts)
            norm_key = rel_posix.lower() if WINDOWS else rel_posix
            if norm_key in present_keys:
                continue
            dst_resolved = _path_safe_under(ws, rel_parts)
            if dst_resolved is None or not dst_resolved.is_file():
                continue
            try:
                dst_resolved.unlink(missing_ok=True)
                removed.append(rel_posix)
            except OSError:
                continue

    return {
        "ok": True,
        "status": "merged",
        "copied": copied,
        "removed": removed,
    }


def auto_commit_member_worktree(wt_path: Path, message: str = "Council member update") -> str | None:
    """Commit any dirty or untracked files in a member worktree, returning HEAD SHA or None."""
    wt = Path(wt_path)
    status = _run_git(wt, "status", "--porcelain", check=False)
    if status.returncode != 0 or not (status.stdout or "").strip():
        return None
    _run_git(wt, "add", "-A")
    staged = _run_git(wt, "diff", "--cached", "--quiet", check=False)
    if staged.returncode == 0:
        return None
    _run_git(
        wt,
        "-c", "user.name=Council",
        "-c", "user.email=council@local",
        "commit", "-m", message,
    )
    head = _run_git(wt, "rev-parse", "HEAD").stdout.strip()
    return head or None


def _parse_member_diff_output(
    diff_text: str,
    untracked_paths: list[str],
    wt_root: Path,
    *,
    max_chars: int = MAX_MEMBER_DIFF_CHARS,
) -> dict[str, Any]:
    """Parse git diff output + untracked files into Council's compact diff structure."""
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
        if total_chars + len(patch) > max_chars:
            remaining = max(0, max_chars - total_chars)
            patch = patch[:remaining] + ("\n[diff truncated]" if remaining > 0 else "")
            truncated = True
        total_chars += len(patch)
        files.append({"path": rel, "status": status, "additions": adds, "deletions": dels, "patch": patch})

    seen_paths = {f["path"] for f in files}
    for rel in sorted(untracked_paths):
        if rel in seen_paths:
            continue
        full = wt_root / rel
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
        if total_chars + len(patch) > max_chars:
            remaining = max(0, max_chars - total_chars)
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


def diff_member_worktree(workspace: Path, wt_path: Path, branch: str) -> dict[str, Any]:
    """Compute compact unified diff and ahead commit count for a member branch/worktree."""
    repo = git_root(Path(workspace))
    wt = Path(wt_path)
    mb_proc = _run_git(repo, "merge-base", "HEAD", branch, check=False)
    base = (mb_proc.stdout or "").strip() if (mb_proc.returncode == 0 and (mb_proc.stdout or "").strip()) else "HEAD"

    cnt_proc = _run_git(repo, "rev-list", "--count", f"{base}..{branch}", check=False)
    raw_cnt = (cnt_proc.stdout or "").strip()
    commits_ahead = int(raw_cnt) if (cnt_proc.returncode == 0 and raw_cnt.isdigit()) else 0

    if wt.is_dir() and (wt / ".git").exists():
        diff_proc = _run_git(wt, "diff", "--no-ext-diff", "--no-textconv", base, "--", check=False)
        untracked_proc = _run_git(wt, "ls-files", "--others", "--exclude-standard", check=False)
        untracked = [ln.strip() for ln in (untracked_proc.stdout or "").splitlines() if ln.strip()]
        parsed = _parse_member_diff_output(diff_proc.stdout or "", untracked, wt)
    else:
        diff_proc = _run_git(repo, "diff", "--no-ext-diff", "--no-textconv", f"{base}..{branch}", "--", check=False)
        parsed = _parse_member_diff_output(diff_proc.stdout or "", [], repo)

    parsed["branch"] = branch
    parsed["commits_ahead"] = commits_ahead
    return parsed


def _merge_member_branch_inner(
    workspace: Path,
    branch: str,
    *,
    wt_path: Path | None,
    member_id: str,
    member_name: str,
    step_index: int,
) -> dict[str, Any]:
    repo = git_root(Path(workspace))
    merge_proc = _run_git(
        repo,
        "-c", "user.name=Council",
        "-c", "user.email=council@local",
        "merge", "--no-ff", "--no-edit",
        branch,
        check=False,
    )
    if merge_proc.returncode == 0:
        head_sha = _run_git(repo, "rev-parse", "HEAD").stdout.strip()
        return {"ok": True, "status": "merged", "merged_commit": head_sha, "branch": branch}
    unmerged = _unmerged_files(repo)
    detail = (merge_proc.stderr or merge_proc.stdout).strip()[:800]
    return {
        "ok": False,
        "status": "conflict",
        "conflict": {
            "step_index": step_index,
            "member_id": member_id,
            "member_name": member_name,
            "branch": branch,
            "worktree": str(wt_path) if wt_path else "",
            "files": unmerged,
            "detail": detail,
            "message": detail,
            "status": "conflict",
            "created_at": time.time(),
        },
    }


def merge_member_branch(
    workspace: Path,
    branch: str,
    *,
    wt_path: Path | None = None,
    member_id: str = "",
    member_name: str = "",
    step_index: int = 0,
    lock_held: bool = False,
) -> dict[str, Any]:
    """Auto-commit dirty member worktree (if provided) and merge branch --no-ff into repo HEAD."""
    if wt_path is not None and Path(wt_path).is_dir():
        auto_commit_member_worktree(
            Path(wt_path),
            message=f"Council member update ({member_name or member_id or branch})",
        )
    if lock_held:
        return _merge_member_branch_inner(
            workspace,
            branch,
            wt_path=wt_path,
            member_id=member_id,
            member_name=member_name,
            step_index=step_index,
        )
    with workspace_lock(workspace, timeout=15.0):
        return _merge_member_branch_inner(
            workspace,
            branch,
            wt_path=wt_path,
            member_id=member_id,
            member_name=member_name,
            step_index=step_index,
        )


def _resolve_worktree_conflict_inner(
    workspace: Path,
    step_index: int,
    strategy: str,
    conflicts: list[dict[str, Any]],
    *,
    keep_worktree: bool = False,
) -> dict[str, Any]:
    if strategy not in ("ours", "theirs", "abort", "continue_manual"):
        raise WorktreeError(f"Unsupported conflict strategy '{strategy}'.")
    repo = git_root(workspace)
    entry = next(
        (c for c in conflicts if (-1 if c.get("step_index") is None else int(c.get("step_index"))) == int(step_index)),
        None,
    )
    if not entry:
        raise WorktreeError(f"No conflict recorded for step {step_index}.")
    wt_path = Path(entry["worktree"]) if entry.get("worktree") else None
    branch = entry.get("branch")
    unmerged = _unmerged_files(repo)

    if strategy == "abort":
        if _merge_in_progress(repo):
            _run_git(repo, "merge", "--abort")
        if not keep_worktree:
            if wt_path:
                _cleanup_worktree(repo, wt_path)
            _safe_delete_branch(repo, branch)
        entry["status"] = "aborted"
        return {"ok": True, "step_index": step_index, "strategy": strategy, "status": "aborted", "remaining_files": []}

    if strategy in ("ours", "theirs"):
        files = unmerged or list(entry.get("files") or [])
        for rel in files:
            _run_git(repo, "checkout", f"--{strategy}", "--", rel)
            _run_git(repo, "add", "--", rel)
        if _merge_in_progress(repo):
            _run_git(
                repo,
                "-c", "user.name=Council Agent",
                "-c", "user.email=agent@council.local",
                "commit", "--no-edit",
            )
        if not keep_worktree:
            if wt_path:
                _cleanup_worktree(repo, wt_path)
            _safe_delete_branch(repo, branch)
        entry["status"] = "resolved"
        entry["strategy"] = strategy
        return {"ok": True, "step_index": step_index, "strategy": strategy, "status": "resolved", "remaining_files": []}

    # continue_manual
    if unmerged:
        return {
            "ok": False,
            "step_index": step_index,
            "strategy": strategy,
            "status": "conflict",
            "remaining_files": unmerged,
            "error": f"Unresolved conflicts remain in: {', '.join(unmerged)}",
        }
    if _merge_in_progress(repo):
        _run_git(
            repo,
            "-c", "user.name=Council Agent",
            "-c", "user.email=agent@council.local",
            "commit", "--no-edit",
        )
    if not keep_worktree:
        if wt_path:
            _cleanup_worktree(repo, wt_path)
        _safe_delete_branch(repo, branch)
    entry["status"] = "resolved"
    entry["strategy"] = strategy
    return {"ok": True, "step_index": step_index, "strategy": strategy, "status": "resolved", "remaining_files": []}


def resolve_worktree_conflict(
    workspace: Path,
    step_index: int,
    strategy: str,
    conflicts: list[dict[str, Any]],
    *,
    lock_held: bool = False,
    keep_worktree: bool = False,
) -> dict[str, Any]:
    """Resolve a paused Git merge conflict using ours, theirs, abort, or continue_manual."""
    if lock_held:
        return _resolve_worktree_conflict_inner(
            workspace, step_index, strategy, conflicts, keep_worktree=keep_worktree
        )
    with workspace_lock(workspace, timeout=15.0):
        return _resolve_worktree_conflict_inner(
            workspace, step_index, strategy, conflicts, keep_worktree=keep_worktree
        )
