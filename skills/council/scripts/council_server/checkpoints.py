"""Git plumbing hidden-ref checkpoints (never mutates HEAD, branch, or real index)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from typing import Any

WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if WINDOWS else 0
REF_PREFIX = "refs/council/checkpoints"


class CheckpointError(Exception):
    """Raised when a checkpoint cannot be created or restored."""


def _sanitize_ref_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (value or "").strip()).strip("-.")
    return cleaned[:64] or "room"


def _run_git(
    repo: Path,
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = True,
    timeout: int = 30,
) -> subprocess.CompletedProcess:
    kw: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if WINDOWS:
        kw["creationflags"] = CREATE_NO_WINDOW
    if env is not None:
        kw["env"] = env
    proc = subprocess.run(["git", "-C", str(repo), *args], **kw)
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise CheckpointError(f"git {' '.join(args)} failed: {detail}")
    return proc


def is_git_repo(workspace: Path | None) -> bool:
    if not workspace or not Path(workspace).is_dir():
        return False
    proc = _run_git(Path(workspace), "rev-parse", "--show-toplevel", check=False)
    return proc.returncode == 0


def git_root(workspace: Path) -> Path:
    proc = _run_git(workspace, "rev-parse", "--show-toplevel")
    return Path(proc.stdout.strip()).resolve()


def _head_commit(repo: Path) -> str | None:
    proc = _run_git(repo, "rev-parse", "--verify", "HEAD^{commit}", check=False)
    if proc.returncode != 0:
        return None
    oid = proc.stdout.strip()
    return oid or None


def _index_path(room_dir: Path) -> Path:
    return room_dir / "checkpoints.json"


def _load_index(room_dir: Path) -> list[dict[str, Any]]:
    path = _index_path(room_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_index(room_dir: Path, entries: list[dict[str, Any]]) -> None:
    room_dir.mkdir(parents=True, exist_ok=True)
    path = _index_path(room_dir)
    tmp = path.with_suffix(f".{os.getpid()}.{secrets.token_hex(3)}.tmp")
    try:
        tmp.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def list_checkpoints(room_dir: Path, workspace: Path | None = None, room_id: str | None = None) -> list[dict[str, Any]]:
    entries = _load_index(room_dir)
    if entries or not workspace or not is_git_repo(workspace):
        return entries
    # Discover any existing hidden refs for this room even if index file was cleared.
    repo = git_root(workspace)
    prefix = f"{REF_PREFIX}/{_sanitize_ref_part(room_id or room_dir.name)}/"
    proc = _run_git(repo, "for-each-ref", "--format=%(refname)\t%(objectname)\t%(committerdate:unix)\t%(subject)", prefix, check=False)
    if proc.returncode != 0:
        return []
    found: list[dict[str, Any]] = []
    for line in (proc.stdout or "").splitlines():
        parts = line.split("\t", 3)
        if len(parts) < 4:
            continue
        ref, oid, ts_raw, subject = parts
        cp_id = ref.rsplit("/", 1)[-1]
        try:
            created_at = float(ts_raw)
        except ValueError:
            created_at = time.time()
        found.append({
            "id": cp_id,
            "ref": ref,
            "commit": oid,
            "message": subject,
            "created_at": created_at,
            "files_changed": None,
        })
    return sorted(found, key=lambda c: c["created_at"])


def _git_env_with_index(index_file: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_INDEX_FILE"] = str(index_file)
    env.setdefault("GIT_AUTHOR_NAME", "Council Checkpoint")
    env.setdefault("GIT_AUTHOR_EMAIL", "checkpoint@council.local")
    env.setdefault("GIT_COMMITTER_NAME", "Council Checkpoint")
    env.setdefault("GIT_COMMITTER_EMAIL", "checkpoint@council.local")
    return env


def create_checkpoint(
    workspace: Path,
    room_dir: Path,
    room_id: str,
    message: str = "Checkpoint",
    *,
    author_member_id: str | None = None,
    turn_seq: int | None = None,
    kind: str = "manual",
) -> dict[str, Any]:
    """Create a hidden ref snapshot using a temporary GIT_INDEX_FILE (never touches HEAD or real index)."""
    if not is_git_repo(workspace):
        raise CheckpointError("Checkpoints require a Git repository workspace.")
    repo = git_root(workspace)
    head = _head_commit(repo)
    cp_id = f"cp-{int(time.time() * 1000)}-{secrets.token_hex(3)}"
    safe_room = _sanitize_ref_part(room_id)
    ref = f"{REF_PREFIX}/{safe_room}/{cp_id}"
    clean_msg = (message or "Checkpoint").strip()[:200]

    with tempfile.TemporaryDirectory(prefix="council-cp-idx-") as tmp_dir:
        tmp_index = Path(tmp_dir) / "index"
        env = _git_env_with_index(tmp_index)
        if head:
            _run_git(repo, "read-tree", head, env=env)
        else:
            _run_git(repo, "read-tree", "--empty", env=env)
        _run_git(repo, "add", "-A", "--", ".", env=env)
        tree_oid = _run_git(repo, "write-tree", env=env).stdout.strip()
        if not tree_oid:
            raise CheckpointError("git write-tree returned empty OID.")
        commit_args = ["commit-tree", tree_oid]
        if head:
            commit_args += ["-p", head]
        commit_args += ["-m", clean_msg]
        commit_oid = _run_git(repo, *commit_args, env=env).stdout.strip()
        _run_git(repo, "update-ref", ref, commit_oid)

    files_changed: list[str] = []
    if head:
        diff_proc = _run_git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", head, commit_oid, check=False)
        if diff_proc.returncode == 0:
            files_changed = [ln.strip() for ln in (diff_proc.stdout or "").splitlines() if ln.strip()]
    else:
        ls_proc = _run_git(repo, "ls-tree", "-r", "--name-only", commit_oid, check=False)
        if ls_proc.returncode == 0:
            files_changed = [ln.strip() for ln in (ls_proc.stdout or "").splitlines() if ln.strip()]

    entry: dict[str, Any] = {
        "id": cp_id,
        "ref": ref,
        "commit": commit_oid,
        "head_at_capture": head,
        "message": clean_msg,
        "kind": kind,
        "created_at": time.time(),
        "files_changed": files_changed,
    }
    if author_member_id:
        entry["author_member_id"] = author_member_id
    if turn_seq is not None:
        entry["turn_seq"] = turn_seq

    entries = _load_index(room_dir)
    entries.append(entry)
    _save_index(room_dir, entries)
    return entry


def _list_tree_files(repo: Path, treeish: str) -> set[str]:
    proc = _run_git(repo, "ls-tree", "-r", "--name-only", "-z", treeish)
    return {p for p in (proc.stdout or "").split("\0") if p}


def _list_current_files(repo: Path) -> set[str]:
    tracked = _run_git(repo, "ls-files", "--cached", "-z", check=False).stdout or ""
    untracked = _run_git(repo, "ls-files", "--others", "--exclude-standard", "-z", check=False).stdout or ""
    return {p for p in (tracked + untracked).split("\0") if p}


def _remove_empty_parents(path: Path, stop_at: Path) -> None:
    cur = path.parent
    stop = stop_at.resolve()
    while cur.resolve() != stop and stop in cur.resolve().parents:
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


VALID_CP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _validate_cp_id(cp_id: str) -> str:
    clean = (cp_id or "").strip()
    if not clean or ".." in clean or not VALID_CP_ID_RE.match(clean):
        raise CheckpointError("Invalid checkpoint id.")
    return clean


def restore_checkpoint(
    workspace: Path,
    room_dir: Path,
    room_id: str,
    cp_id: str,
) -> dict[str, Any]:
    """Create a safety backup hidden ref, then restore working tree cleanly without moving HEAD."""
    cp_id = _validate_cp_id(cp_id)
    if not is_git_repo(workspace):
        raise CheckpointError("Checkpoints require a Git repository workspace.")
    repo = git_root(workspace)
    entries = list_checkpoints(room_dir, workspace=repo, room_id=room_id)
    target = next((e for e in entries if e.get("id") == cp_id), None)
    safe_room = _sanitize_ref_part(room_id)
    ref = target["ref"] if target else f"{REF_PREFIX}/{safe_room}/{cp_id}"
    commit_proc = _run_git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}", check=False)
    if commit_proc.returncode != 0:
        raise CheckpointError(f"Checkpoint '{cp_id}' not found.")
    commit_oid = commit_proc.stdout.strip()

    backup = create_checkpoint(
        repo,
        room_dir,
        room_id,
        message=f"Safety backup before restore of {cp_id}",
        kind="safety_backup",
    )

    target_files = _list_tree_files(repo, commit_oid)
    current_files = _list_current_files(repo)

    # Remove files not present in target snapshot before checking out snapshot contents.
    removed: list[str] = []
    for rel in sorted(current_files - target_files):
        full = repo / rel
        if full.is_symlink() or full.is_file():
            try:
                full.unlink(missing_ok=True)
                removed.append(rel)
                _remove_empty_parents(full, repo)
            except OSError as exc:
                raise CheckpointError(f"Failed removing '{rel}' during restore: {exc}") from exc
        elif full.is_dir():
            shutil.rmtree(full, ignore_errors=True)
            removed.append(rel)

    # Use temporary index so real .git/index and HEAD remain completely untouched.
    with tempfile.TemporaryDirectory(prefix="council-cp-restore-") as tmp_dir:
        tmp_index = Path(tmp_dir) / "index"
        env = _git_env_with_index(tmp_index)
        _run_git(repo, "read-tree", commit_oid, env=env)
        if target_files:
            _run_git(repo, "checkout-index", "-a", "-f", env=env)

    return {
        "ok": True,
        "restored_checkpoint": target or {"id": cp_id, "ref": ref, "commit": commit_oid},
        "backup_checkpoint": backup,
        "files_restored": len(target_files),
        "files_removed": removed,
    }
