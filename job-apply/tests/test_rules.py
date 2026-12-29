# -*- coding: utf-8 -*-
import json
import tempfile
import unittest
from pathlib import Path

import rules


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orig_profile = rules.PROFILE_FILE
        rules.PROFILE_FILE = Path(self.tmp.name) / "profile.json"
        rules._profile_cache.update({"mtime": None, "data": {}})
        self.addCleanup(setattr, rules, "PROFILE_FILE", self.orig_profile)
        self.write_profile(resume_terms=["react", "vue", "typescript"], expectations=[
            {"city": "甲市", "salary_min_k": 13, "salary_max_k": 16}
        ])
        self.cfg = {
            "exclude_outsourcing": True,
            "exclude_headhunter": False,
            "salary_min_k": 0,
            "salary_upper_ratio": 1.5,
            "require_months": 13,
            "weak_outsourcing_threshold": 2,
            "max_age_days": 60,
            "warn_age_days": 30,
            "inactive_warn_days": 14,
            "high_salary_low_bar_k": 20,
            "min_jd_chars": 20,
            "title_include": ["前端", "frontend"],
            "title_exclude": ["java", "实习"],
            "expectations": [],
        }

    def write_profile(self, resume_terms, expectations):
        rules.PROFILE_FILE.write_text(json.dumps({
            "resume_terms": resume_terms, "expectations": expectations
        }, ensure_ascii=False), encoding="utf-8")
        rules._profile_cache.update({"mtime": None, "data": {}})

    def job(self, **kw):
        base = {
            "title": "前端开发工程师", "company": "某某科技有限公司", "location": "甲市",
            "salary_text": "15-20k·13薪", "exp": "3-5年", "edu": "本科",
            "jd_text": "负责 React 与 Vue TypeScript 前端开发、性能优化、组件化与工程化",
            "company_text": "", "posted_text": "3天前更新", "active_text": "刚刚活跃",
        }
        base.update(kw)
        return base

    def test_parse_salary_and_months(self):
        self.assertEqual(rules.parse_salary("1.5-2.5万·13薪"), (15.0, 25.0))
        self.assertEqual(rules.parse_salary("30-55k·13薪"), (30.0, 55.0))
        self.assertEqual(rules.parse_salary("8千-1.3万"), (8.0, 13.0))
        self.assertEqual(rules.parse_months("30-55k·13薪"), 13)
        self.assertIsNone(rules.parse_months("1.5-2.5万"))

    def test_upper_salary_ratio(self):
        ev = rules.evaluate(self.job(salary_text="30-55k·13薪"), self.cfg)
        self.assertEqual(ev["verdict"], "exclude")
        self.assertTrue(any("高于期望上限" in r for r in ev["exclude_reasons"]))

    def test_card_level_uses_known_fields_only(self):
        # 薪资低于城市期望下限 → 卡片级就排除
        ev = rules.evaluate(self.job(salary_text="8-12k·13薪"), self.cfg, card_level=True)
        self.assertEqual(ev["verdict"], "exclude")
        self.assertTrue(any("低于期望底线" in r for r in ev["exclude_reasons"]))
        # 有完整薪资文案但没写 13 薪：card_salary_known=True 才在卡片级排除
        j1 = self.job(salary_text="1.5-2万", card_salary_known=True)
        self.assertEqual(rules.evaluate(j1, self.cfg, card_level=True)["verdict"], "exclude")
        j2 = self.job(salary_text="1.5-2万", card_salary_known=False)
        self.assertNotEqual(rules.evaluate(j2, self.cfg, card_level=True)["verdict"], "exclude")

    def test_card_level_date(self):
        ev = rules.evaluate(self.job(posted_text="75天前更新"), self.cfg, card_level=True)
        self.assertEqual(ev["verdict"], "exclude")
        self.assertTrue(any("未更新" in r for r in ev["exclude_reasons"]))

    def test_weak_signals_and_extra_info(self):
        ev = rules.evaluate(self.job(jd_text="React Vue 负责电子钱包本地化落地实施，带领 ISV 交付，性能优化 组件化 工程化"), self.cfg)
        self.assertEqual(ev["verdict"], "warn")
        self.assertTrue(any("外包弱信号" in r for r in ev["warn_reasons"]))
        ev2 = rules.evaluate(self.job(extra_info="行业要求：专业技术服务"), self.cfg)
        self.assertEqual(ev2["verdict"], "warn")

    def test_recruiter_outsourcing(self):
        ev = rules.evaluate(self.job(company="某大型通信设备公司", recruiter_text="招聘顾问 · 北京外企德科人力资源服务上海有限公司"), self.cfg)
        self.assertEqual(ev["verdict"], "exclude")
        self.assertTrue(any("外企德科" in r for r in ev["exclude_reasons"]))

    def test_resume_fit(self):
        ok = rules.resume_fit(self.job(jd_text="React Vue TypeScript 前端开发"), {"min_positive": 2})
        self.assertEqual(ok["fit"], "ok")
        self.assertEqual(ok["positive"][:2], ["react", "vue"])
        bad = rules.resume_fit(self.job(jd_text="Java Spring MySQL 微服务"), {"min_positive": 2})
        self.assertEqual(bad["fit"], "exclude")

    def test_evaluate_does_not_mutate_input(self):
        job = self.job()
        ev = rules.evaluate(job, self.cfg)
        self.assertNotIn("salary_min_k", job)
        self.assertEqual(ev["salary_min_k"], 15.0)


if __name__ == "__main__":
    unittest.main()
