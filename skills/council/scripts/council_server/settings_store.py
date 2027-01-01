"""Persistent desktop settings store (~/.council/settings.json)."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any

from . import providers

WINDOWS = os.name == "nt"
MAX_RECENT_WORKSPACES = 12
DEFAULT_DESKTOP_NOTIFICATIONS: dict[str, bool] = {
    "enabled": True,
    "questions": True,
    "health": True,
    "conflicts": True,
    "unattended_done": True,
}
DEFAULT_UI_PREFERENCES: dict[str, Any] = {
    "font_family": "system",
    "msg_font_size": 14.5,
    "code_font_size": 12.5,
    "density": "comfortable",
    "chat_max_width": "standard",
    "zoom_percent": 100,
    "send_key": "enter",
    "default_expand_thinking": False,
    "auto_scroll": True,
    "show_telemetry": True,
}
VALID_UI_FONT_FAMILIES = ("system", "sans", "serif", "mono")
VALID_UI_DENSITIES = ("compact", "comfortable", "spacious")
VALID_UI_CHAT_MAX_WIDTHS = ("standard", "wide", "full")
VALID_UI_SEND_KEYS = ("enter", "ctrl_enter")
DEFAULT_SAFETY_PREFERENCES: dict[str, bool] = {
    "auto_checkpoint_before_write": True,
    "auto_checkpoint_before_unattended": True,
    "dangerous_command_guard": True,
}
SLASH_COMMAND_RE = re.compile(r"^[a-z0-9_-]{1,24}$")
BUILTIN_TEAM_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "tpl-fullstack",
        "name": "全栈开发小队",
        "description": "主管架构师统筹，前后端分工协作，跨厂模型独立审查。",
        "builtin": True,
        "routing_mode": "board",
        "presence_dispatch": "lead",
        "members": [
            {
                "name": "主管架构师",
                "handle": "lead-arch",
                "role_label": "架构统筹",
                "role_prompt": "负责需求拆解、技术边界拍板、任务派发与最终验收；不直接改写业务代码，仅通过留言板协调与决策。",
                "driver_preference": "codebuddy",
                "model_preference": "deepseek-v4-pro",
                "read_only": True,
                "is_lead": True,
            },
            {
                "name": "前端工程师",
                "handle": "frontend",
                "role_label": "界面与交互",
                "role_prompt": "负责 UI 组件、状态管理、交互反馈与样式实现；改动完成后在留言板简洁同步并 @reviewer 复核。",
                "driver_preference": "gemini",
                "model_preference": "",
                "read_only": False,
                "is_lead": False,
            },
            {
                "name": "后端工程师",
                "handle": "backend",
                "role_label": "接口与逻辑",
                "role_prompt": "负责服务端协议、数据持久化、错误处理与单元测试；确保契约清晰且兼容现有行为。",
                "driver_preference": "codex",
                "model_preference": "",
                "read_only": False,
                "is_lead": False,
            },
            {
                "name": "跨厂审查员",
                "handle": "reviewer",
                "role_label": "独立审查",
                "role_prompt": "以只读视角独立审查代码变更、边界条件、安全隐患与回归风险，仅报告高价值实证问题。",
                "driver_preference": "codebuddy",
                "model_preference": "glm-5.4",
                "read_only": True,
                "is_lead": False,
            },
        ],
    },
    {
        "id": "tpl-debate",
        "name": "深度方案辩论团",
        "description": "圆桌并行辩论模式，正反方各自充分论证，由主持人综合收敛。",
        "builtin": True,
        "routing_mode": "board",
        "presence_dispatch": "roundtable",
        "members": [
            {
                "name": "主持人/综合者",
                "handle": "moderator",
                "role_label": "收敛主持",
                "role_prompt": "梳理分歧焦点、检验双方论据可靠性、消除伪命题，在充分讨论后给出可执行结论与权衡矩阵。",
                "driver_preference": "codebuddy",
                "model_preference": "deepseek-v4-pro",
                "read_only": True,
                "is_lead": True,
            },
            {
                "name": "正方架构师",
                "handle": "advocate",
                "role_label": "建设方案",
                "role_prompt": "提出务实可落地的首选架构方案，明确收益、实现路径、演进弹性与成本估算。",
                "driver_preference": "gemini",
                "model_preference": "",
                "read_only": True,
                "is_lead": False,
            },
            {
                "name": "反方挑刺员",
                "handle": "critic",
                "role_label": "风险审视",
                "role_prompt": "专门挑战假设、寻找单点故障、迁移风险、维护成本与反例，提出更有说服力的替代思路。",
                "driver_preference": "codebuddy",
                "model_preference": "kimi-k3.1-pro",
                "read_only": True,
                "is_lead": False,
            },
        ],
    },
    {
        "id": "tpl-debug",
        "name": "多模型排错突击队",
        "description": "主管定性分流，修复手精准打补丁，审查员做回归验证。",
        "builtin": True,
        "routing_mode": "board",
        "presence_dispatch": "lead",
        "members": [
            {
                "name": "排障指挥官",
                "handle": "commander",
                "role_label": "根因指挥",
                "role_prompt": "收集复现路径与报错证据，划分排查优先级，协调修复与验证节奏，杜绝盲目试错。",
                "driver_preference": "codebuddy",
                "model_preference": "deepseek-v4-pro",
                "read_only": True,
                "is_lead": True,
            },
            {
                "name": "定位与修复手",
                "handle": "fixer",
                "role_label": "最小修复",
                "role_prompt": "深入代码定位根因并实施最小影响修复，附上针对性验证命令与结果，完成后 @verifier 复验。",
                "driver_preference": "codex",
                "model_preference": "",
                "read_only": False,
                "is_lead": False,
            },
            {
                "name": "回归验证审查员",
                "handle": "verifier",
                "role_label": "回归核验",
                "role_prompt": "独立核查补丁是否治本、是否引入副作用以及边界用例是否覆盖，发现遗漏及时退回修复。",
                "driver_preference": "codebuddy",
                "model_preference": "glm-5.4",
                "read_only": True,
                "is_lead": False,
            },
        ],
    },
]
BUILTIN_TEMPLATE_IDS: frozenset[str] = frozenset(t["id"] for t in BUILTIN_TEAM_TEMPLATES)
VALID_TEMPLATE_ROUTING_MODES = ("board", "compare")
VALID_TEMPLATE_DISPATCH_MODES = ("lead", "roundtable")


def _normalize_notifications(raw: Any, base: dict[str, bool] | None = None) -> dict[str, bool]:
    merged = dict(DEFAULT_DESKTOP_NOTIFICATIONS if base is None else base)
    if isinstance(raw, dict):
        for key in DEFAULT_DESKTOP_NOTIFICATIONS:
            if key in raw:
                merged[key] = bool(raw[key])
    return merged


def _clamp_float(raw: Any, lo: float, hi: float, fallback: float) -> float:
    if isinstance(raw, bool):
        return fallback
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return fallback
    return max(lo, min(hi, val))


def _clamp_int(raw: Any, lo: int, hi: int, fallback: int) -> int:
    if isinstance(raw, bool):
        return fallback
    try:
        val = int(round(float(raw)))
    except (TypeError, ValueError):
        return fallback
    return max(lo, min(hi, val))


def _normalize_ui_preferences(raw: Any, base: dict[str, Any] | None = None) -> dict[str, Any]:
    merged = dict(DEFAULT_UI_PREFERENCES if base is None else base)
    if isinstance(raw, dict):
        if "font_family" in raw:
            val = str(raw["font_family"] or "").strip().lower()
            if val in VALID_UI_FONT_FAMILIES:
                merged["font_family"] = val
        if "msg_font_size" in raw:
            merged["msg_font_size"] = _clamp_float(raw["msg_font_size"], 12.0, 18.0, float(merged["msg_font_size"]))
        if "code_font_size" in raw:
            merged["code_font_size"] = _clamp_float(raw["code_font_size"], 11.0, 16.0, float(merged["code_font_size"]))
        if "density" in raw:
            val = str(raw["density"] or "").strip().lower()
            if val in VALID_UI_DENSITIES:
                merged["density"] = val
        if "chat_max_width" in raw:
            val = str(raw["chat_max_width"] or "").strip().lower()
            if val in VALID_UI_CHAT_MAX_WIDTHS:
                merged["chat_max_width"] = val
        if "zoom_percent" in raw:
            merged["zoom_percent"] = _clamp_int(raw["zoom_percent"], 85, 125, int(merged["zoom_percent"]))
        if "send_key" in raw:
            val = str(raw["send_key"] or "").strip().lower()
            if val in VALID_UI_SEND_KEYS:
                merged["send_key"] = val
        for bkey in ("default_expand_thinking", "auto_scroll", "show_telemetry"):
            if bkey in raw:
                merged[bkey] = bool(raw[bkey])
    return merged


def _normalize_safety_preferences(raw: Any, base: dict[str, bool] | None = None) -> dict[str, bool]:
    merged = dict(DEFAULT_SAFETY_PREFERENCES if base is None else base)
    if isinstance(raw, dict):
        for key in DEFAULT_SAFETY_PREFERENCES:
            if key in raw:
                merged[key] = bool(raw[key])
    return merged


def _normalize_slash_templates(raw: Any, *, strict: bool = False) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        if strict:
            raise ValueError("slash_templates must be a list of objects.")
        return []
    out: list[dict[str, str]] = []
    seen_cmds: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            if strict:
                raise ValueError(f"slash_templates[{idx}] must be an object.")
            continue
        cmd = str(item.get("command") or "").strip().lstrip("/").strip().lower()
        if not SLASH_COMMAND_RE.match(cmd):
            if strict:
                raise ValueError(f"Invalid slash command '{item.get('command')}'; expected ^[a-z0-9_-]{{1,24}}$.")
            continue
        if cmd in seen_cmds:
            if strict:
                raise ValueError(f"Duplicate slash command '/{cmd}'.")
            continue
        seen_cmds.add(cmd)
        tid = str(item.get("id") or "").strip()[:48] or f"st-{secrets.token_hex(4)}"
        label = str(item.get("label") or cmd).strip()[:80]
        description = str(item.get("description") or "").strip()[:240]
        prompt = str(item.get("prompt") or "")
        out.append({
            "id": tid,
            "command": cmd,
            "label": label,
            "description": description,
            "prompt": prompt,
        })
    return out


def _workspace_key(path_str: str) -> str:
    return path_str.lower() if WINDOWS else path_str


def _resolve_workspace_path(ws_path: str | Path) -> Path:
    raw = Path(ws_path).expanduser()
    try:
        return raw.resolve()
    except OSError:
        return Path(os.path.abspath(str(raw)))


def _normalize_recent_workspaces(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        raw_path = str(item.get("path") or "").strip()
        if not raw_path or "\x00" in raw_path:
            continue
        key = _workspace_key(raw_path)
        if key in seen:
            continue
        seen.add(key)
        p = Path(raw_path)
        name = str(item.get("name") or "").strip() or p.name or raw_path
        ts_raw = item.get("last_used_at")
        try:
            last_used_at = float(ts_raw) if ts_raw is not None and not isinstance(ts_raw, bool) else time.time()
        except (TypeError, ValueError):
            last_used_at = time.time()
        out.append({
            "path": raw_path,
            "name": name,
            "is_git": bool(item.get("is_git", False)),
            "last_used_at": last_used_at,
        })
        if len(out) >= MAX_RECENT_WORKSPACES:
            break
    return out


def _normalize_team_templates(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, dict)]


class SettingsStore:
    """Thread-safe atomic JSON store for Council desktop preferences."""

    def __init__(self, store_path: Path | None = None) -> None:
        self._path = Path(store_path) if store_path is not None else (providers.council_home() / "settings.json")
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def _load_unlocked(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {}

    def _save_unlocked(self, data: dict[str, Any]) -> None:
        data["version"] = 1
        providers._atomic_write_json(self._path, data)

    def _effective_projects_root(self, data: dict[str, Any]) -> Path:
        stored = data.get("default_projects_root")
        if isinstance(stored, str) and stored.strip():
            return Path(stored.strip()).expanduser()
        if os.environ.get("COUNCIL_HOME") or os.environ.get("JURY_HOME"):
            return providers.council_home() / "projects"
        return Path.home() / "CouncilProjects"

    def _public_snapshot(self, data: dict[str, Any]) -> dict[str, Any]:
        return {
            "default_projects_root": str(self._effective_projects_root(data)),
            "recent_workspaces": _normalize_recent_workspaces(data.get("recent_workspaces")),
            "desktop_notifications": _normalize_notifications(data.get("desktop_notifications")),
            "team_templates": _normalize_team_templates(data.get("team_templates")),
            "ui_preferences": _normalize_ui_preferences(data.get("ui_preferences")),
            "safety_preferences": _normalize_safety_preferences(data.get("safety_preferences")),
            "slash_templates": _normalize_slash_templates(data.get("slash_templates"), strict=False),
        }

    def get_safety_preferences(self) -> dict[str, bool]:
        with self._lock:
            data = self._load_unlocked()
            return _normalize_safety_preferences(data.get("safety_preferences"))

    def default_projects_root(self) -> Path:
        with self._lock:
            data = self._load_unlocked()
            return self._effective_projects_root(data)

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            data = self._load_unlocked()
            return self._public_snapshot(data)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("Settings patch must be an object.")
        with self._lock:
            data = self._load_unlocked()
            if "default_projects_root" in patch:
                raw_root = patch["default_projects_root"]
                if raw_root is None:
                    data["default_projects_root"] = ""
                else:
                    if not isinstance(raw_root, str):
                        raise ValueError("default_projects_root must be a string.")
                    cleaned = raw_root.strip()
                    if "\x00" in cleaned:
                        raise ValueError("default_projects_root contains invalid NUL byte.")
                    data["default_projects_root"] = cleaned
            if "desktop_notifications" in patch:
                raw_notif = patch["desktop_notifications"]
                if not isinstance(raw_notif, dict):
                    raise ValueError("desktop_notifications must be an object.")
                cur_notif = _normalize_notifications(data.get("desktop_notifications"))
                data["desktop_notifications"] = _normalize_notifications(raw_notif, base=cur_notif)
            if "recent_workspaces" in patch:
                raw_recent = patch["recent_workspaces"]
                if not isinstance(raw_recent, list):
                    raise ValueError("recent_workspaces must be a list.")
                data["recent_workspaces"] = _normalize_recent_workspaces(raw_recent)
            if "team_templates" in patch:
                raw_tpl = patch["team_templates"]
                if not isinstance(raw_tpl, list) or any(not isinstance(t, dict) for t in raw_tpl):
                    raise ValueError("team_templates must be a list of objects.")
                data["team_templates"] = [dict(t) for t in raw_tpl]
            if "ui_preferences" in patch:
                raw_ui = patch["ui_preferences"]
                if not isinstance(raw_ui, dict):
                    raise ValueError("ui_preferences must be an object.")
                cur_ui = _normalize_ui_preferences(data.get("ui_preferences"))
                data["ui_preferences"] = _normalize_ui_preferences(raw_ui, base=cur_ui)
            if "safety_preferences" in patch:
                raw_safety = patch["safety_preferences"]
                if not isinstance(raw_safety, dict):
                    raise ValueError("safety_preferences must be an object.")
                cur_safety = _normalize_safety_preferences(data.get("safety_preferences"))
                data["safety_preferences"] = _normalize_safety_preferences(raw_safety, base=cur_safety)
            if "slash_templates" in patch:
                data["slash_templates"] = _normalize_slash_templates(patch["slash_templates"], strict=True)
            self._save_unlocked(data)
            return self._public_snapshot(data)

    def record_recent_workspace(self, ws_path: str | Path, *, is_git: bool = False) -> list[dict[str, Any]]:
        raw_p = Path(ws_path)
        resolved = _resolve_workspace_path(raw_p)
        resolved_str = str(resolved)
        key = _workspace_key(resolved_str)
        entry: dict[str, Any] = {
            "path": resolved_str,
            "name": raw_p.name or resolved.name or resolved_str,
            "is_git": bool(is_git),
            "last_used_at": time.time(),
        }
        with self._lock:
            data = self._load_unlocked()
            existing = _normalize_recent_workspaces(data.get("recent_workspaces"))
            updated = [entry] + [item for item in existing if _workspace_key(item["path"]) != key]
            updated = updated[:MAX_RECENT_WORKSPACES]
            data["recent_workspaces"] = updated
            self._save_unlocked(data)
            return [dict(item) for item in updated]

    def list_templates(self) -> list[dict[str, Any]]:
        """Return built-in team templates followed by persisted custom templates."""
        with self._lock:
            data = self._load_unlocked()
            custom = _normalize_team_templates(data.get("team_templates"))
        out = [copy.deepcopy(t) for t in BUILTIN_TEAM_TEMPLATES]
        for tpl in custom:
            tid = str(tpl.get("id") or "").strip()
            if tid in BUILTIN_TEMPLATE_IDS:
                continue
            item = copy.deepcopy(tpl)
            item["builtin"] = False
            out.append(item)
        return out

    def save_template(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist a custom team template (rejecting builtin ID overwrites)."""
        if not isinstance(payload, dict):
            raise ValueError("Template payload must be an object.")
        name = str(payload.get("name") or "").strip()[:80]
        if not name:
            raise ValueError("Template name is required.")
        routing_mode = str(payload.get("routing_mode") or "board").strip().lower()
        if routing_mode not in VALID_TEMPLATE_ROUTING_MODES:
            raise ValueError(f"Invalid routing_mode '{routing_mode}'; expected one of {VALID_TEMPLATE_ROUTING_MODES}.")
        presence_dispatch = str(payload.get("presence_dispatch") or "lead").strip().lower()
        if presence_dispatch not in VALID_TEMPLATE_DISPATCH_MODES:
            raise ValueError(
                f"Invalid presence_dispatch '{presence_dispatch}'; expected one of {VALID_TEMPLATE_DISPATCH_MODES}."
            )
        raw_members = payload.get("members")
        if not isinstance(raw_members, list) or not raw_members or any(not isinstance(m, dict) for m in raw_members):
            raise ValueError("Template members must be a non-empty list of objects.")

        tid = str(payload.get("id") or "").strip()
        if tid in BUILTIN_TEMPLATE_IDS:
            raise ValueError(f"Cannot overwrite builtin template '{tid}'.")
        if not tid:
            tid = f"tpl-{secrets.token_hex(4)}"

        members: list[dict[str, Any]] = []
        for raw_m in raw_members:
            members.append({
                "name": str(raw_m.get("name") or "").strip()[:80],
                "handle": str(raw_m.get("handle") or "").strip().lstrip("@").strip()[:24],
                "role_label": str(raw_m.get("role_label") or "").strip()[:40],
                "role_prompt": str(raw_m.get("role_prompt") or ""),
                "driver_preference": str(raw_m.get("driver_preference") or "").strip(),
                "model_preference": str(raw_m.get("model_preference") or "").strip(),
                "read_only": bool(raw_m.get("read_only", False)),
                "is_lead": bool(raw_m.get("is_lead", False)),
            })

        entry: dict[str, Any] = {
            "id": tid,
            "name": name,
            "description": str(payload.get("description") or "").strip()[:240],
            "builtin": False,
            "routing_mode": routing_mode,
            "presence_dispatch": presence_dispatch,
            "members": members,
            "updated_at": time.time(),
        }

        with self._lock:
            data = self._load_unlocked()
            existing = _normalize_team_templates(data.get("team_templates"))
            updated: list[dict[str, Any]] = []
            replaced = False
            for item in existing:
                if str(item.get("id") or "").strip() == tid:
                    updated.append(entry)
                    replaced = True
                else:
                    updated.append(item)
            if not replaced:
                updated.append(entry)
            data["team_templates"] = updated
            self._save_unlocked(data)
        return copy.deepcopy(entry)

    def delete_template(self, template_id: str) -> None:
        """Delete a custom team template by ID (rejecting builtin IDs)."""
        tid = str(template_id or "").strip()
        if tid in BUILTIN_TEMPLATE_IDS:
            raise ValueError(f"Cannot delete builtin template '{tid}'.")
        with self._lock:
            data = self._load_unlocked()
            existing = _normalize_team_templates(data.get("team_templates"))
            remaining = [item for item in existing if str(item.get("id") or "").strip() != tid]
            if len(remaining) == len(existing):
                raise FileNotFoundError(f"Template '{tid}' not found.")
            data["team_templates"] = remaining
            self._save_unlocked(data)
