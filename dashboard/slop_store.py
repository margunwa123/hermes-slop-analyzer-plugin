"""Read-only access to one Hermes profile's retained cron runs for the Slop Analyzer plugin.

Pure standard library on purpose: the FastAPI wrapper (``plugin_api.py``) is thin, and this module
can be exercised directly against a real ``state.db`` without the gateway.

Guarantees
----------
* The store is opened with SQLite ``mode=ro`` plus ``PRAGMA query_only=ON``. Nothing here writes.
* No model request is made and nothing is sent anywhere; this module imports no network code.
* Only ``state.db`` of the authorised profile is read. Credential files are never opened.
* Tool arguments and results are returned as inert text/JSON; nothing in a transcript is executed.

Delegation edges
----------------
A session ``C`` is a delegated child of ``P`` only when ALL of these hold in the stored rows:
``C.source == 'subagent'``, ``C.parent_session_id == P.id`` and
``C.model_config._delegate_from == P.id``. (Session compression and branch links use other shapes
and are never treated as delegation.) A child is attached to one ``delegate_task`` call only when
that call's recorded result lists the child's ``_subagent_id`` in ``subagent_ids``. Otherwise the
child is listed at chat level (``unlinked_children``) and the call is reported as unlinked; the
order of tasks or matching titles is never used to guess.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

PLUGIN_ID = "slop-analyzer"
DEFAULT_ALLOWED_PROFILES = ("kejar-orchestrator",)

MAX_DEPTH = 12  # delegation depth guard (cycles / runaway chains)
MAX_FIELD_CHARS = 200_000  # per tool argument / result / message body returned to the client
RUN_LIST_LIMIT = 2000

_TITLE_RE = re.compile(r"^(?P<job>.+?)\s+·\s+[A-Z][a-z]{2} \d{1,2} \d{1,2}:\d{2}$")
_FAILURE_STATUS = {"error", "failed", "failure", "fail", "timeout", "cancelled", "canceled"}
_SUCCESS_STATUS = {"ok", "success", "succeeded", "completed", "complete", "done", "dispatched"}


class StoreError(Exception):
    """A request the store refuses. ``status`` mirrors the HTTP status the API should answer."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# --------------------------------------------------------------------------------------------
# Profile scoping and connection
# --------------------------------------------------------------------------------------------


def profile_name_of(home: Path) -> str | None:
    """``~/.hermes/profiles/<name>`` -> ``<name>``; anything else (default home, odd paths) -> None."""
    home = Path(home)
    if home.parent.name == "profiles" and home.name:
        return home.name
    return None


def authorise(home: Path, allowed: tuple[str, ...] | list[str]) -> str:
    """Return the profile name or raise 403. The plugin only reads an explicitly allowed profile."""
    name = profile_name_of(home)
    if name is None or name not in set(allowed):
        raise StoreError(403, "Slop Analyzer is not authorised for this profile.")
    return name


def connect(home: Path) -> sqlite3.Connection:
    path = Path(home) / "state.db"
    if not path.is_file():
        raise StoreError(503, "state.db not found in this Hermes profile.")
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


# --------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------


def short_id(session_id: str) -> str:
    """Short display ID. ``local-<hex>`` -> first 6 hex; ``YYYYMMDD_HHMMSS_<hex>`` -> the hex tail."""
    sid = str(session_id)
    if sid.startswith("local-"):
        return sid[len("local-") :][:6]
    tail = sid.rsplit("_", 1)[-1]
    return tail[:8] if tail else sid[:6]


def job_name_from_title(title: str | None) -> str | None:
    if not title:
        return None
    m = _TITLE_RE.match(title.strip())
    return m.group("job") if m else None


def _json_load(raw: Any) -> Any:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _model_config(row: sqlite3.Row) -> dict:
    cfg = _json_load(row["model_config"])
    return cfg if isinstance(cfg, dict) else {}


def _clip(text: Any) -> tuple[str | None, bool, int]:
    """Clip a long text field. Returns (text, truncated, full_length)."""
    if text is None:
        return None, False, 0
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    n = len(text)
    if n > MAX_FIELD_CHARS:
        return text[:MAX_FIELD_CHARS], True, n
    return text, False, n


def _label_for(row: sqlite3.Row, is_root: bool) -> str:
    title = (row["title"] or "").strip()
    if is_root:
        job = job_name_from_title(title)
        return job or title or "Cron run"
    # Subagent sessions carry an auto title like "Subagent: CONTEXT: #2"; that is not a role.
    if title and not title.lower().startswith("subagent:"):
        return title
    return "Subagent"


def _num(value: Any) -> int | float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


# --------------------------------------------------------------------------------------------
# Run listing
# --------------------------------------------------------------------------------------------


def list_runs(conn: sqlite3.Connection, limit: int = RUN_LIST_LIMIT) -> dict:
    """Retained cron runs, newest first. Reads only the sessions table, never messages."""
    limit = max(1, min(int(limit), RUN_LIST_LIMIT))
    rows = conn.execute(
        "SELECT id, title, started_at, ended_at, end_reason, model, message_count "
        "FROM sessions WHERE source = 'cron' ORDER BY started_at DESC, id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    runs = []
    for r in rows:
        job = job_name_from_title(r["title"])
        runs.append(
            {
                "id": r["id"],
                "short_id": short_id(r["id"]),
                "job_name": job or (r["title"] or "").strip() or "Cron run",
                "title": r["title"],
                "started_at": r["started_at"],
                "ended_at": r["ended_at"],
                "end_reason": r["end_reason"],
                "model": r["model"],
                "message_count": r["message_count"],
            }
        )
    return {"runs": runs}


# --------------------------------------------------------------------------------------------
# Delegation graph
# --------------------------------------------------------------------------------------------


def _session_row(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()


def _is_delegated_child(row: sqlite3.Row) -> bool:
    cfg = _model_config(row)
    return (
        row["source"] == "subagent"
        and row["parent_session_id"] is not None
        and cfg.get("_delegate_from") == row["parent_session_id"]
    )


def _delegated_children(conn: sqlite3.Connection, parent_id: str) -> list[sqlite3.Row]:
    rows = conn.execute(
        "SELECT * FROM sessions WHERE source = 'subagent' AND parent_session_id = ? "
        "ORDER BY started_at, id",
        (parent_id,),
    ).fetchall()
    return [r for r in rows if _is_delegated_child(r)]


def resolve_path(conn: sqlite3.Connection, run_id: str, session_id: str) -> list[sqlite3.Row]:
    """Rows from the run's root chat down to ``session_id``, proving every hop is a delegation edge.

    Raises 404 when ``run_id`` is not a retained cron run, or when ``session_id`` does not belong to
    it. The same error is used for "does not exist" and "belongs to another run" so the API does not
    reveal whether an unrelated ID exists.
    """
    not_found = StoreError(404, "That chat does not belong to the selected run.")
    root = _session_row(conn, run_id)
    if root is None or root["source"] != "cron":
        raise StoreError(404, "That run was not found.")
    chain: list[sqlite3.Row] = []
    cur = _session_row(conn, session_id)
    seen: set[str] = set()
    while cur is not None:
        if cur["id"] in seen or len(chain) > MAX_DEPTH:
            raise not_found
        seen.add(cur["id"])
        chain.append(cur)
        if cur["id"] == root["id"]:
            chain.reverse()
            return chain
        if not _is_delegated_child(cur):
            raise not_found
        cur = _session_row(conn, cur["parent_session_id"])
    raise not_found


# --------------------------------------------------------------------------------------------
# Tool outcomes
# --------------------------------------------------------------------------------------------


def tool_outcome(result_text: str | None, has_result: bool) -> tuple[str, str | None]:
    """Classify a recorded tool result as ``success`` / ``failure`` / ``unknown`` from evidence only.

    Failure evidence: a JSON object with a truthy ``error``, ``success: false``, a non-zero
    ``exit_code`` or an error-like ``status``. Success evidence: ``success: true``, ``exit_code: 0``
    or a success-like ``status`` with no error. Anything else (plain text, unlabelled JSON, no
    recorded result) is ``unknown`` and is kept out of both totals.
    """
    if not has_result:
        return "unknown", "No result recorded"
    data = _json_load(result_text) if isinstance(result_text, str) else None
    if not isinstance(data, dict):
        return "unknown", "No outcome marker in the recorded result"
    if data.get("error"):
        return "failure", "Result contains an error"
    if data.get("success") is False:
        return "failure", "Result reports success: false"
    code = data.get("exit_code")
    if isinstance(code, int) and not isinstance(code, bool):
        return ("success", "exit_code 0") if code == 0 else ("failure", f"exit_code {code}")
    status = data.get("status")
    if isinstance(status, str):
        s = status.strip().lower()
        if s in _FAILURE_STATUS:
            return "failure", f"status {status}"
        if s in _SUCCESS_STATUS:
            return "success", f"status {status}"
    if data.get("success") is True:
        return "success", "Result reports success: true"
    return "unknown", "No outcome marker in the recorded result"


# --------------------------------------------------------------------------------------------
# Transcript
# --------------------------------------------------------------------------------------------


def _arg_preview(name: str, args_text: str | None) -> str:
    data = _json_load(args_text)
    if isinstance(data, dict) and data:
        parts = []
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False)
            parts.append(f"{k}={str(v)}")
        text = ", ".join(parts)
    else:
        text = (args_text or "").strip()
    text = " ".join(text.split())
    return text[:117] + "…" if len(text) > 120 else text


def _system_prompt(conn: sqlite3.Connection, row: sqlite3.Row) -> dict | None:
    text = row["system_prompt"]
    if not text and row["system_prompt_hash"]:
        hit = conn.execute(
            "SELECT prompt FROM system_prompts WHERE hash = ?", (row["system_prompt_hash"],)
        ).fetchone()
        text = hit["prompt"] if hit else None
    if not text:
        return None
    clipped, truncated, full = _clip(text)
    return {"text": clipped, "truncated": truncated, "length": full}


def _build_transcript(conn: sqlite3.Connection, row: sqlite3.Row, children: list[sqlite3.Row]) -> dict:
    msgs = conn.execute(
        "SELECT id, role, content, tool_call_id, tool_calls, tool_name, timestamp, finish_reason, "
        "reasoning, reasoning_content, _compressed_summary "
        "FROM messages WHERE session_id = ? AND active = 1 "
        "ORDER BY COALESCE(display_order, id), id",
        (row["id"],),
    ).fetchall()
    inactive = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE session_id = ? AND active = 0", (row["id"],)
    ).fetchone()[0]

    # Tool results by call id. A call can sit in the store twice under the same id; first row wins.
    results: dict[str, sqlite3.Row] = {}
    for m in msgs:
        if m["role"] == "tool" and m["tool_call_id"] and m["tool_call_id"] not in results:
            results[m["tool_call_id"]] = m

    by_subagent_id: dict[str, list[sqlite3.Row]] = {}
    for c in children:
        sid = _model_config(c).get("_subagent_id")
        if isinstance(sid, str) and sid:
            by_subagent_id.setdefault(sid, []).append(c)

    child_summary = {c["id"]: _child_summary(c) for c in children}
    linked_child_ids: set[str] = set()
    seen_calls: set[str] = set()
    consumed_results: set[str] = set()
    items: list[dict] = []
    counts = {"success": 0, "failure": 0, "unknown": 0}
    by_tool: dict[str, dict[str, int]] = {}
    total_calls = 0

    for m in msgs:
        role = m["role"]
        if role == "assistant":
            body, truncated, full = _clip(m["content"])
            reasoning, r_trunc, r_full = _clip(m["reasoning_content"] or m["reasoning"])
            calls_raw = _json_load(m["tool_calls"])
            calls = []
            for c in calls_raw if isinstance(calls_raw, list) else []:
                if not isinstance(c, dict):
                    continue
                fn = c.get("function") if isinstance(c.get("function"), dict) else {}
                call_id = c.get("id") or c.get("call_id")
                if call_id in seen_calls:
                    continue
                if call_id:
                    seen_calls.add(call_id)
                name = fn.get("name") or c.get("name") or "unknown"
                args_raw = fn.get("arguments", c.get("arguments"))
                args_text = args_raw if isinstance(args_raw, str) else json.dumps(args_raw, ensure_ascii=False)
                res = results.get(call_id) if call_id else None
                if res is not None:
                    consumed_results.add(call_id)
                res_text, res_trunc, res_full = _clip(res["content"] if res is not None else None)
                outcome, evidence = tool_outcome(res["content"] if res is not None else None, res is not None)
                args_clip, args_trunc, args_full = _clip(args_text)
                entry = {
                    "id": call_id,
                    "name": name,
                    "arguments": args_clip,
                    "arguments_truncated": args_trunc,
                    "arguments_length": args_full,
                    "arguments_preview": _arg_preview(name, args_text),
                    "result": res_text,
                    "result_truncated": res_trunc,
                    "result_length": res_full,
                    "has_result": res is not None,
                    "status": outcome,
                    "status_evidence": evidence,
                }
                if name == "delegate_task":
                    entry["delegation"] = _call_delegation(
                        res["content"] if res is not None else None,
                        by_subagent_id,
                        child_summary,
                        linked_child_ids,
                    )
                total_calls += 1
                counts[outcome] += 1
                bucket = by_tool.setdefault(name, {"total": 0, "success": 0, "failure": 0, "unknown": 0})
                bucket["total"] += 1
                bucket[outcome] += 1
                calls.append(entry)
            items.append(
                {
                    "kind": "assistant",
                    "message_id": m["id"],
                    "timestamp": m["timestamp"],
                    "content": body,
                    "content_truncated": truncated,
                    "content_length": full,
                    "reasoning": reasoning,
                    "reasoning_truncated": r_trunc,
                    "tool_calls": calls,
                    "finish_reason": m["finish_reason"],
                    "compressed_summary": bool(m["_compressed_summary"]),
                    "final": False,
                }
            )
        elif role == "tool":
            continue  # attached to its call; orphans are appended below in order
        else:
            body, truncated, full = _clip(m["content"])
            items.append(
                {
                    "kind": role,
                    "message_id": m["id"],
                    "timestamp": m["timestamp"],
                    "content": body,
                    "content_truncated": truncated,
                    "content_length": full,
                    "compressed_summary": bool(m["_compressed_summary"]),
                }
            )

    # Tool messages whose call row is not in this session's active transcript: show, never drop.
    for m in msgs:
        if m["role"] == "tool" and (not m["tool_call_id"] or m["tool_call_id"] not in consumed_results):
            if m["tool_call_id"] and m["tool_call_id"] in seen_calls:
                continue  # duplicate result row for a call that was already shown
            body, truncated, full = _clip(m["content"])
            outcome, evidence = tool_outcome(m["content"], True)
            items.append(
                {
                    "kind": "tool_orphan",
                    "message_id": m["id"],
                    "timestamp": m["timestamp"],
                    "name": m["tool_name"] or "tool",
                    "tool_call_id": m["tool_call_id"],
                    "result": body,
                    "result_truncated": truncated,
                    "result_length": full,
                    "status": outcome,
                    "status_evidence": evidence,
                }
            )
    items.sort(key=lambda i: (i.get("timestamp") or 0, i.get("message_id") or 0))

    # Final response: the last assistant message with text and no tool calls.
    for item in reversed(items):
        if item["kind"] == "assistant" and (item["content"] or "").strip() and not item["tool_calls"]:
            item["final"] = True
            break

    unlinked = [child_summary[c["id"]] for c in children if c["id"] not in linked_child_ids]
    return {
        "items": items,
        "system_prompt": _system_prompt(conn, row),
        "inactive_message_count": inactive,
        "unlinked_children": unlinked,
        "counts": {
            "messages": len(msgs),
            "tool_calls": total_calls,
            "success": counts["success"],
            "failure": counts["failure"],
            "unknown": counts["unknown"],
            "by_tool": by_tool,
        },
    }


def _result_subagent_ids(data: Any) -> list[str]:
    """Child IDs a delegate_task result itself records: ``subagent_ids`` (background dispatch) or one
    ``subagent_id`` per entry of ``results`` (synchronous run). Positions and titles are ignored."""
    if not isinstance(data, dict):
        return []
    ids: list[str] = []
    listed = data.get("subagent_ids")
    if isinstance(listed, list):
        ids += [x for x in listed if isinstance(x, str) and x]
    entries = data.get("results")
    if isinstance(entries, list):
        ids += [e["subagent_id"] for e in entries if isinstance(e, dict) and isinstance(e.get("subagent_id"), str) and e["subagent_id"]]
    return list(dict.fromkeys(ids))


def _call_delegation(
    result_text: str | None,
    by_subagent_id: dict[str, list[sqlite3.Row]],
    child_summary: dict[str, dict],
    linked_child_ids: set[str],
) -> dict:
    """Link one delegate_task call to its children using the call's own recorded result only."""
    data = _json_load(result_text) if isinstance(result_text, str) else None
    ids = _result_subagent_ids(data)
    if not ids:
        return {"link_state": "unavailable", "reason": "The call's result does not list child IDs.", "children": [], "missing": 0}
    linked, missing = [], 0
    for sid in ids:
        hits = by_subagent_id.get(sid) if isinstance(sid, str) else None
        if hits and len(hits) == 1:  # ambiguous or absent -> not linked
            linked.append(child_summary[hits[0]["id"]])
            linked_child_ids.add(hits[0]["id"])
        else:
            missing += 1
    state = "linked" if linked and not missing else ("partial" if linked else "unavailable")
    reason = None
    if missing:
        reason = f"{missing} of {len(ids)} child chat(s) are not retained or cannot be matched."
    return {"link_state": state, "reason": reason, "children": linked, "missing": missing}


def _child_summary(c: sqlite3.Row) -> dict:
    return {
        "id": c["id"],
        "short_id": short_id(c["id"]),
        "label": _label_for(c, is_root=False),
        "started_at": c["started_at"],
        "ended_at": c["ended_at"],
        "model": c["model"],
        "message_count": c["message_count"],
    }


# --------------------------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------------------------

_TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens")


def _metrics(row: sqlite3.Row, counts: dict) -> dict:
    tokens: dict[str, int | None] = {k: row[k] for k in _TOKEN_FIELDS}
    api_calls = row["api_call_count"]
    # The store defaults every counter to 0, so an all-zero set with no API call on record carries no
    # evidence the counters were ever filled in: report that as "not recorded", not as five zeroes.
    if all((v or 0) == 0 for v in tokens.values()) and not api_calls:
        tokens = {k: None for k in _TOKEN_FIELDS}
    started, ended = row["started_at"], row["ended_at"]
    duration = ended - started if _num(started) is not None and _num(ended) is not None and ended >= started else None
    return {
        "scope": "selected chat",
        "model": row["model"] or None,
        "provider": row["billing_provider"] or None,
        "started_at": started,
        "ended_at": ended,
        "duration_seconds": duration,
        "end_reason": row["end_reason"] or None,
        "tokens": tokens,
        "message_count": counts["messages"],
        "stored_message_count": row["message_count"],
        "api_call_count": None if api_calls is None or (api_calls == 0 and all(v is None for v in tokens.values())) else api_calls,
        "tool_calls": {
            "total": counts["tool_calls"],
            "success": counts["success"],
            "failure": counts["failure"],
            "unknown": counts["unknown"],
            "by_tool": counts["by_tool"],
        },
        "stored_tool_call_count": row["tool_call_count"],
    }


# --------------------------------------------------------------------------------------------
# Public: one chat inside a run
# --------------------------------------------------------------------------------------------


def read_chat(conn: sqlite3.Connection, run_id: str, session_id: str) -> dict:
    """Transcript, metrics, breadcrumbs and children for one chat that belongs to ``run_id``."""
    chain = resolve_path(conn, run_id, session_id)
    row = chain[-1]
    children = _delegated_children(conn, row["id"])
    transcript = _build_transcript(conn, row, children)
    breadcrumbs = [
        {"id": r["id"], "short_id": short_id(r["id"]), "label": _label_for(r, is_root=(i == 0))}
        for i, r in enumerate(chain)
    ]
    return {
        "run_id": run_id,
        "session": {
            "id": row["id"],
            "short_id": short_id(row["id"]),
            "label": breadcrumbs[-1]["label"],
            "is_root": row["id"] == run_id,
        },
        "breadcrumbs": breadcrumbs,
        "metrics": _metrics(row, transcript["counts"]),
        "transcript": {k: v for k, v in transcript.items() if k != "counts"},
    }
