# Slop Analyzer

Read-only Hermes Desktop plugin for inspecting past **cron runs**: pick a run, read what happened in
each chat, and follow a `delegate_task` to its child and grandchild chats without leaving the page.

* Plugin ID `slop-analyzer`, display name **Slop Analyzer**, Desktop Plugin SDK, no Hermes core patches.
* **Run picker** (top bar): searchable, newest first, job name + date/time + short session ID.
* **Breadcrumbs**: `Orchestrator (a1b2c3) › Subagent (d4e5f6) › …`, every ancestor clickable.
* **Transcript**: messages, collapsed tool calls (arguments and result shown separately), system prompt
  (collapsed), final response highlighted as the run summary. Nothing is summarised by a model.
* **Metrics sidebar**: model, provider, start, duration; input / output / cache read / cache write /
  reasoning tokens as separate counters (never summed); message, API-call and tool-call counts with
  success / failure / unknown. All counts are for the selected chat only.
* **Read-only backend** (`dashboard/`): opens only the authorised profile's `state.db` with SQLite
  `mode=ro` + `query_only`; GET routes only; no model requests, no network, no credential files.

## Install

Slop Analyzer is a unified **Agent + Desktop** package: the backend (`dashboard/`) runs on the gateway
that owns the cron runs, and the page (`desktop/plugin.js`) runs in Hermes Desktop.

**From Git (recommended when Desktop and the gateway are on different machines)**

1. In Hermes Desktop open **Capabilities → Plugins → Install from Git**.
2. Repo URL: `git@github.com:margunwa123/hermes-slop-analyzer-plugin.git` (or its HTTPS form).
3. Tick **both** targets: the **Agent** (your `kejar-orchestrator` gateway) and **Desktop** (this machine).
   The Desktop target is what clones `desktop/plugin.js` onto your computer.
4. Switch **Slop Analyzer** on, then **Ctrl/⌘-K → Reload desktop plugins**.
5. The backend only answers for profiles that list the plugin under `plugins.enabled`. If the run list
   shows `404 Plugin not found`, enable it for the profile Desktop is connected to
   (`hermes plugins enable slop-analyzer`, run with that profile).

To update, use **Update** on the plugin card (or reinstall); the Desktop half is a separate copy, so it
only changes when that card says it updated.

Manual install, enabling, authorising another profile and uninstall: see [INSTALL.md](INSTALL.md).

Layout

```
plugin.yaml  __init__.py            Hermes plugin manifest (no agent-side hooks)
dashboard/manifest.json             mounts the backend at /api/plugins/slop-analyzer
dashboard/plugin_api.py             thin FastAPI router (2 GET routes, profile allow-list)
dashboard/slop_store.py             all read logic; standard library only
desktop/plugin.js                   the Desktop page (plain ESM, no build step)
tests/                              unit tests, router tests, browser checks
INSTALL.md                          install / enable / uninstall
docs/DESIGN.md                      data rules and decisions (read before changing linking or counters)
docs/VERIFICATION.md                what was checked, how, and what could not be checked
```

Tests: `tests/run_all.sh` (see INSTALL.md for prerequisites).
