# -*- coding: utf-8 -*-
import tempfile
import unittest
from pathlib import Path

import config_check


def _valid_cfg():
    return {
        "keywords": ["前端"],
        "cities": ["1"], "boss_cities": ["2"], "zhaopin_cities": {"甲市": "3"}, "job51_cities": ["4"],
        "rules": {"title_include": ["前端"], "expectations": [], "salary_min_k": 0, "require_months": 13,
                  "max_age_days": 60, "weak_outsourcing_threshold": 2, "salary_upper_ratio": 1.5},
        "apply": {"daily_limit": 15, "min_delay_seconds": 1, "max_delay_seconds": 2},
        "intervention": {"timeout_seconds": 60, "max_budget_usd": 0.5, "max_per_day": 2},
        "waits": {"scale": 1.0, "max_single": 60, "search_min": 1.5, "search_max": 3.0},
    }


class ConfigCheckTest(unittest.TestCase):
    def test_valid(self):
        errors, warnings = config_check.validate(_valid_cfg())
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_placeholder_and_missing(self):
        cfg = {"keywords": ["<关键词1>"], "cities": [], "rules": {"salary_min_k": "x"}}
        errors, _ = config_check.validate(cfg)
        self.assertTrue(any("占位符" in e for e in errors))
        self.assertTrue(any("cities" in e for e in errors))
        self.assertTrue(any("salary_min_k" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
