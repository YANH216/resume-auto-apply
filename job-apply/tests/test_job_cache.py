# -*- coding: utf-8 -*-
import tempfile
import unittest
from datetime import datetime, timedelta

import job_cache
import core


class JobCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orig_file = job_cache.CACHE_FILE
        self.orig_lock = core.LOCK_DIR
        from pathlib import Path
        job_cache.CACHE_FILE = Path(self.tmp.name) / "rejected_jobs.json"
        core.LOCK_DIR = Path(self.tmp.name) / ".locks"
        self.addCleanup(setattr, job_cache, "CACHE_FILE", self.orig_file)
        self.addCleanup(setattr, core, "LOCK_DIR", self.orig_lock)

    def test_mark_and_hit(self):
        job = {"job_id": "1", "title": "前端", "company": "某公司", "salary_text": "1.5-2万", "posted_text": "2026-12-29"}
        self.assertIsNone(job_cache.is_rejected("liepin", job))
        job_cache.mark_rejected("liepin", job, ["未标注 13 薪"])
        self.assertIn("未标注 13 薪", job_cache.is_rejected("liepin", job) or "")
        # 岗位信息变了（发布时间/薪资）→ 指纹不同，不命中
        job2 = dict(job, posted_text="2026-12-30")
        self.assertIsNone(job_cache.is_rejected("liepin", job2))
        # TTL=0 关闭缓存
        self.assertIsNone(job_cache.is_rejected("liepin", job, 0))

    def test_expired(self):
        job = {"job_id": "2", "title": "前端", "company": "某公司"}
        job_cache.mark_rejected("boss", job, "x")
        data = job_cache.load()
        data["rejected"]["boss:2"]["rejected_at"] = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
        core.atomic_write_json(job_cache.CACHE_FILE, data)
        self.assertIsNone(job_cache.is_rejected("boss", job, 7))


if __name__ == "__main__":
    unittest.main()
