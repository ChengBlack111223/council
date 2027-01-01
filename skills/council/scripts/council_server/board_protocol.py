"""Way A structured board context builder and post-turn action parser (stdlib only)."""
from __future__ import annotations

import json
import re
import time
from typing import Any

from . import questions, roster

VALID_SIGNALS = ("milestone", "blocker", "steer", "health", "director")
MAX_STATUS_LINE_CHARS = 140
MAX_CROSS_REVIEW_DIFF_CHARS = 10_000
_SIGNAL_ALIASES: dict[str, str] = {
    "breakthrough": "milestone",
    "frontier": "milestone",
}
_PROJECT_MEMORY_MAX_CHARS = 3000
_HIGH_SIGNAL_SYSTEM_TAGS = frozenset({"challenge", "steer", "health", "milestone", "blocker", "director"})
_COUNCIL_ACTION_RE = re.compile(
    r"(`{3,})council-action[ \t]*\r?\n(.*?)(?:\r?\n)?\1[ \t]*(?=\r?\n|$)",
    re.DOTALL | re.IGNORECASE,
)
_NEXT_LINE_FALLBACK_RE = re.compile(r"^NEXT:\s*(.+)$", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _is_meaningful_memory(memory_text: str) -> bool:
    stripped = (memory_text or "").strip()
    if not stripped:
        return False
    without_comments = _HTML_COMMENT_RE.sub("", stripped).strip()
    if not without_comments:
        return False
    if re.fullmatch(r"#+\s*project\s*memory\s*", without_comments, re.IGNORECASE):
        return False
    return True


def _matches_channel(msg: dict[str, Any], channel: str) -> bool:
    target = (channel or "group").strip() or "group"
    msg_ch = str(msg.get("channel") or "").strip()
    if target == "group":
        return not msg_ch or msg_ch == "group"
    return msg_ch == target


def _is_high_signal_system(msg: dict[str, Any]) -> bool:
    for key in ("signal", "kind", "event_type", "category", "subtype"):
        val = str(msg.get(key) or "").strip().lower()
        if val in _HIGH_SIGNAL_SYSTEM_TAGS:
            return True
    text = str(msg.get("text") or "").strip()
    if re.match(r"^\[?(challenge|steer|health|milestone|blocker|director)\b", text, re.IGNORECASE):
        return True
    return False


def _author_label(msg: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> str:
    role = msg.get("role")
    if role == "human":
        return "User"
    if role == "challenge":
        return "Outside Reviewer"
    if role == "system":
        return "System"
    mid = str(msg.get("member_id") or "")
    mem = by_id.get(mid)
    handle = str((mem or {}).get("handle") or msg.get("member_handle") or msg.get("handle") or "").strip()
    name = str((mem or {}).get("name") or msg.get("member_name") or msg.get("driver_id") or "Agent").strip()
    suffix = " (removed)" if (mem and mem.get("removed")) else ""
    if handle:
        return f"@{handle} ({name}){suffix}"
    return f"{name}{suffix}"


def _format_board_message(msg: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> str:
    """Format a message using ONLY its board body and metadata (never peer steps/thinking)."""
    seq = msg.get("seq", "?")
    author = _author_label(msg, by_id)
    parts = [f"#{seq} {author}"]
    reply_to = msg.get("reply_to_seq")
    if isinstance(reply_to, int) and not isinstance(reply_to, bool) and reply_to > 0:
        parts.append(f"↩#{reply_to}")
    raw_sig = str(msg.get("signal") or "").strip().lower()
    norm_sig = _SIGNAL_ALIASES.get(raw_sig, raw_sig)
    if norm_sig in VALID_SIGNALS:
        parts.append(f"[{norm_sig.upper()}]")
    elif msg.get("role") == "challenge":
        parts.append("[CHALLENGE]")
    header = "[" + " ".join(parts) + "]"
    body = str(msg.get("text") or "").strip()
    extras = roster.format_message_context_extras(msg)
    combined = f"{body}\n{extras}".strip() if (body and extras) else (body or extras)
    return f"{header}\n{combined}" if combined else header


def _format_roster_section(
    members: list[dict[str, Any]],
    current_member: dict[str, Any],
    active_member_ids: set[str],
) -> str:
    lines: list[str] = ["## Board Roster"]
    self_id = current_member.get("id")
    active = roster.active_members(members)
    if not active:
        lines.append("- (no active members)")
        return "\n".join(lines)
    for m in active:
        handle = str(m.get("handle") or m.get("id") or "agent").strip()
        name = str(m.get("name") or handle).strip()
        driver = str(m.get("driver_id") or "").strip()
        model = str(m.get("model") or "").strip()
        drv_label = f"{driver}/{model}" if model else (driver or "unknown")
        if m.get("is_lead"):
            role_label = "Lead（只读顾问）" if m.get("read_only") else "Lead"
        elif m.get("read_only"):
            role_label = "只读顾问"
        else:
            role_label = "可写成员"
        mid = m.get("id")
        if mid in active_member_ids:
            state = "working"
        else:
            hs = str(m.get("health_state") or "ok").strip()
            state = hs if hs and hs != "ok" else "idle"
        if m.get("muted"):
            state += ", muted"
        you_tag = " (you)" if (self_id and mid == self_id) else ""
        status_line = " ".join(str(m.get("status_line") or "").split())
        entry = f"- @{handle} ({name}){you_tag} | {drv_label} | {role_label} | {state}"
        if status_line:
            entry += f" | status: {status_line[:MAX_STATUS_LINE_CHARS]}"
        lines.append(entry)
    return "\n".join(lines)


def _select_feed_entries(
    messages: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    *,
    since_seq: int,
    budget_chars: int,
    channel: str,
) -> tuple[list[str], int]:
    """Select incremental feed lines while hard-preserving all incremental human messages + latest human message."""
    ch_msgs = sorted(
        (m for m in messages if isinstance(m, dict) and _matches_channel(m, channel)),
        key=lambda m: int(m.get("seq") or 0),
    )
    inc_msgs = [m for m in ch_msgs if int(m.get("seq") or 0) > since_seq]

    # Locate the single latest human message in the room (preferring current channel).
    human_in_ch = [m for m in ch_msgs if m.get("role") == "human"]
    latest_human = human_in_ch[-1] if human_in_ch else None
    if latest_human is None:
        all_human = sorted(
            (m for m in messages if isinstance(m, dict) and m.get("role") == "human"),
            key=lambda m: int(m.get("seq") or 0),
        )
        if all_human:
            latest_human = all_human[-1]

    pinned_human_keys: set[int] = set()
    pinned_human_msgs: list[dict[str, Any]] = []
    non_human_msgs: list[dict[str, Any]] = []

    for m in inc_msgs:
        role = m.get("role")
        if role not in ("human", "assistant", "system", "challenge"):
            continue
        if not (str(m.get("text") or "").strip() or roster.format_message_context_extras(m)):
            continue
        if role == "human":
            pinned_human_keys.add(id(m))
            pinned_human_msgs.append(m)
        else:
            non_human_msgs.append(m)

    if latest_human is not None and id(latest_human) not in pinned_human_keys:
        latest_seq = int(latest_human.get("seq") or 0)
        if not any(int(hm.get("seq") or 0) == latest_seq for hm in pinned_human_msgs):
            pinned_human_msgs.append(latest_human)

    # Measure non-human entries against catch-up budget; human entries are NEVER dropped or truncated.
    formatted_nh: list[tuple[dict[str, Any], str, bool]] = [
        (m, _format_board_message(m, by_id), m.get("role") == "system" and not _is_high_signal_system(m))
        for m in non_human_msgs
    ]
    total_nh_chars = sum(len(text) + 2 for _, text, _ in formatted_nh)
    kept_nh: list[tuple[int, str]] = []
    omitted_count = 0

    if total_nh_chars <= budget_chars:
        kept_nh = [(int(m.get("seq") or 0), text) for m, text, _ in formatted_nh]
    else:
        # First drop routine system noise (join/kick/etc.), keeping high-signal system, challenge, and assistant posts.
        candidates = [(m, text) for m, text, is_noise in formatted_nh if not is_noise]
        omitted_count += len(formatted_nh) - len(candidates)
        cand_chars = sum(len(text) + 2 for _, text in candidates)
        if cand_chars <= budget_chars:
            kept_nh = [(int(m.get("seq") or 0), text) for m, text in candidates]
        else:
            # Keep newest posts within budget.
            used = 0
            selected_rev: list[tuple[int, str]] = []
            for m, text in reversed(candidates):
                cost = len(text) + 2
                if used + cost <= budget_chars:
                    selected_rev.append((int(m.get("seq") or 0), text))
                    used += cost
                else:
                    omitted_count += 1
            if not selected_rev and candidates:
                # Guarantee at least the newest non-human post appears (clipped), never human messages.
                newest_m, newest_text = candidates[-1]
                selected_rev.append((int(newest_m.get("seq") or 0), roster._clip(newest_text, budget_chars)))
                omitted_count = max(0, omitted_count - 1)
            kept_nh = list(reversed(selected_rev))

    combined: list[tuple[int, int, str]] = []
    for m in pinned_human_msgs:
        combined.append((int(m.get("seq") or 0), 0, _format_board_message(m, by_id)))
    for seq, text in kept_nh:
        combined.append((seq, 1, text))
    combined.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in combined], omitted_count


def _build_protocol_section(is_lead: bool) -> str:
    lines = [
        "## Board Protocol (Way A)",
        "- 正文直接写给全群和人类看（会实时同步出现在主群聊留言板上）。",
        "- 仅在需要队友回应、审查或交接时才写 `@handle`；普通进展帖不 `@` 人则静默发布，不打扰忙碌队友。",
        "- 禁止发“收到，开始看代码”类空洞水帖；简短进度请写进 `status_line`（单行，≤140字）。",
        "- 形成关键决策、架构约定或阶段结论时，可附带 `signal: \"milestone\"`；当会话上下文接近上限时，Council 会自动将关键上下文归档到 `.council/memory.md` 并重置会话无感续跑。",
        "- 回复末尾可附一个可选的 ```` ```council-action\\n{...}\\n``` ```` JSON 代码块（仅包含你真正需要的字段）：",
        '  - `status_line`: 单行简短进度（≤140字）',
        '  - `reply_to_seq`: 回复目标消息序号（正整数）',
        '  - `signal`: `"milestone"` | `"blocker"` | `"director"`',
        '  - `ask`: 向人类发起决策请求 `{"title","body","options","multi_select","fallback"}`',
    ]
    if is_lead:
        lines.append(
            "- 你当前是主管（Lead），`council-action` 还可附带：`steer`、`triage_questions`、`swap_model`、`complete`。"
        )
    return "\n".join(lines)


def _format_open_question_line(q: dict[str, Any]) -> str:
    qid = str(q.get("id") or "?")
    aud = str(q.get("audience") or "director").strip().lower() or "director"
    title = " ".join(str(q.get("title") or "").split())
    parts = [f"- {qid} [for {aud}] {title}"]
    fallback = " ".join(str(q.get("fallback_action") or "").split())
    if fallback:
        parts.append(f"meanwhile: {fallback}")
    subs = [s for s in (q.get("subscriber_member_ids") or []) if s]
    if subs:
        parts.append(f"+{len(subs)} subscriber(s)")
    return " | ".join(parts)


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m {secs:02d}s"
    if mins > 0:
        return f"{mins}m {secs:02d}s"
    return f"{secs}s"


def _format_time_status(room: dict[str, Any]) -> str:
    now = time.time()
    raw_start = room.get("swarm_started_at") or room.get("started_at") or room.get("created_at")
    elapsed_sec: float | None = None
    if isinstance(raw_start, (int, float)) and not isinstance(raw_start, bool) and raw_start > 0:
        elapsed_sec = max(0.0, now - float(raw_start))

    raw_deadline = room.get("deadline_at") or room.get("swarm_deadline_at")
    raw_limit_sec = (
        room.get("time_limit_sec")
        or room.get("max_duration_sec")
        or room.get("director_time_limit_sec")
    )
    raw_limit_min = room.get("time_limit_minutes") or room.get("max_duration_minutes")

    remaining_label = "unlimited (no time limit set)"
    if isinstance(raw_deadline, (int, float)) and not isinstance(raw_deadline, bool) and raw_deadline > 0:
        rem = float(raw_deadline) - now
        remaining_label = f"{_format_duration(rem)} remaining" if rem > 0 else "0s remaining (time limit reached)"
    elif isinstance(raw_limit_sec, (int, float)) and not isinstance(raw_limit_sec, bool) and raw_limit_sec > 0:
        rem = float(raw_limit_sec) - (elapsed_sec or 0.0)
        remaining_label = f"{_format_duration(rem)} remaining" if rem > 0 else "0s remaining (time limit reached)"
    elif isinstance(raw_limit_min, (int, float)) and not isinstance(raw_limit_min, bool) and raw_limit_min > 0:
        rem = float(raw_limit_min) * 60.0 - (elapsed_sec or 0.0)
        remaining_label = f"{_format_duration(rem)} remaining" if rem > 0 else "0s remaining (time limit reached)"

    elapsed_label = _format_duration(elapsed_sec) if elapsed_sec is not None else "unknown"
    return f"Elapsed: {elapsed_label} | Time limit: {remaining_label}"


def _format_director_question_block(q: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> str:
    qid = str(q.get("id") or "?")
    title = " ".join(str(q.get("title") or "").split())
    asker_mid = str(q.get("asker_member_id") or "")
    asker_mem = by_id.get(asker_mid) if asker_mid else None
    if asker_mem:
        asker = f"@{asker_mem.get('handle') or asker_mid}"
    elif q.get("asker_kind"):
        asker = str(q.get("asker_kind"))
    else:
        asker = "unknown"
    subs = [s for s in (q.get("subscriber_member_ids") or []) if s]
    header = f"- **{qid}** (from {asker}"
    if subs:
        header += f", +{len(subs)} subscriber(s)"
    header += f"): {title}"
    lines = [header]
    body = str(q.get("body") or "").strip()
    if body:
        lines.append(f"  Detail: {roster._clip(body, 600)}")
    opts = q.get("options") or []
    if opts:
        opt_labels = [
            str(o.get("label") if isinstance(o, dict) else o).strip()
            for o in opts
            if str(o.get("label") if isinstance(o, dict) else o).strip()
        ]
        if opt_labels:
            lines.append(f"  Options: {' | '.join(opt_labels)}")
    fallback = " ".join(str(q.get("fallback_action") or "").split())
    if fallback:
        lines.append(f"  Meanwhile (fallback): {fallback}")
    note = " ".join(str(q.get("director_note") or "").split())
    if note:
        lines.append(f"  Director note: {note}")
    return "\n".join(lines)


def _format_director_roster(
    members: list[dict[str, Any]],
    director: dict[str, Any],
    active_member_ids: set[str],
) -> str:
    lines = ["## Swarm Roster"]
    dir_id = director.get("id")
    active = roster.active_members(members)
    if not active:
        lines.append("- (no active members)")
        return "\n".join(lines)
    for m in active:
        handle = str(m.get("handle") or m.get("id") or "agent").strip()
        name = str(m.get("name") or handle).strip()
        driver = str(m.get("driver_id") or "").strip()
        model = str(m.get("model") or "").strip()
        model_label = f"{driver}/{model}" if model else (driver or "unknown")
        if m.get("is_lead"):
            role_label = "Lead (read-only)" if m.get("read_only") else "Lead"
        elif m.get("read_only"):
            role_label = "Read-only advisor"
        else:
            role_label = "Writer"
        mid = m.get("id")
        health = str(m.get("health_state") or "ok").strip() or "ok"
        busy_label = "busy" if mid in active_member_ids else "idle"
        if m.get("muted"):
            busy_label += ", muted"
        you_tag = " (you)" if (dir_id and mid == dir_id) else ""
        parts = [f"- @{handle} ({name}){you_tag}", model_label, role_label, f"health: {health}", busy_label]
        status_line = " ".join(str(m.get("status_line") or "").split())
        if status_line:
            parts.append(f"status: {status_line[:MAX_STATUS_LINE_CHARS]}")
        wt_branch = str(m.get("worktree_branch") or "").strip()
        if wt_branch:
            parts.append(f"branch: `{wt_branch}`")
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def build_board_context(
    room: dict[str, Any],
    member: dict[str, Any],
    *,
    wake_reason: str = "",
    pending_mentions: list[dict[str, Any]] | None = None,
    active_member_ids: set[str] | None = None,
    extra_context: str = "",
    memory_text: str = "",
    force_full: bool = False,
    channel: str = "group",
) -> str:
    """Build structured Markdown board context for a single agent turn (Way A)."""
    members = [m for m in (room.get("members") or []) if isinstance(m, dict)]
    messages = [m for m in (room.get("messages") or []) if isinstance(m, dict)]
    by_id = {str(m.get("id")): m for m in members if m.get("id")}
    active_ids = set(active_member_ids or set())
    sections: list[str] = []

    task = str(room.get("task") or "").strip()
    if task:
        sections.append(f"## Room Task\n{task}")

    if _is_meaningful_memory(memory_text):
        trimmed_mem = roster._clip(memory_text.strip(), _PROJECT_MEMORY_MAX_CHARS)
        sections.append(f"## Project Memory\n{trimmed_mem}")

    sections.append(_format_roster_section(members, member, active_ids))

    open_qs = questions.open_questions(room)
    if open_qs:
        q_lines = ["## Open Questions"]
        for q in open_qs:
            q_lines.append(_format_open_question_line(q))
        sections.append("\n".join(q_lines))

    catchup_digest = str(member.get("catchup_digest") or "").strip()
    if not member.get("catchup_delivered") and catchup_digest:
        sections.append(f"## Catch-up Summary\n{catchup_digest}")

    since_seq = 0 if force_full else int(member.get("last_read_seq") or 0)
    budget_chars = max(500, int(member.get("catchup_budget_chars") or roster.DEFAULT_CATCHUP_BUDGET))
    feed_entries, omitted_count = _select_feed_entries(
        messages,
        by_id,
        since_seq=since_seq,
        budget_chars=budget_chars,
        channel=channel,
    )
    feed_lines = ["## Board Feed (Incremental)"]
    if omitted_count > 0:
        feed_lines.append(f"[... {omitted_count} earlier peer/system message(s) omitted for catch-up budget ...]")
    if feed_entries:
        feed_lines.append("\n\n".join(feed_entries))
    else:
        feed_lines.append("(no new messages)")
    sections.append("\n".join(feed_lines))

    mentions_list = [m for m in (pending_mentions or []) if isinstance(m, dict)]
    clean_reason = str(wake_reason or "").strip()
    if mentions_list or clean_reason:
        trig_lines = ["## Direct Mentions / Wake Trigger"]
        if clean_reason:
            trig_lines.append(f"Wake reason: {clean_reason}")
        if mentions_list:
            trig_lines.append("\n\n".join(_format_board_message(m, by_id) for m in mentions_list))
        sections.append("\n".join(trig_lines))

    sections.append(_build_protocol_section(bool(member.get("is_lead"))))

    extra = str(extra_context or "").strip()
    if extra:
        sections.append(extra)

    return "\n\n".join(sections)


def _extract_raw_next_targets(text: str) -> list[str]:
    """Extract target tokens from trailing contiguous NEXT: lines when no roster is supplied."""
    lines = (text or "").splitlines()
    end = len(lines)
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    out: list[str] = []
    idx = end - 1
    inspected = 0
    while idx >= 0 and inspected < 4:
        stripped = lines[idx].strip()
        if not stripped:
            idx -= 1
            continue
        if stripped.startswith("```") or stripped.startswith("#") or len(stripped) > 140:
            break
        cleaned = stripped.strip("`*_ ").strip()
        if cleaned.startswith(("- ", "* ")):
            cleaned = cleaned[2:].strip().strip("`*_ ").strip()
        if re.match(r"^STATUS:\s*(CONTINUE|DONE|NEED_HUMAN)\b", cleaned, re.IGNORECASE):
            inspected += 1
            idx -= 1
            continue
        m = _NEXT_LINE_FALLBACK_RE.match(cleaned)
        if m and not out:
            raw_val = m.group(1).strip().strip("`*_ ").strip()
            tokens = roster.MENTION_TOKEN_RE.findall(raw_val)
            if tokens:
                for tok in tokens:
                    t = tok.strip().rstrip(":：")
                    if t and t not in out:
                        out.append(t)
            else:
                for part in re.split(r"[,，;；\s]+", raw_val):
                    t = part.strip().lstrip("@").strip().rstrip(":：")
                    if t and t not in out:
                        out.append(t)
            inspected += 1
            idx -= 1
            continue
        break
    return out


def parse_board_reply(
    raw_text: str,
    *,
    is_director: bool = False,
    members: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Parse Way A reply text, extracting the trailing council-action block and legacy controls."""
    raw = raw_text or ""
    body = raw
    raw_action: dict[str, Any] | None = None

    matches = list(_COUNCIL_ACTION_RE.finditer(raw))
    if matches:
        last_match = matches[-1]
        payload = last_match.group(2).strip()
        body = (raw[: last_match.start()] + raw[last_match.end():]).strip()
        try:
            parsed = json.loads(payload)
            if isinstance(parsed, dict):
                raw_action = parsed
        except (ValueError, TypeError):
            raw_action = None

    cleaned_body, status_tag, next_targets = roster.parse_discussion_controls(body, members or [])
    if not members and not next_targets:
        extracted_targets = _extract_raw_next_targets(body)
        if extracted_targets:
            next_targets = extracted_targets

    status_line = ""
    reply_to_seq: int | None = None
    signal: str | None = None
    ask: dict[str, Any] | None = None
    steer: dict[str, Any] | None = None
    triage_questions: list[dict[str, Any]] | None = None
    swap_model: dict[str, Any] | None = None
    complete: dict[str, Any] | None = None

    if raw_action is not None:
        raw_status = raw_action.get("status_line")
        if isinstance(raw_status, str):
            status_line = " ".join(raw_status.split())[:MAX_STATUS_LINE_CHARS]

        raw_reply = raw_action.get("reply_to_seq")
        if isinstance(raw_reply, int) and not isinstance(raw_reply, bool) and raw_reply > 0:
            reply_to_seq = raw_reply

        raw_sig = raw_action.get("signal")
        if isinstance(raw_sig, str):
            norm_sig = raw_sig.strip().lower()
            norm_sig = _SIGNAL_ALIASES.get(norm_sig, norm_sig)
            if norm_sig in VALID_SIGNALS:
                signal = norm_sig

        raw_ask = raw_action.get("ask")
        if isinstance(raw_ask, dict) and (
            str(raw_ask.get("title") or "").strip() or str(raw_ask.get("body") or "").strip()
        ):
            ask = dict(raw_ask)

        if is_director:
            raw_steer = raw_action.get("steer")
            if isinstance(raw_steer, dict):
                steer = dict(raw_steer)

            raw_triage = raw_action.get("triage_questions")
            if isinstance(raw_triage, list):
                cleaned_triage = [dict(q) for q in raw_triage if isinstance(q, dict)]
                triage_questions = cleaned_triage or None

            raw_swap = raw_action.get("swap_model")
            if isinstance(raw_swap, dict):
                swap_model = dict(raw_swap)

            raw_complete = raw_action.get("complete")
            if isinstance(raw_complete, dict):
                complete = dict(raw_complete)

    return {
        "body": cleaned_body,
        "status_line": status_line,
        "reply_to_seq": reply_to_seq,
        "signal": signal,
        "ask": ask,
        "steer": steer,
        "triage_questions": triage_questions,
        "swap_model": swap_model,
        "complete": complete,
        "status_tag": status_tag,
        "next_targets": next_targets,
        "raw_action": raw_action,
    }


def build_director_checkin_prompt(
    room: dict[str, Any],
    director: dict[str, Any],
    *,
    trigger: str,
    signal_notes: list[str],
    director_questions: list[dict[str, Any]],
    operator_questions: list[dict[str, Any]],
    active_member_ids: set[str] | None = None,
    memory_text: str = "",
    wrap_up_reason: str | None = None,
) -> str:
    """Build a structured check-in or wrap-up prompt for the Director."""
    members = [m for m in (room.get("members") or []) if isinstance(m, dict)]
    messages = [m for m in (room.get("messages") or []) if isinstance(m, dict)]
    by_id = {str(m.get("id")): m for m in members if m.get("id")}
    active_ids = set(active_member_ids or set())
    sections: list[str] = []

    clean_trigger = " ".join(str(trigger or "scheduled").split()) or "scheduled"
    sections.append(f"## Director Check-In\nTrigger: `{clean_trigger}`\n{_format_time_status(room)}")

    task = str(room.get("task") or "").strip()
    if task:
        sections.append(f"## Room Task\n{task}")

    if _is_meaningful_memory(memory_text):
        sections.append(f"## Project Memory\n{roster._clip(memory_text.strip(), _PROJECT_MEMORY_MAX_CHARS)}")

    sections.append(_format_director_roster(members, director, active_ids))

    sig_lines = ["## Signal Notes"]
    clean_signals = [" ".join(str(n).split()) for n in (signal_notes or []) if str(n or "").strip()]
    if clean_signals:
        sig_lines.extend(f"- {n}" for n in clean_signals)
    else:
        sig_lines.append("- (none)")
    sections.append("\n".join(sig_lines))

    since_seq = int(room.get("director_last_read_seq") or 0)
    budget_chars = max(2000, int(director.get("catchup_budget_chars") or roster.DEFAULT_CATCHUP_BUDGET))
    feed_entries, omitted_count = _select_feed_entries(
        messages,
        by_id,
        since_seq=since_seq,
        budget_chars=budget_chars,
        channel="group",
    )
    feed_lines = [f"## Board Feed Since #{since_seq}"]
    if omitted_count > 0:
        feed_lines.append(f"[... {omitted_count} earlier peer/system message(s) omitted for catch-up budget ...]")
    if feed_entries:
        feed_lines.append("\n\n".join(feed_entries))
    else:
        feed_lines.append("(no new messages)")
    sections.append("\n".join(feed_lines))

    dq_lines = ["## Director Questions (Awaiting Triage)"]
    if director_questions:
        dq_lines.extend(_format_director_question_block(q, by_id) for q in director_questions if isinstance(q, dict))
    else:
        dq_lines.append("- (none)")
    sections.append("\n".join(dq_lines))

    oq_lines = ["## Operator Questions (Queued for Human)"]
    if operator_questions:
        oq_lines.extend(_format_director_question_block(q, by_id) for q in operator_questions if isinstance(q, dict))
    else:
        oq_lines.append("- (none)")
    sections.append("\n".join(oq_lines))

    clean_wrap = " ".join(str(wrap_up_reason or "").split())
    if clean_wrap:
        sections.append(
            "\n".join(
                [
                    "## Wrap-Up Directive",
                    f"Wrap-up reason: {clean_wrap}",
                    "- **DO NOT emit `steer`** — the swarm is wrapping up.",
                    "- Write a crisp Markdown **Final Swarm Scorecard** covering:",
                    "  1. 已完成项（Completed deliverables & verified results）",
                    "  2. 各成员分支与改动文件（Per-member branches & modified files）",
                    "  3. 跨厂审查结论（Cross-family review findings & unresolved risks）",
                    "  4. 剩余待决定问题（Remaining open questions / decisions）",
                    "  5. 推荐下一步（Recommended next steps）",
                    "- Optionally append a ```` ```council-action ```` JSON block with:",
                    '  `{"complete": {"summary": "...", "memory_notes": "..."}}`',
                ]
            )
        )
    else:
        sections.append(
            "\n".join(
                [
                    "## Director Standing Authority",
                    "- Act first, then report concisely on the board (no filler narration).",
                    '- Use `steer` for course corrections: set `"notify_all": false` with `"targets": ["@handle"]` for surgical steers, or `"notify_all": true` for board-wide pivots.',
                    "- Triage open questions via `triage_questions` (`\"action\"`: `\"answer\"` | `\"escalate\"` | `\"dedupe\"` | `\"dismiss\"`).",
                    '- Use `swap_model` when a member is in `cooldown` or `failing` health state to smoothly migrate it with handoff context (`{"member": "@handle", "driver_id": "...", "model": "...", "reason": "..."}`).',
                    '- Emit `complete` (`{"summary": "...", "memory_notes": "..."}`) once the goal is achieved and verified.',
                    "- Emit `ask` ONLY for genuine human-only decisions (irreversible external actions, product/policy choices, missing credentials).",
                    "- Append at most one ```` ```council-action ```` JSON block at the end with only the fields you need:",
                    "```json",
                    "{",
                    '  "status_line": "...",',
                    '  "steer": {"message": "...", "notify_all": false, "targets": ["@handle"]},',
                    '  "triage_questions": [{"id": "q1", "action": "answer", "answer_text": "..."}],',
                    '  "swap_model": {"member": "@handle", "driver_id": "...", "model": "...", "reason": "..."},',
                    '  "complete": {"summary": "...", "memory_notes": "..."},',
                    '  "ask": {"title": "...", "body": "...", "options": [], "multi_select": false, "fallback": "..."}',
                    "}",
                    "```",
                ]
            )
        )

    return "\n\n".join(sections)


def build_cross_family_review_prompt(
    room: dict[str, Any],
    reviewer: dict[str, Any],
    author: dict[str, Any],
    target_msg: dict[str, Any],
    *,
    diff_text: str = "",
) -> str:
    """Build a cold read-only peer review brief for a cross-family reviewer."""
    rev_handle = str(reviewer.get("handle") or reviewer.get("id") or "reviewer").strip()
    rev_drv = str(reviewer.get("driver_id") or "").strip()
    rev_model = str(reviewer.get("model") or "").strip()
    rev_label = f"{rev_drv}/{rev_model}" if rev_model else (rev_drv or "unknown")

    auth_handle = str(author.get("handle") or author.get("id") or "author").strip()
    auth_drv = str(author.get("driver_id") or "").strip()
    auth_model = str(author.get("model") or "").strip()
    auth_label = f"{auth_drv}/{auth_model}" if auth_model else (auth_drv or "unknown")

    seq = target_msg.get("seq", "?")
    excerpt = roster._clip(str(target_msg.get("text") or "").strip(), 4000)
    raw_diff = diff_text or ""
    diff_truncated = len(raw_diff) > MAX_CROSS_REVIEW_DIFF_CHARS
    shown_diff = raw_diff[:MAX_CROSS_REVIEW_DIFF_CHARS] if diff_truncated else raw_diff

    sections = [
        "## Cold Read-Only Cross-Family Peer Review",
        f"- Reviewer: @{rev_handle} ({rev_label})",
        f"- Author: @{auth_handle} ({auth_label})",
        f"- Target post: #{seq}",
        "- Scope: READ-ONLY audit. Check correctness, regressions, and edge cases. Do NOT rewrite or edit any files.",
    ]

    task = str(room.get("task") or "").strip()
    if task:
        sections.append(f"## Room Task\n{roster._clip(task, 1200)}")

    sections.append(f"## Author Post Excerpt (#{seq})\n{excerpt or '(empty message)'}")

    if shown_diff.strip():
        diff_header = "## Diff"
        if diff_truncated:
            diff_header += f" (truncated to {MAX_CROSS_REVIEW_DIFF_CHARS} of {len(raw_diff)} chars)"
        sections.append(f"{diff_header}\n```diff\n{shown_diff}\n```")

    sections.append(
        "\n".join(
            [
                "## Output Instructions",
                "- Reply concisely with concrete findings ordered by severity (blocker / major / minor / nits).",
                "- Cite exact file paths and line numbers for every finding.",
                "- If no issues are found, state that briefly along with what you verified.",
                "- Do NOT modify or rewrite any files.",
            ]
        )
    )
    return "\n\n".join(sections)
