"""Read-only backend for Slop Analyzer, mounted by Hermes at /api/plugins/slop-analyzer/.

Thin FastAPI wrapper over ``slop_store`` (same folder). Every route is a GET; the router exposes no
way to write, run a tool, or call a model. It runs inside the gateway that owns the profile and reads
only that profile's ``state.db``.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query


def _load_store():
    name = "slop_analyzer_store"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("slop_store.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


store = _load_store()
router = APIRouter()


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home())
    except Exception:  # pragma: no cover - only when run outside the gateway
        return Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))


def _root() -> Path:
    try:
        from hermes_constants import get_default_hermes_root

        return Path(get_default_hermes_root())
    except Exception:  # pragma: no cover - only when run outside the gateway
        return Path(os.environ.get("HERMES_ROOT", Path.home() / ".hermes"))


def _data_home(allowed: list[str]) -> Path:
    """Home whose state.db is read.

    Desktop may talk to a different profile's gateway (e.g. ``default``) than the one that owns the
    runs. If the hosting profile is itself allowed, read it; otherwise read the first allowed profile
    under ``<root>/profiles/``. Nothing outside the allow-list is ever opened.
    """
    here = _home()
    if store.profile_name_of(here) in set(allowed):
        return here
    return _root() / "profiles" / allowed[0]


def _allowed() -> list[str]:
    raw = os.environ.get("SLOP_ANALYZER_PROFILES", "")
    names = [p.strip() for p in raw.split(",") if p.strip()]
    return names or list(store.DEFAULT_ALLOWED_PROFILES)


def _open():
    try:
        allowed = _allowed()
        home = _data_home(allowed)
        profile = store.authorise(home, allowed)
        return profile, store.connect(home)
    except store.StoreError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("/runs")
def runs(limit: int = Query(store.RUN_LIST_LIMIT, ge=1, le=store.RUN_LIST_LIMIT)):
    profile, conn = _open()
    try:
        out = store.list_runs(conn, limit)
        out["profile"] = profile
        return out
    finally:
        conn.close()


@router.get("/runs/{run_id}/sessions/{session_id}")
def chat(run_id: str, session_id: str):
    _profile, conn = _open()
    try:
        return store.read_chat(conn, run_id, session_id)
    except store.StoreError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)
    finally:
        conn.close()
