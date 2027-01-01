"""Dynamic room roster, @mention routing, and portable catch-up digests."""
from __future__ import annotations

import hashlib
import re
import secrets
import time
from typing import Any

AVATAR_PALETTE = (
    "#5B8DEF",
    "#E06C75",
    "#3FB950",
    "#D29922",
    "#A371F7",
    "#39C5CF",
    "#F778BA",
    "#FF8E53",
)

DEFAULT_CATCHUP_BUDGET = 8000
MENTION_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9._%+-])@([^\s@,;，；。！？!?()\[\]{}]+)")
ALL_MENTION_TOKENS = {"all", "所有人"}
OPERATOR_MENTION_TOKENS = {"operator", "user", "我", "人类"}
RESERVED_HANDLES = frozenset({"all", "operator", "user", "system", "director"})
MAX_HANDLE_LEN = 24
_OPERATOR_MENTION_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])@(operator|user|我|人类)(?![A-Za-z0-9_-]|\.[A-Za-z0-9])",
    re.IGNORECASE,
)
_STATUS_LINE_RE = re.compile(r"^STATUS:\s*(CONTINUE|DONE|NEED_HUMAN)\b", re.IGNORECASE)
_NEXT_LINE_RE = re.compile(r"^NEXT:\s*(.+)$", re.IGNORECASE)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:32] or "member"


def _handle_slug(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", (text or "").lower()).strip("-_")
    return cleaned[:MAX_HANDLE_LEN].strip("-_")


def make_handle(
    name: str,
    driver_id: str,
    model: str | None = None,
    existing_handles: set[str] | None = None,
) -> str:
    """Derive a unique, lowercase, non-reserved @handle (<= 24 chars)."""
    taken = {str(h).strip().lower() for h in (existing_handles or set()) if str(h or "").strip()}
    base = ""
    for candidate_src in (name, model or "", driver_id):
        slug = _handle_slug(candidate_src)
        if len(slug) >= 2:
            base = slug
            break
    if not base:
        base = "agent"

    if base in RESERVED_HANDLES:
        prefix = base[: MAX_HANDLE_LEN - 2].rstrip("-_") or "agent"
        candidate = f"{prefix}-1"
    else:
        candidate = base

    if candidate.lower() not in taken:
        return candidate

    n = 2
    while True:
        suffix = f"-{n}"
        prefix = base[: MAX_HANDLE_LEN - len(suffix)].rstrip("-_") or "agent"
        numbered = f"{prefix}{suffix}"
        if numbered.lower() not in taken:
            return numbered
        n += 1


def ensure_member_board_fields(members: list[dict[str, Any]]) -> None:
    """Backfill v5.0 board fields on member dicts in place without overwriting existing values."""
    active_taken: set[str] = set()
    all_taken: set[str] = set()

    # Reserve existing valid handles on active members first so generated handles never collide.
    for m in members:
        if not isinstance(m, dict):
            continue
        raw_h = str(m.get("handle") or "").strip().lower()
        if raw_h and not m.get("removed"):
            active_taken.add(raw_h)
            all_taken.add(raw_h)
        elif raw_h:
            all_taken.add(raw_h)

    assigned_active: set[str] = set()
    for m in members:
        if not isinstance(m, dict):
            continue
        raw_h = str(m.get("handle") or "").strip()
        is_removed = bool(m.get("removed"))
        if is_removed:
            if not raw_h:
                h = make_handle(str(m.get("name") or ""), str(m.get("driver_id") or ""), m.get("model"), all_taken)
                m["handle"] = h
                all_taken.add(h.lower())
        else:
            if raw_h and raw_h.lower() not in assigned_active:
                assigned_active.add(raw_h.lower())
            else:
                h = make_handle(
                    raw_h or str(m.get("name") or ""),
                    str(m.get("driver_id") or ""),
                    m.get("model"),
                    active_taken | assigned_active,
                )
                m["handle"] = h
                assigned_active.add(h.lower())
                active_taken.add(h.lower())
                all_taken.add(h.lower())

        if "last_read_seq" not in m or m["last_read_seq"] is None:
            m["last_read_seq"] = int(m.get("last_seen_seq") or m.get("joined_seq") or 0)
        if "last_woken_seq" not in m or m["last_woken_seq"] is None:
            m["last_woken_seq"] = int(m.get("last_read_seq") or 0)
        if "status_line" not in m or m["status_line"] is None:
            m["status_line"] = ""
        if "health_state" not in m or not m["health_state"]:
            m["health_state"] = "ok"
        m.setdefault("cooldown_until", None)
        if "consecutive_failures" not in m or m["consecutive_failures"] is None:
            m["consecutive_failures"] = 0
        m.setdefault("last_error_kind", None)
        m.setdefault("pending_model_switch", None)
        m.setdefault("worktree_path", None)
        m.setdefault("worktree_branch", None)
        if "review_count" not in m or m["review_count"] is None:
            m["review_count"] = 0
        m.setdefault("last_reviewed_at", None)


def detect_operator_mention(text: str, explicit_mentions: list[str] | None = None) -> bool:
    """Return True if the human operator (@operator/@user/@我/@人类) is explicitly mentioned."""
    if explicit_mentions:
        for raw in explicit_mentions:
            norm = str(raw).strip().lstrip("@").strip().lower()
            if norm in OPERATOR_MENTION_TOKENS:
                return True
    if not text:
        return False
    return bool(_OPERATOR_MENTION_RE.search(text))


def pick_avatar_color(seed: str, existing_colors: set[str] | None = None) -> str:
    existing = existing_colors or set()
    for color in AVATAR_PALETTE:
        if color not in existing:
            return color
    idx = int(hashlib.sha256((seed or "m").encode("utf-8")).hexdigest()[:8], 16) % len(AVATAR_PALETTE)
    return AVATAR_PALETTE[idx]


def make_member(
    *,
    name: str,
    driver_id: str,
    model: str | None = None,
    effort: str | None = None,
    role_prompt: str = "",
    avatar_color: str | None = None,
    read_only: bool = False,
    is_lead: bool = False,
    catchup_budget_chars: int = DEFAULT_CATCHUP_BUDGET,
    joined_seq: int = 0,
    existing_colors: set[str] | None = None,
    member_id: str | None = None,
    handle: str | None = None,
    existing_handles: set[str] | None = None,
) -> dict[str, Any]:
    clean_name = (name or driver_id or "Agent").strip()[:80]
    clean_driver = str(driver_id).strip()
    clean_model = (model or "").strip() or None
    mid = member_id or f"m-{_slug(clean_name)}-{secrets.token_hex(3)}"
    color = (avatar_color or "").strip() or pick_avatar_color(mid, existing_colors)
    raw_handle = (handle or "").strip().lstrip("@").strip()
    clean_handle = make_handle(raw_handle or clean_name, clean_driver, clean_model, existing_handles)
    init_seq = int(joined_seq)
    return {
        "id": mid,
        "handle": clean_handle,
        "name": clean_name,
        "driver_id": clean_driver,
        "model": clean_model,
        "effort": (effort or "").strip() or None,
        "role_prompt": str(role_prompt or ""),
        "avatar_color": color,
        "read_only": bool(read_only),
        "muted": False,
        "is_lead": bool(is_lead),
        "removed": False,
        "joined_at": time.time(),
        "joined_seq": init_seq,
        "session_id": None,
        "last_seen_seq": init_seq,
        "last_read_seq": init_seq,
        "last_woken_seq": init_seq,
        "status_line": "",
        "health_state": "ok",
        "cooldown_until": None,
        "consecutive_failures": 0,
        "last_error_kind": None,
        "pending_model_switch": None,
        "worktree_path": None,
        "worktree_branch": None,
        "review_count": 0,
        "last_reviewed_at": None,
        "catchup_budget_chars": max(500, min(64000, int(catchup_budget_chars or DEFAULT_CATCHUP_BUDGET))),
    }


def active_members(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [m for m in members if not m.get("removed")]


def routable_members(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [m for m in members if not m.get("removed") and not m.get("muted")]


def find_member(members: list[dict[str, Any]], member_id: str) -> dict[str, Any] | None:
    return next((m for m in members if m.get("id") == member_id), None)


def set_lead(members: list[dict[str, Any]], lead_id: str | None) -> None:
    for m in members:
        m["is_lead"] = bool(lead_id and m.get("id") == lead_id and not m.get("removed"))


def choose_lead(members: list[dict[str, Any]], preferred_id: str | None = None) -> dict[str, Any] | None:
    eligible = routable_members(members)
    if not eligible:
        return None
    if preferred_id:
        match = next((m for m in eligible if m.get("id") == preferred_id), None)
        if match:
            return match
    flagged = next((m for m in eligible if m.get("is_lead")), None)
    return flagged or eligible[0]


def _alias_counts(eligible: list[dict[str, Any]]) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    first_counts: dict[str, int] = {}
    driver_counts: dict[str, int] = {}
    model_counts: dict[str, int] = {}
    for m in eligible:
        fw = str(m.get("name") or "").strip().split(" ", 1)[0].lower()
        if len(fw) >= 2:
            first_counts[fw] = first_counts.get(fw, 0) + 1
            fws = _slug(fw)
            if fws != fw:
                first_counts[fws] = first_counts.get(fws, 0) + 1
        drv = str(m.get("driver_id") or "").strip().lower()
        if drv:
            driver_counts[drv] = driver_counts.get(drv, 0) + 1
        mod = str(m.get("model") or "").strip().lower()
        if mod:
            model_counts[mod] = model_counts.get(mod, 0) + 1
    return first_counts, driver_counts, model_counts


def _unique_member_aliases(
    member: dict[str, Any],
    first_counts: dict[str, int],
    driver_counts: dict[str, int],
    model_counts: dict[str, int],
) -> set[str]:
    aliases = {
        str(member.get("id") or "").lower(),
        str(member.get("name") or "").strip().lower(),
    }
    name_slug = _slug(str(member.get("name") or ""))
    if name_slug:
        aliases.add(name_slug)
    drv = str(member.get("driver_id") or "").strip().lower()
    if drv and driver_counts.get(drv) == 1:
        aliases.add(drv)
    fw = str(member.get("name") or "").strip().split(" ", 1)[0].lower()
    if len(fw) >= 2 and first_counts.get(fw) == 1:
        aliases.add(fw)
        fws = _slug(fw)
        if fws and first_counts.get(fws, 1) == 1:
            aliases.add(fws)
    model = str(member.get("model") or "").strip().lower()
    if model and model_counts.get(model) == 1:
        aliases.add(model)
    return {a for a in aliases if a}


def resolve_mentions(
    text: str,
    explicit_mentions: list[str] | None,
    members: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Resolve @mentions and explicit member IDs to active non-muted members.

    Matches longest exact @<full_name> spans first (masking them before token scan)
    and only accepts first_word / driver_id / model shorthand when unique across
    active routable members so shared prefixes like "CodeBuddy" never cross-fire.
    """
    eligible = routable_members(members)
    if not eligible:
        return [], False
    first_counts, driver_counts, model_counts = _alias_counts(eligible)
    alias_map = {
        m["id"]: _unique_member_aliases(m, first_counts, driver_counts, model_counts)
        for m in eligible
    }

    matched_ids: list[str] = []
    saw_mention = False

    def add_member(m: dict[str, Any]) -> None:
        mid = m["id"]
        if mid not in matched_ids:
            matched_ids.append(mid)

    def match_token(tok: str) -> bool:
        nonlocal saw_mention
        norm = tok.strip().lstrip("@").strip().rstrip(":：").lower()
        if not norm:
            return False
        if norm in ALL_MENTION_TOKENS:
            saw_mention = True
            for m in eligible:
                add_member(m)
            return True
        exact_id = next((m for m in eligible if m["id"].lower() == norm), None)
        if exact_id:
            saw_mention = True
            add_member(exact_id)
            return True
        exact_handle = next(
            (m for m in eligible if str(m.get("handle") or "").strip().lower() == norm),
            None,
        )
        if exact_handle:
            saw_mention = True
            add_member(exact_handle)
            return True
        exact_name = next((m for m in eligible if str(m.get("name") or "").strip().lower() == norm), None)
        if exact_name:
            saw_mention = True
            add_member(exact_name)
            return True
        norm_slug = _slug(norm)
        matches = [m for m in eligible if norm in alias_map[m["id"]] or (norm_slug and norm_slug in alias_map[m["id"]])]
        if matches:
            saw_mention = True
            for m in matches:
                add_member(m)
            return True
        return False

    # 1. Explicit mentions array.
    if explicit_mentions:
        for raw in explicit_mentions:
            if str(raw).strip():
                match_token(str(raw))

    # 2. Match exact @<full_name> longest-first and mask matched spans so shorter tokens can't cross-fire.
    masked = text or ""
    ordered_by_name = sorted(eligible, key=lambda m: len(str(m.get("name") or "").strip()), reverse=True)
    for m in ordered_by_name:
        full_name = str(m.get("name") or "").strip()
        if not full_name:
            continue
        pattern = re.compile(r"@" + re.escape(full_name) + r"(?=$|[\s,;，；。！？!?()\[\]{}:：])", re.IGNORECASE)
        if pattern.search(masked):
            saw_mention = True
            add_member(m)
            masked = pattern.sub(lambda mo: " " * len(mo.group(0)), masked)

    # 3. Scan remaining @tokens (Unicode/Chinese supported).
    for match in MENTION_TOKEN_RE.finditer(masked):
        match_token(match.group(1))

    by_id = {m["id"]: m for m in eligible}
    return [by_id[mid] for mid in matched_ids if mid in by_id], saw_mention


def parse_discussion_controls(
    text: str,
    members: list[dict[str, Any]] | None = None,
) -> tuple[str, str | None, list[dict[str, Any]]]:
    """Parse and strip trailing STATUS:/NEXT: control lines from a group chat reply.

    Only strips contiguous control lines at the very end of the reply (never touching
    mid-body prose or code fences). Returns (cleaned_text, status_tag, next_targets).
    """
    member_list = members or []
    raw = text or ""
    lines = raw.splitlines()
    end = len(lines)
    # Trim trailing blank lines for scanning, preserve if nothing stripped.
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    if end == 0:
        return raw.strip(), None, []

    status_tag: str | None = None
    next_targets: list[dict[str, Any]] = []
    cut_index = end
    inspected = 0

    idx = end - 1
    while idx >= 0 and inspected < 4:
        stripped = lines[idx].strip()
        if not stripped:
            idx -= 1
            continue
        if stripped.startswith("```") or stripped.startswith("#") or len(stripped) > 140:
            break
        cleaned_line = stripped.strip("`*_ ").strip()
        if cleaned_line.startswith(("- ", "* ")):
            cleaned_line = cleaned_line[2:].strip().strip("`*_ ").strip()
        sm = _STATUS_LINE_RE.match(cleaned_line)
        if sm and status_tag is None:
            status_tag = sm.group(1).upper()
            cut_index = idx
            inspected += 1
            idx -= 1
            continue
        nm = _NEXT_LINE_RE.match(cleaned_line)
        if nm and not next_targets:
            target_raw = nm.group(1).strip().strip("`*_ ").strip()
            tok = target_raw if target_raw.startswith("@") else f"@{target_raw}"
            targets, saw = resolve_mentions(tok, None, member_list)
            if not saw:
                targets, saw = resolve_mentions(target_raw, [target_raw], member_list)
            if saw:
                next_targets = targets
            cut_index = idx
            inspected += 1
            idx -= 1
            continue
        # Stop scanning once a non-control line is encountered.
        break

    if cut_index == end:
        return raw.strip(), status_tag, next_targets
    cleaned_body = "\n".join(lines[:cut_index]).rstrip()
    return (cleaned_body or raw.strip()), status_tag, next_targets


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    if limit <= 40:
        return text[:limit]
    head = (limit - 20) * 2 // 3
    tail = limit - 20 - head
    return text[:head].rstrip() + "\n[...truncated...]\n" + text[-tail:].lstrip()


def format_message_context_extras(msg: dict[str, Any]) -> str:
    """Format attachments and line_comments so agents receive user-supplied references."""
    parts: list[str] = []
    attachments = msg.get("attachments") or []
    if isinstance(attachments, list) and attachments:
        att_items = []
        for att in attachments:
            if isinstance(att, dict):
                label = str(att.get("label") or att.get("name") or "").strip()
                path = str(att.get("path") or "").strip()
                if label and path and label != path:
                    att_items.append(f"{label} ({path})")
                elif path or label:
                    att_items.append(path or label)
            elif str(att).strip():
                att_items.append(str(att).strip())
        if att_items:
            parts.append("Attachments: " + ", ".join(att_items))
    line_comments = msg.get("line_comments") or []
    if isinstance(line_comments, list) and line_comments:
        lc_items = []
        for lc in line_comments:
            if not isinstance(lc, dict):
                continue
            fpath = str(lc.get("file") or lc.get("path") or "").strip()
            s_line = lc.get("start_line")
            e_line = lc.get("end_line")
            comment = str(lc.get("comment") or lc.get("text") or "").strip()
            if s_line is not None and e_line is not None and str(e_line) != str(s_line):
                loc = f"{fpath}:{s_line}-{e_line}"
            elif s_line is not None:
                loc = f"{fpath}:{s_line}"
            else:
                loc = fpath
            lc_items.append(f"{loc}: {comment}" if comment else loc)
        if lc_items:
            parts.append("Line comments: " + "; ".join(lc_items))
    return "\n".join(parts)


def compute_catchup(
    messages: list[dict[str, Any]],
    members: list[dict[str, Any]],
    *,
    up_to_seq: int | None = None,
    since_seq: int = 0,
    budget_chars: int = DEFAULT_CATCHUP_BUDGET,
    channel: str | None = None,
) -> str:
    """Build a bounded portable transcript digest for mid-chat joiners or fresh sessions."""
    by_id = {m["id"]: m for m in members}
    selected: list[dict[str, Any]] = []
    for msg in messages:
        seq = int(msg.get("seq") or 0)
        if seq <= since_seq:
            continue
        if up_to_seq is not None and seq > up_to_seq:
            continue
        if channel and msg.get("channel") not in (None, "", channel):
            continue
        if msg.get("role") in ("human", "assistant", "system", "challenge"):
            text = str(msg.get("text") or "").strip()
            extras = format_message_context_extras(msg)
            if text or extras:
                selected.append(msg)
    if not selected:
        return ""

    def format_line(msg: dict[str, Any], max_len: int) -> str:
        role = msg.get("role")
        seq = msg.get("seq", "?")
        if role == "human":
            speaker = "User"
        elif role == "system":
            speaker = "System"
        elif role == "challenge":
            speaker = "Outside Reviewer"
        else:
            mem = by_id.get(str(msg.get("member_id") or ""))
            speaker = (mem["name"] if mem else msg.get("member_name") or msg.get("driver_id") or "Agent")
            if mem and mem.get("removed"):
                speaker += " (removed)"
        body = str(msg.get("text") or "").strip()
        extras = format_message_context_extras(msg)
        combined = f"{body}\n{extras}".strip() if (body and extras) else (body or extras)
        return f"[#{seq} {speaker}] {_clip(combined, max_len)}"

    budget = max(400, int(budget_chars or DEFAULT_CATCHUP_BUDGET))
    # Always try to preserve the opening message(s) plus the newest tail.
    if len(selected) <= 12:
        per_msg = max(160, (budget - 120) // len(selected))
        lines = [format_line(m, per_msg) for m in selected]
        joined = "\n\n".join(lines)
        return _clip(joined, budget)

    head = selected[:2]
    tail = selected[-8:]
    middle = selected[2:-8]
    head_text = "\n\n".join(format_line(m, 450) for m in head)
    remaining = max(200, budget - len(head_text) - 100)
    per_tail = max(160, remaining // len(tail))
    tail_text = "\n\n".join(format_line(m, per_tail) for m in tail)
    omitted_note = f"[... {len(middle)} earlier message(s) omitted for catch-up budget ...]"
    return _clip(f"{head_text}\n\n{omitted_note}\n\n{tail_text}", budget)


def flag_handoffs_for_removed_member(
    handoffs: list[dict[str, Any]],
    member: dict[str, Any],
) -> list[int]:
    """Flag pending/running handoff steps referencing a kicked member without deleting history."""
    mid = str(member.get("id") or "")
    mname = str(member.get("name") or "").lower()
    affected: list[int] = []
    for step in handoffs:
        if not isinstance(step, dict):
            continue
        status = str(step.get("status") or "pending")
        if status in ("done", "completed", "merged", "aborted"):
            continue
        refs = [
            str(step.get("from_member_id") or ""),
            str(step.get("to_member_id") or ""),
            str(step.get("from") or ""),
            str(step.get("to") or ""),
        ]
        pair = step.get("pair") or []
        refs.extend(str(p) for p in pair)
        matched = any(r == mid or (mname and r.lower() == mname) for r in refs if r)
        if matched:
            step["member_removed"] = True
            step["needs_reassignment"] = True
            removed_list = list(step.get("removed_members") or [])
            if mid not in removed_list:
                removed_list.append(mid)
            step["removed_members"] = removed_list
            if status in ("pending", "ready", "waiting"):
                step["warning"] = f"Member '{member.get('name', mid)}' was removed; reassign or continue."
            idx = step.get("index")
            if isinstance(idx, int):
                affected.append(idx)
    return affected
