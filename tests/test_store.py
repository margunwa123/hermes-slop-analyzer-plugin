"""Tests for dashboard/slop_store.py.

Two layers:
* a synthetic ``state.db`` that exercises edge cases (old/incomplete records, look-alike links,
  compression branches) deterministically; and
* the real ``kejar-orchestrator`` store, opened read-only, when it exists (skipped otherwise).

Run:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
import slop_store as S  # noqa: E402

REAL_HOME = Path(os.environ.get("SLOP_REAL_HOME", Path.home() / ".hermes" / "profiles" / "kejar-orchestrator"))

SESSIONS_DDL = """
CREATE TABLE sessions (
 id TEXT PRIMARY KEY, source TEXT NOT NULL, model TEXT, model_config TEXT, system_prompt TEXT,
 system_prompt_hash TEXT, parent_session_id TEXT, started_at REAL NOT NULL, ended_at REAL,
 end_reason TEXT, message_count INTEGER DEFAULT 0, tool_call_count INTEGER DEFAULT 0,
 input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, cache_read_tokens INTEGER DEFAULT 0,
 cache_write_tokens INTEGER DEFAULT 0, reasoning_tokens INTEGER DEFAULT 0, billing_provider TEXT,
 title TEXT, api_call_count INTEGER DEFAULT 0);
CREATE TABLE messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT,
 tool_call_id TEXT, tool_calls TEXT, tool_name TEXT, timestamp REAL NOT NULL, finish_reason TEXT,
 reasoning TEXT, reasoning_content TEXT, _compressed_summary INTEGER NOT NULL DEFAULT 0,
 active INTEGER NOT NULL DEFAULT 1, display_order INTEGER);
CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, prompt TEXT);
"""


def call(call_id, name, args):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class Fixture:
    def __init__(self, home: Path):
        self.home = home
        home.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(home / "state.db")
        self.db.executescript(SESSIONS_DDL)
        self.t = 1_000.0

    def session(self, sid, source="subagent", parent=None, delegate_from="auto", cfg=None, **kw):
        config = dict(cfg or {})
        if source == "subagent" and delegate_from == "auto":
            delegate_from = parent
        if delegate_from:
            config["_delegate_from"] = delegate_from
        cols = {
            "id": sid, "source": source, "parent_session_id": parent, "started_at": kw.pop("started_at", self.t),
            "model_config": json.dumps(config) if config else None,
        }
        cols.update(kw)
        keys = ",".join(cols)
        self.db.execute(f"INSERT INTO sessions ({keys}) VALUES ({','.join('?' * len(cols))})", list(cols.values()))
        self.t += 1

    def msg(self, sid, role, content=None, tool_calls=None, tool_call_id=None, tool_name=None, **kw):
        self.t += 1
        self.db.execute(
            "INSERT INTO messages (session_id, role, content, tool_calls, tool_call_id, tool_name, timestamp, active) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (sid, role, content, json.dumps(tool_calls) if tool_calls else None, tool_call_id, tool_name, self.t, kw.get("active", 1)),
        )

    def done(self):
        self.db.commit()
        self.db.close()


def build_fixture(home: Path):
    f = Fixture(home)
    # Run A: full record. Two children, one grandchild.
    f.session("RUN_A_aaaaaa", source="cron", title="nightly-shift · Dec 01 06:00", model="m1", billing_provider="prov",
              started_at=2000.0, ended_at=2060.0, end_reason="cron_complete", message_count=5, tool_call_count=3,
              input_tokens=10, output_tokens=20, cache_read_tokens=0, cache_write_tokens=5, reasoning_tokens=0, api_call_count=2,
              system_prompt="SYSTEM TEXT")
    f.session("CH1_111111", parent="RUN_A_aaaaaa", cfg={"_subagent_id": "sa-0-aaa"}, title="Subagent: CONTEXT: #2", started_at=2010.0)
    f.session("CH2_222222", parent="RUN_A_aaaaaa", cfg={"_subagent_id": "sa-1-bbb"}, title="Researcher", started_at=2011.0)
    f.session("GC1_333333", parent="CH1_111111", cfg={"_subagent_id": "sa-0-ccc"}, started_at=2012.0)
    # Look-alikes that must NOT be delegation edges.
    f.session("COMP_444444", source="cron", parent="RUN_A_aaaaaa", delegate_from=None, started_at=2013.0)          # compression-style
    f.session("MISM_555555", parent="RUN_A_aaaaaa", delegate_from="SOMETHING_ELSE", started_at=2014.0)            # edge disagrees
    f.session("NOCFG_66666", parent="RUN_A_aaaaaa", delegate_from=None, started_at=2015.0)                         # no _delegate_from
    f.msg("RUN_A_aaaaaa", "user", "do the thing")
    f.msg("RUN_A_aaaaaa", "assistant", "dispatching", tool_calls=[
        call("c1", "delegate_task", {"tasks": [{"goal": "x"}, {"goal": "y"}]}),
        call("c2", "terminal", {"command": "ls"}),
        call("c3", "web_search", {"q": "z"}),
        call("c4", "delegate_task", {"tasks": [{"goal": "no ids"}]}),
        call("c5", "read_file", {"path": "/x"}),
    ])
    f.msg("RUN_A_aaaaaa", "tool", json.dumps({"status": "dispatched", "subagent_ids": ["sa-0-aaa", "sa-1-bbb"]}), tool_call_id="c1", tool_name="delegate_task")
    f.msg("RUN_A_aaaaaa", "tool", json.dumps({"exit_code": 0, "output": "ok"}), tool_call_id="c2", tool_name="terminal")
    f.msg("RUN_A_aaaaaa", "tool", json.dumps({"error": "boom"}), tool_call_id="c3", tool_name="web_search")
    f.msg("RUN_A_aaaaaa", "tool", json.dumps({"status": "dispatched"}), tool_call_id="c4", tool_name="delegate_task")
    f.msg("RUN_A_aaaaaa", "tool", "plain text result", tool_call_id="c5", tool_name="read_file")
    f.msg("RUN_A_aaaaaa", "assistant", "FINAL SUMMARY")
    f.msg("RUN_A_aaaaaa", "assistant", "old compacted", active=0)
    f.msg("CH1_111111", "assistant", "child work", tool_calls=[call("d1", "delegate_task", {"tasks": [{"goal": "g"}]})])
    f.msg("CH1_111111", "tool", json.dumps({"results": [{"task_index": 0, "status": "completed", "subagent_id": "sa-0-ccc"}]}), tool_call_id="d1", tool_name="delegate_task")
    # Run B: older and incomplete: NULL counters, no title, no end, call without a recorded result.
    f.session("RUN_B_bbbbbb", source="cron", title=None, started_at=1500.0, input_tokens=None, output_tokens=None,
              cache_read_tokens=None, cache_write_tokens=None, reasoning_tokens=None, api_call_count=None)
    f.msg("RUN_B_bbbbbb", "assistant", None, tool_calls=[call("e1", "terminal", {"command": "pwd"})])
    # Run C: real zeroes with recorded API calls; claims a subagent id whose child is not retained.
    f.session("RUN_C_cccccc", source="cron", title="same-job · Dec 03 06:00", started_at=1800.0, ended_at=1900.0,
              input_tokens=0, output_tokens=7, cache_read_tokens=0, cache_write_tokens=0, reasoning_tokens=0, api_call_count=1)
    f.session("RUN_D_dddddd", source="cron", title="same-job · Dec 03 06:00", started_at=1801.0)
    f.msg("RUN_C_cccccc", "assistant", "x", tool_calls=[call("f1", "delegate_task", {"tasks": [{"goal": "g"}]})])
    f.msg("RUN_C_cccccc", "tool", json.dumps({"results": [{"task_index": 0, "status": "completed", "subagent_id": "sa-0-gone"}]}), tool_call_id="f1", tool_name="delegate_task")
    # An unrelated, non-cron session that happens to have a child of its own.
    f.session("DESK_999999", source="desktop", started_at=1700.0)
    f.session("DESKCH_00000", parent="DESK_999999", started_at=1701.0)
    f.done()


class SyntheticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls.tmp.name) / "profiles" / "kejar-orchestrator"
        build_fixture(cls.home)
        cls.conn = S.connect(cls.home)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.tmp.cleanup()

    # -- run list --
    def test_runs_newest_first_and_only_cron(self):
        ids = [r["id"] for r in S.list_runs(self.conn)["runs"]]
        self.assertEqual(ids, ["COMP_444444", "RUN_A_aaaaaa", "RUN_D_dddddd", "RUN_C_cccccc", "RUN_B_bbbbbb"])

    def test_same_job_runs_are_distinguishable(self):
        runs = {r["id"]: r for r in S.list_runs(self.conn)["runs"]}
        c, d = runs["RUN_C_cccccc"], runs["RUN_D_dddddd"]
        self.assertEqual(c["job_name"], d["job_name"])
        self.assertNotEqual(c["short_id"], d["short_id"])
        self.assertNotEqual(c["started_at"], d["started_at"])

    def test_untitled_run_has_fallback_name(self):
        runs = {r["id"]: r for r in S.list_runs(self.conn)["runs"]}
        self.assertEqual(runs["RUN_B_bbbbbb"]["job_name"], "Cron run")

    def test_short_ids(self):
        self.assertEqual(S.short_id("local-" + "ab12cd" + "0" * 58), "ab12cd")
        self.assertEqual(S.short_id("20261127_141936_d3171d"), "d3171d")

    # -- delegation edges --
    def test_chat_tree_uses_only_verified_delegation(self):
        chat = S.read_chat(self.conn, "RUN_A_aaaaaa", "RUN_A_aaaaaa")
        linked = {c["id"] for item in chat["transcript"]["items"] for tc in item.get("tool_calls", [])
                  for c in tc.get("delegation", {}).get("children", [])}
        self.assertEqual(linked, {"CH1_111111", "CH2_222222"})
        # look-alikes never appear anywhere
        blob = json.dumps(chat)
        for bad in ("COMP_444444", "MISM_555555", "NOCFG_66666"):
            self.assertNotIn(bad, blob)

    def test_call_without_ids_is_unlinked_not_guessed(self):
        chat = S.read_chat(self.conn, "RUN_A_aaaaaa", "RUN_A_aaaaaa")
        calls = {tc["id"]: tc for i in chat["transcript"]["items"] for tc in i.get("tool_calls", [])}
        self.assertEqual(calls["c1"]["delegation"]["link_state"], "linked")
        self.assertEqual(calls["c4"]["delegation"]["link_state"], "unavailable")
        self.assertEqual(calls["c4"]["delegation"]["children"], [])

    def test_child_not_attached_to_any_call_listed_at_chat_level(self):
        # Remove ids from c1 -> both children become chat-level only.
        tmp = tempfile.TemporaryDirectory()
        home = Path(tmp.name) / "profiles" / "kejar-orchestrator"
        build_fixture(home)
        db = sqlite3.connect(home / "state.db")
        db.execute("UPDATE messages SET content='{\"status\":\"dispatched\"}' WHERE tool_call_id='c1'")
        db.commit(); db.close()
        conn = S.connect(home)
        chat = S.read_chat(conn, "RUN_A_aaaaaa", "RUN_A_aaaaaa")
        self.assertEqual({c["id"] for c in chat["transcript"]["unlinked_children"]}, {"CH1_111111", "CH2_222222"})
        conn.close(); tmp.cleanup()

    def test_unretained_child_reported_as_unavailable(self):
        chat = S.read_chat(self.conn, "RUN_C_cccccc", "RUN_C_cccccc")
        tc = chat["transcript"]["items"][0]["tool_calls"][0]
        self.assertEqual(tc["delegation"]["link_state"], "unavailable")
        self.assertEqual(tc["delegation"]["missing"], 1)

    def test_grandchild_and_breadcrumbs(self):
        chat = S.read_chat(self.conn, "RUN_A_aaaaaa", "GC1_333333")
        self.assertEqual([b["id"] for b in chat["breadcrumbs"]], ["RUN_A_aaaaaa", "CH1_111111", "GC1_333333"])
        self.assertEqual([b["label"] for b in chat["breadcrumbs"]], ["nightly-shift", "Subagent", "Subagent"])
        mid = S.read_chat(self.conn, "RUN_A_aaaaaa", "CH2_222222")
        self.assertEqual(mid["breadcrumbs"][-1]["label"], "Researcher")

    def test_grandchild_reached_through_child_call(self):
        chat = S.read_chat(self.conn, "RUN_A_aaaaaa", "CH1_111111")
        tc = chat["transcript"]["items"][1]["tool_calls"][0] if chat["transcript"]["items"][0]["kind"] != "assistant" else chat["transcript"]["items"][0]["tool_calls"][0]
        self.assertEqual([c["id"] for c in tc["delegation"]["children"]], ["GC1_333333"])

    # -- scoping --
    def test_unrelated_session_rejected(self):
        for sid in ("DESKCH_00000", "DESK_999999", "RUN_B_bbbbbb", "does-not-exist", "MISM_555555", "NOCFG_66666", "COMP_444444"):
            with self.assertRaises(S.StoreError, msg=sid) as cm:
                S.read_chat(self.conn, "RUN_A_aaaaaa", sid)
            self.assertEqual(cm.exception.status, 404)

    def test_run_must_be_cron(self):
        with self.assertRaises(S.StoreError) as cm:
            S.read_chat(self.conn, "DESK_999999", "DESKCH_00000")
        self.assertEqual(cm.exception.status, 404)

    def test_profile_authorisation(self):
        self.assertEqual(S.authorise(self.home, S.DEFAULT_ALLOWED_PROFILES), "kejar-orchestrator")
        for bad in (Path("/home/x/.hermes"), Path("/home/x/.hermes/profiles/other")):
            with self.assertRaises(S.StoreError) as cm:
                S.authorise(bad, S.DEFAULT_ALLOWED_PROFILES)
            self.assertEqual(cm.exception.status, 403)

    # -- transcript content --
    def test_transcript_order_final_and_inert_text(self):
        chat = S.read_chat(self.conn, "RUN_A_aaaaaa", "RUN_A_aaaaaa")
        kinds = [i["kind"] for i in chat["transcript"]["items"]]
        self.assertEqual(kinds, ["user", "assistant", "assistant"])
        self.assertTrue(chat["transcript"]["items"][-1]["final"])
        self.assertEqual(chat["transcript"]["items"][-1]["content"], "FINAL SUMMARY")
        self.assertEqual(chat["transcript"]["system_prompt"]["text"], "SYSTEM TEXT")
        self.assertEqual(chat["transcript"]["inactive_message_count"], 1)
        calls = chat["transcript"]["items"][1]["tool_calls"]
        self.assertEqual([c["name"] for c in calls], ["delegate_task", "terminal", "web_search", "delegate_task", "read_file"])
        self.assertIsInstance(calls[1]["arguments"], str)  # text, never executed or evaluated
        self.assertIn("ls", calls[1]["arguments_preview"])

    def test_outcomes_and_counts(self):
        chat = S.read_chat(self.conn, "RUN_A_aaaaaa", "RUN_A_aaaaaa")
        m = chat["metrics"]["tool_calls"]
        self.assertEqual((m["total"], m["success"], m["failure"], m["unknown"]), (5, 3, 1, 1))
        self.assertEqual(m["by_tool"]["delegate_task"], {"total": 2, "success": 2, "failure": 0, "unknown": 0})
        self.assertEqual(m["by_tool"]["read_file"]["unknown"], 1)
        self.assertEqual(chat["metrics"]["scope"], "selected chat")

    def test_tool_outcome_rules(self):
        T = S.tool_outcome
        self.assertEqual(T('{"exit_code": 2}', True)[0], "failure")
        self.assertEqual(T('{"success": false}', True)[0], "failure")
        self.assertEqual(T('{"success": true}', True)[0], "success")
        self.assertEqual(T('{"output": "x"}', True)[0], "unknown")
        self.assertEqual(T("Error: nope", True)[0], "unknown")
        self.assertEqual(T(None, False)[0], "unknown")

    # -- metrics --
    def test_metrics_recorded_and_zero_visible(self):
        a = S.read_chat(self.conn, "RUN_A_aaaaaa", "RUN_A_aaaaaa")["metrics"]
        self.assertEqual(a["tokens"], {"input_tokens": 10, "output_tokens": 20, "cache_read_tokens": 0, "cache_write_tokens": 5, "reasoning_tokens": 0})
        self.assertEqual(a["api_call_count"], 2)
        self.assertEqual(a["duration_seconds"], 60.0)
        self.assertEqual((a["model"], a["provider"]), ("m1", "prov"))
        c = S.read_chat(self.conn, "RUN_C_cccccc", "RUN_C_cccccc")["metrics"]
        self.assertEqual(c["tokens"]["input_tokens"], 0)  # a real zero stays a zero
        self.assertEqual(c["tokens"]["output_tokens"], 7)

    def test_metrics_incomplete_record_is_not_recorded(self):
        b = S.read_chat(self.conn, "RUN_B_bbbbbb", "RUN_B_bbbbbb")["metrics"]
        self.assertTrue(all(v is None for v in b["tokens"].values()))
        self.assertIsNone(b["api_call_count"])
        self.assertIsNone(b["model"])
        self.assertIsNone(b["duration_seconds"])
        tc = S.read_chat(self.conn, "RUN_B_bbbbbb", "RUN_B_bbbbbb")["transcript"]["items"][0]["tool_calls"][0]
        self.assertEqual(tc["status"], "unknown")
        self.assertFalse(tc["has_result"])

    def test_all_zero_defaults_without_api_calls_are_not_recorded(self):
        d = S.read_chat(self.conn, "RUN_D_dddddd", "RUN_D_dddddd")["metrics"]
        self.assertTrue(all(v is None for v in d["tokens"].values()))

    def test_total_is_never_synthesised(self):
        m = S.read_chat(self.conn, "RUN_A_aaaaaa", "RUN_A_aaaaaa")["metrics"]
        self.assertNotIn("total_tokens", m)
        self.assertNotIn("total", m["tokens"])

    # -- read-only --
    def test_connection_cannot_write(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.conn.execute("UPDATE sessions SET title='x'")
        with self.assertRaises(sqlite3.OperationalError):
            self.conn.execute("DELETE FROM messages")

    def test_browsing_does_not_change_the_store(self):
        before = hashlib.sha256((self.home / "state.db").read_bytes()).hexdigest()
        S.list_runs(self.conn)
        for sid in ("RUN_A_aaaaaa", "CH1_111111", "GC1_333333"):
            S.read_chat(self.conn, "RUN_A_aaaaaa", sid)
        after = hashlib.sha256((self.home / "state.db").read_bytes()).hexdigest()
        self.assertEqual(before, after)

    def test_module_has_no_network_or_model_imports(self):
        src = (ROOT / "dashboard" / "slop_store.py").read_text()
        for banned in ("socket", "urllib", "http", "requests", "httpx", "openai", "anthropic", "subprocess", "os.system"):
            self.assertFalse(re.search(rf"^\s*(import|from)\s+{re.escape(banned)}\b", src, re.M), banned)
        self.assertNotIn("eval(", src)
        self.assertNotIn("exec(", src)


@unittest.skipUnless((REAL_HOME / "state.db").exists(), "real kejar-orchestrator store not present")
class RealStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = S.connect(REAL_HOME)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def q(self, sql, *a):
        return self.conn.execute(sql, a).fetchall()

    def test_list_matches_store_and_is_newest_first(self):
        runs = S.list_runs(self.conn)["runs"]
        (n,) = self.q("SELECT COUNT(*) FROM sessions WHERE source='cron'")[0]
        self.assertEqual(len(runs), n)
        starts = [r["started_at"] for r in runs]
        self.assertEqual(starts, sorted(starts, reverse=True))
        self.assertEqual(len({r["id"] for r in runs}), n)
        self.assertTrue(all(r["job_name"] for r in runs))

    def test_same_job_runs_distinct(self):
        runs = S.list_runs(self.conn)["runs"]
        by_job: dict[str, list] = {}
        for r in runs:
            by_job.setdefault(r["job_name"], []).append(r)
        multi = [v for v in by_job.values() if len(v) > 1]
        self.assertTrue(multi, "expected a job with several retained runs")
        for v in multi:
            self.assertEqual(len({(r["started_at"], r["short_id"]) for r in v}), len(v))

    def test_delegate_from_agrees_with_parent_on_every_subagent(self):
        rows = self.q("SELECT id, parent_session_id, json_extract(model_config,'$._delegate_from') d FROM sessions WHERE source='subagent'")
        self.assertTrue(rows)
        self.assertTrue(all(r["parent_session_id"] == r["d"] for r in rows))

    def test_every_descendant_of_every_run_resolves_and_matches_records(self):
        runs = [r["id"] for r in S.list_runs(self.conn)["runs"]]
        checked = deepest = 0
        for run in runs:
            stack = [(run, 0)]
            while stack:
                sid, depth = stack.pop()
                chat = S.read_chat(self.conn, run, sid)
                checked += 1
                deepest = max(deepest, depth)
                self.assertEqual(chat["breadcrumbs"][0]["id"], run)
                self.assertEqual(chat["breadcrumbs"][-1]["id"], sid)
                self.assertEqual(len(chat["breadcrumbs"]), depth + 1)
                # every child reachable from the page is reachable from this chat's own links
                kids = {c["id"] for i in chat["transcript"]["items"] for tc in i.get("tool_calls", [])
                        for c in tc.get("delegation", {}).get("children", [])} | {c["id"] for c in chat["transcript"]["unlinked_children"]}
                real = {r["id"] for r in self.q("SELECT id FROM sessions WHERE source='subagent' AND parent_session_id=?", sid)}
                self.assertEqual(kids, real, sid)
                stack.extend((k, depth + 1) for k in kids)
        self.assertGreater(deepest, 1, "expected at least one grandchild in the real store")
        print(f"\n  real store: {checked} chats checked, max depth {deepest}")

    def test_counters_match_saved_records(self):
        runs = S.list_runs(self.conn)["runs"]
        mism = []
        for r in runs[:25]:
            chat = S.read_chat(self.conn, r["id"], r["id"])
            row = self.q("SELECT * FROM sessions WHERE id=?", r["id"])[0]
            m = chat["metrics"]
            raw_msgs = self.q("SELECT COUNT(*) FROM messages WHERE session_id=? AND active=1", r["id"])[0][0]
            self.assertEqual(m["message_count"], raw_msgs)
            raw_calls = sum(1 for x in self.q("SELECT tool_calls FROM messages WHERE session_id=? AND active=1 AND role='assistant' AND tool_calls IS NOT NULL", r["id"])
                            for _ in json.loads(x[0]))
            self.assertLessEqual(m["tool_calls"]["total"], raw_calls)  # duplicates collapse, never invent
            t = m["tokens"]
            for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens"):
                if t[k] is not None:
                    self.assertEqual(t[k], row[k])
            tc = m["tool_calls"]
            self.assertEqual(tc["success"] + tc["failure"] + tc["unknown"], tc["total"])
            if m["stored_tool_call_count"] != tc["total"]:
                mism.append((r["short_id"], m["stored_tool_call_count"], tc["total"]))
        print(f"\n  stored vs shown tool-call counts differing in {len(mism)}/25 runs: {mism[:5]}")

    def test_linking_found_in_real_data_is_consistent(self):
        linked = unlinked = 0
        for r in S.list_runs(self.conn)["runs"][:40]:
            chat = S.read_chat(self.conn, r["id"], r["id"])
            for i in chat["transcript"]["items"]:
                for tc in i.get("tool_calls", []):
                    d = tc.get("delegation")
                    if not d:
                        continue
                    if d["link_state"] == "linked":
                        linked += 1
                        for c in d["children"]:
                            (pid,) = self.q("SELECT parent_session_id FROM sessions WHERE id=?", c["id"])[0]
                            self.assertEqual(pid, r["id"])
                    else:
                        unlinked += 1
        print(f"\n  delegate_task calls: {linked} linked, {unlinked} unlinked (first 40 runs)")

    def test_unrelated_ids_rejected_in_real_store(self):
        runs = S.list_runs(self.conn)["runs"]
        run_a, run_b = runs[0]["id"], runs[1]["id"]
        (other,) = self.q("SELECT id FROM sessions WHERE source='desktop' LIMIT 1")[0]
        (foreign_child,) = self.q("SELECT id FROM sessions WHERE source='subagent' AND parent_session_id NOT IN (SELECT id FROM sessions WHERE source='cron' AND id=?) LIMIT 1", run_a)[0]
        for sid in (other, run_b, foreign_child, "nope"):
            if sid == run_a:
                continue
            with self.assertRaises(S.StoreError):
                S.read_chat(self.conn, run_a, sid)

    def test_real_store_unchanged_by_browsing(self):
        files = [REAL_HOME / "state.db"]
        before = {f: (f.stat().st_size, hashlib.sha256(f.read_bytes()).hexdigest()) for f in files}
        runs = S.list_runs(self.conn)["runs"]
        for r in runs[:10]:
            S.read_chat(self.conn, r["id"], r["id"])
        # WAL-mode stores can be changed by the live gateway at any time; only assert if quiet.
        after = {f: (f.stat().st_size, hashlib.sha256(f.read_bytes()).hexdigest()) for f in files}
        if before != after:
            self.skipTest("state.db changed during the test (live gateway wrote to it); covered by the fixture test")


if __name__ == "__main__":
    unittest.main()
