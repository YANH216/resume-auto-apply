# -*- coding: utf-8 -*-
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import auto_run


class AutoRunTest(unittest.TestCase):
    def test_judge_problems_classification(self):
        ctx = {
            "health_events": [
                {"platform": "前程无忧", "reason": "投递流程异常（blocked_by_captcha）", "detail": "x", "ts": "t"},
                {"platform": "BOSS直聘", "reason": "搜索页未解析到岗位卡片（可能改版/登录失效/被验证页拦截）", "detail": "y", "ts": "t"},
            ],
            "issues": ["apply.py 退出码 1"],
            "not_logged": ["智联招聘"],
            "error": None,
        }
        ps = auto_run.judge_problems(ctx)
        by_reason = {(p.get("reason") or p.get("detail") or ""): p for p in ps}
        self.assertFalse(by_reason["投递流程异常（blocked_by_captcha）"]["intervenable"])
        self.assertTrue(by_reason["搜索页未解析到岗位卡片（可能改版/登录失效/被验证页拦截）"]["intervenable"])
        self.assertTrue(by_reason["apply.py 退出码 1"]["intervenable"])
        self.assertFalse(by_reason["智联招聘 未登录（需要用户扫码，不能自动修复）"]["intervenable"])

    def test_redact(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_path = Path(tmp.name) / "config.json"
        cfg_path.write_text(json.dumps({"apply": {"ai_note": "您好，我是测试人，看到"}}, ensure_ascii=False), encoding="utf-8")
        orig = auto_run.CONFIG_FILE
        auto_run.CONFIG_FILE = cfg_path
        self.addCleanup(setattr, auto_run, "CONFIG_FILE", orig)
        phone = "138" + "00138000"
        email = "a" + "@" + "b.com"
        s = auto_run._redact(f"我是测试人，电话 {phone}，邮箱 {email}")
        self.assertNotIn("测试人", s)
        self.assertNotIn(phone, s)
        self.assertNotIn(email, s)

    def test_slot_and_catch_up(self):
        self.assertEqual(auto_run._slot_for_start(datetime(2026, 12, 29, 10, 5)), "10:00")
        self.assertEqual(auto_run._slot_for_start(datetime(2026, 12, 29, 15, 5)), "15:00")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        orig_runs = auto_run.RUNS_FILE
        orig_workday = auto_run.is_cn_workday
        auto_run.RUNS_FILE = Path(tmp.name) / "runs.jsonl"
        auto_run.is_cn_workday = lambda d: True
        self.addCleanup(setattr, auto_run, "RUNS_FILE", orig_runs)
        self.addCleanup(setattr, auto_run, "is_cn_workday", orig_workday)
        # 当天 10:00 跑过 → 15:30 需要补 15:00 时段
        auto_run.RUNS_FILE.write_text(json.dumps({"date": "2026-12-29", "slot": "10:00", "started": "2026-12-29T10:00:05"}) + "\n", encoding="utf-8")
        self.assertEqual(auto_run._catch_up_target(datetime(2026, 12, 29, 15, 30)), "15:00")
        # 已有 15:00 记录 → 不再补
        with open(auto_run.RUNS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps({"date": "2026-12-29", "slot": "15:00", "started": "2026-12-29T15:00:05"}) + "\n")
        self.assertIsNone(auto_run._catch_up_target(datetime(2026, 12, 29, 16, 0)))


if __name__ == "__main__":
    unittest.main()
