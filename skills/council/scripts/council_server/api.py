"""HTTP REST router, security gates, SSE streaming, SPA serving, and mountable handler."""
from __future__ import annotations

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import platform
import re
import secrets
import sys
import threading
import time
from typing import Any, Mapping
from urllib.parse import parse_qs, unquote, urlparse, urlsplit

from . import VERSION
from .chat_engine import ChatEngine, EngineError
from .icon_service import IconService
from .providers import ProviderError, ProviderRegistry, council_home
from .settings_store import SettingsStore
from .sse import EventHub

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_ATTACHMENT_BODY_BYTES = 12 * 1024 * 1024
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

MIME_OVERRIDES = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
}


@dataclass
class ServerContext:
    """Shared runtime state injected into standalone or mounted HTTP handlers."""

    rooms_root: Path
    providers: ProviderRegistry
    hub: EventHub
    engine: ChatEngine
    token: str
    settings: SettingsStore = field(default_factory=SettingsStore)
    icons: IconService = field(default_factory=IconService)
    dist_dir: Path | None = None
    shutdown_event: threading.Event = field(default_factory=threading.Event)
    started_at: float = field(default_factory=time.time)
    server: ThreadingHTTPServer | None = None


def build_context(
    *,
    rooms_root: Path | None = None,
    providers_path: Path | None = None,
    token: str | None = None,
    dist_dir: Path | None = None,
    turn_runner=None,
) -> ServerContext:
    home = council_home()
    root = Path(rooms_root).resolve() if rooms_root else (home / "rooms").resolve()
    settings = SettingsStore()
    reg = ProviderRegistry(store_path=providers_path or (home / "providers.json"))
    hub = EventHub()
    engine = ChatEngine(
        rooms_root=root,
        provider_registry=reg,
        event_hub=hub,
        settings_store=settings,
        turn_runner=turn_runner,
    )
    default_dist = Path(__file__).resolve().parent.parent / "watch" / "dist"
    return ServerContext(
        rooms_root=root,
        providers=reg,
        hub=hub,
        engine=engine,
        token=token or secrets.token_urlsafe(24),
        settings=settings,
        icons=IconService(cache_dir=home / "icon-cache"),
        dist_dir=Path(dist_dir).resolve() if dist_dir else default_dist,
    )


def _header(headers: Mapping[str, Any], name: str) -> str:
    low = name.lower()
    for k, v in headers.items():
        if str(k).lower() == low:
            return str(v)
    return ""


def is_local_host(host_header: str | None) -> bool:
    raw = (host_header or "").strip()
    if not raw:
        return False
    if raw == "::1":
        return True
    try:
        hostname = urlsplit(f"//{raw}").hostname
    except ValueError:
        return False
    return bool(hostname and hostname.lower() in LOCAL_HOSTS)


def is_allowed_origin(origin_header: str | None) -> bool:
    raw = (origin_header or "").strip()
    if not raw or raw.lower() == "null":
        return True
    if raw.lower().startswith("file://"):
        return True
    try:
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").lower()
        return host in LOCAL_HOSTS
    except ValueError:
        return False


def check_token(headers: Mapping[str, Any], query: Mapping[str, list[str]], expected: str, *, allow_query: bool = False) -> bool:
    provided = _header(headers, "X-Council-Token")
    if not provided and allow_query:
        vals = query.get("token") or []
        provided = str(vals[0]) if vals else ""
    if not provided:
        return False
    return secrets.compare_digest(provided, expected)


def _parse_json_body(body: bytes | dict[str, Any] | None) -> dict[str, Any]:
    if body is None:
        return {}
    if isinstance(body, dict):
        return body
    if not body:
        return {}
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise EngineError("Invalid JSON request body.", 400) from exc
    if not isinstance(data, dict):
        raise EngineError("JSON request body must be an object.", 400)
    return data


def _json_response(status: int, payload: Any) -> tuple[int, str, dict[str, Any]]:
    return status, "application/json; charset=utf-8", payload


def _trigger_shutdown(ctx: ServerContext) -> None:
    def _stop() -> None:
        time.sleep(0.08)
        ctx.engine.shutdown()
        ctx.shutdown_event.set()
        if ctx.server is not None:
            try:
                ctx.server.shutdown()
            except Exception:
                pass

    threading.Thread(target=_stop, daemon=True).start()


def dispatch_request(
    method: str,
    path: str,
    query: Mapping[str, list[str]],
    headers: Mapping[str, Any],
    body: bytes | dict[str, Any] | None,
    server_ctx: ServerContext,
) -> tuple[int, str, Any]:
    """Dispatch a single /api/v2/* REST request and return (status, content_type, body)."""
    method_u = method.upper()
    host = _header(headers, "Host")
    origin = _header(headers, "Origin")
    if not is_local_host(host):
        return _json_response(403, {"error": "Forbidden host header (local only)."})
    if not is_allowed_origin(origin):
        return _json_response(403, {"error": "Forbidden origin header."})

    # Mutating methods require X-Council-Token CSRF header.
    if method_u in ("POST", "PATCH", "PUT", "DELETE"):
        if not check_token(headers, query, server_ctx.token, allow_query=False):
            return _json_response(403, {"error": "Missing or invalid X-Council-Token."})

    clean_path = path.rstrip("/") or "/"
    try:
        # ---- Health & Lifecycle
        if method_u == "GET" and clean_path == "/api/v2/health":
            return _json_response(200, {
                "ok": True,
                "version": VERSION,
                "pid": os.getpid(),
                "python": sys.version.split()[0],
                "platform": platform.platform(),
                "token_required": True,
            })

        if method_u == "POST" and clean_path == "/api/v2/shutdown":
            _trigger_shutdown(server_ctx)
            return _json_response(200, {"ok": True, "shutting_down": True})

        # ---- Settings
        if clean_path == "/api/v2/settings":
            if method_u == "GET":
                return _json_response(200, {"settings": server_ctx.settings.get_settings()})
            if method_u == "PATCH":
                data = _parse_json_body(body)
                return _json_response(200, {"settings": server_ctx.settings.update_settings(data)})

        # ---- Icons
        if method_u == "POST" and clean_path == "/api/v2/icons/refresh":
            return _json_response(200, server_ctx.icons.refresh_cache(async_manifest=False))

        m = re.fullmatch(r"/api/v2/icons/([a-z0-9][a-z0-9_-]{0,63})\.svg", clean_path)
        if method_u == "GET" and m:
            slug = m.group(1)
            raw_theme = (query.get("theme") or ["light"])[0]
            theme = "dark" if raw_theme == "dark" else "light"
            refresh = (query.get("refresh") or [""])[0] in ("1", "true", "yes")
            svg_bytes = server_ctx.icons.get_icon_svg(slug, theme=theme, refresh=refresh)
            if svg_bytes is None:
                return _json_response(404, {"error": f"Icon not found: {slug}"})
            return 200, "image/svg+xml; charset=utf-8", svg_bytes

        # ---- Providers & Presets
        if method_u == "GET" and clean_path == "/api/v2/providers":
            refresh = (query.get("refresh") or [""])[0] in ("1", "true", "yes")
            if refresh:
                server_ctx.icons.refresh_cache(async_manifest=True)
            return _json_response(200, {"providers": server_ctx.providers.list_providers(refresh=refresh)})

        if method_u == "POST" and clean_path == "/api/v2/providers":
            data = _parse_json_body(body)
            created = server_ctx.providers.create_provider(data)
            return _json_response(201, {"provider": created})

        if method_u == "POST" and clean_path == "/api/v2/providers/fetch-models":
            data = _parse_json_body(body)
            res = server_ctx.providers.fetch_api_models(
                None,
                base_url=data.get("base_url"),
                api_key=data.get("api_key"),
            )
            return _json_response(200, res)

        m = re.fullmatch(r"/api/v2/providers/([^/]+)/quota", clean_path)
        if method_u == "GET" and m:
            pid = unquote(m.group(1))
            refresh = (query.get("refresh") or [""])[0] in ("1", "true", "yes")
            return _json_response(200, {"quota": server_ctx.providers.get_provider_quota(pid, force=refresh)})

        m = re.fullmatch(r"/api/v2/providers/([^/]+)/login", clean_path)
        if method_u == "POST" and m:
            pid = unquote(m.group(1))
            data = _parse_json_body(body)
            login_res = server_ctx.providers.start_provider_login(
                pid,
                api_key=data.get("api_key"),
                on_complete=lambda p: server_ctx.hub.publish("provider_updated", "*", {"provider_id": p}),
            )
            return _json_response(200, {"login": login_res})

        m = re.fullmatch(r"/api/v2/providers/([^/]+)/login-status", clean_path)
        if method_u == "GET" and m:
            pid = unquote(m.group(1))
            return _json_response(200, {"login": server_ctx.providers.get_login_status(pid)})

        m = re.fullmatch(r"/api/v2/providers/([^/]+)/fetch-models", clean_path)
        if method_u == "POST" and m:
            pid = unquote(m.group(1))
            data = _parse_json_body(body)
            res = server_ctx.providers.fetch_api_models(
                pid,
                base_url=data.get("base_url"),
                api_key=data.get("api_key"),
            )
            return _json_response(200, res)

        m = re.fullmatch(r"/api/v2/providers/([^/]+)/test", clean_path)
        if method_u == "POST" and m:
            pid = unquote(m.group(1))
            data = _parse_json_body(body)
            res = server_ctx.providers.test_provider(pid, model_override=data.get("model"))
            return _json_response(200, res)

        m = re.fullmatch(r"/api/v2/providers/([^/]+)", clean_path)
        if m:
            pid = unquote(m.group(1))
            if method_u == "PATCH":
                data = _parse_json_body(body)
                updated = server_ctx.providers.update_provider(pid, data)
                return _json_response(200, {"provider": updated})
            if method_u == "DELETE":
                server_ctx.providers.delete_provider(pid)
                return _json_response(200, {"ok": True})

        if method_u == "GET" and clean_path == "/api/v2/presets":
            return _json_response(200, {"presets": server_ctx.providers.list_presets()})

        # ---- Team Templates
        if clean_path == "/api/v2/templates":
            if method_u == "GET":
                return _json_response(200, {"templates": server_ctx.settings.list_templates()})
            if method_u == "POST":
                data = _parse_json_body(body)
                return _json_response(201, {"template": server_ctx.settings.save_template(data)})

        m = re.fullmatch(r"/api/v2/templates/([^/]+)", clean_path)
        if method_u == "DELETE" and m:
            tid = unquote(m.group(1))
            server_ctx.settings.delete_template(tid)
            return _json_response(200, {"ok": True})

        # ---- Rooms
        if method_u == "GET" and clean_path == "/api/v2/rooms":
            return _json_response(200, {"rooms": server_ctx.engine.list_rooms()})

        if method_u == "POST" and clean_path == "/api/v2/rooms":
            data = _parse_json_body(body)
            room = server_ctx.engine.create_room(data)
            return _json_response(201, {"room": room})

        # ---- Room sub-routes
        m = re.fullmatch(r"/api/v2/rooms/([^/]+)", clean_path)
        if m:
            rid = unquote(m.group(1))
            if method_u == "GET":
                return _json_response(200, server_ctx.engine.get_room_detail(rid))
            if method_u == "PATCH":
                data = _parse_json_body(body)
                return _json_response(200, {"room": server_ctx.engine.update_room(rid, data)})
            if method_u == "DELETE":
                server_ctx.engine.delete_room(rid)
                return _json_response(200, {"ok": True})

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/members", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(201, server_ctx.engine.add_member(rid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/members/([^/]+)/logs", clean_path)
        if method_u == "GET" and m:
            rid, mid = unquote(m.group(1)), unquote(m.group(2))
            raw_limit = (query.get("limit") or ["50"])[0]
            try:
                limit = int(raw_limit)
            except ValueError as exc:
                raise EngineError("limit must be an integer.", 400) from exc
            return _json_response(200, server_ctx.engine.get_member_logs(rid, mid, limit=limit))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/members/([^/]+)/switch-model", clean_path)
        if method_u == "POST" and m:
            rid, mid = unquote(m.group(1)), unquote(m.group(2))
            data = _parse_json_body(body)
            return _json_response(200, server_ctx.engine.switch_member_model(rid, mid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/members/([^/]+)", clean_path)
        if m:
            rid, mid = unquote(m.group(1)), unquote(m.group(2))
            if method_u == "PATCH":
                data = _parse_json_body(body)
                return _json_response(200, {"member": server_ctx.engine.update_member(rid, mid, data)})
            if method_u == "DELETE":
                return _json_response(200, server_ctx.engine.kick_member(rid, mid))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/read", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            raw_seq = data.get("last_read_seq") if "last_read_seq" in data else data.get("seq", 0)
            if isinstance(raw_seq, bool):
                raise EngineError("last_read_seq must be an integer.", 400)
            try:
                last_read_seq = int(raw_seq or 0)
            except (TypeError, ValueError) as exc:
                raise EngineError("last_read_seq must be an integer.", 400) from exc
            return _json_response(200, server_ctx.engine.mark_room_read(rid, last_read_seq))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/check-blockers", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            return _json_response(200, server_ctx.engine.check_room_blockers(rid))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/attachments", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(201, {"attachment": server_ctx.engine.save_attachment(rid, data)})

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/attachments/([^/]+)", clean_path)
        if method_u == "GET" and m:
            rid, att_id = unquote(m.group(1)), unquote(m.group(2))
            raw_bytes, mime_type = server_ctx.engine.get_attachment_file(rid, att_id)
            return 200, mime_type, raw_bytes

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/messages/([^/]+)/retry", clean_path)
        if method_u == "POST" and m:
            rid, raw_seq = unquote(m.group(1)), unquote(m.group(2))
            try:
                seq = int(raw_seq)
            except ValueError as exc:
                raise EngineError("Message seq must be an integer.", 400) from exc
            data = _parse_json_body(body)
            return _json_response(202, server_ctx.engine.retry_message(rid, seq, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/messages/([^/]+)/edit", clean_path)
        if method_u == "POST" and m:
            rid, raw_seq = unquote(m.group(1)), unquote(m.group(2))
            try:
                seq = int(raw_seq)
            except ValueError as exc:
                raise EngineError("Message seq must be an integer.", 400) from exc
            data = _parse_json_body(body)
            return _json_response(202, server_ctx.engine.edit_and_resend_message(rid, seq, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/fork", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(201, server_ctx.engine.fork_room(rid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/export", clean_path)
        if m and method_u in ("GET", "POST"):
            rid = unquote(m.group(1))
            if method_u == "GET":
                def _qbool(key: str) -> bool:
                    return ((query.get(key) or [""])[0]).lower() in ("1", "true", "yes")
                fname_vals = query.get("filename") or []
                return _json_response(200, server_ctx.engine.export_room_markdown(
                    rid,
                    include_steps=_qbool("include_steps"),
                    include_thinking=_qbool("include_thinking"),
                    only_highlights=_qbool("only_highlights"),
                    save_to_workspace=_qbool("save_to_workspace"),
                    filename=(fname_vals[0] if fname_vals else None),
                ))
            data = _parse_json_body(body)
            return _json_response(200, server_ctx.engine.export_room_markdown(
                rid,
                include_steps=bool(data.get("include_steps", False)),
                include_thinking=bool(data.get("include_thinking", False)),
                only_highlights=bool(data.get("only_highlights", False)),
                save_to_workspace=bool(data.get("save_to_workspace", False)),
                filename=(str(data["filename"]) if data.get("filename") else None),
            ))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/judge", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(202, server_ctx.engine.judge_room(rid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/messages", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(202, server_ctx.engine.post_message(rid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/stop", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            stopped = server_ctx.engine.stop_turns(rid, member_id=data.get("member_id"))
            return _json_response(200, {"ok": True, "stopped": stopped})

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/continue", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            raw_rounds = data.get("rounds", 1)
            return _json_response(202, server_ctx.engine.continue_discussion(rid, rounds=raw_rounds))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/approve", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(200, server_ctx.engine.approve_room(rid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/fix", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(202, server_ctx.engine.fix_room(rid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/challenge", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(202, server_ctx.engine.challenge_message(rid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/git-init", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            return _json_response(200, server_ctx.engine.init_room_git(rid))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/memory", clean_path)
        if m:
            rid = unquote(m.group(1))
            if method_u == "GET":
                return _json_response(200, server_ctx.engine.get_room_memory(rid))
            if method_u == "PUT":
                data = _parse_json_body(body)
                return _json_response(200, server_ctx.engine.save_room_memory(rid, str(data.get("content") or "")))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/diff", clean_path)
        if method_u == "GET" and m:
            rid = unquote(m.group(1))
            scope = (query.get("scope") or ["cumulative"])[0]
            return _json_response(200, server_ctx.engine.get_diff(rid, scope=scope))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/files", clean_path)
        if method_u == "GET" and m:
            rid = unquote(m.group(1))
            rel = (query.get("path") or [""])[0]
            return _json_response(200, server_ctx.engine.browse_files(rid, rel))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/plan", clean_path)
        if method_u == "PUT" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(200, server_ctx.engine.write_plan(rid, str(data.get("content") or "")))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/checkpoints", clean_path)
        if m:
            rid = unquote(m.group(1))
            if method_u == "GET":
                return _json_response(200, {"checkpoints": server_ctx.engine.list_checkpoints(rid)})
            if method_u == "POST":
                data = _parse_json_body(body)
                return _json_response(201, {"checkpoint": server_ctx.engine.create_checkpoint(rid, str(data.get("message") or "Checkpoint"))})

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/checkpoints/([^/]+)/restore", clean_path)
        if method_u == "POST" and m:
            rid, cp_id = unquote(m.group(1)), unquote(m.group(2))
            return _json_response(200, server_ctx.engine.restore_checkpoint(rid, cp_id))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/worktree/resolve", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            if "step_index" not in data or "strategy" not in data:
                raise EngineError("step_index and strategy are required.", 400)
            return _json_response(200, server_ctx.engine.resolve_worktree(rid, int(data["step_index"]), str(data["strategy"])))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/worktree/merge", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(200, server_ctx.engine.merge_member_worktree(rid, str(data.get("member_id") or "")))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/unattended", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(200, server_ctx.engine.control_unattended(rid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/director-message", clean_path)
        if method_u == "POST" and m:
            rid = unquote(m.group(1))
            data = _parse_json_body(body)
            return _json_response(202, server_ctx.engine.post_director_message(rid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/questions/([^/]+)/answer", clean_path)
        if method_u == "POST" and m:
            rid, qid = unquote(m.group(1)), unquote(m.group(2))
            data = _parse_json_body(body)
            return _json_response(200, server_ctx.engine.answer_question(rid, qid, data))

        m = re.fullmatch(r"/api/v2/rooms/([^/]+)/questions/([^/]+)/dismiss", clean_path)
        if method_u == "POST" and m:
            rid, qid = unquote(m.group(1)), unquote(m.group(2))
            return _json_response(200, server_ctx.engine.dismiss_question(rid, qid))

        return _json_response(404, {"error": f"Endpoint not found: {method_u} {clean_path}"})
    except EngineError as exc:
        return _json_response(exc.status, {"error": str(exc)})
    except ProviderError as exc:
        return _json_response(400, {"error": str(exc)})
    except FileNotFoundError as exc:
        return _json_response(404, {"error": str(exc)})
    except ValueError as exc:
        return _json_response(400, {"error": str(exc)})
    except Exception as exc:
        return _json_response(500, {"error": f"Internal server error: {type(exc).__name__}: {exc}"})


def _inject_token_html(html: str, token: str) -> str:
    token_json = json.dumps(token)
    if "__COUNCIL_TOKEN__" in html:
        return html.replace("__COUNCIL_TOKEN__", token)
    if "window.__COUNCIL_TOKEN__" in html:
        return html
    snippet = f"<script>window.__COUNCIL_TOKEN__={token_json};</script>"
    if "</head>" in html:
        return html.replace("</head>", snippet + "</head>", 1)
    return snippet + html


def _serve_spa(handler: BaseHTTPRequestHandler, dist_dir: Path | None, rel_path: str, token: str) -> bool:
    if not dist_dir or not dist_dir.is_dir():
        body = json.dumps({"ok": True, "message": "Council v4 API running; SPA dist not built yet."}).encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return True

    root = dist_dir.resolve()
    clean = unquote(rel_path).lstrip("/")
    target = (root / clean).resolve() if clean else (root / "index.html")
    try:
        target.relative_to(root)
    except ValueError:
        handler.send_response(403)
        handler.end_headers()
        return True

    if target.is_file():
        suffix = target.suffix.lower()
        ctype = MIME_OVERRIDES.get(suffix) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        data = target.read_bytes()
        if suffix == ".html":
            data = _inject_token_html(data.decode("utf-8", errors="replace"), token).encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Cache-Control", "no-store" if suffix == ".html" else "public, max-age=3600")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        handler.wfile.write(data)
        return True

    # SPA fallback to index.html for client-side routes.
    index = root / "index.html"
    if index.is_file():
        html = _inject_token_html(index.read_text(encoding="utf-8", errors="replace"), token).encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(html)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        handler.wfile.write(html)
        return True
    return False


def _cors_headers(handler: BaseHTTPRequestHandler, origin: str) -> None:
    if origin and is_allowed_origin(origin):
        handler.send_header("Access-Control-Allow-Origin", origin)
        handler.send_header("Vary", "Origin")
        handler.send_header("Access-Control-Allow-Headers", "Content-Type, X-Council-Token")
        handler.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, PUT, DELETE, OPTIONS")


def mount_handler(handler: BaseHTTPRequestHandler, server_ctx: ServerContext, *, serve_spa_root: bool = False) -> bool:
    """Handle /api/v2/*, /app/* (and / when serve_spa_root=True) on a BaseHTTPRequestHandler.

    Returns True if the request was handled by council_server, False otherwise.
    """
    parsed = urlparse(handler.path)
    path = parsed.path
    query = parse_qs(parsed.query)
    is_api = path == "/api/v2" or path.startswith("/api/v2/")
    is_app = path == "/app" or path.startswith("/app/")
    if not is_api and not is_app and not serve_spa_root:
        return False

    origin = handler.headers.get("Origin") or ""
    method = handler.command.upper()

    if is_api and method == "OPTIONS":
        if not is_local_host(handler.headers.get("Host")) or not is_allowed_origin(origin):
            handler.send_response(403)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return True
        handler.send_response(204)
        handler.send_header("Content-Length", "0")
        _cors_headers(handler, origin)
        handler.end_headers()
        return True

    if is_api and path.rstrip("/") == "/api/v2/events" and method == "GET":
        if not is_local_host(handler.headers.get("Host")) or not is_allowed_origin(origin):
            body = json.dumps({"error": "Forbidden."}).encode("utf-8")
            handler.send_response(403)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
            return True
        if not check_token(handler.headers, query, server_ctx.token, allow_query=True):
            body = json.dumps({"error": "Missing or invalid token."}).encode("utf-8")
            handler.send_response(403)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
            return True
        room = (query.get("room") or ["*"])[0]
        since_raw = (query.get("since") or [handler.headers.get("Last-Event-ID") or "0"])[0]
        try:
            since = int(since_raw or 0)
        except ValueError:
            since = 0
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache, no-store")
        handler.send_header("Connection", "close")
        handler.send_header("X-Accel-Buffering", "no")
        _cors_headers(handler, origin)
        handler.end_headers()
        server_ctx.hub.stream(handler.wfile, room=room, since=since)
        handler.close_connection = True
        return True

    if is_api:
        raw_body = b""
        if method in ("POST", "PATCH", "PUT", "DELETE"):
            try:
                length = max(0, int(handler.headers.get("Content-Length") or 0))
            except ValueError:
                length = 0
            is_att_upload = (
                method == "POST"
                and bool(re.fullmatch(r"/api/v2/rooms/[^/]+/attachments/?", path))
            )
            body_limit = MAX_ATTACHMENT_BODY_BYTES if is_att_upload else MAX_BODY_BYTES
            if length > body_limit:
                raw_body = b""
                payload = json.dumps({"error": "Request body too large."}).encode("utf-8")
                handler.send_response(413)
                handler.send_header("Content-Type", "application/json; charset=utf-8")
                handler.send_header("Content-Length", str(len(payload)))
                handler.send_header("Connection", "close")
                handler.end_headers()
                handler.wfile.write(payload)
                handler.close_connection = True
                return True
            raw_body = handler.rfile.read(length) if length > 0 else b""
        status, ctype, result = dispatch_request(method, path, query, handler.headers, raw_body, server_ctx)
        data = result if isinstance(result, bytes) else json.dumps(result, ensure_ascii=False).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Content-Length", str(len(data)))
        is_att_download = (
            method == "GET"
            and bool(re.fullmatch(r"/api/v2/rooms/[^/]+/attachments/[^/]+/?", path))
            and status == 200
        )
        if ctype.startswith("image/svg+xml"):
            handler.send_header("Cache-Control", "public, max-age=300")
            handler.send_header("Content-Security-Policy", "sandbox")
        elif is_att_download:
            handler.send_header("Cache-Control", "private, max-age=3600")
            handler.send_header("Content-Security-Policy", "sandbox")
        else:
            handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        _cors_headers(handler, origin)
        handler.end_headers()
        handler.wfile.write(data)
        return True

    # Serve SPA under /app/* or /
    rel = path[4:] if is_app else path
    return _serve_spa(handler, server_ctx.dist_dir, rel, server_ctx.token)


def make_http_handler(server_ctx: ServerContext, *, serve_spa_root: bool = True) -> type[BaseHTTPRequestHandler]:
    class CouncilV2Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = f"Council/{VERSION}"

        def log_message(self, *_args: Any) -> None:
            pass

        def _handle(self) -> None:
            if not mount_handler(self, server_ctx, serve_spa_root=serve_spa_root):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def do_GET(self) -> None:
            self._handle()

        def do_POST(self) -> None:
            self._handle()

        def do_PATCH(self) -> None:
            self._handle()

        def do_PUT(self) -> None:
            self._handle()

        def do_DELETE(self) -> None:
            self._handle()

        def do_OPTIONS(self) -> None:
            self._handle()

    return CouncilV2Handler


def create_server(host: str, port: int, server_ctx: ServerContext, *, serve_spa_root: bool = True) -> ThreadingHTTPServer:
    handler_cls = make_http_handler(server_ctx, serve_spa_root=serve_spa_root)
    httpd = ThreadingHTTPServer((host, int(port)), handler_cls)
    httpd.daemon_threads = True
    server_ctx.server = httpd
    return httpd
