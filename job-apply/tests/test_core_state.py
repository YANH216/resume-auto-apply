# -*- coding: utf-8 -*-
import json
import tempfile
import unittest
from pathlib import Path

import core


class CoreStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orig_file = core.APPLICATIONS_FILE
        self.orig_lock = core.LOCK_DIR
        core.APPLICATIONS_FILE = Path(self.tmp.name) / "applications.json"
        core.LOCK_DIR = Path(self.tmp.name) / ".locks"
        self.addCleanup(setattr, core, "APPLICATIONS_FILE", self.orig_file)
        self.addCleanup(setattr, core, "LOCK_DIR", self.orig_lock)

    def test_slim_log_entry(self):
        e = core.slim_log_entry({"job_id": "1", "detail_head": "x" * 500, "detail_reasons": ["a"], "note": "y" * 500})
        self.assertNotIn("detail_head", e)
        self.assertLessEqual(len(e["note"]), 401)
        self.assertEqual(e["detail_reasons"], ["a"])

    def test_save_applications_merge_and_trim(self):
        orig_max = core.MAX_APP_LOG
        core.MAX_APP_LOG = 2
        self.addCleanup(setattr, core, "MAX_APP_LOG", orig_max)
        core.atomic_write_json(core.APPLICATIONS_FILE, {
            "applied": {"liepin:a": {"job_id": "a", "status": "submitted", "submitted_at": "2026-12-29T10:00:00"}},
            "log": [{"ts": "t1", "detail_head": "big"}, {"ts": "t2"}, {"ts": "t3"}],
        })
        apps = core.load_applications()
        apps["applied"]["liepin:a"] = {"job_id": "a", "status": "stale", "submitted_at": "2026-12-29T09:00:00"}
        apps["applied"]["boss:b"] = {"job_id": "b", "status": "submitted", "submitted_at": "2026-12-29T11:00:00"}
        apps["log"].append({"ts": "t4"})
        core.save_applications(apps)
        disk = json.loads(core.APPLICATIONS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(disk["applied"]["liepin:a"]["status"], "submitted")  # 旧时间戳不覆盖新的
        self.assertIn("boss:b", disk["applied"])
        self.assertLessEqual(len(disk["log"]), 2)
        self.assertTrue(all("detail_head" not in e for e in disk["log"]))

    def test_daily_submitted_count_and_effective_limit(self):
        today = "2026-12-29"
        core.atomic_write_json(core.APPLICATIONS_FILE, {
            "applied": {
                "liepin:1": {"status": "submitted", "submitted_at": f"{today}T10:00:00"},
                "liepin:2": {"status": "submitted", "submitted_at": f"{today}T11:00:00"},
                "liepin:3": {"status": "submitted", "submitted_at": "2026-12-28T10:00:00"},
                "boss:1": {"status": "submitted", "submitted_at": f"{today}T10:00:00"},
            },
            "log": [],
        })
        self.assertEqual(core.daily_submitted_count("liepin", today), 2)
        self.assertEqual(core.daily_submitted_count("boss", today), 1)
        self.assertEqual(core.effective_limit("liepin", 5, 4), (2, 2, 2))
        self.assertEqual(core.effective_limit("liepin", 1, 4), (1, 2, 2))


if __name__ == "__main__":
    unittest.main()
