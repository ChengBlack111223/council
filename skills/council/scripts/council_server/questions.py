"""Non-blocking tiered question queue stored inside room['questions'] (stdlib only)."""
from __future__ import annotations

import re
import time
from typing import Any

MAX_QUESTION_TITLE_CHARS = 140
MAX_QUESTION_BODY_CHARS = 8000
MAX_QUESTION_OPTIONS = 8
MAX_FALLBACK_CHARS = 240

_SIMILARITY_THRESHOLD = 0.45
_VALID_TRIAGE_ACTIONS = frozenset({"answer", "escalate", "dedupe", "dismiss"})
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")


def ensure_questions_fields(room: dict[str, Any]) -> None:
    """Ensure room has 'questions' list and positive integer 'next_question_num'."""
    if not isinstance(room.get("questions"), list):
        room["questions"] = []
    else:
        room.setdefault("questions", [])
    raw_next = room.get("next_question_num")
    if not isinstance(raw_next, int) or isinstance(raw_next, bool) or raw_next < 1:
        room["next_question_num"] = 1
    else:
        room.setdefault("next_question_num", 1)


def _collapse_clip(text: Any, limit: int) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 1)].rstrip() + "…"


def _clip_body(text: Any, limit: int) -> str:
    cleaned = str(text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)].rstrip() + "…"


def _normalize_options(raw: Any) -> list[dict[str, Any]]:
    """Normalize option inputs (strings or {label, description?}) into dicts, capped at 8."""
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if len(out) >= MAX_QUESTION_OPTIONS:
            break
        if isinstance(item, str):
            label = " ".join(item.split())
            if not label:
                continue
            out.append({"label": label})
        elif isinstance(item, dict):
            label = " ".join(str(item.get("label") or "").split())
            if not label:
                continue
            entry: dict[str, Any] = {"label": label}
            raw_desc = item.get("description")
            if raw_desc is not None:
                desc = " ".join(str(raw_desc).split())
                if desc:
                    entry["description"] = desc
            out.append(entry)
    return out


def _normalize_answer_options(raw: Any) -> list[str]:
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw) if isinstance(raw, (list, tuple)) else []
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = " ".join(str(item or "").split())
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _tokens(text: str) -> set[str]:
    """Extract lowercase alphanumeric tokens (len>=2) and CJK bigrams for Jaccard similarity."""
    lower = (text or "").lower()
    tokens: set[str] = set()
    for m in _ASCII_TOKEN_RE.findall(lower):
        if len(m) >= 2:
            tokens.add(m)
    for run in _CJK_RUN_RE.findall(lower):
        if len(run) >= 2:
            for i in range(len(run) - 1):
                tokens.add(run[i : i + 2])
    return tokens


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def find_question(room: dict[str, Any], qid: str) -> dict[str, Any] | None:
    """Find a question by ID (case-insensitive)."""
    target = str(qid or "").strip().lower()
    if not target:
        return None
    for q in room.get("questions") or []:
        if isinstance(q, dict) and str(q.get("id") or "").strip().lower() == target:
            return q
    return None


def create_question(
    room: dict[str, Any],
    *,
    asker_kind: str,
    asker_member_id: str | None,
    title: str,
    body: str,
    options: list[Any] | None = None,
    multi_select: bool = False,
    fallback_action: str | None = None,
    audience: str | None = None,
    board_post_seq: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Create and append a question to room['questions'], returning (question, similar_open)."""
    ensure_questions_fields(room)
    num = int(room["next_question_num"])
    while find_question(room, f"q{num}") is not None:
        num += 1
    qid = f"q{num}"
    room["next_question_num"] = num + 1

    clean_asker_kind = str(asker_kind or "member").strip().lower() or "member"
    clean_audience = str(audience or "").strip().lower() or (
        "operator" if clean_asker_kind == "director" else "director"
    )
    clean_body = _clip_body(body, MAX_QUESTION_BODY_CHARS)
    raw_title = " ".join(str(title or "").split())
    if not raw_title:
        first_line = next((ln.strip() for ln in str(body or "").splitlines() if ln.strip()), "")
        raw_title = first_line or "(untitled question)"
    clean_title = _collapse_clip(raw_title, MAX_QUESTION_TITLE_CHARS)

    raw_fallback = " ".join(str(fallback_action or "").split())
    clean_fallback = _collapse_clip(raw_fallback, MAX_FALLBACK_CHARS) if raw_fallback else None
    norm_opts = _normalize_options(options)

    query_tokens = _tokens(f"{clean_title}\n{clean_body}")
    scored_similar: list[tuple[float, float, dict[str, Any]]] = []
    for existing in room["questions"]:
        if not isinstance(existing, dict) or existing.get("status") != "open":
            continue
        other_tokens = _tokens(f"{existing.get('title') or ''}\n{existing.get('body') or ''}")
        sim = _jaccard(query_tokens, other_tokens)
        if sim >= _SIMILARITY_THRESHOLD:
            scored_similar.append((sim, float(existing.get("created_at") or 0.0), existing))
    scored_similar.sort(key=lambda item: (-item[0], item[1]))
    similar_list = [item[2] for item in scored_similar]

    now = time.time()
    question: dict[str, Any] = {
        "id": qid,
        "asker_kind": clean_asker_kind,
        "asker_member_id": asker_member_id,
        "audience": clean_audience,
        "status": "open",
        "title": clean_title,
        "body": clean_body,
        "options": norm_opts,
        "multi_select": bool(multi_select),
        "fallback_action": clean_fallback,
        "director_note": None,
        "merged_into_id": None,
        "subscriber_member_ids": [],
        "answer_options": [],
        "answer_text": None,
        "answered_by": None,
        "answered_at": None,
        "delivered_member_ids": [],
        "board_post_seq": board_post_seq,
        "created_at": now,
        "updated_at": now,
    }
    room["questions"].append(question)
    return question, similar_list


def triage_question(
    room: dict[str, Any],
    qid: str,
    *,
    action: str,
    answer_text: str | None = None,
    answer_options: list[str] | None = None,
    director_note: str | None = None,
    options: list[Any] | None = None,
    multi_select: bool | None = None,
    merge_into_id: str | None = None,
) -> dict[str, Any]:
    """Director triage action on a question: answer, escalate, dedupe, or dismiss."""
    q = find_question(room, qid)
    if q is None:
        raise KeyError(f"Question '{qid}' not found.")
    act = str(action or "").strip().lower()
    if act not in _VALID_TRIAGE_ACTIONS:
        raise ValueError(f"Unsupported triage action '{action}'. Expected one of: answer, escalate, dedupe, dismiss.")

    now = time.time()
    if act == "answer":
        clean_ans = str(answer_text).strip() if answer_text is not None else ""
        q["status"] = "answered"
        q["answered_by"] = "director"
        q["answered_at"] = now
        q["answer_text"] = clean_ans or None
        q["answer_options"] = _normalize_answer_options(answer_options)
        if director_note is not None:
            q["director_note"] = str(director_note).strip() or None
        q["updated_at"] = now
        return q

    if act == "escalate":
        q["audience"] = "operator"
        if director_note is not None:
            q["director_note"] = str(director_note).strip() or None
        if options is not None:
            q["options"] = _normalize_options(options)
        if multi_select is not None:
            q["multi_select"] = bool(multi_select)
        q["updated_at"] = now
        return q

    if act == "dedupe":
        if not merge_into_id or not str(merge_into_id).strip():
            raise ValueError("dedupe requires merge_into_id.")
        target = find_question(room, str(merge_into_id))
        if target is None:
            raise KeyError(f"Target question '{merge_into_id}' not found.")
        if str(target.get("id") or "") == str(q.get("id") or ""):
            raise ValueError(f"Cannot merge question '{q.get('id')}' into itself.")
        if target.get("status") != "open":
            raise ValueError(f"Target question '{target.get('id')}' is not open (status={target.get('status')}).")

        target_asker = str(target.get("asker_member_id") or "").strip()
        subs: list[str] = [str(s).strip() for s in (target.get("subscriber_member_ids") or []) if str(s or "").strip()]
        seen: set[str] = set(subs)
        candidates = [q.get("asker_member_id"), *(q.get("subscriber_member_ids") or [])]
        for raw_mid in candidates:
            mid = str(raw_mid or "").strip()
            if not mid or mid == target_asker or mid in seen:
                continue
            subs.append(mid)
            seen.add(mid)
        target["subscriber_member_ids"] = subs
        target["updated_at"] = now

        q["status"] = "dismissed"
        q["merged_into_id"] = target["id"]
        if director_note is not None:
            q["director_note"] = str(director_note).strip() or None
        q["updated_at"] = now
        return q

    # dismiss
    q["status"] = "dismissed"
    if director_note is not None:
        q["director_note"] = str(director_note).strip() or None
    q["updated_at"] = now
    return q


def answer_as_operator(
    room: dict[str, Any],
    qid: str,
    *,
    answer_options: list[str] | None = None,
    answer_text: str | None = None,
) -> dict[str, Any]:
    """Record a human operator answer for a question."""
    q = find_question(room, qid)
    if q is None:
        raise KeyError(f"Question '{qid}' not found.")
    now = time.time()
    clean_ans = str(answer_text).strip() if answer_text is not None else ""
    q["status"] = "answered"
    q["answered_by"] = "operator"
    q["answered_at"] = now
    q["answer_options"] = _normalize_answer_options(answer_options)
    q["answer_text"] = clean_ans or None
    q["updated_at"] = now
    return q


def dismiss_as_operator(room: dict[str, Any], qid: str) -> dict[str, Any]:
    """Dismiss a question as the human operator."""
    q = find_question(room, qid)
    if q is None:
        raise KeyError(f"Question '{qid}' not found.")
    q["status"] = "dismissed"
    q["updated_at"] = time.time()
    return q


def open_questions(room: dict[str, Any], audience: str | None = None) -> list[dict[str, Any]]:
    """Return open questions, optionally filtered by audience ('director' or 'operator')."""
    want = str(audience or "").strip().lower()
    out: list[dict[str, Any]] = []
    for q in room.get("questions") or []:
        if not isinstance(q, dict) or q.get("status") != "open":
            continue
        if want and str(q.get("audience") or "").strip().lower() != want:
            continue
        out.append(q)
    return out


def collect_undelivered_wakes(room: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Collect answered questions not yet delivered to each asker/subscriber member."""
    wakes: dict[str, list[dict[str, Any]]] = {}
    for q in room.get("questions") or []:
        if not isinstance(q, dict) or q.get("status") != "answered":
            continue
        delivered = {str(mid).strip() for mid in (q.get("delivered_member_ids") or []) if str(mid or "").strip()}
        seen_recipients: set[str] = set()
        for raw_mid in [q.get("asker_member_id"), *(q.get("subscriber_member_ids") or [])]:
            mid = str(raw_mid or "").strip()
            if not mid or mid in delivered or mid in seen_recipients:
                continue
            seen_recipients.add(mid)
            wakes.setdefault(mid, []).append(q)
    return wakes


def mark_delivered(room: dict[str, Any], qid: str, member_id: str) -> None:
    """Record that an answered question has been delivered to member_id."""
    mid = str(member_id or "").strip()
    if not mid:
        return
    q = find_question(room, qid)
    if q is None:
        return
    delivered = q.get("delivered_member_ids")
    if not isinstance(delivered, list):
        delivered = []
        q["delivered_member_ids"] = delivered
    if mid not in delivered:
        delivered.append(mid)
        q["updated_at"] = time.time()


def format_answer_summary(q: dict[str, Any]) -> str:
    """Format a concise human-readable summary combining answer_options and answer_text."""
    opts = _normalize_answer_options(q.get("answer_options"))
    text = " ".join(str(q.get("answer_text") or "").split())
    if opts and text:
        return f"{', '.join(opts)} — {text}"
    if opts:
        return ", ".join(opts)
    if text:
        return text
    return "(no answer text)"
