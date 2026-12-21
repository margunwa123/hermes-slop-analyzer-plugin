# Verification report

Run on the operator's machine, 2026-12-20, against the real `kejar-orchestrator` store (opened
read-only) and a synthetic store for edge cases. Reproduce with `tests/run_all.sh`.

## Result by acceptance check

| # | Check | Status | Evidence |
|---|-------|--------|----------|
| 1 | Install in Hermes Desktop; find a run by date and by short ID; newest first | **Not done in Desktop** | Same page code in a browser against the real backend logic: picker lists all 72 runs newest first; found a run by `2026-12-14 11:03` and another by short ID `3315ae`. `hermes plugins validate` passes. |
| 2 | Expand/collapse a tool call; light and dark | **Partly** | 53 calls start collapsed; expand shows arguments and result separately in bounded scroll boxes; collapse hides them. Light and dark checked with stand-in theme variables (screenshots in `tests/e2e/shots/`), **not** Hermes's real themes. |
| 3 | Child, grandchild, breadcrumbs, other run | **Done in browser** | Real chain `d9bf42 → 54534d → fdb899`: transcript, sidebar and breadcrumbs updated at each step; breadcrumb back to root; picking another run reset breadcrumbs with no reload; re-picking the open run reloads it. |
| 4 | Compare transcript/sidebar to saved records; old/incomplete records | **Done** | 502 chats (72 runs + 430 descendants, depth 2) re-derived from SQL: message counts, token counters, child sets and outcome totals match. Incomplete fixture shows *Not recorded* and *Unknown*; a real zero stays `0`. |
| 5 | Unrelated session rejected; no model requests; store unmodified | **Done** | Real store: desktop session, another run's chat, a foreign subagent and a bogus ID all → HTTP 404; unauthorised profile → 403; POST/PUT/PATCH/DELETE → 405. `state.db` SHA-256 identical before/after browsing; connection refuses UPDATE/DELETE; module has no network/model imports; browser made 7 requests, all GET to the plugin backend. |
| 6 | Install / enable / uninstall docs; report gaps | **Done** | `INSTALL.md`; this file. |

Automated: 31 store tests, 4 router tests (need fastapi; skipped otherwise), the Hermes validator and
20 browser checks — all passing at the time of writing.

## Gaps — could not be verified here
1. **Not run inside Hermes Desktop.** The browser harness stubs `@hermes/plugin-sdk` (Codicon, SearchField)
   and uses neutral stand-ins for the `--ui-*` variables. Check in real Desktop: sidebar entry appears,
   picker looks right, both real themes are legible, and `SearchField` accepts typing/arrow keys.
2. **Install steps are untested.** I did not touch your Hermes config or plugin folders. The symlink into
   `~/.hermes/profiles/kejar-orchestrator/plugins/`, `hermes plugins enable`, Rescan, and uninstall are
   written from the SDK docs and CLI help. The validator reports the backend is "served through the plugin
   host (buffered responses)"; confirm the 1.3 MB largest transcript passes through it.
3. **Backend via the real gateway not exercised.** Router tested with FastAPI's test client and an env-set
   `HERMES_HOME`; `get_hermes_home()` inside the gateway/plugin host was not.
4. The "top bar" is the page's own top bar. The SDK's page-header slot (`WorkspacePageHeaderControl`) was
   not used because it is not clear it re-renders a stateful picker with changing props.
5. The reference screenshots mentioned in the brief were not provided to me; layout follows the text.
