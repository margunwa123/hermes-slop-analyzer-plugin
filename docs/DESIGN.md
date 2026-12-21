# Design notes

Decisions made while building, so the next change does not reopen them. Every rule below was checked
against the real `kejar-orchestrator` store (see VERIFICATION.md).

## Scope and authority
* Backend runs in the gateway that owns the profile and reads that profile's `state.db` only
  (`get_hermes_home()/state.db`). The profile is derived from the home folder name
  (`…/profiles/<name>`); anything not on the allow-list gets HTTP 403. Default allow-list:
  `kejar-orchestrator`.
* SQLite `mode=ro` + `PRAGMA query_only=ON`; only GET routes; no imports of network or model code (a test
  enforces it). Tool arguments/results travel as text and are rendered as React text nodes.
* Run listing (`GET /runs`) reads the sessions table only. A transcript (`GET /runs/{run}/sessions/{id}`)
  loads one chat plus its metrics. Transcripts are not preloaded.

## What counts as a run
A retained **cron run** is a `sessions` row with `source='cron'`, newest `started_at` first. The job name
is the stored title minus its ` · Mon DD HH:MM` suffix (all 72 current runs carry one); otherwise the
title, otherwise "Cron run". Runs of the same job are told apart by date/time and short ID.
Short ID: first 6 hex of `local-<hex>` IDs, else the trailing hex of `YYYYMMDD_HHMMSS_<hex>` IDs.
Navigation always uses the full stored ID.

## Delegation edges (verified, never guessed)
* Child = `source='subagent'` AND `parent_session_id = P` AND `model_config._delegate_from = P`.
  In the current store the two always agree (491/491), but both are required. Compression
  continuations and branch links have other shapes and never qualify.
* A chat is served only if walking `parent_session_id` upward through such edges reaches the selected run's
  root (a `cron` session). Otherwise HTTP 404 — the same answer for "does not exist" and "belongs to
  another run".
* **Per-call link**: a `delegate_task` call gets its children only from IDs recorded in that call's own
  result: `subagent_ids` (background dispatch) or `results[].subagent_id` (synchronous), matched to the
  child's `model_config._subagent_id` among *that chat's* children, and only when the match is unique.
  Task order and titles are never used.
* Children no call identifies are listed under **Delegations in this chat**. Calls whose result lists no
  ID, or an ID with no retained child, show **Link unavailable**.
* Real store: 264 delegate calls link, 158 do not, 48 child chats appear only at chat level.

## Tool-call status (evidence only)
`failure`: result JSON has a truthy `error`, `success:false`, non-zero `exit_code`, or an error-like
`status`. `success`: `success:true`, `exit_code:0`, or a success-like `status` (incl. `dispatched`).
Everything else — plain text, JSON without any such marker, no recorded result — is **unknown** and is
excluded from both totals. Most real calls are unknown (many tools record no outcome marker); that is
deliberate, not a bug.

## Metrics
* Token counters are shown separately and never summed. The store defaults each counter to 0, so when all
  five are 0 and `api_call_count` is 0/NULL the chat is treated as *not recorded* (37 of 72 cron runs);
  otherwise zeroes are real and shown. NULL is always *not recorded*.
* Message count = active rows shown; tool calls = distinct call IDs (a call stored twice counts once).
  The stored `message_count` / `tool_call_count` are returned too; the sidebar notes any difference.
* Earlier messages compacted out of a chat (`active=0`) are counted in a note, not shown.
* Subagent chats have no stored role. Label = stored title unless it is the automatic `Subagent: …`
  title, else **Subagent**. (`profile_name` is the parent's profile, so it is not used as a role.)

## Known limits
* Very large results are clipped at 200,000 characters per field (flagged in the UI). The largest root-chat
  response in the current store is about 1.3 MB.
* Results Hermes spilled to a file (`<persisted-output> … saved to …`) show that stub text; the spillover
  file is not read.
* Subagent tool calls go through a `tool_call`/`tool_describe` wrapper; the preview shows the wrapper's
  arguments rather than the inner tool name.
