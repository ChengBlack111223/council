"""On-demand AI brand SVG icon service with sanitization, disk cache, and theming."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from .providers import council_home

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MAX_SVG_BYTES = 128 * 1024
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
_MANIFEST_TTL = 6 * 3600.0
_SVG_TTL = 24 * 3600.0
_NEGATIVE_CACHE_TTL = 300.0
_HTTP_TIMEOUT = 6.0
_USER_AGENT = "Council/5.0"

_MANIFEST_URL = "https://registry.npmmirror.com/@lobehub/icons-static-svg/latest/files/icons/?meta"
_LOBEHUB_BASE_URLS: tuple[str, ...] = (
    "https://registry.npmmirror.com/@lobehub/icons-static-svg/latest/files/icons/{filename}",
    "https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/{filename}",
    "https://unpkg.com/@lobehub/icons-static-svg@latest/icons/{filename}",
)
_MODELSDEV_URL = "https://models.dev/logos/{name}.svg"

CURATED_CANDIDATES: dict[str, list[tuple[str, str]]] = {
    "anthropic": [("lobehub", "anthropic.svg")],
    "claude": [("lobehub", "claude-color.svg"), ("lobehub", "claude.svg")],
    "claudecode": [("lobehub", "claudecode-color.svg"), ("lobehub", "claude-color.svg")],
    "openai": [("lobehub", "openai.svg")],
    "google": [("lobehub", "google-color.svg"), ("lobehub", "google.svg")],
    "gemini": [("lobehub", "gemini-color.svg"), ("lobehub", "gemini.svg")],
    "gemma": [("lobehub", "gemma-color.svg"), ("lobehub", "gemma.svg")],
    "antigravity": [("lobehub", "antigravity-color.svg"), ("lobehub", "gemini-color.svg")],
    "xai": [("lobehub", "xai.svg"), ("lobehub", "grok.svg")],
    "grok": [("lobehub", "grok.svg"), ("lobehub", "xai.svg")],
    "deepseek": [("lobehub", "deepseek-color.svg"), ("lobehub", "deepseek.svg")],
    "moonshot": [("lobehub", "moonshot.svg")],
    "kimi": [("lobehub", "kimi-color.svg"), ("lobehub", "kimi.svg"), ("lobehub", "moonshot.svg")],
    "zhipu": [("lobehub", "zai.svg"), ("lobehub", "zhipu-color.svg")],
    "zai": [("lobehub", "zai.svg"), ("lobehub", "zhipu-color.svg")],
    "chatglm": [("lobehub", "chatglm-color.svg"), ("lobehub", "zai.svg")],
    "qwen": [("lobehub", "qwen-color.svg"), ("lobehub", "qwen.svg")],
    "minimax": [("lobehub", "minimax-color.svg"), ("lobehub", "minimax.svg")],
    "xiaomi": [("modelsdev", "xiaomi"), ("lobehub", "xiaomimimo.svg")],
    "xiaomimimo": [("lobehub", "xiaomimimo.svg"), ("modelsdev", "xiaomi")],
    "tencent": [("lobehub", "tencent-color.svg"), ("lobehub", "hunyuan-color.svg")],
    "hunyuan": [("lobehub", "hunyuan-color.svg"), ("lobehub", "tencent-color.svg")],
    "codebuddy": [("lobehub", "codebuddy-color.svg"), ("lobehub", "tencent-color.svg")],
    "opencode": [("modelsdev", "opencode"), ("lobehub", "opencode.svg")],
    "stepfun": [("lobehub", "stepfun-color.svg"), ("lobehub", "stepfun.svg")],
    "longcat": [("lobehub", "longcat-color.svg"), ("lobehub", "longcat.svg"), ("modelsdev", "longcat")],
    "meta": [("lobehub", "meta-color.svg"), ("lobehub", "meta.svg")],
    "mistral": [("lobehub", "mistral-color.svg"), ("lobehub", "mistral.svg")],
    "cohere": [("lobehub", "cohere-color.svg"), ("lobehub", "cohere.svg")],
    "perplexity": [("lobehub", "perplexity-color.svg"), ("lobehub", "perplexity.svg")],
    "bytedance": [("lobehub", "bytedance-color.svg"), ("lobehub", "doubao-color.svg")],
    "doubao": [("lobehub", "doubao-color.svg"), ("lobehub", "bytedance-color.svg")],
    "baidu": [("lobehub", "baidu-color.svg"), ("lobehub", "baidu.svg")],
    "nvidia": [("lobehub", "nvidia-color.svg"), ("lobehub", "nvidia.svg")],
    "openrouter": [("lobehub", "openrouter.svg")],
    "ollama": [("lobehub", "ollama.svg")],
}

_SCRIPT_TAG_RE = re.compile(r"<script\b[^>]*>.*?</script>", re.DOTALL | re.IGNORECASE)
_SCRIPT_SELF_RE = re.compile(r"<script\b[^>]*/?>", re.IGNORECASE)
_FOREIGN_TAG_RE = re.compile(r"<foreignObject\b[^>]*>.*?</foreignObject>", re.DOTALL | re.IGNORECASE)
_FOREIGN_SELF_RE = re.compile(r"<foreignObject\b[^>]*/?>", re.IGNORECASE)
_EVENT_ATTR_RE = re.compile(r'\s+on[a-z]+\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s>]+)', re.IGNORECASE)
_HREF_JS_RE = re.compile(
    r'((?:xlink:)?href\s*=\s*)(?:"[^"]*javascript\s*:[^"]*"|\'[^\']*javascript\s*:[^\']*\'|javascript\s*:[^\s>]+)',
    re.IGNORECASE | re.DOTALL,
)
_JS_SCHEME_RE = re.compile(r"javascript\s*:", re.IGNORECASE)
_CURRENT_COLOR_RE = re.compile(r"\bcurrentColor\b")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{secrets.token_hex(3)}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _default_fetch_bytes(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(_MAX_MANIFEST_BYTES + 1)


def _sanitize_svg(raw: bytes) -> str | None:
    if not raw or len(raw) > MAX_SVG_BYTES:
        return None
    text = raw.decode("utf-8", errors="replace")
    if "<svg" not in text.lower():
        return None
    text = _SCRIPT_TAG_RE.sub("", text)
    text = _SCRIPT_SELF_RE.sub("", text)
    text = _FOREIGN_TAG_RE.sub("", text)
    text = _FOREIGN_SELF_RE.sub("", text)
    text = _EVENT_ATTR_RE.sub("", text)
    text = _HREF_JS_RE.sub(r'\1""', text)
    text = _JS_SCHEME_RE.sub("", text)
    text = text.strip()
    return text if "<svg" in text.lower() else None


def apply_svg_theme(svg_text: str, slug: str, theme: str = "light") -> str:
    if slug == "xiaomi":
        color = "#ff6900"
    elif theme == "dark":
        color = "#e6edf3"
    else:
        color = "#18181b"
    return _CURRENT_COLOR_RE.sub(color, svg_text)


class IconService:
    """Fetch, sanitize, cache, and theme brand SVG icons on demand."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        fetch_bytes: Callable[[str, float], bytes] | None = None,
    ) -> None:
        self._cache_dir = Path(cache_dir) if cache_dir is not None else (council_home() / "icon-cache")
        self._svg_dir = self._cache_dir / "svgs"
        self._manifest_path = self._cache_dir / "manifest.json"
        self._fetch_bytes = fetch_bytes or _default_fetch_bytes
        self._lock = threading.Lock()
        self._manifest_lock = threading.Lock()
        self._slug_locks: dict[str, threading.Lock] = {}
        self._manifest_files: set[str] | None = None
        self._manifest_fetched_at = 0.0
        self._not_found: dict[str, float] = {}
        self._stale_before = 0.0
        self._refreshing_slugs: set[str] = set()
        self._manifest_refreshing = False
        self._load_manifest_from_disk()

    def _load_manifest_from_disk(self) -> None:
        try:
            data = json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        raw_files = data.get("files")
        fetched_at = data.get("fetched_at")
        if isinstance(raw_files, list):
            files = {str(x) for x in raw_files if isinstance(x, str) and x.lower().endswith(".svg")}
            self._manifest_files = files
            if isinstance(fetched_at, (int, float)) and not isinstance(fetched_at, bool):
                self._manifest_fetched_at = float(fetched_at)

    def _get_slug_lock(self, slug: str) -> threading.Lock:
        with self._lock:
            lock = self._slug_locks.get(slug)
            if lock is None:
                lock = threading.Lock()
                self._slug_locks[slug] = lock
            return lock

    def _refresh_manifest(self) -> set[str] | None:
        with self._manifest_lock:
            try:
                raw = self._fetch_bytes(_MANIFEST_URL, _HTTP_TIMEOUT)
                if not raw or len(raw) > _MAX_MANIFEST_BYTES:
                    raise ValueError("Invalid manifest size")
                data = json.loads(raw.decode("utf-8", errors="replace"))
            except urllib.error.HTTPError as exc:
                try:
                    exc.close()
                except Exception:
                    pass
                with self._lock:
                    return set(self._manifest_files) if self._manifest_files is not None else None
            except (urllib.error.URLError, OSError, ValueError, Exception):
                with self._lock:
                    return set(self._manifest_files) if self._manifest_files is not None else None
            raw_files = data.get("files", []) if isinstance(data, dict) else []
            names: set[str] = set()
            if isinstance(raw_files, list):
                for item in raw_files:
                    path_val = (
                        item.get("path")
                        if isinstance(item, dict)
                        else (item if isinstance(item, str) else "")
                    )
                    if not isinstance(path_val, str):
                        continue
                    base = path_val.rsplit("/", 1)[-1].strip()
                    if base.lower().endswith(".svg"):
                        names.add(base)
            now = time.time()
            payload = {"fetched_at": now, "files": sorted(names)}
            try:
                _atomic_write_text(self._manifest_path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            except OSError:
                pass
            with self._lock:
                self._manifest_files = names
                self._manifest_fetched_at = now
            return set(names)

    def _get_manifest(self, *, refresh: bool = False) -> set[str] | None:
        now = time.time()
        with self._lock:
            if not refresh and self._manifest_files is not None and (now - self._manifest_fetched_at) < _MANIFEST_TTL:
                return set(self._manifest_files)
        return self._refresh_manifest()

    def _candidates_for(self, slug: str, *, force_manifest: bool = False) -> list[tuple[str, str]]:
        curated = CURATED_CANDIDATES.get(slug)
        if curated is not None:
            return list(curated)
        manifest = self._get_manifest(refresh=force_manifest)
        candidates: list[tuple[str, str]] = []
        if manifest is not None:
            for fname in (f"{slug}-color.svg", f"{slug}.svg"):
                if fname in manifest:
                    candidates.append(("lobehub", fname))
        else:
            candidates.append(("lobehub", f"{slug}-color.svg"))
            candidates.append(("lobehub", f"{slug}.svg"))
        candidates.append(("modelsdev", slug))
        return candidates

    def _fetch_candidate(self, source: str, name: str) -> str | None:
        if source == "lobehub":
            urls = [tmpl.format(filename=name) for tmpl in _LOBEHUB_BASE_URLS]
        elif source == "modelsdev":
            urls = [_MODELSDEV_URL.format(name=name)]
        else:
            return None
        for url in urls:
            try:
                raw = self._fetch_bytes(url, _HTTP_TIMEOUT)
            except urllib.error.HTTPError as exc:
                try:
                    exc.close()
                except Exception:
                    pass
                continue
            except Exception:
                continue
            sanitized = _sanitize_svg(raw)
            if sanitized is not None:
                return sanitized
        return None

    def _read_cached_svg(self, svg_path: Path) -> tuple[str, float] | None:
        if not svg_path.is_file():
            return None
        try:
            stat = svg_path.stat()
            text = svg_path.read_text(encoding="utf-8")
        except OSError:
            return None
        if "<svg" not in text.lower():
            return None
        return text, stat.st_mtime

    def _fetch_and_store(self, slug: str, *, force_manifest: bool = False) -> str | None:
        svg_path = self._svg_dir / f"{slug}.svg"
        for source, name in self._candidates_for(slug, force_manifest=force_manifest):
            sanitized = self._fetch_candidate(source, name)
            if sanitized is not None:
                try:
                    _atomic_write_text(svg_path, sanitized)
                except OSError:
                    pass
                with self._lock:
                    self._not_found.pop(slug, None)
                return sanitized
        if not svg_path.is_file():
            with self._lock:
                self._not_found[slug] = time.time() + _NEGATIVE_CACHE_TTL
        return None

    def _schedule_bg_refresh(self, slug: str) -> None:
        with self._lock:
            if slug in self._refreshing_slugs:
                return
            self._refreshing_slugs.add(slug)

        def _worker() -> None:
            try:
                with self._get_slug_lock(slug):
                    self._fetch_and_store(slug, force_manifest=False)
            finally:
                with self._lock:
                    self._refreshing_slugs.discard(slug)

        threading.Thread(target=_worker, daemon=True, name=f"icon-refresh-{slug}").start()

    def get_icon_svg(self, slug: str, *, theme: str = "light", refresh: bool = False) -> bytes | None:
        if not isinstance(slug, str) or not SLUG_RE.match(slug):
            return None
        norm_theme = "dark" if theme == "dark" else "light"
        svg_path = self._svg_dir / f"{slug}.svg"
        now = time.time()

        if not refresh:
            cached = self._read_cached_svg(svg_path)
            if cached is not None:
                text, mtime = cached
                if (now - mtime >= _SVG_TTL) or (mtime < self._stale_before):
                    self._schedule_bg_refresh(slug)
                return apply_svg_theme(text, slug, norm_theme).encode("utf-8")
            with self._lock:
                expires = self._not_found.get(slug)
                if expires is not None and now < expires:
                    return None

        with self._get_slug_lock(slug):
            if not refresh:
                now_inner = time.time()
                cached = self._read_cached_svg(svg_path)
                if cached is not None:
                    text, mtime = cached
                    if (now_inner - mtime >= _SVG_TTL) or (mtime < self._stale_before):
                        self._schedule_bg_refresh(slug)
                    return apply_svg_theme(text, slug, norm_theme).encode("utf-8")
                with self._lock:
                    expires = self._not_found.get(slug)
                    if expires is not None and now_inner < expires:
                        return None

            fetched = self._fetch_and_store(slug, force_manifest=refresh)
            if fetched is not None:
                return apply_svg_theme(fetched, slug, norm_theme).encode("utf-8")
            # If explicit refresh failed offline, preserve and serve existing cached icon.
            fallback = self._read_cached_svg(svg_path)
            if fallback is not None:
                return apply_svg_theme(fallback[0], slug, norm_theme).encode("utf-8")
            return None

    def refresh_cache(self, *, async_manifest: bool = True) -> dict[str, Any]:
        with self._lock:
            self._not_found.clear()
            self._stale_before = time.time()
            should_start = False
            if async_manifest and not self._manifest_refreshing:
                self._manifest_refreshing = True
                should_start = True

        if async_manifest:
            if should_start:
                def _run_manifest() -> None:
                    try:
                        self._refresh_manifest()
                    finally:
                        with self._lock:
                            self._manifest_refreshing = False

                threading.Thread(target=_run_manifest, daemon=True, name="icon-manifest-refresh").start()
        else:
            self._refresh_manifest()

        with self._lock:
            count = len(self._manifest_files) if self._manifest_files is not None else 0
        return {"ok": True, "manifest_count": count, "async": async_manifest}
