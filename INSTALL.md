# Install, enable, uninstall

Slop Analyzer is one package with two halves: the **backend** (`dashboard/`, runs inside the gateway
that owns the profile) and the **Desktop page** (`desktop/plugin.js`). It is authorised for the
`kejar-orchestrator` profile only (see "Authorising another profile").

## Install

Link the project into the profile's plugin folder (a link means edits are picked up on Rescan; use
`cp -r` instead if you want a frozen copy):

```bash
ln -s ~/Projects/slop-analyzer-plugin ~/.hermes/profiles/kejar-orchestrator/plugins/slop-analyzer
```

Check it:

```bash
hermes plugins validate ~/Projects/slop-analyzer-plugin
```

## Enable

1. Backend (gateway side). Either run
   ```bash
   hermes -p kejar-orchestrator plugins enable slop-analyzer
   ```
   or add `slop-analyzer` under `plugins.enabled` in
   `~/.hermes/profiles/kejar-orchestrator/config.yaml`. Then restart that profile's gateway — backend
   routes mount at startup.
2. Desktop side. Open **Capabilities → Plugins**, press **Rescan**, switch **Slop Analyzer** on. (The
   Desktop half installs off by default.) If it does not appear: ⌘/Ctrl-K → **Reload desktop plugins**.
   **If Desktop is on a different profile (e.g. `default`)** the page loads but the list shows
   `404 Plugin not found`: that profile's gateway has not enabled the plugin. Install it there too —
   the backend still reads only `kejar-orchestrator`'s `state.db`, whichever profile hosts it:
   ```bash
   ln -s ~/Projects/slop-analyzer-plugin ~/.hermes/plugins/slop-analyzer
   hermes plugins enable slop-analyzer
   ```
   Uninstall: `hermes plugins disable slop-analyzer` and `rm ~/.hermes/plugins/slop-analyzer`.
3. Connect Desktop to the `kejar-orchestrator` gateway and open **Slop Analyzer** in the sidebar.

If the page says the backend is not mounted, step 1 was not completed or the gateway was not restarted;
`~/.hermes/logs/errors.log` names `Failed to load plugin slop-analyzer API routes` when the import fails.

## Uninstall

```bash
hermes -p kejar-orchestrator plugins disable slop-analyzer     # keeps files, switches the backend off
rm ~/.hermes/profiles/kejar-orchestrator/plugins/slop-analyzer  # removes the link (not the project)
```

Then restart the gateway, and in **Capabilities → Plugins** press **Rescan** (the Desktop copy under
`~/.hermes/desktop-plugins/slop-analyzer/` is removed when the package folder disappears). Nothing else
was written: the plugin stores no data of its own and never touches `state.db`.

## Authorising another profile

The backend refuses (HTTP 403) any profile that is not allow-listed. The default list is
`kejar-orchestrator` (`DEFAULT_ALLOWED_PROFILES` in `dashboard/slop_store.py`). To add profiles without
editing code, start that profile's gateway with `SLOP_ANALYZER_PROFILES=kejar-orchestrator,other`.

## Run the tests

```bash
tests/run_all.sh
```

Needs: the Hermes bundled Python (default path is used; override with `PYTHON=`), Node 20+ with network
access for the first `npm install` in `tests/e2e`, and optionally `PYTHON_API=<python with fastapi and
httpx>` for the router tests. Browser checks use the Chromium that Hermes installed (override `CHROME=`).
