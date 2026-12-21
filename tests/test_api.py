"""Router-level tests for dashboard/plugin_api.py (needs fastapi + httpx; skipped when absent).

Run:  <python with fastapi>  -m unittest tests.test_api -v     (from the project root)
"""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    HAVE = True
except Exception:  # pragma: no cover
    HAVE = False

import test_store  # noqa: E402


@unittest.skipUnless(HAVE, "fastapi/httpx not installed")
class RouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls.tmp.name) / "profiles" / "kejar-orchestrator"
        test_store.build_fixture(cls.home)
        os.environ["HERMES_HOME"] = str(cls.home)
        spec = importlib.util.spec_from_file_location("plugin_api_under_test", ROOT / "dashboard" / "plugin_api.py")
        cls.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.api)
        app = FastAPI()
        app.include_router(cls.api.router, prefix="/api/plugins/slop-analyzer")
        cls.c = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    P = "/api/plugins/slop-analyzer"

    def test_runs(self):
        r = self.c.get(f"{self.P}/runs")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["profile"], "kejar-orchestrator")
        self.assertEqual(r.json()["runs"][0]["id"], "COMP_444444")

    def test_chat_and_rejection(self):
        ok = self.c.get(f"{self.P}/runs/RUN_A_aaaaaa/sessions/GC1_333333")
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(len(ok.json()["breadcrumbs"]), 3)
        bad = self.c.get(f"{self.P}/runs/RUN_A_aaaaaa/sessions/DESKCH_00000")
        self.assertEqual(bad.status_code, 404)

    def test_hosted_by_other_profile_reads_allowed_profile(self):
        """Desktop on the default profile: data still comes from kejar-orchestrator, nothing else."""
        root = Path(self.tmp.name)
        saved = (os.environ.get("HERMES_HOME"), self.api._home, self.api._root)
        self.api._home = lambda: root                      # the default home, not a profile
        self.api._root = lambda: root
        try:
            r = self.c.get(f"{self.P}/runs")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["profile"], "kejar-orchestrator")
            other = root / "profiles" / "someone-else"
            self.api._home = lambda: other
            self.assertEqual(self.c.get(f"{self.P}/runs").json()["profile"], "kejar-orchestrator")
            os.environ["SLOP_ANALYZER_PROFILES"] = "not-there"
            self.assertEqual(self.c.get(f"{self.P}/runs").status_code, 503)
        finally:
            os.environ.pop("SLOP_ANALYZER_PROFILES", None)
            _, self.api._home, self.api._root = saved

    def test_no_write_methods_exist(self):
        for method in ("post", "put", "patch", "delete"):
            self.assertEqual(getattr(self.c, method)(f"{self.P}/runs").status_code, 405)
        self.assertTrue(all(set(r.methods) <= {"GET", "HEAD"} for r in self.api.router.routes))

    def test_unlisted_hosting_profile_never_exposes_its_own_data(self):
        """Hosted by an unlisted profile: the response is the allowed profile's data, never its own."""
        os.environ["HERMES_HOME"] = str(Path(self.tmp.name) / "profiles" / "someone-else")
        try:
            r = self.c.get(f"{self.P}/runs")
            self.assertEqual((r.status_code, r.json()["profile"]), (200, "kejar-orchestrator"))
        finally:
            os.environ["HERMES_HOME"] = str(self.home)


if __name__ == "__main__":
    unittest.main()
