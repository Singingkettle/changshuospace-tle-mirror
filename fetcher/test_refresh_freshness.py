"""2026-12-17: login 200 masked query 401 and published an empty SATCAT."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import backfill_gp_history as history
import build_release as build
import fetch_spacetrack as fetch
import refresh_spacetrack as plan
import spacetrack_session as auth


class FreshnessTests(unittest.TestCase):
    def test_public_workflow_cannot_publish_private_data(self):
        """2026-12-17: the public runner and local collector had independent credentials."""
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/refresh.yml").read_text()
        for word in ("SPACETRACK_", "refresh_spacetrack", "fetch_spacetrack", "reviewed:"):
            self.assertNotIn(word, workflow)
        self.assertIn('PUBLIC_GROUPS_ONLY: "1"', workflow)
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, PUBLIC_GROUPS_ONLY="1"):
            data = Path(folder)
            path = data / "manifest.json"
            with patch.object(build, "DATA_DIR", data), patch.object(build, "MANIFEST_PATH", path):
                (data / "starlink.json").write_text("[{}]")
                (data / "jcat_satcat.tsv").touch()
                self.assertEqual(build.main(), 0)
                self.assertEqual(json.loads(path.read_text())["spacetrack_decision"], "SERVER_MANAGED")
                (data / "satcat.json").write_text("[{}]")
                self.assertNotEqual(build.main(), 0)

    def test_rejected_handshake(self):
        with patch.object(auth.requests, "Session") as factory, patch.object(auth, "os"):
            session = factory.return_value
            response = session.post.return_value
            response.status_code = 200
            for cookies, body in [(True, '{"Login":"Failed"}'), (False, ""), (True, "<html>")]:
                session.cookies = cookies
                response.text = body
                self.assertIsNone(auth.login("test"))
            session.cookies = True
            response.text = ""
            self.assertIs(auth.login("test"), session)

    def test_denial_does_not_retry_predicate(self):
        day = datetime(2026, 12, 3)
        for status in (401, 403, 429):
            session = Mock()
            session.get.return_value.status_code = status
            self.assertIsNone(history._query_window(session, day, day))
            session.get.assert_called_once()

    def test_bad_payload_cannot_overwrite_satcat(self):
        with tempfile.TemporaryDirectory() as root, patch.object(fetch, "_login") as login, \
                patch.object(fetch, "DATA_DIR", Path(root)):
            existing = Path(root) / "satcat.json"
            existing.write_text("previous")
            response = login.return_value.get.return_value
            response.status_code = 200
            for value in ([], {}, [{}]):
                response.json.return_value = value
                self.assertIn("satcat", fetch.refresh(["satcat"], []))
                self.assertEqual(existing.read_text(), "previous")
            response.json.return_value = [{"NORAD_CAT_ID": 1, "DECAY": datetime.now(timezone.utc).date().isoformat()}]
            self.assertFalse(fetch.refresh(["satcat"], []))
            self.assertEqual(json.loads(existing.read_text()), response.json.return_value)

    def test_release_with_401_and_partial_previous(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(fetch, "_login") as login:
            root = Path(folder)
            data = root / "data"
            data.mkdir()
            (data / "starlink.json").write_text("[{}]")
            meta = {"record_count": 2, "sha256": "a" * 64, "size_bytes": 15,
                    "fetched_at_utc": "2026-12-09T00:00:00Z"}
            old = {"satcat": dict(meta, record_count=0), "gp_catalogue": meta, "decays": meta}
            old["generated_at_utc"] = "2026-12-16T12:00:00Z"
            assets = [{"name": k + ".json", "size": 15} for k in old if k != "generated_at_utc"]
            assets[-1]["digest"] = "sha256:" + "b" * 64
            (root / "assets.json").write_text(json.dumps(assets))
            (root / "prev.json").write_text(json.dumps(old))
            env = {"RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(root / "out"),
                   "CARRY_FORWARD_MANIFEST": str(root / "verified.json"),
                   "SPACETRACK_REPORT": str(root / "errors.json"), "EMPTY_SLUGS": "starlink"}
            login.return_value.get.return_value.status_code = 401
            manifest = data / "manifest.json"
            with patch.dict(os.environ, env, REVIEWED="true"), patch.object(fetch, "DATA_DIR", data), \
                    patch.object(plan, "_reserve"), patch.object(plan, "_now", return_value=datetime(2026, 12, 17, 18, 15, tzinfo=timezone.utc)), \
                    patch.object(build, "DATA_DIR", data), patch.object(build, "MANIFEST_PATH", manifest):
                self.assertEqual(plan.main(), 2)
                self.assertIn("decision=REFRESH_ATTEMPTED", (root / "out").read_text())
                os.environ["SPACETRACK_DECISION"] = "REFRESH_ATTEMPTED"
                self.assertEqual(login.return_value.get.call_count, 2)  # first query + logout
                self.assertEqual(build.main(), 0)
                result = json.loads(manifest.read_text())
                self.assertEqual(result["spacetrack_decision"], "REFRESH_ATTEMPTED")
                self.assertIn("starlink", result["groups"])
                self.assertEqual(result["upstream_errors"]["decays"], "AUTH_REJECTED")
                self.assertNotIn("satcat", result)
                self.assertNotIn("decays", result)
                self.assertEqual(result["gp_catalogue"], dict(meta, carried_forward=True))
                (data / "satcat.json").write_text("[]")
                self.assertNotEqual(build.main(), 0)

    def test_prior_failure_is_not_a_new_login(self):
        """2026-12-17: hourly releases repeated an earlier session error during review."""
        prior = {"generated_at_utc": "2026-12-17T03:02:11Z",
                 "upstream_errors": {"satcat": "SESSION_FAILED"}}
        with patch.dict(os.environ, REVIEWED="false"), patch.object(plan, "refresh") as request, \
                patch.object(plan, "_reserve") as reserve:
            result = plan.run_daily(None, prior, [{"name": "manifest.json"}], {}, [])
            self.assertEqual(result, (prior["upstream_errors"], False, "REVIEW_REQUIRED"))
            request.assert_not_called()
            reserve.assert_not_called()

    def test_daily_budget_and_review_are_independent(self):
        """2026-12-17: a manual or repeated run must not query SATCAT twice."""
        now = datetime(2026, 12, 17, 17, 21, tzinfo=timezone.utc)
        prior = {"generated_at_utc": "2026-12-17T13:00:00Z"}
        assets = [{"name": plan.MARKER, "created_at": "2026-12-16T18:00:00Z"}]
        with patch.object(plan, "_now", return_value=now), patch.object(plan, "_reserve") as reserve, \
                patch.object(plan, "refresh", return_value={}) as request, patch.dict(os.environ, REVIEWED="true"):
            self.assertEqual(plan.run_daily(None, prior, assets, {}, [])[2], "DAILY_BUDGET")
            reserve.assert_not_called()
            assets[0]["created_at"] = "2026-12-15T18:00:00Z"
            prior["upstream_errors"] = {"satcat": "AUTH_REJECTED"}
            with patch.dict(os.environ, REVIEWED="false"):
                plan.run_daily(None, prior, assets, {}, [])
            with patch.object(plan, "_now", return_value=now.replace(hour=15)):
                self.assertEqual(plan.run_daily(None, prior, assets, {}, [])[2], "OUTSIDE_WINDOW")
            request.assert_not_called()
            reserve.side_effect = OSError()
            self.assertFalse(plan.run_daily(None, prior, assets, {}, [])[1])
            request.assert_not_called()
            reserve.side_effect = None
            self.assertTrue(plan.run_daily(None, prior, assets, {}, [])[1])
            request.assert_called_once_with(["satcat", "gp_catalogue"], [])

    def test_local_decays_and_fallback_use_only_two_queries(self):
        """2026-12-17: hourly DECAY filters were additional SATCAT requests."""
        with tempfile.TemporaryDirectory() as folder, patch.object(fetch, "_login") as login, \
                patch.object(fetch, "DATA_DIR", Path(folder)):
            session = login.return_value
            response = session.get.return_value
            response.status_code = 200
            response.json.return_value = [{"NORAD_CAT_ID": 1, "OBJECT_NAME": "EXAMPLE",
                                           "DECAY": datetime.now(timezone.utc).date().isoformat()}]
            self.assertEqual(fetch.refresh(["satcat", "gp_catalogue"], ["lynk", "yinhe"]), {})
            self.assertEqual(session.get.call_count, 3)  # SATCAT, GP and logout
            self.assertEqual(json.loads((Path(folder) / "decays.json").read_text()),
                             response.json.return_value)

    def test_index_published_and_new_backfill_days(self):
        """2026-12-17: restoring every day repeatedly wasted the pre-query window."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index = root / "remote"
            index.write_text("2026-12-01.jsonl.gz\n2026-12-02.jsonl.gz\n"
                             "manifest.json\n../unrelated.jsonl.gz\n")
            (root / "2026-12-02.jsonl.gz").touch()
            (root / "2026-12-03.jsonl.gz").touch()
            with patch.dict(os.environ, BACKFILL_ASSETS=str(index)), \
                    patch.object(history, "BACKFILL_DIR", root):
                self.assertEqual(history._published_days(), [
                    "2026-12-01.jsonl.gz", "2026-12-02.jsonl.gz", "2026-12-03.jsonl.gz"])
